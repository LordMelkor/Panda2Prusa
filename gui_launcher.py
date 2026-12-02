"""Entry point for the packaged GUI executable (PyInstaller target)."""

from panda2prusa.gui_launch import main

if __name__ == "__main__":
    raise SystemExit(main())
