"""Сценарии установки TWRP и возврата на сток."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import APP_NAME, DEVICE_NAME, __version__
from .backup import (
    BackupResult,
    create_backup,
    find_latest_backup,
    load_state,
    verify_backup,
)
from .device import (
    DeviceError,
    DeviceInfo,
    Fastboot,
    inactive_slot,
    list_adb_devices,
    list_fastboot_devices,
    parse_slot,
    reboot_to_bootloader,
    validate_boot_image,
    wait_for_fastboot,
)
from .tools import Tools, tools_version
from .utils import ProgressFn, format_bytes

LogFn = Callable[[str], None]

AVB_FLAGS = ("--disable-verity", "--disable-verification")


@dataclass
class InstallOptions:
    image: Path
    vbmeta: Optional[Path] = None
    target_slot: Optional[str] = None  # None = неактивный слот
    do_backup: bool = True
    require_backup: bool = True
    backup_dir: Optional[Path] = None
    reboot: str = "recovery"  # recovery | bootloader | none
    dry_run: bool = False
    serial: Optional[str] = None
    allow_unknown_device: bool = False
    allow_active_slot: bool = False
    wait_timeout: float = 180.0


@dataclass
class InstallResult:
    info: DeviceInfo
    original_slot: Optional[str]
    target_slot: str
    backup: Optional[BackupResult] = None
    vbmeta_flashed: bool = False
    notes: list = field(default_factory=list)

    def return_command(self) -> str:
        slot = self.original_slot or "a"
        return f"fastboot --set-active={slot} reboot"

    def summary(self) -> str:
        lines = [
            f"TWRP прошит в слот {self.target_slot}.",
            f"Стоковый слот: {self.original_slot or '?'} (Android остался нетронутым).",
        ]
        if self.backup is not None:
            lines.append(f"Бэкап разделов: {self.backup.directory}")
        if not self.vbmeta_flashed:
            lines.append(
                "vbmeta не прошивался: если загрузчик не примет образ, отключите проверку AVB "
                "файлом vbmeta-disabled.img (workflow «VBmeta (AVB off) · KG5»)."
            )
        lines.append(f"Вернуться на сток: {self.return_command()}")
        lines.extend(self.notes)
        return "\n".join(lines)


def probe(tools: Tools, *, serial: Optional[str] = None) -> dict:
    """Быстрая проверка окружения: adb/fastboot устройства и переменные."""

    report: dict = {"adb": None, "fastboot": None, "info": None, "error": None}
    if tools.adb is not None:
        try:
            report["adb"] = list_adb_devices(tools.adb)
        except Exception as exc:  # pragma: no cover - защита от неожиданностей
            report["error"] = str(exc)
    if tools.fastboot is not None:
        try:
            serials = list_fastboot_devices(tools.fastboot)
            report["fastboot"] = serials
            chosen = serial or (serials[0] if serials else None)
            if chosen:
                report["info"] = Fastboot(tools.fastboot, serial=chosen).info(serial=chosen)
        except Exception as exc:  # pragma: no cover
            report["error"] = str(exc)
    return report


def connect_fastboot(
    tools: Tools,
    *,
    serial: Optional[str] = None,
    log: LogFn = lambda _: None,
    timeout: float = 180.0,
    allow_android_reboot: bool = True,
) -> tuple:
    """Дождаться fastboot, при необходимости перезагрузив телефон из Android."""

    if tools.fastboot is None:
        raise DeviceError("fastboot не найден")

    serials = list_fastboot_devices(tools.fastboot)
    if serials:
        chosen = serial if serial and serial in serials else serials[0]
        log(f"Устройство в fastboot: {chosen}")
        return Fastboot(tools.fastboot, serial=chosen, log=log), chosen

    if allow_android_reboot and tools.adb is not None:
        entries = list_adb_devices(tools.adb)
        ready = [entry for entry in entries if entry.state == "device"]
        unauthorized = [entry for entry in entries if entry.state == "unauthorized"]
        if unauthorized and not ready:
            raise DeviceError(
                "Устройство подключено, но ADB не авторизован. Разрешите отладку по USB "
                "на экране телефона и повторите."
            )
        if ready:
            target = serial if serial and any(entry.serial == serial for entry in ready) else ready[0].serial
            reboot_to_bootloader(tools.adb, target, log=log)
            chosen = wait_for_fastboot(tools.fastboot, serial=target, timeout=timeout, log=log)
            return Fastboot(tools.fastboot, serial=chosen, log=log), chosen

    chosen = wait_for_fastboot(tools.fastboot, serial=serial, timeout=timeout, log=log)
    return Fastboot(tools.fastboot, serial=chosen, log=log), chosen


class Installer:
    """Пошаговая установка TWRP: проверка → бэкап → AVB → boot → слот."""

    def __init__(
        self,
        tools: Tools,
        options: InstallOptions,
        *,
        log: LogFn = lambda _: None,
        progress: Optional[ProgressFn] = None,
    ) -> None:
        self.tools = tools
        self.options = options
        self.log = log
        self.progress = progress

    # ------------------------------------------------------------------
    def _step(self, fraction: float, text: str) -> None:
        if self.progress is not None:
            self.progress(max(0, min(100, int(fraction * 100))), text)

    def _check_device(self, info: DeviceInfo) -> None:
        if info.unlocked is False:
            raise DeviceError(
                "Загрузчик заблокирован. Включите OEM unlocking в настройках для "
                "разработчиков, выполните `fastboot flashing unlock` и повторите."
            )
        if info.unlocked is None:
            self.log("Предупреждение: не удалось определить состояние загрузчика (getvar unlocked).")

        if not info.is_supported_product:
            message = (
                f"Устройство не похоже на {DEVICE_NAME}: product={info.product_short or '?'}."
            )
            if self.options.allow_unknown_device:
                self.log("Предупреждение: " + message + " Продолжаю (--allow-unknown-device).")
            else:
                raise DeviceError(
                    message
                    + " Этот образ только для KG5. Если уверены — используйте флаг --allow-unknown-device."
                )
        if info.slot_count < 2:
            raise DeviceError("У устройства нет A/B слотов — этот сценарий не поддерживается.")

    def _choose_slot(self, info: DeviceInfo) -> str:
        requested = parse_slot(self.options.target_slot)
        if requested:
            if requested == info.current_slot and not self.options.allow_active_slot:
                raise DeviceError(
                    f"Слот {requested} сейчас активен. Прошивка в активный слот заменит "
                    "загрузку Android. Укажите неактивный слот или добавьте --allow-active-slot."
                )
            return requested
        return inactive_slot(info.current_slot)

    def _prepare_backup(self, fastboot: Fastboot, info: DeviceInfo) -> Optional[BackupResult]:
        if not self.options.do_backup:
            if self.options.require_backup:
                raise DeviceError(
                    "Бэкап отключён, но он обязателен для безопасной установки. "
                    "Добавьте --no-backup, если действительно хотите продолжить без него."
                )
            self.log("Бэкап отключён (--no-backup).")
            return None

        if self.options.dry_run:
            self.log("[dry-run] Бэкап разделов пропущен.")
            return None

        self._step(0.15, "Бэкап boot/vbmeta")
        backup = create_backup(
            fastboot,
            info,
            dest_root=self.options.backup_dir,
            log=self.log,
            progress=self._backup_progress,
        )
        if backup.failed:
            details = "\n".join(f"  {name}: {text.splitlines()[0]}" for name, text in backup.failed.items())
            message = (
                "Не все разделы удалось сохранить через fastboot fetch:\n" + details
            )
            if self.options.require_backup:
                raise DeviceError(
                    message
                    + "\n\nСнимите полный бэкап через mtkclient (например `python mtk.py rl dump`) "
                    "или запустите с флагом --no-backup, если готовы рискнуть."
                )
            self.log("Предупреждение: " + message)
        return backup

    def _backup_progress(self, done: int, total: int) -> None:
        fraction = 0.15 + 0.45 * (done / total if total else 1.0)
        self._step(fraction, f"Бэкап разделов ({done}/{total})")

    # ------------------------------------------------------------------
    def run(self) -> InstallResult:
        options = self.options
        self.log(f"{APP_NAME} {__version__} · {DEVICE_NAME}")
        self.log(f"adb/fastboot: {self.tools.describe()}")

        if self.tools.fastboot is not None:
            self.log(f"fastboot: {tools_version(self.tools.fastboot)}")

        validate_boot_image(options.image)
        self.log(f"Образ: {options.image} ({format_bytes(options.image.stat().st_size)})")
        if options.vbmeta is not None:
            if not Path(options.vbmeta).is_file():
                raise DeviceError(f"Файл vbmeta не найден: {options.vbmeta}")
            self.log(f"vbmeta: {options.vbmeta} ({format_bytes(Path(options.vbmeta).stat().st_size)})")

        self._step(0.05, "Поиск устройства")
        fastboot, serial = connect_fastboot(
            self.tools,
            serial=options.serial,
            log=self.log,
            timeout=options.wait_timeout,
        )
        fastboot.dry_run = options.dry_run
        self._step(0.1, "Чтение параметров устройства")
        info = fastboot.info(serial=serial)
        self.log("Устройство: " + info.describe())

        self._check_device(info)
        target_slot = self._choose_slot(info)
        self.log(
            f"Активный слот: {info.current_slot or '?'} · TWRP будет прошит в слот {target_slot}"
        )

        result = InstallResult(info=info, original_slot=info.current_slot, target_slot=target_slot)

        backup = self._prepare_backup(fastboot, info)
        result.backup = backup

        self._step(0.65, "Отключение проверки AVB")
        if options.vbmeta is not None:
            fastboot.flash(f"vbmeta_{target_slot}", Path(options.vbmeta), extra=AVB_FLAGS)
            result.vbmeta_flashed = True
        else:
            self.log(
                "vbmeta не указан — шаг AVB пропущен. Если загрузчик откажется грузить TWRP, "
                "прошейте vbmeta-disabled.img вручную."
            )

        self._step(0.8, "Прошивка boot")
        fastboot.flash(f"boot_{target_slot}", Path(options.image))

        self._step(0.9, "Переключение активного слота")
        fastboot.set_active(target_slot)

        if options.reboot != "none":
            self._step(0.97, "Перезагрузка")
            fastboot.reboot("recovery" if options.reboot == "recovery" else "bootloader")

        self._step(1.0, "Готово")
        if options.dry_run:
            result.notes.append("Это был dry-run: на устройстве ничего не изменилось.")

        self.log("")
        self.log(result.summary())
        return result


def restore_backup(
    tools: Tools,
    *,
    backup_dir: Optional[Path] = None,
    slot: Optional[str] = None,
    reboot: str = "bootloader",
    serial: Optional[str] = None,
    dry_run: bool = False,
    log: LogFn = lambda _: None,
    progress: Optional[ProgressFn] = None,
) -> str:
    """Вернуть стоковые boot/vbmeta из бэкапа и сделать слот активным."""

    directory = Path(backup_dir) if backup_dir else find_latest_backup()
    if directory is None:
        raise DeviceError("Бэкапы не найдены. Укажите папку через --backup-dir.")
    if not directory.is_dir():
        raise DeviceError(f"Папка бэкапа не найдена: {directory}")

    log(f"Бэкап: {directory}")
    state = load_state(directory)
    log("Проверка контрольных сумм бэкапа:")
    verify_backup(directory, log=log)

    device_state = state.get("device") or {}
    original_slot = parse_slot(slot) or parse_slot(device_state.get("current_slot")) or "a"
    log(f"Возвращаю сток в слот {original_slot}")

    fastboot, _ = connect_fastboot(tools, serial=serial, log=log)
    fastboot.dry_run = dry_run

    partitions = (state.get("partitions") or {})
    flashed = []
    for name in (f"boot_{original_slot}", f"vbmeta_{original_slot}"):
        meta = partitions.get(name)
        if not meta:
            log(f"Предупреждение: в бэкапе нет {name} — пропускаю.")
            continue
        image = directory / meta.get("file", f"{name}.img")
        if not image.is_file():
            log(f"Предупреждение: файл {image} отсутствует — пропускаю.")
            continue
        fastboot.flash(name, image)
        flashed.append(name)

    if not flashed:
        raise DeviceError(
            "В бэкапе нет boot/vbmeta для нужного слота. Восстановите вручную через mtkclient."
        )

    fastboot.set_active(original_slot)
    if reboot != "none":
        fastboot.reboot("" if reboot == "bootloader" else reboot)

    summary = (
        f"Стоковые разделы восстановлены: {', '.join(flashed)}.\n"
        f"Активный слот: {original_slot}. Телефон должен загрузиться в Android."
    )
    log(summary)
    return summary
