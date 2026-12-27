"""Точка входа: GUI по умолчанию, CLI при наличии аргументов."""

from __future__ import annotations

import sys
from typing import Optional, Sequence

from . import APP_NAME, __version__


def _run_gui_or_hint() -> int:
    try:
        from .gui import run_gui
    except Exception as exc:  # tkinter отсутствует (например, headless-сервер)
        print(f"Графический интерфейс недоступен: {type(exc).__name__}: {exc}")
        print("Используйте командный режим, например: twrp-installer --help")
        return 2

    try:
        return run_gui()
    except Exception as exc:  # нет дисплея, сломанный Tk и т.п.
        print(f"Не удалось запустить GUI: {type(exc).__name__}: {exc}")
        print("Попробуйте командный режим: twrp-installer --help")
        return 2


def main(argv: Optional[Sequence[str]] = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)

    if not arguments or arguments[0] in {"--gui", "gui"}:
        return _run_gui_or_hint()

    if arguments[0] in {"-V", "--version"}:
        print(f"{APP_NAME} {__version__}")
        return 0

    from .cli import main as cli_main

    return cli_main(arguments)
