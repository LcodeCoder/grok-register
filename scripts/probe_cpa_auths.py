#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Live-probe local CPA access tokens against cli-chat-proxy."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cpa_export import probe_all_cpa_auths  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="一键探测本地 CPA 是否过期")
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    result = probe_all_cpa_auths(
        cfg,
        workers=args.workers,
        log_callback=lambda m: print(m, flush=True),
    )
    summary = result.get("summary") or {}
    print(
        f"RESULT ok={summary.get('ok')} expired={summary.get('expired')} "
        f"error={summary.get('error')} total={summary.get('total')}"
    )
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
