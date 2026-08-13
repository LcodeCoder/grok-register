#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Grok 注册机 - CustomTkinter GUI 版本
整合 DrissionPage_example.py, openai_register.py, batch_open_nsfw.py
"""

import tkinter as tk
import atexit
import base64
import threading
import datetime
import time
import os
import select
import socket
import socketserver
import sys
import queue
import secrets
import struct
import random
import re
import string
import json
import urllib.error
import urllib.parse
import urllib.request

import customtkinter as ctk
from DrissionPage import Chromium, ChromiumOptions
from DrissionPage.errors import PageDisconnectedError
from curl_cffi import requests


def _runtime_dir() -> str:
    """Writable app dir: next to the exe when frozen, else this file's folder."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _bundle_dir() -> str:
    """Read-only bundled assets (PyInstaller _MEIPASS)."""
    meipass = getattr(sys, "_MEIPASS", "")
    if getattr(sys, "frozen", False) and meipass:
        return meipass
    return _runtime_dir()


CONFIG_FILE = os.path.join(_runtime_dir(), "config.json")

DEFAULT_CONFIG = {
    "duckmail_api_key": "",
    "cloudflare_api_base": "",
    "cloudflare_api_key": "",
    "cloudflare_auth_mode": "bearer",
    "cloudflare_path_domains": "/domains",
    "cloudflare_path_accounts": "/accounts",
    "cloudflare_path_token": "/token",
    "cloudflare_path_messages": "/messages",
    "proxy": "http://127.0.0.1:7890",
    "enable_nsfw": True,
    "register_count": 1,
    "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36",
    "grok2api_auto_add_local": True,
    "grok2api_local_token_file": "",
    "grok2api_pool_name": "ssoBasic",
    "grok2api_auto_add_remote": False,
    "grok2api_remote_base": "",
    "grok2api_remote_app_key": "",
    "register_threads": 1,
    "thread_start_interval": 0.8,
    "show_tutorial_on_start": True,
    "legal_ack": False,
    "cloudmail_url": "",
    "cloudmail_admin_email": "",
    "cloudmail_password": "",
    "clash_api_base": "http://127.0.0.1:9097",
    "clash_api_secret": "",
    "clash_group": "",
    "clash_random_enabled": False,
    "clash_random_keyword": "",
}

config = DEFAULT_CONFIG.copy()
_cf_domain_index = 0
# CloudMail 公开 token 单例（多线程共享，避免并发覆盖）
_cloudmail_public_token = None
_cloudmail_public_token_lock = threading.Lock()



# ── 邮箱追踪 ──

_EMAILS_USED_FILE = os.path.join(_runtime_dir(), "emails_used.txt")
_EMAILS_ERROR_FILE = os.path.join(_runtime_dir(), "emails_error.txt")
_email_track_lock = threading.Lock()


def mark_used(email: str, password: str = ""):
    """记录成功注册的邮箱，防止重复使用。"""
    with _email_track_lock:
        with open(_EMAILS_USED_FILE, "a", encoding="utf-8") as f:
            f.write(f"{email}----{password}----ok\n")


def mark_error(email: str, password: str = "", reason: str = ""):
    """记录失败邮箱及原因，避免重试烂邮箱。"""
    with _email_track_lock:
        with open(_EMAILS_ERROR_FILE, "a", encoding="utf-8") as f:
            f.write(f"{email}----{password}----{reason}\n")


def is_email_used(email: str) -> bool:
    """检查邮箱是否已被使用或标记为失败。"""
    email_lower = email.strip().lower()
    for fpath in (_EMAILS_USED_FILE, _EMAILS_ERROR_FILE):
        if os.path.exists(fpath):
            with open(fpath, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#"):
                        parts = line.split("----")
                        if parts and parts[0].strip().lower() == email_lower:
                            return True
    return False


# ── 页面状态快照 ──

# ── CLI / batch performance knobs (register_cli may mutate) ──
PERF_FLAGS = {
    "fast": False,           # scale down human_sleep
    "sleep_scale": 1.0,      # multiply all human_sleep means
    "skip_debug_io": True,   # skip dump_state / take_screenshot (GUI 会卡)
    "cookie_snapshot": False,
    "async_side_effects": True,  # grok2api / cookie snapshot in background
    "browser_reuse": True,   # clear_session instead of quit between accounts
    "browser_recycle_every": 25,  # full quit+recreate after N successful reuses
}

_side_effect_pool = None


def _get_side_effect_pool():
    global _side_effect_pool
    if _side_effect_pool is None:
        from concurrent.futures import ThreadPoolExecutor
        _side_effect_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="sidefx")
    return _side_effect_pool


def configure_perf(**kwargs):
    """Update PERF_FLAGS from CLI. Unknown keys ignored."""
    for k, v in kwargs.items():
        if k in PERF_FLAGS:
            PERF_FLAGS[k] = v


_SCREENSHOT_DIR = os.path.join(_runtime_dir(), "screenshots")


def dump_state(page, tag: str = ""):
    """打印当前页面状态：URL、可见按钮文本、输入框类型。"""
    if PERF_FLAGS.get("skip_debug_io"):
        return
    try:
        info = page.run_js("""() => {
            const btns = [...document.querySelectorAll('button')]
                .map(b => b.innerText.trim())
                .filter(t => t)
                .slice(0, 20);
            const inputs = [...document.querySelectorAll('input,textarea')]
                .map(i => (i.type || 'text') + '/' + (i.placeholder || i.name || ''))
                .slice(0, 15);
            return {url: location.href, btns: btns, inputs: inputs};
        }""")
        if not info:
            print(f"  [state:{tag}] page context not ready (None)")
            return
        print(f"  [state:{tag}] url: {info.get('url', '?')}")
        print(f"  [state:{tag}] btns: {info.get('btns', [])}")
        print(f"  [state:{tag}] inputs: {info.get('inputs', [])}")
    except Exception as e:
        print(f"  [state:{tag}] dump_state err: {e}")


def take_screenshot(page, tag: str = ""):
    """捕获当前页面截图并保存到 screenshots/ 目录。"""
    if PERF_FLAGS.get("skip_debug_io"):
        return
    try:
        os.makedirs(_SCREENSHOT_DIR, exist_ok=True)
        ts = datetime.datetime.now().strftime("%H%M%S")
        path = os.path.join(_SCREENSHOT_DIR, f"{ts}_{tag}.png")
        page.get_screenshot(path=path)
        print(f"  [screenshot] saved: {path}")
    except Exception as e:
        print(f"  [screenshot] err: {e}")


# ── 超时守卫 ──

REGISTER_TIMEOUT = 180  # 单次注册总超时（秒）


class TimeoutError(Exception):
    pass


def check_timeout(start_time: float):
    """检查是否超过总超时时间。"""
    elapsed = time.time() - start_time
    if elapsed > REGISTER_TIMEOUT:
        raise TimeoutError(f"注册超时 ({REGISTER_TIMEOUT}s, 已用 {elapsed:.0f}s)")


# ── 全量 cookie 保存 ──

_COOKIE_DIR = os.path.join(_runtime_dir(), "cookies", "grok")


def save_cookies_snapshot(page, tag: str = "", email: str = ""):
    """保存当前浏览器上下文的全量 cookie 快照。"""
    if not PERF_FLAGS.get("cookie_snapshot", True):
        return
    try:
        browser = _get_browser()
        if not browser:
            return
        os.makedirs(_COOKIE_DIR, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        cookies = browser.cookies()
        data = {
            "ts": ts,
            "tag": tag,
            "email": email,
            "url": page.url if page else "",
            "cookies": cookies,
        }
        path = os.path.join(_COOKIE_DIR, f"full_{ts}_{tag}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        print(f"  [cookies] saved: {path} ({len(cookies)} cookies)")
    except Exception as e:
        print(f"  [cookies] save err: {e}")


# ── .env 加载 ──


def load_env():
    """从 .env 文件加载环境变量（零依赖）。
    只在 os.environ 中尚未设置该 KEY 时填入（真实环境变量优先）。
    """
    env_path = os.path.join(_runtime_dir(), ".env")
    if not os.path.isfile(env_path):
        return
    try:
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = val
    except Exception:
        pass


class RegistrationCancelled(Exception):
    pass


def load_config():
    load_env()
    global config
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            # Allow "// comment" keys in config.example.json / config.json templates.
            if isinstance(loaded, dict):
                loaded = {
                    k: v
                    for k, v in loaded.items()
                    if not (isinstance(k, str) and (k.startswith("//") or k.startswith("#")))
                }
            config = {**DEFAULT_CONFIG, **loaded}
        except Exception:
            config = DEFAULT_CONFIG.copy()
    return config


def save_config():
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=4, ensure_ascii=False)
    except Exception as e:
        print(f"保存配置失败: {e}")


def ensure_stable_python_runtime():
    if getattr(sys, "frozen", False):
        return
    if sys.version_info < (3, 14) or os.environ.get("DPE_REEXEC_DONE") == "1":
        return

    local_app_data = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        os.path.join(local_app_data, "Programs", "Python", "Python312", "python.exe"),
        os.path.join(local_app_data, "Programs", "Python", "Python313", "python.exe"),
    ]

    current_python = os.path.normcase(os.path.abspath(sys.executable))
    for candidate in candidates:
        if not os.path.isfile(candidate):
            continue
        if os.path.normcase(os.path.abspath(candidate)) == current_python:
            return

        print(
            f"[*] 检测到 Python {sys.version.split()[0]}，自动切换到更稳定的解释器: {candidate}"
        )
        env = os.environ.copy()
        env["DPE_REEXEC_DONE"] = "1"
        os.execve(candidate, [candidate, os.path.abspath(__file__), *sys.argv[1:]], env)


def warn_runtime_compatibility():
    if sys.version_info >= (3, 14):
        print(
            "[提示] 当前 Python 为 3.14+；若出现 Mail.tm TLS 异常，建议改用 Python 3.12 或 3.13。"
        )


ensure_stable_python_runtime()
warn_runtime_compatibility()

load_config()

def _turnstile_dir() -> str:
    for root in (_bundle_dir(), _runtime_dir()):
        p = os.path.join(root, "turnstilePatch")
        if os.path.isdir(p):
            return os.path.abspath(p)
    return os.path.abspath(os.path.join(_bundle_dir(), "turnstilePatch"))


EXTENSION_PATH = _turnstile_dir()


DUCKMAIL_API_BASE = "https://api.duckmail.sbs"


def get_proxies():
    proxy = get_registration_proxy()
    if proxy:
        return {"http": proxy, "https": proxy}
    return {}


_registration_proxy_tls = threading.local()


def get_registration_proxy():
    runtime = getattr(_registration_proxy_tls, "proxy", None)
    if runtime:
        return runtime
    return str(config.get("proxy", "") or "").strip()


def _build_resin_sticky_proxy(proxy_url, account):
    from urllib.parse import quote, unquote, urlparse, urlunparse

    parsed = urlparse(proxy_url if "://" in proxy_url else f"http://{proxy_url}")
    if not parsed.hostname or parsed.username is None:
        return proxy_url
    platform = unquote(parsed.username).split(".", 1)[0].strip() or "Default"
    password = unquote(parsed.password or "")
    sticky_username = f"{platform}.{account}"
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    port = f":{parsed.port}" if parsed.port else ""
    credentials = f"{quote(sticky_username, safe='')}:{quote(password, safe='')}@"
    return urlunparse((parsed.scheme or "http", f"{credentials}{host}{port}", "", "", "", ""))


def begin_registration_proxy_session(label=""):
    base_proxy = str(config.get("proxy", "") or "").strip()
    old_proxy = getattr(_registration_proxy_tls, "proxy", "")
    if old_proxy and old_proxy != base_proxy:
        _stop_authenticated_proxy_bridge(old_proxy)

    if not base_proxy or not config.get("resin_sticky_enabled", False):
        _registration_proxy_tls.proxy = base_proxy
        _registration_proxy_tls.account = ""
        return ""

    prefix = re.sub(r"[^A-Za-z0-9_-]+", "_", str(config.get("resin_account_prefix", "grok") or "grok"))
    suffix = re.sub(r"[^A-Za-z0-9_-]+", "_", str(label or "").strip())
    random_part = secrets.token_hex(4)
    account = "_".join(part for part in (prefix, suffix, random_part) if part)
    runtime_proxy = _build_resin_sticky_proxy(base_proxy, account)
    _registration_proxy_tls.proxy = runtime_proxy
    _registration_proxy_tls.account = account
    return account


def get_duckmail_api_key():
    return config.get("duckmail_api_key", "")


def get_cloudflare_api_base():
    return str(config.get("cloudflare_api_base", "") or "").rstrip("/")


def get_cloudflare_api_key():
    return config.get("cloudflare_api_key", "")


def get_cloudflare_auth_mode():
    return str(config.get("cloudflare_auth_mode", "bearer") or "bearer").lower()


def get_cloudflare_path(key, default_path):
    raw = str(config.get(key, default_path) or default_path).strip()
    if not raw.startswith("/"):
        raw = "/" + raw
    return raw


def cloudflare_build_headers(content_type=False):
    headers = {"Content-Type": "application/json"} if content_type else {}
    key = get_cloudflare_api_key()
    mode = get_cloudflare_auth_mode()
    if key:
        if mode == "x-api-key":
            headers["X-API-Key"] = key
        elif mode == "x-custom-auth":
            headers["x-custom-auth"] = key
        elif mode == "x-admin-auth":
            headers["x-admin-auth"] = key
        elif mode != "none":
            headers["Authorization"] = f"Bearer {key}"
    return headers


def cloudflare_apply_auth_params(params=None):
    merged = dict(params or {})
    key = get_cloudflare_api_key()
    mode = get_cloudflare_auth_mode()
    if key and mode == "query-key":
        merged["key"] = key
    return merged


def _pick_list_payload(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        if isinstance(data.get("results"), list):
            return data.get("results")
        if isinstance(data.get("hydra:member"), list):
            return data.get("hydra:member")
        if isinstance(data.get("data"), list):
            return data.get("data")
        if isinstance(data.get("messages"), list):
            return data.get("messages")
        if isinstance(data.get("data"), dict):
            nested = data.get("data")
            if isinstance(nested.get("messages"), list):
                return nested.get("messages")
    return []


def cloudflare_create_temp_address(api_base):
    """适配 cloudflare_temp_email: POST new_address -> {address,jwt}."""
    global _cf_domain_index
    path = get_cloudflare_path("cloudflare_path_accounts", "/api/new_address")
    url = f"{api_base}{path}"
    payload = {}
    try:
        # 在多个域名之间轮换，降低单域偶发不收件导致的失败率
        domains = [x.strip() for x in re.split(r"[,，\s]+", str(config.get("defaultDomains", "") or "")) if x.strip()]
        if domains:
            payload["domain"] = domains[_cf_domain_index % len(domains)]
            _cf_domain_index += 1
            if path.startswith("/admin/"):
                payload["name"] = generate_username(10)
    except Exception:
        pass
    if path.startswith("/admin/") and not payload.get("domain"):
        raise Exception("Cloudflare 管理员创建邮箱需要在 defaultDomains 中配置可用域名")
    resp = http_post(
        url,
        json=payload,
        headers=cloudflare_build_headers(content_type=True),
        params=cloudflare_apply_auth_params(),
    )
    resp.raise_for_status()
    try:
        data = resp.json()
    except Exception:
        raise Exception(f"Cloudflare /api/new_address 返回非JSON: {resp.text[:300]}")
    address = data.get("address")
    jwt = data.get("jwt")
    if not address or not jwt:
        raise Exception(f"Cloudflare /api/new_address 缺少 address/jwt: {data}")
    return address, jwt


def get_user_agent():
    return config.get(
        "user_agent",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36",
    )


def resolve_grok2api_local_token_file():
    configured = str(config.get("grok2api_local_token_file", "") or "").strip()
    if configured:
        return configured
    return r"D:\注册机\3255d5ee6e702db9220a897df64635a1ec9df644\vendor\grok2api\data\token.json"


def _normalize_sso_token(raw_token):
    token = str(raw_token or "").strip()
    if token.startswith("sso="):
        token = token[4:]
    return token


def add_token_to_grok2api_local_pool(raw_token, email="", log_callback=None):
    token = _normalize_sso_token(raw_token)
    if not token:
        return False
    token_file = resolve_grok2api_local_token_file()
    pool_name = str(config.get("grok2api_pool_name", "ssoBasic") or "ssoBasic").strip()
    if not pool_name:
        pool_name = "ssoBasic"
    os.makedirs(os.path.dirname(token_file), exist_ok=True)
    data = {}
    if os.path.exists(token_file):
        try:
            with open(token_file, "r", encoding="utf-8") as f:
                data = json.load(f) or {}
        except Exception:
            data = {}
    if not isinstance(data, dict):
        data = {}
    pool = data.get(pool_name)
    if not isinstance(pool, list):
        pool = []
    existing = set()
    for item in pool:
        if isinstance(item, str):
            existing.add(_normalize_sso_token(item))
        elif isinstance(item, dict):
            existing.add(_normalize_sso_token(item.get("token", "")))
    if token in existing:
        if log_callback:
            log_callback(f"[*] grok2api 本地池已存在 token: {pool_name}")
        return True
    entry = {"token": token, "tags": ["auto-register"], "note": email}
    pool.append(entry)
    data[pool_name] = pool
    with open(token_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    if log_callback:
        log_callback(f"[+] 已写入 grok2api 本地池: {pool_name} ({token_file})")
    return True


def add_token_to_grok2api_remote_pool(raw_token, email="", log_callback=None):
    token = _normalize_sso_token(raw_token)
    if not token:
        return False
    base = str(config.get("grok2api_remote_base", "") or "").strip().rstrip("/")
    app_key = str(os.environ.get("GROK2API_APP_KEY") or config.get("grok2api_remote_app_key", "") or "").strip()
    pool_name = str(config.get("grok2api_pool_name", "ssoBasic") or "ssoBasic").strip() or "ssoBasic"
    if not base or not app_key:
        if log_callback:
            log_callback("[Debug] grok2api 远端未配置 base/app_key，跳过")
        return False
    headers = {"Content-Type": "application/json"}
    query = {"app_key": app_key, "auto_nsfw": "true"}
    pool_map = {"ssoBasic": "basic", "ssoSuper": "super"}
    remote_pool = pool_map.get(pool_name, "basic")
    # 优先使用 add 接口，避免全量覆盖远端池
    try:
        add_payload = {"tokens": [token], "pool": remote_pool, "tags": ["auto-register"]}
        resp_add = http_post(
            f"{base}/tokens/add",
            headers=headers,
            params=query,
            json=add_payload,
            timeout=8,
            proxies={},
        )
        resp_add.raise_for_status()
        if log_callback:
            log_callback(f"[+] 已写入 grok2api 远端池: {pool_name} ({base}/tokens/add)")
        return True
    except Exception as add_exc:
        if log_callback:
            log_callback(f"[Debug] /tokens/add 写入失败，尝试 /tokens 全量模式: {add_exc}")

    # 兜底：旧版全量保存接口
    current = {}
    try:
        resp = http_get(f"{base}/tokens", headers=headers, params=query, timeout=6, proxies={})
        if resp.status_code == 200:
            payload = resp.json()
            current = payload.get("tokens", {}) if isinstance(payload, dict) else {}
    except Exception:
        current = {}
    if not isinstance(current, dict):
        current = {}
    pool = current.get(pool_name)
    if not isinstance(pool, list):
        pool = []
    existing = set()
    for item in pool:
        if isinstance(item, str):
            existing.add(_normalize_sso_token(item))
        elif isinstance(item, dict):
            existing.add(_normalize_sso_token(item.get("token", "")))
    if token not in existing:
        pool.append({"token": token, "tags": ["auto-register"], "note": email})
    current[pool_name] = pool
    resp2 = http_post(f"{base}/tokens", headers=headers, params=query, json=current, timeout=8, proxies={})
    resp2.raise_for_status()
    if log_callback:
        log_callback(f"[+] 已写入 grok2api 远端池: {pool_name} ({base}/tokens)")
    return True


def _add_token_to_grok2api_pools_sync(raw_token, email="", log_callback=None):
    # SSO 账本只写 accounts_cli.txt；不再本地备份 tokens/grok/
    if config.get("grok2api_auto_add_local", True):
        try:
            add_token_to_grok2api_local_pool(raw_token, email=email, log_callback=log_callback)
        except Exception as exc:
            if log_callback:
                log_callback(f"[Debug] 写入 grok2api 本地池失败: {exc}")
    if config.get("grok2api_auto_add_remote", False):
        try:
            add_token_to_grok2api_remote_pool(raw_token, email=email, log_callback=log_callback)
        except Exception as exc:
            if log_callback:
                log_callback(f"[Debug] 写入 grok2api 远端池失败: {exc}")


def add_token_to_grok2api_pools(raw_token, email="", log_callback=None):
    """Push SSO into grok2api pools. Async by default so register path never blocks on dead :8000."""
    if PERF_FLAGS.get("async_side_effects", True):
        def _job():
            try:
                _add_token_to_grok2api_pools_sync(raw_token, email=email, log_callback=log_callback)
            except Exception as exc:
                if log_callback:
                    log_callback(f"[Debug] grok2api side-effect 异常: {exc}")
        try:
            _get_side_effect_pool().submit(_job)
            if log_callback:
                log_callback("[*] grok2api 池写入已异步提交")
            return
        except Exception as exc:
            if log_callback:
                log_callback(f"[Debug] 异步提交失败，同步写入: {exc}")
    _add_token_to_grok2api_pools_sync(raw_token, email=email, log_callback=log_callback)


CHROMIUM_SLIM_FLAGS = [
    "--disable-gpu",
    "--disable-software-rasterizer",
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-images",
    "--mute-audio",
    "--disable-background-networking",
    "--no-first-run",
]


_BROWSER_PROXY_UNSET = object()
_proxy_bridge_cache = {}
_proxy_bridge_lock = threading.Lock()


class _AuthenticatedProxyBridge(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


class _AuthenticatedProxyHandler(socketserver.BaseRequestHandler):
    def handle(self):
        client = self.request
        client.settimeout(20)
        initial = b""
        while b"\r\n\r\n" not in initial and len(initial) < 65536:
            chunk = client.recv(8192)
            if not chunk:
                return
            initial += chunk
        if b"\r\n\r\n" not in initial:
            return

        header, body = initial.split(b"\r\n\r\n", 1)
        lines = header.split(b"\r\n")
        filtered = [
            line for line in lines if not line.lower().startswith(b"proxy-authorization:")
        ]
        filtered.insert(1, self.server.proxy_auth_header)

        upstream = socket.create_connection(self.server.upstream_address, timeout=15)
        try:
            upstream.settimeout(None)
            client.settimeout(None)
            upstream.sendall(b"\r\n".join(filtered) + b"\r\n\r\n" + body)
            sockets = [client, upstream]
            while True:
                readable, _, exceptional = select.select(sockets, [], sockets, 60)
                if exceptional or not readable:
                    return
                for source in readable:
                    data = source.recv(65536)
                    if not data:
                        return
                    target = upstream if source is client else client
                    target.sendall(data)
        finally:
            upstream.close()


def _cleanup_proxy_bridges():
    for server, _thread in list(_proxy_bridge_cache.values()):
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass


atexit.register(_cleanup_proxy_bridges)


def _stop_authenticated_proxy_bridge(proxy_url):
    with _proxy_bridge_lock:
        cached = _proxy_bridge_cache.pop(proxy_url, None)
    if not cached:
        return
    server, _thread = cached
    try:
        server.shutdown()
        server.server_close()
    except Exception:
        pass


def _start_authenticated_proxy_bridge(proxy_url):
    from urllib.parse import unquote, urlparse

    parsed = urlparse(proxy_url if "://" in proxy_url else f"http://{proxy_url}")
    if not parsed.hostname or parsed.username is None:
        return proxy_url
    if (parsed.scheme or "http").lower() != "http":
        raise ValueError("Chromium 认证代理转发目前仅支持 http:// 上游")
    username = unquote(parsed.username)
    password = unquote(parsed.password or "")
    port = parsed.port or 80
    with _proxy_bridge_lock:
        cached = _proxy_bridge_cache.get(proxy_url)
        if cached:
            server, thread = cached
            if thread.is_alive():
                return f"http://127.0.0.1:{server.server_address[1]}"

        server = _AuthenticatedProxyBridge(("127.0.0.1", 0), _AuthenticatedProxyHandler)
        server.upstream_address = (parsed.hostname, port)
        credentials = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        server.proxy_auth_header = f"Proxy-Authorization: Basic {credentials}".encode("ascii")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        _proxy_bridge_cache[proxy_url] = (server, thread)
        return f"http://127.0.0.1:{server.server_address[1]}"


def create_browser_options(proxy_override=_BROWSER_PROXY_UNSET):
    options = ChromiumOptions()
    options.auto_port()
    options.set_timeouts(base=1)
    for flag in CHROMIUM_SLIM_FLAGS:
        options.set_argument(flag)
    if os.path.exists(EXTENSION_PATH):
        options.add_extension(EXTENSION_PATH)
    # Apply config.json "proxy" to Chromium. Without this, only HTTP helpers
    # used get_proxies(); the browser itself fell through to system/env proxy.
    if proxy_override is _BROWSER_PROXY_UNSET:
        proxy = get_registration_proxy()
    else:
        proxy = str(proxy_override or "").strip()
    if proxy:
        try:
            from urllib.parse import urlparse

            u = urlparse(proxy if "://" in proxy else f"http://{proxy}")
            host = u.hostname or ""
            if host:
                port = u.port or (443 if (u.scheme or "http") == "https" else 80)
                scheme = u.scheme or "http"
                if u.username is not None:
                    browser_proxy = _start_authenticated_proxy_bridge(proxy)
                    options.set_argument(f"--proxy-server={browser_proxy}")
                    print(f"  [proxy] Chromium auth bridge -> {host}:{port}")
                else:
                    options.set_argument(f"--proxy-server={scheme}://{host}:{port}")
        except Exception as e:
            print(f"  [proxy] set browser proxy failed: {e}")
    return options


def _build_request_kwargs(**kwargs):
    request_kwargs = dict(kwargs)
    proxies = request_kwargs.pop("proxies", None)
    if proxies is None:
        proxies = get_proxies()
    if proxies:
        request_kwargs["proxies"] = proxies
    request_kwargs.setdefault("timeout", 15)
    return request_kwargs


_TLS_OR_PROXY_MARKERS = (
    "curl: (35)",
    "curl: (56)",
    "curl: (7)",
    "TLS connect error",
    "OPENSSL_internal",
    "Failed to perform",
    "Could not connect to server",
    "Connection refused",
    "Proxy CONNECT aborted",
    "tunnel connection failed",
    "Max retries exceeded",
    "Remote end closed connection",
    "Unexpected EOF",
)


def _is_transport_error(exc):
    err = str(exc)
    if any(mark in err for mark in _TLS_OR_PROXY_MARKERS):
        return True
    return "127.0.0.1 port 789" in err


def _skip_clash_proxy(url):
    """Own mail/CPA APIs should not ride the Clash mixed port."""
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return False
    if host in {"127.0.0.1", "localhost", "::1"}:
        return True
    return host.endswith(".lcode.space") or host == "lcode.space"


class _StdHttpResponse:
    def __init__(self, status, body, headers=None, url=""):
        self.status_code = int(status or 0)
        self.content = body or b""
        self.headers = headers or {}
        self.url = url
        self.text = self.content.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise Exception(f"HTTP {self.status_code}: {self.text[:300]}")


def _stdlib_request(method, url, **kwargs):
    timeout = kwargs.get("timeout", 15)
    headers = dict(kwargs.get("headers") or {})
    params = kwargs.get("params")
    json_body = kwargs.get("json")
    data = kwargs.get("data")
    proxies = kwargs.get("proxies") or {}
    if params:
        qs = urllib.parse.urlencode(params, doseq=True)
        url = f"{url}&{qs}" if "?" in url else f"{url}?{qs}"
    body = None
    if json_body is not None:
        body = json.dumps(json_body).encode("utf-8")
        headers.setdefault("Content-Type", "application/json")
    elif isinstance(data, (bytes, bytearray)):
        body = bytes(data)
    elif isinstance(data, str):
        body = data.encode("utf-8")
    req = urllib.request.Request(url, data=body, method=str(method or "GET").upper(), headers=headers)
    handler_proxies = {k: v for k, v in dict(proxies).items() if v}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(handler_proxies))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return _StdHttpResponse(
                getattr(resp, "status", 200),
                resp.read(),
                dict(resp.headers),
                url,
            )
    except urllib.error.HTTPError as exc:
        return _StdHttpResponse(exc.code, exc.read(), dict(exc.headers or {}), url)


def _http_request(method, url, **kwargs):
    last_exc = None
    explicit = kwargs.pop("proxies") if "proxies" in kwargs else None
    default_proxies = get_proxies()
    # lcode 自家接口走 Cloudflare，stdlib/无指纹会被 403；优先 curl 直连，避开 Clash 随机节点的 TLS 35。
    if explicit is not None:
        engines = [("curl", explicit), ("curl", {}), ("stdlib", explicit), ("stdlib", {})]
    elif _skip_clash_proxy(url):
        engines = [("curl", {}), ("curl", default_proxies), ("stdlib", {}), ("stdlib", default_proxies)]
    else:
        engines = [("curl", default_proxies), ("curl", {}), ("stdlib", default_proxies), ("stdlib", {})]

    seen = set()
    for engine, proxies in engines:
        key = (engine, tuple(sorted((proxies or {}).items())))
        if key in seen:
            continue
        seen.add(key)
        for attempt in range(2):
            try:
                built = _build_request_kwargs(**dict(kwargs, proxies=proxies))
                if engine == "curl":
                    resp = requests.get(url, **built) if method == "GET" else requests.post(url, **built)
                else:
                    resp = _stdlib_request(method, url, **built)
                # Cloudflare 会拦无指纹客户端；换引擎再试
                if engine == "stdlib" and getattr(resp, "status_code", 0) == 403:
                    last_exc = Exception(f"HTTP 403 from stdlib {method} {url}")
                    break
                return resp
            except Exception as exc:
                last_exc = exc
                if not _is_transport_error(exc):
                    raise
                if attempt == 0:
                    time.sleep(0.25)
    if last_exc:
        raise last_exc
    raise Exception(f"{method} {url} failed")


def http_get(url, **kwargs):
    return _http_request("GET", url, **kwargs)


def http_post(url, **kwargs):
    return _http_request("POST", url, **kwargs)


def raise_if_cancelled(cancel_callback=None):
    if cancel_callback and cancel_callback():
        raise RegistrationCancelled("用户停止注册")


def sleep_with_cancel(seconds, cancel_callback=None):
    deadline = time.time() + max(seconds, 0)
    while True:
        raise_if_cancelled(cancel_callback)
        remaining = deadline - time.time()
        if remaining <= 0:
            return
        time.sleep(min(0.2, remaining))


def human_sleep(mean_seconds, cancel_callback=None):
    """高斯分布人类化延迟，sigma=mean*0.3，clamp [mean*0.5, mean*2.0]。

    PERF_FLAGS sleep_scale / fast 可压缩批量注册等待。
    """
    scale = float(PERF_FLAGS.get("sleep_scale", 1.0) or 1.0)
    if PERF_FLAGS.get("fast"):
        scale = min(scale, 0.15)
    mean_seconds = max(0.0, float(mean_seconds) * scale)
    if mean_seconds <= 0.01:
        raise_if_cancelled(cancel_callback)
        return
    try:
        delay = random.gauss(mean_seconds, mean_seconds * 0.3)
    except Exception:
        delay = mean_seconds
    delay = max(mean_seconds * 0.5, min(mean_seconds * 2.0, delay))
    sleep_with_cancel(delay, cancel_callback)



def get_domains(api_key=None):
    headers = {}
    key = api_key or get_duckmail_api_key()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    resp = http_get(f"{DUCKMAIL_API_BASE}/domains", headers=headers)
    resp.raise_for_status()
    return resp.json().get("hydra:member", [])


def create_account(address, password, api_key=None, expires_in=0):
    headers = {"Content-Type": "application/json"}
    key = api_key or get_duckmail_api_key()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    data = {"address": address, "password": password, "expiresIn": expires_in}
    resp = http_post(f"{DUCKMAIL_API_BASE}/accounts", json=data, headers=headers)
    resp.raise_for_status()
    return resp.json()


def get_token(address, password):
    data = {"address": address, "password": password}
    resp = http_post(f"{DUCKMAIL_API_BASE}/token", json=data)
    resp.raise_for_status()
    return resp.json().get("token")


def get_messages(token):
    headers = {"Authorization": f"Bearer {token}"}
    resp = http_get(f"{DUCKMAIL_API_BASE}/messages", headers=headers)
    resp.raise_for_status()
    return resp.json().get("hydra:member", [])


def get_message_detail(token, message_id):
    headers = {"Authorization": f"Bearer {token}"}
    resp = http_get(f"{DUCKMAIL_API_BASE}/messages/{message_id}", headers=headers)
    resp.raise_for_status()
    return resp.json()


def cloudflare_get_domains(api_base, api_key=None):
    headers = cloudflare_build_headers(content_type=False)
    if api_key and "Authorization" in headers:
        headers["Authorization"] = f"Bearer {api_key}"
    if api_key and "X-API-Key" in headers:
        headers["X-API-Key"] = api_key
    path = get_cloudflare_path("cloudflare_path_domains", "/domains")
    params = cloudflare_apply_auth_params()
    resp = http_get(f"{api_base}{path}", headers=headers, params=params)
    resp.raise_for_status()
    return _pick_list_payload(resp.json())


def cloudflare_create_account(api_base, address, password, api_key=None, expires_in=0):
    headers = cloudflare_build_headers(content_type=True)
    if api_key and "Authorization" in headers:
        headers["Authorization"] = f"Bearer {api_key}"
    if api_key and "X-API-Key" in headers:
        headers["X-API-Key"] = api_key
    payload = {"address": address, "password": password, "expiresIn": expires_in}
    path = get_cloudflare_path("cloudflare_path_accounts", "/accounts")
    params = cloudflare_apply_auth_params()
    resp = http_post(f"{api_base}{path}", json=payload, headers=headers, params=params)
    resp.raise_for_status()
    return resp.json()


def cloudflare_get_token(api_base, address, password, api_key=None):
    headers = cloudflare_build_headers(content_type=True)
    if api_key and "Authorization" in headers:
        headers["Authorization"] = f"Bearer {api_key}"
    if api_key and "X-API-Key" in headers:
        headers["X-API-Key"] = api_key
    path = get_cloudflare_path("cloudflare_path_token", "/token")
    resp = http_post(
        f"{api_base}{path}",
        json={"address": address, "password": password},
        headers=headers,
        params=cloudflare_apply_auth_params(),
    )
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, dict):
        if data.get("token"):
            return data.get("token")
        if isinstance(data.get("data"), dict) and data["data"].get("token"):
            return data["data"].get("token")
    return None


def cloudflare_get_messages(api_base, token):
    headers = {"Authorization": f"Bearer {token}"}
    path = get_cloudflare_path("cloudflare_path_messages", "/messages")
    params = {"limit": 20, "offset": 0}
    params = cloudflare_apply_auth_params(params)
    resp = http_get(f"{api_base}{path}", headers=headers, params=params)
    resp.raise_for_status()
    try:
        data = resp.json()
    except Exception:
        raise Exception(f"Cloudflare messages 返回非JSON: {resp.text[:300]}")
    return _pick_list_payload(data)


def cloudflare_get_message_detail(api_base, token, message_id):
    headers = {"Authorization": f"Bearer {token}"}
    candidates = [
        f"{api_base}/api/mail/{message_id}",
        f"{api_base}{get_cloudflare_path('cloudflare_path_messages', '/messages')}/{message_id}",
    ]
    last_err = None
    for url in candidates:
        try:
            resp = http_get(
                url,
                headers=headers,
                params=cloudflare_apply_auth_params(),
            )
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, dict) and isinstance(data.get("data"), dict):
                return data["data"]
            return data
        except Exception as exc:
            last_err = exc
            continue
    raise Exception(f"Cloudflare 获取邮件详情失败: {last_err}")


YYDS_API_BASE = "https://maliapi.215.im/v1"


def get_yyds_api_key():
    return config.get("yyds_api_key", "")


def get_yyds_jwt():
    return config.get("yyds_jwt", "")


def yyds_get_domains(api_key=None, jwt=None):
    key = api_key or get_yyds_api_key()
    token = jwt or get_yyds_jwt()
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    elif key:
        headers["X-API-Key"] = key
    resp = http_get(f"{YYDS_API_BASE}/domains", headers=headers)
    resp.raise_for_status()
    data = resp.json()
    return data.get("data", []) if data.get("success") else []


def yyds_create_account(address=None, domain=None, api_key=None, jwt=None):
    key = api_key or get_yyds_api_key()
    token = jwt or get_yyds_jwt()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    elif key:
        headers["X-API-Key"] = key
    payload = {}
    if address:
        payload["address"] = address
    if domain:
        payload["domain"] = domain
    elif key or token:
        payload["autoDomainStrategy"] = "prefer_owned"
    resp = http_post(f"{YYDS_API_BASE}/accounts", json=payload, headers=headers)
    resp.raise_for_status()
    data = resp.json()
    if data.get("success"):
        return data.get("data", {})
    raise Exception(f"YYDS 创建邮箱失败: {data}")


def yyds_get_token(address, api_key=None, jwt=None):
    key = api_key or get_yyds_api_key()
    token = jwt or get_yyds_jwt()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    elif key:
        headers["X-API-Key"] = key
    resp = http_post(
        f"{YYDS_API_BASE}/token", json={"address": address}, headers=headers
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("success"):
        return data.get("data", {}).get("token")
    raise Exception(f"YYDS 获取token失败: {data}")


def yyds_get_messages(address, token=None, api_key=None, jwt=None):
    key = api_key or get_yyds_api_key()
    temp_token = token or jwt or get_yyds_jwt()
    headers = {}
    if temp_token:
        headers["Authorization"] = f"Bearer {temp_token}"
    elif key:
        headers["X-API-Key"] = key
    resp = http_get(
        f"{YYDS_API_BASE}/messages",
        params={"address": address},
        headers=headers,
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("success"):
        return data.get("data", {}).get("messages", [])
    return []


def yyds_get_message_detail(message_id, token=None, api_key=None, jwt=None):
    key = api_key or get_yyds_api_key()
    temp_token = token or jwt or get_yyds_jwt()
    headers = {}
    if temp_token:
        headers["Authorization"] = f"Bearer {temp_token}"
    elif key:
        headers["X-API-Key"] = key
    resp = http_get(f"{YYDS_API_BASE}/messages/{message_id}", headers=headers)
    resp.raise_for_status()
    data = resp.json()
    if data.get("success"):
        return data.get("data", {})
    raise Exception(f"YYDS 获取邮件详情失败: {data}")


def yyds_generate_username(length=10):
    chars = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(chars) for _ in range(length))


def yyds_pick_domain(api_key=None, jwt=None):
    domains = yyds_get_domains(api_key=api_key, jwt=jwt)
    if not domains:
        raise Exception("YYDS 没有返回任何可用域名")
    private = [d for d in domains if d.get("isVerified") and not d.get("isPublic")]
    if private:
        return private[0]["domain"]
    public = [d for d in domains if d.get("isVerified") and d.get("isPublic")]
    if public:
        return public[0]["domain"]
    verified = [d for d in domains if d.get("isVerified")]
    if verified:
        return verified[0]["domain"]
    raise Exception("YYDS 无已验证域名可用")


def yyds_get_email_and_token(api_key=None, jwt=None):
    key = api_key or get_yyds_api_key()
    token = jwt or get_yyds_jwt()
    if not token and not key:
        raise Exception("YYDS API Key 或 JWT 未配置")
    domain = yyds_pick_domain(api_key=key, jwt=token)
    username = yyds_generate_username(10)
    result = yyds_create_account(
        address=username, domain=domain, api_key=key, jwt=token
    )
    address = result.get("address") or f"{username}@{domain}"
    temp_token = result.get("token")
    if not temp_token:
        temp_token = yyds_get_token(address, api_key=key, jwt=token)
    if not temp_token:
        raise Exception("获取 YYDS token 失败")
    print(f"[*] 已创建 YYDS 邮箱: {address}")
    return address, temp_token


def yyds_get_oai_code(
    token,
    address,
    timeout=180,
    poll_interval=3,
    log_callback=None,
    jwt=None,
    cancel_callback=None,
):
    deadline = time.time() + timeout
    seen_ids = set()
    while time.time() < deadline:
        raise_if_cancelled(cancel_callback)
        try:
            messages = yyds_get_messages(address, token=token, jwt=jwt)
        except Exception as exc:
            if log_callback:
                log_callback(f"[Debug] YYDS 拉取邮件列表失败: {exc}")
            sleep_with_cancel(poll_interval, cancel_callback)
            continue
        for msg in messages:
            msg_id = msg.get("id")
            if not msg_id or msg_id in seen_ids:
                continue
            seen_ids.add(msg_id)
            to_addrs = [t.get("address", "").lower() for t in (msg.get("to") or [])]
            if address.lower() not in to_addrs:
                continue
            try:
                detail = yyds_get_message_detail(msg_id, token=token, jwt=jwt)
            except Exception as exc:
                if log_callback:
                    log_callback(f"[Debug] YYDS 获取邮件详情失败: {exc}")
                continue
            parts = []
            text_body = detail.get("text") or ""
            if text_body:
                parts.append(text_body)
            html_list = detail.get("html") or []
            for h in html_list:
                parts.append(re.sub(r"<[^>]+>", " ", h))
            combined = "\n".join(parts)
            subject = detail.get("subject", "")
            if log_callback:
                log_callback(f"[Debug] YYDS 收到邮件: {subject}")
            code = extract_verification_code(combined, subject)
            if code:
                if log_callback:
                    log_callback(f"[*] YYDS 从邮件中提取到验证码: {code}")
                return code
        sleep_with_cancel(poll_interval, cancel_callback)
    raise Exception(f"YYDS 在 {timeout}s 内未收到验证码邮件")


def generate_username(length=10):
    chars = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(chars) for _ in range(length))


def pick_domain(api_key=None):
    domains = get_domains(api_key=api_key)
    if not domains:
        raise Exception("DuckMail 没有返回任何可用域名")
    private = [d for d in domains if d.get("ownerId")]
    verified_private = [d for d in private if d.get("isVerified")]
    if verified_private:
        return verified_private[0]["domain"]
    public = [d for d in domains if d.get("isVerified")]
    if public:
        return public[0]["domain"]
    raise Exception("DuckMail 无已验证域名可用")


# ──────────────────────── CloudMail (maillab/cloud-mail) ────────────────────────
# API 前缀: /api/（所有接口均挂载在 /api/ 下）
# 认证格式: Authorization: <token>（不带 Bearer 前缀）
# 公开 token 通过 /api/public/genToken 获取（需管理员账号）

def get_cloudmail_url():
    return str(os.environ.get("CLOUDMAIL_URL") or config.get("cloudmail_url", "") or "").rstrip("/")


def get_cloudmail_password():
    return os.environ.get("CLOUDMAIL_PASSWORD") or config.get("cloudmail_password", "")


def get_cloudmail_admin_email():
    return str(os.environ.get("CLOUDMAIL_ADMIN_EMAIL") or config.get("cloudmail_admin_email", "") or "").strip()


def cloudmail_login(url, email, password):
    """POST /api/login -> JWT string"""
    resp = http_post(
        f"{url}/api/login",
        json={"email": email, "password": password},
        headers={"Content-Type": "application/json"},
    )
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, dict) and data.get("code") == 200:
        token_data = data.get("data", {})
        if isinstance(token_data, dict):
            jwt = token_data.get("token")
            if jwt:
                return jwt
    raise Exception(f"CloudMail 登录失败: {str(data)[:200]}")


def cloudmail_register(url, email, password, turnstile_token=""):
    """POST /api/register -> 注册用户+账号"""
    payload = {"email": email, "password": password}
    if turnstile_token:
        payload["token"] = turnstile_token
    resp = http_post(
        f"{url}/api/register",
        json=payload,
        headers={"Content-Type": "application/json"},
    )
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, dict) and data.get("code") != 200:
        raise Exception(f"CloudMail 注册失败: {data.get('message', str(data))}")
    return data


def cloudmail_gen_public_token(url, admin_email, admin_password):
    """POST /api/public/genToken -> 公开 API token (UUID)"""
    resp = http_post(
        f"{url}/api/public/genToken",
        json={"email": admin_email, "password": admin_password},
        headers={"Content-Type": "application/json"},
        proxies={},
    )
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, dict) and data.get("code") == 200:
        token_data = data.get("data", {})
        if isinstance(token_data, dict):
            return token_data.get("token")
    raise Exception(f"CloudMail 获取公开 token 失败: {str(data)[:200]}")


def cloudmail_public_email_list(url, public_token, to_email="", size=20):
    """POST /api/public/emailList -> 公开邮件查询（需公开 token，Authorization: <token>）"""
    payload = {"size": size}
    if to_email:
        payload["toEmail"] = to_email
    resp = http_post(
        f"{url}/api/public/emailList",
        json=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": public_token,
        },
        proxies={},
    )
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, dict):
        if data.get("code") == 200:
            return data.get("data", [])
        raise Exception(f"CloudMail 邮件查询失败: {data.get('message', str(data))}")
    return []


def _cloudmail_get_shared_token(force_refresh=False):
    """获取或刷新共享的公开 token（线程安全单例）"""
    global _cloudmail_public_token
    with _cloudmail_public_token_lock:
        if _cloudmail_public_token and not force_refresh:
            return _cloudmail_public_token
        url = get_cloudmail_url()
        admin_email = get_cloudmail_admin_email()
        admin_password = get_cloudmail_password()
        if not url or not admin_email or not admin_password:
            raise Exception("CloudMail 配置不完整")
        token = cloudmail_gen_public_token(url, admin_email, admin_password)
        if not token:
            raise Exception("CloudMail 公开 token 为空")
        _cloudmail_public_token = token
        return token


def cloudmail_get_oai_code(
    dev_token,
    email,
    timeout=300,
    poll_interval=None,
    log_callback=None,
    cancel_callback=None,
    resend_callback=None,
):
    # 使用配置的 mail_poll_interval，默认 0.3s
    if poll_interval is None:
        poll_interval = max(0.1, float(config.get("mail_poll_interval", 0.3) or 0.3))
    url = get_cloudmail_url()
    if not url:
        raise Exception("CloudMail URL 未配置")
    # 获取共享公开 token（所有线程共用同一个，避免并发覆盖）
    try:
        public_token = _cloudmail_get_shared_token()
    except Exception as exc:
        raise Exception(f"CloudMail 获取公开 token 失败: {exc}")
    if log_callback:
        log_callback("[Debug] CloudMail 公开 token 获取成功")
    deadline = time.time() + timeout
    seen_attempts = {}
    next_resend_at = time.time() + 60
    while time.time() < deadline:
        raise_if_cancelled(cancel_callback)
        if resend_callback and time.time() >= next_resend_at:
            try:
                resend_callback()
                if log_callback:
                    log_callback("[*] 已触发重新发送验证码")
            except Exception as exc:
                if log_callback:
                    log_callback(f"[Debug] 触发重发验证码失败: {exc}")
            next_resend_at = time.time() + 60
        # 统一使用 poll_interval（0.3s 短轮询，无需前加速）
        current_interval = poll_interval
        # 用完整邮箱地址查询（公开 API 的 toEmail 需要完整地址）
        try:
            messages = cloudmail_public_email_list(url, public_token, to_email=email, size=20)
        except Exception as exc:
            err_msg = str(exc)
            if log_callback:
                log_callback(f"[Debug] CloudMail 邮件查询失败: {err_msg}")
            # token 失效时，刷新共享 token（加锁，多线程只刷新一次）
            if "token" in err_msg.lower() or "401" in err_msg:
                try:
                    public_token = _cloudmail_get_shared_token(force_refresh=True)
                    if log_callback:
                        log_callback("[Debug] CloudMail 公开 token 已刷新")
                except Exception:
                    pass
            sleep_with_cancel(current_interval, cancel_callback)
            continue
        if log_callback:
            log_callback(f"[Debug] CloudMail 本轮邮件数量: {len(messages)}")
        for msg in messages:
            msg_id = msg.get("emailId") or msg.get("id") or msg.get("messageId")
            if not msg_id:
                continue
            attempt = int(seen_attempts.get(msg_id, 0))
            if attempt >= 5:
                continue
            seen_attempts[msg_id] = attempt + 1
            # 提取邮件内容（公开接口返回 content 字段，为完整 HTML）
            parts = []
            for field in ("content", "text", "textContent", "text_content", "body", "snippet", "intro"):
                value = msg.get(field)
                if isinstance(value, str) and value.strip():
                    parts.append(value)
            html_val = msg.get("html") or msg.get("htmlContent") or msg.get("html_content")
            if isinstance(html_val, str):
                parts.append(re.sub(r"<[^>]+>", " ", html_val))
            elif isinstance(html_val, list):
                for h in html_val:
                    if isinstance(h, str):
                        parts.append(re.sub(r"<[^>]+>", " ", h))
            subject = str(msg.get("subject", "") or "")
            combined = "\n".join(parts)
            if log_callback:
                log_callback(f"[Debug] CloudMail 收到邮件: {subject}")
            code = extract_verification_code(combined, subject)
            if code:
                if log_callback:
                    log_callback(f"[*] CloudMail 从邮件中提取到验证码: {code}")
                return code
            elif log_callback:
                log_callback(f"[Debug] 邮件已解析但未提取到验证码 id={msg_id} attempt={seen_attempts[msg_id]}")
        sleep_with_cancel(current_interval, cancel_callback)
    raise Exception(f"CloudMail 在 {timeout}s 内未收到验证码邮件")


# ──────────────────────── 公共邮箱工具 ────────────────────────

def get_email_provider():
    return config.get("email_provider", "duckmail")


def get_email_and_token(api_key=None):
    provider = get_email_provider()
    if provider == "yyds":
        return yyds_get_email_and_token(api_key=api_key, jwt=get_yyds_jwt())
    if provider == "cloudmail":
        # CloudMail catch-all 模式：直接生成随机邮箱，无需注册
        # Cloudflare Email Routing 会自动将所有该域名的邮件路由到 Worker
        # 支持英文逗号、中文逗号、空格分隔
        raw = str(config.get("defaultDomains", "") or "")
        domains = [x.strip() for x in re.split(r"[,，\s]+", raw) if x.strip()]
        if not domains:
            raise Exception("CloudMail 需要在 defaultDomains 中配置可用域名")
        global _cf_domain_index
        domain = domains[_cf_domain_index % len(domains)]
        _cf_domain_index += 1
        username = generate_username(10)
        address = f"{username}@{domain}"
        # 返回占位 token（实际不用于邮件查询，邮件查询走公开 API）
        return address, "cloudmail_catch_all"
    if provider == "cloudflare":
        api_base = get_cloudflare_api_base()
        if not api_base:
            raise Exception("Cloudflare API Base 未配置")
        try:
            # cloudflare_temp_email 专用模式
            return cloudflare_create_temp_address(api_base)
        except Exception as primary_exc:
            # 兜底回退到 Mail.tm 风格
            key = api_key or get_cloudflare_api_key()
            domains = cloudflare_get_domains(api_base, api_key=key)
            if not domains:
                raise Exception(f"Cloudflare 创建邮箱失败: {primary_exc}")
            verified = [d for d in domains if d.get("isVerified")]
            target = verified[0] if verified else domains[0]
            domain = target.get("domain")
            if not domain:
                raise Exception("Cloudflare 域名数据格式错误，缺少 domain 字段")
            username = generate_username(10)
            address = f"{username}@{domain}"
            password = secrets.token_urlsafe(12)
            cloudflare_create_account(
                api_base, address, password, api_key=key, expires_in=0
            )
            token = cloudflare_get_token(api_base, address, password, api_key=key)
            if not token:
                raise Exception("获取 Cloudflare 邮箱 token 失败")
            return address, token
    key = api_key or get_duckmail_api_key()
    domain = pick_domain(api_key=key)
    username = generate_username(10)
    address = f"{username}@{domain}"
    password = secrets.token_urlsafe(12)
    create_account(address, password, api_key=key, expires_in=0)
    token = get_token(address, password)
    if not token:
        raise Exception("获取 DuckMail token 失败")
    return address, token


def get_oai_code(
    dev_token,
    email,
    timeout=180,
    poll_interval=3,
    log_callback=None,
    cancel_callback=None,
    resend_callback=None,
):
    provider = get_email_provider()
    if provider == "yyds":
        return yyds_get_oai_code(
            dev_token,
            email,
            timeout=timeout,
            poll_interval=poll_interval,
            log_callback=log_callback,
            jwt=get_yyds_jwt(),
            cancel_callback=cancel_callback,
        )
    if provider == "cloudmail":
        return cloudmail_get_oai_code(
            dev_token,
            email,
            timeout=timeout,
            poll_interval=poll_interval,
            log_callback=log_callback,
            cancel_callback=cancel_callback,
            resend_callback=resend_callback,
        )
    if provider == "cloudflare":
        return cloudflare_get_oai_code(
            dev_token,
            email,
            timeout=timeout,
            poll_interval=poll_interval,
            log_callback=log_callback,
            cancel_callback=cancel_callback,
            resend_callback=resend_callback,
        )
    return duckmail_get_oai_code(
        dev_token,
        email,
        timeout=timeout,
        poll_interval=poll_interval,
        log_callback=log_callback,
        cancel_callback=cancel_callback,
    )


def extract_verification_code(text, subject=""):
    if subject:
        match = re.search(r"^([A-Z0-9]{3}-[A-Z0-9]{3})\s+xAI", subject, re.IGNORECASE)
        if match:
            return match.group(1)
    match = re.search(r"\b([A-Z0-9]{3}-[A-Z0-9]{3})\b", text, re.IGNORECASE)
    if match:
        return match.group(1)
    patterns = [
        r"verification\s+code[:\s]+(\d{4,8})",
        r"your\s+code[:\s]+(\d{4,8})",
        r"confirm(?:ation)?\s+code[:\s]+(\d{4,8})",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1)
    return None


def duckmail_get_oai_code(
    dev_token,
    email,
    timeout=180,
    poll_interval=3,
    log_callback=None,
    cancel_callback=None,
):
    deadline = time.time() + timeout
    seen_ids = set()
    while time.time() < deadline:
        raise_if_cancelled(cancel_callback)
        try:
            messages = get_messages(dev_token)
        except Exception as exc:
            if log_callback:
                log_callback(f"[Debug] 拉取邮件列表失败: {exc}")
            sleep_with_cancel(poll_interval, cancel_callback)
            continue
        for msg in messages:
            msg_id = msg.get("id") or msg.get("msgid")
            if not msg_id or msg_id in seen_ids:
                continue
            seen_ids.add(msg_id)
            recipients = [t.get("address", "").lower() for t in (msg.get("to") or [])]
            if email.lower() not in recipients:
                continue
            try:
                detail = get_message_detail(dev_token, msg_id)
            except Exception as exc:
                if log_callback:
                    log_callback(f"[Debug] 获取邮件详情失败: {exc}")
                continue
            parts = []
            text_body = detail.get("text") or ""
            if text_body:
                parts.append(text_body)
            html_list = detail.get("html") or []
            for h in html_list:
                parts.append(re.sub(r"<[^>]+>", " ", h))
            combined = "\n".join(parts)
            subject = detail.get("subject", "")
            if log_callback:
                log_callback(f"[Debug] 收到邮件: {subject}")
            code = extract_verification_code(combined, subject)
            if code:
                if log_callback:
                    log_callback(f"[*] 从邮件中提取到验证码: {code}")
                return code
        sleep_with_cancel(poll_interval, cancel_callback)
    raise Exception(f"在 {timeout}s 内未收到验证码邮件")


def cloudflare_get_oai_code(
    dev_token,
    email,
    timeout=180,
    poll_interval=3,
    log_callback=None,
    cancel_callback=None,
    resend_callback=None,
):
    api_base = get_cloudflare_api_base()
    if not api_base:
        raise Exception("Cloudflare API Base 未配置")
    deadline = time.time() + timeout
    # 同一封邮件正文可能延迟可读，允许多次重试解析，避免偶发漏码
    seen_attempts = {}
    next_resend_at = time.time() + 35
    while time.time() < deadline:
        raise_if_cancelled(cancel_callback)
        if resend_callback and time.time() >= next_resend_at:
            try:
                resend_callback()
                if log_callback:
                    log_callback("[*] 已触发重新发送验证码")
            except Exception as exc:
                if log_callback:
                    log_callback(f"[Debug] 触发重发验证码失败: {exc}")
            next_resend_at = time.time() + 35
        try:
            messages = cloudflare_get_messages(api_base, dev_token)
        except Exception as exc:
            if log_callback:
                log_callback(f"[Debug] Cloudflare 拉取邮件列表失败: {exc}")
            sleep_with_cancel(poll_interval, cancel_callback)
            continue
        if log_callback:
            log_callback(f"[Debug] Cloudflare 本轮邮件数量: {len(messages)}")

        for msg in messages:
            msg_id = msg.get("id") or msg.get("msgid")
            if not msg_id:
                continue
            attempt = int(seen_attempts.get(msg_id, 0))
            if attempt >= 5:
                continue
            seen_attempts[msg_id] = attempt + 1
            recipients = [t.get("address", "").lower() for t in (msg.get("to") or [])]
            msg_addr = str(msg.get("address", "")).lower()
            # 优先匹配目标邮箱；若结构不一致也允许继续解析，避免接口字段漂移导致漏码
            address_matched = True
            if recipients:
                address_matched = email.lower() in recipients
            elif msg_addr:
                address_matched = msg_addr == email.lower()
            if not address_matched and log_callback:
                log_callback(f"[Debug] 跳过疑似非目标邮件 id={msg_id} address={msg_addr} to={recipients}")
                continue
            parts = []
            # 先直接从列表项取内容，避免 detail 接口差异导致漏码
            for field in ("text", "raw", "content", "intro", "body", "snippet"):
                value = msg.get(field)
                if isinstance(value, str) and value.strip():
                    parts.append(value)
            html_list = msg.get("html") or []
            if isinstance(html_list, str):
                html_list = [html_list]
            for h in html_list:
                parts.append(re.sub(r"<[^>]+>", " ", h))
            subject = str(msg.get("subject", "") or "")
            combined = "\n".join(parts)
            # 再尝试 detail 接口补全内容
            try:
                detail = cloudflare_get_message_detail(api_base, dev_token, msg_id)
                for field in ("text", "raw", "content", "intro", "body", "snippet"):
                    value = detail.get(field)
                    if isinstance(value, str) and value.strip():
                        combined += "\n" + value
                html_list2 = detail.get("html") or []
                if isinstance(html_list2, str):
                    html_list2 = [html_list2]
                for h in html_list2:
                    combined += "\n" + re.sub(r"<[^>]+>", " ", h)
                if not subject:
                    subject = str(detail.get("subject", "") or "")
            except Exception as exc:
                if log_callback:
                    log_callback(f"[Debug] Cloudflare detail接口失败，改用列表内容解析: {exc}")
            if log_callback:
                log_callback(f"[Debug] Cloudflare 收到邮件: {subject}")
            code = extract_verification_code(combined, subject)
            if code:
                if log_callback:
                    log_callback(f"[*] Cloudflare 从邮件中提取到验证码: {code}")
                return code
            elif log_callback:
                log_callback(f"[Debug] 邮件已解析但未提取到验证码 id={msg_id} attempt={seen_attempts[msg_id]}")
        sleep_with_cancel(poll_interval, cancel_callback)
    raise Exception(f"Cloudflare 在 {timeout}s 内未收到验证码邮件")


def generate_random_birthdate():
    import datetime as dt

    today = dt.date.today()
    age = random.randint(20, 40)
    birth_year = today.year - age
    birth_month = random.randint(1, 12)
    birth_day = random.randint(1, 28)
    return f"{birth_year}-{birth_month:02d}-{birth_day:02d}T16:00:00.000Z"


def set_birth_date(session, log_callback=None):
    url = "https://grok.com/rest/auth/set-birth-date"
    new_headers = {
        "content-type": "application/json",
        "origin": "https://grok.com",
        "referer": "https://grok.com/",
    }
    payload = {"birthDate": generate_random_birthdate()}
    try:
        res = session.post(url, json=payload, headers=new_headers, timeout=15)
        if log_callback:
            log_callback(
                f"[Debug] set_birth_date status: {res.status_code}, body: {res.text[:200]}"
            )
        return res.status_code == 200
    except Exception as e:
        if log_callback:
            log_callback(f"[set_birth_date] 异常: {e}")
        return False


def set_tos_accepted(session, log_callback=None):
    url = "https://accounts.x.ai/auth_mgmt.AuthManagement/SetTosAcceptedVersion"
    payload = struct.pack("B", (2 << 3) | 0) + struct.pack("B", 1)
    data = b"\x00" + struct.pack(">I", len(payload)) + payload
    new_headers = {
        "content-type": "application/grpc-web+proto",
        "x-grpc-web": "1",
        "x-user-agent": "connect-es/2.1.1",
        "origin": "https://accounts.x.ai",
        "referer": "https://accounts.x.ai/accept-tos",
    }
    try:
        res = session.post(url, data=data, headers=new_headers, timeout=15)
        if log_callback:
            log_callback(f"[Debug] set_tos_accepted status: {res.status_code}")
        return res.status_code == 200
    except Exception as e:
        if log_callback:
            log_callback(f"[set_tos_accepted] 异常: {e}")
        return False


def encode_grpc_nsfw_settings():
    field1_content = bytes([0x10, 0x01])
    field1 = bytes([0x0A, len(field1_content)]) + field1_content
    nsfw_string = b"always_show_nsfw_content"
    field2_inner = bytes([0x0A, len(nsfw_string)]) + nsfw_string
    field2 = bytes([0x12, len(field2_inner)]) + field2_inner
    payload = field1 + field2
    return b"\x00" + struct.pack(">I", len(payload)) + payload


def update_nsfw_settings(session, log_callback=None):
    url = "https://grok.com/auth_mgmt.AuthManagement/UpdateUserFeatureControls"
    data = encode_grpc_nsfw_settings()
    new_headers = {
        "content-type": "application/grpc-web+proto",
        "x-grpc-web": "1",
        "origin": "https://grok.com",
        "referer": "https://grok.com/",
    }
    try:
        res = session.post(url, data=data, headers=new_headers, timeout=15)
        if log_callback:
            log_callback(f"[Debug] update_nsfw status: {res.status_code}")
        return res.status_code == 200
    except Exception as e:
        if log_callback:
            log_callback(f"[update_nsfw] 异常: {e}")
        return False


def enable_nsfw_for_token(token, cf_clearance="", log_callback=None):
    proxies = get_proxies()
    user_agent = get_user_agent()
    try:
        with requests.Session(impersonate="chrome120", proxies=proxies) as session:
            session.headers.update(
                {
                    "user-agent": user_agent,
                    "cookie": f"sso={token}; sso-rw={token}; cf_clearance={cf_clearance}",
                }
            )
            if not set_tos_accepted(session, log_callback):
                return False, "set_tos_accepted 失败!"
            if not set_birth_date(session, log_callback):
                return False, "set_birth_date 失败!"
            if not update_nsfw_settings(session, log_callback):
                return False, "update_nsfw_settings 失败!"
            return True, "成功开启NSFW"
    except Exception as e:
        return False, f"异常: {str(e)}"


SIGNUP_URL = "https://accounts.x.ai/sign-up?redirect=grok-com"

_thread_ctx = threading.local()

from tab_pool import TabPool


def _get_browser():
    return TabPool.get_browser()


def _set_browser(value):
    pass  # TabPool 管理 browser，外部 setter 为 no-op


def _get_page():
    if TabPool.get_browser() is None:
        return None
    return TabPool.get_tab()


def _set_page(value):
    pass  # TabPool 管理 tab，外部 setter 为 no-op


def start_browser(log_callback=None):
    last_exc = None
    for attempt in range(1, 5):
        try:
            TabPool.init(create_browser_options, log_callback=log_callback)
            page = TabPool.get_tab()
            if log_callback and attempt > 1:
                log_callback(f"[*] 浏览器第 {attempt} 次启动成功")
            return TabPool.get_browser(), page
        except Exception as exc:
            last_exc = exc
            if log_callback:
                log_callback(f"[Debug] 浏览器启动失败(第{attempt}/4次): {exc}")
            # 每线程独立浏览器，shutdown 只影响当前线程
            try:
                TabPool.release_tab()
            except Exception:
                pass
            human_sleep(min(1.5 * attempt, 4))
    raise Exception(f"浏览器启动失败，已重试4次: {last_exc}")


def stop_browser():
    """Quit current-thread Chromium (full process exit + del_data)."""
    TabPool.release_tab()


def prepare_browser_for_next_account(log_callback=None, force_recycle: bool = False):
    """Between accounts: clear session (reuse) or full recycle.

    Returns (browser, page).
    """
    reuse = bool(PERF_FLAGS.get("browser_reuse", True)) and not force_recycle
    every = int(PERF_FLAGS.get("browser_recycle_every", 25) or 25)
    served = TabPool.served_count()
    if reuse and TabPool.get_browser() is not None and (every <= 0 or served < every):
        if TabPool.clear_session(log_callback=log_callback):
            TabPool.mark_served()
            return TabPool.get_browser(), _get_page()
    # full recycle
    if log_callback:
        log_callback(f"[*] 浏览器完整回收（reuse={reuse}, served={served}, every={every}）")
    TabPool.release_tab()
    return start_browser(log_callback=log_callback)


def shutdown_browser():
    """Quit all tracked Chromium instances."""
    TabPool.shutdown()


def restart_browser(log_callback=None):
    TabPool.release_tab()
    return start_browser(log_callback=log_callback)


def refresh_active_page():
    if TabPool.get_browser() is None:
        restart_browser()
    try:
        browser = TabPool.get_browser()
        tabs = browser.tab_ids
        if tabs:
            page = browser.get_tab(tabs[-1])
        else:
            page = browser.new_tab()
        page.refresh()
        TabPool.sync_tab()
    except Exception:
        restart_browser()
    return _get_page()


def click_email_signup_button(timeout=10, log_callback=None, cancel_callback=None):
    page = _get_page()
    deadline = time.time() + timeout
    while time.time() < deadline:
        raise_if_cancelled(cancel_callback)
        if log_callback:
            log_callback("[Debug] 尝试查找“使用邮箱注册”按钮...")

        clicked = page.run_js(r"""
const candidates = Array.from(document.querySelectorAll('button, a, [role="button"]'));
const target = candidates.find((node) => {
    const text = (node.innerText || node.textContent || '').replace(/\s+/g, '');
    const lower = text.toLowerCase();
    return (
        text.includes('使用邮箱注册') ||
        lower.includes('signupwithemail') ||
        lower.includes('continuewithemail') ||
        lower.includes('email')
    );
});
if (!target) {
    return false;
}
target.click();
return true;
        """)

        if clicked:
            if log_callback:
                log_callback("[*] 已点击「使用邮箱注册」按钮")
            human_sleep(2, cancel_callback)
            return True

        if log_callback:
            current_url = page.url if page else "none"
            log_callback(f"[Debug] 当前URL: {current_url}")

        human_sleep(1, cancel_callback)

    if log_callback:
        page_html = page.html[:500] if page else "no page"
        log_callback(f"[Debug] 页面内容片段: {page_html}")

    raise Exception("未找到「使用邮箱注册」按钮")


def open_signup_page(log_callback=None, cancel_callback=None):
    browser = _get_browser()
    page = _get_page()
    raise_if_cancelled(cancel_callback)
    if browser is None:
        browser, page = start_browser()
        if log_callback:
            log_callback("[*] 浏览器已启动")
    try:
        page = _get_page()
        page.get(SIGNUP_URL)
    except Exception as e:
        if log_callback:
            log_callback(f"[Debug] 打开URL异常: {e}")
        try:
            TabPool.release_tab()
            page = _get_page()
            page.get(SIGNUP_URL)
        except Exception as e2:
            if log_callback:
                log_callback(f"[Debug] 创建新标签页异常: {e2}")
            restart_browser()
            page = _get_page()
            page.get(SIGNUP_URL)
    page.wait.doc_loaded()
    dump_state(page, "signup-loaded")
    take_screenshot(page, "signup")
    human_sleep(2, cancel_callback)
    if log_callback:
        log_callback(f"[*] 当前URL: {page.url}")
    click_email_signup_button(
        log_callback=log_callback, cancel_callback=cancel_callback
    )
    dump_state(page, "after-email-signup-click")


def has_profile_form(log_callback=None):
    page = refresh_active_page()
    try:
        return bool(
            page.run_js(
                """
const givenInput = document.querySelector('input[data-testid="givenName"], input[name="givenName"], input[autocomplete="given-name"]');
const familyInput = document.querySelector('input[data-testid="familyName"], input[name="familyName"], input[autocomplete="family-name"]');
const passwordInput = document.querySelector('input[data-testid="password"], input[name="password"], input[type="password"]');
return !!(givenInput && familyInput && passwordInput);
            """
            )
        )
    except Exception:
        return False


def fill_email_and_submit(timeout=15, log_callback=None, cancel_callback=None):
    page = _get_page()
    raise_if_cancelled(cancel_callback)
    check_timeout(time.time())
    email, dev_token = get_email_and_token()
    if not email or not dev_token:
        raise Exception("获取邮箱失败")
    if log_callback:
        log_callback(f"[*] 已创建邮箱: {email}")
    deadline = time.time() + timeout
    while time.time() < deadline:
        raise_if_cancelled(cancel_callback)
        filled = page.run_js(
            """
const email = arguments[0];
function isVisible(node) {
    if (!node) return false;
    const style = window.getComputedStyle(node);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    const rect = node.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
}
const input = Array.from(document.querySelectorAll('input[data-testid="email"], input[name="email"], input[type="email"], input[autocomplete="email"]')).find((node) => isVisible(node) && !node.disabled && !node.readOnly) || null;
if (!input) return 'not-ready';
input.focus(); input.click();
// 清空并设置值
const valueSetter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
const tracker = input._valueTracker;
if (tracker) tracker.setValue('');
if (valueSetter) valueSetter.call(input, email); else input.value = email;
// 完整事件序列，确保 React 受控组件同步
input.dispatchEvent(new Event('focus', { bubbles: true }));
input.dispatchEvent(new InputEvent('beforeinput', { bubbles: true, data: email, inputType: 'insertText' }));
input.dispatchEvent(new InputEvent('input', { bubbles: true, data: email, inputType: 'insertText' }));
input.dispatchEvent(new Event('change', { bubbles: true }));
input.dispatchEvent(new Event('blur', { bubbles: true }));
// 验证：值已写入即可（不依赖 checkValidity，部分站点自定义校验会导致误判）
const current = (input.value || '').trim();
if (current === email) return 'filled';
// 兜底：尝试逐字符输入
input.value = '';
input.dispatchEvent(new Event('input', { bubbles: true }));
for (const ch of email) {
    input.dispatchEvent(new KeyboardEvent('keydown', { key: ch, bubbles: true }));
    input.value += ch;
    input.dispatchEvent(new InputEvent('input', { bubbles: true, data: ch, inputType: 'insertText' }));
    input.dispatchEvent(new KeyboardEvent('keyup', { key: ch, bubbles: true }));
}
input.dispatchEvent(new Event('change', { bubbles: true }));
if ((input.value || '').trim() === email) return 'filled';
return input.value;
            """,
            email,
        )
        if filled == "not-ready":
            human_sleep(0.5, cancel_callback)
            continue
        if filled != "filled":
            if log_callback:
                log_callback(f"[Debug] 邮箱输入框已出现，但写入失败: {filled}")
            human_sleep(0.5, cancel_callback)
            continue
        human_sleep(0.8, cancel_callback)
        clicked = page.run_js(
            r"""
function isVisible(node) {
    if (!node) return false;
    const style = window.getComputedStyle(node);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    const rect = node.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
}
const input = Array.from(document.querySelectorAll('input[data-testid="email"], input[name="email"], input[type="email"], input[autocomplete="email"]')).find((node) => isVisible(node) && !node.disabled && !node.readOnly) || null;
if (!input || !input.checkValidity() || !(input.value || '').trim()) return false;
const buttons = Array.from(document.querySelectorAll('button[type="submit"], button')).filter((node) => isVisible(node) && !node.disabled && node.getAttribute('aria-disabled') !== 'true');
const submitButton = buttons.find((node) => {
    const text = (node.innerText || node.textContent || '').replace(/\s+/g, '');
    const lower = text.toLowerCase();
    return (
        text === '注册' ||
        text.includes('注册') ||
        lower.includes('sign up') ||
        lower.includes('continue') ||
        lower.includes('next')
    );
});
if (!submitButton || submitButton.disabled) return false;
submitButton.click();
return true;
            """
        )
        if clicked:
            if log_callback:
                log_callback(f"[*] 已填写邮箱并点击注册: {email}")
            dump_state(page, "email-submitted")
            take_screenshot(page, "email-submitted")
            return email, dev_token
        human_sleep(0.5, cancel_callback)
    raise Exception("未找到邮箱输入框或注册按钮")


def fill_code_and_submit(email, dev_token, timeout=180, log_callback=None, cancel_callback=None):
    page = _get_page()
    check_timeout(time.time())
    dump_state(page, "wait-code")
    take_screenshot(page, "wait-code")
    def _resend_code():
        page.run_js(
            r"""
const nodes = Array.from(document.querySelectorAll('button, a, [role="button"]'));
const target = nodes.find((node) => {
  const t = (node.innerText || node.textContent || '').replace(/\s+/g, '').toLowerCase();
  return t.includes('重新发送') || t.includes('resend') || t.includes('再次发送');
});
if (target && !target.disabled) { target.click(); return true; }
return false;
            """
        )

    code = get_oai_code(
        dev_token,
        email,
        log_callback=log_callback,
        cancel_callback=cancel_callback,
        resend_callback=_resend_code,
    )
    if not code:
        raise Exception("获取验证码失败")
    clean_code = str(code).replace("-", "").strip()
    deadline = time.time() + timeout

    while time.time() < deadline:
        raise_if_cancelled(cancel_callback)
        filled = page.run_js(
            """
const code = String(arguments[0] || '').trim();
if (!code) return 'empty-code';

function isVisible(node) {
    if (!node) return false;
    const style = window.getComputedStyle(node);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    const rect = node.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
}

function setInputValue(input, value) {
    const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
    const tracker = input._valueTracker;
    if (tracker) tracker.setValue('');
    if (nativeSetter) nativeSetter.call(input, value);
    else input.value = value;
    input.dispatchEvent(new InputEvent('beforeinput', { bubbles: true, data: value, inputType: 'insertText' }));
    input.dispatchEvent(new InputEvent('input', { bubbles: true, data: value, inputType: 'insertText' }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
}

const aggregate = Array.from(document.querySelectorAll(
  'input[data-input-otp=\"true\"], input[name=\"code\"], input[autocomplete=\"one-time-code\"], input[inputmode=\"numeric\"], input[inputmode=\"text\"]'
)).find((node) => isVisible(node) && !node.disabled && !node.readOnly && Number(node.maxLength || 6) > 1);

if (aggregate) {
    aggregate.focus();
    aggregate.click();
    setInputValue(aggregate, code);
    return String(aggregate.value || '').replace(/\\s+/g, '') ? 'filled-aggregate' : 'aggregate-failed';
}

const otpBoxes = Array.from(document.querySelectorAll('input')).filter((node) => {
    if (!isVisible(node) || node.disabled || node.readOnly) return false;
    const maxLength = Number(node.maxLength || 0);
    const ac = String(node.autocomplete || '').toLowerCase();
    return maxLength === 1 || ac === 'one-time-code';
});

if (otpBoxes.length >= code.length) {
    for (let i = 0; i < code.length; i += 1) {
        const ch = code[i] || '';
        const box = otpBoxes[i];
        box.focus();
        box.click();
        setInputValue(box, ch);
        box.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, key: ch }));
        box.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true, key: ch }));
    }
    const merged = otpBoxes.slice(0, code.length).map((x) => String(x.value || '').trim()).join('');
    return merged.length ? 'filled-boxes' : 'boxes-failed';
}

return 'not-ready';
            """,
            clean_code,
        )

        if filled == "not-ready":
            human_sleep(0.5, cancel_callback)
            continue
        if "failed" in str(filled):
            if log_callback:
                log_callback(f"[Debug] 验证码填写失败: {filled}")
            human_sleep(0.5, cancel_callback)
            continue

        clicked = page.run_js(
            r"""
function isVisible(node) {
    if (!node) return false;
    const style = window.getComputedStyle(node);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    const rect = node.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
}

const buttons = Array.from(document.querySelectorAll('button[type=\"submit\"], button')).filter((node) => {
    return isVisible(node) && !node.disabled && node.getAttribute('aria-disabled') !== 'true';
});

const btn = buttons.find((node) => {
    const t = (node.innerText || node.textContent || '').replace(/\\s+/g, '').toLowerCase();
    return (
        t.includes('确认邮箱') ||
        t.includes('继续') ||
        t.includes('下一步') ||
        t.includes('confirm') ||
        t.includes('continue') ||
        t.includes('next')
    );
});

if (!btn) return 'no-button';
btn.focus();
btn.click();
return 'clicked';
            """
        )

        if clicked == "clicked" or clicked == "no-button":
            if log_callback:
                log_callback(f"[*] 已填写验证码并提交: {code}")
            human_sleep(1.5, cancel_callback)
            return code

        human_sleep(0.5, cancel_callback)

    raise Exception("验证码已获取，但自动填写/提交失败")


def getTurnstileToken(log_callback=None, cancel_callback=None):
    page = _get_page()
    if page is None:
        raise Exception("页面未就绪，无法执行 Turnstile")

    try:
        page.run_js(
            "try { if (window.turnstile && typeof turnstile.reset === 'function') turnstile.reset(); } catch(e) {}"
        )
    except Exception:
        pass

    for _ in range(0, 20):
        raise_if_cancelled(cancel_callback)
        try:
            token = page.run_js(
                """
try {
  const byInput = String((document.querySelector('input[name="cf-turnstile-response"]') || {}).value || '').trim();
  if (byInput) return byInput;
  if (window.turnstile && typeof turnstile.getResponse === 'function') {
    return String(turnstile.getResponse() || '').trim();
  }
  return '';
} catch(e) { return ''; }
                """
            )
            token = str(token or "").strip()
            if len(token) >= 80:
                if log_callback:
                    log_callback(f"[*] Turnstile 已通过，token长度={len(token)}")
                return token

            challenge_input = page.ele("@name=cf-turnstile-response")
            if challenge_input:
                wrapper = challenge_input.parent()
                iframe = None
                try:
                    iframe = wrapper.shadow_root.ele("tag:iframe")
                except Exception:
                    iframe = None
                if iframe:
                    try:
                        iframe.run_js(
                            """
window.dtp = 1;
function getRandomInt(min, max) { return Math.floor(Math.random() * (max - min + 1)) + min; }
let sx = getRandomInt(800, 1200);
let sy = getRandomInt(400, 700);
Object.defineProperty(MouseEvent.prototype, 'screenX', { value: sx });
Object.defineProperty(MouseEvent.prototype, 'screenY', { value: sy });
                            """
                        )
                    except Exception:
                        pass
                    try:
                        body_sr = iframe.ele("tag:body").shadow_root
                        btn = body_sr.ele("tag:input")
                        if btn:
                            btn.click()
                    except Exception:
                        pass
            else:
                # 兜底：尝试触发页面上可见的 Turnstile 容器
                page.run_js(
                    """
const nodes = Array.from(document.querySelectorAll('div,span,iframe')).filter((n) => {
  const txt = (n.className || '') + ' ' + (n.id || '') + ' ' + (n.getAttribute?.('src') || '');
  return String(txt).toLowerCase().includes('turnstile');
});
if (nodes.length && typeof nodes[0].click === 'function') nodes[0].click();
                    """
                )
        except Exception:
            pass
        human_sleep(1, cancel_callback)

    raise Exception("Turnstile 获取 token 失败")


def build_profile():
    given_name_pool = [
        "Neo", "Ethan", "Liam", "Noah", "Lucas", "Mason", "Ryan", "Leo",
        "Owen", "Aiden", "Elio", "Aron", "Ivan", "Nolan", "Evan", "Kai",
        "Caleb", "Adam", "Ezra", "Miles", "Logan", "Carter", "Hunter", "Jason",
        "Brian", "Dylan", "Alex", "Colin", "Blake", "Gavin", "Henry", "Julian",
        "Kevin", "Louis", "Marcus", "Nathan", "Oscar", "Peter", "Quinn", "Robin",
        "Simon", "Tristan", "Victor", "Wesley", "Xavier", "Yuri", "Zane", "Felix",
        "Aaron", "Damian",
    ]
    family_name_pool = [
        "Lin", "Wang", "Zhao", "Liu", "Chen", "Zhang", "Xu", "Sun",
        "Guo", "He", "Yang", "Wu", "Zhou", "Tang", "Qin", "Shi",
        "Fang", "Peng", "Cao", "Deng", "Fan", "Fu", "Gao", "Han",
        "Hu", "Jiang", "Kong", "Lu", "Ma", "Nie", "Pan", "Qiao",
        "Ren", "Shao", "Tian", "Xie", "Yan", "Yao", "Yu", "Zeng",
        "Bai", "Duan", "Hou", "Jin", "Kang", "Luo", "Mao", "Song",
        "Wei", "Xiong",
    ]
    given_name = random.choice(given_name_pool)
    family_name = random.choice(family_name_pool)
    password = "N" + secrets.token_hex(4) + "!a7#" + secrets.token_urlsafe(6)
    return given_name, family_name, password


def fill_profile_and_submit(timeout=120, log_callback=None, cancel_callback=None):
    page = _get_page()
    check_timeout(time.time())
    dump_state(page, "profile-form")
    take_screenshot(page, "profile-form")
    given_name, family_name, password = build_profile()
    # 预热 Turnstile：等 2 秒让 iframe 初始化，插件会自动点击 checkbox
    if log_callback:
        log_callback("[*] 预热 Turnstile...")
    human_sleep(2, cancel_callback)
    deadline = time.time() + timeout
    form_filled_once = False
    wait_cf_since = None
    last_cf_retry_at = 0.0

    while time.time() < deadline:
        raise_if_cancelled(cancel_callback)
        if not form_filled_once:
            filled = page.run_js(
                """
const givenName = arguments[0];
const familyName = arguments[1];
const password = arguments[2];

function isVisible(node) {
    if (!node) return false;
    const style = window.getComputedStyle(node);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    const rect = node.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
}

function pickInput(selector) {
    return Array.from(document.querySelectorAll(selector)).find((node) => {
        return isVisible(node) && !node.disabled && !node.readOnly;
    }) || null;
}

function setInputValue(input, value) {
    if (!input) return false;
    input.focus();
    input.click();
    const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
    const tracker = input._valueTracker;
    if (tracker) tracker.setValue('');
    if (nativeSetter) nativeSetter.call(input, value);
    else input.value = value;
    input.dispatchEvent(new InputEvent('beforeinput', { bubbles: true, data: value, inputType: 'insertText' }));
    input.dispatchEvent(new InputEvent('input', { bubbles: true, data: value, inputType: 'insertText' }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
    input.blur();
    return String(input.value || '').trim() === String(value || '').trim();
}

const givenInput = pickInput('input[data-testid="givenName"], input[name="givenName"], input[autocomplete="given-name"], input[aria-label*="名"]');
const familyInput = pickInput('input[data-testid="familyName"], input[name="familyName"], input[autocomplete="family-name"], input[aria-label*="姓"]');
const passwordInput = pickInput('input[data-testid="password"], input[name="password"], input[type="password"], input[autocomplete="new-password"]');

if (!givenInput || !familyInput || !passwordInput) return 'not-ready';

const ok1 = setInputValue(givenInput, givenName);
const ok2 = setInputValue(familyInput, familyName);
const ok3 = setInputValue(passwordInput, password);

if (!ok1 || !ok2 || !ok3) return 'fill-failed';

const buttons = Array.from(document.querySelectorAll('button[type="submit"], button')).filter((node) => {
    return isVisible(node) && !node.disabled && node.getAttribute('aria-disabled') !== 'true';
});
const submitBtn = buttons.find((node) => {
    const t = (node.innerText || node.textContent || '').replace(/\\s+/g, '').toLowerCase();
    return t.includes('完成注册') || t.includes('创建账户') || t.includes('sign up') || t.includes('createaccount');
});

// 必须等待 Cloudflare 校验通过后再提交
const cfInput = document.querySelector('input[name="cf-turnstile-response"]');
const cfPresent = !!cfInput
  || !!document.querySelector('iframe[src*="turnstile"], div.cf-turnstile, [data-sitekey], script[src*="turnstile"]');
if (cfPresent) {
    const token = String((cfInput && cfInput.value) || '').trim();
    const solvedByToken = token.length >= 80;
    if (!solvedByToken) return 'wait-cloudflare:' + token.length;
}

if (submitBtn) {
    return 'ready-to-submit';
}
return 'filled-no-submit';
            """,
                given_name,
                family_name,
                password,
            )

            if isinstance(filled, str) and filled.startswith("wait-cloudflare"):
                form_filled_once = True
                if log_callback:
                    token_len = filled.split(":", 1)[1] if ":" in filled else "0"
                    log_callback(f"[*] 资料已填写，等待 Cloudflare 人机验证通过... 当前token长度={token_len}")
                now = time.time()
                if wait_cf_since is None:
                    wait_cf_since = now
                # 卡住后自动二次复用 Turnstile 组件
                if now - wait_cf_since >= 12 and now - last_cf_retry_at >= 8:
                    if log_callback:
                        log_callback("[*] Cloudflare 验证卡住，开始二次复用 Turnstile...")
                    try:
                        token = getTurnstileToken(log_callback=log_callback, cancel_callback=cancel_callback)
                        if token:
                            synced = page.run_js(
                                """
const token = String(arguments[0] || '').trim();
const cfInput = document.querySelector('input[name="cf-turnstile-response"]');
if (!cfInput || !token) return false;
const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
if (nativeSetter) nativeSetter.call(cfInput, token);
else cfInput.value = token;
cfInput.dispatchEvent(new Event('input', { bubbles: true }));
cfInput.dispatchEvent(new Event('change', { bubbles: true }));
return String(cfInput.value || '').trim().length;
                                """,
                                token,
                            )
                            if log_callback:
                                log_callback(f"[*] Turnstile 二次复用完成，回填长度={synced}")
                    except Exception as cf_exc:
                        if log_callback:
                            log_callback(f"[Debug] Turnstile 二次复用失败: {cf_exc}")
                    last_cf_retry_at = now
                human_sleep(0.8, cancel_callback)
                continue

            if filled in ("ready-to-submit", "filled-no-submit"):
                form_filled_once = True
            elif filled == "fill-failed" and log_callback:
                log_callback("[Debug] 资料输入失败，重试中...")
                human_sleep(0.5, cancel_callback)
                continue
            elif filled == "not-ready":
                human_sleep(0.5, cancel_callback)
                continue

        submit_state = page.run_js(
            r"""
function isVisible(node) {
    if (!node) return false;
    const style = window.getComputedStyle(node);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    const rect = node.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
}

const cfInput = document.querySelector('input[name="cf-turnstile-response"]');
const cfPresent = !!cfInput
  || !!document.querySelector('iframe[src*="turnstile"], div.cf-turnstile, [data-sitekey], script[src*="turnstile"]');
if (cfPresent) {
    const token = String((cfInput && cfInput.value) || '').trim();
    const solvedByToken = token.length >= 80;
    if (!solvedByToken) return 'wait-cloudflare:' + token.length;
}

const buttons = Array.from(document.querySelectorAll('button[type="submit"], button')).filter((node) => {
    return isVisible(node) && !node.disabled && node.getAttribute('aria-disabled') !== 'true';
});
const submitBtn = buttons.find((node) => {
    const t = (node.innerText || node.textContent || '').replace(/\s+/g, '').toLowerCase();
    return t.includes('完成注册') || t.includes('创建账户') || t.includes('sign up') || t.includes('createaccount');
});
if (!submitBtn) return 'no-submit-button';
submitBtn.focus();
submitBtn.click();
return 'submitted';
            """
        )

        if isinstance(submit_state, str) and submit_state.startswith("wait-cloudflare"):
            if log_callback:
                token_len = submit_state.split(":", 1)[1] if ":" in submit_state else "0"
                log_callback(f"[*] 等待 Cloudflare 人机验证通过后再提交... 当前token长度={token_len}")
            now = time.time()
            if wait_cf_since is None:
                wait_cf_since = now
            if now - wait_cf_since >= 12 and now - last_cf_retry_at >= 8:
                if log_callback:
                    log_callback("[*] 提交前仍卡住，自动再次复用 Turnstile...")
                try:
                    token = getTurnstileToken(log_callback=log_callback, cancel_callback=cancel_callback)
                    if token:
                        synced = page.run_js(
                            """
const token = String(arguments[0] || '').trim();
const cfInput = document.querySelector('input[name="cf-turnstile-response"]');
if (!cfInput || !token) return false;
const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
if (nativeSetter) nativeSetter.call(cfInput, token);
else cfInput.value = token;
cfInput.dispatchEvent(new Event('input', { bubbles: true }));
cfInput.dispatchEvent(new Event('change', { bubbles: true }));
return String(cfInput.value || '').trim().length;
                            """,
                            token,
                        )
                        if log_callback:
                            log_callback(f"[*] Turnstile 二次复用完成，回填长度={synced}")
                except Exception as cf_exc:
                    if log_callback:
                        log_callback(f"[Debug] Turnstile 二次复用失败: {cf_exc}")
                last_cf_retry_at = now
            human_sleep(0.8, cancel_callback)
            continue

        if submit_state == "submitted":
            if log_callback:
                log_callback(f"[*] 已填写注册资料并提交: {given_name} {family_name}")
            return {"given_name": given_name, "family_name": family_name, "password": password}
        wait_cf_since = None
        if submit_state == "no-submit-button" and log_callback:
            log_callback("[Debug] 未找到提交按钮，继续等待页面稳定...")

        human_sleep(0.5, cancel_callback)

    raise Exception("最终注册页资料填写失败")


# ── NSFW 自动开启（从 AaronL725 移植） ──


def generate_random_birthdate():
    """生成随机生日（20-40 岁）。"""
    import datetime as dt
    today = dt.date.today()
    age = random.randint(20, 40)
    birth_year = today.year - age
    birth_month = random.randint(1, 12)
    birth_day = random.randint(1, 28)
    return f"{birth_year}-{birth_month:02d}-{birth_day:02d}T16:00:00.000Z"


def set_birth_date(session, log_callback=None):
    """设置生日。"""
    url = "https://grok.com/rest/auth/set-birth-date"
    new_headers = {
        "content-type": "application/json",
        "origin": "https://grok.com",
        "referer": "https://grok.com/",
    }
    payload = {"birthDate": generate_random_birthdate()}
    try:
        res = session.post(url, json=payload, headers=new_headers, timeout=15)
        if log_callback:
            log_callback(f"[Debug] set_birth_date status: {res.status_code}")
        if 200 <= res.status_code < 300:
            return True, "ok"
        return False, f"set_birth_date HTTP {res.status_code}"
    except Exception as e:
        if log_callback:
            log_callback(f"[set_birth_date] 异常: {e}")
        return False, f"set_birth_date 异常: {e}"


def set_tos_accepted(session, log_callback=None):
    """同意 TOS。"""
    url = "https://accounts.x.ai/auth_mgmt.AuthManagement/SetTosAcceptedVersion"
    payload = struct.pack("B", (2 << 3) | 0) + struct.pack("B", 1)
    data = b"\x00" + struct.pack(">I", len(payload)) + payload
    new_headers = {
        "content-type": "application/grpc-web+proto",
        "x-grpc-web": "1",
        "x-user-agent": "connect-es/2.1.1",
        "origin": "https://accounts.x.ai",
        "referer": "https://accounts.x.ai/accept-tos",
    }
    try:
        res = session.post(url, data=data, headers=new_headers, timeout=15)
        if log_callback:
            log_callback(f"[Debug] set_tos_accepted status: {res.status_code}")
        if 200 <= res.status_code < 300:
            return True, "ok"
        return False, f"set_tos_accepted HTTP {res.status_code}"
    except Exception as e:
        if log_callback:
            log_callback(f"[set_tos_accepted] 异常: {e}")
        return False, f"set_tos_accepted 异常: {e}"


def encode_grpc_nsfw_settings():
    """编码 NSFW 设置 gRPC 请求体。"""
    field1_content = bytes([0x10, 0x01])
    field1 = bytes([0x0A, len(field1_content)]) + field1_content
    nsfw_string = b"always_show_nsfw_content"
    field2_inner = bytes([0x0A, len(nsfw_string)]) + nsfw_string
    field2 = bytes([0x12, len(field2_inner)]) + field2_inner
    payload = field1 + field2
    return b"\x00" + struct.pack(">I", len(payload)) + payload


def update_nsfw_settings(session, log_callback=None):
    """更新 NSFW 设置。"""
    url = "https://grok.com/auth_mgmt.AuthManagement/UpdateUserFeatureControls"
    data = encode_grpc_nsfw_settings()
    new_headers = {
        "content-type": "application/grpc-web+proto",
        "x-grpc-web": "1",
        "origin": "https://grok.com",
        "referer": "https://grok.com/",
    }
    try:
        res = session.post(url, data=data, headers=new_headers, timeout=15)
        if log_callback:
            log_callback(f"[Debug] update_nsfw status: {res.status_code}")
        if 200 <= res.status_code < 300:
            return True, "ok"
        return False, f"update_nsfw_settings HTTP {res.status_code}"
    except Exception as e:
        if log_callback:
            log_callback(f"[update_nsfw] 异常: {e}")
        return False, f"update_nsfw_settings 异常: {e}"


def enable_nsfw(sso_cookie, log_callback=None):
    """使用 sso cookie 自动开启 NSFW（生日 + TOS + NSFW 设置）。"""
    from curl_cffi import requests as cf_requests
    session = cf_requests.Session()
    session.cookies.set("sso", sso_cookie, domain="grok.com")
    session.cookies.set("sso", sso_cookie, domain="accounts.x.ai")

    results = {}

    # 1. 设置生日
    ok, msg = set_birth_date(session, log_callback=log_callback)
    results["set_birth_date"] = {"ok": ok, "msg": msg}

    # 2. 同意 TOS
    ok, msg = set_tos_accepted(session, log_callback=log_callback)
    results["set_tos_accepted"] = {"ok": ok, "msg": msg}

    # 3. 开启 NSFW
    ok, msg = update_nsfw_settings(session, log_callback=log_callback)
    results["update_nsfw_settings"] = {"ok": ok, "msg": msg}

    if log_callback:
        all_ok = all(r["ok"] for r in results.values())
        log_callback(f"[*] NSFW 设置: {'全部成功' if all_ok else results}")

    return results


# ── wait_for_sso_cookie ──


def wait_for_sso_cookie(timeout=120, log_callback=None, cancel_callback=None):
    deadline = time.time() + timeout
    last_seen_names = set()
    last_submit_retry = 0.0
    last_cf_retry_at = 0.0

    while time.time() < deadline:
        raise_if_cancelled(cancel_callback)
        try:
            page = _get_page()
            if page is None:
                human_sleep(1, cancel_callback)
                continue

            # 仍停留在“完成注册”页时，若 Cloudflare 已通过，周期性重试点击提交
            now = time.time()
            if now - last_submit_retry >= 2.5:
                retried = page.run_js(
                    r"""
function isVisible(node) {
    if (!node) return false;
    const style = window.getComputedStyle(node);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    const rect = node.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
}
const titleHit = !!Array.from(document.querySelectorAll('h1,h2,div,span')).find((el) => {
    const t = (el.textContent || '').replace(/\s+/g, '');
    return t.includes('完成注册');
});
if (!titleHit) return 'not-final-page';

const cfInput = document.querySelector('input[name="cf-turnstile-response"]');
const cfPresent = !!cfInput
  || !!document.querySelector('iframe[src*="turnstile"], div.cf-turnstile, [data-sitekey], script[src*="turnstile"]');
if (cfPresent) {
    const token = String((cfInput && cfInput.value) || '').trim();
    const solved = token.length >= 80;
    if (!solved) return 'final-page-wait-cf:' + token.length;
}

const buttons = Array.from(document.querySelectorAll('button[type="submit"], button')).filter((node) => {
    return isVisible(node) && !node.disabled && node.getAttribute('aria-disabled') !== 'true';
});
const submitBtn = buttons.find((node) => {
    const t = (node.innerText || node.textContent || '').replace(/\s+/g, '').toLowerCase();
    return t.includes('完成注册') || t.includes('创建账户') || t.includes('sign up') || t.includes('createaccount');
});
if (!submitBtn) return 'final-page-no-submit';
submitBtn.focus();
submitBtn.click();
return 'final-page-clicked-submit';
                    """
                )
                last_submit_retry = now
                if log_callback and retried in ("final-page-no-submit", "final-page-clicked-submit"):
                    log_callback(f"[Debug] 最终页状态: {retried}")
                if log_callback and isinstance(retried, str) and retried.startswith("final-page-wait-cf"):
                    token_len = retried.split(":", 1)[1] if ":" in retried else "0"
                    log_callback(f"[Debug] 最终页状态: final-page-wait-cf, token长度={token_len}")
                    if now - last_cf_retry_at >= 10:
                        if log_callback:
                            log_callback("[*] 最终页 Cloudflare 卡住，自动二次复用 Turnstile...")
                        try:
                            token = getTurnstileToken(log_callback=log_callback, cancel_callback=cancel_callback)
                            if token:
                                synced = page.run_js(
                                    """
const token = String(arguments[0] || '').trim();
const cfInput = document.querySelector('input[name="cf-turnstile-response"]');
if (!cfInput || !token) return false;
const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
if (nativeSetter) nativeSetter.call(cfInput, token);
else cfInput.value = token;
cfInput.dispatchEvent(new Event('input', { bubbles: true }));
cfInput.dispatchEvent(new Event('change', { bubbles: true }));
return String(cfInput.value || '').trim().length;
                                    """,
                                    token,
                                )
                                if log_callback:
                                    log_callback(f"[*] 最终页 Turnstile 二次复用完成，回填长度={synced}")
                        except Exception as cf_exc:
                            if log_callback:
                                log_callback(f"[Debug] 最终页 Turnstile 二次复用失败: {cf_exc}")
                        last_cf_retry_at = now

            cookies = page.cookies(all_domains=True, all_info=True) or []
            for item in cookies:
                if isinstance(item, dict):
                    name = str(item.get("name", "")).strip()
                    value = str(item.get("value", "")).strip()
                else:
                    name = str(getattr(item, "name", "")).strip()
                    value = str(getattr(item, "value", "")).strip()

                if name:
                    last_seen_names.add(name)

                if name == "sso" and value:
                    if log_callback:
                        log_callback("[*] 已获取到 sso cookie")
                    return value
        except PageDisconnectedError:
            refresh_active_page()
        except Exception:
            pass

        human_sleep(1, cancel_callback)

    raise Exception(
        f"等待超时：未获取到 sso cookie。已看到 cookies: {sorted(last_seen_names)}"
    )


# ── 登录（非注册）获取 sso ──

LOGIN_URL = "https://accounts.x.ai/login?redirect=grok-com"


def open_login_page(log_callback=None, cancel_callback=None):
    """打开 xAI 登录页，点击「使用邮箱登录」。"""
    browser = _get_browser()
    page = _get_page()
    raise_if_cancelled(cancel_callback)
    if browser is None:
        browser, page = start_browser()
        if log_callback:
            log_callback("[*] 浏览器已启动")
    try:
        page = _get_page()
        page.get(LOGIN_URL)
    except Exception as e:
        if log_callback:
            log_callback(f"[Debug] 打开URL异常: {e}")
        restart_browser()
        page = _get_page()
        page.get(LOGIN_URL)
    page.wait.doc_loaded()
    human_sleep(2, cancel_callback)
    if log_callback:
        log_callback(f"[*] 当前URL: {page.url}")
    # 点击「使用邮箱登录」
    clicked = page.run_js("""
const btn = document.querySelector('button[data-testid="continue-with-email"]');
if (btn) { btn.click(); return 'clicked'; }
return 'not-found';
""")
    if clicked != 'clicked':
        raise Exception("未找到「使用邮箱登录」按钮")
    human_sleep(2, cancel_callback)
    if log_callback:
        log_callback("[*] 已点击「使用邮箱登录」")


def fill_login_and_submit(email, password, timeout=120, log_callback=None, cancel_callback=None):
    """两步登录：1.填邮箱点下一步 2.填密码处理Turnstile点登录。"""
    page = _get_page()
    deadline = time.time() + timeout
    last_cf_retry = 0.0

    # ── 步骤1：填邮箱，点「下一步」 ──
    email_submitted = False
    while time.time() < deadline and not email_submitted:
        raise_if_cancelled(cancel_callback)
        state = page.run_js("""
const emailInput = document.querySelector('input[data-testid="email"]');
if (!emailInput) return 'not-ready';
const ns = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
const tracker = emailInput._valueTracker;
if (tracker) tracker.setValue('');
if (ns) ns.call(emailInput, arguments[0]); else emailInput.value = arguments[0];
emailInput.dispatchEvent(new InputEvent('input', {bubbles:true, data:arguments[0], inputType:'insertText'}));
emailInput.dispatchEvent(new Event('change', {bubbles:true}));
emailInput.blur();
if (String(emailInput.value||'').trim() !== String(arguments[0]||'').trim()) return 'fill-failed';
const btn = document.querySelector('button[data-testid="sign-in-submit"]');
if (!btn) return 'no-btn';
if (btn.disabled || btn.getAttribute('aria-disabled') === 'true') return 'btn-disabled';
btn.click();
return 'submitted';
""", email)
        if state == 'submitted':
            email_submitted = True
            if log_callback:
                log_callback(f"[*] 已填写邮箱并提交: {email}")
        elif state == 'not-ready':
            human_sleep(0.5, cancel_callback)
        elif state == 'btn-disabled':
            human_sleep(0.5, cancel_callback)
        else:
            human_sleep(0.5, cancel_callback)
    if not email_submitted:
        raise Exception("邮箱提交超时")

    # 等密码框出现
    human_sleep(2, cancel_callback)

    # ── 步骤2：填密码，处理 Turnstile，点「登录」 ──
    pw_filled = False
    while time.time() < deadline:
        raise_if_cancelled(cancel_callback)
        if not pw_filled:
            filled = page.run_js("""
const pwInput = document.querySelector('input[data-testid="password"]');
if (!pwInput) return 'not-ready';
const ns = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
const tracker = pwInput._valueTracker;
if (tracker) tracker.setValue('');
if (ns) ns.call(pwInput, arguments[0]); else pwInput.value = arguments[0];
pwInput.dispatchEvent(new InputEvent('input', {bubbles:true, data:arguments[0], inputType:'insertText'}));
pwInput.dispatchEvent(new Event('change', {bubbles:true}));
pwInput.blur();
if (String(pwInput.value||'').trim() !== String(arguments[0]||'').trim()) return 'fill-failed';
const cfInput = document.querySelector('input[name="cf-turnstile-response"]');
const cfPresent = !!cfInput || !!document.querySelector('iframe[src*="turnstile"], div.cf-turnstile');
if (cfPresent) {
    const token = String((cfInput && cfInput.value) || '').trim();
    if (token.length < 80) return 'wait-cf:' + token.length;
}
return 'ready';
""", password)
            if isinstance(filled, str) and filled.startswith('wait-cf'):
                pw_filled = True
                if log_callback:
                    token_len = filled.split(':',1)[1] if ':' in filled else '0'
                    log_callback(f"[*] 已填密码，等待 Turnstile... token长度={token_len}")
                now = time.time()
                if now - last_cf_retry >= 8:
                    try:
                        token = getTurnstileToken(log_callback=log_callback, cancel_callback=cancel_callback)
                        if token:
                            page.run_js("""
const token = String(arguments[0]||'').trim();
const cfInput = document.querySelector('input[name="cf-turnstile-response"]');
if (cfInput && token) {
    const ns = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
    if (ns) ns.call(cfInput, token); else cfInput.value = token;
    cfInput.dispatchEvent(new Event('input', {bubbles:true}));
    cfInput.dispatchEvent(new Event('change', {bubbles:true}));
}
""", token)
                            if log_callback:
                                log_callback("[*] Turnstile 已通过，回填完成")
                    except Exception as cf_exc:
                        if log_callback:
                            log_callback(f"[Debug] Turnstile 复用失败: {cf_exc}")
                    last_cf_retry = now
                human_sleep(1, cancel_callback)
                continue
            elif filled == 'ready':
                pw_filled = True
                if log_callback:
                    log_callback("[*] 密码已填写，准备提交")
            elif filled == 'not-ready':
                human_sleep(0.5, cancel_callback)
                continue
            elif filled == 'fill-failed':
                human_sleep(0.5, cancel_callback)
                continue

        # 提交
        state = page.run_js("""
const cfInput = document.querySelector('input[name="cf-turnstile-response"]');
const cfPresent = !!cfInput || !!document.querySelector('iframe[src*="turnstile"], div.cf-turnstile');
if (cfPresent) {
    const token = String((cfInput && cfInput.value) || '').trim();
    if (token.length < 80) return 'wait-cf:' + token.length;
}
const btn = document.querySelector('button[data-testid="sign-in-submit"]');
if (!btn) return 'no-submit';
if (btn.disabled || btn.getAttribute('aria-disabled') === 'true') return 'btn-disabled';
btn.click();
return 'submitted';
""")
        if isinstance(state, str) and state.startswith('wait-cf'):
            if log_callback:
                token_len = state.split(':',1)[1] if ':' in state else '0'
                log_callback(f"[*] 等待 Turnstile 通过后再提交... token长度={token_len}")
            now = time.time()
            if now - last_cf_retry >= 8:
                try:
                    token = getTurnstileToken(log_callback=log_callback, cancel_callback=cancel_callback)
                    if token:
                        page.run_js("""
const token = String(arguments[0]||'').trim();
const cfInput = document.querySelector('input[name="cf-turnstile-response"]');
if (cfInput && token) {
    const ns = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
    if (ns) ns.call(cfInput, token); else cfInput.value = token;
    cfInput.dispatchEvent(new Event('input', {bubbles:true}));
    cfInput.dispatchEvent(new Event('change', {bubbles:true}));
}
""", token)
                        if log_callback:
                            log_callback("[*] Turnstile 二次复用完成")
                except Exception as cf_exc:
                    if log_callback:
                        log_callback(f"[Debug] Turnstile 复用失败: {cf_exc}")
                last_cf_retry = now
            human_sleep(1, cancel_callback)
            continue
        elif state == 'submitted':
            if log_callback:
                log_callback("[*] 已点击登录，等待 sso cookie...")
            return
        elif state == 'btn-disabled':
            human_sleep(1, cancel_callback)
            continue
        human_sleep(1, cancel_callback)
    raise Exception("登录提交超时")

def login_and_get_sso(email, password, log_callback=None, cancel_callback=None):
    """完整登录流程：打开页 → 填邮箱密码 → Turnstile → 等 sso cookie。"""
    open_login_page(log_callback=log_callback, cancel_callback=cancel_callback)
    fill_login_and_submit(email, password, log_callback=log_callback, cancel_callback=cancel_callback)
    sso = wait_for_sso_cookie(timeout=120, log_callback=log_callback, cancel_callback=cancel_callback)
    return sso

# ── UI theme (aligned with grok-register-panel Hallmark workbench) ──
R = 2
THEMES = {
    "light": {
        "bg": "#E8F2FA",
        "surface": "#D5E7F5",
        "surface2": "#E3F0F9",
        "surface_raised": "#F6FBFE",
        "border": "#B4D0E6",
        "border_strong": "#6A96B8",
        "ink": "#16324A",
        "muted": "#4E6F88",
        "primary": "#1D6FA8",
        "primary_hover": "#185C8C",
        "primary_ink": "#FFFFFF",
        "primary_dim": "#C5DDF0",
        "accent": "#2B8BC6",
        "accent_hover": "#2276AA",
        "accent_ink": "#FFFFFF",
        "success": "#1F8A64",
        "warn": "#B8860B",
        "error": "#C44747",
        "info": "#2B6B8F",
        "cpa": "#1D6FA8",
        "thread": "#4E6F88",
        "time": "#6A8499",
        "log_bg": "#12263A",
        "log_ink": "#D7E7F3",
        "log_ok": "#69C493",
        "log_err": "#F27C71",
        "log_warn": "#D7AE58",
        "log_cpa": "#7EC8F0",
        "log_step": "#E8F4FC",
        "chip_idle": "#E3F0F9",
        "chip_run": "#D5E7F5",
        "chip_ok": "#D4EEE4",
        "chip_err": "#F6DADA",
        "button": "#F6FBFE",
        "button_hover": "#D5E7F5",
        "row_hover": "#F6FBFE",
        "toast_bg": "#16324A",
        "toast_ink": "#F6FBFE",
        "focus": "#2B8BC6",
        "mode": "light",
    },
    "dark": {
        "bg": "#0F1A24",
        "surface": "#162533",
        "surface2": "#13202C",
        "surface_raised": "#1B2C3C",
        "border": "#2C455A",
        "border_strong": "#4D6D86",
        "ink": "#E6F1F8",
        "muted": "#8AA6BB",
        "primary": "#3A9AD4",
        "primary_hover": "#2E86BB",
        "primary_ink": "#0F1A24",
        "primary_dim": "#243848",
        "accent": "#4AADE0",
        "accent_hover": "#6CC0EA",
        "accent_ink": "#0F1A24",
        "success": "#69C493",
        "warn": "#D7AE58",
        "error": "#F27C71",
        "info": "#A9D4EC",
        "cpa": "#4AADE0",
        "thread": "#8AA6BB",
        "time": "#6E8BA0",
        "log_bg": "#0B141C",
        "log_ink": "#D7E7F3",
        "log_ok": "#69C493",
        "log_err": "#F27C71",
        "log_warn": "#D7AE58",
        "log_cpa": "#7EC8F0",
        "log_step": "#E6F1F8",
        "chip_idle": "#13202C",
        "chip_run": "#1B2C3C",
        "chip_ok": "#163028",
        "chip_err": "#2A1B1A",
        "button": "#1B2C3C",
        "button_hover": "#243848",
        "row_hover": "#243848",
        "toast_bg": "#E6F1F8",
        "toast_ink": "#0F1A24",
        "focus": "#4AADE0",
        "mode": "dark",
    },
}
UI: dict = {}


def apply_ui_theme(name: str) -> str:
    key = "dark" if str(name or "").strip().lower() == "dark" else "light"
    UI.clear()
    UI.update(THEMES[key])
    return key


apply_ui_theme("light")

FONT_UI = ("Microsoft YaHei UI", 13)
FONT_UI_SM = ("Microsoft YaHei UI", 12)
FONT_UI_BOLD = ("Microsoft YaHei UI", 13, "bold")
FONT_TITLE = ("Microsoft YaHei UI", 16, "bold")
FONT_PAGE = ("Microsoft YaHei UI", 22, "bold")
FONT_SECTION = ("Microsoft YaHei UI", 13, "bold")
FONT_MONO = ("Cascadia Mono", 12)
FONT_MONO_SM = ("Cascadia Mono", 11)
FONT_STAT = ("Microsoft YaHei UI", 20, "bold")
FONT_STAT_LABEL = ("Microsoft YaHei UI", 11)
FONT_HINT = ("Microsoft YaHei UI", 11)


def _project_root() -> str:
    return _runtime_dir()


def _load_registered_accounts() -> list:
    """Aggregate email----password----sso from accounts_cli.txt + accounts_*.txt."""
    try:
        from cpa_xai.accounts import load_registered_accounts

        return [
            {"email": a.email, "password": a.password, "sso": a.sso}
            for a in load_registered_accounts(_project_root())
        ]
    except Exception as e:
        print(f"[gui] load accounts failed: {e}", flush=True)
        return []


_cpa_status_cache: dict = {"key": None, "map": {}}


def _cpa_status_map() -> dict:
    """email.lower() -> expired|valid. Cached by auth-dir mtime + file count."""
    d = _resolve_cpa_auth_dir()
    try:
        names = [n for n in os.listdir(d) if n.startswith("xai-") and n.endswith(".json")]
        file_mtime = 0.0
        for n in names:
            try:
                file_mtime = max(file_mtime, os.path.getmtime(os.path.join(d, n)))
            except OSError:
                pass
        key = (d, file_mtime, len(names))
    except Exception:
        key = (d, 0, 0)
        names = []
    if _cpa_status_cache.get("key") == key:
        return _cpa_status_cache["map"]
    out = {}
    try:
        import cpa_export

        for row in cpa_export.list_local_cpa_status(config):
            email = str(row.get("email") or "").strip().lower()
            if email:
                out[email] = "expired" if row.get("expired") else "valid"
    except Exception:
        for fn in names:
            out[fn[4:-5].lower()] = "valid"
    _cpa_status_cache["key"] = key
    _cpa_status_cache["map"] = out
    return out


def _resolve_cpa_auth_dir() -> str:
    raw = str(config.get("cpa_auth_dir") or "./cpa_auths").strip()
    p = os.path.expanduser(raw)
    if not os.path.isabs(p):
        p = os.path.join(_project_root(), p)
    return p


def _existing_cpa_emails() -> set:
    """Lowercased emails that already have a xai-*.json in the CPA auth dir."""
    try:
        from cpa_xai import existing_cpa_emails

        return existing_cpa_emails(_resolve_cpa_auth_dir())
    except Exception:
        d = _resolve_cpa_auth_dir()
        out: set = set()
        try:
            for fn in os.listdir(d):
                if fn.startswith("xai-") and fn.endswith(".json"):
                    out.add(fn[len("xai-") : -len(".json")].lower())
        except Exception:
            pass
        return out


class GrokRegisterGUI:
    """Workbench GUI — config / accounts / live log, panel-aligned theme."""

    def __init__(self, root: ctk.CTk):
        load_config()
        self._theme = apply_ui_theme(str(config.get("ui_theme") or "light"))
        self.root = root
        self.root.title("grokLcode")
        self.root.geometry("1280x840")
        self.root.minsize(960, 700)
        ctk.set_appearance_mode(UI["mode"])
        ctk.set_default_color_theme("green")
        self.root.configure(fg_color=UI["bg"])

        self.is_running = False
        self.batch_count = 0
        self.success_count = 0
        self.fail_count = 0
        self.results = []
        self.stop_requested = False
        self.ui_queue = queue.Queue()
        self.accounts_output_file = ""
        self.stats_lock = threading.Lock()
        self._tutorial_window = None
        self._log_line_count = 0
        self._acct_probe: dict = {}
        self._probe_stop = False
        self._acct_dirty = True
        self._search_job = None
        self._clash_groups = []
        self._clash_switch_lock = threading.Lock()
        self._toast_job = None
        self._toast_bar = None
        self._detail_windows: dict[str, object] = {}
        self._busy_emails: set[str] = set()
        self._cpa_jobs = 0

        self.setup_ui()
        self._bind_global_keys()
        self.root.protocol("WM_DELETE_WINDOW", self._on_app_close)
        self.root.after(50, self._drain_ui_queue)
        self.root.after(200, self._maybe_show_tutorial_on_start)

    def _section(self, parent, title: str, hint: str = "") -> ctk.CTkFrame:
        box = ctk.CTkFrame(
            parent,
            fg_color=UI["surface_raised"],
            border_width=1,
            border_color=UI["border"],
            corner_radius=R,
        )
        box.pack(fill="x", pady=(0, 10))
        ctk.CTkLabel(
            box,
            text=title,
            font=FONT_SECTION,
            text_color=UI["ink"],
            anchor="w",
        ).pack(fill="x", padx=14, pady=(12, 2 if hint else 6))
        if hint:
            ctk.CTkLabel(
                box,
                text=hint,
                font=FONT_HINT,
                text_color=UI["muted"],
                anchor="w",
            ).pack(fill="x", padx=14, pady=(0, 6))
        body = ctk.CTkFrame(box, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        return body

    def _entry(self, parent, textvariable, show=None, placeholder=""):
        kw = dict(
            textvariable=textvariable,
            font=FONT_UI,
            height=38,
            corner_radius=R,
            border_width=1,
            border_color=UI["border_strong"],
            fg_color=UI["surface2"],
            text_color=UI["ink"],
            placeholder_text_color=UI["muted"],
        )
        if show is not None:
            kw["show"] = show
        if placeholder:
            kw["placeholder_text"] = placeholder
        ent = ctk.CTkEntry(parent, **kw)

        def _focus_in(_e=None):
            try:
                ent.configure(border_color=UI["focus"])
            except Exception:
                pass

        def _focus_out(_e=None):
            try:
                ent.configure(border_color=UI["border_strong"])
            except Exception:
                pass

        ent.bind("<FocusIn>", _focus_in)
        ent.bind("<FocusOut>", _focus_out)
        return ent

    def _combo(self, parent, variable, values, width=140):
        return ctk.CTkComboBox(
            parent,
            variable=variable,
            values=values,
            width=width,
            height=38,
            corner_radius=R,
            border_width=1,
            border_color=UI["border_strong"],
            fg_color=UI["surface2"],
            button_color=UI["primary_dim"],
            button_hover_color=UI["accent"],
            dropdown_fg_color=UI["surface_raised"],
            dropdown_hover_color=UI["surface"],
            text_color=UI["ink"],
            font=FONT_UI,
            state="readonly",
        )

    def _check(self, parent, text, variable):
        return ctk.CTkCheckBox(
            parent,
            text=text,
            variable=variable,
            font=FONT_UI_SM,
            text_color=UI["ink"],
            fg_color=UI["accent"],
            hover_color=UI["accent_hover"],
            border_color=UI["border_strong"],
            checkmark_color=UI["accent_ink"],
            corner_radius=R,
        )

    def _ghost_btn(self, parent, text, command, width=72, height=30):
        return ctk.CTkButton(
            parent,
            text=text,
            width=width,
            height=height,
            corner_radius=R,
            fg_color=UI["button"],
            hover_color=UI["button_hover"],
            text_color=UI["ink"],
            border_width=1,
            border_color=UI["border_strong"],
            font=FONT_UI_SM,
            command=command,
        )

    def _tk_btn(self, parent, text, command, *, primary=False, danger=False, width=56, height=26):
        """Native Tk button — much cheaper than CTkButton in long lists."""
        if danger:
            bg, fg, active, active_fg = UI["chip_err"], UI["error"], UI["error"], UI["primary_ink"]
        elif primary:
            bg, fg, active, active_fg = UI["primary"], UI["primary_ink"], UI["primary_hover"], UI["primary_ink"]
        else:
            bg, fg, active, active_fg = UI["button"], UI["ink"], UI["button_hover"], UI["ink"]
        btn = tk.Button(
            parent,
            text=text,
            command=command,
            font=FONT_UI_SM,
            width=max(4, width // 10),
            bg=bg,
            fg=fg,
            activebackground=active,
            activeforeground=active_fg,
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=UI["error"] if danger else UI["border"],
            cursor="hand2",
            padx=8,
            pady=2,
        )
        return btn

    def _primary_btn(self, parent, text, command, width=84, height=30):
        return ctk.CTkButton(
            parent,
            text=text,
            width=width,
            height=height,
            corner_radius=R,
            fg_color=UI["primary"],
            hover_color=UI["primary_hover"],
            text_color=UI["primary_ink"],
            border_width=0,
            font=FONT_UI_SM,
            command=command,
        )

    def _center_window(self, win, width: int, height: int):
        try:
            self.root.update_idletasks()
            px = int(self.root.winfo_rootx())
            py = int(self.root.winfo_rooty())
            pw = int(self.root.winfo_width())
            ph = int(self.root.winfo_height())
            x = px + max(12, (pw - width) // 2)
            y = py + max(12, (ph - height) // 2)
            win.geometry(f"{width}x{height}+{x}+{y}")
        except Exception:
            win.geometry(f"{width}x{height}")

    def _bind_global_keys(self):
        root = self.root
        root.bind_all("<F1>", lambda _e: self.show_tutorial())
        root.bind_all("<Control-Key-1>", lambda _e: self._select_tab("config"))
        root.bind_all("<Control-Key-2>", lambda _e: self._select_tab("accounts"))
        root.bind_all("<Control-Key-3>", lambda _e: self._select_tab("log"))
        root.bind_all("<Control-f>", lambda _e: self._focus_account_search())
        root.bind_all("<Control-F>", lambda _e: self._focus_account_search())
        root.bind("<Escape>", self._on_escape)

    def _focus_account_search(self):
        self._select_tab("accounts")
        entry = getattr(self, "acct_search_entry", None)
        if entry is not None:
            try:
                entry.focus_set()
            except Exception:
                pass
        return "break"

    def _on_escape(self, _e=None):
        if getattr(self, "_tab_current", "") == "accounts":
            var = getattr(self, "acct_search_var", None)
            if var is not None and str(var.get() or "").strip():
                var.set("")
                return "break"
        return None

    def _on_app_close(self):
        if self.is_running:
            if not self._ask_confirm(
                "退出",
                "注册还在跑。确定停止并退出？",
                ok_text="退出",
                danger=True,
            ):
                return
            self.stop_requested = True
        try:
            if self._tutorial_window is not None and self._tutorial_window.winfo_exists():
                self._tutorial_window.destroy()
        except Exception:
            pass
        self._hide_toast()
        try:
            self.root.destroy()
        except Exception:
            pass

    def _hide_toast(self):
        job = getattr(self, "_toast_job", None)
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        self._toast_job = None
        bar = getattr(self, "_toast_bar", None)
        if bar is not None:
            try:
                bar.destroy()
            except Exception:
                pass
        self._toast_bar = None

    def _toast(self, text: str, kind: str = "ok"):
        if threading.current_thread() is not threading.main_thread():
            self.root.after(0, lambda t=text, k=kind: self._toast(t, k))
            return
        self._hide_toast()
        color = {
            "ok": UI["success"],
            "err": UI["error"],
            "warn": UI["warn"],
            "info": UI["info"],
        }.get(kind, UI["info"])
        bar = ctk.CTkFrame(
            self.root,
            fg_color=UI["toast_bg"],
            border_width=1,
            border_color=color,
            corner_radius=R,
        )
        ctk.CTkLabel(
            bar,
            text=text,
            font=FONT_UI_SM,
            text_color=UI["toast_ink"],
            padx=4,
        ).pack(side="left", padx=12, pady=8)
        bar.place(relx=1.0, rely=1.0, x=-22, y=-22, anchor="se")
        self._toast_bar = bar
        self._toast_job = self.root.after(2400, self._hide_toast)

    def _on_acct_wheel(self, event):
        canvas = getattr(self, "acct_canvas", None)
        if canvas is None:
            return
        try:
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except Exception:
            pass
        return "break"

    def _bind_acct_wheel(self, widget):
        try:
            widget.bind("<MouseWheel>", self._on_acct_wheel)
        except Exception:
            return
        try:
            for child in widget.winfo_children():
                self._bind_acct_wheel(child)
        except Exception:
            pass

    def _stat_card(self, parent, title: str, var: tk.StringVar, color: str) -> ctk.CTkFrame:
        card = ctk.CTkFrame(
            parent,
            fg_color=UI["surface"],
            border_width=1,
            border_color=UI["border"],
            corner_radius=0,
        )
        ctk.CTkLabel(
            card, text=title, font=FONT_STAT_LABEL, text_color=UI["muted"], anchor="w"
        ).pack(fill="x", padx=14, pady=(10, 0))
        ctk.CTkLabel(
            card, textvariable=var, font=FONT_STAT, text_color=color, anchor="w"
        ).pack(fill="x", padx=14, pady=(0, 10))
        return card

    def setup_ui(self):
        load_config()
        self._theme = apply_ui_theme(str(config.get("ui_theme") or self._theme or "light"))
        ctk.set_appearance_mode(UI["mode"])
        self.root.configure(fg_color=UI["bg"])

        top = ctk.CTkFrame(self.root, fg_color=UI["bg"], height=58)
        top.pack(fill="x", padx=24, pady=(14, 4))
        top.pack_propagate(False)

        brand = ctk.CTkFrame(top, fg_color="transparent")
        brand.pack(side="left")
        ctk.CTkLabel(
            brand, text="grokLcode", font=FONT_TITLE, text_color=UI["ink"]
        ).pack(side="left")
        ctk.CTkLabel(
            brand, text="■", font=("Segoe UI", 8), text_color=UI["accent"]
        ).pack(side="left", padx=(8, 0), pady=(5, 0))

        self.status_chip = ctk.CTkLabel(
            top,
            text="  就绪  ",
            font=FONT_UI_SM,
            text_color=UI["success"],
            fg_color=UI["chip_ok"],
            corner_radius=R,
            height=26,
        )
        self.status_chip.pack(side="left", padx=(14, 0))
        ctk.CTkLabel(
            top,
            text="F1 教程   Ctrl+1 配置   Ctrl+2 账号   Ctrl+3 日志",
            font=FONT_HINT,
            text_color=UI["muted"],
        ).pack(side="left", padx=(16, 0))

        self.help_btn = self._ghost_btn(top, "教程", self.show_tutorial, width=68, height=30)
        self.help_btn.pack(side="right")

        theme_box = ctk.CTkFrame(
            top,
            fg_color=UI["surface2"],
            border_width=1,
            border_color=UI["border"],
            corner_radius=R,
        )
        theme_box.pack(side="right", padx=(0, 8))
        self.theme_light_btn = ctk.CTkButton(
            theme_box,
            text="浅色",
            width=44,
            height=24,
            corner_radius=1,
            fg_color=(UI["accent"] if self._theme == "light" else "transparent"),
            hover_color=UI["button_hover"],
            text_color=(UI["accent_ink"] if self._theme == "light" else UI["muted"]),
            font=FONT_UI_SM,
            command=lambda: self._set_theme("light"),
        )
        self.theme_light_btn.pack(side="left", padx=2, pady=2)
        self.theme_dark_btn = ctk.CTkButton(
            theme_box,
            text="深色",
            width=44,
            height=24,
            corner_radius=1,
            fg_color=(UI["accent"] if self._theme == "dark" else "transparent"),
            hover_color=UI["button_hover"],
            text_color=(UI["accent_ink"] if self._theme == "dark" else UI["muted"]),
            font=FONT_UI_SM,
            command=lambda: self._set_theme("dark"),
        )
        self.theme_dark_btn.pack(side="left", padx=(0, 2), pady=2)

        page = ctk.CTkFrame(self.root, fg_color="transparent")
        page.pack(fill="both", expand=True, padx=24, pady=(2, 18))
        page.grid_rowconfigure(1, weight=1)
        page.grid_columnconfigure(0, weight=1)

        heading = ctk.CTkFrame(page, fg_color="transparent")
        heading.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        heading.grid_columnconfigure(0, weight=1)
        titles = ctk.CTkFrame(heading, fg_color="transparent")
        titles.grid(row=0, column=0, sticky="w")
        self.page_title_var = tk.StringVar(value="注册控制台")
        self.page_sub_var = tk.StringVar(value="邮箱、Clash 节点、CPA 导出")
        ctk.CTkLabel(
            titles, textvariable=self.page_title_var, font=FONT_PAGE, text_color=UI["ink"], anchor="w"
        ).pack(anchor="w")
        ctk.CTkLabel(
            titles, textvariable=self.page_sub_var, font=FONT_UI_SM, text_color=UI["muted"], anchor="w"
        ).pack(anchor="w", pady=(4, 0))

        switcher = ctk.CTkFrame(
            heading,
            fg_color=UI["surface2"],
            border_width=1,
            border_color=UI["border"],
            corner_radius=R,
        )
        switcher.grid(row=0, column=1, sticky="e")

        self._tab_btns: list[ctk.CTkButton] = []
        self._tab_frames: dict[str, ctk.CTkFrame] = {}
        self._tab_current = None

        content = ctk.CTkFrame(page, fg_color="transparent")
        content.grid(row=1, column=0, sticky="nsew")
        content.grid_rowconfigure(0, weight=1)
        content.grid_columnconfigure(0, weight=1)

        tab_config = self._tab_defs()
        for i, (key, label, builder) in enumerate(tab_config):
            btn = ctk.CTkButton(
                switcher,
                text=label,
                width=72,
                height=30,
                corner_radius=1,
                fg_color="transparent",
                hover_color=UI["button_hover"],
                text_color=UI["muted"],
                border_width=0,
                font=FONT_UI_SM,
                command=lambda k=key: self._select_tab(k),
            )
            btn.pack(side="left", padx=(2 if i == 0 else 0, 2), pady=2)
            self._tab_btns.append(btn)

            frame = ctk.CTkFrame(content, fg_color="transparent")
            frame.grid(row=0, column=0, sticky="nsew")
            self._tab_frames[key] = (frame, builder)
            try:
                builder(frame)
            except Exception as e:
                print(f"[gui] tab {key} build failed: {e}", flush=True)

        first_key = tab_config[0][0] if tab_config else None
        if first_key is not None:
            self._select_tab(first_key)

    def _tab_defs(self):
        """Ordered list of (key, label, builder) for each tab."""
        return [
            ("config", "配置", self._build_config_tab),
            ("accounts", "账号", self._build_accounts_tab),
            ("log", "日志", self._build_log_tab),
        ]

    def _select_tab(self, key: str):
        titles = {
            "config": ("注册控制台", "邮箱后端、代理、CPA。开始/停止钉在本页底部。"),
            "accounts": ("账号", "点邮箱看密码；模型 / 测试 / 续期 / 补传 / 删除。Ctrl+F 搜索。"),
            "log": ("实时日志", "时间 · 线程 · 级别 · 正文。停在底部会跟随新行。"),
        }
        title, sub = titles.get(key, ("grokLcode", ""))
        if hasattr(self, "page_title_var"):
            self.page_title_var.set(title)
            self.page_sub_var.set(sub)
        for k, (frame, _builder) in self._tab_frames.items():
            if k == key:
                frame.grid()
            else:
                frame.grid_remove()
        self._tab_current = key
        for i, (k, _label, _builder) in enumerate(self._tab_defs()):
            active = k == key
            try:
                self._tab_btns[i].configure(
                    fg_color=(UI["accent"] if active else "transparent"),
                    text_color=(UI["accent_ink"] if active else UI["muted"]),
                )
            except Exception:
                pass
        try:
            if key == "accounts" and getattr(self, "_acct_dirty", True):
                self.refresh_accounts_list()
        except Exception:
            pass

    # ── 配置 tab（原 _build_left 的内容） ──
    def _build_config_tab(self, parent):
        parent.grid_rowconfigure(0, weight=1)
        parent.grid_columnconfigure(0, weight=1)
        left = ctk.CTkScrollableFrame(
            parent,
            fg_color="transparent",
            scrollbar_button_color=UI["border"],
            scrollbar_button_hover_color=UI["accent"],
        )
        left.grid(row=0, column=0, sticky="nsew")
        self._build_left(left)
        self._build_run_bar(parent)

    # ── 账号列表 tab（原 _build_middle 的内容） ──
    def _build_accounts_tab(self, parent):
        middle = ctk.CTkFrame(parent, fg_color="transparent")
        middle.pack(fill="both", expand=True)
        middle.grid_rowconfigure(0, weight=1)
        middle.grid_columnconfigure(0, weight=1)
        self._build_middle(middle)

    # ── 日志 tab（原 _build_right 的内容） ──
    def _build_log_tab(self, parent):
        right = ctk.CTkFrame(parent, fg_color="transparent")
        right.pack(fill="both", expand=True)
        right.grid_rowconfigure(1, weight=1)
        right.grid_columnconfigure(0, weight=1)
        self._build_right(right)

    def _build_left(self, parent):
        run_body = self._section(parent, "运行", "数量、并发、代理。开始按钮在本页最底下，不用往回翻。")
        run_body.grid_columnconfigure(1, weight=1)
        run_body.grid_columnconfigure(3, weight=1)

        self.email_provider_var = tk.StringVar(value=config.get("email_provider", "duckmail"))
        self.count_var = tk.StringVar(value=str(config.get("register_count", 1)))
        self.thread_var = tk.StringVar(value=str(config.get("register_threads", 1)))
        self.nsfw_var = tk.BooleanVar(value=config.get("enable_nsfw", True))
        self.proxy_var = tk.StringVar(value=config.get("proxy", ""))

        ctk.CTkLabel(run_body, text="邮箱服务商", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=0, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.email_provider_combo = self._combo(
            run_body,
            self.email_provider_var,
            ["duckmail", "yyds", "cloudflare", "cloudmail"],
            width=150,
        )
        self.email_provider_combo.grid(row=0, column=1, sticky="w", pady=5)
        self.email_provider_combo.configure(command=lambda _v: self._on_provider_change())

        ctk.CTkLabel(run_body, text="数量", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=0, column=2, sticky="w", pady=5, padx=(12, 8)
        )
        self.count_entry = self._entry(run_body, self.count_var)
        self.count_entry.configure(width=70)
        self.count_entry.grid(row=0, column=3, sticky="w", pady=5)

        ctk.CTkLabel(run_body, text="并发", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=1, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.thread_entry = self._entry(run_body, self.thread_var)
        self.thread_entry.configure(width=70)
        self.thread_entry.grid(row=1, column=1, sticky="w", pady=5)

        self.nsfw_check = self._check(run_body, "注册后开启 NSFW", self.nsfw_var)
        self.nsfw_check.grid(row=1, column=2, columnspan=2, sticky="w", pady=5, padx=(12, 0))

        ctk.CTkLabel(run_body, text="代理", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=2, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.proxy_entry = self._entry(run_body, self.proxy_var, placeholder="http://127.0.0.1:7890")
        self.proxy_entry.grid(row=2, column=1, columnspan=3, sticky="ew", pady=5)

        clash_body = self._section(parent, "Clash 节点", "先刷新，再切节点。随机切换必须填关键字。")
        clash_body.grid_columnconfigure(1, weight=1)
        self.clash_api_base_var = tk.StringVar(value=str(config.get("clash_api_base", "http://127.0.0.1:9097")))
        self.clash_api_secret_var = tk.StringVar(value=str(config.get("clash_api_secret", "")))
        self.clash_group_var = tk.StringVar(value=str(config.get("clash_group", "")))
        self.clash_node_var = tk.StringVar(value="")
        self.clash_status_var = tk.StringVar(value="未连接 Clash API")

        ctk.CTkLabel(clash_body, text="API", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=0, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.clash_api_entry = self._entry(
            clash_body, self.clash_api_base_var, placeholder="http://127.0.0.1:9097"
        )
        self.clash_api_entry.grid(row=0, column=1, sticky="ew", pady=5)
        ctk.CTkLabel(clash_body, text="密钥", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=1, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.clash_secret_entry = self._entry(clash_body, self.clash_api_secret_var, show="*")
        self.clash_secret_entry.grid(row=1, column=1, sticky="ew", pady=5)
        ctk.CTkLabel(clash_body, text="策略组", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=2, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.clash_group_combo = self._combo(clash_body, self.clash_group_var, [""], width=280)
        self.clash_group_combo.grid(row=2, column=1, sticky="w", pady=5)
        self.clash_group_combo.configure(command=lambda _v: self._on_clash_group_change())
        ctk.CTkLabel(clash_body, text="节点", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=3, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.clash_node_combo = self._combo(clash_body, self.clash_node_var, [""], width=280)
        self.clash_node_combo.grid(row=3, column=1, sticky="w", pady=5)

        self.clash_random_var = tk.BooleanVar(value=bool(config.get("clash_random_enabled", False)))
        self.clash_keyword_var = tk.StringVar(value=str(config.get("clash_random_keyword", "")))
        rand_row = ctk.CTkFrame(clash_body, fg_color="transparent")
        rand_row.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(4, 2))
        rand_row.grid_columnconfigure(1, weight=1)
        self.clash_random_check = self._check(rand_row, "随机切换", self.clash_random_var)
        self.clash_random_check.grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.clash_keyword_entry = self._entry(
            rand_row, self.clash_keyword_var, placeholder="必须填关键字，如 香港 / 日本 / JP"
        )
        self.clash_keyword_entry.grid(row=0, column=1, sticky="ew")
        self.clash_random_check.configure(command=self._on_clash_random_toggle)

        clash_ops = ctk.CTkFrame(clash_body, fg_color="transparent")
        clash_ops.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(6, 2))
        self.clash_refresh_btn = self._ghost_btn(clash_ops, "刷新节点", self._refresh_clash_nodes, width=88, height=32)
        self.clash_refresh_btn.pack(side="left", padx=(0, 8))
        self.clash_apply_btn = self._primary_btn(clash_ops, "切换节点", self._apply_clash_node, width=88, height=32)
        self.clash_apply_btn.pack(side="left", padx=(0, 8))
        self.clash_random_btn = self._primary_btn(clash_ops, "随机切换", self._random_clash_node, width=88, height=32)
        self.clash_random_btn.pack(side="left", padx=(0, 8))
        self.clash_delay_btn = self._ghost_btn(clash_ops, "测延迟", self._test_clash_delay, width=72, height=32)
        self.clash_delay_btn.pack(side="left")
        ctk.CTkLabel(
            clash_body, textvariable=self.clash_status_var, font=FONT_MONO_SM, text_color=UI["muted"], anchor="w"
        ).grid(row=6, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        self._on_clash_random_toggle()
        self.root.after(800, self._refresh_clash_nodes)

        self.mail_box = ctk.CTkFrame(
            parent,
            fg_color=UI["surface_raised"],
            border_width=1,
            border_color=UI["border"],
            corner_radius=R,
        )
        self.mail_box.pack(fill="x", pady=(0, 10))
        self.mail_title = ctk.CTkLabel(
            self.mail_box, text="邮箱后端", font=FONT_SECTION, text_color=UI["ink"], anchor="w"
        )
        self.mail_title.pack(fill="x", padx=14, pady=(12, 6))
        self.mail_body = ctk.CTkFrame(self.mail_box, fg_color="transparent")
        self.mail_body.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self.mail_body.grid_columnconfigure(1, weight=1)

        self.api_key_var = tk.StringVar(value=config.get("duckmail_api_key", ""))
        self._duck_lbl = ctk.CTkLabel(self.mail_body, text="DuckMail API Key", font=FONT_UI_SM, text_color=UI["muted"])
        self.api_key_entry = self._entry(self.mail_body, self.api_key_var, show="*")

        self.cloudflare_api_base_var = tk.StringVar(value=config.get("cloudflare_api_base", ""))
        self.cloudflare_api_key_var = tk.StringVar(value=config.get("cloudflare_api_key", ""))
        self.cloudflare_auth_mode_var = tk.StringVar(value=config.get("cloudflare_auth_mode", "bearer"))
        self.cloudflare_paths_var = tk.StringVar(
            value=",".join(
                [
                    config.get("cloudflare_path_domains", "/domains"),
                    config.get("cloudflare_path_accounts", "/accounts"),
                    config.get("cloudflare_path_token", "/token"),
                    config.get("cloudflare_path_messages", "/messages"),
                ]
            )
        )
        self._cf_base_lbl = ctk.CTkLabel(self.mail_body, text="CF API Base", font=FONT_UI_SM, text_color=UI["muted"])
        self.cloudflare_api_base_entry = self._entry(
            self.mail_body, self.cloudflare_api_base_var, placeholder="https://xxxx.pages.dev"
        )
        self._cf_key_lbl = ctk.CTkLabel(self.mail_body, text="CF API Key", font=FONT_UI_SM, text_color=UI["muted"])
        self.cloudflare_api_key_entry = self._entry(self.mail_body, self.cloudflare_api_key_var, show="*")
        self._cf_auth_lbl = ctk.CTkLabel(self.mail_body, text="鉴权模式", font=FONT_UI_SM, text_color=UI["muted"])
        self.cloudflare_auth_mode_combo = self._combo(
            self.mail_body,
            self.cloudflare_auth_mode_var,
            ["query-key", "bearer", "x-api-key", "none"],
            width=160,
        )
        self._cf_paths_lbl = ctk.CTkLabel(self.mail_body, text="CF 路径", font=FONT_UI_SM, text_color=UI["muted"])
        self.cloudflare_paths_entry = self._entry(
            self.mail_body,
            self.cloudflare_paths_var,
            placeholder="/domains,/accounts,/token,/messages",
        )

        self.cloudmail_url_var = tk.StringVar(value=str(config.get("cloudmail_url", "")))
        self.cloudmail_admin_email_var = tk.StringVar(value=str(config.get("cloudmail_admin_email", "")))
        self.cloudmail_password_var = tk.StringVar(value=str(config.get("cloudmail_password", "")))
        self._cm_url_lbl = ctk.CTkLabel(self.mail_body, text="CloudMail URL", font=FONT_UI_SM, text_color=UI["muted"])
        self.cloudmail_url_entry = self._entry(
            self.mail_body, self.cloudmail_url_var, placeholder="https://mail.xxx.workers.dev"
        )
        self._cm_email_lbl = ctk.CTkLabel(self.mail_body, text="管理员邮箱", font=FONT_UI_SM, text_color=UI["muted"])
        self.cloudmail_admin_email_entry = self._entry(self.mail_body, self.cloudmail_admin_email_var)
        self._cm_pass_lbl = ctk.CTkLabel(self.mail_body, text="管理员密码", font=FONT_UI_SM, text_color=UI["muted"])
        self.cloudmail_password_entry = self._entry(self.mail_body, self.cloudmail_password_var, show="*")

        self.default_domains_var = tk.StringVar(value=str(config.get("defaultDomains", "")))
        self._dom_lbl = ctk.CTkLabel(self.mail_body, text="默认域名", font=FONT_UI_SM, text_color=UI["muted"])
        self.default_domains_entry = self._entry(
            self.mail_body, self.default_domains_var, placeholder="a.com,b.com"
        )

        g2_body = self._section(parent, "grok2api 入池", "可选。池子挂了不会阻断注册。")
        g2_body.grid_columnconfigure(1, weight=1)
        self.grok2api_local_auto_var = tk.BooleanVar(value=bool(config.get("grok2api_auto_add_local", True)))
        self.grok2api_local_file_var = tk.StringVar(value=str(config.get("grok2api_local_token_file", "")))
        self.grok2api_pool_name_var = tk.StringVar(value=str(config.get("grok2api_pool_name", "ssoBasic")))
        self.grok2api_remote_auto_var = tk.BooleanVar(value=bool(config.get("grok2api_auto_add_remote", False)))
        self.grok2api_remote_base_var = tk.StringVar(value=str(config.get("grok2api_remote_base", "")))
        self.grok2api_remote_key_var = tk.StringVar(value=str(config.get("grok2api_remote_app_key", "")))

        self.grok2api_local_auto_check = self._check(g2_body, "本地自动入池", self.grok2api_local_auto_var)
        self.grok2api_local_auto_check.grid(row=0, column=0, columnspan=2, sticky="w", pady=4)
        ctk.CTkLabel(g2_body, text="token.json", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=1, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.grok2api_local_file_entry = self._entry(g2_body, self.grok2api_local_file_var)
        self.grok2api_local_file_entry.grid(row=1, column=1, sticky="ew", pady=5)
        ctk.CTkLabel(g2_body, text="池名", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=2, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.grok2api_pool_name_combo = self._combo(
            g2_body, self.grok2api_pool_name_var, ["ssoBasic", "ssoSuper"], width=160
        )
        self.grok2api_pool_name_combo.grid(row=2, column=1, sticky="w", pady=5)
        self.grok2api_remote_auto_check = self._check(g2_body, "远端自动入池", self.grok2api_remote_auto_var)
        self.grok2api_remote_auto_check.grid(row=3, column=0, columnspan=2, sticky="w", pady=4)
        ctk.CTkLabel(g2_body, text="远端 Base", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=4, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.grok2api_remote_base_entry = self._entry(g2_body, self.grok2api_remote_base_var)
        self.grok2api_remote_base_entry.grid(row=4, column=1, sticky="ew", pady=5)
        ctk.CTkLabel(g2_body, text="app_key", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=5, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.grok2api_remote_key_entry = self._entry(g2_body, self.grok2api_remote_key_var, show="*")
        self.grok2api_remote_key_entry.grid(row=5, column=1, sticky="ew", pady=5)

        # CPA / OIDC export
        cpa_body = self._section(parent, "CPA · OIDC 导出", "免费 Grok 4.5 只认这份。SSO 不能直接打 4.5。")
        cpa_body.grid_columnconfigure(1, weight=1)

        self.cpa_export_enabled_var = tk.BooleanVar(value=bool(config.get("cpa_export_enabled", True)))
        self.cpa_copy_to_hotload_var = tk.BooleanVar(value=bool(config.get("cpa_copy_to_hotload", False)))
        self.cpa_management_upload_var = tk.BooleanVar(value=bool(config.get("cpa_management_upload_enabled", False)))
        self.cpa_headless_var = tk.BooleanVar(value=bool(config.get("cpa_headless", False)))
        self.cpa_probe_var = tk.BooleanVar(value=bool(config.get("cpa_probe_after_write", True)))
        self.cpa_auth_dir_var = tk.StringVar(value=str(config.get("cpa_auth_dir", "./cpa_auths")))
        self.cpa_hotload_dir_var = tk.StringVar(value=str(config.get("cpa_hotload_dir", "")))
        self.cpa_proxy_var = tk.StringVar(value=str(config.get("cpa_proxy", "")))
        self.cpa_base_url_var = tk.StringVar(
            value=str(config.get("cpa_base_url", "https://cli-chat-proxy.grok.com/v1"))
        )
        self.cpa_management_base_var = tk.StringVar(value=str(config.get("cpa_management_base", "")))
        self.cpa_management_key_var = tk.StringVar(value=str(config.get("cpa_management_key", "")))
        self.cpa_mint_timeout_var = tk.StringVar(value=str(config.get("cpa_mint_timeout_sec", 300)))

        self.cpa_export_check = self._check(cpa_body, "注册成功后 mint OIDC", self.cpa_export_enabled_var)
        self.cpa_export_check.grid(row=0, column=0, columnspan=2, sticky="w", pady=4)

        ctk.CTkLabel(cpa_body, text="导出目录", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=1, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.cpa_auth_dir_entry = self._entry(cpa_body, self.cpa_auth_dir_var, placeholder="./cpa_auths")
        self.cpa_auth_dir_entry.grid(row=1, column=1, sticky="ew", pady=5)

        ctk.CTkLabel(cpa_body, text="CPA 代理", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=2, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.cpa_proxy_entry = self._entry(
            cpa_body, self.cpa_proxy_var, placeholder="空=沿用上方代理"
        )
        self.cpa_proxy_entry.grid(row=2, column=1, sticky="ew", pady=5)

        ctk.CTkLabel(cpa_body, text="Base URL", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=3, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.cpa_base_url_entry = self._entry(cpa_body, self.cpa_base_url_var)
        self.cpa_base_url_entry.grid(row=3, column=1, sticky="ew", pady=5)

        ctk.CTkLabel(cpa_body, text="超时(秒)", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=4, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.cpa_mint_timeout_entry = self._entry(cpa_body, self.cpa_mint_timeout_var)
        self.cpa_mint_timeout_entry.configure(width=90)
        self.cpa_mint_timeout_entry.grid(row=4, column=1, sticky="w", pady=5)

        self.cpa_headless_check = self._check(cpa_body, "无头浏览器 (不推荐)", self.cpa_headless_var)
        self.cpa_headless_check.grid(row=5, column=0, columnspan=2, sticky="w", pady=4)
        self.cpa_probe_check = self._check(cpa_body, "写入后 probe grok-4.5", self.cpa_probe_var)
        self.cpa_probe_check.grid(row=6, column=0, columnspan=2, sticky="w", pady=4)

        self.cpa_copy_check = self._check(cpa_body, "复制到 CPA 热加载目录", self.cpa_copy_to_hotload_var)
        self.cpa_copy_check.grid(row=7, column=0, columnspan=2, sticky="w", pady=4)
        ctk.CTkLabel(cpa_body, text="热加载目录", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=8, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.cpa_hotload_dir_entry = self._entry(cpa_body, self.cpa_hotload_dir_var, placeholder="CPA auth-dir 路径")
        self.cpa_hotload_dir_entry.grid(row=8, column=1, sticky="ew", pady=5)

        self.cpa_mgmt_check = self._check(cpa_body, "上传到 CPA management", self.cpa_management_upload_var)
        self.cpa_mgmt_check.grid(row=9, column=0, columnspan=2, sticky="w", pady=4)
        ctk.CTkLabel(cpa_body, text="Management", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=10, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.cpa_management_base_entry = self._entry(
            cpa_body, self.cpa_management_base_var, placeholder="https://cpa.example.com"
        )
        self.cpa_management_base_entry.grid(row=10, column=1, sticky="ew", pady=5)
        ctk.CTkLabel(cpa_body, text="API Key", font=FONT_UI_SM, text_color=UI["muted"]).grid(
            row=11, column=0, sticky="w", pady=5, padx=(0, 8)
        )
        self.cpa_management_key_entry = self._entry(cpa_body, self.cpa_management_key_var, show="*")
        self.cpa_management_key_entry.grid(row=11, column=1, sticky="ew", pady=5)

        cpa_ops = ctk.CTkFrame(cpa_body, fg_color="transparent")
        cpa_ops.grid(row=12, column=0, columnspan=2, sticky="ew", pady=(6, 2))
        self.cpa_test_btn = self._ghost_btn(cpa_ops, "测试连通", self._test_cpa_connectivity, width=96, height=32)
        self.cpa_test_btn.pack(side="left")

        self._on_provider_change()

    def _build_run_bar(self, parent):
        bar = ctk.CTkFrame(
            parent,
            fg_color=UI["surface_raised"],
            border_width=1,
            border_color=UI["border_strong"],
            corner_radius=R,
        )
        bar.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        inner = ctk.CTkFrame(bar, fg_color="transparent")
        inner.pack(fill="x", padx=12, pady=10)
        self.start_btn = ctk.CTkButton(
            inner,
            text="开始注册",
            height=40,
            corner_radius=R,
            fg_color=UI["primary"],
            hover_color=UI["primary_hover"],
            text_color=UI["primary_ink"],
            font=FONT_UI_BOLD,
            command=self.start_registration,
        )
        self.start_btn.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.stop_btn = ctk.CTkButton(
            inner,
            text="停止",
            height=40,
            width=120,
            corner_radius=R,
            fg_color="transparent",
            hover_color=UI["chip_err"],
            text_color=UI["error"],
            border_width=1,
            border_color=UI["error"],
            font=FONT_UI_BOLD,
            state="disabled",
            command=self.stop_registration,
        )
        self.stop_btn.pack(side="left")

    def _build_right(self, parent):
        stats = ctk.CTkFrame(parent, fg_color="transparent")
        stats.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        stats.grid_columnconfigure((0, 1, 2), weight=1)

        self.success_var = tk.StringVar(value="0")
        self.fail_var = tk.StringVar(value="0")
        self.total_var = tk.StringVar(value="0")
        self.stats_var = tk.StringVar(value="成功: 0 | 失败: 0")
        self.status_var = tk.StringVar(value="就绪")

        self._stat_card(stats, "成功", self.success_var, UI["success"]).grid(
            row=0, column=0, sticky="ew", padx=(0, 8)
        )
        self._stat_card(stats, "失败", self.fail_var, UI["error"]).grid(
            row=0, column=1, sticky="ew", padx=(0, 8)
        )
        self._stat_card(stats, "目标", self.total_var, UI["info"]).grid(
            row=0, column=2, sticky="ew"
        )

        log_panel = ctk.CTkFrame(
            parent,
            fg_color=UI["surface_raised"],
            border_width=1,
            border_color=UI["border"],
            corner_radius=R,
        )
        log_panel.grid(row=1, column=0, sticky="nsew")
        log_panel.grid_rowconfigure(1, weight=1)
        log_panel.grid_columnconfigure(0, weight=1)

        log_head = ctk.CTkFrame(log_panel, fg_color="transparent")
        log_head.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 4))
        ctk.CTkLabel(
            log_head, text="实时日志", font=FONT_SECTION, text_color=UI["ink"]
        ).pack(side="left")
        self.clear_btn = self._ghost_btn(log_head, "清空", self.clear_log, width=64, height=28)
        self.clear_btn.pack(side="right")
        self.copy_log_btn = self._ghost_btn(log_head, "复制全部", self._copy_all_log, width=84, height=28)
        self.copy_log_btn.pack(side="right", padx=(0, 8))

        log_wrap = tk.Frame(log_panel, bg=UI["log_bg"], highlightthickness=0)
        log_wrap.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        log_wrap.grid_rowconfigure(0, weight=1)
        log_wrap.grid_columnconfigure(0, weight=1)
        self._log_tb = tk.Text(
            log_wrap,
            font=FONT_MONO,
            bg=UI["log_bg"],
            fg=UI["log_ink"],
            insertbackground=UI["log_ink"],
            selectbackground="#2A2C27",
            relief="flat",
            bd=0,
            highlightthickness=0,
            wrap="word",
            padx=12,
            pady=10,
            spacing1=2,
            spacing3=4,
            state="disabled",
            cursor="arrow",
        )
        log_sb = tk.Scrollbar(log_wrap, command=self._log_tb.yview)
        self._log_tb.configure(yscrollcommand=log_sb.set)
        self._log_tb.grid(row=0, column=0, sticky="nsew")
        log_sb.grid(row=0, column=1, sticky="ns")
        self.log_text = self._log_tb
        self._init_log_tags()

        self.output_var = tk.StringVar(value="输出: —")
        ctk.CTkLabel(
            parent,
            textvariable=self.output_var,
            font=FONT_MONO_SM,
            text_color=UI["muted"],
            anchor="w",
        ).grid(row=2, column=0, sticky="ew", pady=(8, 0))

    # ── 账号列表（已注册账号 → 重新 mint/推送 CPA） ──

    def _build_middle(self, parent):
        panel = ctk.CTkFrame(
            parent,
            fg_color=UI["surface_raised"],
            border_width=1,
            border_color=UI["border"],
            corner_radius=R,
        )
        panel.pack(fill="both", expand=True)
        panel.grid_rowconfigure(2, weight=1)
        panel.grid_columnconfigure(0, weight=1)

        head = ctk.CTkFrame(panel, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 4))
        ctk.CTkLabel(
            head, text="已注册账号", font=FONT_SECTION, text_color=UI["ink"]
        ).pack(side="left")
        self.acct_refresh_btn = self._ghost_btn(head, "刷新", self.refresh_accounts_list, width=64, height=28)
        self.acct_refresh_btn.pack(side="right")
        self.acct_renew_btn = self._primary_btn(head, "续期过期", self._renew_expired_cpa, width=84, height=28)
        self.acct_renew_btn.pack(side="right", padx=(0, 8))
        self.acct_probe_btn = self._ghost_btn(head, "全部模型", self._probe_all_cpa, width=84, height=28)
        self.acct_probe_btn.pack(side="right", padx=(0, 8))

        # search bar: input + 按钮，实时过滤
        search_bar = ctk.CTkFrame(panel, fg_color="transparent")
        search_bar.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 4))
        search_bar.grid_columnconfigure(0, weight=1)
        self.acct_search_var = tk.StringVar(value="")
        self.acct_search_entry = self._entry(
            search_bar, self.acct_search_var, placeholder="搜索邮箱 · 输入即过滤 · Esc 清空"
        )
        self.acct_search_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.acct_search_var.trace_add("write", lambda *_: self._schedule_account_filter())
        self.acct_search_entry.bind("<Return>", lambda _e: self._apply_account_filter())
        self.acct_search_entry.bind("<Escape>", lambda _e: self.acct_search_var.set(""))
        self.acct_search_btn = self._primary_btn(
            search_bar, "搜索", self._apply_account_filter, width=72, height=32
        )
        self.acct_search_btn.grid(row=0, column=1, sticky="e")
        self.acct_clear_search_btn = self._ghost_btn(
            search_bar, "清空", lambda: self.acct_search_var.set(""), width=64, height=32
        )
        self.acct_clear_search_btn.grid(row=0, column=2, sticky="e", padx=(8, 0))

        wrap = tk.Frame(panel, bg=UI["surface_raised"], highlightthickness=0)
        wrap.grid(row=2, column=0, sticky="nsew", padx=8, pady=(0, 10))
        wrap.grid_rowconfigure(0, weight=1)
        wrap.grid_columnconfigure(0, weight=1)
        self.acct_canvas = tk.Canvas(
            wrap, bg=UI["surface_raised"], highlightthickness=0, bd=0
        )
        acct_sb = tk.Scrollbar(wrap, command=self.acct_canvas.yview)
        self.acct_canvas.configure(yscrollcommand=acct_sb.set)
        self.acct_canvas.grid(row=0, column=0, sticky="nsew")
        acct_sb.grid(row=0, column=1, sticky="ns")
        self.acct_inner = tk.Frame(self.acct_canvas, bg=UI["surface_raised"])
        self._acct_win = self.acct_canvas.create_window((0, 0), window=self.acct_inner, anchor="nw")
        self.acct_inner.bind(
            "<Configure>",
            lambda _e: self.acct_canvas.configure(scrollregion=self.acct_canvas.bbox("all")),
        )
        self.acct_canvas.bind(
            "<Configure>",
            lambda e: self.acct_canvas.itemconfigure(self._acct_win, width=e.width),
        )

        self._bind_acct_wheel(self.acct_canvas)
        self._bind_acct_wheel(self.acct_inner)
        self.acct_scroll = self.acct_inner

        self.acct_count_var = tk.StringVar(value="账号: 0 / 已铸: 0")
        ctk.CTkLabel(
            panel,
            textvariable=self.acct_count_var,
            font=FONT_MONO_SM,
            text_color=UI["muted"],
            anchor="w",
        ).grid(row=3, column=0, sticky="ew", padx=12, pady=(0, 10))

        self._acct_rows: dict[str, dict] = {}
        self._acct_all: list = []  # full cache for filtering
        self.refresh_accounts_list()

    def refresh_accounts_list(self):
        self._acct_all = _load_registered_accounts()
        self._acct_dirty = False
        _cpa_status_cache["key"] = None
        self._apply_account_filter()

    def _schedule_account_filter(self):
        job = getattr(self, "_search_job", None)
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        self._search_job = self.root.after(160, self._apply_account_filter)

    def _apply_account_filter(self):
        """Rebuild visible rows by current search box text (case-insensitive substring)."""
        try:
            for child in list(self.acct_scroll.winfo_children()):
                child.destroy()
        except Exception:
            pass
        self._acct_rows = {}
        q = (self.acct_search_var.get() if hasattr(self, "acct_search_var") else "").strip().lower()
        status_map = _cpa_status_map()
        probe_map = getattr(self, "_acct_probe", {}) or {}
        shown = 0
        minted_shown = 0
        expired_shown = 0
        live_ok = 0
        live_bad = 0
        total_minted = 0
        total_expired = 0
        for acc in self._acct_all:
            email = acc.get("email", "")
            if not email:
                continue
            st = status_map.get(email.lower())
            live = (probe_map.get(email.lower()) or {}).get("live")
            if st:
                total_minted += 1
                if st == "expired" or live == "expired":
                    total_expired += 1
            if live == "ok":
                live_ok += 1
            elif live in ("expired", "error"):
                live_bad += 1
            if q and q not in email.lower():
                continue
            self._add_account_row(
                email,
                status=st,
                password=acc.get("password", ""),
                sso=acc.get("sso", ""),
            )
            shown += 1
            if st:
                minted_shown += 1
                if st == "expired" or live == "expired":
                    expired_shown += 1
        if shown == 0:
            self._show_acct_empty(q)
        total = len(self._acct_all)
        probed = sum(1 for v in probe_map.values() if v.get("live"))
        extra = f" / 实测可用 {live_ok} 失效 {live_bad}" if probed else ""
        if q:
            self.acct_count_var.set(
                f"显示: {shown} (已铸 {minted_shown} / 过期 {expired_shown}) / "
                f"总: {total} (已铸 {total_minted} / 过期 {total_expired}){extra}"
            )
        else:
            self.acct_count_var.set(
                f"账号: {total} / 已铸: {total_minted} / 过期: {total_expired}{extra}"
            )

    def _show_acct_empty(self, query: str):
        box = tk.Frame(self.acct_inner, bg=UI["surface2"], highlightbackground=UI["border"], highlightthickness=1)
        box.pack(fill="x", pady=(8, 4), padx=0)
        if query:
            title = f"没有匹配「{query}」的邮箱"
            sub = "换个关键字，或点清空看全部。"
            action = "清空搜索"
            cmd = lambda: self.acct_search_var.set("")
        else:
            title = "还没有账号"
            sub = "去配置页填好邮箱后端，点底部「开始注册」。成功号会立刻出现在这里。"
            action = "去配置"
            cmd = lambda: self._select_tab("config")
        tk.Label(
            box, text=title, font=FONT_SECTION, bg=UI["surface2"], fg=UI["ink"], anchor="w"
        ).pack(fill="x", padx=16, pady=(16, 4))
        tk.Label(
            box, text=sub, font=FONT_UI_SM, bg=UI["surface2"], fg=UI["muted"], anchor="w", justify="left"
        ).pack(fill="x", padx=16, pady=(0, 10))
        btn = self._tk_btn(box, action, cmd, primary=True, width=88)
        btn.pack(anchor="w", padx=16, pady=(0, 16))
        self._bind_acct_wheel(box)

    def _row_status_parts(self, email: str, status) -> tuple[str, str]:
        probe = (getattr(self, "_acct_probe", {}) or {}).get(email.lower()) or {}
        live = probe.get("live")
        if probe.get("tag") == "error" or live == "error":
            return UI["error"], "● error"
        if live == "ok":
            return UI["success"], "● 可用"
        if live == "expired":
            return UI["error"], "● 失效"
        if status == "valid":
            return UI["success"], "● 未测"
        if status == "expired":
            return UI["error"], "● 过期"
        return UI["muted"], "● 未铸"

    def _paint_row_status(self, email: str):
        info = self._acct_rows.get(email.lower())
        if not info:
            return
        status = _cpa_status_map().get(email.lower())
        color, text = self._row_status_parts(email, status)
        try:
            info["status_lbl"].configure(text=text, fg=color)
        except Exception:
            pass

    def _add_account_row(self, email: str, *, status, password: str, sso: str):
        row = tk.Frame(
            self.acct_inner,
            bg=UI["surface2"],
            highlightbackground=UI["border"],
            highlightthickness=1,
        )
        row.pack(fill="x", pady=(0, 3), padx=0)
        row.grid_columnconfigure(0, weight=1)

        disp = email if len(email) <= 34 else email[:31] + "..."
        lbl = tk.Label(
            row,
            text=disp,
            font=FONT_MONO_SM,
            bg=UI["surface2"],
            fg=UI["ink"],
            anchor="w",
            cursor="hand2",
        )
        lbl.grid(row=0, column=0, sticky="ew", padx=(10, 6), pady=8)
        open_detail = lambda _e=None, em=email, pw=password, ss=sso: self._open_account_detail(em, pw, ss)
        lbl.bind("<Button-1>", open_detail)
        row.bind("<Button-1>", open_detail)
        lbl.bind("<Button-3>", lambda _e, e=email: self._copy_to_clip(e))

        color, text = self._row_status_parts(email, status)
        status_lbl = tk.Label(
            row, text=text, font=FONT_UI_SM, bg=UI["surface2"], fg=color, width=8, anchor="w"
        )
        status_lbl.grid(row=0, column=1, padx=(0, 6), pady=6)

        model_btn = self._tk_btn(row, "模型", lambda e=email: self._list_models_one(e), width=52)
        model_btn.grid(row=0, column=2, padx=(0, 4), pady=5)
        test_btn = self._tk_btn(row, "测试", lambda e=email: self._test_hello_one(e), width=52)
        test_btn.grid(row=0, column=3, padx=(0, 4), pady=5)
        btn = self._tk_btn(
            row, "续期", lambda e=email, p=password, s=sso: self._remint_one(e, p, s), primary=True, width=52
        )
        btn.grid(row=0, column=4, padx=(0, 4), pady=5)
        push_btn = self._tk_btn(row, "补传", lambda e=email: self._push_one_cpa(e), width=52)
        push_btn.grid(row=0, column=5, padx=(0, 4), pady=5)
        del_btn = self._tk_btn(row, "删除", lambda e=email: self._delete_one_account(e), danger=True, width=52)
        del_btn.grid(row=0, column=6, padx=(0, 8), pady=5)
        if not status:
            model_btn.configure(state="disabled")
            test_btn.configure(state="disabled")
            push_btn.configure(state="disabled")
        hover_bits = (row, lbl, status_lbl)

        def _enter(_e=None, bits=hover_bits):
            for w in bits:
                try:
                    w.configure(bg=UI["row_hover"])
                except Exception:
                    pass

        def _leave(_e=None, host=row, bits=hover_bits):
            try:
                x, y = host.winfo_pointerxy()
                rx, ry = host.winfo_rootx(), host.winfo_rooty()
                if rx <= x <= rx + host.winfo_width() and ry <= y <= ry + host.winfo_height():
                    return
            except Exception:
                pass
            for w in bits:
                try:
                    w.configure(bg=UI["surface2"])
                except Exception:
                    pass

        for w in hover_bits:
            w.bind("<Enter>", _enter)
            w.bind("<Leave>", _leave)
        self._bind_acct_wheel(row)
        if email.lower() in getattr(self, "_busy_emails", set()):
            for b in (btn, model_btn, test_btn, push_btn, del_btn):
                try:
                    b.configure(state="disabled")
                except Exception:
                    pass
        self._acct_rows[email.lower()] = {
            "row": row,
            "btn": btn,
            "model_btn": model_btn,
            "test_btn": test_btn,
            "push_btn": push_btn,
            "del_btn": del_btn,
            "lbl": lbl,
            "status_lbl": status_lbl,
            "password": password,
            "sso": sso,
        }

    def _copy_to_clip(self, text: str, label: str = ""):
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            shown = label or (text if len(text) <= 48 else text[:45] + "...")
            self.log(f"[*] 已复制: {shown}")
            self._toast(f"已复制 {shown}", "ok")
        except Exception as e:
            self.log(f"[!] 复制失败: {e}")
            self._toast(f"复制失败: {e}", "err")

    def _ask_confirm(self, title: str, message: str, *, ok_text: str = "确定", danger: bool = False) -> bool:
        result = {"ok": False}
        win = ctk.CTkToplevel(self.root)
        win.title(title)
        win.configure(fg_color=UI["bg"])
        win.resizable(False, False)
        self._center_window(win, 440, 200)
        grabbed = False
        try:
            win.transient(self.root)
            win.update_idletasks()
            try:
                win.deiconify()
            except Exception:
                pass
            win.lift()
            try:
                win.wait_visibility()
            except Exception:
                pass
            win.grab_set()
            grabbed = True
        except Exception:
            pass
        box = ctk.CTkFrame(
            win, fg_color=UI["surface_raised"], border_width=1, border_color=UI["border"], corner_radius=R
        )
        box.pack(fill="both", expand=True, padx=16, pady=16)
        box.grid_rowconfigure(0, weight=1)
        box.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            box,
            text=message,
            font=FONT_UI,
            text_color=UI["ink"],
            justify="left",
            wraplength=380,
            anchor="w",
        ).grid(row=0, column=0, sticky="nsew", padx=14, pady=(12, 8))
        ops = ctk.CTkFrame(box, fg_color="transparent")
        ops.grid(row=1, column=0, sticky="e", padx=14, pady=(0, 12))

        def finish(ok: bool):
            result["ok"] = ok
            if grabbed:
                try:
                    win.grab_release()
                except Exception:
                    pass
            try:
                win.destroy()
            except Exception:
                pass

        self._ghost_btn(ops, "取消", lambda: finish(False), width=72, height=30).pack(side="left", padx=(0, 8))
        if danger:
            ctk.CTkButton(
                ops,
                text=ok_text,
                width=72,
                height=30,
                corner_radius=R,
                fg_color=UI["error"],
                hover_color=UI["error"],
                text_color="#FFFFFF",
                font=FONT_UI_SM,
                command=lambda: finish(True),
            ).pack(side="left")
        else:
            self._primary_btn(ops, ok_text, lambda: finish(True), width=72, height=30).pack(side="left")
        win.protocol("WM_DELETE_WINDOW", lambda: finish(False))
        win.bind("<Escape>", lambda _e: finish(False))
        win.bind("<Return>", lambda _e: finish(True))
        try:
            win.focus_force()
        except Exception:
            pass
        self.root.wait_window(win)
        return bool(result["ok"])

    def _cpa_dirs_for_delete(self) -> list[str]:
        dirs: list[str] = []
        try:
            self._sync_cpa_config_from_ui()
        except Exception:
            pass
        for raw in (_resolve_cpa_auth_dir(), str(config.get("cpa_hotload_dir") or "").strip()):
            if not raw:
                continue
            p = os.path.expanduser(raw)
            if not os.path.isabs(p):
                p = os.path.join(_project_root(), p)
            if p not in dirs:
                dirs.append(p)
        return dirs

    def _unlink_cpa_for_email(self, email: str) -> list[str]:
        from cpa_xai.schema import credential_file_name

        target = (email or "").strip().lower()
        name = credential_file_name(email)
        removed: list[str] = []
        for d in self._cpa_dirs_for_delete():
            if not os.path.isdir(d):
                continue
            candidates: set[str] = set()
            direct = os.path.join(d, name)
            if os.path.isfile(direct):
                candidates.add(direct)
            try:
                for fn in os.listdir(d):
                    if not (fn.startswith("xai-") and fn.endswith(".json")):
                        continue
                    fp = os.path.join(d, fn)
                    try:
                        with open(fp, encoding="utf-8") as f:
                            rec = json.loads(f.read())
                    except Exception:
                        continue
                    if isinstance(rec, dict) and str(rec.get("email") or "").strip().lower() == target:
                        candidates.add(fp)
            except OSError:
                continue
            for fp in candidates:
                try:
                    os.remove(fp)
                    removed.append(fp)
                except OSError as e:
                    self.log(f"[!] 删除失败 {fp}: {e}")
        return removed

    def _delete_one_account(self, email: str):
        email = (email or "").strip()
        if not email:
            return
        if email.lower() in getattr(self, "_busy_emails", set()):
            self.log(f"[!] {email} 正在操作，先等续期/测试结束再删")
            self._toast(f"{email} 正在操作，稍后再删", "warn")
            return
        if not self._ask_confirm(
            "删除账号",
            f"删除 {email}？\n将从本地账本和 CPA 文件移除，不可恢复。",
            ok_text="删除",
            danger=True,
        ):
            return
        try:
            from cpa_xai.accounts import remove_registered_account

            ledger = remove_registered_account(_project_root(), email)
        except Exception as e:
            self.log(f"[!] 删除账本失败 {email}: {e}")
            return
        cpa_files = self._unlink_cpa_for_email(email)
        probe = getattr(self, "_acct_probe", None)
        if isinstance(probe, dict):
            probe.pop(email.lower(), None)
        _cpa_status_cache["key"] = None
        files = [os.path.basename(p) for p in ledger.get("files") or []]
        extra = f"，CPA {len(cpa_files)} 个" if cpa_files else "，无 CPA 文件"
        where = "、".join(files) if files else "账本无此行"
        self.log(f"[*] 已删除 {email}：{where}{extra}")
        detail = (getattr(self, "_detail_windows", {}) or {}).pop(email.lower(), None)
        if detail is not None:
            try:
                detail.destroy()
            except Exception:
                pass
        self._toast(f"已删除 {email}", "warn")
        self.refresh_accounts_list()

    def _clash_cfg(self) -> tuple[str, str, str]:
        base = self.clash_api_base_var.get().strip() if hasattr(self, "clash_api_base_var") else str(config.get("clash_api_base") or "")
        secret = self.clash_api_secret_var.get().strip() if hasattr(self, "clash_api_secret_var") else str(config.get("clash_api_secret") or "")
        group = self.clash_group_var.get().strip() if hasattr(self, "clash_group_var") else str(config.get("clash_group") or "")
        return base, secret, group

    def _set_clash_status(self, text: str):
        var = getattr(self, "clash_status_var", None)
        if var is None:
            return
        try:
            var.set(text)
        except Exception:
            pass

    def _refresh_clash_nodes(self):
        if not hasattr(self, "clash_status_var"):
            return
        base, secret, preferred = self._clash_cfg()
        self._set_clash_status("正在读取 Clash …")

        def worker():
            try:
                from clash_api import list_proxy_groups, pick_default_group

                groups = list_proxy_groups(base, secret)
                chosen = pick_default_group(groups, preferred)
                self._clash_groups = groups

                def apply():
                    try:
                        names = [g["name"] for g in groups] or [""]
                        self.clash_group_combo.configure(values=names)
                        if chosen:
                            self.clash_group_var.set(chosen["name"])
                            nodes = chosen.get("all") or [""]
                            self.clash_node_combo.configure(values=nodes)
                            now = chosen.get("now") or (nodes[0] if nodes else "")
                            self.clash_node_var.set(now)
                            self._set_clash_status(
                                f"已连接 · {chosen['name']} · 当前 {now} · {len(nodes)} 个节点"
                            )
                        else:
                            self._set_clash_status("Clash 里没有策略组")
                    except Exception:
                        pass

                self.root.after(0, apply)
            except Exception as e:
                self.root.after(0, lambda err=str(e): self._set_clash_status(f"连接失败: {err}"))

        threading.Thread(target=worker, daemon=True).start()

    def _on_clash_group_change(self):
        name = self.clash_group_var.get().strip()
        groups = getattr(self, "_clash_groups", None) or []
        for g in groups:
            if g.get("name") == name:
                nodes = g.get("all") or [""]
                self.clash_node_combo.configure(values=nodes)
                now = g.get("now") or (nodes[0] if nodes else "")
                self.clash_node_var.set(now)
                return

    def _apply_clash_node(self):
        base, secret, group = self._clash_cfg()
        node = self.clash_node_var.get().strip()
        if not node:
            self.log("[!] 没有可切换的节点")
            return
        self._set_clash_status(f"切换到 {node} …")

        def worker():
            try:
                from clash_api import switch_proxy

                switch_proxy(base, group, node, secret)

                def done():
                    config["clash_api_base"] = base
                    config["clash_api_secret"] = secret
                    config["clash_group"] = group
                    save_config()
                    self._set_clash_status(f"当前 {group} · {node}")

                self.log(f"[*] Clash 已切换: {group} → {node}")
                self.root.after(0, done)
            except Exception as e:
                self.log(f"[!] Clash 切换失败: {e}")
                self.root.after(0, lambda err=str(e): self._set_clash_status(f"切换失败: {err}"))

        threading.Thread(target=worker, daemon=True).start()

    def _on_clash_random_toggle(self):
        on = bool(self.clash_random_var.get()) if hasattr(self, "clash_random_var") else False
        state = "normal" if on else "disabled"
        if hasattr(self, "clash_keyword_entry"):
            self.clash_keyword_entry.configure(state=state)
        if hasattr(self, "clash_random_btn"):
            self.clash_random_btn.configure(state=("normal" if on else "disabled"))

    def _current_clash_nodes(self) -> list:
        group = self.clash_group_var.get().strip() if hasattr(self, "clash_group_var") else ""
        for g in getattr(self, "_clash_groups", None) or []:
            if g.get("name") == group:
                return list(g.get("all") or [])
        return []

    def _switch_clash_random_sync(self, logf=None) -> str:
        """Pick a keyword-matching node and switch. Returns node name."""
        from clash_api import pick_random_node, switch_proxy

        base, secret, group = self._clash_cfg()
        keyword = ""
        if hasattr(self, "clash_keyword_var"):
            keyword = self.clash_keyword_var.get().strip()
        else:
            keyword = str(config.get("clash_random_keyword") or "").strip()
        if not keyword:
            raise RuntimeError("随机切换已开，但没有填关键字")
        nodes = self._current_clash_nodes()
        if not nodes:
            from clash_api import list_proxy_groups, pick_default_group

            groups = list_proxy_groups(base, secret)
            self._clash_groups = groups
            chosen = pick_default_group(groups, group)
            nodes = list((chosen or {}).get("all") or [])
            if chosen:
                group = chosen["name"]
        current = self.clash_node_var.get().strip() if hasattr(self, "clash_node_var") else ""
        node = pick_random_node(nodes, keyword, current)
        switch_proxy(base, group, node, secret)
        if hasattr(self, "clash_node_var"):
            def apply():
                self.clash_node_var.set(node)
                self._set_clash_status(f"随机 · {group} · {node}")

            self.root.after(0, apply)
        msg = f"Clash 随机切换: {group} → {node}（关键字 {keyword}）"
        if logf:
            logf(f"[*] {msg}")
        else:
            self.log(f"[*] {msg}")
        return node

    def _random_clash_node(self):
        if hasattr(self, "clash_random_var") and not self.clash_random_var.get():
            self.log("[!] 先打开「随机切换」并填写关键字")
            return
        keyword = self.clash_keyword_var.get().strip() if hasattr(self, "clash_keyword_var") else ""
        if not keyword:
            self.log("[!] 随机切换必须填写关键字，例如 香港 / 日本 / JP")
            return
        self._set_clash_status("随机切换中 …")

        def worker():
            try:
                node = self._switch_clash_random_sync()

                def done():
                    config["clash_random_enabled"] = True
                    config["clash_random_keyword"] = keyword
                    save_config()
                    self._set_clash_status(f"随机已切到 {node}")

                self.root.after(0, done)
            except Exception as e:
                self.log(f"[!] 随机切换失败: {e}")
                self.root.after(0, lambda err=str(e): self._set_clash_status(f"随机失败: {err}"))

        threading.Thread(target=worker, daemon=True).start()

    def _test_clash_delay(self):
        base, secret, _group = self._clash_cfg()
        node = self.clash_node_var.get().strip()
        if not node:
            return
        self._set_clash_status(f"测延迟 {node} …")

        def worker():
            try:
                from clash_api import test_node_delay

                delay = test_node_delay(base, node, secret)
                if delay is None:
                    msg = f"{node} 超时或不可用"
                else:
                    msg = f"{node}  {delay} ms"
                self.log(f"[*] Clash 延迟: {msg}")
                self.root.after(0, lambda: self._set_clash_status(msg))
            except Exception as e:
                self.root.after(0, lambda err=str(e): self._set_clash_status(f"测延迟失败: {err}"))

        threading.Thread(target=worker, daemon=True).start()

    def _open_account_detail(self, email: str, password: str, sso: str):
        existing = (getattr(self, "_detail_windows", {}) or {}).get(email.lower())
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.lift()
                    existing.focus_force()
                    return
            except Exception:
                pass
        win = ctk.CTkToplevel(self.root)
        win.title(email)
        win.configure(fg_color=UI["bg"])
        self._center_window(win, 560, 360)
        try:
            win.transient(self.root)
        except Exception:
            pass
        self._detail_windows[email.lower()] = win
        def _on_detail_close():
            self._detail_windows.pop(email.lower(), None)
            try:
                win.destroy()
            except Exception:
                pass
        win.protocol("WM_DELETE_WINDOW", _on_detail_close)
        win.bind("<Escape>", lambda _e: _on_detail_close())
        box = ctk.CTkFrame(win, fg_color=UI["surface_raised"], border_width=1, border_color=UI["border"], corner_radius=R)
        box.pack(fill="both", expand=True, padx=16, pady=16)
        box.grid_columnconfigure(1, weight=1)

        def row_of(r, label, value, *, secret=False, copy_label=""):
            ctk.CTkLabel(box, text=label, font=FONT_UI_SM, text_color=UI["muted"], width=56, anchor="w").grid(
                row=r, column=0, sticky="nw", padx=(14, 8), pady=8
            )
            shown = tk.StringVar(value=("••••••••" if secret else value) or "（空）")
            ent = self._entry(box, shown)
            if secret:
                ent.configure(show="*")
            ent.grid(row=r, column=1, sticky="ew", pady=8)
            ops = ctk.CTkFrame(box, fg_color="transparent")
            ops.grid(row=r, column=2, sticky="e", padx=(8, 14), pady=8)
            if secret:
                visible = {"on": False}

                def toggle():
                    visible["on"] = not visible["on"]
                    if visible["on"]:
                        shown.set(value or "")
                        ent.configure(show="")
                        eye.configure(text="隐藏")
                    else:
                        shown.set("••••••••" if value else "（空）")
                        ent.configure(show="*")
                        eye.configure(text="显示")

                eye = self._ghost_btn(ops, "显示", toggle, width=56, height=28)
                eye.pack(side="left", padx=(0, 6))
            self._ghost_btn(
                ops, "复制", lambda v=value, n=copy_label or label: self._copy_to_clip(v, n), width=56, height=28
            ).pack(side="left")

        row_of(0, "邮箱", email, copy_label="邮箱")
        row_of(1, "密码", password, secret=True, copy_label="密码")
        row_of(2, "SSO", sso, secret=True, copy_label="SSO")
        ctk.CTkLabel(
            box,
            text="点「显示」查看明文。密码和 SSO 不会写进日志。",
            font=FONT_UI_SM,
            text_color=UI["muted"],
            anchor="w",
        ).grid(row=3, column=0, columnspan=3, sticky="ew", padx=14, pady=(4, 8))
        foot = ctk.CTkFrame(box, fg_color="transparent")
        foot.grid(row=4, column=0, columnspan=3, sticky="e", padx=14, pady=(0, 12))
        self._ghost_btn(foot, "关闭", _on_detail_close, width=72, height=28).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            foot,
            text="删除此号",
            width=88,
            height=28,
            corner_radius=R,
            fg_color=UI["error"],
            hover_color=UI["error"],
            text_color="#FFFFFF",
            font=FONT_UI_SM,
            command=lambda: self._delete_one_account(email),
        ).pack(side="left")

    def _push_one_cpa(self, email: str):
        if not self._begin_cpa_job(email):
            return
        self._sync_cpa_config_from_ui()
        save_config()
        info = self._acct_rows.get(email.lower())
        if info and info.get("push_btn") is not None:
            info["push_btn"].configure(state="disabled", text="传…")
        self.log(f"[cpa] 补传 {email} …")

        def worker():
            try:
                import cpa_export
                from cpa_xai.schema import credential_file_name

                path = cpa_export.resolve_cpa_auth_dir(config) / credential_file_name(email)
                if not path.is_file():
                    self.log(f"[cpa] {email} 没有本地 xai 文件，无法补传")
                    return
                cfg = config.copy()
                cfg["cpa_management_upload_enabled"] = True
                up = cpa_export.upload_cpa_auth_file(path, cfg, log_callback=lambda m: self.log(m))
                self.log(f"[cpa] 已补传 {email}: status={up.get('status')} name={up.get('name')}")
            except Exception as e:
                self.log(f"[cpa] 补传失败 {email}: {e}")
            finally:
                def restore():
                    row = self._acct_rows.get(email.lower())
                    if row and row.get("push_btn") is not None:
                        try:
                            row["push_btn"].configure(state="normal", text="补传")
                        except Exception:
                            pass
                    self._end_cpa_job(email)

                self.root.after(0, restore)

        threading.Thread(target=worker, daemon=True).start()

    def _set_theme(self, name: str):
        if self.is_running:
            self.log("[!] 任务运行中不能切换主题")
            self._toast("任务运行中不能切换主题", "warn")
            return
        key = apply_ui_theme(name)
        config["ui_theme"] = key
        save_config()
        self._theme = key
        current = getattr(self, "_tab_current", "config")
        job = getattr(self, "_search_job", None)
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        self._search_job = None
        try:
            if self._tutorial_window is not None and self._tutorial_window.winfo_exists():
                self._tutorial_window.destroy()
        except Exception:
            pass
        self._tutorial_window = None
        self._hide_toast()
        self._detail_windows = {}
        for child in list(self.root.winfo_children()):
            try:
                child.destroy()
            except Exception:
                pass
        self.setup_ui()
        if current:
            self._select_tab(current)
        self.log(f"[*] 已切换到{'深色' if key == 'dark' else '浅色'}主题")
        self._toast(f"已切换到{'深色' if key == 'dark' else '浅色'}主题", "ok")

    def _show_text_dialog(self, title: str, body_text: str, copy_label: str = "结果"):
        win = ctk.CTkToplevel(self.root)
        win.title(title)
        win.configure(fg_color=UI["bg"])
        self._center_window(win, 640, 500)
        try:
            win.transient(self.root)
        except Exception:
            pass
        win.bind("<Escape>", lambda _e: win.destroy())
        box = ctk.CTkFrame(
            win, fg_color=UI["surface_raised"], border_width=1, border_color=UI["border"], corner_radius=R
        )
        box.pack(fill="both", expand=True, padx=16, pady=16)
        box.grid_rowconfigure(1, weight=1)
        box.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(box, text=title, font=FONT_SECTION, text_color=UI["ink"], anchor="w", wraplength=560).grid(
            row=0, column=0, sticky="ew", padx=14, pady=(12, 8)
        )
        body = ctk.CTkTextbox(
            box, font=FONT_MONO, fg_color=UI["log_bg"], text_color=UI["log_ink"], corner_radius=R, wrap="word"
        )
        body.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 10))
        body.insert("1.0", (body_text or "") + "\n")
        body.configure(state="disabled")
        ops = ctk.CTkFrame(box, fg_color="transparent")
        ops.grid(row=2, column=0, sticky="e", padx=14, pady=(0, 12))
        if (body_text or "").strip():
            self._ghost_btn(
                ops, "复制", lambda: self._copy_to_clip(body_text, copy_label), width=72, height=30
            ).pack(side="left", padx=(0, 8))
        self._primary_btn(ops, "关闭", win.destroy, width=72, height=30).pack(side="left")

    def _load_acct_record(self, email: str):
        import cpa_export
        from cpa_xai.schema import credential_file_name

        auth_dir = cpa_export.resolve_cpa_auth_dir(config)
        path = auth_dir / credential_file_name(email)
        if not path.is_file():
            target = (email or "").strip().lower()
            path = None
            try:
                for fn in os.listdir(auth_dir):
                    if not (fn.startswith("xai-") and fn.endswith(".json")):
                        continue
                    fp = os.path.join(str(auth_dir), fn)
                    try:
                        with open(fp, encoding="utf-8") as f:
                            rec = json.loads(f.read())
                    except Exception:
                        continue
                    if isinstance(rec, dict) and str(rec.get("email") or "").strip().lower() == target:
                        return rec
            except OSError:
                pass
            raise FileNotFoundError("没有本地 xai 文件")
        rec = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rec, dict):
            rec = {}
        return rec

    def _list_models_one(self, email: str):
        if not self._begin_cpa_job(email):
            return
        self._sync_cpa_config_from_ui()
        info = self._acct_rows.get(email.lower())
        if info and info.get("model_btn") is not None:
            info["model_btn"].configure(state="disabled", text="…")
        self.log(f"[cpa] 拉取模型列表 {email} …")

        def worker():
            text = ""
            err = ""
            try:
                import cpa_export

                rec = self._load_acct_record(email)
                acc = cpa_export.list_account_models(rec, config)
                gate = cpa_export.list_gateway_models(config)
                acc_ids = acc.get("model_ids") or []
                gate_ids = gate.get("model_ids") or []
                parts = [
                    f"本账号（cli-chat-proxy）{acc.get('detail') or ''}",
                    "\n".join(acc_ids) if acc_ids else "（只有上游返回的这些，当前就是这些 id）",
                    "",
                    f"CPA 网关目录 {gate.get('base') or ''} {gate.get('detail') or ''}",
                    "\n".join(gate_ids) if gate_ids else "（网关目录为空或未配置）",
                ]
                text = "\n".join(parts)
                self.log(
                    f"[cpa] {email} 本账号模型 {len(acc_ids)} 个: {', '.join(acc_ids) or '无'}；"
                    f"网关 {len(gate_ids)} 个"
                )
            except Exception as e:
                err = str(e)
                text = err
                self.log(f"[cpa] 拉取模型异常 {email}: {e}")
            finally:
                def done():
                    info2 = self._acct_rows.get(email.lower())
                    if info2 and info2.get("model_btn") is not None:
                        try:
                            info2["model_btn"].configure(state="normal", text="模型")
                        except Exception:
                            pass
                    self._end_cpa_job(email)
                    self._show_text_dialog(f"可用模型 · {email}", text or err, "模型列表")

                self.root.after(0, done)

        threading.Thread(target=worker, daemon=True).start()

    def _test_hello_one(self, email: str):
        if not self._begin_cpa_job(email):
            return
        self._sync_cpa_config_from_ui()
        info = self._acct_rows.get(email.lower())
        if info and info.get("test_btn") is not None:
            info["test_btn"].configure(state="disabled", text="…")
        self.log(f"[cpa] hello 测试 {email} …")

        def worker():
            row = None
            err = ""
            try:
                import cpa_export

                rec = self._load_acct_record(email)
                row = cpa_export.probe_cpa_hello(rec, config)
                self._acct_probe[email.lower()] = row
                if row.get("ok"):
                    self.log(f"[cpa] {email} hello 成功 · {row.get('model_used')}")
                else:
                    self.log(f"[cpa] {email} error: {row.get('detail')}")
            except Exception as e:
                err = str(e)
                self._acct_probe[email.lower()] = {"live": "error", "tag": "error", "detail": err}
                self.log(f"[cpa] hello 异常 {email}: {e}")
            finally:
                def done():
                    info2 = self._acct_rows.get(email.lower())
                    if info2 and info2.get("test_btn") is not None:
                        info2["test_btn"].configure(state="normal", text="测试")
                    self._paint_row_status(email)
                    title = f"hello · {email}"
                    if row and row.get("ok"):
                        title = f"hello 成功 · {email}"
                    elif row or err:
                        title = f"error · {email}"
                    chunks = []
                    if err:
                        chunks.append(err)
                    if row:
                        if row.get("model_used"):
                            chunks.append(f"使用模型：{row.get('model_used')}")
                        chunks.append(f"状态：{row.get('detail')}")
                        if row.get("upstream"):
                            chunks.append("上游返回：\n" + str(row.get("upstream")))
                    self._show_text_dialog(title, "\n\n".join(chunks), "上游结果")
                    self._end_cpa_job(email)

                self.root.after(0, done)

        threading.Thread(target=worker, daemon=True).start()

    def _probe_all_cpa(self):
        if self.is_running or int(getattr(self, "_cpa_jobs", 0) or 0) > 0:
            self.log("[!] 当前已有任务在运行，请先停止")
            self._toast("请先等当前任务结束", "warn")
            return
        if not self._begin_cpa_job():
            return
        self._sync_cpa_config_from_ui()
        save_config()
        self.log("[cpa] 拉取 CPA 网关 + 本账号模型目录 …")
        btn = getattr(self, "acct_probe_btn", None)
        if btn is not None:
            btn.configure(state="disabled")

        def worker():
            text = ""
            try:
                import cpa_export

                gate = cpa_export.list_gateway_models(config)
                gate_ids = gate.get("model_ids") or []
                parts = [
                    f"CPA 网关目录 {gate.get('base') or ''}  {gate.get('detail') or ''}",
                    "\n".join(gate_ids) if gate_ids else "（网关目录为空或未配置）",
                    "",
                    "本账号（cli-chat-proxy）：",
                ]
                recs = _load_registered_accounts()
                for acc in recs:
                    email = acc.get("email") or ""
                    try:
                        rec = self._load_acct_record(email)
                    except Exception:
                        parts.append(f"{email}\n  （无本地 xai 文件）")
                        continue
                    listed = cpa_export.list_account_models(rec, config)
                    ids = listed.get("model_ids") or []
                    parts.append(f"{email}\n  " + (", ".join(ids) if ids else listed.get("detail") or "无"))
                    self.log(f"[cpa] {email}: {', '.join(ids) or listed.get('detail')}")
                text = "\n".join(parts)
                self.log(f"[cpa] 网关模型 {len(gate_ids)} 个")
            except Exception as e:
                text = str(e)
                self.log(f"[cpa] 拉取全部模型异常: {e}")
            finally:
                def restore():
                    b = getattr(self, "acct_probe_btn", None)
                    if b is not None:
                        try:
                            b.configure(state="normal")
                        except Exception:
                            pass
                    self._end_cpa_job()
                    self._show_text_dialog("可用模型目录", text, "模型列表")

                self.root.after(0, restore)

        threading.Thread(target=worker, daemon=True).start()

    def _sync_cpa_config_from_ui(self) -> None:
        config["proxy"] = self.proxy_var.get().strip()
        if hasattr(self, "clash_api_base_var"):
            config["clash_api_base"] = self.clash_api_base_var.get().strip()
            config["clash_api_secret"] = self.clash_api_secret_var.get().strip()
            config["clash_group"] = self.clash_group_var.get().strip()
        if hasattr(self, "clash_random_var"):
            config["clash_random_enabled"] = bool(self.clash_random_var.get())
            config["clash_random_keyword"] = self.clash_keyword_var.get().strip()
        config["cpa_export_enabled"] = bool(self.cpa_export_enabled_var.get())
        config["cpa_auth_dir"] = self.cpa_auth_dir_var.get().strip() or "./cpa_auths"
        config["cpa_proxy"] = self.cpa_proxy_var.get().strip()
        config["cpa_base_url"] = self.cpa_base_url_var.get().strip() or "https://cli-chat-proxy.grok.com/v1"
        config["cpa_headless"] = bool(self.cpa_headless_var.get())
        config["cpa_probe_after_write"] = bool(self.cpa_probe_var.get())
        config["cpa_copy_to_hotload"] = bool(self.cpa_copy_to_hotload_var.get())
        config["cpa_hotload_dir"] = self.cpa_hotload_dir_var.get().strip()
        config["cpa_management_upload_enabled"] = bool(self.cpa_management_upload_var.get())
        config["cpa_management_base"] = self.cpa_management_base_var.get().strip()
        config["cpa_management_key"] = self.cpa_management_key_var.get().strip()
        try:
            config["cpa_mint_timeout_sec"] = max(30, int(self.cpa_mint_timeout_var.get()))
        except Exception:
            config["cpa_mint_timeout_sec"] = 300

    def _test_cpa_connectivity(self):
        self._sync_cpa_config_from_ui()
        save_config()
        self.log("[cpa] 开始测试 auth.x.ai / CPA management …")
        self.cpa_test_btn.configure(state="disabled")

        def worker():
            try:
                import cpa_export

                rows = cpa_export.test_cpa_connectivity(config)
                for row in rows:
                    mark = "OK" if row.get("ok") else "FAIL"
                    self.log(f"[cpa] [{mark}] {row.get('name')}: {row.get('detail')}")
            except Exception as e:
                self.log(f"[cpa] 连通测试异常: {e}")
            finally:
                def restore_test():
                    btn = getattr(self, "cpa_test_btn", None)
                    if btn is not None:
                        try:
                            btn.configure(state="normal")
                        except Exception:
                            pass

                self.root.after(0, restore_test)

        threading.Thread(target=worker, daemon=True).start()

    def _push_local_cpa(self):
        if self.is_running:
            self.log("[!] 当前已有任务在运行，请先停止")
            return
        self._sync_cpa_config_from_ui()
        save_config()
        if not config.get("cpa_management_base") or not config.get("cpa_management_key"):
            self.log("[!] 请先填写 CPA Management 地址和 API Key")
            return
        config["cpa_management_upload_enabled"] = True
        self.cpa_management_upload_var.set(True)
        save_config()
        self.log("[cpa] 开始补传本地 xai-*.json 到 CPA management …")
        for btn_name in ("cpa_push_btn", "acct_push_btn"):
            btn = getattr(self, btn_name, None)
            if btn is not None:
                btn.configure(state="disabled")

        def worker():
            try:
                import cpa_export

                result = cpa_export.push_local_cpa_auths(
                    config,
                    log_callback=lambda m: self.log(m),
                )
                self.log(
                    f"[cpa] 补传结束: 成功 {result.get('uploaded')}，"
                    f"跳过 {result.get('skipped')}，失败 {result.get('failed')}"
                )
            except Exception as e:
                self.log(f"[cpa] 补传异常: {e}")
            finally:
                def restore():
                    for name in ("cpa_push_btn", "acct_push_btn"):
                        b = getattr(self, name, None)
                        if b is not None:
                            b.configure(state="normal")

                self.root.after(0, restore)

        threading.Thread(target=worker, daemon=True).start()

    def _begin_cpa_job(self, email: str = "") -> bool:
        key = (email or "").strip().lower()
        if key and key in getattr(self, "_busy_emails", set()):
            self.log(f"[!] {email} 已有操作在进行")
            self._toast(f"{email} 已有操作在进行", "warn")
            return False
        if key:
            self._busy_emails.add(key)
        self._cpa_jobs = int(getattr(self, "_cpa_jobs", 0) or 0) + 1
        return True

    def _end_cpa_job(self, email: str = ""):
        key = (email or "").strip().lower()
        if key:
            self._busy_emails.discard(key)
        self._cpa_jobs = max(0, int(getattr(self, "_cpa_jobs", 0) or 0) - 1)

    def _remint_one(self, email: str, password: str, sso: str):
        if self.is_running:
            self.log("[!] 当前已有任务在运行，请先停止")
            self._toast("请先停止注册", "warn")
            return
        if not password:
            self.log(f"[!] {email} 缺少 password，无法 mint")
            self._toast(f"{email} 缺少密码，无法续期", "err")
            return
        if not self._begin_cpa_job(email):
            return
        self._sync_cpa_config_from_ui()
        save_config()
        cfg = config.copy()
        cfg["cpa_mint_required"] = False
        cfg["cpa_force_standalone"] = True
        cfg["cpa_mint_browser_reuse"] = False
        cfg["cpa_management_upload_enabled"] = True
        row_info = self._acct_rows.get(email.lower())
        if row_info is not None:
            row_info["btn"].configure(state="disabled", text="续期中…")
        self.log(f"[cpa] 续期开始: {email}")
        threading.Thread(
            target=self._remint_worker,
            args=(email, password, sso, cfg, row_info),
            daemon=True,
        ).start()

    def _renew_expired_cpa(self):
        if self.is_running or int(getattr(self, "_cpa_jobs", 0) or 0) > 0:
            self.log("[!] 当前已有任务在运行，请先停止")
            self._toast("请先等当前任务结束", "warn")
            return
        if not self._begin_cpa_job():
            return
        self._sync_cpa_config_from_ui()
        config["cpa_management_upload_enabled"] = True
        self.cpa_management_upload_var.set(True)
        save_config()
        self.log("[cpa] 开始续期过期凭证并推送到 CPA …")
        for name in ("acct_renew_btn", "acct_probe_btn"):
            btn = getattr(self, name, None)
            if btn is not None:
                btn.configure(state="disabled")
        self._renew_stop = False

        def worker():
            try:
                import cpa_export
                from cpa_xai.browser_confirm import shutdown_mint_browsers

                result = cpa_export.renew_expired_and_push(
                    config,
                    only_expired=True,
                    allow_browser=True,
                    log_callback=lambda m: self.log(m),
                    cancel=lambda: bool(getattr(self, "_renew_stop", False)),
                )
                self.log(
                    f"[cpa] 续期结束: 成功 {result.get('renewed')}，"
                    f"失败 {result.get('failed')}，跳过未过期 {result.get('skipped')} "
                    f"methods={result.get('methods')}"
                )
                try:
                    shutdown_mint_browsers()
                except Exception:
                    pass
            except Exception as e:
                self.log(f"[cpa] 续期异常: {e}")
            finally:
                def restore():
                    for n in ("acct_renew_btn", "acct_probe_btn"):
                        b = getattr(self, n, None)
                        if b is not None:
                            try:
                                b.configure(state="normal")
                            except Exception:
                                pass
                    self._end_cpa_job()
                    self.refresh_accounts_list()

                self.root.after(0, restore)

        threading.Thread(target=worker, daemon=True).start()

    def _remint_worker(self, email: str, password: str, sso: str, cfg: dict, row_info):
        try:
            import cpa_export
            from cpa_xai.browser_confirm import shutdown_mint_browsers
        except Exception as e:
            self.log(f"[cpa] 导入失败: {e}")
            self.root.after(0, lambda: (self._remint_btn_restore(row_info, email), self._end_cpa_job(email)))
            return
        logf = lambda m: self.log(m)
        try:
            result = cpa_export.renew_and_push(
                email,
                password,
                sso,
                config=cfg,
                log_callback=logf,
                allow_browser=True,
            )
            up = result.get("cpa_management_upload") or {}
            up_err = result.get("cpa_management_upload_error")
            if result.get("path"):
                self.log(f"[cpa] 本地已写: {result.get('path')}")
            if up:
                self.log(f"[cpa] 已上传 CPA management: status={up.get('status')} name={up.get('name')}")
            elif up_err:
                self.log(f"[cpa] 上传失败: {up_err}")
            if result.get("ok"):
                self.log(f"[cpa] 完成: {result.get('path')}")
                self.root.after(0, lambda: self._mark_row_minted(email))
            elif result.get("skipped"):
                self.log(f"[cpa] 跳过: {result.get('reason')}")
            else:
                self.log(f"[cpa] mint 未通过 probe: {result.get('error') or result}")
                if result.get("path"):
                    self.root.after(0, lambda: self._mark_row_minted(email))
        except Exception as e:
            self.log(f"[cpa] 异常: {e}")
        finally:
            try:
                shutdown_mint_browsers()
            except Exception:
                pass
            self.root.after(0, lambda: (self._remint_btn_restore(row_info, email), self._end_cpa_job(email)))

    def _mark_row_minted(self, email: str):
        self._acct_dirty = True
        _cpa_status_cache["key"] = None
        info = self._acct_rows.get(email.lower())
        if info is None:
            return
        try:
            info["btn"].configure(state="normal", text="续期")
        except Exception:
            pass
        for key in ("model_btn", "test_btn", "push_btn", "del_btn"):
            btn = info.get(key)
            if btn is not None:
                try:
                    btn.configure(state="normal")
                except Exception:
                    pass
        self._paint_row_status(email)

    def _remint_btn_restore(self, row_info, email: str = ""):
        info = self._acct_rows.get(email.lower()) if email else row_info
        if info is None:
            info = row_info
        if info is None:
            return
        try:
            info["btn"].configure(state="normal", text="续期")
        except Exception:
            pass
        for key in ("model_btn", "test_btn", "push_btn", "del_btn"):
            btn = info.get(key)
            if btn is not None:
                try:
                    btn.configure(state="normal")
                except Exception:
                    pass

    def _hide_mail_widgets(self):
        for w in (
            self._duck_lbl, self.api_key_entry,
            self._cf_base_lbl, self.cloudflare_api_base_entry,
            self._cf_key_lbl, self.cloudflare_api_key_entry,
            self._cf_auth_lbl, self.cloudflare_auth_mode_combo,
            self._cf_paths_lbl, self.cloudflare_paths_entry,
            self._cm_url_lbl, self.cloudmail_url_entry,
            self._cm_email_lbl, self.cloudmail_admin_email_entry,
            self._cm_pass_lbl, self.cloudmail_password_entry,
            self._dom_lbl, self.default_domains_entry,
        ):
            w.grid_forget()

    def _on_provider_change(self):
        provider = (self.email_provider_var.get() or "duckmail").strip().lower()
        self._hide_mail_widgets()
        row = 0
        titles = {
            "duckmail": "邮箱后端 · DuckMail",
            "yyds": "邮箱后端 · YYDS",
            "cloudflare": "邮箱后端 · Cloudflare",
            "cloudmail": "邮箱后端 · CloudMail",
        }
        self.mail_title.configure(text=titles.get(provider, "邮箱后端"))

        def place(lbl, widget):
            nonlocal row
            lbl.grid(row=row, column=0, sticky="w", pady=5, padx=(0, 8))
            widget.grid(row=row, column=1, sticky="ew", pady=5)
            row += 1

        if provider in ("duckmail", "yyds"):
            place(self._duck_lbl, self.api_key_entry)
            self._duck_lbl.configure(text="API Key" if provider == "duckmail" else "YYDS Key / JWT")
        elif provider == "cloudflare":
            place(self._cf_base_lbl, self.cloudflare_api_base_entry)
            place(self._cf_key_lbl, self.cloudflare_api_key_entry)
            place(self._cf_auth_lbl, self.cloudflare_auth_mode_combo)
            place(self._cf_paths_lbl, self.cloudflare_paths_entry)
            place(self._dom_lbl, self.default_domains_entry)
        elif provider == "cloudmail":
            place(self._cm_url_lbl, self.cloudmail_url_entry)
            place(self._cm_email_lbl, self.cloudmail_admin_email_entry)
            place(self._cm_pass_lbl, self.cloudmail_password_entry)
            place(self._dom_lbl, self.default_domains_entry)
        else:
            place(self._duck_lbl, self.api_key_entry)

    def _init_log_tags(self):
        tb = self._log_tb
        tags = {
            "time": {"foreground": "#777971"},
            "thread": {"foreground": "#A5A79F"},
            "level_info": {"foreground": "#A5A79F", "background": "#242622"},
            "level_ok": {"foreground": UI["log_ok"], "background": "#1B2A22"},
            "level_warn": {"foreground": UI["log_warn"], "background": "#2A2618"},
            "level_err": {"foreground": UI["log_err"], "background": "#2A1B1A"},
            "level_cpa": {"foreground": UI["log_cpa"], "background": "#2A1E1A"},
            "level_step": {"foreground": UI["log_step"], "background": "#242622"},
            "msg_info": {"foreground": UI["log_ink"]},
            "msg_ok": {"foreground": UI["log_ok"]},
            "msg_warn": {"foreground": UI["log_warn"]},
            "msg_err": {"foreground": UI["log_err"]},
            "msg_cpa": {"foreground": UI["log_cpa"]},
            "msg_step": {"foreground": UI["log_step"]},
            "sep": {"foreground": "#3A3C37"},
        }
        for name, cfg in tags.items():
            tb.tag_configure(name, **cfg)

    def _classify_log(self, message: str) -> str:
        m = message or ""
        low = m.lower()
        if m.startswith("[cpa]") or "[cpa]" in m:
            if "失败" in m or "异常" in m or "error" in low:
                return "err"
            if "跳过" in m:
                return "warn"
            return "cpa"
        if m.startswith("[+]") or "注册成功" in m:
            return "ok"
        if m.startswith("[-]") or m.startswith("[!]") or "失败" in m or "异常" in m or "错误" in m:
            return "err"
        if "停止" in m or "跳过" in m or "超时" in m or "未收到" in m:
            return "warn"
        if (
            m.startswith("[*]")
            or "开始第" in m
            or "打开注册" in m
            or "创建邮箱" in m
            or "拉取验证码" in m
            or "填写资料" in m
            or "等待 sso" in m
            or m.startswith("---")
            or "任务结束" in m
        ):
            return "step"
        return "info"

    def _split_thread_prefix(self, message: str):
        m = re.match(r"^\[T(\d+)\]\s*(.*)$", message or "")
        if m:
            return f"T{m.group(1)}", m.group(2)
        return "", message or ""

    def _level_label(self, kind: str) -> str:
        return {
            "ok": " OK ",
            "err": "ERR ",
            "warn": "WARN",
            "cpa": "CPA ",
            "step": "STEP",
            "info": "INFO",
        }.get(kind, "INFO")

    def log(self, message):
        self.ui_queue.put(("log", message))

    def _append_log_lines(self, messages: list):
        tb = self._log_tb
        try:
            yview = tb.yview()
            at_bottom = bool(yview) and yview[1] >= 0.995
        except Exception:
            at_bottom = True
        tb.configure(state="normal")
        now = datetime.datetime.now().strftime("%H:%M:%S")
        for message in messages:
            thread, body = self._split_thread_prefix(message)
            kind = self._classify_log(body)
            level = self._level_label(kind).strip()
            tb.insert("end", now + " ", ("time",))
            if thread:
                tb.insert("end", thread + " ", ("thread",))
            tb.insert("end", f" {level} ", (f"level_{kind}",))
            tb.insert("end", "  ", ("sep",))
            clean = body
            for prefix in ("[+] ", "[-] ", "[!] ", "[*] ", "[cpa] "):
                if clean.startswith(prefix):
                    clean = clean[len(prefix):]
                    break
            tb.insert("end", clean + "\n", (f"msg_{kind}",))
            self._log_line_count += 1
        if self._log_line_count > 2500:
            tb.delete("1.0", "400.0")
            self._log_line_count = 2100
        if at_bottom:
            tb.see("end")
        tb.configure(state="disabled")

    def _drain_ui_queue(self):
        logs: list[str] = []
        stats = False
        running = None
        for _ in range(60):
            try:
                kind, payload = self.ui_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                logs.append(str(payload))
            elif kind == "stats":
                stats = True
            elif kind == "running":
                running = bool(payload)
        try:
            if logs:
                self._append_log_lines(logs)
            if stats:
                self._paint_stats()
            if running is not None:
                self._apply_running_ui(running)
        except Exception:
            pass
        try:
            self.root.after(50, self._drain_ui_queue)
        except Exception:
            pass

    def clear_log(self):
        tb = self._log_tb
        tb.configure(state="normal")
        tb.delete("1.0", "end")
        tb.configure(state="disabled")
        self._log_line_count = 0
        self._toast("日志已清空", "info")

    def _copy_all_log(self):
        try:
            text = self._log_tb.get("1.0", "end-1c")
        except Exception as e:
            self._toast(f"读取日志失败: {e}", "err")
            return
        if not (text or "").strip():
            self._toast("日志是空的", "warn")
            return
        self._copy_to_clip(text, "全部日志")

    def update_stats(self):
        self.ui_queue.put(("stats", None))

    def _paint_stats(self):
        self.success_var.set(str(self.success_count))
        self.fail_var.set(str(self.fail_count))
        self.stats_var.set(f"成功: {self.success_count} | 失败: {self.fail_count}")

    def _set_running_ui(self, running):
        if threading.current_thread() is not threading.main_thread():
            self.ui_queue.put(("running", running))
            return
        self._apply_running_ui(running)

    def _apply_running_ui(self, running):
        self.is_running = running
        try:
            if running:
                self.start_btn.configure(state="disabled")
                self.stop_btn.configure(state="normal")
                self.status_var.set("运行中")
                self.status_chip.configure(
                    text="  运行中  ",
                    text_color=UI["info"],
                    fg_color=UI["chip_run"],
                )
            else:
                self.start_btn.configure(state="normal")
                self.stop_btn.configure(state="disabled")
                self.status_var.set("就绪")
                self.status_chip.configure(
                    text="  就绪  ",
                    text_color=UI["success"],
                    fg_color=UI["chip_ok"],
                )
        except Exception:
            pass

    def _maybe_show_tutorial_on_start(self):
        if not bool(config.get("legal_ack", False)):
            if not self._show_legal_ack():
                try:
                    self.root.destroy()
                except Exception:
                    pass
                return
        if bool(config.get("show_tutorial_on_start", True)):
            self.show_tutorial()

    def _show_legal_ack(self) -> bool:
        result = {"ok": False}
        win = ctk.CTkToplevel(self.root)
        win.title("法律责任")
        win.configure(fg_color=UI["bg"])
        win.resizable(False, False)
        self._center_window(win, 560, 420)
        grabbed = False
        try:
            win.transient(self.root)
            win.update_idletasks()
            try:
                win.deiconify()
            except Exception:
                pass
            win.lift()
            try:
                win.wait_visibility()
            except Exception:
                pass
            win.grab_set()
            grabbed = True
        except Exception:
            pass
        box = ctk.CTkFrame(
            win, fg_color=UI["surface_raised"], border_width=1, border_color=UI["border"], corner_radius=R
        )
        box.pack(fill="both", expand=True, padx=16, pady=16)
        box.grid_rowconfigure(1, weight=1)
        box.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            box, text="法律责任", font=FONT_SECTION, text_color=UI["ink"], anchor="w"
        ).grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))
        ctk.CTkLabel(
            box,
            text=(
                "使用本软件即表示你已阅读并接受以下条款。\n\n"
                "胡乱使用、违规使用、违法使用，由你本人承担全部法律责任。"
                "不是一句「免责」就能推给作者。\n\n"
                "包括但不限于：违反 xAI / Grok / 邮箱服务商条款；"
                "批量倒卖、出租账号；用于欺诈、绕过风控或任何违法犯罪。\n\n"
                "作者、贡献者不为你的行为背书，也不代你担责。\n"
                "不同意请点「拒绝并退出」，并删除本软件及全部导出文件。"
            ),
            font=FONT_UI,
            text_color=UI["ink"],
            justify="left",
            wraplength=500,
            anchor="w",
        ).grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 8))
        ops = ctk.CTkFrame(box, fg_color="transparent")
        ops.grid(row=2, column=0, sticky="e", padx=14, pady=(0, 12))

        def finish(ok: bool):
            result["ok"] = ok
            if grabbed:
                try:
                    win.grab_release()
                except Exception:
                    pass
            try:
                win.destroy()
            except Exception:
                pass

        self._ghost_btn(ops, "拒绝并退出", lambda: finish(False), width=100, height=32).pack(
            side="left", padx=(0, 8)
        )
        self._primary_btn(ops, "我已知悉并自行承担法律责任", lambda: finish(True), width=240, height=32).pack(
            side="left"
        )
        win.protocol("WM_DELETE_WINDOW", lambda: finish(False))
        win.bind("<Escape>", lambda _e: finish(False))
        try:
            win.focus_force()
        except Exception:
            pass
        self.root.wait_window(win)
        if not result["ok"]:
            return False
        config["legal_ack"] = True
        save_config()
        self.log("[*] 已确认：违规使用由本人承担法律责任")
        return True

    def show_tutorial(self, chapter_id: str | None = None):
        if self._tutorial_window is not None:
            try:
                if self._tutorial_window.winfo_exists():
                    self._tutorial_window.lift()
                    self._tutorial_window.focus_force()
                    if chapter_id:
                        self._guide_show(chapter_id)
                    return
            except Exception:
                self._tutorial_window = None

        from ui_guide import CHAPTERS

        win = ctk.CTkToplevel(self.root)
        self._tutorial_window = win
        win.title("使用指引")
        win.minsize(860, 600)
        win.configure(fg_color=UI["bg"])
        self._center_window(win, 920, 640)
        try:
            win.transient(self.root)
        except Exception:
            pass

        self._guide_index = 0
        self._guide_nav: list = []
        state = {"idx": 0}

        shell = ctk.CTkFrame(win, fg_color=UI["bg"])
        shell.pack(fill="both", expand=True, padx=16, pady=16)
        shell.grid_rowconfigure(1, weight=1)
        shell.grid_columnconfigure(1, weight=1)

        head = ctk.CTkFrame(shell, fg_color="transparent")
        head.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        ctk.CTkLabel(head, text="使用指引", font=FONT_TITLE, text_color=UI["ink"]).pack(side="left")
        self._guide_progress = tk.StringVar(value="")
        ctk.CTkLabel(head, textvariable=self._guide_progress, font=FONT_HINT, text_color=UI["muted"]).pack(
            side="right"
        )

        nav = ctk.CTkFrame(
            shell, fg_color=UI["surface2"], border_width=1, border_color=UI["border"], corner_radius=R, width=176
        )
        nav.grid(row=1, column=0, sticky="ns", padx=(0, 12))

        panel = ctk.CTkFrame(
            shell, fg_color=UI["surface_raised"], border_width=1, border_color=UI["border"], corner_radius=R
        )
        panel.grid(row=1, column=1, sticky="nsew")
        panel.grid_rowconfigure(2, weight=1)
        panel.grid_columnconfigure(0, weight=1)

        self._guide_title = ctk.CTkLabel(
            panel, text="", font=FONT_SECTION, text_color=UI["ink"], anchor="w"
        )
        self._guide_title.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 0))
        self._guide_summary = ctk.CTkLabel(
            panel, text="", font=FONT_HINT, text_color=UI["muted"], anchor="w"
        )
        self._guide_summary.grid(row=1, column=0, sticky="ew", padx=16, pady=(2, 8))
        body = ctk.CTkTextbox(
            panel,
            font=FONT_UI,
            fg_color=UI["surface2"],
            text_color=UI["ink"],
            border_width=0,
            corner_radius=R,
            wrap="word",
        )
        body.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 10))
        self._guide_body = body

        def paint(idx: int):
            idx = max(0, min(idx, len(CHAPTERS) - 1))
            state["idx"] = idx
            ch = CHAPTERS[idx]
            self._guide_index = idx
            self._guide_progress.set(f"{idx + 1} / {len(CHAPTERS)}")
            self._guide_title.configure(text=ch["title"])
            self._guide_summary.configure(text=ch.get("summary") or "")
            body.configure(state="normal")
            body.delete("1.0", "end")
            body.insert("1.0", (ch.get("body") or "").strip() + "\n")
            body.configure(state="disabled")
            for i, btn in enumerate(self._guide_nav):
                on = i == idx
                try:
                    btn.configure(
                        fg_color=(UI["accent"] if on else "transparent"),
                        text_color=(UI["accent_ink"] if on else UI["ink"]),
                    )
                except Exception:
                    pass
            tab = ch.get("tab")
            if tab:
                go_btn.configure(state="normal", text=f"去「{ {'config':'配置','accounts':'账号','log':'日志'}.get(tab, tab) }」页")
            else:
                go_btn.configure(state="disabled", text="本章无对应页")
            prev_btn.configure(state=("disabled" if idx <= 0 else "normal"))
            next_btn.configure(state=("disabled" if idx >= len(CHAPTERS) - 1 else "normal"))

        def go_tab():
            ch = CHAPTERS[state["idx"]]
            tab = ch.get("tab")
            if tab:
                self._select_tab(tab)
                try:
                    win.lift()
                except Exception:
                    pass

        for i, ch in enumerate(CHAPTERS):
            b = ctk.CTkButton(
                nav,
                text=ch["title"],
                height=32,
                corner_radius=1,
                fg_color="transparent",
                hover_color=UI["button_hover"],
                text_color=UI["ink"],
                font=FONT_UI_SM,
                anchor="w",
                command=lambda n=i: paint(n),
            )
            b.pack(fill="x", padx=6, pady=(6 if i == 0 else 2, 0))
            self._guide_nav.append(b)

        footer = ctk.CTkFrame(shell, fg_color="transparent")
        footer.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        dont_show_var = tk.BooleanVar(value=not bool(config.get("show_tutorial_on_start", True)))
        chk = self._check(footer, "以后不再自动显示", dont_show_var)
        chk.pack(side="left")

        def on_close():
            config["show_tutorial_on_start"] = not bool(dont_show_var.get())
            save_config()
            try:
                win.destroy()
            except Exception:
                pass
            self._tutorial_window = None

        go_btn = self._ghost_btn(footer, "去这一页", go_tab, width=120, height=32)
        go_btn.pack(side="right")
        next_btn = self._primary_btn(footer, "下一章", lambda: paint(state["idx"] + 1), width=80, height=32)
        next_btn.pack(side="right", padx=(0, 8))
        prev_btn = self._ghost_btn(footer, "上一章", lambda: paint(state["idx"] - 1), width=80, height=32)
        prev_btn.pack(side="right", padx=(0, 8))
        self._primary_btn(footer, "关闭", on_close, width=72, height=32).pack(side="right", padx=(0, 8))

        def _guide_show(cid: str):
            from ui_guide import chapter_index

            paint(chapter_index(cid))

        self._guide_show = _guide_show
        win.protocol("WM_DELETE_WINDOW", on_close)
        win.bind("<Escape>", lambda _e: on_close())
        win.bind("<Left>", lambda _e: paint(state["idx"] - 1))
        win.bind("<Right>", lambda _e: paint(state["idx"] + 1))
        start = 0
        if chapter_id:
            from ui_guide import chapter_index

            start = chapter_index(chapter_id)
        paint(start)

    def should_stop(self):
        return self.stop_requested or not self.is_running

    def start_registration(self):
        if self.is_running:
            self.log("[!] 当前已有任务在运行")
            return
        if not bool(config.get("legal_ack", False)):
            if not self._show_legal_ack():
                self.log("[!] 未确认法律责任，已取消注册")
                return
        if int(getattr(self, "_cpa_jobs", 0) or 0) > 0:
            self.log("[!] 续期 / 探测还在进行，请稍后再注册")
            self._toast("请先等续期或探测结束", "warn")
            return

        config["email_provider"] = self.email_provider_var.get().strip() or "duckmail"
        config["proxy"] = self.proxy_var.get().strip()
        config["duckmail_api_key"] = self.api_key_var.get().strip()
        config["cloudflare_api_base"] = self.cloudflare_api_base_var.get().strip()
        config["cloudflare_api_key"] = self.cloudflare_api_key_var.get().strip()
        config["cloudflare_auth_mode"] = self.cloudflare_auth_mode_var.get().strip() or "bearer"
        config["cloudmail_url"] = self.cloudmail_url_var.get().strip()
        config["cloudmail_admin_email"] = self.cloudmail_admin_email_var.get().strip()
        config["cloudmail_password"] = self.cloudmail_password_var.get().strip()
        config["grok2api_auto_add_local"] = bool(self.grok2api_local_auto_var.get())
        config["grok2api_local_token_file"] = self.grok2api_local_file_var.get().strip()
        config["grok2api_pool_name"] = self.grok2api_pool_name_var.get().strip() or "ssoBasic"
        config["grok2api_auto_add_remote"] = bool(self.grok2api_remote_auto_var.get())
        config["grok2api_remote_base"] = self.grok2api_remote_base_var.get().strip()
        config["grok2api_remote_app_key"] = self.grok2api_remote_key_var.get().strip()
        config["defaultDomains"] = self.default_domains_var.get().strip()
        config["enable_nsfw"] = bool(self.nsfw_var.get())
        self._sync_cpa_config_from_ui()
        if config.get("clash_random_enabled") and not str(config.get("clash_random_keyword") or "").strip():
            self.log("[!] 已打开随机切换，必须填写关键字，例如 香港 / 日本 / JP")
            self._toast("随机切换必须填写关键字", "err")
            return
        try:
            config["register_threads"] = max(1, min(10, int(self.thread_var.get())))
        except Exception:
            config["register_threads"] = 1
        try:
            count = int(self.count_var.get())
        except Exception:
            self.log("[!] 注册数量无效")
            self._toast("注册数量无效", "err")
            return
        if count < 1:
            self.log("[!] 注册数量至少为 1")
            self._toast("注册数量至少为 1", "err")
            return
        config["register_count"] = count
        raw_paths = [x.strip() for x in self.cloudflare_paths_var.get().split(",") if x.strip()]
        if len(raw_paths) >= 4:
            config["cloudflare_path_domains"] = raw_paths[0] if raw_paths[0].startswith("/") else ("/" + raw_paths[0])
            config["cloudflare_path_accounts"] = raw_paths[1] if raw_paths[1].startswith("/") else ("/" + raw_paths[1])
            config["cloudflare_path_token"] = raw_paths[2] if raw_paths[2].startswith("/") else ("/" + raw_paths[2])
            config["cloudflare_path_messages"] = raw_paths[3] if raw_paths[3].startswith("/") else ("/" + raw_paths[3])
        if config["email_provider"] in ("duckmail", "yyds") and not config.get("duckmail_api_key"):
            self.log("[!] 请先填写邮箱 API Key")
            self._toast("先填邮箱 API Key", "err")
            return
        if config["email_provider"] == "cloudflare" and not config["cloudflare_api_base"]:
            self.log("[!] Cloudflare 模式需要先填写 Cloudflare API Base")
            self._toast("先填 Cloudflare API Base", "err")
            return
        if config["email_provider"] == "cloudmail":
            if not config.get("cloudmail_url"):
                self.log("[!] CloudMail 模式需要先填写 CloudMail URL")
                self._toast("先填 CloudMail URL", "err")
                return
            if not config.get("cloudmail_admin_email"):
                self.log("[!] CloudMail 模式需要先填写 CloudMail 管理员邮箱")
                self._toast("先填 CloudMail 管理员邮箱", "err")
                return
            if not config.get("cloudmail_password"):
                self.log("[!] CloudMail 模式需要先填写 CloudMail 管理员密码")
                self._toast("先填 CloudMail 管理员密码", "err")
                return
        save_config()
        self.stop_requested = False
        self.success_count = 0
        self.fail_count = 0
        self.results = []
        now = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        self.accounts_output_file = os.path.join(
            _runtime_dir(), f"accounts_{now}.txt"
        )
        self.total_var.set(str(count))
        self.update_stats()
        self._set_running_ui(True)
        worker_count = max(1, min(config.get("register_threads", 1), count))
        self.output_var.set(f"输出: {self.accounts_output_file}")
        self.log(f"[*] 配置已保存，开始执行。目标数量: {count}，并发线程: {worker_count}")
        self.log(f"[*] 成功账号将实时保存到: {self.accounts_output_file}")
        self._toast(f"开始注册  {count} 个 · {worker_count} 并发", "info")
        self._select_tab("log")
        threading.Thread(
            target=self.run_registration,
            args=(count, worker_count),
            daemon=True,
        ).start()

    def stop_registration(self):
        self.stop_requested = True
        self._renew_stop = True
        self.log("[!] 用户停止注册")
        self._toast("已请求停止，当前步骤结束后收尾", "warn")

    def _run_single_registration(self, idx, total, logf):
        email = ""
        dev_token = ""
        code = ""
        mail_ok = False
        max_mail_retry = 3
        for mail_try in range(1, max_mail_retry + 1):
            logf(f"[*] 1. 打开注册页 (尝试 {mail_try}/{max_mail_retry})")
            open_signup_page(log_callback=logf, cancel_callback=self.should_stop)
            logf("[*] 2. 创建邮箱并提交")
            email, dev_token = fill_email_and_submit(log_callback=logf, cancel_callback=self.should_stop)
            logf(f"[*] 邮箱: {email}")
            try:
                with open(os.path.join(_runtime_dir(), "mail_credentials.txt"), "a", encoding="utf-8") as f:
                    f.write(f"{email}\t{dev_token}\n")
            except Exception:
                pass
            logf("[*] 3. 拉取验证码")
            try:
                code = fill_code_and_submit(email, dev_token, log_callback=logf, cancel_callback=self.should_stop)
                mail_ok = True
                break
            except Exception as mail_exc:
                msg = str(mail_exc)
                if ("未收到验证码" in msg or "验证码" in msg) and mail_try < max_mail_retry:
                    logf(f"[!] 本邮箱未取到验证码，自动更换新邮箱重试: {msg}")
                    restart_browser(log_callback=logf)
                    sleep_with_cancel(1, self.should_stop)
                    continue
                raise
        if not mail_ok:
            raise Exception("验证码阶段失败，已达到最大重试次数")
        logf(f"[*] 验证码: {code}")
        logf("[*] 4. 填写资料")
        profile = fill_profile_and_submit(log_callback=logf, cancel_callback=self.should_stop)
        logf(f"[*] 资料已填: {profile.get('given_name')} {profile.get('family_name')}")
        logf("[*] 5. 等待 sso cookie")
        sso = wait_for_sso_cookie(log_callback=logf, cancel_callback=self.should_stop)
        with self.stats_lock:
            self.results.append({"email": email, "sso": sso, "profile": profile})
            self.success_count += 1
            line = f"{email}----{profile.get('password','')}----{sso}\n"
            try:
                with open(self.accounts_output_file, "a", encoding="utf-8") as f:
                    f.write(line)
            except Exception as file_exc:
                logf(f"[Debug] 保存账号文件失败: {file_exc}")
        add_token_to_grok2api_pools(sso, email=email, log_callback=logf)
        logf(f"[+] 注册成功: {email}")
        self._acct_dirty = True
        if config.get("cpa_export_enabled", True):
            try:
                import cpa_export
                password = profile.get("password", "") or ""
                cookies = None
                try:
                    page = _get_page()
                    if page is not None:
                        cookies = cpa_export.export_cookies_from_page(page)
                except Exception:
                    cookies = None
                logf(f"[cpa] 开始 mint/上传: {email}")
                result = cpa_export.export_cpa_xai_for_account(
                    email,
                    password,
                    page=None,
                    cookies=cookies,
                    sso=sso,
                    config=config,
                    log_callback=logf,
                )
                if result.get("path"):
                    logf(f"[cpa] 本地已写: {result.get('path')}")
                up = result.get("cpa_management_upload") or {}
                up_err = result.get("cpa_management_upload_error")
                if up:
                    logf(f"[cpa] 已上传 CPA management: {up.get('name') or up}")
                elif up_err:
                    logf(f"[cpa] 上传失败: {up_err}")
                if result.get("ok"):
                    logf(f"[cpa] 完成: {result.get('path')}")
                elif result.get("skipped"):
                    logf(f"[cpa] 跳过: {result.get('reason')}")
                else:
                    logf(f"[cpa] mint 未通过 probe: {result.get('error') or result}")
            except Exception as cpa_exc:
                logf(f"[cpa] 异常: {cpa_exc}")
        else:
            logf("[cpa] cpa_export_enabled=false，跳过 mint/上传")

    def _worker_loop(self, worker_id, total, task_queue):
        prefix = f"[T{worker_id}]"
        logf = lambda m: self.log(f"{prefix} {m}")
        try:
            start_browser(log_callback=logf)
            logf("[*] 浏览器已启动")
            while not self.should_stop():
                try:
                    idx = task_queue.get_nowait()
                except queue.Empty:
                    break
                logf(f"--- 开始第 {idx}/{total} 个账号 ---")
                try:
                    if config.get("clash_random_enabled"):
                        if not getattr(self, "_clash_switch_lock", None):
                            self._clash_switch_lock = threading.Lock()
                        with self._clash_switch_lock:
                            self._switch_clash_random_sync(logf)
                    self._run_single_registration(idx, total, logf)
                except RegistrationCancelled:
                    logf("[!] 注册被用户停止")
                    break
                except Exception as exc:
                    with self.stats_lock:
                        self.fail_count += 1
                    logf(f"[-] 注册失败: {exc}")
                finally:
                    self.update_stats()
                    if self.should_stop():
                        break
                    restart_browser(log_callback=logf)
                    sleep_with_cancel(1, self.should_stop)
        except Exception as exc:
            logf(f"[!] 线程异常: {exc}")
        finally:
            stop_browser()

    def run_registration(self, count, worker_count):
        task_queue = queue.Queue()
        for i in range(1, count + 1):
            task_queue.put(i)
        workers = []
        try:
            start_interval = float(config.get("thread_start_interval", 0.8))
        except Exception:
            start_interval = 0.8
        if start_interval < 0:
            start_interval = 0.0
        try:
            for wid in range(1, worker_count + 1):
                if self.should_stop():
                    break
                t = threading.Thread(target=self._worker_loop, args=(wid, count, task_queue), daemon=True)
                workers.append(t)
                t.start()
                if wid < worker_count and start_interval > 0:
                    sleep_with_cancel(start_interval, self.should_stop)
            for t in workers:
                t.join()
        except RegistrationCancelled:
            self.log("[!] 启动阶段已停止")
            for t in workers:
                t.join(timeout=1.0)
        except Exception as e:
            self.log(f"[!] 调度异常: {e}")
        finally:
            self._set_running_ui(False)
            self._acct_dirty = True
            self.log("[*] 任务结束")
            kind = "ok" if self.fail_count == 0 else "warn"
            self._toast(f"任务结束  成功 {self.success_count}  失败 {self.fail_count}", kind)


def main():
    load_config()
    theme = apply_ui_theme(str(config.get("ui_theme") or "light"))
    ctk.set_appearance_mode("dark" if theme == "dark" else "light")
    ctk.set_default_color_theme("green")
    root = ctk.CTk()
    app = GrokRegisterGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
