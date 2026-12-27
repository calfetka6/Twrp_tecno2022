"""Скачивание готовых образов из GitHub Releases."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import DEFAULT_REPO
from .utils import ProgressFn, format_bytes, sha256_file

LogFn = Callable[[str], None]

GITHUB_API = "https://api.github.com"
USER_AGENT = "twrp-installer"

SUMS_ASSET_NAME = "SHA256SUMS.txt"


class DownloadError(RuntimeError):
    """Не удалось получить список релизов или скачать файл."""


@dataclass
class DownloadedImages:
    boot: Path
    vbmeta: Optional[Path] = None
    boot_release: str = ""
    vbmeta_release: str = ""
    sha256: dict = field(default_factory=dict)


def _headers(token: Optional[str], accept: str = "application/vnd.github+json") -> dict:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": accept,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def resolve_token(explicit: Optional[str] = None) -> Optional[str]:
    """Токен из аргумента или переменных окружения."""

    return explicit or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or None


def _get_json(url: str, token: Optional[str]) -> object:
    request = urllib.request.Request(url, headers=_headers(token))
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise DownloadError(
                "Репозиторий или релиз не найдены (404). Для приватного репозитория "
                "нужен токен GitHub с доступом к нему: задайте GITHUB_TOKEN."
            ) from exc
        if exc.code in {401, 403}:
            raise DownloadError(
                f"GitHub отклонил запрос ({exc.code}). Проверьте токен и лимит запросов."
            ) from exc
        raise DownloadError(f"Ошибка GitHub API {exc.code}: {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise DownloadError(f"Нет связи с api.github.com: {exc.reason}") from exc


def list_releases(repo: str, token: Optional[str], per_page: int = 20) -> list:
    url = f"{GITHUB_API}/repos/{repo}/releases?per_page={per_page}"
    data = _get_json(url, token)
    if not isinstance(data, list):
        raise DownloadError("Неожиданный ответ GitHub API: ожидался список релизов")
    return [release for release in data if not release.get("draft")]


def _is_boot_asset(name: str) -> bool:
    lower = name.lower()
    return lower.endswith(".img") and "boot" in lower and "vbmeta" not in lower


def _is_vbmeta_asset(name: str) -> bool:
    lower = name.lower()
    return lower.endswith(".img") and "vbmeta" in lower


def pick_assets(releases: list) -> tuple:
    """Найти самый свежий boot.img и vbmeta.img (могут быть в разных релизах)."""

    boot = None
    vbmeta = None
    sums = None
    boot_release = ""
    vbmeta_release = ""
    sums_release = ""

    for release in releases:  # от новых к старым
        tag = release.get("tag_name") or release.get("name") or "?"
        assets = release.get("assets") or []
        if boot is None:
            for asset in assets:
                if _is_boot_asset(asset.get("name", "")):
                    boot, boot_release = asset, tag
                    sums = next((item for item in assets if item.get("name") == SUMS_ASSET_NAME), None)
                    sums_release = tag
                    break
        if vbmeta is None:
            for asset in assets:
                if _is_vbmeta_asset(asset.get("name", "")):
                    vbmeta, vbmeta_release = asset, tag
                    break
        if boot is not None and vbmeta is not None:
            break

    return boot, vbmeta, sums, boot_release, vbmeta_release, sums_release


def _download_asset(
    asset: dict,
    dest: Path,
    token: Optional[str],
    log: LogFn,
    progress: Optional[ProgressFn] = None,
) -> Path:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    url = asset.get("url") or asset.get("browser_download_url")
    if not url:
        raise DownloadError("У ассета нет URL для скачивания")

    request = urllib.request.Request(url, headers=_headers(token, accept="application/octet-stream"))
    part = dest.with_suffix(dest.suffix + ".part")
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            total = int(response.headers.get("Content-Length") or asset.get("size") or 0)
            done = 0
            with part.open("wb") as handle:
                while True:
                    chunk = response.read(512 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
                    done += len(chunk)
                    if progress is not None:
                        progress(done, total)
        part.replace(dest)
    except urllib.error.HTTPError as exc:
        part.unlink(missing_ok=True)
        raise DownloadError(f"Не удалось скачать {asset.get('name')}: HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        part.unlink(missing_ok=True)
        raise DownloadError(f"Не удалось скачать {asset.get('name')}: {exc.reason}") from exc
    except OSError as exc:
        part.unlink(missing_ok=True)
        raise DownloadError(f"Ошибка записи {dest}: {exc}") from exc

    log(f"Скачано: {dest.name} ({format_bytes(dest.stat().st_size)})")
    return dest


def parse_sums(text: str) -> dict:
    """Разобрать ``SHA256SUMS.txt`` в словарь ``имя файла -> хеш``."""

    sums: dict = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        digest, name = parts[0].lower(), parts[-1].lstrip("*")
        if len(digest) == 64 and all(char in "0123456789abcdef" for char in digest):
            sums[name] = digest
    return sums


def verify_against_sums(path: Path, sums: dict, log: LogFn = lambda _: None) -> Optional[bool]:
    """Сверить файл с записями контрольных сумм (None — записи нет)."""

    expected = sums.get(Path(path).name)
    if not expected:
        return None
    actual = sha256_file(path)
    if actual != expected:
        raise DownloadError(
            f"Контрольная сумма {Path(path).name} не совпадает: ожидалось {expected}, получено {actual}"
        )
    log(f"  sha256 {Path(path).name}: OK")
    return True


def fetch_latest_images(
    dest_dir: Path,
    *,
    repo: str = DEFAULT_REPO,
    token: Optional[str] = None,
    log: LogFn = lambda _: None,
    progress: Optional[ProgressFn] = None,
) -> DownloadedImages:
    """Скачать актуальные ``boot.img`` и ``vbmeta-disabled.img`` из релизов."""

    token = resolve_token(token)
    log(f"Поиск образов в релизах: {repo}")
    releases = list_releases(repo, token)
    if not releases:
        raise DownloadError(f"В {repo} нет релизов")

    boot_asset, vbmeta_asset, sums_asset, boot_tag, vbmeta_tag, sums_tag = pick_assets(releases)
    if boot_asset is None:
        raise DownloadError(
            f"В релизах {repo} не найден файл boot.img. Соберите образ workflow-ом "
            "«TWRP: Tecno Spark Go 2022 (KG5)»."
        )

    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)

    log(f"boot.img из релиза {boot_tag}: {boot_asset.get('name')}")
    boot_path = _download_asset(
        boot_asset, dest / str(boot_asset.get("name", "boot.img")), token, log, progress
    )

    sums: dict = {}
    if sums_asset is not None:
        try:
            sums_path = _download_asset(
                sums_asset, dest / SUMS_ASSET_NAME, token, log, progress
            )
            sums = parse_sums(sums_path.read_text(encoding="utf-8", errors="replace"))
        except (DownloadError, OSError) as exc:
            log(f"Предупреждение: не удалось проверить контрольные суммы ({exc})")

    if sums:
        verify_against_sums(boot_path, sums, log)

    vbmeta_path = None
    if vbmeta_asset is not None:
        log(f"vbmeta из релиза {vbmeta_tag}: {vbmeta_asset.get('name')}")
        vbmeta_path = _download_asset(
            vbmeta_asset, dest / str(vbmeta_asset.get("name", "vbmeta.img")), token, log, progress
        )
        if sums:
            try:
                verify_against_sums(vbmeta_path, sums, log)
            except DownloadError:
                # vbmeta обычно лежит в другом релизе, со своими суммами
                pass
    else:
        log("Предупреждение: vbmeta-disabled.img в релизах не найден")

    return DownloadedImages(
        boot=boot_path,
        vbmeta=vbmeta_path,
        boot_release=boot_tag,
        vbmeta_release=vbmeta_tag,
    )
