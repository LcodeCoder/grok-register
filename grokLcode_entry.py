#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Frozen-app entry: log crashes next to the exe and show a dialog."""

from __future__ import annotations

import os
import sys
import traceback


def _runtime_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _write_log(text: str) -> str:
    path = os.path.join(_runtime_dir(), "grokLcode-boot.log")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path
    except Exception:
        return ""


def _alert(title: str, body: str) -> None:
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(title, body)
        root.destroy()
    except Exception:
        pass


def main() -> None:
    try:
        from grok_register_ttk import main as app_main

        app_main()
    except Exception:
        text = traceback.format_exc()
        path = _write_log(text)
        tail = text[-1200:]
        extra = f"\n\n完整日志: {path}" if path else ""
        _alert("grokLcode 启动失败", tail + extra)
        raise


if __name__ == "__main__":
    main()
