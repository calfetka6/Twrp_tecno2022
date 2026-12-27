"""TWRP Installer для TECNO KG5 (Tecno Spark Go 2022).

Кросс-платформенное приложение (Windows / Linux): находит устройство,
скачивает готовый образ TWRP, делает бэкап разделов, отключает проверку AVB
и прошивает recovery в неактивный слот A/B.
"""

from __future__ import annotations

__version__ = "1.0.0"

APP_NAME = "TWRP Installer"
DEVICE_NAME = "TECNO KG5 (Tecno Spark Go 2022)"

#: Продукты, для которых собран образ. Значение из ``fastboot getvar product``.
DEVICE_PRODUCTS = ("kg5", "kg5h")

#: Репозиторий по умолчанию, из Releases которого берутся образы.
DEFAULT_REPO = "calfetka6/Twrp_tecno2022"

#: Магия Android boot image (header v0..v2).
BOOT_IMAGE_MAGIC = b"ANDROID!"

#: Имена ассетов в релизах.
BOOT_ASSET_HINT = "boot.img"
VBMETA_ASSET_HINT = "vbmeta"

__all__ = [
    "__version__",
    "APP_NAME",
    "DEVICE_NAME",
    "DEVICE_PRODUCTS",
    "DEFAULT_REPO",
    "BOOT_IMAGE_MAGIC",
]
