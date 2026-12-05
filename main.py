import customtkinter as ctk
import threading
import queue
import os
import sys
import ctypes
from datetime import datetime
from tkinter import simpledialog

from PIL import Image

try:
    import pystray
except ImportError:
    pystray = None

if sys.platform == "win32":
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('stalzone.optimizer')
    except Exception:
        pass

def resource_path(relative_path: str) -> str:
    try:
        base_path = sys._MEIPASS
    except Exception:
        base_path = os.path.abspath(".")
    return os.path.join(base_path, relative_path)

font_path = resource_path("Arimo-SemiBold.ttf")
if os.path.exists(font_path):
    try:
        ctypes.windll.gdi32.AddFontResourceW(font_path)
        hwnd = ctypes.windll.user32.GetDesktopWindow()
        ctypes.windll.user32.SendMessageW(hwnd, 0x001D, 0, 0)
    except Exception:
        pass
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.theme import (
    Colors, CATEGORY_LABELS, CATEGORY_ORDER,
    TIER_INFO, IMPACT_COLORS, IMPACT_LABELS, FONTS,
    PROCESS_CATEGORY_LABELS, PROCESS_CATEGORY_COLORS, PROCESS_ACTION_LABELS,
)
from src.icons import get_icon, icon_for_category, get_core_gauge
from src.models import (
    HardwareReport, TierAssessment, OptimizationToggle,
    OptimizationProfile, LiveMetrics, ProcessAnalysis,
)
from src.hardware import detect_hardware, get_live_metrics
from src.analyzer import assess_tier, get_default_toggles
from src.optimizations import apply_optimizations, revert_optimizations, apply_process_settings, sync_toggles_with_system, set_cleanup_logger, set_aggressive_cleanup
from src.settings_backup import (
    capture_backup, save_backup, load_backup, restore_backup,
    create_backup_if_not_exists, get_backup_path,
)
from src.process_optimizer import (
    analyze_processes, optimize_processes, kill_background_apps,
    get_process_description,
)
from src.servers import ServerBlockerTab
from src.crosshair import CrosshairTab
from src.presets import (
    save_user_preset, delete_user_preset, apply_preset,
    get_preset_names,
)
from src.app_settings import save_settings, load_settings

def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        try:
            return os.geteuid() == 0
        except AttributeError:
            return False

def progress_color_for(percent: float) -> str:
    if percent < 60: return Colors.EMERALD
    if percent < 85: return Colors.AMBER
    return Colors.RED

class LogSystem:
    LEVELS = {"DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL"}
    LEVEL_COLORS = {
        "DEBUG": Colors.LOG_DEBUG, "INFO": Colors.LOG_INFO, "SUCCESS": Colors.LOG_SUCCESS,
        "WARNING": Colors.LOG_WARNING, "ERROR": Colors.LOG_ERROR, "CRITICAL": Colors.LOG_CRITICAL,
    }

    def __init__(self, max_lines: int = 2000, max_visible: int = 500):
        self._queue: "queue.Queue" = queue.Queue()
        self._max_lines = max_lines
        self._max_visible = max_visible
        self._lines: list = []
        self._textbox = None

    def attach(self, textbox):
        self._textbox = textbox

        try:
            self._textbox.configure(state="normal")
            for ts, level, message in self._lines[-self._max_visible:]:
                color = self.LEVEL_COLORS.get(level, Colors.TEXT_SECONDARY)
                self._textbox.insert("end", f"[{ts}] {level:8s} | {message}\n", level)
                self._textbox.tag_config(level, foreground=color)
            self._textbox.configure(state="disabled")
            self._textbox.see("end")
        except Exception:
            pass

    def log(self, message: str, level: str = "INFO"):
        if level not in self.LEVELS: level = "INFO"
        ts = datetime.now().strftime("%H:%M:%S")
        entry = (ts, level, message)
        self._queue.put(entry)
        self._lines.append(entry)
        if len(self._lines) > self._max_lines:
            self._lines = self._lines[-self._max_lines:]

    def drain(self):
        if self._textbox is None:
            try:
                while True: self._queue.get_nowait()
            except queue.Empty: pass
            return
        count = 0
        while count < 50:
            try:
                ts, level, message = self._queue.get_nowait()
            except queue.Empty: break
            color = self.LEVEL_COLORS.get(level, Colors.TEXT_SECONDARY)
            tag = f"[{ts}] {level:8s}"
            try:
                self._textbox.configure(state="normal")
                self._textbox.insert("end", f"{tag} | ", level)
                self._textbox.insert("end", f"{message}\n")
                self._textbox.tag_config(level, foreground=color)
                self._textbox.tag_add(level, "end-2l linestart", "end-2l lineend")
                self._textbox.configure(state="disabled")
                self._textbox.see("end")
            except Exception: pass
            count += 1
        if count > 0:
            try:
                self._textbox.configure(state="normal")
                current_lines = int(self._textbox.index("end-1c").split(".")[0])
                if current_lines > self._max_visible:
                    self._textbox.delete("1.0", f"{current_lines - self._max_visible}.0")
                self._textbox.configure(state="disabled")
            except Exception: pass

    def clear(self):
        self._lines.clear()
        if self._textbox:
            try:
                self._textbox.configure(state="normal")
                self._textbox.delete("1.0", "end")
                self._textbox.configure(state="disabled")
            except Exception: pass

log_system = LogSystem()

def log(message: str, level: str = "INFO"):
    log_system.log(message, level)

class StalZoneApp(ctk.CTk):
    POLL_INTERVAL_SEC = 1
    DEFAULT_GAME_NAMES = ["Stalcraft.exe", "Stalcraftw.exe", "Stalzone.exe", "Stalzonew.exe"]

    def __init__(self):
        super().__init__()
        self.app_state = {
            "report": None, "tier": None, "toggles": [],
            "profile": self._make_default_profile(),
            "metrics": None, "loading": True, "applying": False,
            "game_names": list(self.DEFAULT_GAME_NAMES),
            "admin": is_admin(), "backup": None, "backup_path": None,
            "process_analysis": None, "optimizations_rendered": False,
            "auto_apply_enabled": False, "auto_apply_in_progress": False,
            "run_on_startup": False,
        }

        self.w = {}
        self.toggle_switches = {}
        self._cat_headers = {}
        self.core_bars = []
        self._opt_render_queue = []
        self._opt_render_token = 0
        self._opt_render_row = 0
        self._proc_render_queue = []
        self._proc_render_token = 0
        self._proc_render_row = 1
        self._stop_event = threading.Event()

        self._hw_queue: "queue.Queue" = queue.Queue()
        self._metrics_queue: "queue.Queue" = queue.Queue()
        self._apply_queue: "queue.Queue" = queue.Queue()
        self._proc_queue: "queue.Queue" = queue.Queue()
        self._backup_queue: "queue.Queue" = queue.Queue()
        self._auto_apply_queue: "queue.Queue" = queue.Queue()

        self.logo_image = None
        self.tabs = {}
        self._tabs_built = {}
        self.tab_servers = None
        self.tab_crosshair = None
        self._was_game_running = False
        self.tray_icon = None

        self._load_app_settings()

        self.setup_window()
        self.build_ui()
        self.setup_tray()
        self.start_background_threads()

        if "--minimized" in sys.argv:
            self.withdraw()

        self.after(150, self._drain_logs)
        self.after(100, self._drain_queues)

    def _make_default_profile(self) -> OptimizationProfile:
        return OptimizationProfile(
            toggles=[], game_process_names=list(self.DEFAULT_GAME_NAMES),
            timer_resolution_ms=0.5, process_priority="high",
            cpu_affinity_mode="physical", custom_affinity_cores=[],
            memory_cleanup_interval_sec=300, aggressive_ram_cleanup=False,
        )

    def _load_app_settings(self):
        data = load_settings()
        if data:
            self.app_state["auto_apply_enabled"] = data.get("auto_apply_enabled", False)
            self.app_state["run_on_startup"] = data.get("run_on_startup", False)
            p_data = data.get("profile", {})
            if p_data:
                self.app_state["profile"].timer_resolution_ms = p_data.get("timer_resolution_ms", 0.5)
                self.app_state["profile"].process_priority = p_data.get("process_priority", "high")
                self.app_state["profile"].cpu_affinity_mode = p_data.get("cpu_affinity_mode", "physical")
                self.app_state["profile"].memory_cleanup_interval_sec = p_data.get("memory_cleanup_interval_sec", 300)
                self.app_state["profile"].aggressive_ram_cleanup = p_data.get("aggressive_ram_cleanup", False)
                if p_data.get("game_process_names"):
                    self.app_state["profile"].game_process_names = p_data.get("game_process_names")
            self.app_state["game_names"] = self.app_state["profile"].game_process_names

    def _save_app_settings(self):
        save_settings(self.app_state)

    def setup_window(self):
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")
        try:
            ctk.ThemeManager("dark-blue").configure(
                button_color=Colors.AMBER, button_hover_color=Colors.AMBER_DARK,
            )
        except Exception: pass

        self.title("STALZONE OPTIMIZER")
        self.overrideredirect(False)
        self.configure(fg_color=Colors.BG_DARK)

        self.geometry("1100x670")
        self.minsize(900, 640)

        self.update_idletasks()
        self._center_on_primary_monitor()

        try:
            icon_path = resource_path("icon.ico")
            if os.path.exists(icon_path):
                self.iconbitmap(default=icon_path)
            else:
                png_path = resource_path("icon.png")
                if os.path.exists(png_path):
                    icon_img = Image.open(png_path)
                    self.iconphoto(True, ctk.CTkImage(icon_img))
        except Exception: pass

        self.protocol("WM_DELETE_WINDOW", self.hide_to_tray)

    def _primary_screen_size(self):

        try:
            import ctypes
            user32 = ctypes.windll.user32
            w = int(user32.GetSystemMetrics(0))
            h = int(user32.GetSystemMetrics(1))
            if w > 0 and h > 0:
                return w, h
        except Exception:
            pass
        return self.winfo_screenwidth(), self.winfo_screenheight()

    def _center_on_primary_monitor(self):
        try:
            self.update_idletasks()
            ww, wh = self.winfo_width(), self.winfo_height()
            sw, sh = self._primary_screen_size()
            x = max(0, (sw - ww) // 2)
            y = max(0, (sh - wh) // 2)
            self.geometry(f"+{x}+{y}")
        except Exception:
            pass

    def build_ui(self):
        self.main_frame = ctk.CTkFrame(self, corner_radius=15, fg_color=Colors.BG_DARK)
        self.main_frame.pack(fill="both", expand=True)

        self.main_frame.grid_columnconfigure(0, weight=1)
        self.main_frame.grid_rowconfigure(0, weight=0)
        self.main_frame.grid_rowconfigure(1, weight=1)
        self.main_frame.grid_rowconfigure(2, weight=0)

        self._build_header()
        self._build_main_content()
        self._build_footer()

    def _build_header(self):
        header = ctk.CTkFrame(
            self.main_frame, height=52, fg_color=Colors.BG_PANEL,
            corner_radius=15, border_width=0,
        )
        header.grid(row=0, column=0, sticky="ew", padx=10, pady=10)
        header.grid_propagate(False)

        header.grid_columnconfigure(0, weight=1)
        header.grid_columnconfigure(1, weight=0)
        header.grid_columnconfigure(2, weight=0)
        header.grid_columnconfigure(3, weight=0)
        header.grid_columnconfigure(4, weight=1)

        self.w["game_status"] = ctk.CTkLabel(
            header, text="Игра не запущена",
            font=FONTS["small"], text_color=Colors.TEXT_MUTED,
            image=get_icon("x", Colors.TEXT_MUTED, 12), compound="left",
        )
        self.w["game_status"].grid(row=0, column=3, sticky="e", padx=(120, 0), pady=8)

        try:
            self.logo_image = ctk.CTkImage(
                light_image=Image.open(resource_path("1_4.png")),
                size=(120, 30)
            )
            logo_label = ctk.CTkLabel(header, image=self.logo_image, text="")
            logo_label.grid(row=0, column=2, pady=8)
        except Exception:
            ctk.CTkLabel(
                header, text="STALZONE OPTIMIZER",
                font=FONTS["heading"], text_color=Colors.TEXT_PRIMARY,
            ).grid(row=0, column=2, pady=8)

        self.w["toast"] = ctk.CTkLabel(
            header, text="Инициализация...",
            font=FONTS["small"], text_color=Colors.TEXT_SECONDARY,
        )
        self.w["toast"].grid(row=0, column=1, sticky="w", padx=(0, 120), pady=8)

    def _set_toast(self, text: str, color: str = Colors.TEXT_SECONDARY):
        lbl = self.w.get("toast")
        if lbl:
            lbl.configure(text=text, text_color=color)

    def _build_main_content(self):
        main_area = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        main_area.grid(row=1, column=0, sticky="nsew", padx=10, pady=10)
        main_area.grid_columnconfigure(1, weight=1)
        main_area.grid_rowconfigure(0, weight=1)

        sidebar = ctk.CTkFrame(main_area, width=180, corner_radius=10, fg_color=Colors.BG_PANEL)
        sidebar.grid(row=0, column=0, sticky="nsw", padx=(0, 10))
        sidebar.grid_propagate(False)

        self.nav_buttons = {}
        nav_items = [
            ("ОБЗОР", "overview", "info"), ("ОПТИМИЗАЦИЯ", "optimizations", "power"),
            ("SERVER BLOCKER", "servers", "server"), ("CROSSHAIR", "crosshair", "crosshair"),
            ("ПРОЦЕССЫ", "processes", "processes"), ("НАСТРОЙКИ", "settings", "system"),
            ("ЛОГИ", "logs", "terminal"),
        ]

        for i, (text, tab_key, icon_name) in enumerate(nav_items):
            btn = ctk.CTkButton(
                sidebar, text=text, height=44, width=160,
                font=FONTS["body_bold"], fg_color="transparent",
                hover_color=Colors.BG_PANEL_LIGHT, text_color=Colors.TEXT_SECONDARY,
                corner_radius=8, anchor="w",
                image=get_icon(icon_name, Colors.TEXT_SECONDARY, 16), compound="left",
                command=lambda k=tab_key: self._show_tab(k)
            )
            btn.grid(row=i, column=0, pady=4, padx=10)
            self.nav_buttons[text] = btn

        self.content_frame = ctk.CTkFrame(main_area, fg_color="transparent")
        self.content_frame.grid(row=0, column=1, sticky="nsew")
        self.content_frame.grid_rowconfigure(0, weight=1)
        self.content_frame.grid_columnconfigure(0, weight=1)

        for name in ["overview", "optimizations", "processes", "settings", "logs"]:
            frame = ctk.CTkFrame(self.content_frame, fg_color=Colors.BG_PANEL, corner_radius=10)
            frame.grid(row=0, column=0, sticky="nsew")
            self.tabs[name] = frame
            self._tabs_built[name] = False

        self._build_overview_tab(self.tabs["overview"])
        self._tabs_built["overview"] = True

        self.tabs["overview"].tkraise()
        self._update_nav_buttons("ОБЗОР")

    def _show_tab(self, tab_key: str):
        if tab_key == "servers":
            if self.tab_servers is None:
                self.tab_servers = ServerBlockerTab(self.content_frame, log_func=log, toast_func=self._set_toast)
                self.tab_servers.grid(row=0, column=0, sticky="nsew")
            self.tab_servers.tkraise()
        elif tab_key == "crosshair":
            if self.tab_crosshair is None:
                self.tab_crosshair = CrosshairTab(self.content_frame, log_func=log, toast_func=self._set_toast)
                self.tab_crosshair.grid(row=0, column=0, sticky="nsew")
            self.tab_crosshair.tkraise()
        else:
            frame = self.tabs.get(tab_key)
            if frame is None: return
            if not self._tabs_built.get(tab_key):
                if tab_key == "optimizations": self._build_optimizations_tab(frame)
                elif tab_key == "processes": self._build_processes_tab(frame)
                elif tab_key == "settings": self._build_settings_tab(frame)
                elif tab_key == "logs": self._build_logs_tab(frame)
                self._tabs_built[tab_key] = True

            if tab_key == "optimizations" and self.app_state.get("toggles") and not self.app_state.get("optimizations_rendered"):
                self._render_optimizations()
                self.app_state["optimizations_rendered"] = True

            frame.tkraise()

        nav_map = {
            "overview": "ОБЗОР", "optimizations": "ОПТИМИЗАЦИЯ",
            "servers": "SERVER BLOCKER", "crosshair": "CROSSHAIR",
            "processes": "ПРОЦЕССЫ", "settings": "НАСТРОЙКИ", "logs": "ЛОГИ",
        }
        self._update_nav_buttons(nav_map.get(tab_key, ""))

    def _update_nav_buttons(self, active_name: str):
        for n, btn in self.nav_buttons.items():
            if n == active_name:
                btn.configure(fg_color=Colors.EMERALD_DARK, text_color=Colors.TEXT_PRIMARY)
            else:
                btn.configure(fg_color="transparent", text_color=Colors.TEXT_SECONDARY)

    def _build_overview_tab(self, parent):
        parent.grid_columnconfigure(1, weight=1)
        parent.grid_rowconfigure(0, weight=1)

        left = ctk.CTkFrame(parent, fg_color=Colors.BG_PANEL_LIGHT, corner_radius=8)
        left.grid(row=0, column=0, sticky="nsw", padx=(10, 8), pady=10)
        left.grid_propagate(False)
        left.configure(width=480)

        ctk.CTkLabel(
            left, text="Характеристики ПК", font=FONTS["subheading"], text_color=Colors.AMBER,
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=12, pady=(10, 4))

        self.w["specs_grid"] = ctk.CTkFrame(left, fg_color="transparent")
        self.w["specs_grid"].grid(row=1, column=0, columnspan=2, sticky="nsew", padx=8, pady=4)
        left.grid_columnconfigure(0, weight=1)

        self.w["specs_loading"] = ctk.CTkLabel(
            left, text="Определение оборудования...", font=FONTS["body"], text_color=Colors.TEXT_MUTED,
        )
        self.w["specs_loading"].grid(row=2, column=0, columnspan=2, padx=12, pady=20)

        right = ctk.CTkFrame(parent, fg_color="transparent")
        right.grid(row=0, column=1, sticky="nsew", padx=(0, 10), pady=10)
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(3, weight=1)

        tier_card = ctk.CTkFrame(right, fg_color=Colors.BG_PANEL_LIGHT, corner_radius=8)
        tier_card.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        tier_card.grid_columnconfigure(0, weight=1)

        self.w["tier_badge"] = ctk.CTkLabel(
            tier_card, text="—", font=FONTS["tier_big"], text_color=Colors.TEXT_PRIMARY, fg_color=Colors.BG_PANEL,
            corner_radius=6, height=46,
        )
        self.w["tier_badge"].grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 4))

        info_row = ctk.CTkFrame(tier_card, fg_color="transparent")
        info_row.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 8))
        info_row.grid_columnconfigure(0, weight=1)
        info_row.grid_columnconfigure(1, weight=1)

        self.w["tier_score"] = ctk.CTkLabel(
            info_row, text="Score: —", font=FONTS["body_bold"], text_color=Colors.TEXT_SECONDARY,
        )
        self.w["tier_score"].grid(row=0, column=0, sticky="w")

        self.w["tier_fps"] = ctk.CTkLabel(
            info_row, text="FPS: —", font=FONTS["body_bold"], text_color=Colors.TEXT_SECONDARY,
        )
        self.w["tier_fps"].grid(row=0, column=1, sticky="e")

        self.w["tier_desc"] = ctk.CTkLabel(
            tier_card, text="", font=FONTS["small"], text_color=Colors.TEXT_MUTED, wraplength=500, justify="left",
        )
        self.w["tier_desc"].grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 8))

        monitor_card = ctk.CTkFrame(right, fg_color=Colors.BG_PANEL_LIGHT, corner_radius=8)
        monitor_card.grid(row=2, column=0, sticky="nsew", pady=(0, 8))
        monitor_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            monitor_card, text="Мониторинг ресурсов компьютера", font=FONTS["subheading"], text_color=Colors.AMBER,
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 6))

        self._build_metric_bar(monitor_card, 1, "CPU", "cpu_label", "cpu_bar")
        self._build_metric_bar(monitor_card, 2, "RAM", "ram_label", "ram_bar")
        self._build_metric_bar(monitor_card, 3, "Swap", "swap_label", "swap_bar")
        self.w["swap_row_frame"] = self.w["swap_bar"].master
        self.w["swap_row_frame"].grid_remove()

        cores_frame = ctk.CTkFrame(monitor_card, fg_color="transparent")
        cores_frame.grid(row=4, column=0, sticky="ew", padx=12, pady=(4, 6))
        cores_frame.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            cores_frame, text="По ядрам:", font=FONTS["small"], text_color=Colors.TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w")
        self.w["core_bars_frame"] = ctk.CTkFrame(cores_frame, fg_color="transparent")
        self.w["core_bars_frame"].grid(row=1, column=0, sticky="ew")

        self.w["game_proc_label"] = ctk.CTkLabel(
            monitor_card, text="Процесс игры: —", font=FONTS["small"], text_color=Colors.TEXT_SECONDARY, justify="left", anchor="w",
        )
        self.w["game_proc_label"].grid(row=5, column=0, sticky="ew", padx=12, pady=(0, 6))

    def _build_metric_bar(self, parent, row, label_text, label_key, bar_key):
        row_frame = ctk.CTkFrame(parent, fg_color="transparent")
        row_frame.grid(row=row, column=0, sticky="ew", padx=12, pady=2)
        row_frame.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            row_frame, text=label_text, font=FONTS["small"], text_color=Colors.TEXT_SECONDARY, width=42,
        ).grid(row=0, column=0, sticky="w")

        self.w[bar_key] = ctk.CTkProgressBar(
            row_frame, height=12, fg_color=Colors.BG_DARK, progress_color=Colors.EMERALD, border_width=0,
        )
        self.w[bar_key].set(0.0)
        self.w[bar_key].grid(row=0, column=1, sticky="ew", padx=(8, 8))

        self.w[label_key] = ctk.CTkLabel(
            row_frame, text="0%", font=FONTS["mono_small"], text_color=Colors.TEXT_PRIMARY, width=52, anchor="e",
        )
        self.w[label_key].grid(row=0, column=2, sticky="e")

    def _build_optimizations_tab(self, parent):
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(1, weight=1)

        topbar = ctk.CTkFrame(parent, fg_color=Colors.BG_PANEL_LIGHT, corner_radius=8, height=44)
        topbar.grid(row=0, column=0, sticky="ew", pady=(10, 8), padx=10)
        topbar.grid_columnconfigure(0, weight=1)
        topbar.grid_propagate(False)

        left_area = ctk.CTkFrame(topbar, fg_color="transparent")
        left_area.grid(row=0, column=0, sticky="w", padx=14, pady=8)

        self.w["active_count"] = ctk.CTkLabel(
            left_area, text="Активно: 0/0", font=FONTS["body_bold"], text_color=Colors.AMBER,
        )
        self.w["active_count"].grid(row=0, column=0, sticky="w")

        preset_names = ["Выбрать пресет..."] + get_preset_names()
        self.w["preset_menu"] = ctk.CTkOptionMenu(
            left_area, values=preset_names, width=180, height=26,
            font=FONTS["small"], fg_color=Colors.BG_DARK, button_color=Colors.AMBER,
            button_hover_color=Colors.AMBER_DARK, text_color=Colors.TEXT_PRIMARY,
            dropdown_fg_color=Colors.BG_PANEL_LIGHT, dropdown_hover_color=Colors.BORDER_LIGHT,
            dropdown_text_color=Colors.TEXT_PRIMARY, command=self.on_preset_selected,
        )
        self.w["preset_menu"].set("Выбрать пресет...")
        self.w["preset_menu"].grid(row=0, column=1, padx=(10, 0))

        ctk.CTkButton(
            left_area, text="Сохранить пресет", width=150, height=26,
            font=FONTS["small"], fg_color=Colors.BG_PANEL_LIGHT,
            hover_color=Colors.BORDER_LIGHT, text_color=Colors.TEXT_PRIMARY,
            image=get_icon("save", Colors.TEXT_PRIMARY, 14), compound="left",
            command=self.on_save_preset,
        ).grid(row=0, column=2, padx=4)

        ctk.CTkButton(
            left_area, text="Удалить пресет", width=140, height=26,
            font=FONTS["small"], fg_color=Colors.BG_PANEL_LIGHT,
            hover_color=Colors.BORDER_LIGHT, text_color=Colors.TEXT_PRIMARY,
            image=get_icon("trash", Colors.TEXT_PRIMARY, 14), compound="left",
            command=self.on_delete_preset,
        ).grid(row=0, column=3, padx=4)

        btns = ctk.CTkFrame(topbar, fg_color="transparent")
        btns.grid(row=0, column=1, sticky="e", padx=10, pady=6)
        
        self.w["btn_revert"] = ctk.CTkButton(
            btns, text="Отменить изменения", width=130, height=28,
            font=FONTS["small"], fg_color=Colors.RED_DARK,
            hover_color=Colors.RED, text_color=Colors.TEXT_PRIMARY, command=self.on_revert_clicked,
        )
        self.w["btn_revert"].grid(row=0, column=0, padx=4)
        
        self.w["btn_apply"] = ctk.CTkButton(
            btns, text="Применить оптимизации", width=150, height=28,
            font=FONTS["small"], fg_color=Colors.GREEN_MAIN,
            hover_color=Colors.GREEN_HOVER, text_color=Colors.TEXT_PRIMARY, command=self.on_apply_clicked,
        )
        self.w["btn_apply"].grid(row=0, column=1, padx=4)

        scroll = ctk.CTkScrollableFrame(
            parent, fg_color=Colors.BG_PANEL, corner_radius=0,
            scrollbar_button_color=Colors.BORDER_LIGHT, scrollbar_button_hover_color=Colors.AMBER,
        )
        scroll.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        scroll.grid_columnconfigure(0, weight=1)
        self.w["opt_scroll"] = scroll

    def _render_optimizations(self):

        scroll = self.w.get("opt_scroll")
        if scroll is None: return

        for child in scroll.winfo_children():
            child.destroy()
        self.toggle_switches.clear()
        self._cat_headers.clear()

        toggles = self.app_state.get("toggles") or []
        by_cat = {}
        for t in toggles:
            by_cat.setdefault(t.category, []).append(t)

        self._opt_render_token += 1
        self._opt_render_queue = [
            (cat, by_cat[cat]) for cat in CATEGORY_ORDER if by_cat.get(cat)
        ]
        self._opt_render_row = 0
        self._render_optimizations_chunk(self._opt_render_token)

    def _render_optimizations_chunk(self, token: int):
        if token != self._opt_render_token: return  # рендер superseded
        scroll = self.w.get("opt_scroll")
        if scroll is None or not self._opt_render_queue:
            self._update_active_count()
            return

        cat, cat_toggles = self._opt_render_queue.pop(0)
        active = sum(1 for t in cat_toggles if t.enabled)
        label = CATEGORY_LABELS.get(cat, cat)

        cat_frame = ctk.CTkFrame(scroll, fg_color=Colors.BG_PANEL_LIGHT, corner_radius=6)
        cat_frame.grid(row=self._opt_render_row, column=0, sticky="ew", padx=4, pady=(8, 4))
        cat_frame.grid_columnconfigure(0, weight=1)
        self._opt_render_row += 1

        header = ctk.CTkLabel(
            cat_frame, text=f"{label}  ({active}/{len(cat_toggles)})",
            font=FONTS["subheading"], text_color=Colors.AMBER,
            image=icon_for_category(cat, Colors.AMBER, 16), compound="left",
        )
        header.grid(row=0, column=0, sticky="w", padx=12, pady=(8, 4))
        self._cat_headers[cat] = header

        for t in cat_toggles:
            toggle_row = self._build_toggle_row(cat_frame, t)
            toggle_row.grid(sticky="ew", padx=4, pady=2)

        ctk.CTkLabel(cat_frame, text="", height=2).grid()

        if self._opt_render_queue:
            self.after(5, lambda: self._render_optimizations_chunk(token))
        else:
            self._update_active_count()

    def _build_toggle_row(self, parent, toggle: OptimizationToggle):
        row = ctk.CTkFrame(parent, fg_color=Colors.BG_PANEL, corner_radius=6)
        row.grid_columnconfigure(0, weight=1)

        left = ctk.CTkFrame(row, fg_color="transparent")
        left.grid(row=0, column=0, sticky="ew", padx=8, pady=6)
        left.grid_columnconfigure(0, weight=1)

        title_row = ctk.CTkFrame(left, fg_color="transparent")
        title_row.grid(row=0, column=0, sticky="ew")
        title_row.grid_columnconfigure(0, weight=1)

        title_text = toggle.title
        if toggle.recommended: title_text = f"* {title_text}"
        ctk.CTkLabel(
            title_row, text=title_text, font=FONTS["body_bold"], text_color=Colors.TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w")

        badge_col = ctk.CTkFrame(title_row, fg_color="transparent")
        badge_col.grid(row=0, column=1, sticky="e", padx=(6, 0))

        impact_color = IMPACT_COLORS.get(toggle.impact, Colors.TEXT_MUTED)
        impact_label = IMPACT_LABELS.get(toggle.impact, toggle.impact.upper())
        ctk.CTkLabel(
            badge_col, text=f" {impact_label} ", font=FONTS["tiny"], text_color=Colors.TEXT_PRIMARY, fg_color=impact_color,
            corner_radius=20, padx=2, pady=0, anchor="center", justify="center",
        ).grid(row=0, column=0, padx=2)

        if toggle.requires_admin:
            ctk.CTkLabel(
                badge_col, text=" admin ", font=FONTS["tiny"], text_color=Colors.TEXT_PRIMARY, fg_color=Colors.IMPACT_CRITICAL,
                corner_radius=20, padx=2, pady=0, anchor="center", justify="center"
            ).grid(row=0, column=1, padx=2)

        ctk.CTkLabel(
            left, text=toggle.description, font=FONTS["small"], text_color=Colors.TEXT_MUTED, wraplength=450, justify="left", anchor="w",
        ).grid(row=1, column=0, sticky="w", pady=(2, 0))

        switch = ctk.CTkSwitch(
            row, text="", width=46, height=22,
            progress_color=Colors.EMERALD, button_color=Colors.TEXT_PRIMARY,
            button_hover_color=Colors.TEXT_SECONDARY, fg_color=Colors.BG_DARK,
            command=lambda tid=toggle.id: self.on_toggle_changed(tid),
        )
        switch.grid(row=0, column=1, sticky="e", padx=12, pady=6)
        if toggle.enabled:
            switch.select()
        self.toggle_switches[toggle.id] = switch
        return row

    def _update_active_count(self):
        toggles = self.app_state.get("toggles") or []
        active = sum(1 for t in toggles if t.enabled)
        lbl = self.w.get("active_count")
        if lbl:
            lbl.configure(text=f"Активно: {active}/{len(toggles)}")

    def _build_settings_tab(self, parent):
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(0, weight=1)

        scroll = ctk.CTkScrollableFrame(
            parent, fg_color=Colors.BG_PANEL, corner_radius=0,
            scrollbar_button_color=Colors.BORDER_LIGHT, scrollbar_button_hover_color=Colors.AMBER,
        )
        scroll.grid(row=0, column=0, sticky="nsew", padx=10, pady=10)
        scroll.grid_columnconfigure(0, weight=1)

        auto_card = ctk.CTkFrame(scroll, fg_color=Colors.BG_PANEL_LIGHT, corner_radius=8)
        auto_card.grid(row=0, column=0, sticky="ew", padx=4, pady=(4, 8))
        auto_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            auto_card, text="Автоматизация", font=FONTS["subheading"], text_color=Colors.AMBER,
            image=get_icon("clock", Colors.AMBER, 15), compound="left",
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=14, pady=(12, 8))

        ctk.CTkLabel(
            auto_card, text="Запускать вместе с Windows (в свернутом виде)", font=FONTS["body"], text_color=Colors.TEXT_SECONDARY,
        ).grid(row=1, column=0, sticky="w", padx=14, pady=6)

        self.w["startup_switch"] = ctk.CTkSwitch(
            auto_card, text="", progress_color=Colors.EMERALD,
            button_color=Colors.TEXT_PRIMARY, button_hover_color=Colors.TEXT_SECONDARY, fg_color=Colors.BG_DARK,
            command=self.on_startup_changed,
        )
        if self.app_state.get("run_on_startup"):
            self.w["startup_switch"].select()
        self.w["startup_switch"].grid(row=1, column=1, sticky="w", padx=14, pady=6)

        ctk.CTkLabel(
            auto_card, text="Автоматически применять настройки CPU при обнаружении игры", font=FONTS["body"], text_color=Colors.TEXT_SECONDARY,
        ).grid(row=2, column=0, sticky="w", padx=14, pady=6)

        self.w["auto_apply_switch"] = ctk.CTkSwitch(
            auto_card, text="", progress_color=Colors.EMERALD,
            button_color=Colors.TEXT_PRIMARY, button_hover_color=Colors.TEXT_SECONDARY, fg_color=Colors.BG_DARK,
            command=self.on_auto_apply_changed,
        )
        if self.app_state.get("auto_apply_enabled"):
            self.w["auto_apply_switch"].select()
        self.w["auto_apply_switch"].grid(row=2, column=1, sticky="w", padx=14, pady=6)
        ctk.CTkLabel(
            auto_card, text="Настройки CPU (ядра и приоритет) применятся автоматически, как только игра запустится",
            font=FONTS["small"], text_color=Colors.TEXT_MUTED, justify="left",
        ).grid(row=3, column=0, columnspan=2, sticky="w", padx=14, pady=(0, 12))

        card = ctk.CTkFrame(scroll, fg_color=Colors.BG_PANEL_LIGHT, corner_radius=8)
        card.grid(row=1, column=0, sticky="ew", padx=4, pady=(0, 8))
        card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            card, text="Настройки профиля оптимизации", font=FONTS["subheading"], text_color=Colors.AMBER,
            image=get_icon("system", Colors.AMBER, 15), compound="left",
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=14, pady=(12, 8))

        row = 1
        ctk.CTkLabel(
            card, text="Имена процессов игры", font=FONTS["body"], text_color=Colors.TEXT_SECONDARY, anchor="w",
        ).grid(row=row, column=0, sticky="nw", padx=14, pady=6)
        self.w["game_names_text"] = ctk.CTkTextbox(
            card, height=64, font=FONTS["mono_small"], fg_color=Colors.BG_DARK, text_color=Colors.TEXT_PRIMARY,
        )
        self.w["game_names_text"].grid(row=row, column=1, sticky="ew", padx=14, pady=6)
        self.w["game_names_text"].insert("1.0", "\n".join(self.app_state["game_names"]))
        row += 1

        ctk.CTkLabel(
            card, text="Приоритет процесса", font=FONTS["body"], text_color=Colors.TEXT_SECONDARY,
        ).grid(row=row, column=0, sticky="w", padx=14, pady=6)
        self.w["priority_menu"] = ctk.CTkOptionMenu(
            card, values=["Выше обычного", "Высокий", "Реального времени"],
            fg_color=Colors.BG_DARK, button_color=Colors.AMBER, button_hover_color=Colors.AMBER_DARK, text_color=Colors.TEXT_PRIMARY,
            dropdown_fg_color=Colors.BG_PANEL_LIGHT, dropdown_hover_color=Colors.BORDER_LIGHT, dropdown_text_color=Colors.TEXT_PRIMARY, command=self.on_priority_changed,
        )
        prio_map = {"above_normal": "Выше обычного", "high": "Высокий", "realtime": "Реального времени"}
        self.w["priority_menu"].set(prio_map.get(self.app_state["profile"].process_priority, "Высокий"))
        self.w["priority_menu"].grid(row=row, column=1, sticky="w", padx=14, pady=6)
        row += 1

        ctk.CTkLabel(
            card, text="Режим CPU Affinity", font=FONTS["body"], text_color=Colors.TEXT_SECONDARY,
        ).grid(row=row, column=0, sticky="w", padx=14, pady=6)
        self.w["affinity_menu"] = ctk.CTkOptionMenu(
            card, values=["Только физические ядра", "Все логические ядра"],
            fg_color=Colors.BG_DARK, button_color=Colors.AMBER, button_hover_color=Colors.AMBER_DARK, text_color=Colors.TEXT_PRIMARY,
            dropdown_fg_color=Colors.BG_PANEL_LIGHT, dropdown_hover_color=Colors.BORDER_LIGHT, dropdown_text_color=Colors.TEXT_PRIMARY, command=self.on_affinity_changed,
        )
        aff_map = {"physical": "Только физические ядра", "all": "Все логические ядра"}
        self.w["affinity_menu"].set(aff_map.get(self.app_state["profile"].cpu_affinity_mode, "Только физические ядра"))
        self.w["affinity_menu"].grid(row=row, column=1, sticky="w", padx=14, pady=6)
        row += 1

        ctk.CTkLabel(
            card, text="Разрешение таймера (мс)", font=FONTS["body"], text_color=Colors.TEXT_SECONDARY,
        ).grid(row=row, column=0, sticky="w", padx=14, pady=6)
        slider_row = ctk.CTkFrame(card, fg_color="transparent")
        slider_row.grid(row=row, column=1, sticky="ew", padx=14, pady=6)
        slider_row.grid_columnconfigure(0, weight=1)
        self.w["timer_slider"] = ctk.CTkSlider(
            slider_row, from_=0.5, to=1.5, number_of_steps=20, progress_color=Colors.AMBER, button_color=Colors.AMBER,
            button_hover_color=Colors.AMBER_LIGHT, command=self.on_timer_changed,
        )
        self.w["timer_slider"].set(self.app_state["profile"].timer_resolution_ms)
        self.w["timer_slider"].grid(row=0, column=0, sticky="ew")
        self.w["timer_value"] = ctk.CTkLabel(
            slider_row, text=f"{self.app_state['profile'].timer_resolution_ms:.2f} мс", font=FONTS["mono_small"], text_color=Colors.TEXT_PRIMARY, width=70, anchor="e",
        )
        self.w["timer_value"].grid(row=0, column=1, padx=(8, 0))
        row += 1

        ctk.CTkLabel(
            card, text="Интервал очистки RAM (сек)", font=FONTS["body"], text_color=Colors.TEXT_SECONDARY,
        ).grid(row=row, column=0, sticky="w", padx=14, pady=6)
        slider_row2 = ctk.CTkFrame(card, fg_color="transparent")
        slider_row2.grid(row=row, column=1, sticky="ew", padx=14, pady=6)
        slider_row2.grid_columnconfigure(0, weight=1)
        self.w["ram_interval_slider"] = ctk.CTkSlider(
            slider_row2, from_=60, to=900, number_of_steps=28, progress_color=Colors.AMBER, button_color=Colors.AMBER,
            button_hover_color=Colors.AMBER_LIGHT, command=self.on_ram_interval_changed,
        )
        self.w["ram_interval_slider"].set(self.app_state["profile"].memory_cleanup_interval_sec)
        self.w["ram_interval_slider"].grid(row=0, column=0, sticky="ew")
        self.w["ram_interval_value"] = ctk.CTkLabel(
            slider_row2, text=f"{self.app_state['profile'].memory_cleanup_interval_sec} сек", font=FONTS["mono_small"], text_color=Colors.TEXT_PRIMARY, width=80, anchor="e",
        )
        self.w["ram_interval_value"].grid(row=0, column=1, padx=(8, 0))
        row += 1

        ctk.CTkLabel(
            card, text="Агрессивная очистка RAM", font=FONTS["body"], text_color=Colors.TEXT_SECONDARY,
        ).grid(row=row, column=0, sticky="w", padx=14, pady=6)
        agg_row = ctk.CTkFrame(card, fg_color="transparent")
        agg_row.grid(row=row, column=1, sticky="ew", padx=14, pady=6)
        agg_row.grid_columnconfigure(1, weight=1)
        self.w["aggressive_switch"] = ctk.CTkSwitch(
            agg_row, text="", progress_color=Colors.EMERALD, button_color=Colors.TEXT_PRIMARY, button_hover_color=Colors.TEXT_SECONDARY,
            fg_color=Colors.BG_DARK, command=self.on_aggressive_changed,
        )
        if self.app_state["profile"].aggressive_ram_cleanup:
            self.w["aggressive_switch"].select()
        self.w["aggressive_switch"].grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            agg_row, text="Сброс кэша — только при ОЗУ ≥ 90% и не чаще раза в 15 мин", font=FONTS["small"], text_color=Colors.TEXT_SECONDARY, anchor="w",
        ).grid(row=0, column=1, sticky="w", padx=10)
        row += 1
        
        ctk.CTkButton(
            card, text="Применить настройки (приоритет и ядра)", width=220, height=30,
            font=FONTS["small"], fg_color=Colors.GREEN_MAIN, hover_color=Colors.GREEN_HOVER, text_color=Colors.TEXT_PRIMARY,
            command=self.on_apply_process_settings,
        ).grid(row=row, column=0, columnspan=2, sticky="w", padx=14, pady=(10, 12))
        row += 1

        separator = ctk.CTkFrame(card, height=1, fg_color=Colors.BORDER)
        separator.grid(row=row, column=0, columnspan=2, sticky="ew", padx=14, pady=10)
        row += 1

        ctk.CTkLabel(
            card, text="Резервная копия настроек", font=FONTS["subheading"], text_color=Colors.AMBER,
        ).grid(row=row, column=0, columnspan=2, sticky="w", padx=14, pady=(4, 8))
        row += 1

        self.w["backup_status"] = ctk.CTkLabel(
            card, text="Проверка резервной копии...", font=FONTS["small"], text_color=Colors.TEXT_MUTED, anchor="w",
        )
        self.w["backup_status"].grid(row=row, column=0, columnspan=2, sticky="w", padx=14, pady=4)
        row += 1

        backup_btns = ctk.CTkFrame(card, fg_color="transparent")
        backup_btns.grid(row=row, column=0, columnspan=2, sticky="ew", padx=14, pady=6)
        backup_btns.grid_columnconfigure(4, weight=1)

        self.w["btn_create_backup"] = ctk.CTkButton(
            backup_btns, text="Создать копию", width=130, height=30, font=FONTS["small"], fg_color=Colors.EMERALD_DARK,
            hover_color=Colors.EMERALD, text_color=Colors.TEXT_PRIMARY, command=self.on_create_backup,
        )
        self.w["btn_create_backup"].grid(row=0, column=0, padx=3)

        self.w["btn_restore_backup"] = ctk.CTkButton(
            backup_btns, text="Восстановить из копии", width=180, height=30, font=FONTS["small"], fg_color=Colors.AMBER_DARK,
            hover_color=Colors.AMBER, text_color=Colors.TEXT_PRIMARY, command=self.on_restore_backup,
        )
        self.w["btn_restore_backup"].grid(row=0, column=1, padx=3)

    def _build_processes_tab(self, parent):
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(1, weight=1)
        topbar = ctk.CTkFrame(parent, fg_color=Colors.BG_PANEL_LIGHT, corner_radius=8, height=48)
        topbar.grid(row=0, column=0, sticky="ew", pady=(10, 8), padx=10)
        topbar.grid_columnconfigure(3, weight=1)
        topbar.grid_propagate(False)

        self.w["proc_stats"] = ctk.CTkLabel(
            topbar, text="Процессов: — | CPU: —% | RAM: — МБ", font=FONTS["body_bold"], text_color=Colors.AMBER,
        )
        self.w["proc_stats"].grid(row=0, column=0, sticky="w", padx=14, pady=10)

        self.w["btn_refresh_procs"] = ctk.CTkButton(
            topbar, text="Обновить", width=90, height=28, font=FONTS["small"], fg_color=Colors.BG_PANEL,
            hover_color=Colors.BORDER_LIGHT, text_color=Colors.TEXT_PRIMARY, command=self.on_refresh_processes,
        )
        self.w["btn_refresh_procs"].grid(row=0, column=1, padx=4, pady=8)

        self.w["btn_kill_bg"] = ctk.CTkButton(
            topbar, text="Закрыть фоновые", width=140, height=28, font=FONTS["small"], fg_color=Colors.RED_DARK,
            hover_color=Colors.RED, text_color=Colors.TEXT_PRIMARY,
            image=get_icon("trash", Colors.TEXT_PRIMARY, 14), compound="left",
            command=self.on_kill_background,
        )
        self.w["btn_kill_bg"].grid(row=0, column=2, padx=4, pady=8)

        scroll = ctk.CTkScrollableFrame(parent, fg_color=Colors.BG_PANEL, corner_radius=0)
        scroll.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        scroll.grid_columnconfigure(0, weight=1)
        self.w["proc_scroll"] = scroll

        ctk.CTkLabel(
            scroll, text="Нажмите «Обновить» для анализа процессов", font=FONTS["body"], text_color=Colors.TEXT_MUTED,
        ).pack(pady=40)

    def _build_logs_tab(self, parent):
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(1, weight=1)
        topbar = ctk.CTkFrame(parent, fg_color=Colors.BG_PANEL_LIGHT, corner_radius=8, height=44)
        topbar.grid(row=0, column=0, sticky="ew", pady=(10, 8), padx=10)
        topbar.grid_columnconfigure(1, weight=1)
        topbar.grid_propagate(False)

        ctk.CTkLabel(
            topbar, text="Консоль логов", font=FONTS["body_bold"], text_color=Colors.AMBER,
            image=get_icon("terminal", Colors.AMBER, 16), compound="left",
        ).grid(row=0, column=0, sticky="w", padx=14, pady=8)

        btns = ctk.CTkFrame(topbar, fg_color="transparent")
        btns.grid(row=0, column=2, sticky="e", padx=10, pady=6)
        ctk.CTkButton(
            btns, text="Очистить", width=90, height=28, font=FONTS["small"], fg_color=Colors.BG_PANEL,
            hover_color=Colors.BORDER_LIGHT, text_color=Colors.TEXT_PRIMARY, command=lambda: log_system.clear(),
        ).grid(row=0, column=0, padx=4)

        self.w["full_log"] = ctk.CTkTextbox(
            parent, font=FONTS["log"], fg_color=Colors.BG_PANEL_LIGHT, text_color=Colors.TEXT_SECONDARY,
            state="disabled", wrap="word", corner_radius=10
        )
        self.w["full_log"].grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        log_system.attach(self.w["full_log"])

    def _build_footer(self):
        footer = ctk.CTkFrame(self.main_frame, height=56, fg_color=Colors.BG_PANEL, corner_radius=15, border_width=0)
        footer.grid(row=2, column=0, sticky="ew", padx=10, pady=10)
        footer.grid_propagate(False)
        footer.grid_columnconfigure(1, weight=1)

        self.w["admin_status"] = ctk.CTkLabel(
            footer, text="Требуются права администратора", font=FONTS["body_bold"], text_color=Colors.RED,
            image=get_icon("warning", Colors.RED, 14), compound="left",
        )
        self.w["admin_status"].grid(row=0, column=0, sticky="w", padx=14, pady=12)
        self._update_admin_status()

    def _update_admin_status(self):
        lbl = self.w.get("admin_status")
        if lbl is None: return
        if self.app_state.get("admin"):
            lbl.configure(text="Права администратора", text_color=Colors.PROC_GAME,
                          image=get_icon("check", Colors.PROC_GAME, 14), compound="left")
        else:
            lbl.configure(text="Требуются права администратора", text_color=Colors.RED,
                          image=get_icon("warning", Colors.RED, 14), compound="left")

    def setup_tray(self):
        if not pystray: return
        try:
            image_path = resource_path("icon.png")
            if not os.path.exists(image_path):
                image_path = resource_path("icon.ico")
            if os.path.exists(image_path):
                image = Image.open(image_path)
            else:
                image = Image.new('RGB', (64, 64), color = '#1a1d4e')
            
            menu = pystray.Menu(
                pystray.MenuItem("Открыть", self.show_window, default=True),
                pystray.MenuItem("Выход", self.quit_app)
            )
            self.tray_icon = pystray.Icon("stalzone", image, "StalZone Optimizer", menu)
            self.tray_icon.run_detached()
        except Exception as e:
            print(f"Tray error: {e}")

    def hide_to_tray(self):
        if self.tray_icon:
            self.withdraw()
        else:
            self.quit_app()

    def show_window(self, icon=None, item=None):

        self.after(0, self._restore_from_tray)

    def _restore_from_tray(self):
        try:
            self.deiconify()
            self._center_on_primary_monitor()
        except Exception:
            pass

    def quit_app(self, icon=None, item=None):

        try:
            self._save_app_settings()
        except Exception:
            pass

        self.app_state["quit_requested"] = True
        if self.tray_icon is not None:
            try:

                self.tray_icon.visible = False
                self.tray_icon.stop()
            except Exception:
                pass

        threading.Timer(1.5, os._exit, args=(0,)).start()

    def _quit_finalize(self):
        try:
            self.destroy()
        except Exception:
            pass
        os._exit(0)

    def start_background_threads(self):

        set_cleanup_logger(log)
        threading.Thread(target=self._detect_hardware_worker, daemon=True, name="hw_detect").start()
        threading.Thread(target=self._live_metrics_worker, daemon=True, name="metrics_poll").start()
        threading.Thread(target=self._auto_backup_worker, daemon=True, name="auto_backup").start()
        threading.Thread(target=self._auto_apply_watcher, daemon=True, name="auto_apply").start()
        log("StalZone Optimizer запущен", "INFO")
        log(f"Права администратора: {'да' if self.app_state['admin'] else 'НЕТ'}", "WARNING" if not self.app_state["admin"] else "INFO")

    def _auto_backup_worker(self):
        try:
            path = create_backup_if_not_exists()
            if path:
                backup = load_backup(path)
                if backup:
                    self._backup_queue.put(("auto_created", (backup, path)))
                    return
            backup = load_backup()
            if backup:
                self._backup_queue.put(("loaded", (backup, get_backup_path())))
            else:

                self._backup_queue.put(("none", None))
        except Exception as e:
            self._backup_queue.put(("error", str(e)))

    def _detect_hardware_worker(self):
        try:
            report = detect_hardware()
            tier = assess_tier(report)
            toggles = get_default_toggles(report)
            
            saved_data = load_settings()
            if saved_data and saved_data.get("toggles"):
                saved_toggles = saved_data["toggles"]
                for t in toggles:
                    if t.id in saved_toggles:
                        t.enabled = saved_toggles[t.id]
            
            log("Синхронизация статуса оптимизаций с системой...", "INFO")
            sync_toggles_with_system(toggles, report)
            
            profile = self.app_state["profile"]
            profile.toggles = toggles
            self._hw_queue.put(("ok", {"report": report, "tier": tier, "toggles": toggles}))
        except Exception as e:
            self._hw_queue.put(("error", str(e)))

    def _live_metrics_worker(self):
        while not self._stop_event.is_set():
            try:
                metrics = get_live_metrics(list(self.app_state.get("game_names") or []))
                self._metrics_queue.put(metrics)
            except Exception:
                self._metrics_queue.put(None)
            slept = 0
            while slept < self.POLL_INTERVAL_SEC and not self._stop_event.is_set():
                self._stop_event.wait(0.2)
                slept += 0.2

    def _auto_apply_watcher(self):
        while not self._stop_event.is_set():
            if not self.app_state.get("auto_apply_enabled"):
                self._was_game_running = False
                self._stop_event.wait(5)
                continue

            try:

                m = self.app_state.get("metrics")
                is_running = bool(m and m.game_process_running)

                if is_running and not self._was_game_running and self.app_state.get("toggles"):
                    if not self.app_state.get("applying") and not self.app_state.get("auto_apply_in_progress"):
                        self._auto_apply_queue.put(("apply", None))

                self._was_game_running = is_running
            except Exception:
                pass
            self._stop_event.wait(5)

    def _drain_logs(self):
        try: log_system.drain()
        except Exception: pass
        if not self._stop_event.is_set():
            self.after(150, self._drain_logs)

    def _drain_queues(self):

        if self.app_state.get("quit_requested"):
            self._quit_finalize()
            return
        try:
            while True:
                try: kind, payload = self._hw_queue.get_nowait()
                except queue.Empty: break
                try:
                    if kind == "ok": self._on_hardware_ready(payload)
                    else: self._on_hardware_error(payload)
                except Exception: pass
        except Exception: pass

        try:
            while True:
                try: m = self._metrics_queue.get_nowait()
                except queue.Empty: break
                if m is not None:
                    try: self._on_metrics_ready(m)
                    except Exception: pass
        except Exception: pass

        try:
            while True:
                try: res = self._apply_queue.get_nowait()
                except queue.Empty: break
                try: self._on_apply_message(res)
                except Exception: pass
        except Exception: pass

        try:
            while True:
                try: res = self._proc_queue.get_nowait()
                except queue.Empty: break
                try: self._on_process_analysis_ready(res)
                except Exception: pass
        except Exception: pass

        try:
            while True:
                try: res = self._backup_queue.get_nowait()
                except queue.Empty: break
                try: self._on_backup_message(res)
                except Exception: pass
        except Exception: pass

        try:
            while True:
                try: res = self._auto_apply_queue.get_nowait()
                except queue.Empty: break
                try: self._on_auto_apply_message(res)
                except Exception: pass
        except Exception: pass

        if not self._stop_event.is_set():
            self.after(100, self._drain_queues)

    def _on_hardware_ready(self, payload: dict):
        self.app_state["report"] = payload["report"]
        self.app_state["tier"] = payload["tier"]
        self.app_state["toggles"] = payload["toggles"]
        self.app_state["profile"].toggles = payload["toggles"]
        self.app_state["loading"] = False

        loading = self.w.get("specs_loading")
        if loading: loading.grid_forget()

        self._populate_specs(payload["report"])
        self._populate_tier(payload["tier"])

        if self._tabs_built.get("optimizations"):
            self._render_optimizations()
            self.app_state["optimizations_rendered"] = True

    def _on_hardware_error(self, err: str):
        loading = self.w.get("specs_loading")
        if loading: loading.configure(text=f"Ошибка определения:\n{err}", text_color=Colors.RED)
        self._set_toast(f"Ошибка: {err}", Colors.RED)

    def _populate_specs(self, report: HardwareReport):
        """Характеристики ПК: главные параметры с иконками, подпараметры —
        с явной текстовой подписью (Частота, Ядра, Свободно и т.д.)
        и отступом слева, чтобы visually «принадлежали» главному блоку."""
        grid = self.w.get("specs_grid")
        if grid is None: return
        for child in grid.winfo_children(): child.destroy()
        grid.grid_columnconfigure(1, weight=0)
        grid.grid_columnconfigure(2, weight=1)

        # (icon, label, value, is_header)
        rows = []
        cpu = report.cpu
        rows.append(("cpu", "Процессор", f"{cpu.brand}", True))
        rows.append(("", "Ядра (физ./лог.)", f"{cpu.cores_physical} / {cpu.cores_logical}", False))
        rows.append(("", "Базовая частота", f"{cpu.speed_ghz:.2f} ГГц", False))
        ram = report.ram
        rows.append(("memory", "Оперативная память", f"{ram.total_gb:.1f} ГБ", True))
        rows.append(("", "Свободно", f"{ram.free_gb:.1f} ГБ", False))
        if report.gpus:
            g = report.gpus[0]
            vram = f"{g.vram_mb} МБ" if g.vram_mb else "—"
            rows.append(("gpu", "Видеокарта", g.model, True))
            rows.append(("", "Видеопамять", vram, False))
        disk_count = len(report.disks)
        disk_types = ", ".join(sorted({d.type for d in report.disks})) or "—"
        rows.append(("disk", "Диски", f"{disk_count} шт. ({disk_types})", True))
        os_info = report.os
        rows.append(("system", "Операционная система", f"{os_info.distro} {os_info.release}", True))
        rows.append(("", "Разрядность", f"{os_info.arch}", False))
        if report.display_resolution:
            rows.append(("visual", "Дисплей", f"{report.display_resolution} @ {int(report.display_refresh_rate or 0)} Гц", True))

        for i, (icon, label, value, is_header) in enumerate(rows):
            if icon:
                ctk.CTkLabel(grid, text="", image=get_icon(icon, Colors.TEXT_SECONDARY, 14), width=24).grid(
                    row=i, column=0, sticky="w", padx=(8, 4), pady=(4 if is_header else 0, 0))
            else:
                ctk.CTkLabel(grid, text="", width=24).grid(
                    row=i, column=0, sticky="w", padx=(8, 4), pady=0)

            ctk.CTkLabel(
                grid, text=label,
                font=FONTS["body_bold"] if is_header else FONTS["small"],
                text_color=Colors.TEXT_PRIMARY if is_header else Colors.TEXT_SECONDARY,
                width=170, anchor="w",
            ).grid(row=i, column=1, sticky="w", padx=4, pady=(4 if is_header else 1, 1))
            ctk.CTkLabel(
                grid, text=value, font=FONTS["mono_small"],
                text_color=Colors.TEXT_PRIMARY, anchor="w",
            ).grid(row=i, column=2, sticky="w", padx=4, pady=(4 if is_header else 1, 1))

    def _populate_tier(self, tier: TierAssessment):
        info = TIER_INFO.get(tier.tier, TIER_INFO["unknown"])
        badge = self.w.get("tier_badge")
        if badge:
            badge.configure(text=info.get("label", tier.label), fg_color=info.get("color", Colors.TIER_UNKNOWN), text_color=Colors.BG_DARKEST)
        if self.w.get("tier_score"):
            self.w["tier_score"].configure(text=f"Score: {tier.score}/100", text_color=info.get("color", Colors.TEXT_SECONDARY))
        if self.w.get("tier_fps"):
            self.w["tier_fps"].configure(text=f"FPS: ~{tier.estimated_fps_min}–{tier.estimated_fps_max}", text_color=info.get("color", Colors.TEXT_SECONDARY))
        if self.w.get("tier_desc"):
            self.w["tier_desc"].configure(text=tier.description or info.get("description", ""))

    def _on_metrics_ready(self, m: LiveMetrics):
        self.app_state["metrics"] = m
        gs = self.w.get("game_status")
        if gs:
            if m.game_process_running and m.game_process_name:
                gs.configure(text=f"Игра запущена: {m.game_process_name}", text_color=Colors.EMERALD,
                             image=get_icon("dot", "#10b981", 12), compound="left")
            else:
                gs.configure(text="Игра не запущена", text_color=Colors.TEXT_MUTED,
                             image=get_icon("x", Colors.TEXT_MUTED, 12), compound="left")

        gpl = self.w.get("game_proc_label")
        if gpl:
            if m.game_process_running and m.game_process_name:
                gpl.configure(
                    text=(f"Процесс игры: {m.game_process_name}\n"
                          f"PID: {m.game_process_pid or '—'}   "
                          f"CPU: {m.game_process_cpu or 0:.1f}%   "
                          f"RAM: {m.game_process_memory_mb or 0:.0f} МБ"),
                    text_color=Colors.TEXT_PRIMARY,
                )
            else:
                gpl.configure(text="Процесс игры: не обнаружен", text_color=Colors.TEXT_MUTED)

        cpu_pct = max(0.0, min(100.0, float(m.cpu_load or 0.0)))
        if self.w.get("cpu_bar"):
            self.w["cpu_bar"].configure(progress_color=progress_color_for(cpu_pct))
            self.w["cpu_bar"].set(cpu_pct / 100.0)
        if self.w.get("cpu_label"): self.w["cpu_label"].configure(text=f"{cpu_pct:.0f}%")

        ram_pct = max(0.0, min(100.0, float(m.ram_used_percent or 0.0)))
        if self.w.get("ram_bar"):
            self.w["ram_bar"].configure(progress_color=progress_color_for(ram_pct))
            self.w["ram_bar"].set(ram_pct / 100.0)
        if self.w.get("ram_label"):
            self.w["ram_label"].configure(text=f"{ram_pct:.0f}%  ({m.ram_used_gb:.1f}/{m.ram_total_gb:.1f} ГБ)")

        swap_row = self.w.get("swap_row_frame")
        report = self.app_state.get("report")
        swap_configured = (bool(report and report.ram and report.ram.swap_total_gb > 0))
        swap_pct = max(0.0, min(100.0, float(m.swap_used_percent or 0.0)))
        show_swap = swap_configured or swap_pct > 0
        if swap_row is not None:
            if show_swap and not swap_row.winfo_ismapped(): swap_row.grid()
            elif not show_swap and swap_row.winfo_ismapped(): swap_row.grid_remove()
        if show_swap:
            if self.w.get("swap_bar"):
                self.w["swap_bar"].configure(progress_color=progress_color_for(swap_pct))
                self.w["swap_bar"].set(swap_pct / 100.0)
            if self.w.get("swap_label"): self.w["swap_label"].configure(text=f"{swap_pct:.0f}%")

        cores = m.cpu_per_core or []
        if len(cores) != len(self.core_bars): self._rebuild_core_bars(len(cores))
        for gauge, val in zip(self.core_bars, cores):
            v = max(0.0, min(100.0, float(val or 0.0)))
            gauge.configure(image=get_core_gauge(v, progress_color_for(v)))

    def _rebuild_core_bars(self, count: int):
        container = self.w.get("core_bars_frame")
        if container is None: return
        for child in container.winfo_children(): child.destroy()
        self.core_bars = []
        if count == 0:
            ctk.CTkLabel(container, text="—", font=FONTS["small"], text_color=Colors.TEXT_MUTED).grid(row=0, column=0, padx=2)
            return
        cols = count if count <= 4 else (8 if count > 8 else count)

        if count > 4:
            best = None
            for c in (4, 5, 6, 7, 8):
                if count % c == 0:
                    best = c
                    break
            cols = best or (4 if count % 4 == 0 else 6)
            if count in (5,):
                cols = 5
            elif count in (7,):
                cols = 7
            elif count > 8 and count % 8 not in (0, 4):
                cols = 6
        for i in range(count):
            cell = ctk.CTkFrame(container, fg_color="transparent")
            cell.grid(row=i // cols, column=i % cols, padx=(4, 4), pady=(4, 2))
            gauge = ctk.CTkLabel(
                cell, text="",
                image=get_core_gauge(0.0, Colors.EMERALD),
            )
            gauge.pack()
            ctk.CTkLabel(
                cell, text=str(i + 1),
                font=FONTS["tiny"], text_color=Colors.TEXT_MUTED,
            ).pack(pady=(0, 1))
            self.core_bars.append(gauge)

    def on_toggle_changed(self, toggle_id: str):
        sw = self.toggle_switches.get(toggle_id)
        if sw is None: return
        enabled = bool(sw.get())
        for t in self.app_state.get("toggles", []):
            if t.id == toggle_id:
                t.enabled = enabled
                break
        self.app_state["profile"].toggles = self.app_state["toggles"]
        self._save_app_settings()
        self._update_active_count()
        self._refresh_category_headers()

    def _refresh_category_headers(self):
        by_cat = {}
        for t in self.app_state.get("toggles", []):
            by_cat.setdefault(t.category, []).append(t)
        for cat, header in self._cat_headers.items():
            lst = by_cat.get(cat, [])
            if not lst: continue
            active = sum(1 for t in lst if t.enabled)
            label = CATEGORY_LABELS.get(cat, cat)
            try:
                header.configure(text=f"{label}  ({active}/{len(lst)})")
            except Exception:
                pass

    def on_preset_selected(self, value: str):
        if value == "Выбрать пресет...": return
        toggles = self.app_state.get("toggles") or []
        if not toggles:
            self._set_toast("Тогглы ещё не загружены", Colors.AMBER)
            return
        preset = apply_preset(value, toggles)
        if preset is None:
            self._set_toast(f"Пресет '{value}' не найден", Colors.RED)
            return
        for tid, sw in self.toggle_switches.items():
            for t in toggles:
                if t.id == tid:
                    if t.enabled: sw.select()
                    else: sw.deselect()
                    break
        self._update_active_count()
        self._refresh_category_headers()
        self._set_toast(f"Применён пресет: {value}", Colors.EMERALD)
        self._save_app_settings()

    def on_save_preset(self):
        toggles = self.app_state.get("toggles") or []
        if not toggles:
            self._set_toast("Нет тогглов для сохранения", Colors.AMBER)
            return
        name = simpledialog.askstring("Сохранить пресет", "Введите название пресета:")
        if not name: return
        desc = simpledialog.askstring("Сохранить пресет", "Описание (необязательно):") or ""
        try:
            save_user_preset(name, desc, toggles)
            self._set_toast(f"Пресет '{name}' сохранён", Colors.EMERALD)
            if self.w.get("preset_menu"):
                preset_names = ["Выбрать пресет..."] + get_preset_names()
                self.w["preset_menu"].configure(values=preset_names)
                self.w["preset_menu"].set("Выбрать пресет...")
        except Exception as e:
            self._set_toast(f"Ошибка: {e}", Colors.RED)

    def on_delete_preset(self):
        menu = self.w.get("preset_menu")
        if menu is None: return
        name = menu.get()
        if not name or name == "Выбрать пресет...":
            self._set_toast("Сначала выберите пресет в списке", Colors.AMBER)
            return
        try:
            if delete_user_preset(name):
                self._set_toast(f"Пресет '{name}' удалён", Colors.TEXT_SECONDARY)
                menu.configure(values=["Выбрать пресет..."] + get_preset_names())
                menu.set("Выбрать пресет...")
            else:
                self._set_toast(f"Пресет '{name}' удалить нельзя (встроенный или не найден)", Colors.AMBER)
        except Exception as e:
            self._set_toast(f"Ошибка: {e}", Colors.RED)

    def on_apply_process_settings(self, auto=False):
        if not auto:
            self._set_toast("Применение настроек процесса...", Colors.AMBER)
        log("Применение настроек CPU (приоритет и affinity)", "INFO")

        def worker():
            try:
                ok, msg = apply_process_settings(self.app_state["profile"], self.app_state["report"])
                self._apply_queue.put(("proc_settings_done", (ok, msg)))
            except Exception as e:
                self._apply_queue.put(("proc_settings_error", str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def on_auto_apply_changed(self):
        sw = self.w.get("auto_apply_switch")
        if sw is None: return
        enabled = bool(sw.get())
        self.app_state["auto_apply_enabled"] = enabled
        if enabled:
            self._set_toast("Авто-применение включено — настройки CPU применятся при запуске игры", Colors.EMERALD)
        else:
            self._set_toast("Авто-применение выключено", Colors.TEXT_SECONDARY)
        self._save_app_settings()

    def on_startup_changed(self):
        sw = self.w.get("startup_switch")
        if sw is None: return
        enabled = bool(sw.get())
        self.app_state["run_on_startup"] = enabled
        
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE)
            if enabled:

                if getattr(sys, "frozen", False):
                    cmd = f'"{sys.executable}" --minimized'
                else:
                    py_dir = os.path.dirname(sys.executable)
                    pythonw = os.path.join(py_dir, "pythonw.exe")
                    if not os.path.exists(pythonw):
                        pythonw = sys.executable
                    cmd = f'"{pythonw}" "{os.path.abspath(__file__)}" --minimized'
                winreg.SetValueEx(key, "StalZoneOptimizer", 0, winreg.REG_SZ, cmd)
                self._set_toast("Программа добавлена в автозапуск Windows", Colors.EMERALD)
            else:
                try:
                    winreg.DeleteValue(key, "StalZoneOptimizer")
                    self._set_toast("Программа удалена из автозапуска", Colors.TEXT_SECONDARY)
                except FileNotFoundError:
                    pass
            winreg.CloseKey(key)
        except Exception as e:
            self._set_toast(f"Ошибка автозапуска: {e}", Colors.RED)
            
        self._save_app_settings()

    def _on_auto_apply_message(self, msg):
        kind = msg[0] if isinstance(msg, tuple) else "error"
        if kind == "apply":
            log("Обнаружен запуск игры — автоматическое применение настроек CPU", "INFO")
            self.app_state["auto_apply_in_progress"] = True
            self.on_apply_process_settings(auto=True)

    def _sync_game_names_from_textbox(self):
        tb = self.w.get("game_names_text")
        if tb is None: return
        raw = tb.get("1.0", "end").strip()
        parts = [p.strip() for p in raw.replace(",", "\n").splitlines() if p.strip()]
        self.app_state["game_names"] = parts or list(self.DEFAULT_GAME_NAMES)
        self.app_state["profile"].game_process_names = self.app_state["game_names"]

    def on_priority_changed(self, value: str):
        mapping = {"Выше обычного": "above_normal", "Высокий": "high", "Реального времени": "realtime"}
        self.app_state["profile"].process_priority = mapping.get(value, "high")
        self._save_app_settings()

    def on_affinity_changed(self, value: str):
        if value.startswith("Только"): self.app_state["profile"].cpu_affinity_mode = "physical"
        else: self.app_state["profile"].cpu_affinity_mode = "all"
        self._save_app_settings()

    def on_timer_changed(self, value: float):
        v = round(float(value), 2)
        self.app_state["profile"].timer_resolution_ms = v
        if self.w.get("timer_value"): self.w["timer_value"].configure(text=f"{v:.2f} мс")
        self._save_app_settings()

    def on_ram_interval_changed(self, value: float):
        v = int(float(value))
        self.app_state["profile"].memory_cleanup_interval_sec = v
        if self.w.get("ram_interval_value"): self.w["ram_interval_value"].configure(text=f"{v} сек")
        self._save_app_settings()

    def on_aggressive_changed(self):
        sw = self.w.get("aggressive_switch")
        if sw is None: return
        enabled = bool(sw.get())
        self.app_state["profile"].aggressive_ram_cleanup = enabled

        try:
            set_aggressive_cleanup(enabled)
        except Exception:
            pass
        self._save_app_settings()

    def on_apply_clicked(self):
        if self.app_state.get("applying"): return
        if not self.app_state.get("toggles"):
            self._set_toast("Нет доступных оптимизаций", Colors.AMBER)
            return
        self._sync_game_names_from_textbox()
        self.app_state["applying"] = True
        self.app_state["apply_done"] = 0
        self.app_state["apply_total"] = sum(1 for t in self.app_state["toggles"] if t.enabled)
        self._set_toast(f"Применение оптимизаций (0/{self.app_state['apply_total']})...", Colors.AMBER)
        if self.w.get("btn_apply"): self.w["btn_apply"].configure(state="disabled", text="Применение...")
        if self.w.get("btn_revert"): self.w["btn_revert"].configure(state="disabled")
        threading.Thread(target=self._apply_worker, daemon=True, name="apply").start()

    def _apply_worker(self):
        def on_progress(result): self._apply_queue.put(("progress", result))
        try:
            results = apply_optimizations(self.app_state["toggles"], self.app_state["profile"], self.app_state["report"], progress_callback=on_progress)
            self._apply_queue.put(("done", results))
        except Exception as e:
            self._apply_queue.put(("error", str(e)))

    def on_revert_clicked(self):
        if self.app_state.get("applying"): return
        if not self.app_state.get("toggles"):
            self._set_toast("Нет активных оптимизаций", Colors.AMBER)
            return
        self.app_state["applying"] = True
        self.app_state["apply_done"] = 0
        self.app_state["apply_total"] = sum(1 for t in self.app_state["toggles"] if t.enabled)
        self._set_toast(f"Отмена изменений (0/{self.app_state['apply_total']})...", Colors.AMBER)
        if self.w.get("btn_apply"): self.w["btn_apply"].configure(state="disabled")
        if self.w.get("btn_revert"): self.w["btn_revert"].configure(state="disabled", text="Отмена...")
        threading.Thread(target=self._revert_worker, daemon=True, name="revert").start()

    def _revert_worker(self):
        def on_progress(result): self._apply_queue.put(("progress", result))
        try:
            results = revert_optimizations(self.app_state["toggles"], progress_callback=on_progress)
            self._apply_queue.put(("done", results))
        except Exception as e:
            self._apply_queue.put(("error", str(e)))

    def _on_apply_message(self, msg):
        kind = msg[0] if isinstance(msg, tuple) and msg else "error"
        data = msg[1] if isinstance(msg, tuple) and len(msg) > 1 else None

        if kind == "proc_settings_done":
            self.app_state["auto_apply_in_progress"] = False
            ok, msg_text = data
            self._set_toast("Настройки CPU применены" if ok else f"Ошибка: {msg_text}", Colors.EMERALD if ok else Colors.RED)
            return

        if kind == "proc_settings_error":
            self.app_state["auto_apply_in_progress"] = False
            self._set_toast(f"Ошибка: {data}", Colors.RED)
            return

        if kind == "progress":
            done = self.app_state.get("apply_done", 0) + 1
            total = self.app_state.get("apply_total", 0)
            self.app_state["apply_done"] = done
            action = getattr(data, "action", "applied") if data else "applied"
            if action == "applied": label = "Применение"
            elif action == "reverted": label = "Отмена"
            else: label = "Восстановление"
            self._set_toast(f"{label} оптимизаций ({done}/{total})...", Colors.AMBER)
            if data and hasattr(data, "toggle_id"):
                status = "[OK]" if data.success else "[ОШИБКА]"
                level = "SUCCESS" if data.success else "WARNING"
                log(f"  {status} {data.toggle_id}: {data.message}", level)
            return


        self.app_state["applying"] = False
        if self.w.get("btn_apply"): self.w["btn_apply"].configure(state="normal", text="Применить оптимизации")
        if self.w.get("btn_revert"): self.w["btn_revert"].configure(state="normal", text="Отменить изменения")
        if self.w.get("btn_kill_bg"): self.w["btn_kill_bg"].configure(state="normal", text="Закрыть фоновые")
        if self.w.get("btn_restore_backup"): self.w["btn_restore_backup"].configure(state="normal", text="Восстановить из копии")
        if self.w.get("btn_create_backup"): self.w["btn_create_backup"].configure(state="normal", text="Создать копию")

        if kind == "error":
            self._set_toast(f"Ошибка: {data}", Colors.RED)
            return

        results = data or []
        ok = sum(1 for r in results if r.success)
        fail = len(results) - ok
        first_action = results[0].action if results else "applied"
        if first_action == "reverted":
            msg_text = f"Отменено: {ok} успешно"
        elif first_action == "restored":
            msg_text = f"Восстановлено: {ok} успешно"
        else:
            msg_text = f"Применено: {ok} успешно"
        if fail: msg_text += f", {fail} с ошибкой"
        self._set_toast(msg_text, Colors.EMERALD if not fail else Colors.AMBER)

    def on_refresh_processes(self):
        if self.app_state.get("analyzing_procs"): return
        self.app_state["analyzing_procs"] = True
        self._set_toast("Анализ процессов...", Colors.AMBER)
        if self.w.get("btn_refresh_procs"): self.w["btn_refresh_procs"].configure(state="disabled", text="Анализ...")
        threading.Thread(target=self._analyze_processes_worker, daemon=True, name="proc_analyze").start()

    def _analyze_processes_worker(self):
        try:
            game_names = list(self.app_state.get("game_names") or [])
            analysis = analyze_processes(game_names)
            self._proc_queue.put(("done", analysis))
        except Exception as e:
            self._proc_queue.put(("error", str(e)))

    def _on_process_analysis_ready(self, payload):
        self.app_state["analyzing_procs"] = False
        if self.w.get("btn_refresh_procs"): self.w["btn_refresh_procs"].configure(state="normal", text="Обновить")
        kind, data = payload if isinstance(payload, tuple) else ("error", "unknown")
        if kind == "error":
            self._set_toast(f"Ошибка анализа: {data}", Colors.RED)
            return
        analysis: ProcessAnalysis = data
        self.app_state["process_analysis"] = analysis
        self._render_processes(analysis)
        self._set_toast(f"Процессов: {analysis.total_processes} | Найдено для оптимизации: {len(analysis.optimizable_processes)}", Colors.AMBER)

    def _render_processes(self, analysis: ProcessAnalysis):
        """Рендер списка процессов чанками по 5 строк — без заморозки UI."""
        scroll = self.w.get("proc_scroll")
        if scroll is None: return
        for child in scroll.winfo_children(): child.destroy()
        stats_lbl = self.w.get("proc_stats")
        if stats_lbl:
            stats_lbl.configure(text=f"Процессов: {analysis.total_processes} | CPU: {analysis.total_cpu_usage:.1f}% | RAM: {analysis.total_memory_mb:.0f} МБ")

        header = ctk.CTkFrame(scroll, fg_color=Colors.BG_PANEL_LIGHT, corner_radius=6)
        header.grid(row=0, column=0, sticky="ew", padx=4, pady=(4, 6))
        header.grid_columnconfigure(2, weight=1)
        ctk.CTkLabel(header, text="PID", font=FONTS["tiny"], text_color=Colors.TEXT_MUTED, width=60).grid(row=0, column=0, padx=4)
        ctk.CTkLabel(header, text="Имя", font=FONTS["tiny"], text_color=Colors.TEXT_MUTED, width=180).grid(row=0, column=1, padx=4, sticky="w")
        ctk.CTkLabel(header, text="Описание", font=FONTS["tiny"], text_color=Colors.TEXT_MUTED).grid(row=0, column=2, padx=4, sticky="w")
        ctk.CTkLabel(header, text="CPU%", font=FONTS["tiny"], text_color=Colors.TEXT_MUTED, width=55).grid(row=0, column=3, padx=4)
        ctk.CTkLabel(header, text="RAM МБ", font=FONTS["tiny"], text_color=Colors.TEXT_MUTED, width=60).grid(row=0, column=4, padx=4)
        ctk.CTkLabel(header, text="Категория", font=FONTS["tiny"], text_color=Colors.TEXT_MUTED, width=90).grid(row=0, column=5, padx=4)
        ctk.CTkLabel(header, text="Действие", font=FONTS["tiny"], text_color=Colors.TEXT_MUTED, width=120).grid(row=0, column=6, padx=4)

        self._proc_render_token += 1
        self._proc_render_queue = list(analysis.heavy_processes[:20])
        self._proc_render_row = 1
        self._render_processes_chunk(self._proc_render_token)

    def _render_processes_chunk(self, token: int):
        if token != self._proc_render_token: return
        scroll = self.w.get("proc_scroll")
        if scroll is None or not self._proc_render_queue: return

        batch = self._proc_render_queue[:5]
        self._proc_render_queue = self._proc_render_queue[5:]
        for p in batch:
            self._build_process_row(scroll, self._proc_render_row, p)
            self._proc_render_row += 1

        if self._proc_render_queue:
            self.after(5, lambda: self._render_processes_chunk(token))

    def _build_process_row(self, scroll, row_idx: int, p):
        row = ctk.CTkFrame(scroll, fg_color=Colors.BG_PANEL, corner_radius=4)
        row.grid(row=row_idx, column=0, sticky="ew", padx=4, pady=2)
        row.grid_columnconfigure(2, weight=1)
        ctk.CTkLabel(row, text=str(p.pid), font=FONTS["mono_small"], text_color=Colors.TEXT_MUTED, width=60).grid(row=0, column=0, padx=4)
        ctk.CTkLabel(row, text=p.name, font=FONTS["mono_small"], text_color=Colors.TEXT_PRIMARY, width=180, anchor="w").grid(row=0, column=1, padx=4, sticky="w")
        desc = get_process_description(p.name)
        ctk.CTkLabel(row, text=desc, font=FONTS["tiny"], text_color=Colors.TEXT_SECONDARY, anchor="w").grid(row=0, column=2, padx=4, sticky="w")
        cpu_color = progress_color_for(p.cpu_percent)
        ctk.CTkLabel(row, text=f"{p.cpu_percent:.1f}", font=FONTS["mono_small"], text_color=cpu_color, width=55).grid(row=0, column=3, padx=4)
        ctk.CTkLabel(row, text=f"{p.memory_mb:.0f}", font=FONTS["mono_small"], text_color=Colors.TEXT_PRIMARY, width=60).grid(row=0, column=4, padx=4)
        cat_color = PROCESS_CATEGORY_COLORS.get(p.category, Colors.TEXT_MUTED)
        ctk.CTkLabel(row, text=PROCESS_CATEGORY_LABELS.get(p.category, p.category), font=FONTS["tiny"], text_color=cat_color, width=90).grid(row=0, column=5, padx=4)


        if getattr(p, "is_suspended", False):
            action, action_text = "resume", PROCESS_ACTION_LABELS.get("resume", "Возобновить")
        else:
            action, action_text = p.recommended_action, PROCESS_ACTION_LABELS.get(p.recommended_action, p.recommended_action)

        if action == "keep":
            ctk.CTkLabel(row, text=action_text, font=FONTS["tiny"], text_color=Colors.TEXT_MUTED, width=120).grid(row=0, column=6, padx=4)
        else:
            ctk.CTkButton(
                row, text=action_text, width=110, height=22, font=FONTS["tiny"],
                fg_color=Colors.RED_DARK if action == "kill" else Colors.AMBER_DARK,
                hover_color=Colors.RED if action == "kill" else Colors.AMBER,
                text_color=Colors.TEXT_PRIMARY,
                command=lambda pid=p.pid, act=action: self.on_optimize_single_process(pid, act),
            ).grid(row=0, column=6, padx=4)

    def on_optimize_single_process(self, pid: int, action: str):
        actions = [{"pid": pid, "action": action}]
        threading.Thread(target=self._optimize_processes_worker, args=(actions,), daemon=True).start()

    def on_kill_background(self):
        if self.app_state.get("applying"):
            self._set_toast("Дождитесь завершения текущей операции", Colors.AMBER)
            return
        self.app_state["applying"] = True
        self._set_toast("Закрытие фоновых приложений...", Colors.AMBER)
        if self.w.get("btn_kill_bg"): self.w["btn_kill_bg"].configure(state="disabled", text="Закрытие...")
        threading.Thread(target=self._kill_background_worker, daemon=True).start()

    def _kill_background_worker(self):
        def on_progress(result): self._apply_queue.put(("progress", result))
        try:
            results = kill_background_apps(progress_callback=on_progress)
            self._apply_queue.put(("done", results))
        except Exception as e:
            self._apply_queue.put(("error", str(e)))

    def _optimize_processes_worker(self, actions):
        def on_progress(result): self._apply_queue.put(("progress", result))
        try:
            results = optimize_processes(actions, progress_callback=on_progress)
            self._apply_queue.put(("done", results))
        except Exception as e:
            self._apply_queue.put(("error", str(e)))

    def on_create_backup(self):
        if self.app_state.get("applying"): return
        self.app_state["applying"] = True
        self._set_toast("Создание резервной копии...", Colors.AMBER)
        if self.w.get("btn_create_backup"): self.w["btn_create_backup"].configure(state="disabled", text="Создание...")
        threading.Thread(target=self._create_backup_worker, daemon=True).start()

    def _create_backup_worker(self):
        try:
            backup = capture_backup()
            path = save_backup(backup)
            self._backup_queue.put(("created", (backup, path)))
        except Exception as e:
            self._backup_queue.put(("error", str(e)))

    def on_restore_backup(self):
        if self.app_state.get("applying"): return
        backup = self.app_state.get("backup")
        if backup is None:
            backup = load_backup()
            if backup is None:
                self._set_toast("Резервная копия не найдена.", Colors.AMBER)
                return
            self.app_state["backup"] = backup
        self.app_state["applying"] = True
        self._set_toast("Восстановление из копии...", Colors.AMBER)
        if self.w.get("btn_restore_backup"): self.w["btn_restore_backup"].configure(state="disabled", text="Восстановление...")
        threading.Thread(target=self._restore_backup_worker, args=(backup,), daemon=True).start()

    def _restore_backup_worker(self, backup):
        def on_progress(result): self._apply_queue.put(("progress", result))
        try:
            results = restore_backup(backup, progress_callback=on_progress)
            self._apply_queue.put(("done", results))
        except Exception as e:
            self._apply_queue.put(("error", str(e)))

    def _update_backup_status(self):
        lbl = self.w.get("backup_status")
        if lbl is None: return
        backup = self.app_state.get("backup")
        if backup is None:
            lbl.configure(text="Резервная копия не создана.", text_color=Colors.RED,
                          image=get_icon("warning", Colors.RED, 14), compound="left")
        else:
            reg_count = len(backup.registry_entries)
            svc_count = len(backup.services)
            lbl.configure(
                text=f"Копия от {backup.created_at[:19] if backup.created_at else '—'} | Реестр: {reg_count} | Сервисы: {svc_count}",
                text_color=Colors.AMBER,
                image=get_icon("check", Colors.AMBER, 14), compound="left",
            )

    def _on_backup_message(self, payload):
        kind, data = payload if isinstance(payload, tuple) else ("error", "unknown")
        if kind in ("created", "auto_created", "loaded"):
            backup, path = data
            self.app_state["backup"] = backup
            self.app_state["backup_path"] = path
            if kind == "created":
                self.app_state["applying"] = False
                if self.w.get("btn_create_backup"): self.w["btn_create_backup"].configure(state="normal", text="Создать копию")
            self._update_backup_status()
        elif kind == "none":
            self.app_state["backup"] = None
            self.app_state["backup_path"] = None
            self._update_backup_status()
        elif kind == "error":
            self.app_state["applying"] = False
            if self.w.get("btn_create_backup"): self.w["btn_create_backup"].configure(state="normal", text="Создать копию")
            if self.w.get("btn_restore_backup"): self.w["btn_restore_backup"].configure(state="normal", text="Восстановить из копии")
            self._set_toast(f"Ошибка backup: {data}", Colors.RED)

    def destroy(self):
        self._stop_event.set()
        try:
            self.tab_servers.stop()
        except Exception: pass
        try:
            self.tab_crosshair.stop_overlay()
        except Exception: pass
        try:
            super().destroy()
        except Exception: pass

def main():
    app = StalZoneApp()
    app.resizable(False, False)
    app.update()
    try:
        import pywinstyles
        pywinstyles.change_header_color(app, "#2B2A2A")
    except ImportError:
        pass
    app.mainloop()

if __name__ == "__main__":
    main()