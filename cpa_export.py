"""Register-machine hook: mint CPA xai auth after successful registration.

OIDC package lives at ./cpa_xai (bundled with this project).
Optional override: config `api_reverse_tools` / env `API_REVERSE_TOOLS`
points at a directory that *contains* the `cpa_xai` package.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

_REG_DIR = Path(__file__).resolve().parent
_DEFAULT_OUT = _REG_DIR / "cpa_auths"
_DEFAULT_CPA = Path("")  # empty = do not assume a machine-local CPA path


def resolve_cpa_proxy(cfg: dict) -> str:
    """Resolve CPA outbound proxy, supporting an explicit direct mode."""
    configured = str(cfg.get("cpa_proxy") or "").strip()
    if configured.lower() in {"direct", "none", "off", "disabled"}:
        return ""
    if configured:
        return configured
    fallback = str(cfg.get("proxy") or "").strip()
    if fallback:
        return fallback
    return (
        os.environ.get("https_proxy")
        or os.environ.get("HTTPS_PROXY")
        or os.environ.get("http_proxy")
        or ""
    ).strip()


def resolve_cpa_management_base(config: dict) -> str:
    """Return CPA origin (no /v0/management suffix). Accepts panel alias cpa_remote_url."""
    base = str(
        config.get("cpa_management_base") or config.get("cpa_remote_url") or ""
    ).strip().rstrip("/")
    if base.endswith("/v0/management"):
        base = base[: -len("/v0/management")]
    return base


def resolve_cpa_management_key(config: dict) -> str:
    return str(config.get("cpa_management_key") or "").strip()


def _cpa_proxy_attempts(config: dict) -> list[tuple[str, dict[str, str | None] | None]]:
    """Try direct first (CPA is usually same-LAN/CDN), then the configured proxy."""
    proxy = resolve_cpa_proxy(config)
    attempts: list[tuple[str, dict[str, str | None] | None]] = [
        ("direct", {"http": None, "https": None}),
    ]
    if proxy:
        attempts.append(("proxy", {"http": proxy, "https": proxy}))
    return attempts


def _cpa_filename_from_record(record: dict, fallback: str = "") -> str:
    email = str(record.get("email") or "").strip()
    sub = str(record.get("sub") or "").strip()
    try:
        from cpa_xai.schema import credential_file_name

        return credential_file_name(email, sub)
    except Exception:
        ident = email or sub or fallback or f"xai-{int(time.time())}"
        name = ident if ident.lower().startswith("xai-") else f"xai-{ident}"
        return name if name.endswith(".json") else f"{name}.json"


def _post_cpa_auth(
    url: str,
    *,
    name: str,
    key: str,
    body: bytes,
    proxies: dict[str, str | None] | None,
    timeout: int = 30,
) -> tuple[int, str]:
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    try:
        from curl_cffi import requests as cf_requests

        resp = cf_requests.post(
            url,
            params={"name": name},
            headers=headers,
            data=body,
            timeout=timeout,
            proxies=proxies,
            impersonate="chrome",
        )
        return int(resp.status_code), resp.text or ""
    except Exception as e1:  # noqa: BLE001
        last = e1
        try:
            import requests as py_requests

            resp = py_requests.post(
                url,
                params={"name": name},
                headers=headers,
                data=body,
                timeout=timeout,
                proxies={k: v for k, v in (proxies or {}).items() if v},
            )
            return int(resp.status_code), resp.text or ""
        except Exception as e2:  # noqa: BLE001
            last = e2
            qs = urllib.parse.urlencode({"name": name})
            req = urllib.request.Request(
                f"{url}?{qs}",
                data=body,
                method="POST",
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                    "Content-Length": str(len(body)),
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/138.0.0.0",
                },
            )
            handler_proxies = {k: v for k, v in (proxies or {}).items() if v}
            opener = urllib.request.build_opener(urllib.request.ProxyHandler(handler_proxies))
            try:
                with opener.open(req, timeout=timeout) as response:
                    raw = response.read().decode("utf-8", errors="replace")
                    return int(getattr(response, "status", 200) or 200), raw
            except urllib.error.HTTPError as e3:
                return int(e3.code), e3.read().decode("utf-8", errors="replace")
            except Exception as e3:  # noqa: BLE001
                raise RuntimeError(f"CPA management upload failed: {e3}") from last


def upload_cpa_auth_record(
    record: dict,
    config: dict,
    *,
    name: str | None = None,
    log_callback: Callable[[str], None] | None = None,
) -> dict:
    """POST one CPA auth object to /v0/management/auth-files?name=.

    Matches grok-register-panel / CLIProxyAPI:
    Authorization: Bearer <key>, body = raw JSON (not multipart).
    """
    log = log_callback or (lambda m: print(m, flush=True))
    base = resolve_cpa_management_base(config)
    key = resolve_cpa_management_key(config)
    if not base or not key:
        raise ValueError("CPA management 地址或密码未配置")
    fname = (name or "").strip() or _cpa_filename_from_record(record)
    if not fname.endswith(".json"):
        fname = fname + ".json"
    url = f"{base}/v0/management/auth-files"
    body = json.dumps(record, ensure_ascii=False).encode("utf-8")
    last_err: Exception | None = None
    status = 0
    raw = ""
    used = "direct"
    for label, proxies in _cpa_proxy_attempts(config):
        used = label
        try:
            status, raw = _post_cpa_auth(url, name=fname, key=key, body=body, proxies=proxies)
            if status == 403 and "Just a moment" in (raw or ""):
                last_err = RuntimeError(f"HTTP 403 Cloudflare via {label}")
                continue
            last_err = None
            break
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            continue
    if last_err and status == 0:
        raise RuntimeError(f"CPA management upload failed: {last_err}") from last_err
    if status < 200 or status >= 300:
        detail = (raw or str(last_err) or "")[:300]
        raise RuntimeError(f"CPA management upload HTTP {status}: {detail}")
    try:
        payload = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        payload = {"response": (raw or "")[:300]}
    log(f"[cpa] management upload -> {base} ({fname}) via={used}")
    return {"ok": True, "status": status, "name": fname, "via": used, "response": payload}


def upload_cpa_auth_file(
    auth_path: str | Path,
    config: dict,
    log_callback: Callable[[str], None] | None = None,
) -> dict:
    """Upload one local xai-*.json through the CPA management API."""
    src = Path(auth_path).resolve()
    record = json.loads(src.read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise ValueError(f"CPA 文件不是 JSON 对象: {src.name}")
    return upload_cpa_auth_record(
        record, config, name=src.name, log_callback=log_callback
    )


def list_cpa_auth_files(config: dict, timeout: int = 15) -> dict:
    """GET /v0/management/auth-files. Returns {ok, status, files, raw}."""
    base = resolve_cpa_management_base(config)
    key = resolve_cpa_management_key(config)
    if not base or not key:
        raise ValueError("CPA management 地址或密码未配置")
    url = f"{base}/v0/management/auth-files"
    headers = {"Authorization": f"Bearer {key}"}
    last_err: Exception | None = None
    for _label, proxies in _cpa_proxy_attempts(config):
        try:
            from curl_cffi import requests as cf_requests

            resp = cf_requests.get(
                url,
                headers=headers,
                timeout=timeout,
                proxies=proxies,
                impersonate="chrome",
            )
            raw = resp.text or ""
            status = int(resp.status_code)
            if status >= 400:
                last_err = RuntimeError(f"HTTP {status}: {raw[:200]}")
                continue
            payload = json.loads(raw) if raw else {}
            files = payload.get("files") if isinstance(payload, dict) else payload
            if not isinstance(files, list):
                files = []
            return {"ok": True, "status": status, "files": files, "base": base}
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            continue
    raise RuntimeError(f"CPA management 列表失败: {last_err}")


def test_cpa_connectivity(config: dict) -> list[dict[str, Any]]:
    """Probe auth.x.ai (via proxy) and CPA management. Each item: name, ok, detail."""
    results: list[dict[str, Any]] = []
    proxy = resolve_cpa_proxy(config)

    def _http_get(url: str, *, use_proxy: bool, headers: dict | None = None) -> tuple[int, str]:
        proxies = {"http": proxy, "https": proxy} if (use_proxy and proxy) else {"http": None, "https": None}
        from curl_cffi import requests as cf_requests

        resp = cf_requests.get(
            url,
            headers=headers or {},
            timeout=12,
            proxies=proxies,
            impersonate="chrome",
            allow_redirects=False,
        )
        return int(resp.status_code), resp.text or ""

    # auth.x.ai must go through the register proxy on this machine (direct TCP times out).
    try:
        status, _body = _http_get(
            "https://auth.x.ai/.well-known/openid-configuration",
            use_proxy=bool(proxy),
        )
        ok = 200 <= status < 400
        via = f"proxy={proxy}" if proxy else "direct"
        results.append(
            {
                "name": "auth.x.ai",
                "ok": ok,
                "detail": f"openid-configuration HTTP {status} ({via})",
            }
        )
    except Exception as exc:  # noqa: BLE001
        results.append({"name": "auth.x.ai", "ok": False, "detail": str(exc)})

    try:
        listed = list_cpa_auth_files(config)
        n = len(listed.get("files") or [])
        results.append(
            {
                "name": "CPA management",
                "ok": True,
                "detail": f"{listed.get('base')} 列表 HTTP {listed.get('status')}，远端 {n} 个文件",
                "files": listed.get("files") or [],
            }
        )
    except Exception as exc:  # noqa: BLE001
        results.append({"name": "CPA management", "ok": False, "detail": str(exc)})
    return results


def push_local_cpa_auths(
    config: dict,
    *,
    auth_dir: str | Path | None = None,
    skip_existing: bool = True,
    log_callback: Callable[[str], None] | None = None,
) -> dict:
    """Upload every local xai-*.json. Optionally skip names already on the server."""
    log = log_callback or (lambda m: print(m, flush=True))
    out_dir = Path(auth_dir or config.get("cpa_auth_dir") or _DEFAULT_OUT).expanduser()
    if not out_dir.is_absolute():
        out_dir = (_REG_DIR / out_dir).resolve()
    local = sorted(out_dir.glob("xai-*.json"))
    remote_ids: set[str] = set()
    if skip_existing:
        try:
            listed = list_cpa_auth_files(config)
            for item in listed.get("files") or []:
                if isinstance(item, dict):
                    rid = str(item.get("id") or item.get("name") or "").strip()
                    if rid:
                        remote_ids.add(rid)
                elif isinstance(item, str):
                    remote_ids.add(item)
            log(f"[cpa] 远端已有 {len(remote_ids)} 个，本地 {len(local)} 个")
        except Exception as exc:  # noqa: BLE001
            log(f"[cpa] 拉取远端列表失败，将全量补传: {exc}")
    ok_n = 0
    skip_n = 0
    fail_n = 0
    errors: list[str] = []
    for src in local:
        if skip_existing and src.name in remote_ids:
            skip_n += 1
            continue
        try:
            upload_cpa_auth_file(src, config, log_callback=log)
            ok_n += 1
        except Exception as exc:  # noqa: BLE001
            fail_n += 1
            errors.append(f"{src.name}: {exc}")
            log(f"[cpa] 补传失败 {src.name}: {exc}")
    log(f"[cpa] 补传完成 ok={ok_n} skip={skip_n} fail={fail_n}")
    return {"ok": fail_n == 0, "uploaded": ok_n, "skipped": skip_n, "failed": fail_n, "errors": errors}


def resolve_cpa_auth_dir(config: dict | None = None) -> Path:
    cfg = config or {}
    out_dir = Path(cfg.get("cpa_auth_dir") or _DEFAULT_OUT).expanduser()
    if not out_dir.is_absolute():
        out_dir = (_REG_DIR / out_dir).resolve()
    return out_dir


def sso_cookie_list(sso: str) -> list[dict]:
    sso_val = (sso or "").strip()
    if sso_val.startswith("sso="):
        sso_val = sso_val[4:]
    if not sso_val:
        return []
    cookies: list[dict] = []
    for name in ("sso", "sso-rw"):
        for dom in (".x.ai", "accounts.x.ai", ".accounts.x.ai", "auth.x.ai", "grok.com", ".grok.com"):
            cookies.append({
                "name": name,
                "value": sso_val,
                "domain": dom,
                "path": "/",
                "secure": True,
                "httpOnly": True,
            })
    return cookies


def access_token_expired(record: dict, *, skew_sec: int = 120) -> bool:
    token = str((record or {}).get("access_token") or "").strip()
    exp_ts = 0
    if token:
        try:
            from cpa_xai.schema import jwt_payload

            exp_ts = int(jwt_payload(token).get("exp") or 0)
        except Exception:
            exp_ts = 0
    if not exp_ts:
        expired = str((record or {}).get("expired") or "").strip()
        if expired:
            try:
                from datetime import datetime, timezone

                exp_ts = int(
                    datetime.fromisoformat(expired.replace("Z", "+00:00")).timestamp()
                )
            except Exception:
                exp_ts = 0
    if not exp_ts:
        return True
    return exp_ts <= time.time() + max(0, int(skew_sec))


def _write_tokens_and_upload(
    *,
    email: str,
    tokens: dict,
    config: dict,
    log: Callable[[str], None],
    method: str,
) -> dict:
    from cpa_xai.schema import DEFAULT_BASE_URL, build_cpa_xai_auth
    from cpa_xai.writer import write_cpa_xai_auth

    out_dir = resolve_cpa_auth_dir(config)
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = build_cpa_xai_auth(
        email=email,
        access_token=tokens["access_token"],
        refresh_token=tokens["refresh_token"],
        id_token=tokens.get("id_token"),
        expires_in=tokens.get("expires_in"),
        base_url=str(config.get("cpa_base_url") or DEFAULT_BASE_URL),
    )
    path = write_cpa_xai_auth(out_dir, payload)
    log(f"[cpa] {method} 已写 {path}")
    result: dict[str, Any] = {
        "ok": True,
        "email": email,
        "path": str(path),
        "method": method,
    }
    hotload_raw = str(config.get("cpa_hotload_dir") or "").strip()
    if result.get("path") and config.get("cpa_copy_to_hotload", False) and hotload_raw:
        try:
            cpa_dir = Path(hotload_raw).expanduser()
            if not cpa_dir.is_absolute():
                cpa_dir = (_REG_DIR / cpa_dir).resolve()
            cpa_dir.mkdir(parents=True, exist_ok=True)
            dst = cpa_dir / path.name
            shutil.copy2(path, dst)
            try:
                os.chmod(dst, 0o600)
            except OSError:
                pass
            result["cpa_path"] = str(dst)
            log(f"[cpa] hotload copy -> {dst}")
        except Exception as e:  # noqa: BLE001
            log(f"[cpa] hotload copy failed: {e}")
            result["cpa_copy_error"] = str(e)
    if config.get("cpa_management_upload_enabled", False):
        try:
            result["cpa_management_upload"] = upload_cpa_auth_file(
                path, config, log_callback=log
            )
        except Exception as exc:  # noqa: BLE001
            log(f"[cpa] management upload failed: {exc}")
            result["cpa_management_upload_error"] = str(exc)
            result["ok"] = False
            result["error"] = f"upload: {exc}"
    return result


def renew_and_push(
    email: str,
    password: str = "",
    sso: str = "",
    *,
    config: dict | None = None,
    log_callback: Callable[[str], None] | None = None,
    allow_browser: bool = True,
) -> dict:
    """Refresh if possible; else SSO protocol remint; else browser remint; then push CPA."""
    cfg = dict(config or {})
    log = log_callback or (lambda m: print(m, flush=True))
    email = (email or "").strip()
    if not email:
        return {"ok": False, "error": "missing email"}
    proxy = resolve_cpa_proxy(cfg)
    auth_dir = resolve_cpa_auth_dir(cfg)
    record: dict = {}
    try:
        from cpa_xai.schema import credential_file_name

        src = auth_dir / credential_file_name(email)
        if src.is_file():
            loaded = json.loads(src.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                record = loaded
    except Exception:
        record = {}

    refresh = str(record.get("refresh_token") or "").strip()
    if refresh:
        try:
            from cpa_xai.oauth_device import refresh_access_token

            log(f"[cpa] 尝试 refresh_token: {email}")
            tr = refresh_access_token(refresh, proxy=proxy or None)
            return _write_tokens_and_upload(
                email=email,
                tokens={
                    "access_token": tr.access_token,
                    "refresh_token": tr.refresh_token,
                    "id_token": tr.id_token,
                    "expires_in": tr.expires_in,
                },
                config=cfg,
                log=log,
                method="refresh",
            )
        except Exception as exc:  # noqa: BLE001
            log(f"[cpa] refresh 失败，改重新登录: {exc}")

    sso_val = (sso or "").strip()
    if sso_val:
        try:
            from cpa_xai.protocol_mint import mint_with_sso_protocol

            log(f"[cpa] 尝试 SSO 协议重登: {email}")
            tokens = mint_with_sso_protocol(
                sso_val,
                proxy=proxy or None,
                log=lambda m: log(f"[cpa] {m}"),
            )
            return _write_tokens_and_upload(
                email=email,
                tokens=tokens,
                config=cfg,
                log=log,
                method="protocol",
            )
        except Exception as exc:  # noqa: BLE001
            log(f"[cpa] 协议重登失败: {exc}")

    if allow_browser and password:
        log(f"[cpa] 改走浏览器重新登录: {email}")
        return export_cpa_xai_for_account(
            email,
            password,
            page=None,
            cookies=sso_cookie_list(sso_val) or None,
            sso=sso_val or None,
            config=cfg,
            log_callback=log,
        )
    return {
        "ok": False,
        "email": email,
        "error": "refresh/协议均失败，且无法浏览器登录（缺 password）",
    }


def _probe_headers(record: dict, token: str, *, cli: bool = False) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/138.0.0.0",
    }
    if cli:
        headers.update(
            {
                "User-Agent": "grok-shell/0.2.93 (linux; x86_64)",
                "x-xai-token-auth": "xai-grok-cli",
                "x-grok-client-identifier": "grok-shell",
                "x-grok-client-version": "0.2.93",
            }
        )
        extra = record.get("headers") if isinstance(record, dict) else None
        if isinstance(extra, dict):
            for k, v in extra.items():
                if v:
                    headers[str(k)] = str(v)
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _pick_hello_model(model_ids: list[str]) -> str:
    for prefer in ("grok-4.6", "grok-4.5", "grok-4"):
        for mid in model_ids:
            if prefer in mid:
                return mid
    return model_ids[0] if model_ids else "grok-4.6"


def _format_upstream(raw: str) -> str:
    text = raw or ""
    try:
        return json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    except Exception:
        return text


def extract_model_ids(payload: Any) -> list[str]:
    items: list[Any] = []
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        raw = payload.get("data")
        if raw is None:
            raw = payload.get("models")
        if isinstance(raw, dict):
            items = list(raw.values())
        elif isinstance(raw, list):
            items = raw
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        mid = ""
        if isinstance(item, str):
            mid = item.strip()
        elif isinstance(item, dict):
            mid = str(item.get("id") or item.get("model") or item.get("name") or "").strip()
        if mid and mid not in seen:
            seen.add(mid)
            out.append(mid)
    return out


def _http_get_json(url: str, headers: dict, proxies, timeout: float) -> tuple[int, Any, str]:
    from curl_cffi import requests as cf_requests

    resp = cf_requests.get(
        url, headers=headers, timeout=timeout, proxies=proxies, impersonate="chrome"
    )
    raw = resp.text or ""
    try:
        payload = resp.json()
    except Exception:
        payload = {}
    return int(resp.status_code), payload, raw


def list_account_models(record: dict, config: dict | None = None, timeout: float = 18.0) -> dict[str, Any]:
    """Models this OIDC token can see on cli-chat-proxy."""
    cfg = config or {}
    email = str((record or {}).get("email") or "").strip()
    token = str((record or {}).get("access_token") or "").strip()
    result: dict[str, Any] = {
        "ok": False,
        "email": email,
        "model_ids": [],
        "status": 0,
        "upstream": "",
        "detail": "",
        "source": "cli-chat-proxy",
    }
    if not token:
        result["detail"] = "本地文件没有 access_token"
        return result
    proxy = resolve_cpa_proxy(cfg)
    proxies = {"http": proxy, "https": proxy} if proxy else None
    base = str(cfg.get("cpa_base_url") or "https://cli-chat-proxy.grok.com/v1").rstrip("/")
    try:
        status, payload, raw = _http_get_json(
            f"{base}/models",
            _probe_headers(record or {}, token, cli=False),
            proxies,
            timeout,
        )
        result["status"] = status
        result["upstream"] = _format_upstream(raw)
        result["model_ids"] = extract_model_ids(payload)
        if status in (401, 403):
            result["detail"] = f"HTTP {status} 凭证已失效"
            return result
        if status < 200 or status >= 300:
            result["detail"] = f"HTTP {status}"
            return result
        result["ok"] = True
        result["detail"] = f"本账号 {len(result['model_ids'])} 个"
        return result
    except Exception as exc:  # noqa: BLE001
        result["detail"] = str(exc)
        result["upstream"] = str(exc)
        return result


def list_gateway_models(config: dict | None = None, timeout: float = 18.0) -> dict[str, Any]:
    """Models exposed by the CPA management instance (full catalog)."""
    cfg = config or {}
    result: dict[str, Any] = {
        "ok": False,
        "model_ids": [],
        "status": 0,
        "upstream": "",
        "detail": "",
        "source": "cpa-gateway",
        "base": "",
    }
    base = resolve_cpa_management_base(cfg)
    key = resolve_cpa_management_key(cfg)
    if not base or not key:
        result["detail"] = "未配置 CPA management，无法拉网关目录"
        return result
    result["base"] = base
    try:
        status, payload, raw = _http_get_json(
            f"{base}/v1/models",
            {"Authorization": f"Bearer {key}", "Accept": "application/json"},
            None,
            timeout,
        )
        result["status"] = status
        result["upstream"] = _format_upstream(raw)
        result["model_ids"] = extract_model_ids(payload)
        if status < 200 or status >= 300:
            result["detail"] = f"网关 HTTP {status}"
            return result
        result["ok"] = True
        result["detail"] = f"网关 {len(result['model_ids'])} 个"
        return result
    except Exception as exc:  # noqa: BLE001
        result["detail"] = str(exc)
        result["upstream"] = str(exc)
        return result


def probe_cpa_hello(record: dict, config: dict | None = None, timeout: float = 45.0) -> dict[str, Any]:
    """Send hello to upstream. Failure marks the account as error."""
    cfg = config or {}
    email = str((record or {}).get("email") or "").strip()
    token = str((record or {}).get("access_token") or "").strip()
    result: dict[str, Any] = {
        "email": email,
        "jwt_expired": access_token_expired(record or {}),
        "live": "error",
        "ok": False,
        "tag": "",
        "status": 0,
        "model_ids": [],
        "model_used": "",
        "upstream": "",
        "detail": "",
    }
    if not token:
        result["tag"] = "error"
        result["detail"] = "本地文件没有 access_token"
        return result

    from curl_cffi import requests as cf_requests

    listed = list_account_models(record, cfg, timeout=min(timeout, 18))
    result["model_ids"] = listed.get("model_ids") or []
    if listed.get("status") in (401, 403):
        result["live"] = "expired"
        result["tag"] = "error"
        result["status"] = int(listed.get("status") or 0)
        result["upstream"] = listed.get("upstream") or ""
        result["detail"] = listed.get("detail") or "凭证已失效"
        return result

    model = _pick_hello_model(result["model_ids"])
    result["model_used"] = model
    proxy = resolve_cpa_proxy(cfg)
    proxies = {"http": proxy, "https": proxy} if proxy else None
    base = str(cfg.get("cpa_base_url") or "https://cli-chat-proxy.grok.com/v1").rstrip("/")
    headers = _probe_headers(record or {}, token, cli=True)
    try:
        resp = cf_requests.post(
            f"{base}/chat/completions",
            headers=headers,
            data=json.dumps(
                {"model": model, "messages": [{"role": "user", "content": "hello"}], "stream": False},
                ensure_ascii=False,
            ).encode("utf-8"),
            timeout=timeout,
            proxies=proxies,
            impersonate="chrome",
        )
        raw = resp.text or ""
        status = int(resp.status_code)
        if status in (404, 405):
            resp = cf_requests.post(
                f"{base}/responses",
                headers=headers,
                data=json.dumps({"model": model, "input": "hello", "stream": False}, ensure_ascii=False).encode("utf-8"),
                timeout=timeout,
                proxies=proxies,
                impersonate="chrome",
            )
            raw = resp.text or ""
            status = int(resp.status_code)
        result["status"] = status
        result["upstream"] = _format_upstream(raw)
        payload: Any = {}
        try:
            payload = json.loads(raw) if raw else {}
        except Exception:
            payload = {}
        err_txt = ""
        if isinstance(payload, dict) and payload.get("error"):
            err_txt = str(payload.get("error"))
        if status < 200 or status >= 300 or err_txt:
            result["ok"] = False
            result["live"] = "error"
            result["tag"] = "error"
            result["detail"] = err_txt or f"hello 失败 HTTP {status}"
            return result
        result["ok"] = True
        result["live"] = "ok"
        result["tag"] = ""
        result["detail"] = f"hello 成功 · {model}"
        return result
    except Exception as exc:  # noqa: BLE001
        result["live"] = "error"
        result["tag"] = "error"
        result["detail"] = str(exc)
        result["upstream"] = str(exc)
        return result


def probe_cpa_record(record: dict, config: dict | None = None, timeout: float = 45.0) -> dict[str, Any]:
    """Back-compat: hello probe used by batch test."""
    return probe_cpa_hello(record, config, timeout=timeout)


def probe_all_cpa_auths(
    config: dict,
    *,
    workers: int = 6,
    log_callback: Callable[[str], None] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Probe every local xai-*.json. Returns {ok, items, summary}."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    log = log_callback or (lambda m: print(m, flush=True))
    files = sorted(resolve_cpa_auth_dir(config).glob("xai-*.json"))
    log(f"[cpa] 开始探测 {len(files)} 个本地凭证")
    items: list[dict[str, Any]] = []

    def _one(path: Path) -> dict[str, Any]:
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            return {
                "email": path.name,
                "path": str(path),
                "ok": False,
                "live": "error",
                "jwt_expired": True,
                "detail": f"读文件失败: {exc}",
            }
        if not isinstance(rec, dict):
            rec = {}
        row = probe_cpa_record(rec, config)
        row["path"] = str(path)
        return row

    workers = max(1, min(int(workers or 6), 12))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_one, src) for src in files]
        for fut in as_completed(futs):
            if cancel and cancel():
                break
            try:
                row = fut.result()
            except Exception as exc:  # noqa: BLE001
                row = {"email": "?", "ok": False, "live": "error", "detail": str(exc)}
            items.append(row)
            mark = "OK" if row.get("ok") else str(row.get("live") or "fail").upper()
            log(f"[cpa] [{mark}] {row.get('email')}: {row.get('detail')}")
    summary = {
        "total": len(items),
        "ok": sum(1 for x in items if x.get("live") == "ok"),
        "expired": sum(1 for x in items if x.get("live") == "expired"),
        "error": sum(1 for x in items if x.get("live") not in ("ok", "expired")),
    }
    log(
        f"[cpa] 探测结束 可用={summary['ok']} 失效={summary['expired']} "
        f"异常={summary['error']} / {summary['total']}"
    )
    return {"ok": summary["expired"] == 0 and summary["error"] == 0, "items": items, "summary": summary}


def list_local_cpa_status(config: dict | None = None) -> list[dict[str, Any]]:
    """Return [{email, path, expired, expired_at}] for local xai-*.json."""
    cfg = config or {}
    rows: list[dict[str, Any]] = []
    for src in sorted(resolve_cpa_auth_dir(cfg).glob("xai-*.json")):
        try:
            rec = json.loads(src.read_text(encoding="utf-8"))
        except Exception:
            rec = {}
        email = str((rec or {}).get("email") or src.name[4:-5]).strip()
        rows.append(
            {
                "email": email,
                "path": str(src),
                "expired": access_token_expired(rec if isinstance(rec, dict) else {}),
                "expired_at": str((rec or {}).get("expired") or ""),
            }
        )
    return rows


def renew_expired_and_push(
    config: dict,
    *,
    only_expired: bool = True,
    allow_browser: bool = True,
    limit: int = 0,
    log_callback: Callable[[str], None] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> dict:
    """Remint expired (or all) local CPA files and upload to management."""
    log = log_callback or (lambda m: print(m, flush=True))
    from cpa_xai.accounts import load_registered_accounts

    by_email = {a.email.lower(): a for a in load_registered_accounts(_REG_DIR)}
    todo: list[tuple[str, str, str]] = []
    skipped = 0
    for item in list_local_cpa_status(config):
        if only_expired and not item.get("expired"):
            skipped += 1
            continue
        email = str(item.get("email") or "").strip()
        if not email:
            continue
        acc = by_email.get(email.lower())
        todo.append((email, acc.password if acc else "", acc.sso if acc else ""))
    if limit and limit > 0:
        todo = todo[:limit]
    log(f"[cpa] 待续期 {len(todo)} 个（跳过未过期 {skipped}）")
    ok_n = 0
    fail_n = 0
    errors: list[str] = []
    methods: dict[str, int] = {}
    for email, password, sso in todo:
        if cancel and cancel():
            log("[cpa] 续期被停止")
            break
        try:
            result = renew_and_push(
                email,
                password,
                sso,
                config=config,
                log_callback=log,
                allow_browser=allow_browser,
            )
            method = str(result.get("method") or ("browser" if result.get("path") else "none"))
            if result.get("path") and not result.get("cpa_management_upload_error"):
                ok_n += 1
                methods[method] = methods.get(method, 0) + 1
            else:
                fail_n += 1
                err = str(result.get("error") or result.get("cpa_management_upload_error") or "unknown")
                errors.append(f"{email}: {err}")
        except Exception as exc:  # noqa: BLE001
            fail_n += 1
            errors.append(f"{email}: {exc}")
            log(f"[cpa] 续期异常 {email}: {exc}")
    log(f"[cpa] 续期结束 ok={ok_n} fail={fail_n} methods={methods}")
    return {
        "ok": fail_n == 0,
        "renewed": ok_n,
        "failed": fail_n,
        "skipped": skipped,
        "methods": methods,
        "errors": errors,
    }


def _ensure_cpa_xai_on_path(tools_dir: str | Path | None = None) -> Path:
    """Put the parent of `cpa_xai` on sys.path. Default: this project root."""
    if tools_dir:
        tools = Path(tools_dir).expanduser().resolve()
    else:
        env = (os.environ.get("API_REVERSE_TOOLS") or "").strip()
        tools = Path(env).expanduser().resolve() if env else _REG_DIR
    # If user pointed at .../cpa_xai itself, use its parent
    if tools.name == "cpa_xai" and (tools / "__init__.py").is_file():
        tools = tools.parent
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    return tools


def export_cookies_from_page(page: Any) -> list[dict]:
    """Best-effort export of cookies from a DrissionPage tab/browser."""
    if page is None:
        return []
    cookies = None
    for getter in (
        lambda: page.cookies(all_domains=True, all_info=True),
        lambda: page.cookies(all_domains=True),
        lambda: page.cookies(),
    ):
        try:
            cookies = getter()
            if cookies:
                break
        except TypeError:
            continue
        except Exception:
            continue
    if not cookies:
        try:
            browser = getattr(page, "browser", None)
            if browser is not None:
                cookies = browser.cookies()
        except Exception:
            cookies = None
    if isinstance(cookies, list):
        return [c for c in cookies if isinstance(c, dict)]
    return []


def export_cpa_xai_for_account(
    email: str,
    password: str,
    *,
    page: Any | None = None,
    cookies: Any | None = None,
    sso: str | None = None,
    config: dict | None = None,
    log_callback: Callable[[str], None] | None = None,
) -> dict:
    """Mint OIDC + write xai-<email>.json under register cpa_auths (and optional CPA auth-dir)."""
    cfg = config or {}
    log = log_callback or (lambda m: print(m, flush=True))

    if not cfg.get("cpa_export_enabled", True):
        log("[cpa] export disabled")
        return {"ok": False, "skipped": True, "reason": "disabled"}

    tools_dir = cfg.get("api_reverse_tools") or cfg.get("cpa_xai_parent") or None
    _ensure_cpa_xai_on_path(tools_dir)

    try:
        from cpa_xai import mint_and_export  # type: ignore
    except Exception as e:  # noqa: BLE001
        log(f"[cpa] import cpa_xai failed: {e}")
        return {"ok": False, "error": f"import: {e}"}

    out_dir = Path(cfg.get("cpa_auth_dir") or _DEFAULT_OUT).expanduser()
    if not out_dir.is_absolute():
        out_dir = (_REG_DIR / out_dir).resolve()

    hotload_raw = (cfg.get("cpa_hotload_dir") or "").strip()
    cpa_dir = Path(hotload_raw).expanduser() if hotload_raw else None
    if cpa_dir and not cpa_dir.is_absolute():
        cpa_dir = (_REG_DIR / cpa_dir).resolve()

    # Priority: cpa_proxy > proxy > env. "direct" explicitly disables all proxies.
    proxy = resolve_cpa_proxy(cfg)
    # Default headed: headless is frequently Cloudflare-blocked on accounts.x.ai
    headless = bool(cfg.get("cpa_headless", False))
    probe = bool(cfg.get("cpa_probe_after_write", True))
    probe_chat = bool(cfg.get("cpa_probe_chat", False))
    timeout = float(cfg.get("cpa_mint_timeout_sec", 240))
    base_url = cfg.get("cpa_base_url") or "https://cli-chat-proxy.grok.com/v1"
    force_standalone = bool(cfg.get("cpa_force_standalone", True))
    cookie_inject = bool(cfg.get("cpa_mint_cookie_inject", True))
    reuse_browser = bool(cfg.get("cpa_mint_browser_reuse", True))
    recycle_every = int(cfg.get("cpa_mint_browser_recycle_every", 15) or 0)

    # cookies: explicit arg > page export > none
    use_cookies = cookies
    if use_cookies is None and cookie_inject and page is not None:
        use_cookies = export_cookies_from_page(page)
    if not cookie_inject:
        use_cookies = None
    else:
        # Always attach SSO cookie clones — register cookies alone often miss accounts.x.ai host
        sso_val = (sso or "").strip()
        if not sso_val and isinstance(use_cookies, list):
            for c in use_cookies:
                if isinstance(c, dict) and c.get("name") in ("sso", "sso-rw") and c.get("value"):
                    sso_val = str(c.get("value"))
                    break
        if sso_val:
            base = list(use_cookies) if isinstance(use_cookies, list) else []
            for name in ("sso", "sso-rw"):
                for dom in (".x.ai", "accounts.x.ai", ".accounts.x.ai", "auth.x.ai", "grok.com", ".grok.com"):
                    base.append({
                        "name": name,
                        "value": sso_val,
                        "domain": dom,
                        "path": "/",
                        "secure": True,
                        "httpOnly": True,
                    })
            use_cookies = base

    out_dir.mkdir(parents=True, exist_ok=True)
    log(
        f"[cpa] mint OIDC for {email} -> {out_dir} proxy={proxy or '(none)'} "
        f"cookies={len(use_cookies) if isinstance(use_cookies, list) else (1 if use_cookies else 0)} "
        f"reuse={reuse_browser}"
    )

    def _log(msg: str) -> None:
        log(f"[cpa] {msg}")

    result = mint_and_export(
        email=email,
        password=password,
        auth_dir=out_dir,
        page=None if force_standalone else page,
        proxy=proxy or None,
        headless=headless,
        base_url=base_url,
        probe=probe,
        probe_chat=probe_chat,
        browser_timeout_sec=timeout,
        force_standalone=force_standalone,
        cookies=use_cookies,
        reuse_browser=reuse_browser,
        recycle_every=recycle_every,
        log=_log,
    )

    if result.get("ok") and result.get("path") and cfg.get("cpa_copy_to_hotload", False) and cpa_dir:
        try:
            cpa_dir.mkdir(parents=True, exist_ok=True)
            src = Path(result["path"])
            dst = cpa_dir / src.name
            shutil.copy2(src, dst)
            os.chmod(dst, 0o600)
            result["cpa_path"] = str(dst)
            log(f"[cpa] hotload copy -> {dst}")
        except Exception as e:  # noqa: BLE001
            log(f"[cpa] hotload copy failed: {e}")
            result["cpa_copy_error"] = str(e)

    # Upload whenever a file was written. Probe failure (e.g. grok-4.5 alias)
    # must not block pushing a valid OIDC record to CPA.
    if result.get("path") and cfg.get("cpa_management_upload_enabled", False):
        try:
            result["cpa_management_upload"] = upload_cpa_auth_file(
                result["path"], cfg, log_callback=log
            )
        except Exception as e:  # noqa: BLE001
            log(f"[cpa] management upload failed: {e}")
            result["cpa_management_upload_error"] = str(e)

    # failure log under register dir
    if not result.get("ok"):
        fail_path = out_dir / "cpa_auth_failed.txt"
        with open(fail_path, "a", encoding="utf-8") as f:
            f.write(f"{email}----{result.get('error') or 'unknown'}----{int(time.time())}\n")
        if cfg.get("cpa_mint_required", False):
            raise RuntimeError(f"CPA mint required but failed: {result.get('error')}")

    return result
