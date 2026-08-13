#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Renew expired local CPA auths (refresh / SSO protocol / browser) and push."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cpa_export import list_local_cpa_status, renew_expired_and_push  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="续期过期 CPA 并推送到 management")
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    ap.add_argument("--all", action="store_true", help="不过滤过期，全部重登")
    ap.add_argument("--no-browser", action="store_true", help="refresh/协议失败就跳过，不开浏览器")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--status-only", action="store_true")
    args = ap.parse_args()
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    if args.status_only:
        rows = list_local_cpa_status(cfg)
        expired = sum(1 for r in rows if r.get("expired"))
        print(f"local={len(rows)} expired={expired} valid={len(rows) - expired}")
        for row in rows:
            flag = "EXPIRED" if row.get("expired") else "OK"
            print(f"  {flag} {row.get('email')} {row.get('expired_at')}")
        return 0
    cfg["cpa_management_upload_enabled"] = True
    result = renew_expired_and_push(
        cfg,
        only_expired=not args.all,
        allow_browser=not args.no_browser,
        limit=args.limit,
        log_callback=lambda m: print(m, flush=True),
    )
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
