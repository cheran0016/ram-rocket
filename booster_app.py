"""RAM Rocket - one-click memory booster with a launch bay and a slim panel.

Tabs:
  Rocket   - Boost Now, Deep Clean, Game Mode; log
  Memory   - top 10 RAM hogs, refresh, trim idle
  Clean    - disk cleanup categories (temp, browser caches, updates,
             thumbnails, recycle bin, windows.old) with scan + confirm
  Startup  - programs that start with Windows, on/off switches
  Space    - biggest folders + known junk apps with uninstall
Extras: live RAM/CPU sparkline, three themes, takeoff sound, tray icon,
auto-boost schedule, start with Windows, animated result numbers.
"""

from __future__ import annotations

import ctypes
import io
import json
import math
import os
import queue
import random
import struct
import sys
import threading
import time
import wave
import tkinter as tk
from tkinter import messagebox

import booster_core as core

W, H = 620, 800
BAY_W, BAY_H = 620, 220
PAD_Y = 202
START_BASE_Y = 192.0
PEEK_BASE_Y = 92.0
FPS_MS = 16
POLL_MS = 100
MEM_REFRESH_MS = 2000
K = 0.75

THEMES = {
    "mint": {"label": "Mint", "bg": "#0d1117", "card": "#161b22", "card2": "#1c232d",
             "text": "#e8edf2", "accent": "#39c0a8", "accent_hi": "#4bd3ba",
             "muted": "#8a97a6", "warn": "#e0a33a", "red": "#e05c5c"},
    "amber": {"label": "Amber", "bg": "#120f0b", "card": "#1c1710", "card2": "#292013",
              "text": "#f3ece0", "accent": "#ffa63d", "accent_hi": "#ffbb66",
              "muted": "#9c9484", "warn": "#e05c5c", "red": "#e05c5c"},
    "ice": {"label": "Ice", "bg": "#0a0f14", "card": "#111922", "card2": "#1a2531",
            "text": "#e4eef6", "accent": "#5ab8ff", "accent_hi": "#84ccff",
            "muted": "#8296a8", "warn": "#e0a33a", "red": "#e05c5c"},
}
THEME_ORDER = ["mint", "amber", "ice"]

SETTINGS_DIR = os.path.join(os.environ.get("APPDATA", ""), "RAMRocket")
SETTINGS_PATH = os.path.join(SETTINGS_DIR, "settings.json")
DEFAULT_SETTINGS = {"theme": "mint", "sound": True, "tray_minimize": True,
                    "auto_minutes": 0}

_whoosh_cache: bytes | None = None


def _whoosh_bytes() -> bytes:
    global _whoosh_cache
    if _whoosh_cache is None:
        sr = 22050
        secs = 0.55
        n = int(sr * secs)
        frames = bytearray()
        for i in range(n):
            t = i / sr
            env = min(1.0, t / 0.05) * max(0.0, 1.0 - t / secs)
            f = 180 + 1400 * (t / secs) ** 1.5
            v = math.sin(2 * math.pi * f * t) * 0.3 + (random.random() * 2 - 1) * 0.22
            frames += struct.pack("<h", int(max(-1.0, min(1.0, v * env)) * 32767))
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes(bytes(frames))
        _whoosh_cache = buf.getvalue()
    return _whoosh_cache


def _play_whoosh() -> None:
    try:
        import winsound
        winsound.PlaySound(_whoosh_bytes(),
                           winsound.SND_MEMORY | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except Exception:
        pass


def _tray_image(accent: str):
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([2, 2, 62, 62], radius=12, fill="#14171c")
    d.polygon([(32, 8), (18, 26), (46, 26)], fill="#e05c5c")
    d.rounded_rectangle([22, 24, 42, 46], radius=6, fill="#e6ecf3")
    d.polygon([(22, 44), (10, 58), (24, 54)], fill="#e05c5c")
    d.polygon([(42, 44), (54, 58), (40, 54)], fill="#e05c5c")
    d.polygon([(27, 48), (37, 48), (32, 60)], fill=accent)
    return img


def _lerp_color(c1: str, c2: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


class HoverButton(tk.Button):
    """Flat button with hover and press feedback and a real disabled look."""

    def __init__(self, master, *, bg: str, hover: str, pressed: str, fg: str,
                 disabled_bg: str, disabled_fg: str, **kw) -> None:
        self._palette = {"normal": bg, "hover": hover, "pressed": pressed}
        self._fg = fg
        self._disabled_bg = disabled_bg
        self._disabled_fg = disabled_fg
        self._hovered = False
        kw.update(bg=bg, fg=fg, activebackground=pressed, activeforeground=fg,
                  relief="flat", bd=0, highlightthickness=0, cursor="hand2")
        super().__init__(master, **kw)
        self.bind("<Enter>", self._on_enter, add="+")
        self.bind("<Leave>", self._on_leave, add="+")
        self.bind("<ButtonPress-1>", self._on_press, add="+")
        self.bind("<ButtonRelease-1>", self._on_release, add="+")
        self._apply_state()

    def _enabled(self) -> bool:
        try:
            return str(self.cget("state")) == "normal"
        except tk.TclError:
            return False

    def _paint(self, state: str) -> None:
        if not self._enabled():
            return
        try:
            tk.Button.configure(self, bg=self._palette[state],
                                activebackground=self._palette["pressed"])
        except tk.TclError:
            pass

    def _apply_state(self) -> None:
        try:
            if self._enabled():
                tk.Button.configure(self, bg=self._palette["hover" if self._hovered else "normal"],
                                    fg=self._fg, activebackground=self._palette["pressed"],
                                    activeforeground=self._fg)
            else:
                tk.Button.configure(self, bg=self._disabled_bg, fg=self._disabled_fg,
                                    activebackground=self._disabled_bg,
                                    activeforeground=self._disabled_fg)
        except tk.TclError:
            pass

    def set_palette(self, bg: str, hover: str, pressed: str, fg: str,
                    disabled_bg: str, disabled_fg: str) -> None:
        self._palette = {"normal": bg, "hover": hover, "pressed": pressed}
        self._fg = fg
        self._disabled_bg = disabled_bg
        self._disabled_fg = disabled_fg
        self._apply_state()

    def configure(self, cnf=None, **kw):
        if isinstance(cnf, dict):
            kw = {**cnf, **kw}
            cnf = None
        result = tk.Button.configure(self, cnf, **kw)
        if "state" in kw:
            self._apply_state()
        return result

    config = configure

    def _on_enter(self, _event) -> None:
        self._hovered = True
        self._paint("hover")

    def _on_leave(self, _event) -> None:
        self._hovered = False
        self._paint("normal")

    def _on_press(self, _event) -> None:
        self._paint("pressed")

    def _on_release(self, _event) -> None:
        self._paint("hover" if self._hovered else "normal")


class RocketApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.q: queue.Queue = queue.Queue()
        self.running = True
        self.gen = 0
        self.settings = self._load_settings()
        self.pal = THEMES[self.settings["theme"]]

        # flight state
        self.phase = "idle"
        self.flight_kind = ""
        self.boost_done = False
        self.result: dict | None = None
        self.error: str | None = None
        self.busy = False
        self.bg_busy = False
        self.progress_text = ""
        self.start_t = 0.0
        self.last_t = time.perf_counter()
        self.base_y = START_BASE_Y
        self.prev_base_y = START_BASE_Y
        self.vy = 0.0
        self.smoke: list[dict] = []
        self.smoke_accum = 0.0
        self._percent = 0.0
        self._drag = {"x": 0, "y": 0}
        self._active_tab = "rocket"
        self.settings_open = False
        self._auto_job = None
        self._scanning = False
        self._cleaning = False
        self._ind_x: float | None = None
        self._ind_w = 0.0
        self._ind_seq = 0
        self._tab_ready = False
        self._settings_card: tk.Frame | None = None

        # feature state
        self.hist_ram: list[float] = []
        self.hist_cpu: list[float] = []
        self._cpu = 0.0
        self.game_state: dict | None = None
        self.startup_data: list[dict] = []
        self.clean_vars: dict[str, tk.BooleanVar] = {}
        self.clean_rows: dict[str, dict] = {}
        self.clean_scan: list[dict] = []
        self.space_rows: list[dict] = []
        self.junk_apps: list[dict] = []
        self.tray = None

        self.start_hidden = "--tray" in sys.argv

        root.overrideredirect(True)
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        win_h = min(H, max(620, sh - 60))   # fit short screens (e.g. 720p)
        x = max(0, (sw - W) // 2)
        y = max(10, (sh - win_h) // 2)
        root.geometry(f"{W}x{win_h}+{x}+{y}")
        root.attributes("-topmost", True)
        root.focus_force()
        root.bind("<Escape>", lambda e: self._on_close())
        psutil_cpu_prime()

        self._build_all()
        self._setup_tray()
        self._arm_auto()

        if self.start_hidden:
            root.withdraw()
        else:
            self.root.after(300, lambda: self._begin_flight("boost"))

        self.root.after(POLL_MS, self._poll_queue)
        self.root.after(MEM_REFRESH_MS, self._refresh_stats)
        self.root.after(1000, self._monitor_tick)

    # --- settings -------------------------------------------------------

    def _load_settings(self) -> dict:
        data = dict(DEFAULT_SETTINGS)
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                data.update(loaded)
        except Exception:
            pass
        if data.get("theme") not in THEMES:
            data["theme"] = "mint"
        return data

    def _save_settings(self) -> None:
        try:
            os.makedirs(SETTINGS_DIR, exist_ok=True)
            with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
                json.dump(self.settings, f)
        except Exception:
            pass

    # --- build everything ----------------------------------------------

    def _build_all(self) -> None:
        p = self.pal
        self.root.configure(bg=p["bg"])
        self._build_header()
        self._build_bay()
        self._build_stats()
        self._build_tabs()
        self._build_rocket_tab()
        self._build_memory_tab()
        self._build_clean_tab()
        self._build_startup_tab()
        self._build_space_tab()
        self._build_settings_overlay()
        self.phase = "idle"
        self._draw_bar()
        gen = self.gen
        self.root.after(FPS_MS, lambda: self._tick(gen))

    # --- window chrome --------------------------------------------------

    def _build_header(self) -> None:
        p = self.pal
        head = tk.Frame(self.root, bg=p["bg"])
        head.pack(fill="x", padx=16, pady=(12, 2))
        title = tk.Label(head, text="RAM Rocket", font=("Segoe UI", 14, "bold"),
                         fg=p["text"], bg=p["bg"])
        title.pack(side="left")
        admin = core.is_admin()
        badge = tk.Label(
            head, text="Administrator" if admin else "Limited mode",
            font=("Segoe UI", 8), fg=p["accent"] if admin else p["muted"],
            bg=p["card"], padx=8, pady=2)
        badge.pack(side="left", padx=(10, 0), pady=4)
        if not admin:
            admin_btn = tk.Label(head, text="run as admin", font=("Segoe UI", 8, "underline"),
                                 fg=p["accent"], bg=p["bg"], cursor="hand2")
            admin_btn.pack(side="left", padx=(6, 0))
            admin_btn.bind("<Button-1>", lambda e: self._relaunch_admin())
            self._hover_label(admin_btn, p["accent"], p["accent_hi"])
        close = tk.Label(head, text="\u2715", font=("Segoe UI", 11),
                         fg=p["muted"], bg=p["bg"], cursor="hand2", padx=3)
        close.pack(side="right")
        close.bind("<Button-1>", lambda e: self._on_close())
        self._hover_label(close, p["muted"], p["text"])
        gear = tk.Label(head, text="\u2699 Settings", font=("Segoe UI", 9),
                        fg=p["muted"], bg=p["bg"], cursor="hand2")
        gear.pack(side="right", padx=(0, 12))
        gear.bind("<Button-1>", lambda e: self._open_settings())
        self._hover_label(gear, p["muted"], p["text"])
        for w in (head, title, badge):
            w.bind("<Button-1>", self._drag_start)
            w.bind("<B1-Motion>", self._drag_move)

    def _drag_start(self, event) -> None:
        self._drag["x"] = event.x_root - self.root.winfo_x()
        self._drag["y"] = event.y_root - self.root.winfo_y()

    def _drag_move(self, event) -> None:
        self.root.geometry(f"+{event.x_root - self._drag['x']}+{event.y_root - self._drag['y']}")

    # --- launch bay -----------------------------------------------------

    def _build_bay(self) -> None:
        p = self.pal
        self.bay = tk.Canvas(self.root, width=BAY_W, height=BAY_H, bg=p["bg"],
                             highlightthickness=0)
        self.bay.pack(padx=0, pady=(0, 2))
        self.cx = BAY_W // 2
        self.stars: list[list[float]] = [
            [random.uniform(0, BAY_W), random.uniform(0, BAY_H),
             random.random() * 2 + 1.5, random.uniform(1.0, 2.2)]
            for _ in range(44)
        ]
        self.base_y = START_BASE_Y
        self.prev_base_y = START_BASE_Y
        self.vy = 0.0
        self.smoke = []
        self._draw_pad()
        self._draw_rocket()
        self.status_id = self.bay.create_text(
            self.cx, 16, text="", font=("Segoe UI", 10, "bold"), fill=p["accent"])

    def _draw_pad(self) -> None:
        c = self.bay
        c.create_rectangle(self.cx - 64, PAD_Y, self.cx + 64, PAD_Y + 12,
                           fill="#232b36", outline="", tags="static")
        c.create_rectangle(self.cx - 48, PAD_Y + 12, self.cx + 48, PAD_Y + 18,
                           fill="#1a2029", outline="", tags="static")
        c.create_rectangle(self.cx + 56, PAD_Y - 78, self.cx + 64, PAD_Y,
                           fill="#2a323d", outline="", tags="static")
        for i in range(3):
            ty = PAD_Y - 72 + i * 22
            c.create_line(self.cx + 42, ty, self.cx + 56, ty,
                          fill="#2a323d", width=2, tags="static")

    def _draw_rocket(self) -> None:
        c = self.bay
        cx, by, k = self.cx, self.base_y, K
        t = "rocket"
        c.create_polygon(cx - 22 * k, by - 34 * k, cx - 46 * k, by - 2 * k,
                         cx - 22 * k, by - 8 * k, fill="#e05c5c",
                         outline="#b54545", tags=t)
        c.create_polygon(cx + 22 * k, by - 34 * k, cx + 46 * k, by - 2 * k,
                         cx + 22 * k, by - 8 * k, fill="#e05c5c",
                         outline="#b54545", tags=t)
        c.create_polygon(cx - 12 * k, by - 10 * k, cx - 16 * k, by,
                         cx + 16 * k, by, cx + 12 * k, by - 10 * k,
                         fill="#4a5560", outline="#333b44", tags=t)
        c.create_rectangle(cx - 22 * k, by - 96 * k, cx + 22 * k, by - 8 * k,
                           fill="#e6ecf3", outline="#9aa7b4", tags=t)
        c.create_rectangle(cx - 22 * k, by - 42 * k, cx + 22 * k, by - 30 * k,
                           fill="#e05c5c", outline="", tags=t)
        c.create_polygon(cx, by - 156 * k, cx - 22 * k, by - 96 * k,
                         cx + 22 * k, by - 96 * k, fill="#e05c5c",
                         outline="#b54545", tags=t)
        c.create_oval(cx - 13 * k, by - 84 * k, cx + 13 * k, by - 58 * k,
                      fill="#2a323d", outline="#9aa7b4", tags=t)
        c.create_oval(cx - 9 * k, by - 80 * k, cx + 9 * k, by - 62 * k,
                      fill=self.pal["accent"], outline="", tags=t)

    # --- memory stats strip + sparkline ---------------------------------

    def _build_stats(self) -> None:
        p = self.pal
        strip = tk.Frame(self.root, bg=p["card"], highlightthickness=1,
                         highlightbackground=p["card2"])
        strip.pack(fill="x", padx=16, pady=(2, 8))
        self.used_lbl = tk.Label(strip, text="--", font=("Segoe UI", 20, "bold"),
                                 fg=p["text"], bg=p["card"])
        self.used_lbl.pack(side="left", padx=(14, 8), pady=8)
        self.pct_lbl = tk.Label(strip, text="", font=("Segoe UI", 10),
                                fg=p["muted"], bg=p["card"])
        self.pct_lbl.pack(side="left", anchor="s", pady=(0, 11))

        right = tk.Frame(strip, bg=p["card"])
        right.pack(side="right", padx=(0, 12), pady=6)
        self.cpu_lbl = tk.Label(right, text="CPU --%", font=("Segoe UI", 8),
                                fg=p["muted"], bg=p["card"], anchor="e")
        self.cpu_lbl.pack(side="top", anchor="e")
        self.spark = tk.Canvas(right, width=170, height=30, bg=p["card"],
                               highlightthickness=0)
        self.spark.pack(side="top")

        self.bar = tk.Canvas(strip, height=6, bg=p["card"], highlightthickness=0)
        self.bar.place(relx=0.0, rely=1.0, relwidth=1.0, height=4, y=-2)
        self.bar.bind("<Configure>", lambda e: self._draw_bar())

    def _draw_bar(self) -> None:
        p = self.pal
        self.bar.delete("all")
        w = max(self.bar.winfo_width(), 10)
        self.bar.create_rectangle(0, 0, w, 6, fill=p["card2"], outline="")
        pct = getattr(self, "_percent", 0.0)
        color = p["accent"] if pct < 70 else (p["warn"] if pct < 88 else p["red"])
        fill_w = int(w * min(pct, 100.0) / 100.0)
        if fill_w > 0:
            self.bar.create_rectangle(0, 0, fill_w, 6, fill=color, outline="")

    def _draw_spark(self) -> None:
        p = self.pal
        self.spark.delete("all")
        w, h = 170, 30
        self.spark.create_line(0, h - 1, w, h - 1, fill=p["card2"])
        for series, color in ((self.hist_ram, p["accent"]), (self.hist_cpu, p["muted"])):
            if len(series) < 2:
                continue
            step = w / max(1, len(series) - 1)
            pts = []
            for i, val in enumerate(series):
                y = h - 2 - (max(0.0, min(100.0, val)) / 100.0) * (h - 4)
                pts.append((i * step, y))
            for i in range(len(pts) - 1):
                self.spark.create_line(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1],
                                       fill=color, width=1.5)

    def _monitor_tick(self) -> None:
        try:
            snap = core.memory_snapshot()
            self._percent = snap["percent"]
            self.used_lbl.config(text=core.format_bytes(snap["used"]))
            self.pct_lbl.config(text=f"{snap['percent']:.0f}% used")
            self.hist_ram.append(snap["percent"])
            if len(self.hist_ram) > 60:
                self.hist_ram = self.hist_ram[-60:]
            self._cpu = psutil_cpu()
            self.hist_cpu.append(self._cpu)
            if len(self.hist_cpu) > 60:
                self.hist_cpu = self.hist_cpu[-60:]
            self.cpu_lbl.config(text=f"CPU {self._cpu:.0f}%  ·  RAM {snap['percent']:.0f}%")
            self._draw_bar()
            self._draw_spark()
            if self.tray is not None:
                try:
                    self.tray.title = f"RAM Rocket - {snap['percent']:.0f}% RAM"
                except Exception:
                    pass
        except Exception:
            pass
        if self.running:
            self.root.after(1000, self._monitor_tick)

    def _refresh_stats(self) -> None:
        try:
            snap = core.memory_snapshot()
            self._percent = snap["percent"]
            self.used_lbl.config(text=core.format_bytes(snap["used"]))
            self.pct_lbl.config(text=f"{snap['percent']:.0f}% used")
            self._draw_bar()
        except Exception:
            pass
        if self.running:
            self.root.after(MEM_REFRESH_MS, self._refresh_stats)

    # --- tabs -----------------------------------------------------------

    def _build_tabs(self) -> None:
        p = self.pal
        self._ind_x = None
        self._ind_w = 0.0
        self._ind_seq = 0
        self._tab_ready = False
        row = tk.Frame(self.root, bg=p["bg"])
        row.pack(fill="x", padx=16)
        self.tab_btns: dict[str, tk.Label] = {}
        for key, label in (("rocket", "Rocket"), ("memory", "Memory"),
                           ("clean", "Clean"), ("startup", "Startup"),
                           ("space", "Space")):
            lbl = tk.Label(row, text=label, font=("Segoe UI", 10, "bold"),
                           fg=p["muted"], bg=p["bg"], cursor="hand2", padx=3, pady=4)
            lbl.pack(side="left", padx=(0, 14))
            lbl.bind("<Button-1>", lambda e, k=key: self._show_tab(k))
            lbl.bind("<Enter>", lambda e, k=key: self._tab_hover(k, True))
            lbl.bind("<Leave>", lambda e, k=key: self._tab_hover(k, False))
            self.tab_btns[key] = lbl
        self.tab_indicator = tk.Frame(row, bg=p["accent"], height=3)
        row.bind("<Configure>", lambda e: self._snap_indicator())
        self.tab_container = tk.Frame(self.root, bg=p["bg"])
        self.tab_container.pack(fill="both", expand=True, padx=16, pady=(2, 12))
        self.tabs: dict[str, tk.Frame] = {}
        for key in ("rocket", "memory", "clean", "startup", "space"):
            self.tabs[key] = tk.Frame(self.tab_container, bg=p["bg"])
        self._show_tab("rocket")
        self.root.after_idle(self._snap_indicator)

    def _snap_indicator(self, retry: int = 0) -> None:
        lbl = self.tab_btns.get(self._active_tab)
        if lbl is None or not lbl.winfo_exists():
            return
        w = lbl.winfo_width()
        if w <= 1:
            if retry < 25 and self.running:
                self.root.after(20, lambda: self._snap_indicator(retry + 1))
            return
        x = lbl.winfo_x()
        tw = max(12, w)
        self._ind_x, self._ind_w = float(x), float(tw)
        try:
            self.tab_indicator.place(in_=lbl.master, x=x,
                                     y=lbl.winfo_y() + lbl.winfo_height() - 3, width=tw)
            self.tab_indicator.lift()
        except tk.TclError:
            pass

    def _tab_hover(self, key: str, entered: bool) -> None:
        lbl = self.tab_btns.get(key)
        if lbl is None or not lbl.winfo_exists() or key == self._active_tab:
            return
        p = self.pal
        lbl.config(fg=_lerp_color(p["muted"], p["text"], 0.55) if entered else p["muted"])

    def _move_indicator(self, target: tk.Label, animate: bool) -> None:
        tx = target.winfo_x()
        tw = max(12, target.winfo_width())
        ty = target.winfo_y() + target.winfo_height() - 3
        if not animate or self._ind_x is None:
            self._ind_x, self._ind_w = float(tx), float(tw)
            try:
                self.tab_indicator.place(in_=target.master, x=tx, y=ty, width=tw)
                self.tab_indicator.lift()
            except tk.TclError:
                pass
            return
        sx, sw = self._ind_x, self._ind_w
        t0 = time.perf_counter()
        dur = 0.18
        gen = self.gen
        self._ind_seq += 1
        seq = self._ind_seq

        def step() -> None:
            if not self.running or gen != self.gen or seq != self._ind_seq:
                return
            frac = min(1.0, (time.perf_counter() - t0) / dur)
            e = 1.0 - (1.0 - frac) ** 3
            x = sx + (tx - sx) * e
            w = sw + (tw - sw) * e
            self._ind_x, self._ind_w = x, w
            try:
                self.tab_indicator.place(in_=target.master, x=int(round(x)), y=ty,
                                         width=max(12, int(round(w))))
            except tk.TclError:
                return
            if frac < 1.0:
                self.root.after(16, step)
                return
            self._ind_x, self._ind_w = float(tx), float(tw)
            try:
                self.tab_indicator.place(in_=target.master, x=tx, y=ty, width=tw)
            except tk.TclError:
                pass

        step()

    def _show_tab(self, key: str) -> None:
        self._active_tab = key
        for k, frame in self.tabs.items():
            frame.pack_forget()
        self.tabs[key].pack(fill="both", expand=True)
        for k, lbl in self.tab_btns.items():
            lbl.config(fg=self.pal["text"] if k == key else self.pal["muted"])
        self.root.update_idletasks()
        lbl = self.tab_btns.get(key)
        if lbl is not None and lbl.winfo_exists():
            self._move_indicator(lbl, animate=self._tab_ready)
        self._tab_ready = True
        if key == "memory":
            self._refresh_memory()
        elif key == "clean":
            self._start_clean_scan()
        elif key == "startup":
            self._load_startup()
        elif key == "space":
            self._load_junk()

    # --- ui helpers -----------------------------------------------------

    def _btn_palette(self, primary: bool = False, theme: dict | None = None):
        p = self.pal
        if theme is not None:
            base = theme["card2"]
            return (base, _lerp_color(base, theme["accent"], 0.18),
                    _lerp_color(base, "#000000", 0.20), theme["accent"])
        if primary:
            return (p["accent"], p["accent_hi"], _lerp_color(p["accent"], "#000000", 0.16),
                    "#0c1114")
        base = p["card2"]
        return (base, _lerp_color(base, p["text"], 0.10),
                _lerp_color(base, "#000000", 0.22), p["text"])

    def _mk_button(self, parent, text: str, cmd, *, palette, font,
                   padx: int = 0, pady: int = 0, state: str = "normal") -> HoverButton:
        p = self.pal
        base, hover, pressed, fg = palette
        return HoverButton(parent, text=text, command=cmd, font=font, bg=base, hover=hover,
                           pressed=pressed, fg=fg, disabled_bg=p["card2"],
                           disabled_fg=p["muted"], padx=padx, pady=pady, state=state)

    def _hover_label(self, widget: tk.Label, normal: str, hover: str) -> None:
        widget.bind("<Enter>", lambda e: widget.config(fg=hover), add="+")
        widget.bind("<Leave>", lambda e: widget.config(fg=normal), add="+")

    def _grow_bar(self, canvas: tk.Canvas, target: int, color: str,
                  delay: float = 0.0, gen: int | None = None) -> None:
        if gen is None:
            gen = self.gen
        t_start = time.perf_counter() + delay
        dur = 0.22

        def step() -> None:
            if not self.running or gen != self.gen or not canvas.winfo_exists():
                return
            now = time.perf_counter()
            if now < t_start:
                self.root.after(16, step)
                return
            frac = min(1.0, (now - t_start) / dur)
            e = 1.0 - (1.0 - frac) ** 3
            w = max(1, int(target * e))
            try:
                canvas.delete("fill")
                canvas.create_rectangle(0, 0, w, 7, fill=color, outline="", tags="fill")
            except tk.TclError:
                return
            if frac < 1.0:
                self.root.after(16, step)

        step()

    # --- rocket tab -----------------------------------------------------

    def _build_rocket_tab(self) -> None:
        p = self.pal
        t = self.tabs["rocket"]

        def mkbtn(parent, text, primary, cmd):
            return self._mk_button(parent, text, cmd, palette=self._btn_palette(primary),
                                   font=("Segoe UI", 12, "bold"), pady=9)

        row = tk.Frame(t, bg=p["bg"])
        row.pack(fill="x", pady=(4, 6))
        self.boost_btn = mkbtn(row, "Boost Now", True, lambda: self._begin_flight("boost"))
        self.boost_btn.pack(side="left", fill="x", expand=True, padx=(0, 5))
        self.deep_btn = mkbtn(row, "Deep Clean", False, lambda: self._begin_flight("deep"))
        self.deep_btn.pack(side="left", fill="x", expand=True, padx=(5, 0))

        self.game_btn = mkbtn(t, self._game_btn_text(), False, self._toggle_game_mode)
        self.game_btn.pack(fill="x", pady=(0, 6))

        self.status_lbl = tk.Label(t, text="Idle", font=("Segoe UI", 9),
                                   fg=p["accent"], bg=p["bg"], anchor="w")
        self.status_lbl.pack(fill="x")

        self.log_txt = tk.Text(t, height=7, bg=p["card"], fg=p["text"],
                               font=("Consolas", 9), relief="flat", bd=0,
                               wrap="word", state="disabled", padx=12, pady=10,
                               highlightthickness=1, highlightbackground=p["card2"],
                               selectbackground=p["card2"], insertbackground=p["text"])
        self.log_txt.pack(fill="both", expand=True, pady=(6, 0))

    def _game_btn_text(self) -> str:
        if self.game_state:
            return f"Game Mode: ON  -  {self.game_state['name']} at High priority (click to restore)"
        return "Game Mode  -  raise the busiest program to High priority + boost"

    # --- memory tab -----------------------------------------------------

    def _build_memory_tab(self) -> None:
        p = self.pal
        t = self.tabs["memory"]
        head = tk.Frame(t, bg=p["bg"])
        head.pack(fill="x")
        tk.Label(head, text="Top programs by memory", font=("Segoe UI", 9, "bold"),
                 fg=p["text"], bg=p["bg"]).pack(side="left")

        def small(text, cmd):
            return self._mk_button(head, text, cmd, palette=self._btn_palette(),
                                   font=("Segoe UI", 8), padx=8)

        small("Trim idle", self._trim_only).pack(side="right")
        small("Refresh", self._refresh_memory).pack(side="right", padx=(0, 6))

        list_frame = tk.Frame(t, bg=p["card"], highlightthickness=1,
                              highlightbackground=p["card2"])
        list_frame.pack(fill="both", expand=True, pady=(6, 0))
        self.mem_rows: list[dict] = []
        for _i in range(10):
            row = tk.Frame(list_frame, bg=p["card"])
            row.pack(fill="x", padx=10, pady=2)
            name = tk.Label(row, text="", font=("Segoe UI", 9), fg=p["text"],
                            bg=p["card"], anchor="w", width=24)
            name.pack(side="left")
            bar = tk.Canvas(row, width=200, height=7, bg=p["card2"],
                            highlightthickness=0)
            bar.pack(side="left", padx=(6, 8))
            size = tk.Label(row, text="", font=("Consolas", 8), fg=p["muted"],
                            bg=p["card"], anchor="e", width=9)
            size.pack(side="right")
            self.mem_rows.append({"name": name, "bar": bar, "size": size})

    def _refresh_memory(self) -> None:
        # top_processes takes about a second; run it off the UI thread.
        if getattr(self, "_mem_busy", False):
            return
        self._mem_busy = True
        threading.Thread(target=self._mem_worker, daemon=True).start()

    def _mem_worker(self) -> None:
        try:
            rows = core.top_processes(10)
        except Exception:
            rows = []
        self.q.put(("mem_done", rows))

    def _on_mem_done(self, rows: list[dict]) -> None:
        self._mem_busy = False
        try:
            max_rss = max((r["rss"] for r in rows), default=1) or 1
            gen = self.gen
            for i, widgets in enumerate(self.mem_rows):
                widgets["bar"].delete("all")
                if i >= len(rows):
                    widgets["name"].config(text="")
                    widgets["size"].config(text="")
                    continue
                r = rows[i]
                widgets["name"].config(text=r["name"][:24])
                widgets["size"].config(text=core.format_bytes(r["rss"]))
                target = max(2, int(200 * r["rss"] / max_rss))
                self._grow_bar(widgets["bar"], target, color=self.pal["accent"],
                               delay=i * 0.018, gen=gen)
        except tk.TclError:
            pass

    def _trim_only(self) -> None:
        self._log_write("Trimming idle programs...")
        threading.Thread(target=self._trim_worker, daemon=True).start()

    def _trim_worker(self) -> None:
        try:
            trimmed, attempted, results = core.trim_working_sets()
            total = sum(b for _, b in results)
            self.q.put(("trim_done", f"trimmed {trimmed} of {attempted} programs "
                                     f"({core.format_bytes(total)} handed back)"))
        except Exception as exc:
            self.q.put(("trim_done", f"trim failed: {exc}"))

    # --- clean tab ------------------------------------------------------

    def _build_clean_tab(self) -> None:
        p = self.pal
        t = self.tabs["clean"]
        head = tk.Frame(t, bg=p["bg"])
        head.pack(fill="x")
        tk.Label(head, text="Disk cleanup", font=("Segoe UI", 9, "bold"),
                 fg=p["text"], bg=p["bg"]).pack(side="left")
        self.clean_btn = self._mk_button(head, "Clean selected", self._confirm_clean_disk,
                                         palette=self._btn_palette(True),
                                         font=("Segoe UI", 8, "bold"), padx=10,
                                         state="disabled")
        self.clean_btn.pack(side="right")
        self._mk_button(head, "Scan", self._start_clean_scan, palette=self._btn_palette(),
                        font=("Segoe UI", 8), padx=8).pack(side="right", padx=(0, 6))

        self.clean_note = tk.Label(t, text="Tick what to clean. Nothing is deleted until you confirm.",
                                   font=("Segoe UI", 8), fg=p["muted"], bg=p["bg"], anchor="w")
        self.clean_note.pack(fill="x", pady=(6, 4))

        list_frame = tk.Frame(t, bg=p["card"], highlightthickness=1,
                              highlightbackground=p["card2"])
        list_frame.pack(fill="both", expand=True)
        self.clean_rows = {}
        for cid in core.CATEGORY_ORDER:
            meta = core.CATEGORY_META[cid]
            row = tk.Frame(list_frame, bg=p["card"])
            row.pack(fill="x", padx=10, pady=3)
            var = tk.BooleanVar(value=meta["default"])
            cb = tk.Checkbutton(row, variable=var, bg=p["card"], activebackground=p["card"],
                                selectcolor=p["card2"], highlightthickness=0, bd=0,
                                command=self._update_clean_btn)
            if not meta["deletable"]:
                cb.config(state="disabled")
            cb.pack(side="left")
            name = tk.Label(row, text=meta["label"], font=("Segoe UI", 9),
                            fg=p["text"] if meta["deletable"] else p["muted"],
                            bg=p["card"], anchor="w", width=30)
            name.pack(side="left")
            size = tk.Label(row, text="--", font=("Consolas", 9), fg=p["muted"],
                            bg=p["card"], anchor="e", width=10)
            size.pack(side="right")
            note = tk.Label(row, text="", font=("Segoe UI", 7), fg=p["muted"],
                            bg=p["card"], anchor="w", width=14)
            note.pack(side="right", padx=(0, 4))
            self.clean_vars[cid] = var
            self.clean_rows[cid] = {"name": name, "size": size, "note": note, "row": row}

    def _start_clean_scan(self) -> None:
        if self._scanning or self._cleaning:
            return
        if self._active_tab != "clean" and not self.settings_open:
            return
        self._scanning = True
        self.clean_note.config(text="Scanning...")
        threading.Thread(target=self._clean_scan_worker, daemon=True).start()

    def _clean_scan_worker(self) -> None:
        try:
            self.q.put(("clean_scan_done", core.scan_disk_categories()))
        except Exception as exc:
            self.q.put(("clean_scan_error", str(exc)))

    def _on_clean_scan_done(self, rows: list[dict]) -> None:
        self._scanning = False
        self.clean_scan = rows
        total = 0
        for r in rows:
            w = self.clean_rows.get(r["id"])
            if not w:
                continue
            w["size"].config(text=core.format_bytes(r["bytes"]))
            w["note"].config(text=r["note"])
            if r["deletable"]:
                total += r["bytes"]
        self.clean_note.config(
            text=f"Selected junk: {core.format_bytes(total)}. Nothing is deleted until you confirm.")
        self._update_clean_btn()

    def _on_clean_scan_error(self, msg: str) -> None:
        self._scanning = False
        self.clean_note.config(text=f"Scan failed: {msg}")

    def _selected_clean(self) -> list[dict]:
        out = []
        for cid, var in self.clean_vars.items():
            meta = core.CATEGORY_META[cid]
            if meta["deletable"] and var.get():
                out.append(cid)
        return out

    def _update_clean_btn(self) -> None:
        ids = self._selected_clean()
        bytes_sel = sum(r["bytes"] for r in self.clean_scan if r["id"] in ids)
        if ids and bytes_sel > 0 and not self._cleaning and not self._scanning:
            self.clean_btn.config(state="normal")
        else:
            self.clean_btn.config(state="disabled")

    def _confirm_clean_disk(self) -> None:
        if self._cleaning or self._scanning:
            return
        ids = self._selected_clean()
        bytes_sel = sum(r["bytes"] for r in self.clean_scan if r["id"] in ids)
        if not ids or bytes_sel <= 0:
            return
        ok = self._ask("Clean selected",
                       f"Delete about {core.format_bytes(bytes_sel)} of selected junk?\n"
                       "Files in use are skipped. This cannot be undone.")
        if not ok:
            return
        self._cleaning = True
        self.clean_btn.config(state="disabled")
        self.clean_note.config(text="Cleaning...")
        threading.Thread(target=self._clean_disk_worker, args=(ids,), daemon=True).start()

    def _clean_disk_worker(self, ids: list[str]) -> None:
        def progress(msg: str) -> None:
            self.q.put(("clean_progress", msg))
        try:
            self.q.put(("clean_disk_done", core.clean_disk_categories(ids, progress=progress)))
        except Exception as exc:
            self.q.put(("clean_disk_error", str(exc)))

    def _on_clean_disk_done(self, results: list[dict]) -> None:
        self._cleaning = False
        deleted = sum(r["deleted"] for r in results)
        freed = sum(r["bytes"] for r in results)
        skipped = sum(r["skipped"] for r in results)
        notes = [r["note"] for r in results if r["note"]]
        msg = f"Removed {deleted} items, {core.format_bytes(freed)}"
        if skipped:
            msg += f", {skipped} skipped in use"
        if notes:
            msg += "  (" + "; ".join(sorted(set(notes))[:2]) + ")"
        self.clean_note.config(text=msg)
        self._log_write(f"disk clean: {msg}")
        # rescan to refresh sizes
        threading.Thread(target=self._clean_scan_worker, daemon=True).start()
        self._scanning = True

    def _on_clean_disk_error(self, msg: str) -> None:
        self._cleaning = False
        self.clean_note.config(text=f"Clean failed: {msg}")
        self._update_clean_btn()

    # --- startup tab ----------------------------------------------------

    def _build_startup_tab(self) -> None:
        p = self.pal
        t = self.tabs["startup"]
        head = tk.Frame(t, bg=p["bg"])
        head.pack(fill="x")
        tk.Label(head, text="Programs that start with Windows", font=("Segoe UI", 9, "bold"),
                 fg=p["text"], bg=p["bg"]).pack(side="left")
        self._mk_button(head, "Refresh", self._load_startup, palette=self._btn_palette(),
                        font=("Segoe UI", 8), padx=8).pack(side="right")
        self.startup_note = tk.Label(t, text="Turning an item off stops it launching at boot; "
                                             "it stays installed and you can turn it back on.",
                                     font=("Segoe UI", 8), fg=p["muted"], bg=p["bg"],
                                     anchor="w", justify="left")
        self.startup_note.pack(fill="x", pady=(6, 4))

        self.startup_list_canvas = tk.Canvas(t, bg=p["card"], highlightthickness=1,
                                             highlightbackground=p["card2"])
        self.startup_list_canvas.pack(fill="both", expand=True)
        self.startup_inner = tk.Frame(self.startup_list_canvas, bg=p["card"])
        self.startup_win = self.startup_list_canvas.create_window(
            (0, 0), window=self.startup_inner, anchor="nw")
        self.startup_inner.bind(
            "<Configure>",
            lambda e: self.startup_list_canvas.configure(
                scrollregion=self.startup_list_canvas.bbox("all")))
        self.startup_list_canvas.bind(
            "<Configure>",
            lambda e: self.startup_list_canvas.itemconfigure(self.startup_win, width=e.width))
        self.startup_list_canvas.bind("<MouseWheel>", self._startup_wheel)
        self.startup_inner.bind("<MouseWheel>", self._startup_wheel)

    def _startup_wheel(self, event) -> None:
        self.startup_list_canvas.yview_scroll(int(-event.delta / 120), "units")

    def _load_startup(self) -> None:
        if not hasattr(self, "startup_inner"):
            return
        try:
            self.startup_data = core.startup_entries()
        except Exception as exc:
            self.startup_note.config(text=f"Could not read startup list: {exc}")
            return
        for w in self.startup_inner.winfo_children():
            w.destroy()
        p = self.pal
        if not self.startup_data:
            tk.Label(self.startup_inner, text="Nothing starts with Windows.",
                     font=("Segoe UI", 9), fg=p["muted"], bg=p["card"]).pack(pady=10)
            return
        for entry in self.startup_data:
            row = tk.Frame(self.startup_inner, bg=p["card"])
            row.pack(fill="x", padx=10, pady=3)
            on = entry["enabled"]
            dot = tk.Label(row, text="\u25cf", font=("Segoe UI", 9),
                           fg=p["accent"] if on else p["muted"], bg=p["card"])
            dot.pack(side="left")
            name = tk.Label(row, text=entry["name"][:34], font=("Segoe UI", 9),
                            fg=p["text"], bg=p["card"], anchor="w", width=28)
            name.pack(side="left", padx=(6, 0))
            where = tk.Label(row, text=entry["where"], font=("Segoe UI", 7),
                             fg=p["muted"], bg=p["card"], anchor="w", width=11)
            where.pack(side="left")
            btn = self._mk_button(row, "Turn off" if on else "Turn on",
                                  lambda e=entry: self._toggle_startup(e),
                                  palette=self._btn_palette(),
                                  font=("Segoe UI", 8), padx=8)
            btn.pack(side="right")
            for w in (row, dot, name, where, btn):
                w.bind("<MouseWheel>", self._startup_wheel)

    def _toggle_startup(self, entry: dict) -> None:
        ok, msg = core.set_startup_enabled(entry, not entry["enabled"])
        if not ok:
            self.startup_note.config(
                text=f"Could not change {entry['name']}: {msg}", fg=self.pal["warn"])
            return
        self.startup_note.config(
            text=("Turned off " if entry["enabled"] else "Turned on ") + entry["name"],
            fg=self.pal["muted"])
        self._load_startup()

    # --- space tab ------------------------------------------------------

    def _build_space_tab(self) -> None:
        p = self.pal
        t = self.tabs["space"]
        head = tk.Frame(t, bg=p["bg"])
        head.pack(fill="x")
        tk.Label(head, text="Where your disk space went", font=("Segoe UI", 9, "bold"),
                 fg=p["text"], bg=p["bg"]).pack(side="left")
        self._mk_button(head, "Scan folders", self._start_space_scan,
                        palette=self._btn_palette(), font=("Segoe UI", 8, "bold"),
                        padx=10).pack(side="right")
        self.space_note = tk.Label(t, text="Click Scan folders. Typical folders are checked first.",
                                   font=("Segoe UI", 8), fg=p["muted"], bg=p["bg"], anchor="w")
        self.space_note.pack(fill="x", pady=(6, 4))

        self.space_frame = tk.Frame(t, bg=p["card"], highlightthickness=1,
                                    highlightbackground=p["card2"])
        self.space_frame.pack(fill="both", expand=True)

        junk_head = tk.Frame(t, bg=p["bg"])
        junk_head.pack(fill="x", pady=(8, 0))
        tk.Label(junk_head, text="Known junk apps", font=("Segoe UI", 9, "bold"),
                 fg=p["text"], bg=p["bg"]).pack(side="left")
        self.junk_frame = tk.Frame(t, bg=p["card"], highlightthickness=1,
                                   highlightbackground=p["card2"])
        self.junk_frame.pack(fill="x", pady=(4, 0))

    def _start_space_scan(self) -> None:
        if getattr(self, "_space_busy", False):
            return
        self._space_busy = True
        self.space_note.config(text="Scanning folders (a few seconds)...")
        threading.Thread(target=self._space_worker, daemon=True).start()

    def _space_worker(self) -> None:
        try:
            self.q.put(("space_done", core.big_folders()))
        except Exception as exc:
            self.q.put(("space_error", str(exc)))

    def _on_space_done(self, res: dict) -> None:
        self._space_busy = False
        p = self.pal
        rows = res["rows"]
        self.space_rows = rows
        for w in self.space_frame.winfo_children():
            w.destroy()
        if not rows:
            tk.Label(self.space_frame, text="Nothing found.", font=("Segoe UI", 9),
                     fg=p["muted"], bg=p["card"]).pack(pady=8)
            return
        max_b = max((r["bytes"] for r in rows), default=1) or 1
        gen = self.gen
        for i, r in enumerate(rows):
            line = tk.Frame(self.space_frame, bg=p["card"])
            line.pack(fill="x", padx=10, pady=2)
            name = tk.Label(line, text=r["name"][:26], font=("Segoe UI", 9),
                            fg=p["text"], bg=p["card"], anchor="w", width=26)
            name.pack(side="left")
            bar = tk.Canvas(line, width=210, height=7, bg=p["card2"],
                            highlightthickness=0)
            bar.pack(side="left", padx=(4, 8))
            target = max(2, int(210 * r["bytes"] / max_b))
            self._grow_bar(bar, target, self.pal["accent"], delay=i * 0.018, gen=gen)
            txt = core.format_bytes(r["bytes"]) + ("" if r["complete"] else "+")
            tk.Label(line, text=txt, font=("Consolas", 8), fg=p["muted"],
                     bg=p["card"], anchor="e", width=10).pack(side="right")
        note = "Click Scan folders. Typical folders are checked first."
        if not res.get("complete", True):
            note = "Some folders hit the time limit; sizes marked + are lower bounds."
        self.space_note.config(text=note)

    def _on_space_error(self, msg: str) -> None:
        self._space_busy = False
        self.space_note.config(text=f"Scan failed: {msg}")

    def _load_junk(self) -> None:
        p = self.pal
        for w in self.junk_frame.winfo_children():
            w.destroy()
        try:
            self.junk_apps = core.list_junk_apps()
        except Exception:
            self.junk_apps = []
        if not self.junk_apps:
            tk.Label(self.junk_frame, text="No known junk apps installed.",
                     font=("Segoe UI", 9), fg=p["muted"], bg=p["card"]).pack(
                anchor="w", padx=10, pady=8)
            return
        for app in self.junk_apps[:5]:
            row = tk.Frame(self.junk_frame, bg=p["card"])
            row.pack(fill="x", padx=10, pady=2)
            tk.Label(row, text=app["name"][:40], font=("Segoe UI", 9), fg=p["text"],
                     bg=p["card"], anchor="w").pack(side="left")
            self._mk_button(row, "Uninstall", lambda a=app: self._uninstall(a),
                            palette=self._btn_palette(), font=("Segoe UI", 8),
                            padx=8).pack(side="right")
        if len(self.junk_apps) > 5:
            tk.Label(self.junk_frame, text=f"+ {len(self.junk_apps) - 5} more",
                     font=("Segoe UI", 8), fg=p["muted"], bg=p["card"]).pack(anchor="w", padx=10)

    def _uninstall(self, app: dict) -> None:
        ok = self._ask("Uninstall",
                       f"Open the uninstaller for {app['name']}?\n"
                       "Its own uninstall window will appear; follow it to finish.")
        if not ok:
            return
        success, msg = core.uninstall_app(app)
        self.space_note.config(text=f"{app['name']}: {msg}" if success
                               else f"Could not uninstall {app['name']}: {msg}",
                               fg=self.pal["muted"] if success else self.pal["warn"])

    # --- settings overlay -----------------------------------------------

    def _build_settings_overlay(self) -> None:
        p = self.pal
        self.settings_overlay = tk.Frame(self.root, bg=p["bg"])
        card = tk.Frame(self.settings_overlay, bg=p["card"], highlightthickness=1,
                        highlightbackground=p["card2"])
        self._settings_card = card
        card.pack(fill="both", expand=True, padx=22, pady=(56, 22))

        top = tk.Frame(card, bg=p["card"])
        top.pack(fill="x", padx=18, pady=(16, 4))
        tk.Label(top, text="Settings", font=("Segoe UI", 14, "bold"), fg=p["text"],
                 bg=p["card"]).pack(side="left")
        done = tk.Label(top, text="Done \u2715", font=("Segoe UI", 9), fg=p["accent"],
                        bg=p["card"], cursor="hand2")
        done.pack(side="right")
        done.bind("<Button-1>", lambda e: self._close_settings())
        self._hover_label(done, p["accent"], p["accent_hi"])
        self.settings_overlay.bind("<Button-1>", lambda e: self._close_settings())

        # themes
        tk.Label(card, text="Theme", font=("Segoe UI", 9, "bold"), fg=p["muted"],
                 bg=p["card"], anchor="w").pack(fill="x", padx=18, pady=(10, 4))
        trow = tk.Frame(card, bg=p["card"])
        trow.pack(fill="x", padx=18)
        for key in THEME_ORDER:
            th = THEMES[key]
            selected = self.settings["theme"] == key
            b = self._mk_button(trow, ("●  " if selected else "○  ") + th["label"],
                                lambda k=key: self._apply_theme(k),
                                palette=self._btn_palette(theme=th),
                                font=("Segoe UI", 9, "bold" if selected else "normal"),
                                padx=12, pady=6)
            b.pack(side="left", padx=(0, 8))

        # toggles
        def mkcheck(text, var, cmd=None):
            cb = tk.Checkbutton(card, text=text, variable=var, font=("Segoe UI", 10),
                                fg=p["text"], bg=p["card"], activebackground=p["card"],
                                activeforeground=p["text"], selectcolor=p["card2"],
                                highlightthickness=0, bd=0, anchor="w", command=cmd)
            cb.pack(fill="x", padx=16, pady=3)
            return cb

        self.sound_var = tk.BooleanVar(value=self.settings["sound"])
        mkcheck("Takeoff sound", self.sound_var, self._on_sound_setting)
        self.tray_var = tk.BooleanVar(value=self.settings["tray_minimize"])
        mkcheck("Close button hides to tray (stays running in background)", self.tray_var,
                self._on_tray_setting)
        self.autostart_var = tk.BooleanVar(value=core.is_autostart())
        mkcheck("Start RAM Rocket with Windows (in the tray)", self.autostart_var,
                self._on_autostart_setting)

        arow = tk.Frame(card, bg=p["card"])
        arow.pack(fill="x", padx=18, pady=(8, 3))
        self.auto_on_var = tk.BooleanVar(value=self.settings.get("auto_minutes", 0) > 0)
        tk.Checkbutton(arow, text="Auto-boost every", variable=self.auto_on_var,
                       font=("Segoe UI", 10), fg=p["text"], bg=p["card"],
                       activebackground=p["card"], activeforeground=p["text"],
                       selectcolor=p["card2"], highlightthickness=0, bd=0,
                       command=self._on_auto_setting).pack(side="left")
        mins = self.settings.get("auto_minutes", 0) or 30
        self.auto_min_var = tk.IntVar(value=max(5, min(240, mins)))
        spin = tk.Spinbox(arow, from_=5, to=240, increment=5, width=4,
                          textvariable=self.auto_min_var, font=("Segoe UI", 10),
                          bg=p["card2"], fg=p["text"], insertbackground=p["text"],
                          highlightthickness=0, buttonbackground=p["card2"],
                          command=self._on_auto_setting)
        spin.pack(side="left", padx=6)
        spin.bind("<FocusOut>", lambda e: self._on_auto_setting())
        tk.Label(arow, text="minutes", font=("Segoe UI", 10), fg=p["muted"],
                 bg=p["card"]).pack(side="left")

        self.settings_note = tk.Label(card, text="", font=("Segoe UI", 8), fg=p["muted"],
                                      bg=p["card"], anchor="w", justify="left")
        self.settings_note.pack(fill="x", padx=18, pady=(12, 0))

    def _open_settings(self) -> None:
        self.settings_open = True
        self.settings_overlay.place(x=0, y=0, relwidth=1, relheight=1)
        self.settings_overlay.lift()
        card = self._settings_card
        if card is not None and card.winfo_exists():
            gen = self.gen
            t0 = time.perf_counter()
            dur = 0.16
            top_from, top_to = 40, 56

            def step() -> None:
                if not self.running or gen != self.gen or not self.settings_open:
                    return
                try:
                    if not card.winfo_exists():
                        return
                    frac = min(1.0, (time.perf_counter() - t0) / dur)
                    e = 1.0 - (1.0 - frac) ** 3
                    card.pack_configure(pady=(int(top_from + (top_to - top_from) * e), 22))
                except tk.TclError:
                    return
                if frac < 1.0:
                    self.root.after(16, step)

            step()

    def _close_settings(self) -> None:
        self.settings_open = False
        self.settings_overlay.place_forget()

    def _apply_theme(self, key: str) -> None:
        if key not in THEMES or key == self.settings["theme"]:
            return
        if self.busy or self.bg_busy or self._cleaning or self._scanning:
            self.settings_note.config(text="Wait until the current run finishes to change theme.")
            return
        self.settings["theme"] = key
        self._save_settings()
        self.pal = THEMES[key]
        self.gen += 1
        for w in self.root.winfo_children():
            w.destroy()
        self.settings_open = False
        self.startup_data = []
        self.clean_scan = []
        self._build_all()
        self._open_settings()
        if self.tray is not None:
            try:
                self.tray.icon = _tray_image(self.pal["accent"])
            except Exception:
                pass

    def _on_sound_setting(self) -> None:
        self.settings["sound"] = bool(self.sound_var.get())
        self._save_settings()

    def _on_tray_setting(self) -> None:
        self.settings["tray_minimize"] = bool(self.tray_var.get())
        self._save_settings()
        if self.settings["tray_minimize"] and self.tray is None:
            self.settings_note.config(text="Tray icon unavailable; the close button will still quit.")

    def _on_autostart_setting(self) -> None:
        want = bool(self.autostart_var.get())
        ok = core.set_autostart(want)
        if not ok:
            self.autostart_var.set(core.is_autostart())
            self.settings_note.config(text="Could not update the Windows startup list.")
            return
        self.settings_note.config(
            text="RAM Rocket will start in the tray with Windows." if want
            else "RAM Rocket will not start with Windows.")

    def _on_auto_setting(self) -> None:
        try:
            mins = max(5, min(240, int(self.auto_min_var.get())))
        except Exception:
            mins = 30
            self.auto_min_var.set(mins)
        self.settings["auto_minutes"] = mins if self.auto_on_var.get() else 0
        self.settings["auto_minutes_value"] = mins
        self._save_settings()
        self._arm_auto()
        if self.settings["auto_minutes"]:
            self.settings_note.config(text=f"Auto-boost scheduled every {mins} minutes.")
        else:
            self.settings_note.config(text="Auto-boost off.")

    def _arm_auto(self) -> None:
        try:
            if self._auto_job is not None:
                self.root.after_cancel(self._auto_job)
        except Exception:
            pass
        self._auto_job = None
        mins = int(self.settings.get("auto_minutes", 0) or 0)
        if mins > 0:
            self._auto_job = self.root.after(
                mins * 60 * 1000, self._auto_fire)

    def _auto_fire(self) -> None:
        self._auto_job = None
        if int(self.settings.get("auto_minutes", 0) or 0) <= 0:
            return
        visible = self.root.state() != "withdrawn" and self.root.winfo_viewable()
        if visible and not self.busy:
            self._begin_flight("boost")
        elif visible:
            pass
        else:
            self._background_boost("boost")
        self._arm_auto()

    # --- tray -----------------------------------------------------------

    def _setup_tray(self) -> None:
        try:
            import pystray
        except Exception:
            self.tray = None
            return
        try:
            image = _tray_image(self.pal["accent"])

            def act_show(icon, item):
                self.q.put(("tray_show", None))

            def act_boost(icon, item):
                self.q.put(("tray_boost", "boost"))

            def act_deep(icon, item):
                self.q.put(("tray_deep", "deep"))

            def act_quit(icon, item):
                self.q.put(("tray_quit", None))

            menu = pystray.Menu(
                pystray.MenuItem("Show RAM Rocket", act_show, default=True),
                pystray.MenuItem("Boost now", act_boost),
                pystray.MenuItem("Deep clean", act_deep),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quit", act_quit),
            )
            self.tray = pystray.Icon("RAMRocket", image, "RAM Rocket", menu)
            self.tray.run_detached()
        except Exception:
            self.tray = None

    def _notify(self, msg: str) -> None:
        if self.tray is not None:
            try:
                self.tray.notify(msg, "RAM Rocket")
            except Exception:
                pass

    def _show_window(self) -> None:
        try:
            self.root.deiconify()
            self.root.attributes("-topmost", True)
            self.root.lift()
            self.root.focus_force()
        except Exception:
            pass

    def _on_close(self) -> None:
        if self.tray is not None and self.settings.get("tray_minimize", True):
            try:
                self.root.withdraw()
                return
            except Exception:
                pass
        self._quit()

    def _quit(self) -> None:
        self.running = False
        try:
            for aid in str(self.root.tk.eval("after info")).split():
                try:
                    self.root.after_cancel(aid)
                except Exception:
                    pass
        except Exception:
            pass
        try:
            if self.tray is not None:
                self.tray.stop()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def _background_boost(self, kind: str) -> None:
        if self.bg_busy or self.busy:
            return
        self.bg_busy = True

        def work():
            try:
                res = core.deep_clean() if kind == "deep" else core.boost()
                self.q.put(("bg_done", res))
            except Exception as exc:
                self.q.put(("bg_error", str(exc)))

        threading.Thread(target=work, daemon=True).start()

    def _on_bg_done(self, res: dict) -> None:
        self.bg_busy = False
        msg = f"Freed {core.format_bytes(res.get('freed', 0))} - {(res.get('after') or {}).get('percent', 0):.0f}% used now"
        self._notify(msg)
        self._log_write(f"background boost: {msg}")

    def _on_bg_error(self, msg: str) -> None:
        self.bg_busy = False
        self._notify(f"Boost failed: {msg}")

    # --- game mode ------------------------------------------------------

    def _toggle_game_mode(self) -> None:
        if self.game_state:
            state = self.game_state
            old, ok = core.set_process_priority(state["pid"], high=False)
            if ok:
                self._log_write(f"game mode off: {state['name']} back to Normal priority")
            else:
                self._log_write(f"game mode: could not restore {state['name']}")
            self.game_state = None
            self.game_btn.config(text=self._game_btn_text())
            self.game_btn.set_palette(*self._btn_palette(False),
                                      disabled_bg=self.pal["card2"],
                                      disabled_fg=self.pal["muted"])
            return
        if self.busy:
            return
        self._log_write("game mode: finding the busiest program...")
        threading.Thread(target=self._game_worker, daemon=True).start()

    def _game_worker(self) -> None:
        try:
            busiest = core.heaviest_cpu_process()
            if not busiest:
                self.q.put(("game_done", None))
                return
            old, ok = core.set_process_priority(busiest["pid"], high=True)
            self.q.put(("game_done", {"pid": busiest["pid"], "name": busiest["name"],
                                      "old": old, "ok": ok}))
        except Exception:
            self.q.put(("game_done", None))

    def _on_game_done(self, res: dict | None) -> None:
        if not res or not res.get("ok"):
            self._log_write("game mode: no busy program found to raise (open a game first)")
            return
        self.game_state = {"pid": res["pid"], "name": res["name"], "old": res["old"]}
        self.game_btn.config(text=self._game_btn_text())
        self.game_btn.set_palette(*self._btn_palette(True),
                                  disabled_bg=self.pal["card2"],
                                  disabled_fg=self.pal["muted"])
        self._log_write(f"game mode: {res['name']} raised to High priority")
        if not self.busy:
            self._begin_flight("boost")

    # --- flight orchestration ------------------------------------------

    def _begin_flight(self, kind: str) -> None:
        if self.busy:
            return
        self.busy = True
        self.boost_done = False
        self.result = None
        self.error = None
        self.flight_kind = kind
        self.progress_text = ""
        self.smoke = []
        self.bay.delete("smoke")
        self.bay.delete("flame")
        self.bay.delete("rocket")
        self.bay.delete("resulttext")
        self.base_y = START_BASE_Y
        self.prev_base_y = START_BASE_Y
        self.vy = 0.0
        self._draw_rocket()
        self.phase = "ignite"
        self.start_t = time.perf_counter()
        self.last_t = self.start_t
        self.status_lbl.config(
            text="Deep clean..." if kind == "deep" else "Boost...", fg=self.pal["accent"])
        self.boost_btn.config(state="disabled")
        self.deep_btn.config(state="disabled")
        if self.settings.get("sound", True):
            _play_whoosh()
        if self._active_tab != "rocket":
            self._show_tab("rocket")
        threading.Thread(target=self._boost_worker, args=(kind,), daemon=True).start()

    def _boost_worker(self, kind: str) -> None:
        def progress(msg: str) -> None:
            self.q.put(("progress", msg))
        try:
            res = core.deep_clean(progress=progress) if kind == "deep" \
                else core.boost(progress=progress)
            self.q.put(("done", res))
        except Exception as exc:
            self.q.put(("error", str(exc)))

    def _poll_queue(self) -> None:
        try:
            while True:
                kind, payload = self.q.get_nowait()
                self._handle_event(kind, payload)
        except queue.Empty:
            pass
        if self.running:
            self.root.after(POLL_MS, self._poll_queue)

    def _handle_event(self, kind: str, payload) -> None:
        if kind == "progress":
            self.progress_text = str(payload).rstrip(".")
            if hasattr(self, "status_lbl"):
                self.status_lbl.config(text=self.progress_text, fg=self.pal["accent"])
            if hasattr(self, "status_id"):
                self.bay.itemconfig(self.status_id, text=self.progress_text[:46])
        elif kind == "done":
            self.result = payload
            self.boost_done = True
        elif kind == "error":
            self.error = payload
            self.boost_done = True
        elif kind == "trim_done":
            self._log_write(payload)
            if hasattr(self, "status_lbl"):
                self.status_lbl.config(text=payload, fg=self.pal["accent"])
            self._refresh_memory()
        elif kind == "mem_done":
            self._on_mem_done(payload)
        elif kind == "clean_scan_done":
            self._on_clean_scan_done(payload)
        elif kind == "clean_scan_error":
            self._on_clean_scan_error(payload)
        elif kind == "clean_progress":
            if hasattr(self, "clean_note"):
                self.clean_note.config(text=str(payload))
        elif kind == "clean_disk_done":
            self._on_clean_disk_done(payload)
        elif kind == "clean_disk_error":
            self._on_clean_disk_error(payload)
        elif kind == "space_done":
            self._on_space_done(payload)
        elif kind == "space_error":
            self._on_space_error(payload)
        elif kind == "game_done":
            self._on_game_done(payload)
        elif kind == "bg_done":
            self._on_bg_done(payload)
        elif kind == "bg_error":
            self._on_bg_error(payload)
        elif kind == "tray_show":
            self._show_window()
        elif kind == "tray_boost":
            self._show_window()
            if not self.busy:
                self._begin_flight("boost")
        elif kind == "tray_deep":
            self._show_window()
            if not self.busy:
                self._begin_flight("deep")
        elif kind == "tray_quit":
            self._quit()

    # --- animation loop -------------------------------------------------

    def _tick(self, gen: int) -> None:
        if not self.running or gen != self.gen:
            return
        now = time.perf_counter()
        dt = min(0.05, now - self.last_t)
        self.last_t = now

        if self.phase == "ignite":
            if now - self.start_t >= 0.45:
                self.phase = "lift"
                self.vy = 40.0
                self.bay.itemconfig(
                    self.status_id,
                    text=("Deep cleaning..." if self.flight_kind == "deep"
                          else "Releasing memory..."))

        elif self.phase == "lift":
            self.vy += 520.0 * dt
            self.base_y -= self.vy * dt
            self._spawn_smoke(dt, heavy=True)
            if self.base_y <= PEEK_BASE_Y:
                self.base_y = PEEK_BASE_Y
                if self.boost_done:
                    self._begin_exit()
                else:
                    self.phase = "hover"
                    self.bay.itemconfig(self.status_id, text="Finishing up...")

        elif self.phase == "hover":
            self.base_y = PEEK_BASE_Y + math.sin(now * 9.0) * 3.0
            self._spawn_smoke(dt, heavy=False)
            if self.boost_done:
                self._begin_exit()

        elif self.phase == "exit":
            self.vy += 1800.0 * dt
            self.base_y -= self.vy * dt
            self._spawn_smoke(dt, heavy=True)
            if self.base_y < -180:
                self._begin_result()

        elif self.phase == "result":
            self._spawn_smoke(dt, heavy=False)
            self._animate_result(now)

        self._update_rocket()
        self._update_stars(dt)
        self._update_smoke(dt)
        self.root.after(FPS_MS, lambda: self._tick(gen))

    def _begin_exit(self) -> None:
        self.phase = "exit"
        self.vy = max(self.vy, 520.0)
        self.bay.itemconfig(self.status_id, text="")

    def _begin_result(self) -> None:
        self.phase = "result"
        self.bay.delete("rocket")
        self.bay.delete("flame")
        self.bay.delete("resulttext")
        c = self.bay
        p = self.pal
        self._res_freed_id = None
        self._res_t0 = time.perf_counter()
        if self.error:
            c.create_text(self.cx, 92, text="Failed", font=("Segoe UI", 20, "bold"),
                          fill=p["warn"], tags="resulttext")
            c.create_text(self.cx, 122, text=str(self.error)[:56], font=("Segoe UI", 9),
                          fill=p["muted"], width=BAY_W - 80, justify="center",
                          tags="resulttext")
        else:
            res = self.result or {}
            self._res_freed = int(res.get("freed", 0) or 0)
            self._res_freed_id = c.create_text(
                self.cx, 88, text="Freed 0 B", font=("Segoe UI", 24, "bold"),
                fill=p["accent"], tags="resulttext")
            after = res.get("after") or res.get("before") or {}
            pct = after.get("percent", 0.0)
            total = after.get("total", 0)
            sub = f"{pct:.0f}% used  |  {core.format_bytes(total)} total"
            if res.get("kind") == "deep" and res.get("temp"):
                sub += f"  |  temp {core.format_bytes(res['temp']['deleted_bytes'])}"
            c.create_text(self.cx, 124, text=sub, font=("Segoe UI", 9),
                          fill=p["muted"], tags="resulttext")
            if not res.get("standby_ok", False):
                c.create_text(self.cx, 146, text="(run as admin for cache flush)",
                              font=("Segoe UI", 8), fill=p["muted"], tags="resulttext")
        self.busy = False
        self.boost_btn.config(state="normal")
        self.deep_btn.config(state="normal")
        self.status_lbl.config(text="Idle", fg=self.pal["muted"])
        if self.result:
            self._log_write("\n".join(self.result.get("log", [])))
            self._log_write("")

    def _animate_result(self, now: float) -> None:
        if not self._res_freed_id:
            return
        frac = min(1.0, (now - self._res_t0) / 0.5)
        eased = 1.0 - (1.0 - frac) ** 4
        val = int(self._res_freed * eased)
        try:
            self.bay.itemconfig(self._res_freed_id,
                                text=f"Freed {core.format_bytes(val)}")
        except tk.TclError:
            pass

    # --- particles + drawing -------------------------------------------

    def _spawn_smoke(self, dt: float, heavy: bool) -> None:
        if self.phase not in ("lift", "hover", "exit", "result"):
            return
        rate = 70.0 if heavy else 18.0
        self.smoke_accum += rate * dt
        while self.smoke_accum >= 1.0:
            self.smoke_accum -= 1.0
            self.smoke.append({
                "x": self.cx + random.uniform(-7, 7),
                "y": self.base_y + random.uniform(0, 6),
                "vx": random.uniform(-24, 24),
                "vy": random.uniform(10, 46),
                "r": random.uniform(3, 7),
                "age": 0.0,
                "life": random.uniform(0.7, 1.4),
            })
        if len(self.smoke) > 200:
            self.smoke = self.smoke[-200:]

    def _update_smoke(self, dt: float) -> None:
        self.bay.delete("smoke")
        alive = []
        for p in self.smoke:
            p["age"] += dt
            if p["age"] >= p["life"]:
                continue
            p["x"] += p["vx"] * dt
            p["y"] += p["vy"] * dt
            p["vy"] *= (1.0 - 0.6 * dt)
            r = p["r"] + p["age"] * 28.0
            frac = p["age"] / p["life"]
            color = _lerp_color("#b9c4d0", self.pal["bg"], frac)
            self.bay.create_oval(p["x"] - r, p["y"] - r,
                                 p["x"] + r, p["y"] + r,
                                 fill=color, outline="", tags="smoke")
            alive.append(p)
        self.smoke = alive
        self.bay.tag_lower("smoke")

    def _update_stars(self, dt: float) -> None:
        self.bay.delete("stars")
        fast = 1.0 + min(10.0, self.vy / 140.0) if self.phase in ("lift", "exit") else 1.0
        for s in self.stars:
            s[1] += s[2] * fast * 60.0 * dt
            if s[1] > BAY_H + s[3] * 8:
                s[0] = random.uniform(0, BAY_W)
                s[1] = -random.uniform(0, 30)
                s[3] = random.uniform(1.0, 2.2)
            shade = int(90 + min(100, (fast - 1.0) * 20))
            color = "#%02x%02x%02x" % (shade, shade, min(255, shade + 20))
            self.bay.create_line(s[0], s[1], s[0], s[1] + s[3] * fast,
                                 fill=color, width=1.5, tags="stars")
        self.bay.tag_lower("stars")

    def _update_rocket(self) -> None:
        if self.phase not in ("lift", "hover", "exit"):
            self.bay.delete("flame")
            return
        dy = self.base_y - self.prev_base_y
        self.prev_base_y = self.base_y
        self.bay.move("rocket", 0, dy)
        self.bay.delete("flame")
        cx, by, k = self.cx, self.base_y, K
        f1 = random.uniform(0, 14)
        f2 = random.uniform(0, 20)
        self.bay.create_polygon(
            cx - 13 * k, by, cx + 13 * k, by,
            cx + 6 * k, by + (28 + f1) * k, cx, by + (52 + f2) * k,
            cx - 6 * k, by + (28 + f1) * k, fill="#ff7a1f", outline="", tags="flame")
        self.bay.create_polygon(
            cx - 9 * k, by, cx + 9 * k, by,
            cx + 4 * k, by + (18 + f1 * 0.6) * k, cx, by + (38 + f2 * 0.7) * k,
            cx - 4 * k, by + (18 + f1 * 0.6) * k, fill="#ffc13b", outline="",
            tags="flame")
        self.bay.create_polygon(
            cx - 5 * k, by, cx + 5 * k, by, cx, by + (20 + f1 * 0.4) * k,
            fill="#fff2b0", outline="", tags="flame")
        self.bay.tag_lower("flame", "rocket")

    # --- misc -----------------------------------------------------------

    def _ask(self, title: str, text: str) -> bool:
        try:
            self.root.attributes("-topmost", False)
        except Exception:
            pass
        try:
            return bool(messagebox.askokcancel(
                "RAM Rocket - " + title, text, parent=self.root))
        finally:
            try:
                self.root.attributes("-topmost", True)
            except Exception:
                pass

    def _log_clear(self) -> None:
        self._set_text(self.log_txt, "")

    def _set_text(self, widget: tk.Text, text: str) -> None:
        widget.config(state="normal")
        widget.delete("1.0", "end")
        widget.insert("end", text)
        widget.config(state="disabled")

    def _log_write(self, text: str) -> None:
        if not hasattr(self, "log_txt"):
            return
        try:
            self.log_txt.config(state="normal")
            stamp = time.strftime("%H:%M:%S")
            self.log_txt.insert("end", f"[{stamp}] {text}\n")
            self.log_txt.see("end")
            self.log_txt.config(state="disabled")
        except tk.TclError:
            pass

    def _relaunch_admin(self) -> None:
        if core.is_admin():
            return
        try:
            ctypes.windll.shell32.ShellExecuteW(
                None, "runas", sys.executable, f'"{sys.argv[0]}"', None, 1)
            self._quit()
        except Exception as exc:
            self._log_write(f"Could not relaunch: {exc}")


def psutil_cpu_prime() -> None:
    import psutil
    psutil.cpu_percent(None)


def psutil_cpu() -> float:
    import psutil
    return psutil.cpu_percent(None)


def main() -> None:
    root = tk.Tk()
    RocketApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
