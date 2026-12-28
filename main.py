"""AutoIndexer entry point."""

from __future__ import annotations

import ctypes
from tkinter import Tk, messagebox

from app.ui import AutoIndexerApp


def main() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001 - older Windows or non-Windows
        pass

    root = Tk()
    try:
        AutoIndexerApp(root).run()
    except Exception as exc:  # noqa: BLE001
        messagebox.showerror("AutoIndexer startup error", str(exc))
        raise


if __name__ == "__main__":
    main()
