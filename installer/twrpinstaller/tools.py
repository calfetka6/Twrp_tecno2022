"""Поиск и установка Android platform-tools (adb / fastboot)."""

from __future__ import annotations

import os
import sys
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

from .utils import IS_WINDOWS, ProgressFn, format_bytes, run_command, which

PLATFORM_TOOLS_URLS = {
    "win32": "https://dl.google.com/android/repository/platform-tools-latest-windows.zip",
    "linux": "https://dl.google.com/android/repository/platform-tools-latest-linux.zip",
    "darwin": "https://dl.google.com/android/repository/platform-tools-latest-darwin.zip",
}

ADB_NAME = "adb.exe" if IS_WINDOWS else "adb"
FASTBOOT_NAME = "fastboot.exe" if IS_WINDOWS else "fastboot"


class ToolsError(RuntimeError):
    """platform-tools не найдены или не удалось их установить."""


@dataclass(frozen=True)
class Tools:
    """Пути к adb и fastboot (любой может отсутствовать)."""

    adb: Optional[Path] = None
    fastboot: Optional[Path] = None

    @property
    def ready(self) -> bool:
        return self.adb is not None and self.fastboot is not None

    @property
    def missing(self) -> Sequence[str]:
        names = []
        if self.adb is None:
            names.append("adb")
        if self.fastboot is None:
            names.append("fastboot")
        return tuple(names)

    def describe(self) -> str:
        adb = str(self.adb) if self.adb else "не найден"
        fastboot = str(self.fastboot) if self.fastboot else "не найден"
        return f"adb: {adb}; fastboot: {fastboot}"


def app_data_dir() -> Path:
    """Каталог приложения для скачанных инструментов и кэша."""

    if IS_WINDOWS:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "twrp-installer"


def _candidate_dirs() -> list:
    dirs = []

    env_dir = os.environ.get("TWRP_INSTALLER_TOOLS")
    if env_dir:
        dirs.append(Path(env_dir))

    exe_dir = Path(sys.executable).resolve().parent
    dirs.extend([exe_dir, exe_dir / "platform-tools", exe_dir / "tools"])

    frozen_dir = getattr(sys, "_MEIPASS", None)
    if frozen_dir:
        dirs.extend([Path(frozen_dir), Path(frozen_dir) / "platform-tools"])

    dirs.extend([Path.cwd(), Path.cwd() / "platform-tools"])
    dirs.append(app_data_dir() / "platform-tools")

    unique = []
    for directory in dirs:
        if directory not in unique:
            unique.append(directory)
    return unique


def _find_binary(name: str) -> Optional[Path]:
    from_path = which(name)
    if from_path is not None:
        return from_path

    for directory in _candidate_dirs():
        candidate = directory / name
        if candidate.is_file():
            return candidate
        if not name.lower().endswith(".exe") and IS_WINDOWS:
            windows_candidate = directory / f"{name}.exe"
            if windows_candidate.is_file():
                return windows_candidate
    return None


def find_tools() -> Tools:
    """Найти adb/fastboot в PATH, рядом с программой или в каталоге приложения."""

    return Tools(adb=_find_binary(ADB_NAME), fastboot=_find_binary(FASTBOOT_NAME))


def tools_version(tool: Path) -> str:
    """Версия adb/fastboot (первая строка вывода)."""

    result = run_command([tool, "--version"], timeout=30)
    for line in (result.stdout or result.stderr or "").splitlines():
        line = line.strip()
        if line:
            return line
    return "неизвестно"


def _platform_key() -> str:
    if sys.platform.startswith("win"):
        return "win32"
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform == "darwin":
        return "darwin"
    raise ToolsError(f"Неподдерживаемая платформа: {sys.platform}")


def _download(url: str, dest: Path, log: Callable[[str], None], progress: Optional[ProgressFn] = None) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "twrp-installer"})
    part = dest.with_suffix(dest.suffix + ".part")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            total = int(response.headers.get("Content-Length") or 0)
            done = 0
            with part.open("wb") as handle:
                while True:
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
                    done += len(chunk)
                    if progress is not None:
                        progress(done, total)
        part.replace(dest)
        log(f"Скачано {format_bytes(dest.stat().st_size)}: {dest.name}")
    except (urllib.error.URLError, OSError) as exc:
        part.unlink(missing_ok=True)
        raise ToolsError(f"Не удалось скачать platform-tools: {exc}") from exc


def _safe_extract(archive: Path, target: Path) -> None:
    target = target.resolve()
    with zipfile.ZipFile(archive) as zip_file:
        for member in zip_file.namelist():
            member_path = (target / member).resolve()
            if not str(member_path).startswith(str(target)):
                raise ToolsError("Архив platform-tools содержит небезопасные пути")
        zip_file.extractall(target)


def install_platform_tools(
    log: Callable[[str], None],
    progress: Optional[ProgressFn] = None,
    *,
    force: bool = False,
) -> Tools:
    """Скачать официальные platform-tools от Google и вернуть пути к adb/fastboot."""

    existing = find_tools()
    if existing.ready and not force:
        return existing

    url = PLATFORM_TOOLS_URLS.get(_platform_key())
    if not url:
        raise ToolsError("Нет ссылки на platform-tools для этой платформы")

    dest_root = app_data_dir()
    dest_root.mkdir(parents=True, exist_ok=True)
    archive = dest_root / "platform-tools.zip"

    log(f"Скачивание platform-tools: {url}")
    _download(url, archive, log, progress)

    log("Распаковка архива...")
    _safe_extract(archive, dest_root)
    archive.unlink(missing_ok=True)

    tools_dir = dest_root / "platform-tools"
    adb = tools_dir / ADB_NAME
    fastboot = tools_dir / FASTBOOT_NAME
    if not IS_WINDOWS:
        for binary in (adb, fastboot):
            if binary.exists():
                binary.chmod(binary.stat().st_mode | 0o111)

    tools = Tools(adb=adb if adb.exists() else None, fastboot=fastboot if fastboot.exists() else None)
    if not tools.ready:
        raise ToolsError(f"После распаковки adb/fastboot не найдены в {tools_dir}")

    log(f"platform-tools установлены: {tools_dir}")
    return tools


def require_tools(log: Callable[[str], None], *, auto_install: bool = False) -> Tools:
    """Вернуть инструменты или объяснить, чего не хватает."""

    tools = find_tools()
    if tools.ready:
        return tools
    if auto_install:
        return install_platform_tools(log)
    missing = ", ".join(tools.missing)
    raise ToolsError(
        f"Не найдены {missing}. Установите Android platform-tools "
        "(https://developer.android.com/tools/releases/platform-tools) "
        "или запустите приложение с флагом --install-tools."
    )
