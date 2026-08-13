"""SSO cookie → OIDC tokens via HTTP Device Flow (no browser).

Ported from grok-register-panel sso_to_auth_json.sso_to_token_device_flow.
Used to remint expired CPA files when refresh_token is dead but SSO still works.
"""

from __future__ import annotations

import time
import urllib.parse
from typing import Any, Callable

from .oauth_device import CLIENT_ID, SCOPE
from .schema import jwt_payload

DEVICE_CODE_URL = "https://auth.x.ai/oauth2/device/code"
DEVICE_VERIFY_URL = "https://auth.x.ai/oauth2/device/verify"
DEVICE_APPROVE_URL = "https://auth.x.ai/oauth2/device/approve"
TOKEN_URL = "https://auth.x.ai/oauth2/token"
DEVICE_CODE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
)
GROK_TOKEN_UA = "grok-pager/0.2.93 grok-shell/0.2.93 (linux; x86_64)"

LogFn = Callable[[str], None]


class ProtocolMintError(RuntimeError):
    pass


def _normalize_sso(sso: str) -> str:
    s = (sso or "").strip()
    if s.startswith("sso="):
        s = s[4:].strip()
    return s


def _sso_session(sso: str, proxy: str | None):
    from curl_cffi import requests

    sso = _normalize_sso(sso)
    sess = requests.Session()
    if proxy:
        sess.proxies = {"http": proxy, "https": proxy}
    for domain in (".x.ai", "accounts.x.ai", ".accounts.x.ai", "auth.x.ai", ".grok.com", "grok.com"):
        sess.cookies.set("sso", sso, domain=domain)
        sess.cookies.set("sso-rw", sso, domain=domain)
    return sess


def _principal_id(sso: str) -> str:
    try:
        claims = jwt_payload(_normalize_sso(sso))
    except Exception:
        return ""
    for key in ("sub", "principal_id", "user_id", "uid", "id"):
        val = str(claims.get(key) or "").strip()
        if val:
            return val
    return ""


def _authorized(url: str, body: str) -> bool:
    u = (url or "").lower()
    b = (body or "").lower()
    if "/oauth2/device/done" in u or u.rstrip("/").endswith("/device/done"):
        return True
    return any(
        m in b
        for m in (
            "device authorized",
            "you have authorized",
            "device is authorized",
            "authorization complete",
            "设备已授权",
            "已授权此设备",
        )
    )


def mint_with_sso_protocol(
    sso: str,
    *,
    proxy: str | None = None,
    log: LogFn | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """Return {access_token, refresh_token, id_token, token_type, expires_in}."""
    log = log or (lambda _m: None)
    sso = _normalize_sso(sso)
    if not sso:
        raise ProtocolMintError("sso 为空")

    sess = _sso_session(sso, proxy)
    try:
        try:
            home = sess.get(
                "https://accounts.x.ai/",
                impersonate="chrome",
                timeout=timeout,
                allow_redirects=True,
            )
        except Exception as exc:
            raise ProtocolMintError(f"SSO 探活失败: {exc}") from exc
        final = str(getattr(home, "url", "") or "")
        if "sign-in" in final or "sign-up" in final or int(home.status_code or 0) == 401:
            raise ProtocolMintError("SSO 无效（已跳到登录页）")
        log("protocol: SSO 仍有效")

        try:
            code_resp = sess.post(
                DEVICE_CODE_URL,
                data={"client_id": CLIENT_ID, "scope": SCOPE},
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                    "User-Agent": DEFAULT_UA,
                },
                impersonate="chrome",
                timeout=timeout,
            )
        except Exception as exc:
            raise ProtocolMintError(f"device/code 失败: {exc}") from exc
        if code_resp.status_code < 200 or code_resp.status_code >= 300:
            raise ProtocolMintError(
                f"device/code HTTP {code_resp.status_code}: {(code_resp.text or '')[:180]}"
            )
        device = code_resp.json()
        device_code = str(device.get("device_code") or "").strip()
        user_code = str(device.get("user_code") or "").strip()
        if not device_code or not user_code:
            raise ProtocolMintError(f"device/code 缺字段: {device}")
        interval = max(1, int(device.get("interval") or 2))
        verification = str(
            device.get("verification_uri_complete")
            or device.get("verification_uri")
            or "https://accounts.x.ai/oauth2/device"
        ).strip()
        if "user_code=" not in verification:
            verification = (
                f"{verification}?user_code={urllib.parse.quote(user_code)}"
            )
        log(f"protocol: user_code={user_code}")

        try:
            sess.get(verification, impersonate="chrome", timeout=timeout, allow_redirects=True)
        except Exception as exc:
            log(f"protocol: 打开 verification URL 失败（继续 verify）: {exc}")

        try:
            verify = sess.post(
                DEVICE_VERIFY_URL,
                data={"user_code": user_code},
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
                    "Origin": "https://accounts.x.ai",
                    "Referer": verification,
                    "User-Agent": DEFAULT_UA,
                },
                impersonate="chrome",
                timeout=timeout,
                allow_redirects=True,
            )
        except Exception as exc:
            raise ProtocolMintError(f"device/verify 失败: {exc}") from exc
        verify_url = str(getattr(verify, "url", "") or "")
        if verify.status_code in (401, 403) or "sign-in" in verify_url or "sign-up" in verify_url:
            raise ProtocolMintError(f"device/verify 会话无效 HTTP {verify.status_code}")
        if verify.status_code < 200 or verify.status_code >= 400:
            raise ProtocolMintError(
                f"device/verify HTTP {verify.status_code}: {(verify.text or '')[:180]}"
            )

        if "/oauth2/device/done" not in verify_url.lower():
            principal = _principal_id(sso)
            try:
                approve = sess.post(
                    DEVICE_APPROVE_URL,
                    data={
                        "user_code": user_code,
                        "action": "allow",
                        "principal_type": "User",
                        "principal_id": principal,
                    },
                    headers={
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
                        "Origin": "https://accounts.x.ai",
                        "Referer": verify_url or verification,
                        "User-Agent": DEFAULT_UA,
                    },
                    impersonate="chrome",
                    timeout=timeout,
                    allow_redirects=True,
                )
            except Exception as exc:
                raise ProtocolMintError(f"device/approve 失败: {exc}") from exc
            approve_url = str(getattr(approve, "url", "") or "")
            if approve.status_code in (401, 403) or "sign-in" in approve_url:
                raise ProtocolMintError(f"device/approve 被拒 HTTP {approve.status_code}")
            if approve.status_code < 200 or approve.status_code >= 400:
                raise ProtocolMintError(
                    f"device/approve HTTP {approve.status_code}: {(approve.text or '')[:180]}"
                )
            if not _authorized(approve_url, approve.text or ""):
                raise ProtocolMintError(f"device/approve 未到 done: {approve_url[:160]}")
            log("protocol: approve 已允许")
        else:
            log("protocol: verify 已直接授权")

        deadline = time.time() + 12
        last = ""
        while time.time() < deadline:
            try:
                tok = sess.post(
                    TOKEN_URL,
                    data={
                        "grant_type": DEVICE_CODE_GRANT,
                        "device_code": device_code,
                        "client_id": CLIENT_ID,
                    },
                    headers={
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Accept": "application/json",
                        "User-Agent": GROK_TOKEN_UA,
                    },
                    impersonate="chrome",
                    timeout=8,
                )
                payload = tok.json() if tok.text else {}
            except Exception as exc:
                last = str(exc)
                time.sleep(interval)
                continue
            if not isinstance(payload, dict):
                payload = {}
            if tok.status_code < 300 and payload.get("access_token"):
                refresh = str(payload.get("refresh_token") or "").strip()
                if not refresh:
                    raise ProtocolMintError("token 响应缺少 refresh_token")
                log("protocol: 已拿到 access/refresh token")
                return {
                    "access_token": str(payload["access_token"]).strip(),
                    "refresh_token": refresh,
                    "id_token": (str(payload["id_token"]).strip() if payload.get("id_token") else None),
                    "token_type": str(payload.get("token_type") or "Bearer"),
                    "expires_in": int(payload.get("expires_in") or 21600),
                }
            err = str(payload.get("error") or "")
            last = f"{err} {payload.get('error_description') or ''}".strip()
            if err in ("authorization_pending", "slow_down", "invalid_grant"):
                if err == "slow_down":
                    interval = min(interval + 2, 8)
                time.sleep(interval)
                continue
            raise ProtocolMintError(f"token 轮询失败: {last or tok.status_code}")
        raise ProtocolMintError(f"token 轮询超时: {last}")
    finally:
        try:
            sess.close()
        except Exception:
            pass
