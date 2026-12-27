"""Мелкие утилиты: запуск процессов, хеши, пути, форматирование."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence, Union

IS_WINDOWS = os.name == "nt"

LogFn = Callable[[str], None]
ProgressFn = Callable[[int, int], None]  # (сделано, всего)

PathLike = Union[str, "os.PathLike[str]"]

#: Скрываем консольные окна дочерних процессов на Windows (актуально для GUI).
_CREATE_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0


@dataclass
class CommandResult:
    """Результат запуска внешней команды."""

    args: Sequence[str]
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    @property
    def output(self) -> str:
        parts = [part.strip() for part in (self.stdout, self.stderr) if part and part.strip()]
        return "\n".join(parts)

    def short(self) -> str:
        return " ".join(str(arg) for arg in self.args)


def run_command(
    args: Sequence[Union[str, "os.PathLike[str]"]],
    *,
    timeout: float = 180.0,
    cwd: Optional[PathLike] = None,
    env: Optional[dict] = None,
) -> CommandResult:
    """Запустить команду без shell и вернуть результат.

    Никогда не выбрасывает исключения из-за кода возврата: вызывающая сторона
    сама проверяет :attr:`CommandResult.ok`.
    """

    cmd = [str(arg) for arg in args]
    try:
        completed = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=str(cwd) if cwd else None,
            env=env,
            creationflags=_CREATE_NO_WINDOW,
        )
    except FileNotFoundError:
        return CommandResult(cmd, 127, "", f"команда не найдена: {cmd[0]}")
    except subprocess.TimeoutExpired:
        return CommandResult(cmd, 124, "", f"таймаут {timeout:.0f} с: {cmd[0]}")
    except OSError as exc:  # например, нет прав на исполнение
        return CommandResult(cmd, 126, "", f"{type(exc).__name__}: {exc}")

    return CommandResult(cmd, completed.returncode, completed.stdout or "", completed.stderr or "")


def which(name: str) -> Optional[Path]:
    """Найти исполняемый файл в PATH."""

    found = shutil.which(name)
    return Path(found) if found else None


def sha256_file(path: PathLike, progress: Optional[ProgressFn] = None) -> str:
    """Посчитать SHA-256 файла, опционально сообщая о прогрессе."""

    file_path = Path(path)
    total = file_path.stat().st_size
    done = 0
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            done += len(chunk)
            if progress is not None:
                progress(done, total)
    return digest.hexdigest()


def format_bytes(size: Optional[float]) -> str:
    """Человекочитаемый размер."""

    if size is None:
        return "—"
    value = float(size)
    for unit in ("Б", "КиБ", "МиБ", "ГиБ"):
        if abs(value) < 1024.0 or unit == "ГиБ":
            if unit == "Б":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} ГиБ"


def now_stamp() -> str:
    """Метка времени для папок бэкапа: 20261227-181500."""

    return time.strftime("%Y%m%d-%H%M%S")


def human_duration(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 60:
        return f"{seconds:.0f} с"
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes} мин {rest} с"


def default_backup_root() -> Path:
    """Куда по умолчанию складывать бэкапы разделов."""

    return Path.home() / "TWRP-Installer-Backups"


def ensure_dir(path: PathLike) -> Path:
    path_obj = Path(path)
    path_obj.mkdir(parents=True, exist_ok=True)
    return path_obj


def open_folder(path: PathLike) -> None:
    """Открыть папку в файловом менеджере (best effort)."""

    folder = str(path)
    try:
        if IS_WINDOWS:
            os.startfile(folder)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", folder])
        else:
            subprocess.Popen(["xdg-open", folder])
    except OSError:
        pass


def tail_lines(text: str, limit: int = 12) -> str:
    """Последние непустые строки текста — для сообщений об ошибках."""

    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if not lines:
        return ""
    return "\n".join(lines[-limit:])
