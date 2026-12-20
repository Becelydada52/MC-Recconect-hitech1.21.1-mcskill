"""Portable and PyInstaller entry point."""
from pathlib import Path
import os
import traceback

def entry():
    try:
        from mcreconnect.gui import main
        return main()
    except Exception:
        root=Path(os.environ.get("LOCALAPPDATA",Path.home()))/"MC Reconnect"
        try:
            root.mkdir(parents=True,exist_ok=True)
            (root/"startup-error.txt").write_text(traceback.format_exc(),encoding="utf-8")
        except OSError:
            pass
        if os.name=="nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None,"Не удалось запустить MC Reconnect. "
                "Подробности: %LOCALAPPDATA%\\MC Reconnect\\startup-error.txt",
                "MC Reconnect",0x10)
        else:
            traceback.print_exc()
        return 1

if __name__ == "__main__":
    raise SystemExit(entry())
