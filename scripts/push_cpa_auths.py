#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Push local cpa_auths/xai-*.json to CPA management API."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cpa_export import push_local_cpa_auths  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="补传本地 CPA auth 到远端 management")
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    ap.add_argument("--dir", default="", help="本地 xai-*.json 目录，默认读 config")
    ap.add_argument("--no-skip-existing", action="store_true")
    args = ap.parse_args()
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    result = push_local_cpa_auths(
        cfg,
        auth_dir=args.dir or None,
        skip_existing=not args.no_skip_existing,
        log_callback=lambda m: print(m, flush=True),
    )
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
