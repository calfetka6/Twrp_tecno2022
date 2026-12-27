"""Графический интерфейс (Tkinter) — по умолчанию при запуске без аргументов."""

from __future__ import annotations

import queue
import threading
from pathlib import Path
from typing import Callable, Optional

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import APP_NAME, DEFAULT_REPO, DEVICE_NAME, __version__
from .backup import backup_root, create_backup, find_latest_backup
from .device import DeviceError, list_adb_devices, reboot_to_bootloader
from .download import DownloadError, fetch_latest_images, resolve_token
from .installer import InstallOptions, Installer, connect_fastboot, probe, restore_backup
from .tools import Tools, ToolsError, app_data_dir, find_tools, install_platform_tools
from .utils import IS_WINDOWS, format_bytes, open_folder

SLOT_CHOICES = ("авто (неактивный)", "a", "b")
SLOT_VALUES = {SLOT_CHOICES[0]: None, "a": "a", "b": "b"}

TAG_BY_PREFIX = (
    ("[ok]", "ok"),
    ("[!]", "warn"),
    ("[x]", "err"),
    ("[..]", "step"),
    ("[i]", "muted"),
)


def run_gui() -> int:
    """Запустить приложение. Возвращает код выхода для CLI-обёртки."""

    if IS_WINDOWS:
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # type: ignore[attr-defined]
        except Exception:
            pass

    app = App()
    app.mainloop()
    return 0


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()

        self.title(f"{APP_NAME} {__version__} · {DEVICE_NAME}")
        self.geometry("920x720")
        self.minsize(860, 640)

        self.log_queue: "queue.Queue[tuple]" = queue.Queue()
        self.tools: Tools = find_tools()
        self.image_path: Optional[Path] = None
        self.vbmeta_path: Optional[Path] = None
        self.backup_dir: Optional[Path] = None
        self.busy = False
        self._refreshing = False
        self._closing = False

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._build_style()
        self._build_ui()
        self._update_buttons()
        self.log(f"{APP_NAME} {__version__} · {DEVICE_NAME}")
        self.log("Подключите телефон, включите отладку по USB и нажмите «Проверить»." )
        self.after(200, self._pump_queue)
        self.after(400, self._refresh_status)

    # ------------------------------------------------------------------ UI
    def _build_style(self) -> None:
        style = ttk.Style(self)
        for theme in ("clam", "vista", "default"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        style.configure("Title.TLabel", font=("TkDefaultFont", 15, "bold"))
        style.configure("Sub.TLabel", foreground="#555555")
        style.configure("Accent.TButton", font=("TkDefaultFont", 11, "bold"))

    def _build_ui(self) -> None:
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)

        header = ttk.Frame(outer)
        header.pack(fill="x")
        ttk.Label(header, text=f"{APP_NAME} для {DEVICE_NAME}", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="Скачивает образ, делает бэкап, отключает AVB и прошивает TWRP в неактивный слот A/B.",
            style="Sub.TLabel",
        ).pack(anchor="w", pady=(2, 8))

        self._build_device_frame(outer)
        self._build_source_frame(outer)
        self._build_options_frame(outer)
        self._build_actions_frame(outer)
        self._build_log_frame(outer)

        status = ttk.Frame(outer)
        status.pack(fill="x", pady=(8, 0))
        self.progress = ttk.Progressbar(status, mode="determinate", maximum=100)
        self.progress.pack(side="left", fill="x", expand=True)
        self.progress_text = tk.StringVar(value="Готов к работе")
        ttk.Label(status, textvariable=self.progress_text, width=34, anchor="e").pack(side="left", padx=(8, 0))

    def _build_device_frame(self, parent) -> None:
        frame = ttk.LabelFrame(parent, text="Устройство", padding=10)
        frame.pack(fill="x", pady=(0, 8))

        row = ttk.Frame(frame)
        row.pack(fill="x")
        self.tools_var = tk.StringVar(value="platform-tools: проверка...")
        ttk.Label(row, textvariable=self.tools_var).pack(side="left")
        self.tools_button = ttk.Button(row, text="Скачать platform-tools", command=self.on_install_tools)
        self.tools_button.pack(side="right")

        row2 = ttk.Frame(frame)
        row2.pack(fill="x", pady=(6, 0))
        self.device_var = tk.StringVar(value="Устройство: не проверено")
        ttk.Label(row2, textvariable=self.device_var).pack(side="left")
        ttk.Button(row2, text="Проверить", command=self.on_check_device).pack(side="right")
        self.bootloader_button = ttk.Button(
            row2, text="В fastboot", command=self.on_reboot_bootloader
        )
        self.bootloader_button.pack(side="right", padx=(0, 6))

        self.details_var = tk.StringVar(value="")
        ttk.Label(frame, textvariable=self.details_var, style="Sub.TLabel").pack(anchor="w", pady=(6, 0))

    def _build_source_frame(self, parent) -> None:
        frame = ttk.LabelFrame(parent, text="Образ TWRP", padding=10)
        frame.pack(fill="x", pady=(0, 8))

        self.source_var = tk.StringVar(value="github")
        row = ttk.Frame(frame)
        row.pack(fill="x")
        ttk.Radiobutton(
            row, text="Скачать последний образ из GitHub", value="github",
            variable=self.source_var, command=self._update_source_state,
        ).pack(side="left")
        ttk.Radiobutton(
            row, text="Указать файл", value="local",
            variable=self.source_var, command=self._update_source_state,
        ).pack(side="left", padx=(12, 0))

        row2 = ttk.Frame(frame)
        row2.pack(fill="x", pady=(6, 0))
        self.image_var = tk.StringVar(value="boot.img не выбран")
        ttk.Label(row2, text="boot.img:", width=9).pack(side="left")
        ttk.Label(row2, textvariable=self.image_var).pack(side="left", fill="x", expand=True)
        ttk.Button(row2, text="Обзор...", command=self.on_pick_image).pack(side="right")
        self.download_button = ttk.Button(
            row2, text="Скачать образ", command=self.on_download_images, style="Accent.TButton"
        )
        self.download_button.pack(side="right", padx=(0, 6))

        row3 = ttk.Frame(frame)
        row3.pack(fill="x", pady=(6, 0))
        self.vbmeta_var = tk.StringVar(value="vbmeta-disabled.img не выбран")
        ttk.Label(row3, text="vbmeta:", width=9).pack(side="left")
        ttk.Label(row3, textvariable=self.vbmeta_var).pack(side="left", fill="x", expand=True)
        ttk.Button(row3, text="Обзор...", command=self.on_pick_vbmeta).pack(side="right")

        row4 = ttk.Frame(frame)
        row4.pack(fill="x", pady=(6, 0))
        ttk.Label(row4, text="GitHub token:", width=13).pack(side="left")
        self.token_var = tk.StringVar(value=resolve_token() or "")
        ttk.Entry(row4, textvariable=self.token_var, show="•").pack(side="left", fill="x", expand=True)
        ttk.Label(row4, text="(нужен для приватного репозитория)", style="Sub.TLabel").pack(
            side="left", padx=(8, 0)
        )
        self.repo_var = tk.StringVar(value=DEFAULT_REPO)
        row5 = ttk.Frame(frame)
        row5.pack(fill="x", pady=(6, 0))
        ttk.Label(row5, text="Репозиторий:", width=13).pack(side="left")
        ttk.Entry(row5, textvariable=self.repo_var).pack(side="left", fill="x", expand=True)

    def _build_options_frame(self, parent) -> None:
        frame = ttk.LabelFrame(parent, text="Параметры установки", padding=10)
        frame.pack(fill="x", pady=(0, 8))

        row = ttk.Frame(frame)
        row.pack(fill="x")
        self.backup_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(row, text="Бэкап boot/vbmeta", variable=self.backup_var).pack(side="left")
        ttk.Label(row, text="Слот:").pack(side="left", padx=(16, 4))
        self.slot_var = tk.StringVar(value=SLOT_CHOICES[0])
        ttk.Combobox(
            row, textvariable=self.slot_var, values=SLOT_CHOICES, state="readonly", width=20
        ).pack(side="left")
        self.reboot_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(row, text="Перезагрузить в recovery", variable=self.reboot_var).pack(
            side="left", padx=(16, 0)
        )
        ttk.Button(row, text="Открыть бэкапы", command=lambda: open_folder(backup_root())).pack(
            side="right"
        )

        self.backup_hint_var = tk.StringVar(value=f"Бэкапы: {backup_root()}")
        ttk.Label(frame, textvariable=self.backup_hint_var, style="Sub.TLabel").pack(
            anchor="w", pady=(6, 0)
        )

    def _build_actions_frame(self, parent) -> None:
        frame = ttk.Frame(parent)
        frame.pack(fill="x", pady=(0, 8))

        self.install_button = ttk.Button(
            frame, text="Установить TWRP", command=self.on_install, style="Accent.TButton"
        )
        self.install_button.pack(side="left", ipadx=10, ipady=4)
        self.backup_button = ttk.Button(frame, text="Только бэкап", command=self.on_backup_only)
        self.backup_button.pack(side="left", padx=(8, 0))
        self.restore_button = ttk.Button(frame, text="Вернуть сток", command=self.on_restore)
        self.restore_button.pack(side="left", padx=(8, 0))
        self.log_button = ttk.Button(frame, text="Сохранить лог", command=self.on_save_log)
        self.log_button.pack(side="right")

    def _build_log_frame(self, parent) -> None:
        frame = ttk.LabelFrame(parent, text="Журнал", padding=6)
        frame.pack(fill="both", expand=True)
        self.log_text = tk.Text(frame, height=14, wrap="word", font="TkFixedFont", state="disabled")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.log_text.tag_configure("ok", foreground="#1b7f3b")
        self.log_text.tag_configure("warn", foreground="#a05a00")
        self.log_text.tag_configure("err", foreground="#b00020")
        self.log_text.tag_configure("step", foreground="#1a4f9c")
        self.log_text.tag_configure("muted", foreground="#666666")

    # ------------------------------------------------------------- helpers
    def log(self, message: str) -> None:
        self.log_queue.put(("log", str(message)))

    def progress_cb(self, percent: int, text: str) -> None:
        self.log_queue.put(("progress", (percent, text)))

    def _append_log(self, message: str) -> None:
        tag = None
        for prefix, name in TAG_BY_PREFIX:
            if message.startswith(prefix):
                tag = name
                break
        self.log_text.configure(state="normal")
        self.log_text.insert("end", message + "\n", tag or ())
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _on_close(self) -> None:
        self._closing = True
        self.destroy()

    def _pump_queue(self) -> None:
        if self._closing:
            return
        while True:
            try:
                kind, payload = self.log_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self._append_log(payload)
            elif kind == "progress":
                percent, text = payload
                self.progress.configure(value=percent)
                self.progress_text.set(text)
            elif kind == "error":
                self._append_log(f"[x] {payload}")
                messagebox.showerror(APP_NAME, payload, parent=self)
            elif kind == "success":
                result, callback = payload
                if callback is not None:
                    callback(result)
            elif kind == "finish":
                self.busy = False
                self.progress.configure(value=0)
                self.progress_text.set("Готов к работе")
                self._update_buttons()
            elif kind == "status":
                self._apply_status(*payload)
        self.after(120, self._pump_queue)

    def _spawn(self, job: Callable[[], object], on_success: Optional[Callable] = None) -> None:
        if self.busy:
            return
        self.busy = True
        self._update_buttons()
        self.progress.configure(value=0)

        def runner() -> None:
            try:
                result = job()
            except (DeviceError, DownloadError, ToolsError) as exc:
                self.log_queue.put(("error", str(exc)))
            except Exception as exc:  # noqa: BLE001 - показываем пользователю
                self.log_queue.put(("error", f"{type(exc).__name__}: {exc}"))
            else:
                self.log_queue.put(("success", (result, on_success)))
            finally:
                self.log_queue.put(("finish", None))

        threading.Thread(target=runner, daemon=True).start()

    def _update_buttons(self) -> None:
        idle = not self.busy
        github = self.source_var.get() == "github"
        self.install_button.configure(state="normal" if idle and self.image_path else "disabled")
        self.backup_button.configure(state="normal" if idle and self.tools.fastboot else "disabled")
        self.restore_button.configure(state="normal" if idle and self.tools.fastboot else "disabled")
        self.download_button.configure(state="normal" if idle and github else "disabled")
        self.tools_button.configure(state="normal" if idle and not self.tools.ready else "disabled")

    def _update_source_state(self) -> None:
        self._update_buttons()

    def _apply_status(self, tools: Tools, report: dict) -> None:
        self.tools = tools
        if tools.ready:
            self.tools_var.set(f"platform-tools: {tools.adb.parent}")
        else:
            self.tools_var.set(f"platform-tools не найдены ({', '.join(tools.missing)})")

        adb_entries = report.get("adb") or []
        fastboot_serials = report.get("fastboot") or []
        info = report.get("info")

        if fastboot_serials:
            self.device_var.set(f"Fastboot: {fastboot_serials[0]}")
            if info is not None:
                unlocked = {True: "да", False: "нет", None: "неизвестно"}[info.unlocked]
                self.details_var.set(
                    f"{info.product_short} · слот {info.current_slot or '?'} · "
                    f"разблокирован: {unlocked} · "
                    f"{'поддерживается' if info.is_supported_product else 'НЕ KG5!'}"
                )
            else:
                self.details_var.set("")
        elif adb_entries:
            entry = adb_entries[0]
            self.device_var.set(f"Android: {entry.serial} ({entry.state})")
            self.details_var.set("Нажмите «В fastboot», чтобы перезагрузить в загрузчик.")
        else:
            self.device_var.set("Устройство не найдено")
            self.details_var.set("Подключите кабель и включите отладку по USB.")

        self._update_buttons()

    def _refresh_status(self) -> None:
        if self._closing:
            return
        if self._refreshing or self.busy:
            self.after(4000, self._refresh_status)
            return
        self._refreshing = True

        def job():
            tools = find_tools()
            return tools, probe(tools)

        def runner() -> None:
            try:
                tools, report = job()
            except Exception as exc:  # noqa: BLE001
                self.log_queue.put(("log", f"[!] Не удалось опросить устройство: {exc}"))
            else:
                self.log_queue.put(("status", (tools, report)))
            finally:
                self._refreshing = False
                self.after(4000, self._refresh_status)

        threading.Thread(target=runner, daemon=True).start()

    # ------------------------------------------------------------- actions
    def on_check_device(self) -> None:
        self.log("[..] Проверка устройства...")
        tools = find_tools()
        report = probe(tools)
        self._apply_status(tools, report)
        if report.get("fastboot"):
            self.log(f"[ok] fastboot: {report['fastboot'][0]}")
            info = report.get("info")
            if info is not None:
                self.log(f"     {info.describe()}")
        elif report.get("adb"):
            self.log("[i] Телефон в Android. Нажмите «В fastboot».")
        else:
            self.log("[!] Устройство не найдено.")

    def on_install_tools(self) -> None:
        def job():
            return install_platform_tools(self.log, self.progress_cb)

        def done(tools: Tools) -> None:
            self.tools = tools
            self._apply_status(tools, probe(tools))
            self.log("[ok] platform-tools установлены.")

        self._spawn(job, done)

    def on_reboot_bootloader(self) -> None:
        def job():
            tools = find_tools()
            if tools.adb is None:
                raise ToolsError("adb не найден")
            entries = [entry for entry in list_adb_devices(tools.adb) if entry.state == "device"]
            if not entries:
                raise DeviceError("Нет устройства в режиме Android (adb).")
            reboot_to_bootloader(tools.adb, entries[0].serial, log=self.log)
            return probe(tools)

        def done(report: dict) -> None:
            self._apply_status(find_tools(), report)
            self.log("[ok] Телефон перезагружен в fastboot.")

        self._spawn(job, done)

    def on_pick_image(self) -> None:
        path = filedialog.askopenfilename(
            title="Выберите boot.img с TWRP",
            filetypes=[("Android boot image", "*.img"), ("Все файлы", "*.*")],
        )
        if path:
            self.image_path = Path(path)
            self.image_var.set(f"{self.image_path} ({format_bytes(self.image_path.stat().st_size)})")
            self.source_var.set("local")
            self._update_buttons()

    def on_pick_vbmeta(self) -> None:
        path = filedialog.askopenfilename(
            title="Выберите vbmeta-disabled.img",
            filetypes=[("Image", "*.img"), ("Все файлы", "*.*")],
        )
        if path:
            self.vbmeta_path = Path(path)
            self.vbmeta_var.set(f"{self.vbmeta_path} ({format_bytes(self.vbmeta_path.stat().st_size)})")

    def on_download_images(self) -> None:
        repo = (self.repo_var.get() or DEFAULT_REPO).strip()
        token = resolve_token(self.token_var.get().strip() or None)
        dest = app_data_dir() / "images"

        def job():
            return fetch_latest_images(dest, repo=repo, token=token, log=self.log, progress=self.progress_cb)

        def done(images) -> None:
            self.image_path = images.boot
            self.image_var.set(f"{images.boot} ({format_bytes(images.boot.stat().st_size)})")
            if images.vbmeta is not None:
                self.vbmeta_path = images.vbmeta
                self.vbmeta_var.set(f"{images.vbmeta} ({format_bytes(images.vbmeta.stat().st_size)})")
            self.log(f"[ok] Образы готовы (boot: {images.boot_release or '?'})")
            self._update_buttons()

        self._spawn(job, done)

    def _install_options(self) -> Optional[InstallOptions]:
        if self.image_path is None:
            messagebox.showwarning(
                APP_NAME,
                "Сначала выберите boot.img: скачайте образ или укажите файл.",
                parent=self,
            )
            return None
        return InstallOptions(
            image=self.image_path,
            vbmeta=self.vbmeta_path,
            target_slot=SLOT_VALUES.get(self.slot_var.get(), None),
            do_backup=bool(self.backup_var.get()),
            require_backup=bool(self.backup_var.get()),
            reboot="recovery" if self.reboot_var.get() else "none",
            serial=None,
        )

    def on_install(self) -> None:
        options = self._install_options()
        if options is None:
            return
        summary = (
            f"Образ: {options.image}\n"
            f"vbmeta: {options.vbmeta or 'не выбран (AVB не будет отключён)'}\n"
            f"Слот: {self.slot_var.get()}\n"
            f"Бэкап: {'да' if options.do_backup else 'нет'}\n"
            f"Бэкапы: {backup_root()}\n\n"
            "TWRP заменит загрузку Android в выбранном слоте. Стоковый слот останется рабочим.\n"
            "Продолжить?"
        )
        if not messagebox.askyesno("Установка TWRP", summary, icon="warning", parent=self):
            self.log("[i] Установка отменена.")
            return

        def job():
            tools = find_tools()
            return Installer(tools, options, log=self.log, progress=self.progress_cb).run()

        def done(result) -> None:
            self.backup_dir = result.backup.directory if result.backup else None
            messagebox.showinfo("TWRP установлен", result.summary(), parent=self)
            self.log(f"[ok] {result.summary()}")

        self._spawn(job, done)

    def on_backup_only(self) -> None:
        def job():
            tools = find_tools()
            fastboot, serial = connect_fastboot(tools, log=self.log)
            info = fastboot.info(serial=serial)
            self.log(f"[i] {info.describe()}")
            return create_backup(fastboot, info, log=self.log, progress=self.progress_cb)

        def done(backup) -> None:
            self.backup_dir = backup.directory
            text = f"Бэкап: {backup.directory}"
            if backup.failed:
                text += f"\nНе удалось снять: {', '.join(backup.failed)}"
            messagebox.showinfo("Бэкап", text, parent=self)
            self.log(f"[ok] {text}")

        self._spawn(job, done)

    def on_restore(self) -> None:
        latest = find_latest_backup()
        directory = filedialog.askdirectory(
            title="Выберите папку бэкапа",
            initialdir=str(latest.parent if latest else backup_root()),
        )
        if not directory:
            return
        if not messagebox.askyesno(
            "Возврат на сток",
            f"Восстановить стоковые boot/vbmeta из\n{directory}?\n\n"
            "Активный слот будет переключён на исходный, телефон загрузится в Android.",
            icon="warning",
            parent=self,
        ):
            return

        def job():
            tools = find_tools()
            return restore_backup(tools, backup_dir=Path(directory), log=self.log, progress=self.progress_cb)

        def done(summary: str) -> None:
            messagebox.showinfo("Готово", summary, parent=self)
            self.log(f"[ok] {summary}")

        self._spawn(job, done)

    def on_save_log(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Сохранить журнал",
            defaultextension=".txt",
            filetypes=[("Текст", "*.txt"), ("Все файлы", "*.*")],
        )
        if not path:
            return
        text = self.log_text.get("1.0", "end")
        Path(path).write_text(text, encoding="utf-8")
        self.log(f"[ok] Журнал сохранён: {path}")
