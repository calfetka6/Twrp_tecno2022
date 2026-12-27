"""Точка входа для PyInstaller (и запуска без установки пакета).

PyInstaller собирает этот файл:
    pyinstaller --onefile --paths installer installer/launcher.py
"""

from __future__ import annotations

import sys

from twrpinstaller.app import main

if __name__ == "__main__":
    sys.exit(main())
