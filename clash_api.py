"""Talk to a local Clash / Mihomo external-controller (node switch)."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

SELECTOR_TYPES = {"Selector", "URLTest", "Fallback", "LoadBalance"}
_SKIP_NODE_MARKERS = (
    "direct",
    "reject",
    "pass",
    "compatible",
    "自动选择",
    "故障转移",
    "负载均衡",
    "剩余流量",
    "距离下次",
    "重置剩余",
)


def parse_keywords(raw: str) -> list[str]:
    text = (raw or "").replace("，", ",").replace("、", ",").replace("/", ",")
    parts = []
    for chunk in text.replace(" ", ",").split(","):
        item = chunk.strip()
        if item and item not in parts:
            parts.append(item)
    return parts


def _is_real_node(name: str) -> bool:
    n = (name or "").strip()
    if not n:
        return False
    low = n.lower()
    return not any(mark in n or mark in low for mark in _SKIP_NODE_MARKERS)


def filter_nodes(nodes: list[str], keyword: str) -> list[str]:
    keys = parse_keywords(keyword)
    out = []
    for name in nodes:
        if not _is_real_node(name):
            continue
        if keys and not any(k.lower() in name.lower() for k in keys):
            continue
        out.append(name)
    return out


def pick_random_node(nodes: list[str], keyword: str, current: str = "") -> str:
    import random

    matched = filter_nodes(nodes, keyword)
    if not matched:
        raise RuntimeError(f"没有匹配「{keyword}」的节点")
    others = [n for n in matched if n != current]
    return random.choice(others or matched)


def _headers(secret: str) -> dict[str, str]:
    h = {"Accept": "application/json", "Content-Type": "application/json"}
    key = (secret or "").strip()
    if key:
        h["Authorization"] = f"Bearer {key}"
    return h


def _url(base: str, path: str) -> str:
    root = (base or "").strip().rstrip("/")
    if not root:
        raise ValueError("Clash API 地址为空")
    if not path.startswith("/"):
        path = "/" + path
    return root + path


def clash_request(
    base: str,
    path: str,
    *,
    secret: str = "",
    method: str = "GET",
    body: dict | None = None,
    timeout: float = 8.0,
) -> tuple[int, Any]:
    """Always hit 127.0.0.1 directly — never go through the mixed-port proxy."""
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        _url(base, path),
        data=data,
        method=method,
        headers=_headers(secret),
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            status = int(getattr(resp, "status", 200) or 200)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        status = int(exc.code)
    except Exception as exc:
        raise RuntimeError(f"Clash API 不可达: {exc}") from exc
    payload: Any = {}
    if raw:
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"raw": raw[:240]}
    return status, payload


def list_proxy_groups(base: str, secret: str = "") -> list[dict[str, Any]]:
    status, payload = clash_request(base, "/proxies", secret=secret)
    if status == 401 or status == 403:
        raise RuntimeError("Clash API 密钥无效")
    if status >= 400:
        raise RuntimeError(f"Clash API HTTP {status}")
    proxies = (payload or {}).get("proxies") if isinstance(payload, dict) else {}
    if not isinstance(proxies, dict):
        return []
    groups: list[dict[str, Any]] = []
    for name, item in proxies.items():
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type") or "")
        if kind not in SELECTOR_TYPES:
            continue
        members = [str(x) for x in (item.get("all") or []) if str(x).strip()]
        groups.append(
            {
                "name": name,
                "type": kind,
                "now": str(item.get("now") or ""),
                "all": members,
            }
        )
    groups.sort(key=lambda g: (0 if g["name"] != "GLOBAL" else 1, -len(g["all"]), g["name"]))
    return groups


def pick_default_group(groups: list[dict[str, Any]], preferred: str = "") -> dict[str, Any] | None:
    if not groups:
        return None
    want = (preferred or "").strip()
    if want:
        for g in groups:
            if g["name"] == want:
                return g
    for g in groups:
        if g["name"] != "GLOBAL" and g["type"] == "Selector":
            return g
    return groups[0]


def switch_proxy(base: str, group: str, node: str, secret: str = "") -> None:
    group = (group or "").strip()
    node = (node or "").strip()
    if not group or not node:
        raise ValueError("策略组或节点为空")
    path = "/proxies/" + urllib.parse.quote(group, safe="")
    status, payload = clash_request(base, path, secret=secret, method="PUT", body={"name": node})
    if status not in (204, 200):
        detail = ""
        if isinstance(payload, dict):
            detail = str(payload.get("message") or payload.get("raw") or payload)[:160]
        raise RuntimeError(f"切换失败 HTTP {status} {detail}".strip())
    try:
        clash_request(base, "/connections", secret=secret, method="DELETE", body={})
    except Exception:
        pass


def test_node_delay(
    base: str,
    node: str,
    secret: str = "",
    timeout_ms: int = 4000,
    url: str = "http://www.gstatic.com/generate_204",
) -> int | None:
    node = (node or "").strip()
    if not node:
        return None
    qs = urllib.parse.urlencode({"timeout": int(timeout_ms), "url": url})
    path = "/proxies/" + urllib.parse.quote(node, safe="") + "/delay?" + qs
    status, payload = clash_request(base, path, secret=secret, timeout=max(timeout_ms / 1000 + 2, 6))
    if status >= 400 or not isinstance(payload, dict):
        return None
    delay = payload.get("delay")
    try:
        n = int(delay)
    except Exception:
        return None
    return n if n > 0 else None
