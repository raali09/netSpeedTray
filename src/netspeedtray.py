from __future__ import annotations

import ctypes
import json
import logging
import math
import os
import queue
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import simpledialog
import traceback
import urllib.error
import urllib.request
import webbrowser
from datetime import date
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from contextlib import contextmanager

try:
    import psutil
except ImportError:
    _MSG = "psutil is required.\n\nInstall it with:\n    pip install psutil"
    try:
        # 0x10 == MB_ICONERROR. The named constant is defined later in the
        # module, so the literal is used here (this runs at import time).
        ctypes.windll.user32.MessageBoxW(0, _MSG, "NetSpeedTray", 0x10)
    except Exception:
        print(_MSG, file=sys.stderr)
    raise SystemExit(1)

try:
    import winreg
except ImportError:
    winreg = None

APP_NAME = "NetSpeedTray"
DEVELOPER_LINE = "Design and Developer: Ali Rahmani  (github.com/raali09)"
CONTACT_EMAIL = "rahmaniali09@gmail.com"
GITHUB_REPO = "raali09/NetSpeedTray"
GITHUB_LATEST_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"


def _read_version() -> str:
    """Read the application version from the VERSION file next to the source.

    Falls back to a sane default if the file is missing (e.g. running from a
    stripped checkout) so the app never fails to start over a version string.
    """
    candidates: List[str] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            candidates.append(os.path.join(meipass, "VERSION"))
        candidates.append(os.path.join(os.path.dirname(sys.executable), "VERSION"))
    script_dir = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.normpath(os.path.join(script_dir, "..", "VERSION")))
    candidates.append(os.path.join(script_dir, "VERSION"))
    for path in candidates:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                ver = fh.read().strip()
            if ver:
                return ver
        except OSError:
            continue
    # v2.18.2: the hard-coded fallback used to say "2.7.0" — a version from
    # mid-2024. If the VERSION file ever went missing, the running app and the
    # updater would both report (and compare against) a half-year-old release.
    # The fallback now tracks the last shipped version instead.
    return "2.18.3"


APP_VERSION = _read_version()

IS_WINDOWS = sys.platform == "win32"
REFRESH_MS = 1000
TOOLTIP_DELAY_MS = 320
PROCESS_SCAN_INTERVAL = 5.0
ADAPTER_REFRESH_INTERVAL = 30.0
TOOLTIP_REFRESH_INTERVAL = 2.0
SYSTEM_REFRESH_MS = 3000
TOTALS_SAVE_INTERVAL = 30.0
UI_QUEUE_POLL_MS = 100
EDGE_MARGIN = 10
SNAP_DISTANCE = 24
UPDATE_CHECK_DELAY_MS = 1800
CONFIG_SAVE_DEBOUNCE_MS = 700
PING_INTERVAL = 8.0
TASKBAR_PROBE_INTERVAL = 1.0
ZORDER_INTERVAL = 0.25
TASKBAR_CACHE_TTL = 2.0
# Adaptive z-order: run fast while the widget keeps losing z-order (e.g. right
# after a primary-display swap or while dragging), then throttle back to idle.
ZORDER_INTERVAL_ACTIVE = 0.15
ZORDER_INTERVAL_IDLE = 0.75
ZORDER_IDLE_GRACE = 5.0
# v2.17.0: position enforcement deadband (px). Tk's ``geometry()`` ->
# ``winfo_y()`` round-trip can be off by a pixel on scaled (125%/150%)
# monitors; comparing positions exactly made every tick re-issue the same
# move, and together with the dock enforcer produced the locked-card bounce.
POSITION_DEADBAND = 2

BG_CARD = "#101820"
BG_SPEED_ROW = "#1B2733"
BORDER_COLOR = "#344354"
BORDER_SOFT = "#2A3745"
FG_DOWN = "#55C7F3"
FG_UP = "#F3AA55"
FG_CPU = "#B9C4D0"
FG_RAM = "#B9C4D0"
FG_LABEL = "#8290A0"
FG_TEXT = "#EAF0F6"
FG_ALERT = "#F27585"
FG_LOCK_FLASH = "#F0B45A"
FG_DIM = "#AAB5C1"
FG_CHECK = "#55C7F3"
# v2.18.2: these two palette entries previously existed only inside the
# THEMES dicts and reached module scope through apply_theme()'s globals()
# injection — static checkers (pyflakes) flagged every use site as an
# undefined name. Declared here like the rest of the palette; apply_theme()
# still rebinds them per theme.
BG_HOVER = "#243343"
SHADOW_COLOR = "#071019"
# High-Contrast card text: the HC surface is light (#F0F0F0), so the dark
# theme's light readings would be unreadable on it (1.05-1.55:1 contrast).
HC_TEXT = "#000000"
HC_DIM = "#1F1F1F"
HC_ALERT = "#B00020"

# --- Glass card surface (v2.17.0) --------------------------------------------
# The card is painted as a vertical 3-stop gradient (sheen -> top -> bottom)
# clipped to the rounded shape with 1px scanlines: a modern frosted-glass look
# that keeps the exact same card geometry (no size change, only paint).
GLASS_SHEEN = "#2A3A49"
GLASS_TOP = "#18242F"
GLASS_BOTTOM = "#0B1219"

BG_TRANSPARENT_KEY = "#0A0B0C"
FG_TRANSPARENT_KEY = "#0D0E0F"
TEXT_SHADOW_OFFSET = 1

# --- Themes (v2.14.0) --------------------------------------------------------
# The palette is a set of module-level globals, rebound by apply_theme(), so
# every helper (tooltip, menus, card painter) picks up the active colors at
# call time. "classic" is the exact 2.13 look; "midnight" is the new modern
# default: a deeper glass navy with brighter cyan/amber readings and explicit
# green/red connection colors.
FG_OK = "#57C785"    # status dot: link + probes healthy
FG_OFF = "#F27585"  # status dot: internet considered offline

THEMES: Dict[str, Dict[str, str]] = {
    "classic": {
        "BG_CARD": "#101820",
        "BG_SPEED_ROW": "#1B2733",
        "BORDER_COLOR": "#344354",
        "BORDER_SOFT": "#2A3745",
        "FG_DOWN": "#55C7F3",
        "FG_UP": "#F3AA55",
        "FG_CPU": "#B9C4D0",
        "FG_RAM": "#B9C4D0",
        "FG_LABEL": "#8290A0",
        "FG_TEXT": "#EAF0F6",
        "FG_ALERT": "#F27585",
        "FG_LOCK_FLASH": "#F0B45A",
        "FG_DIM": "#AAB5C1",
        "FG_CHECK": "#55C7F3",
        "BG_HOVER": "#243343",
        "SHADOW_COLOR": "#071019",
        "FG_OK": "#57C785",
        "FG_OFF": "#F27585",
        "GLASS_SHEEN": "#2A3A49",
        "GLASS_TOP": "#18242F",
        "GLASS_BOTTOM": "#0B1219",
    },
    "midnight": {
        "BG_CARD": "#0F1826",
        "BG_SPEED_ROW": "#1A2739",
        "BORDER_COLOR": "#35506B",
        "BORDER_SOFT": "#273850",
        "FG_DOWN": "#4FD2FF",
        "FG_UP": "#FFB454",
        "FG_CPU": "#C5D1E0",
        "FG_RAM": "#C5D1E0",
        "FG_LABEL": "#7E8CA0",
        "FG_TEXT": "#F2F6FB",
        "FG_ALERT": "#FF5C73",
        "FG_LOCK_FLASH": "#F0B45A",
        "FG_DIM": "#B4C0CD",
        "FG_CHECK": "#4FD2FF",
        "BG_HOVER": "#24384F",
        "SHADOW_COLOR": "#050B12",
        "FG_OK": "#3DDC97",
        "FG_OFF": "#FF5C6C",
        "GLASS_SHEEN": "#3A5473",
        "GLASS_TOP": "#1B2B42",
        "GLASS_BOTTOM": "#0A111E",
    },
}
THEMES_ORDER = ("midnight", "classic")
DEFAULT_THEME = "midnight"


def apply_theme(name: str) -> None:
    """Rebind the module-level palette globals to the selected theme."""
    globals().update(THEMES.get(name, THEMES[DEFAULT_THEME]))


apply_theme(DEFAULT_THEME)

# --- connection probe (v2.14.0) ---------------------------------------------
# v2.16.0: the card itself is minimal (speeds + CPU/RAM only); the verdict
# from these probes feeds the hover tooltip STATUS cell and the app-usage
# dashboard LIVE badge instead of painting anything on the card.
PING_RETRY_INTERVAL = 4.0        # re-probe quickly while offline is suspected
OFFLINE_CONFIRM_ROUNDS = 2       # consecutive failed rounds => "offline"


def _resolve_font_family() -> str:
    """Pick the best available UI font on this Windows install.

    "Segoe UI Variable Text" only ships with Windows 11; on Windows 10 we fall
    back to "Segoe UI", then "Tahoma" (present since XP), then tkinter's
    default so the widget never renders in an ugly bitmap font.

    Returns the Windows-11 font eagerly at import time (before a Tk root
    exists); the real selection is re-run lazily from ``SpeedWidget.__init__``
    once a root window is available, via :func:`refresh_font_family`.
    """
    candidates = ("Segoe UI Variable Text", "Segoe UI", "Tahoma",
                  "Microsoft YaHei UI", "DejaVu Sans")
    try:
        available = set(tkfont.families())
    except Exception:
        # No Tk root yet (import time). Return the best-guess; the widget
        # re-resolves after its root window is created.
        return candidates[0]
    for name in candidates:
        if name in available:
            return name
    return "TkDefaultFont"


def refresh_font_family() -> str:
    """Re-resolve the UI font once a Tk root exists and cache it globally."""
    global FONT_FAMILY, FONT_MENU
    FONT_FAMILY = _resolve_font_family()
    FONT_MENU = (FONT_FAMILY, 9)
    return FONT_FAMILY


FONT_FAMILY = _resolve_font_family()
FONT_SIZE_PROFILES = {
    "small": {"value": 8, "icon": 8, "system": 7},
    "medium": {"value": 10, "icon": 9, "system": 8},
    "large": {"value": 11, "icon": 10, "system": 8},
    "xlarge": {"value": 12, "icon": 11, "system": 9},
}
DEFAULT_FONT_SIZE = "medium"

FONT_MENU = (FONT_FAMILY, 9)
DEFAULT_OPACITY = 0.94
MIN_OPACITY = 0.20
MAX_OPACITY = 1.00
IDLE_FACTOR = 0.28
IDLE_BPS = 1024
IDLE_TICKS = 5
ALL_ADAPTERS = "__all__"
ALERT_CHOICES = (0.0, 1.0, 5.0, 10.0, 25.0, 50.0, 100.0)
UI_VERSION = 25

# Corner-radius appearance choices (user-selectable from the menu).
CORNER_RADIUS_CHOICES = {
    "sharp": 0,
    "small": 4,
    "medium": 7,   # historic default
    "large": 11,
    "pill": 16,
}
DEFAULT_CORNER_RADIUS = "medium"

# Sparkline (mini speed chart) configuration.
SPARKLINE_SAMPLES = 60          # 60 seconds of history at 1 Hz
# v2.18.1: cap on the per-app *session totals* map — a long-running session
# with many different apps used to grow it without limit.
PROC_TOTAL_LIMIT = 512
SPARKLINE_WIDTH = 150
SPARKLINE_HEIGHT = 38

WINDOW_WIDTH = 0
CARD_BORDER = 1
CORNER_RADIUS = CORNER_RADIUS_CHOICES[DEFAULT_CORNER_RADIUS]
CONTENT_PAD_X = 2
CONTENT_PAD_Y = 0
ICON_GAP = 1
SEP_PAD = 1
# v2.18.2: reserve the widest of the formatter's near-maximal outputs.
# v2.18.4: the widest output is actually "1023 MB/s" (63px in Segoe UI), not
# "1023 KB/s" (59px) or "99.9 GB/s" (58px). The formatter now also drops the
# decimal once a MB/GB value rounds to 100 ("100 MB/s"), so these three
# samples bound every string format_speed() can produce.
VALUE_SAMPLES = ("1023 KB/s", "1023 MB/s", "99.9 GB/s")
# Padding that used to come free from tk.Label defaults; explicit now that
# text is measured with font metrics, so the card keeps its old proportions.
GLYPH_PAD_X = 4
# v2.15.0 "Compact": tighter row spacing so the card stays as small as
# possible (the user asked for a widget with minimal vertical footprint).
GLYPH_PAD_Y = 2
GWL_EXSTYLE = -20
GWLP_HWNDPARENT = -8
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
MONITOR_DEFAULTTONEAREST = 2
SWP_NOACTIVATE = 0x0010
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_SHOWWINDOW = 0x0040
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
# Win32 magic numbers used elsewhere in the file, named for readability.
CREATE_NO_WINDOW = 0x08000000      # subprocess creation flag (no console flash)
MB_ICONERROR = 0x00000010          # MessageBox: error icon
MB_ICONINFORMATION = 0x00000040    # MessageBox: info icon
ERROR_ALREADY_EXISTS = 183         # CreateMutex: mutex already existed
# DPI awareness context values (SetProcessDpiAwarenessContext).
DPI_AWARENESS_PER_MONITOR_V2 = -4
DPI_AWARENESS_PER_MONITOR = 2
# High-contrast: SystemParametersInfo action codes.
SPI_GETHIGHCONTRAST = 0x0042
HCF_HIGHCONTRASTON = 0x00000001

CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), APP_NAME)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
DEFAULT_CONFIG: Dict[str, Any] = {
    "x": None, "y": None, "locked": False, "opacity": DEFAULT_OPACITY,
    "adapter": ALL_ADAPTERS, "show_sysload": True, "compact": False, "ui_version": UI_VERSION,
    "auto_hide": False, "snap_edges": True, "alert_mbps": 0.0, "font_size": DEFAULT_FONT_SIZE,
    "corner_radius": DEFAULT_CORNER_RADIUS,
    "theme": DEFAULT_THEME,
    "ping_host": "", "ping_port": 53,
    "daily_date": "", "daily_down": 0, "daily_up": 0,
    "check_updates_on_start": True,
}
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Windows keeps the Task Manager / Settings "Startup apps" toggle in a
# separate key. An entry can exist in RUN_KEY and still be silently skipped
# at logon when it is flagged as disabled here (odd first byte of a 12-byte
# REG_BINARY value).
STARTUP_APPROVED_KEY = (
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
)
LOG_PATH = os.path.join(CONFIG_DIR, "netspeedtray.log")

log = logging.getLogger(APP_NAME)


class _StopLoop(Exception):
    """Internal control-flow signal to break out of a nested adapter scan."""


def setup_logging() -> None:
    """Quiet by default; NETSPEEDTRAY_DEBUG=1 writes a rotating-ish log next to the config."""
    if log.handlers:
        return
    # INFO by default: the "startup: launched" line written at every start
    # is the key diagnostic for "did Windows actually run me after reboot?"
    # (no new line after a reboot = Windows never launched the app).
    # Verbose debug output stays opt-in via NETSPEEDTRAY_DEBUG=1.
    log.setLevel(logging.DEBUG if os.environ.get("NETSPEEDTRAY_DEBUG") else logging.INFO)
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 512 * 1024:
            os.replace(LOG_PATH, LOG_PATH + ".old")
        handler: logging.Handler = logging.FileHandler(LOG_PATH, encoding="utf-8")
    except OSError:
        handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", RECT),
                ("rcWork", RECT), ("dwFlags", ctypes.c_ulong)]


MONITOR_ENUM_PROC = ctypes.WINFUNCTYPE(
    ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
    ctypes.POINTER(RECT), ctypes.c_ssize_t) if IS_WINDOWS else None

_USER32: Any = None
_USER32_READY = False


def user32():
    """Cached user32 handle with explicit argtypes (64-bit HWNDs must not truncate)."""
    global _USER32, _USER32_READY
    if not IS_WINDOWS:
        return None
    if _USER32_READY:
        return _USER32
    _USER32_READY = True
    try:
        u = ctypes.windll.user32
    except Exception:
        return None
    vp, ci, cl, cu = ctypes.c_void_p, ctypes.c_int, ctypes.c_long, ctypes.c_uint
    try:
        u.FindWindowW.restype, u.FindWindowW.argtypes = vp, [ctypes.c_wchar_p, ctypes.c_wchar_p]
        u.FindWindowExW.restype = vp
        u.FindWindowExW.argtypes = [vp, vp, ctypes.c_wchar_p, ctypes.c_wchar_p]
        u.GetWindowRect.argtypes = [vp, ctypes.POINTER(RECT)]
        u.GetParent.restype, u.GetParent.argtypes = vp, [vp]
        u.MonitorFromPoint.restype, u.MonitorFromPoint.argtypes = vp, [POINT, cu]
        u.GetMonitorInfoW.argtypes = [vp, ctypes.POINTER(MONITORINFO)]
        u.GetWindowLongW.restype, u.GetWindowLongW.argtypes = cl, [vp, ci]
        u.SetWindowLongW.restype, u.SetWindowLongW.argtypes = cl, [vp, ci, cl]
        if hasattr(u, "SetWindowLongPtrW"):
            u.SetWindowLongPtrW.restype, u.SetWindowLongPtrW.argtypes = vp, [vp, ci, vp]
        else:
            u.SetWindowLongPtrW = u.SetWindowLongW
        u.SetWindowPos.argtypes = [vp, vp, ci, ci, ci, ci, cu]
        u.EnumDisplayMonitors.argtypes = [vp, vp, MONITOR_ENUM_PROC, ctypes.c_ssize_t]
        u.GetForegroundWindow.restype = vp
    except Exception:
        pass
    _USER32 = u
    return u


def monitor_work_area(x: int, y: int) -> Optional[Tuple[int, int, int, int]]:
    u = user32()
    if u is None:
        return None
    try:
        handle = u.MonitorFromPoint(POINT(x, y), MONITOR_DEFAULTTONEAREST)
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if not u.GetMonitorInfoW(handle, ctypes.byref(info)):
            return None
        w = info.rcWork
        return w.left, w.top, w.right, w.bottom
    except Exception:
        return None


def enum_monitor_bounds() -> List[Tuple[int, int, int, int]]:
    u = user32()
    if u is None:
        return []
    bounds: List[Tuple[int, int, int, int]] = []

    def callback(_hmon, _hdc, rect_ptr, _data):
        r = rect_ptr.contents
        bounds.append((r.left, r.top, r.right, r.bottom))
        return 1
    cb = MONITOR_ENUM_PROC(callback)
    try:
        u.EnumDisplayMonitors(None, None, cb, 0)
    except Exception:
        return []
    return bounds


def _window_rect(u, hwnd) -> Optional[Tuple[int, int, int, int]]:
    if not hwnd:
        return None
    rect = RECT()
    try:
        if not u.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
    except Exception:
        return None
    if rect.right <= rect.left or rect.bottom <= rect.top:
        return None
    return rect.left, rect.top, rect.right, rect.bottom


# Module-level cache for taskbar HWNDs/rects. ``taskbar_entries()`` does up to
# 17 FindWindow(Ex) calls; during a drag it ran several times per second and
# showed up in profiling. Cache it for TASKBAR_CACHE_TTL seconds.
_taskbar_cache: Tuple[float, List[Tuple[Any, Tuple[int, int, int, int]]]] = (0.0, [])


def taskbar_entries(force: bool = False) -> List[Tuple[Any, Tuple[int, int, int, int]]]:
    """Every taskbar HWND and its bounding rect (primary + secondary monitors).

    Results are cached for :data:`TASKBAR_CACHE_TTL` seconds; pass
    ``force=True`` to bypass the cache (used right after a display change).
    """
    global _taskbar_cache
    now = time.monotonic()
    cached_at, cached = _taskbar_cache
    if not force and cached and now - cached_at < TASKBAR_CACHE_TTL:
        return cached
    u = user32()
    if u is None:
        return []
    entries: List[Tuple[Any, Tuple[int, int, int, int]]] = []
    try:
        primary_hwnd = u.FindWindowW("Shell_TrayWnd", None)
        if primary_hwnd:
            rect = _window_rect(u, primary_hwnd)
            if rect:
                entries.append((primary_hwnd, rect))
        sec_hwnd = None
        for _ in range(16):
            sec_hwnd = u.FindWindowExW(None, sec_hwnd, "Shell_SecondaryTrayWnd", None)
            if not sec_hwnd:
                break
            rect = _window_rect(u, sec_hwnd)
            if rect:
                entries.append((sec_hwnd, rect))
    except Exception:
        log.debug("taskbar_entries failed", exc_info=True)
    _taskbar_cache = (now, entries)
    return entries


def is_high_contrast() -> bool:
    """True when the Windows High Contrast accessibility theme is active.

    In that mode our dark card palette clashes with the system colors, so the
    widget falls back to the system "BUTTONFACE"/window colors for the card
    background and uses the system text color for readings.
    """
    if not IS_WINDOWS:
        return False
    u = user32()
    if u is None:
        return False
    try:
        class HIGHCONTRASTW(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwFlags", ctypes.c_uint),
                        ("lpszDefaultScheme", ctypes.c_void_p)]
        hc = HIGHCONTRASTW()
        hc.cbSize = ctypes.sizeof(HIGHCONTRASTW)
        if u.SystemParametersInfoW(SPI_GETHIGHCONTRAST, ctypes.sizeof(hc),
                                   ctypes.byref(hc), 0):
            return bool(hc.dwFlags & HCF_HIGHCONTRASTON)
    except Exception:
        log.debug("high-contrast probe failed", exc_info=True)
    return False


def taskbar_entry_near(near_x: Optional[int] = None,
                       near_y: Optional[int] = None) -> Optional[Tuple[Any, Tuple[int, int, int, int]]]:
    entries = taskbar_entries()
    if not entries:
        return None
    if near_x is None or near_y is None or len(entries) == 1:
        return entries[0]
    for hwnd, (left, top, right, bottom) in entries:
        if left <= near_x < right and top <= near_y < bottom:
            return hwnd, (left, top, right, bottom)

    def distance(entry: Tuple[Any, Tuple[int, int, int, int]]) -> float:
        left, top, right, bottom = entry[1]
        dx = max(left - near_x, 0, near_x - right)
        dy = max(top - near_y, 0, near_y - bottom)
        return float(dx * dx + dy * dy)
    return min(entries, key=distance)


def taskbar_bounds_all() -> List[Tuple[int, int, int, int]]:
    return [rect for _hwnd, rect in taskbar_entries()]


def taskbar_bounds(near_x: Optional[int] = None,
                   near_y: Optional[int] = None) -> Optional[Tuple[int, int, int, int]]:
    entry = taskbar_entry_near(near_x, near_y)
    return entry[1] if entry else None


class Config:
    def __init__(self, path: str = CONFIG_PATH) -> None:
        self.path = path
        self.data: Dict[str, Any] = dict(DEFAULT_CONFIG)
        self.loaded_keys: set[str] = set()
        self.load()

    def load(self) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                self.loaded_keys = set(loaded)
                for key in DEFAULT_CONFIG:
                    if key in loaded:
                        self.data[key] = loaded[key]
        except (OSError, ValueError):
            self.loaded_keys = set()
        self._sanitize()

    def _sanitize(self) -> None:
        if self.data.get("font_size") not in FONT_SIZE_PROFILES:
            self.data["font_size"] = DEFAULT_FONT_SIZE
        if self.data.get("theme") not in THEMES:
            self.data["theme"] = DEFAULT_THEME
        if not isinstance(self.data.get("adapter"), str):
            self.data["adapter"] = ALL_ADAPTERS
        # v2.18.4: ping_host/ping_port were never validated; a hand-edited or
        # corrupted string port crashed SpeedWidget.__init__ on int().
        host = self.data.get("ping_host", "")
        self.data["ping_host"] = host.strip() if isinstance(host, str) else ""
        try:
            port = int(self.data.get("ping_port", 53))
        except (TypeError, ValueError):
            port = 53
        self.data["ping_port"] = max(1, min(65535, port))
        for flag in ("locked", "show_sysload", "compact", "auto_hide",
                     "snap_edges", "check_updates_on_start"):
            if not isinstance(self.data.get(flag), bool):
                self.data[flag] = bool(DEFAULT_CONFIG[flag])
        try:
            self.data["alert_mbps"] = max(0.0, float(self.data.get("alert_mbps", 0.0)))
        except (TypeError, ValueError):
            self.data["alert_mbps"] = 0.0
        try:
            opacity = float(self.data.get("opacity", DEFAULT_OPACITY))
        except (TypeError, ValueError):
            opacity = DEFAULT_OPACITY
        self.data["opacity"] = min(MAX_OPACITY, max(MIN_OPACITY, opacity))
        for key in ("daily_down", "daily_up"):
            try:
                self.data[key] = max(0, int(self.data.get(key, 0)))
            except (TypeError, ValueError):
                self.data[key] = 0
        if not isinstance(self.data.get("daily_date"), str):
            self.data["daily_date"] = ""
        for key in ("x", "y"):
            value = self.data.get(key)
            if value is None:
                continue
            try:
                self.data[key] = int(value)
            except (TypeError, ValueError):
                self.data[key] = None

    def migrate(self) -> None:
        """Run forward-only schema migrations keyed on ``ui_version``.

        Each step is guarded by its own version check so that a brand-new
        install (version 0) and an upgrade from an older release both land on
        the current schema. New keys are added here as ``elif old_version < N``.
        """
        # v2.18.4: ``self.data`` starts as a copy of DEFAULT_CONFIG, which
        # already carries the *current* ui_version. Reading it directly made
        # every migration a no-op for old config files that predate the key.
        # Those files have loaded_keys but no "ui_version"; a brand-new install
        # (no file at all) keeps the current schema and skips migrations.
        if "ui_version" in self.loaded_keys:
            raw_version = self.data.get("ui_version", 0)
        elif self.loaded_keys:
            raw_version = 0
        else:
            raw_version = self.data.get("ui_version", UI_VERSION)
        try:
            old_version = int(raw_version)
        except (TypeError, ValueError):
            old_version = 0
        if old_version >= UI_VERSION:
            return
        if "show_sysload" not in self.loaded_keys or old_version < 2:
            self.data["show_sysload"] = True
        if old_version < 6:
            self.data["check_updates_on_start"] = True
        if old_version < 22:
            # v2.7.0: new appearance & ping options. Keep existing values when
            # present so a user's saved radius is not clobbered on upgrade.
            self.data.setdefault("corner_radius", DEFAULT_CORNER_RADIUS)
            self.data.setdefault("ping_host", "")
            self.data.setdefault("ping_port", 53)
        if old_version < 23:
            # v2.14.0: modern "Midnight" theme. (The show_ping/show_totals
            # keys introduced here were dropped again in v2.16.0 below.)
            self.data.setdefault("theme", DEFAULT_THEME)
        if old_version < 24:
            # v2.15.0: the in-card speed graph was removed at the user's
            # request (the widget is a compact meter; the graph lives on in
            # the hover tooltip) — drop the stale key from old configs.
            self.data.pop("show_graph", None)
        if old_version < 25:
            # v2.16.0 "minimal card": the status strip (ping + today's
            # totals) was removed from the card — the widget shows exactly
            # four values now (down / up / CPU / RAM). Ping lives on in the
            # hover tooltip; totals in the tooltip session line.
            self.data.pop("show_ping", None)
            self.data.pop("show_totals", None)
        self.data["ui_version"] = UI_VERSION
        self.save()

    def save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, indent=2)
            os.replace(tmp, self.path)
        except OSError as exc:
            log.warning("config save failed: %s", exc)

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any, save: bool = False) -> None:
        self.data[key] = value
        if save and not getattr(self, "_batch_suspended", False):
            self.save()

    def set_many(self, items: Dict[str, Any], save: bool = True) -> None:
        """Set several keys in one shot, persisting at most once.

        Replaces the common pattern of several ``set(..., save=True)`` calls
        back-to-back (e.g. on reset_totals) which used to hit the disk per key.
        """
        self.data.update(items)
        if save and not getattr(self, "_batch_suspended", False):
            self.save()

    @contextmanager
    def batch(self) -> "Iterator[Config]":
        """Context manager that coalesces all ``set`` calls into one save.

        >>> with config.batch() as cfg:
        ...     cfg.set("daily_down", 0)
        ...     cfg.set("daily_up", 0)
        # one disk write at exit
        """
        self._batch_suspended = True
        try:
            yield self
        finally:
            self._batch_suspended = False
            self.save()


# --- Pure utility functions live in the net_speed package ---------------------
# The format_*/compare_versions/shorten/list_adapters helpers have no tkinter
# or Win32 dependencies, so they were extracted into net_speed.utils for
# unit-testability and a smaller top-level module. They are re-exported here so
# existing ``netspeedtray.format_speed`` style access keeps working.
from net_speed.utils import (
    list_adapters, adapter_status_map,
    format_speed, format_speed_live, format_bytes, format_duration, shorten,
    compare_versions,
)

class SpeedMonitor:
    def __init__(self, adapter: str = ALL_ADAPTERS) -> None:
        self.adapter = adapter
        self._last_recv = self._last_sent = 0
        self._last_recv, self._last_sent = self._read_counters()
        self._last_time = time.monotonic()

    def set_adapter(self, adapter: str) -> None:
        self.adapter = adapter
        self._last_recv, self._last_sent = self._read_counters()
        self._last_time = time.monotonic()

    def _read_counters(self) -> Tuple[int, int]:
        try:
            if self.adapter == ALL_ADAPTERS:
                c = psutil.net_io_counters()
                return (c.bytes_recv, c.bytes_sent) if c else (0, 0)
            entry = (psutil.net_io_counters(pernic=True) or {}).get(self.adapter)
            return (entry.bytes_recv, entry.bytes_sent) if entry else (self._last_recv, self._last_sent)
        except Exception:
            return self._last_recv, self._last_sent

    def sample(self) -> Tuple[float, float, int, int]:
        recv, sent = self._read_counters()
        now = time.monotonic()
        elapsed = now - self._last_time
        if elapsed <= 0:
            return 0.0, 0.0, 0, 0
        down_bytes, up_bytes = max(0, recv - self._last_recv), max(0, sent - self._last_sent)
        self._last_recv, self._last_sent, self._last_time = recv, sent, now
        return down_bytes / elapsed, up_bytes / elapsed, down_bytes, up_bytes


class TotalsTracker:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.peak_down = self.peak_up = 0.0
        self.session_down = self.session_up = 0
        self.session_start = time.monotonic()
        today = date.today().isoformat()
        stored = str(config.get("daily_date", "") or "")
        # v2.18.4: same rule as add() — only roll over when the calendar
        # genuinely advanced. A stored date in the future means the clock was
        # wound back, and zeroing here wiped the day's totals on restart.
        if stored and today > stored:
            config.set_many({"daily_date": today, "daily_down": 0, "daily_up": 0}, save=False)
        elif not stored:
            config.set("daily_date", today, save=False)
        self.daily_down = int(config.get("daily_down", 0))
        self.daily_up = int(config.get("daily_up", 0))
        self._last_save = time.monotonic()

    def add(self, down_bytes: int, up_bytes: int) -> None:
        today = date.today().isoformat()
        stored = str(self.config.get("daily_date", ""))
        # Only roll over when the calendar genuinely advanced. If the system
        # clock was wound *backwards* (stored == future, or today < stored
        # lexicographically for ISO dates) we keep accumulating into the stored
        # day instead of zeroing the counters, so a clock correction cannot
        # silently wipe a session's totals.
        if stored and today > stored:
            self.config.set_many({"daily_date": today,
                                  "daily_down": 0, "daily_up": 0}, save=False)
            self.daily_down = self.daily_up = 0
        elif not stored:
            self.config.set("daily_date", today, save=False)
        self.session_down += down_bytes
        self.session_up += up_bytes
        self.daily_down += down_bytes
        self.daily_up += up_bytes
        if time.monotonic() - self._last_save >= TOTALS_SAVE_INTERVAL:
            self.flush()

    def note_speed(self, down: float, up: float) -> None:
        self.peak_down = max(self.peak_down, down)
        self.peak_up = max(self.peak_up, up)

    def reset_today(self) -> None:
        self.daily_down = self.daily_up = 0
        self.session_down = self.session_up = 0
        self.peak_down = self.peak_up = 0.0
        self.session_start = time.monotonic()
        # Persist the date change and the zeroed totals in a single write.
        self.config.set_many({"daily_date": date.today().isoformat(),
                              "daily_down": 0, "daily_up": 0}, save=True)
        self._last_save = time.monotonic()

    def flush(self) -> None:
        # Coalesce the two counter writes + the save into one disk hit.
        self.config.set_many({"daily_down": self.daily_down,
                              "daily_up": self.daily_up}, save=True)
        self._last_save = time.monotonic()

    @property
    def session_seconds(self) -> float:
        return time.monotonic() - self.session_start


class SystemLoad:
    def __init__(self) -> None:
        self.cpu = self.ram_percent = 0.0
        self.ram_used = self.ram_total = 0
        self.error = ""
        try:
            psutil.cpu_percent(interval=None)
        except Exception as exc:
            self.error = str(exc)

    def sample(self) -> bool:
        try:
            self.cpu = max(0.0, min(100.0, float(psutil.cpu_percent(interval=None))))
            mem = psutil.virtual_memory()
            self.ram_percent = max(0.0, min(100.0, float(mem.percent)))
            self.ram_used, self.ram_total = mem.total - mem.available, mem.total
            self.error = ""
            return True
        except Exception as exc:
            self.error = str(exc)
            return False

    def text_short(self) -> Tuple[str, str]:
        return ("CPU --", "RAM --") if self.error else (f"CPU {self.cpu:2.0f}%", f"RAM {self.ram_percent:2.0f}%")

    def text_full(self) -> str:
        if self.error:
            return "CPU/RAM unavailable"
        return f"CPU {self.cpu:>3.0f}%   RAM {self.ram_percent:>3.0f}%  ({format_bytes(self.ram_used)} / {format_bytes(self.ram_total)})"


class ProcessScanner:
    """Background scanner of per-app network activity.

    v2.15.0: instead of only formatted "N conn" rows, the scan now keeps the
    ranked app names, their connection counts and a status message, so the
    App Usage Dashboard can join them with the live per-app byte rates that
    :meth:`SpeedWidget._sample_proc_speed` derives from process IO counters.
    """

    def __init__(self, top_n: int = 8) -> None:
        self.top_n = top_n
        self.names: List[str] = []          # ranked connection-holder app names
        self.counts: Dict[str, int] = {}     # app name -> active connection count
        self.status = "scanning\u2026"       # shown when no rows are available
        self._lock, self._busy, self._last_scan = threading.Lock(), False, 0.0
        self._name_cache: Dict[int, str] = {}

    def _name_for(self, pid: int) -> str:
        cached = self._name_cache.get(pid)
        if cached is not None:
            return cached
        try:
            name = psutil.Process(pid).name()
        except Exception:
            name = f"pid {pid}"
        if len(self._name_cache) > 512:
            self._name_cache.clear()
        self._name_cache[pid] = name
        return name

    def maybe_scan(self, force: bool = False) -> None:
        if self._busy or (not force and time.monotonic() - self._last_scan < PROCESS_SCAN_INTERVAL):
            return
        self._busy = True
        threading.Thread(target=self._scan, daemon=True).start()

    def _scan(self) -> None:
        names: List[str] = []
        counts: Dict[str, int] = {}
        status = ""
        try:
            pid_counts: Dict[int, int] = {}
            denied = False
            try:
                connections = psutil.net_connections(kind="inet")
            except psutil.AccessDenied:
                connections, denied = [], True
            except Exception:
                connections = []
            for conn in connections:
                if conn.pid and conn.raddr:
                    pid_counts[conn.pid] = pid_counts.get(conn.pid, 0) + 1
            if not pid_counts:
                status = "run as administrator for details" if denied else "no active connections"
            else:
                merged: Dict[str, int] = {}
                for pid, count in pid_counts.items():
                    name = self._name_for(pid)
                    merged[name] = merged.get(name, 0) + count
                ranked = sorted(merged.items(), key=lambda item: item[1], reverse=True)
                names = [name for name, _count in ranked[:self.top_n]]
                counts = dict(ranked[:self.top_n])
        except Exception:
            status = "unavailable"
        finally:
            with self._lock:
                self.names, self.counts, self.status = names, counts, status
            self._last_scan, self._busy = time.monotonic(), False


def autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    exe = sys.executable
    pythonw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.exists(pythonw):
        exe = pythonw
    return f'"{exe}" "{os.path.abspath(__file__)}"'


def _read_run_value() -> Optional[str]:
    """Return the registered launch command, or None when not set."""
    if winreg is None:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            command, _type = winreg.QueryValueEx(key, APP_NAME)
        return str(command) if command else ""
    except (OSError, FileNotFoundError, TypeError):
        return None


def _parse_command_path(command: str) -> Optional[str]:
    """Extract the executable path from a Run value (quoted or bare)."""
    command = (command or "").strip()
    if not command:
        return None
    if command.startswith('"'):
        end = command.find('"', 1)
        return command[1:end] if end > 1 else command[1:]
    return command.split(None, 1)[0]


def _startup_approved_disabled() -> bool:
    """True when Windows flags the app as disabled in Task Manager/Settings.

    Windows tracks the per-user "Startup apps" toggle as a 12-byte
    REG_BINARY under StartupApproved\\Run. When the first byte is odd the
    entry is disabled: the Run value still exists, but Windows silently
    skips launching it at logon — exactly the "toggle says ON but the app
    never starts" case.
    """
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_KEY) as key:
            data, _type = winreg.QueryValueEx(key, APP_NAME)
    except (OSError, FileNotFoundError, TypeError):
        return False
    try:
        return bool(data) and bool(data[0] & 1)
    except (TypeError, IndexError):
        return False


def _clear_startup_approved_block() -> None:
    """Remove the 'disabled' flag so Windows launches the entry again.

    Deleting the value resets the Task Manager toggle to its default
    (enabled) state; a missing value is not an error.
    """
    if winreg is None:
        return
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_KEY, 0,
                            winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, APP_NAME)
    except (OSError, FileNotFoundError):
        pass


def is_autostart_enabled() -> bool:
    """True only when the Run entry exists AND Windows has not disabled it."""
    command = _read_run_value()
    if command is None or not command.strip():
        return False
    return not _startup_approved_disabled()


def set_autostart(enabled: bool) -> bool:
    if winreg is None:
        return False
    try:
        if enabled:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, autostart_command())
            # A Run value alone is not enough when Task Manager/Settings has
            # the entry switched off: clear that flag so logon launch works.
            _clear_startup_approved_block()
        else:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as key:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def ensure_autostart_healthy() -> None:
    """Self-repair a broken autostart entry whose intent is ON.

    Covers the two silent-failure cases that show no Windows error:
      * the exe/script moved after enabling, so the Run value points to a
        file that no longer exists (rewrite with the current path);
      * Windows (or the user via Task Manager) flagged the entry disabled
        while the in-app toggle says ON (clear the flag again).
    Called once at every app start, before the widget is created.
    """
    if winreg is None or not IS_WINDOWS:
        return
    command = _read_run_value()
    if command is None:
        return  # Autostart is off by intent; nothing to repair.
    target = _parse_command_path(command)
    if not command.strip() or not (target and os.path.exists(target)):
        log.warning("startup: registry entry is broken (points to %r); re-registering", target)
        set_autostart(True)
        return
    if _startup_approved_disabled():
        log.warning("startup: Windows had %s disabled in Startup apps; re-enabling", APP_NAME)
        _clear_startup_approved_block()


def _last_launch_line() -> str:
    """Return the last 'startup: launched' line recorded in the log."""
    try:
        with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as fh:
            launches = [line.strip() for line in fh if "startup: launched" in line]
    except OSError:
        return ""
    return launches[-1] if launches else ""


def startup_diagnostics_report() -> str:
    """Human-readable report of why Windows may skip launching the app."""
    lines = [f"{APP_NAME} {APP_VERSION} - startup diagnostics",
             f"exe: {sys.executable}",
             f"frozen build: {bool(getattr(sys, 'frozen', False))}",
             f"command to register: {autostart_command()}"]
    if winreg is None:
        lines.append("winreg unavailable on this platform")
        return "\n".join(lines)
    command = _read_run_value()
    if command is None or not command.strip():
        lines.append("Run value: NOT SET (autostart is OFF)")
        lines.append("fix: enable 'Start with Windows' in the tray menu,")
        lines.append("     or run: NetSpeedTray.exe --enable-autostart")
        return "\n".join(lines)
    target = _parse_command_path(command)
    lines.append(f"Run value: {command}")
    lines.append(f"target path: {target}")
    lines.append(f"target exists: {bool(target and os.path.exists(target))}")
    if target and not os.path.exists(target):
        lines.append("PROBLEM: the registered file no longer exists")
        lines.append("       (the exe was moved/renamed after enabling).")
        lines.append("fix: run NetSpeedTray.exe --enable-autostart")
    if _startup_approved_disabled():
        lines.append("PROBLEM: Windows has this entry DISABLED in Startup apps")
        lines.append("       (Task Manager > Startup apps / Settings > Apps > Startup).")
        lines.append("fix: run NetSpeedTray.exe --enable-autostart")
    last = _last_launch_line()
    lines.append(f"log file: {LOG_PATH}")
    lines.append(f"last recorded launch: {last or 'none yet'}")
    if not _startup_approved_disabled() and target and os.path.exists(target):
        lines.append("Registry looks healthy. If the app still does not start after reboot:")
        lines.append(" - reboot, then re-check the log above: a fresh 'startup: launched'")
        lines.append("   line means the app ran and died later (see the log tail);")
        lines.append("   no new line means Windows never launched it.")
        lines.append(" - then check antivirus/Windows Security 'Protection history'.")
    return "\n".join(lines)


def _cli_feedback(message: str) -> None:
    """Print CLI results; also show a message box for windowed exe builds."""
    if sys.stdout:
        print(message)
    if getattr(sys, "frozen", False):
        try:
            ctypes.windll.user32.MessageBoxW(0, message, APP_NAME, MB_ICONINFORMATION)
        except Exception:
            pass


def print_startup_diagnostics() -> int:
    """Show the startup report; message box for windowed (no console) builds."""
    report = startup_diagnostics_report()
    _cli_feedback(report)
    return 0 if "PROBLEM" not in report else 2


class UpdateChecker:
    def __init__(self) -> None:
        self.latest: Optional[Dict[str, Any]] = None
        self.error = ""

    def fetch_latest(self) -> Optional[Dict[str, Any]]:
        """Fetch the latest release metadata from GitHub.

        Returns ``None`` (and sets :attr:`error`) when there is no published
        release at all — previously a *fake* release echoing the current
        version was synthesised, which was misleading because ``is_newer``
        then always returned False and the dialog showed phantom release notes
        that did not actually exist on GitHub.
        """
        # GitHub /releases/latest returns 404 if no release is published or only pre-releases exist.
        headers = {"User-Agent": APP_NAME, "Accept": "application/vnd.github+json"}
        # Try latest release endpoint first
        try:
            req = urllib.request.Request(GITHUB_LATEST_URL, headers=headers)
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict) and data.get("tag_name"):
                    self.latest = data
                    self.error = ""
                    return self.latest
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                # Fallback: check all releases (includes pre-releases/drafts)
                try:
                    rel_url = f"https://api.github.com/repos/{GITHUB_REPO}/releases"
                    req2 = urllib.request.Request(rel_url, headers=headers)
                    with urllib.request.urlopen(req2, timeout=10) as resp2:
                        releases = json.loads(resp2.read().decode("utf-8"))
                        if isinstance(releases, list) and releases:
                            self.latest = releases[0]
                            self.error = ""
                            return self.latest
                except Exception:
                    log.debug("releases fallback failed", exc_info=True)
                # No published releases found on the repo. Surface this as an
                # explicit state instead of fabricating a fake "latest".
                self.latest = None
                self.error = "No releases published yet."
                return None
            self.error = f"HTTP Error {exc.code}: {exc.reason}"
            return None
        except Exception as exc:
            self.error = str(exc)
            return None

    def check_async(self, callback: Callable[[Optional[Dict[str, Any]]], None]) -> None:
        def worker() -> None:
            data = self.fetch_latest()
            try:
                callback(data)
            except Exception:
                pass
        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def latest_version(data: Dict[str, Any]) -> str:
        tag = data.get("tag_name") or data.get("name") or ""
        return str(tag).lstrip("vV")

    @staticmethod
    def find_exe_asset(data: Dict[str, Any]) -> Optional[Tuple[str, str]]:
        for asset in data.get("assets", []) or []:
            name = asset.get("name", "")
            if name.lower().endswith(".exe"):
                return name, asset.get("browser_download_url", "")
        return None

    @staticmethod
    def is_newer(latest: str, current: str) -> bool:
        return compare_versions(latest, current) > 0


def download_update(asset_url: str, dest_path: str,
                    progress_cb: Optional[Callable[[float], None]] = None) -> bool:
    try:
        req = urllib.request.Request(asset_url, headers={"User-Agent": APP_NAME})
        with urllib.request.urlopen(req, timeout=60) as resp:
            total = int(resp.headers.get("Content-Length", "0") or 0)
            read = 0
            with open(dest_path, "wb") as fh:
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
                    read += len(chunk)
                    if progress_cb and total:
                        try:
                            progress_cb(read / total)
                        except Exception:
                            pass
        return True
    except Exception:
        return False


def _short_path(path: str) -> str:
    """Best-effort 8.3 short path (pure ASCII) for a Windows file path."""
    if not IS_WINDOWS:
        return path
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.GetShortPathNameW.restype = ctypes.c_uint
        kernel32.GetShortPathNameW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
        buf = ctypes.create_unicode_buffer(1024)
        if kernel32.GetShortPathNameW(path, buf, 1024):
            return buf.value
    except Exception:
        pass
    return path


def install_update(temp_exe: str) -> bool:
    """Spawn a helper batch that swaps the running exe for the downloaded one.

    The previous version ``del /f /q``'d the live exe and then ``copy``'d; if
    the app had not fully released the file handle yet (the quit path is
    async), the delete silently failed and the copy overwrote a half-locked
    file, leaving a broken binary. We now rename the running exe to ``.old``
    first (rename succeeds even on a running exe), copy the new one in, then
    delete the ``.old`` on the next launch. A retry loop also covers the rare
    case where an antivirus briefly holds the file.
    """
    if not getattr(sys, "frozen", False):
        return False
    current_exe = sys.executable
    if not current_exe or not os.path.exists(current_exe):
        return False
    # v2.18.1: cmd.exe parses .bat files in the ANSI/OEM codepage, not UTF-8.
    # A %APPDATA% / %TEMP% path containing non-ASCII characters (e.g. a
    # Persian Windows username) garbled every path in the script and the
    # update swap silently failed. Prefer 8.3 short paths (always ASCII);
    # when the volume has short names disabled, fall back to writing the
    # .bat in the ANSI codepage so cmd can parse it.
    current_exe = _short_path(current_exe)
    temp_exe = _short_path(temp_exe)
    # Keep the updater in the user's AppData (not shared %TEMP%) so another
    # user on the machine cannot plant a replacement batch file.
    updater_dir = os.path.join(CONFIG_DIR, "updater")
    try:
        os.makedirs(updater_dir, exist_ok=True)
    except OSError:
        updater_dir = tempfile.gettempdir()
    updater_path = os.path.join(updater_dir, "netspeedtray_updater.bat")
    backup_exe = current_exe + ".old"
    cur_name = os.path.basename(current_exe)
    backup_name = os.path.basename(backup_exe)
    ascii_paths = current_exe.isascii() and temp_exe.isascii()
    encoding = "ascii" if ascii_paths else "mbcs"
    try:
        with open(updater_path, "w", encoding=encoding) as fh:
            fh.write("@echo off\r\n")
            fh.write("timeout /t 2 /nobreak >nul\r\n")
            # Best-effort cleanup of a previous backup from an older update.
            fh.write(f'del /f /q "{backup_exe}" >nul 2>&1\r\n')
            # Move the running binary aside (works even while it is running),
            # then install the new one. Rename is atomic on the same volume.
            fh.write('rename "' + current_exe + '" "' + backup_name + '" >nul 2>&1\r\n')
            # Retry the copy a few times in case AV still holds a brief lock.
            fh.write("set /a tries=0\r\n")
            fh.write(":copyloop\r\n")
            fh.write(f'copy /y "{temp_exe}" "{current_exe}" >nul 2>&1\r\n')
            fh.write(f'if exist "{current_exe}" goto copied\r\n')
            fh.write("set /a tries+=1\r\n")
            fh.write("if %tries% lss 10 (timeout /t 1 /nobreak >nul & goto copyloop)\r\n")
            # If copy never succeeded, restore the backup so the app still runs.
            fh.write('if not exist "' + current_exe + '" rename "' + backup_exe + '" "' + cur_name + '" >nul 2>&1\r\n')
            fh.write(":copied\r\n")
            # PyInstaller 6.22+ treats inherited _PYI_* variables as a
            # continuation of the old onefile instance. The old process has
            # exited by the time this updater starts the replacement, so the
            # bootloader rejects the new executable with "PID not found".
            # Force a completely fresh onefile environment for the restart.
            fh.write('set "PYINSTALLER_RESET_ENVIRONMENT=1"\r\n')
            fh.write(f'start "" "{current_exe}"\r\n')
            fh.write(f'del /f /q "{backup_exe}" >nul 2>&1\r\n')
            fh.write(f'del /f /q "{temp_exe}" >nul 2>&1\r\n')
            fh.write('del /f /q "%~f0" >nul 2>&1\r\n')
    except (OSError, ValueError, UnicodeError):
        # mbcs cannot map every Unicode path — if even the ANSI fallback
        # fails to encode, give up and let the user update from the browser.
        log.warning("updater script write failed", exc_info=True)
        return False
    try:
        subprocess.Popen(["cmd", "/c", updater_path],
                         creationflags=CREATE_NO_WINDOW, close_fds=True)
        return True
    except Exception:
        return False


class PingMonitor:
    """Non-blocking, cached latency and jitter probe using a fast TCP handshake.

    Uses a TCP ``connect()`` round-trip rather than raw ICMP because ICMP needs
    administrator privileges on Windows. The connect time is a good proxy for
    network latency to a well-known anycast endpoint (Cloudflare/Google DNS by
    default), but it is *not* identical to an ICMP ping — see Known Limitations
    in the README. The user can override the target host/port from the menu.
    """
    DEFAULT_TARGETS: List[Tuple[str, int]] = [("1.1.1.1", 53), ("8.8.8.8", 53)]

    def __init__(self, host: str = "", port: int = 53) -> None:
        self.value = "--"
        self.jitter_value = "--"
        self._last = 0.0
        self._busy = False
        self._samples: List[float] = []
        self._lock = threading.Lock()
        # v2.14.0: explicit connectivity verdict. None = not measured yet,
        # True = at least one target reachable, False = every target failed
        # for OFFLINE_CONFIRM_ROUNDS consecutive probe rounds.
        self.online: Optional[bool] = None
        self._fail_rounds = 0
        self.set_target(host, port)

    def set_target(self, host: str, port: int) -> None:
        """Configure a custom ping target, or revert to the defaults when empty."""
        host = (host or "").strip()
        if host:
            try:
                port = int(port)
            except (TypeError, ValueError):
                port = 53
            self._targets: List[Tuple[str, int]] = [(host, max(1, min(65535, port)))]
        else:
            self._targets = list(self.DEFAULT_TARGETS)

    def maybe_probe(self, force: bool = False) -> None:
        now = time.monotonic()
        # Re-probe faster while offline (or suspecting it) so recovery is
        # noticed quickly without hammering the targets when healthy.
        interval = PING_RETRY_INTERVAL if self.online is False else PING_INTERVAL
        if self._busy or (not force and now - self._last < interval):
            return
        self._busy = True
        threading.Thread(target=self._probe, daemon=True).start()

    def _probe(self) -> None:
        result = "--"
        jitter_res = "--"
        sample_ms = None
        try:
            for host, port in list(self._targets):
                # v2.18.4: resolve via getaddrinfo so IPv6 literals and
                # IPv6-only hostnames work; the old AF_INET-only socket made
                # any IPv6 target look "offline". with-block closes every
                # socket even when connect() times out.
                try:
                    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
                except OSError:
                    continue
                for family, socktype, proto, _canon, sockaddr in infos:
                    try:
                        with socket.socket(family, socktype, proto) as sock:
                            sock.settimeout(0.75)
                            t0 = time.perf_counter()
                            sock.connect(sockaddr)
                            diff_ms = (time.perf_counter() - t0) * 1000.0
                            sample_ms = diff_ms
                            result = f"{diff_ms:.0f} ms"
                    except OSError:
                        continue
                    break
                if sample_ms is not None:
                    break
        finally:
            with self._lock:
                if sample_ms is not None:
                    self.online = True
                    self._fail_rounds = 0
                    self._samples.append(sample_ms)
                    if len(self._samples) > 10:
                        self._samples.pop(0)
                    if len(self._samples) >= 2:
                        diffs = [abs(self._samples[i] - self._samples[i - 1]) for i in range(1, len(self._samples))]
                        jitter_res = f"{sum(diffs) / len(diffs):.0f} ms"
                    else:
                        jitter_res = "--"
                else:
                    self._fail_rounds += 1
                    if self._fail_rounds >= OFFLINE_CONFIRM_ROUNDS:
                        self.online = False
                    if not self._samples:
                        jitter_res = "--"
                    else:
                        jitter_res = self.jitter_value

                self.value = result
                self.jitter_value = jitter_res
                self._last = time.monotonic()
                self._busy = False


def _focus_force_later(window: tk.Misc, delay_ms: int = 60) -> None:
    """Focus ``window`` after the event loop settles, safely.

    v2.18.4: the old ``after(60, lambda: self.window.focus_force())`` crashed
    with AttributeError when the popup was closed before the timer fired
    (``self.window`` had already been set to None).
    """
    def _focus() -> None:
        try:
            if window.winfo_exists():
                window.focus_force()
        except tk.TclError:
            pass
    try:
        window.after(delay_ms, _focus)
    except tk.TclError:
        pass


class Tooltip:
    """Hover flyout with live metrics, a mini speed sparkline and net info.

    Fonts scale with the system DPI (older builds used fixed size-7/9 which was
    nearly unreadable on a 150% display). The sparkline is a tiny Canvas that
    redraws from the widget's rolling 60-sample history each refresh.
    """

    def __init__(self, parent: tk.Misc) -> None:
        self.parent, self.window = parent, None
        self.value_labels: Dict[str, tk.Label] = {}
        self.spark_canvas: Optional[tk.Canvas] = None
        self.net_label: Optional[tk.Label] = None
        self.proc_label: Optional[tk.Label] = None
        self.live_label: Optional[tk.Label] = None

    @property
    def visible(self) -> bool:
        return self.window is not None and self.window.winfo_exists()

    def _scale(self, pts: int) -> int:
        """Scale a font point size by the system DPI (1.0 at 96 DPI)."""
        try:
            scale = max(1.0, float(self.parent.winfo_fpixels("1i")) / 96.0)
        except Exception:
            scale = 1.0
        return max(6, int(round(pts * scale)))

    def _metric(self, parent: tk.Misc, key: str, title: str, color: str) -> None:
        cell = tk.Frame(parent, bg=BG_SPEED_ROW, padx=7, pady=5)
        cell.pack(side="left", fill="both", expand=True, padx=(0, 3))
        tk.Label(cell, text=title, bg=BG_SPEED_ROW, fg=FG_LABEL,
                 font=(FONT_FAMILY, self._scale(7)), anchor="w").pack(anchor="w")
        label = tk.Label(cell, text="--", bg=BG_SPEED_ROW, fg=color,
                         font=(FONT_FAMILY, self._scale(9), "bold"), anchor="w")
        label.pack(anchor="w", pady=(1, 0))
        self.value_labels[key] = label

    def show(self, data: Dict[str, Any], anchor: tk.Misc) -> None:
        if self.window is not None and not self.window.winfo_exists():
            self.window, self.value_labels = None, {}
            self.spark_canvas = None
        if self.window is None:
            self.window = tk.Toplevel(self.parent)
            self.window.overrideredirect(True)
            self.window.attributes("-topmost", True)
            self.window.configure(bg=BORDER_COLOR)
            inner = tk.Frame(self.window, bg=BG_CARD, padx=9, pady=8)
            inner.pack(padx=1, pady=1)
            head = tk.Frame(inner, bg=BG_CARD)
            head.pack(fill="x", pady=(0, 7))
            tk.Label(head, text=APP_NAME, bg=BG_CARD, fg=FG_TEXT,
                     font=(FONT_FAMILY, self._scale(9), "bold")).pack(side="left")
            self.live_label = tk.Label(head, text="LIVE", bg=BG_CARD, fg=FG_DOWN,
                                       font=(FONT_FAMILY, self._scale(7), "bold"))
            self.live_label.pack(side="right")
            self.speed_row = tk.Frame(inner, bg=BG_CARD)
            self.speed_row.pack(fill="x", pady=(0, 4))
            self._metric(self.speed_row, "down", "DOWNLOAD", FG_DOWN)
            self._metric(self.speed_row, "up", "UPLOAD", FG_UP)
            # Sparkline (mini line chart of the last 60s of download speed).
            spark_holder = tk.Frame(inner, bg=BG_SPEED_ROW, padx=4, pady=4)
            spark_holder.pack(fill="x", pady=(0, 4))
            tk.Label(spark_holder, text="speed (last 60s)", bg=BG_SPEED_ROW,
                     fg=FG_LABEL, font=(FONT_FAMILY, self._scale(7)),
                     anchor="w").pack(anchor="w")
            self.spark_canvas = tk.Canvas(spark_holder, bg=BG_SPEED_ROW,
                                          highlightthickness=0, bd=0,
                                          width=SPARKLINE_WIDTH,
                                          height=SPARKLINE_HEIGHT)
            self.spark_canvas.pack(fill="x", pady=(2, 0))
            self.system_row = tk.Frame(inner, bg=BG_CARD)
            self.system_row.pack(fill="x", pady=(0, 4))
            self._metric(self.system_row, "cpu", "CPU", FG_CPU)
            self._metric(self.system_row, "ram", "RAM", FG_RAM)
            self._metric(self.system_row, "ping", "PING", FG_DIM)
            self._metric(self.system_row, "jitter", "JITTER", FG_DIM)
            self.net_row = tk.Frame(inner, bg=BG_CARD)
            self.net_row.pack(fill="x", pady=(0, 5))
            self._metric(self.net_row, "local_ip", "LOCAL IP", FG_TEXT)
            self._metric(self.net_row, "public_ip", "PUBLIC IP", FG_TEXT)
            self._metric(self.net_row, "status", "STATUS", FG_TEXT)
            # Network info row (Wi-Fi signal).
            self.net_label = tk.Label(inner, text="", bg=BG_CARD, fg=FG_DIM,
                                      font=(FONT_FAMILY, self._scale(7)),
                                      anchor="w", justify="left")
            self.net_label.pack(fill="x", pady=(0, 4))
            sep = tk.Frame(inner, height=1, bg=BORDER_SOFT)
            sep.pack(fill="x", pady=(2, 6))
            # Per-process speed row (top apps by sampled bandwidth).
            self.proc_label = tk.Label(inner, text="", bg=BG_CARD, fg=FG_TEXT,
                                       font=("Consolas", self._scale(8)),
                                       anchor="w", justify="left")
            self.proc_label.pack(fill="x", pady=(0, 4))
            foot = tk.Frame(inner, bg=BG_CARD)
            foot.pack(fill="x")
            self.foot = tk.Label(foot, text="", bg=BG_CARD, fg=FG_LABEL,
                                 font=(FONT_FAMILY, self._scale(7)), anchor="w")
            self.foot.pack(side="left")
            self.hint = tk.Label(foot, text="right-click: settings", bg=BG_CARD,
                                 fg=FG_LABEL, font=(FONT_FAMILY, self._scale(7)),
                                 anchor="e")
            self.hint.pack(side="right")
        for key, value in data.items():
            if not isinstance(value, str):
                continue
            label = self.value_labels.get(key)
            if label is not None:
                label.config(text=value)
        # v2.14.0: the LIVE badge mirrors the explicit connection verdict.
        live = data.get("_live")
        if (isinstance(live, tuple) and len(live) == 2
                and self.live_label is not None):
            self.live_label.config(text=str(live[0]), fg=str(live[1]))
        self.foot.config(text=f"{data.get('adapter','')}  ·  {data.get('session','')}")
        # Redraw the sparkline from the rolling history (passed in _spark).
        if self.spark_canvas is not None:
            self._draw_sparkline(data.get("_spark"))
        if self.net_label is not None:
            self.net_label.config(text=data.get("_net", ""))
        if self.proc_label is not None:
            self.proc_label.config(text=data.get("_proc", ""))
        try:
            self._place(anchor)
        except tk.TclError:
            self.hide()

    def _draw_sparkline(self, spark: Any) -> None:
        """Render a 2-line mini chart (download + upload) onto the tooltip canvas."""
        c = self.spark_canvas
        if c is None or not isinstance(spark, tuple) or len(spark) != 2:
            return
        down, up = spark
        c.delete("spark")
        w = int(c.winfo_width() or SPARKLINE_WIDTH)
        h = int(c.winfo_height() or SPARKLINE_HEIGHT)
        peak = max([1.0] + list(down) + list(up))
        n = max(len(down), len(up))
        if n < 2:
            return

        def pts(series: List[float]) -> List[Tuple[float, float]]:
            out = []
            for i, v in enumerate(series):
                x = (i / (n - 1)) * w
                y = h - (max(0.0, v) / peak) * (h - 2) - 1
                out.append((x, y))
            return out

        c.create_line(pts(down), fill=FG_DOWN, width=1, tags="spark", smooth=True)
        c.create_line(pts(up), fill=FG_UP, width=1, tags="spark", smooth=True)

    def _place(self, anchor: tk.Misc) -> None:
        if self.window is None:
            return
        self.window.update_idletasks()
        w, h = self.window.winfo_width(), self.window.winfo_height()
        ax, ay = anchor.winfo_rootx(), anchor.winfo_rooty()
        aw, ah = anchor.winfo_width(), anchor.winfo_height()
        area = monitor_work_area(ax + aw // 2, ay + ah // 2)
        if area:
            left, top, right, bottom = area
            x = max(left + 6, min(ax + aw - w, right - w - 6))
            y = ay - h - 8
            if y < top + 6:
                y = min(ay + ah + 8, bottom - h - 6)
        else:
            x, y = ax + aw - w, max(4, ay - h - 8)
        self.window.geometry(f"+{int(x)}+{int(y)}")

    def hide(self) -> None:
        if self.window is not None:
            try: self.window.destroy()
            except tk.TclError: pass
        self.window = None
        self.value_labels = {}


class AppUsageDashboard:
    """Live flyout dashboard of per-app download/upload traffic.

    v2.15.0: the old dashboard only listed connection counts, refreshed every
    2.5 s — the user never saw live upload/download amounts per app. It now
    shows name / live ↓ rate / live ↑ rate / session total in themed colors,
    refreshed every second from the widget's sampled per-app IO deltas, with
    a LIVE badge that flips to OFFLINE with the connection state.
    """

    #: Column layout (monospace): name, live download, live upload,
    #: session total, active connections — each its own colored label.
    COLUMNS: Tuple[Tuple[str, int, str, str], ...] = (
        ("name", 20, "w", "FG_TEXT"),
        ("down", 13, "e", "FG_DOWN"),
        ("up", 13, "e", "FG_UP"),
        ("session", 10, "e", "FG_DIM"),
        ("conns", 6, "e", "FG_LABEL"),
    )

    def __init__(self, parent: tk.Misc, widget: "SpeedWidget") -> None:
        self.parent = parent
        self.widget = widget
        self.window: Optional[tk.Toplevel] = None
        self._timer: Optional[str] = None
        self._rows: List[Tuple[tk.Frame, List[tk.Label]]] = []
        self._last_values: Optional[List[Tuple[str, ...]]] = None

    def close(self) -> None:
        if self._timer is not None:
            try: self.parent.after_cancel(self._timer)
            except Exception: pass
            self._timer = None
        if self.window is not None:
            try: self.window.destroy()
            except tk.TclError: pass
            self.window = None

    def show(self, x: int, y: int) -> None:
        self.close()
        self.widget.scanner.maybe_scan(force=True)
        self.window = tk.Toplevel(self.parent)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.configure(bg=BORDER_COLOR)

        inner = tk.Frame(self.window, bg=BG_CARD, padx=10, pady=8)
        inner.pack(padx=1, pady=1)

        # Header: title + LIVE badge + close button.
        head = tk.Frame(inner, bg=BG_CARD)
        head.pack(fill="x", pady=(0, 6))
        tk.Label(head, text="App Network Usage", bg=BG_CARD, fg=FG_TEXT,
                 font=(FONT_FAMILY, 9, "bold")).pack(side="left")
        self._live_label = tk.Label(head, text="\u25cf LIVE", bg=BG_CARD, fg=FG_OK,
                                    font=(FONT_FAMILY, 7, "bold"))
        self._live_label.pack(side="left", padx=(8, 0))
        close_btn = tk.Label(head, text="\u2715", bg=BG_CARD, fg=FG_LABEL,
                             font=(FONT_FAMILY, 9, "bold"), cursor="hand2")
        close_btn.pack(side="right")
        close_btn.bind("<Button-1>", lambda _e: self.close())

        desc = tk.Label(inner, text="live download / upload per app (sampled I/O), updates every second:",
                        bg=BG_CARD, fg=FG_LABEL, font=(FONT_FAMILY, 7), anchor="w")
        desc.pack(fill="x", pady=(0, 4))

        self.list_frame = tk.Frame(inner, bg=BG_SPEED_ROW, padx=8, pady=6)
        self.list_frame.pack(fill="both", expand=True)
        # Column header, same widths as the data rows.
        header = tk.Frame(self.list_frame, bg=BG_SPEED_ROW)
        header.pack(fill="x", pady=(0, 2))
        for key, width, anchor, _color in self.COLUMNS:
            text = {"name": "PROCESS", "down": "\u2193 DOWNLOAD",
                    "up": "\u2191 UPLOAD", "session": "SESSION",
                    "conns": ""}[key]
            tk.Label(header, text=text, bg=BG_SPEED_ROW, fg=FG_LABEL,
                     font=("Consolas", 8, "bold"), width=width,
                     anchor=anchor).pack(side="left", padx=(0, 2))
        self._status_label = tk.Label(self.list_frame, text="", bg=BG_SPEED_ROW,
                                      fg=FG_LABEL, font=("Consolas", 8), anchor="w")
        self._rows = []
        self._last_values = None

        self._refresh_list()

        self.window.bind("<Escape>", lambda _e: self.close())
        self.window.bind("<FocusOut>", lambda _e: self._deferred_close())
        self.window.update_idletasks()
        ww, wh = self.window.winfo_width(), self.window.winfo_height()
        area = monitor_work_area(x, y)
        if area:
            left, top, right, bottom = area
            x = max(left + 6, min(x, right - ww - 6))
            y = max(top + 6, min(y, bottom - wh - 6))
        self.window.geometry(f"+{x}+{y}")
        self.window.focus_force()

        # Auto refresh while open — every second, so the numbers feel live.
        self._schedule_refresh()

    def _deferred_close(self) -> None:
        if self.window is None or not self.window.winfo_exists():
            return
        try:
            self.window.after(200, self.close)
        except tk.TclError:
            self.close()

    def _schedule_refresh(self) -> None:
        if self.window is not None and self.window.winfo_exists():
            self._timer = self.parent.after(1000, self._tick_refresh)

    def _tick_refresh(self) -> None:
        # Throttled connection scan (PROCESS_SCAN_INTERVAL); the live byte
        # rates come from the widget's own per-second IO sampling.
        self.widget.scanner.maybe_scan()
        self._refresh_list()
        self._schedule_refresh()

    def _row_values(self) -> Optional[List[Tuple[str, ...]]]:
        """Live per-app cell texts, or None when no app has traffic."""
        rows = self.widget.proc_rows()
        if not rows:
            return None
        out = []
        for name, down_bps, up_bps, total_bytes, conns in rows:
            out.append((shorten(name, 20),
                        f"\u2193 {format_speed_live(down_bps)}",
                        f"\u2191 {format_speed_live(up_bps)}",
                        format_bytes(total_bytes),
                        f"{conns}c" if conns else ""))
        return out

    def _make_row(self) -> Tuple[tk.Frame, List[tk.Label]]:
        frame = tk.Frame(self.list_frame, bg=BG_SPEED_ROW)
        labels: List[tk.Label] = []
        for _key, width, anchor, _color_key in self.COLUMNS:
            label = tk.Label(frame, text="", bg=BG_SPEED_ROW, fg=FG_TEXT,
                             font=("Consolas", 8), width=width, anchor=anchor)
            label.pack(side="left", padx=(0, 2))
            labels.append(label)
        return frame, labels

    def _column_colors(self) -> List[str]:
        """Resolve column colors at call time so a theme switch applies live."""
        return [globals().get(color_key, FG_TEXT)
                for _key, _width, _anchor, color_key in self.COLUMNS]

    def _refresh_list(self) -> None:
        """Reuse row widgets: rebuilding them every second flickered and
        churned objects. Only the cell texts (and the LIVE badge) change."""
        if self.window is None or not self.window.winfo_exists():
            return
        live = getattr(self.widget, "_conn_state", "unknown")
        try:
            self._live_label.config(
                text="\u25cf LIVE" if live != "offline" else "\u25cf OFFLINE",
                fg=FG_OK if live != "offline" else FG_OFF)
        except tk.TclError:
            pass
        values = self._row_values()
        if values == self._last_values and values is not None:
            return
        self._last_values = values
        colors = self._column_colors()
        if values is None:
            for frame, _labels in self._rows:
                frame.pack_forget()
            status = self.widget.scanner.status
            if not status:
                # The connection scan succeeded and found holders, but no app
                # showed sampled I/O deltas in the last second — reporting
                # "no active connections" here was simply wrong.
                status = "no sampled traffic in the last second"
            self._status_label.config(text=f"  {status}")
            if not self._status_label.winfo_ismapped():
                self._status_label.pack(fill="x", pady=1)
            return
        self._status_label.pack_forget()
        while len(self._rows) < len(values):
            self._rows.append(self._make_row())
        for index, (frame, labels) in enumerate(self._rows):
            if index < len(values):
                for label, text, color in zip(labels, values[index], colors):
                    label.config(text=text, fg=color)
                if not frame.winfo_ismapped():
                    frame.pack(fill="x", pady=1)
            else:
                frame.pack_forget()


class ModernContextPanel:
    def __init__(self, widget: "SpeedWidget") -> None:
        self.widget = widget
        self.window: Optional[tk.Toplevel] = None
        self.dashboard: Optional[AppUsageDashboard] = None

    def close(self) -> None:
        if self.dashboard is not None:
            self.dashboard.close()
        self._close()

    def _close(self) -> None:
        if self.window is not None:
            try: self.window.destroy()
            except tk.TclError: pass
            self.window = None

    def _row(self, parent: tk.Misc, title: str, value: str, command: Callable[[], None],
             accent: Optional[str] = None) -> None:
        row = tk.Frame(parent, bg=BG_CARD, cursor="hand2")
        row.pack(fill="x", pady=1)
        tk.Label(row, text=title, bg=BG_CARD, fg=accent or FG_TEXT,
                 font=(FONT_FAMILY, 8), anchor="w").pack(side="left", padx=8, pady=5)
        tk.Label(row, text=value, bg=BG_CARD, fg=FG_LABEL,
                 font=(FONT_FAMILY, 7), anchor="e").pack(side="right", padx=8)
        def paint(color: str) -> None:
            row.config(bg=color)
            for child in row.winfo_children():
                try:
                    child.config(bg=color)
                except tk.TclError:
                    pass

        for item in (row, *row.winfo_children()):
            item.bind("<Button-1>", lambda _e: (self._close(), command()))
            item.bind("<Enter>", lambda _e: paint(BG_SPEED_ROW))
            item.bind("<Leave>", lambda _e: paint(BG_CARD))

    def _deferred_close(self) -> None:
        if self.window is None or not self.window.winfo_exists():
            return
        try:
            self.window.after(140, self._close)
        except tk.TclError:
            self._close()

    def _open_dashboard(self, x: int, y: int) -> None:
        if self.dashboard is None:
            self.dashboard = AppUsageDashboard(self.widget.root, self.widget)
        self.dashboard.show(x, y)

    def _open_github(self) -> None:
        webbrowser.open_new_tab("https://github.com/raali09/NetSpeedTray")

    def show(self, x: int, y: int) -> None:
        self._close()
        w = self.widget
        self.window = tk.Toplevel(w.root)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.configure(bg=BORDER_COLOR)

        inner = tk.Frame(self.window, bg=BG_CARD, padx=6, pady=7)
        inner.pack(padx=1, pady=1)

        # Header with App Name and Version
        head = tk.Frame(inner, bg=BG_CARD)
        head.pack(fill="x", padx=8, pady=(2, 4))
        tk.Label(head, text=APP_NAME, bg=BG_CARD, fg=FG_TEXT,
                 font=(FONT_FAMILY, 9, "bold")).pack(side="left")
        tk.Label(head, text=f"v{APP_VERSION}", bg=BG_CARD, fg=FG_LABEL,
                 font=(FONT_FAMILY, 7)).pack(side="right")

        # Developer badge card (Ali Rahmani - github.com/raali09)
        dev_frame = tk.Frame(inner, bg=BG_SPEED_ROW, cursor="hand2", padx=8, pady=5)
        dev_frame.pack(fill="x", padx=4, pady=(2, 6))
        tk.Label(dev_frame, text="Developer: Ali Rahmani", bg=BG_SPEED_ROW, fg=FG_DOWN,
                 font=(FONT_FAMILY, 8, "bold"), anchor="w").pack(anchor="w")
        tk.Label(dev_frame, text="  github.com/raali09", bg=BG_SPEED_ROW, fg=FG_DIM,
                 font=(FONT_FAMILY, 7), anchor="w").pack(anchor="w", pady=(1, 0))
        def paint_dev(color: str) -> None:
            dev_frame.config(bg=color)
            for child in dev_frame.winfo_children():
                try:
                    child.config(bg=color)
                except tk.TclError:
                    pass

        for item in (dev_frame, *dev_frame.winfo_children()):
            item.bind("<Button-1>", lambda _e: (self._close(), self._open_github()))
            item.bind("<Enter>", lambda _e: paint_dev(BG_HOVER))
            item.bind("<Leave>", lambda _e: paint_dev(BG_SPEED_ROW))

        # Features & Settings Rows
        # v2.18.1: plain text instead of the emoji — Tk renders colour emoji
        # as monochrome (or tofu) on many Windows font stacks.
        self._row(inner, "App Network Usage", "Open", lambda: self._open_dashboard(x, y), accent=FG_DOWN)
        self._row(inner, "Lock position", "ON" if w.locked else "OFF", w.toggle_lock)
        self._row(inner, "Show CPU / RAM", "ON" if w.sysload_var.get() else "OFF",
                  lambda: (w.sysload_var.set(not w.sysload_var.get()), w._on_toggle_sysload()))
        self._row(inner, "Compact taskbar mode", "ON" if w.compact_var.get() else "OFF",
                  lambda: (w.compact_var.set(not w.compact_var.get()), w._on_toggle_compact()))
        self._row(inner, "Theme", w.theme_key.capitalize(),
                  lambda: w.theme_menu.post(x, y))
        # v2.18.2: "Corner style", "Set ping target" and "Alert threshold"
        # existed only on the classic tk.Menu, which is never posted (the
        # right-click path opens ModernContextPanel exclusively) — three
        # documented settings were unreachable from the UI. They are now
        # rows here, alongside Theme / Font size / Network adapter which
        # already exposed their submenus the same way.
        self._row(inner, "Corner style", w.corner_radius_key.capitalize(),
                  lambda: w.corner_menu.post(x, y))
        self._row(inner, "Auto-hide when idle", "ON" if w.autohide_var.get() else "OFF",
                  lambda: (w.autohide_var.set(not w.autohide_var.get()), w._on_toggle_autohide()))
        self._row(inner, "Start with Windows", "ON" if is_autostart_enabled() else "OFF",
                  lambda: (w.autostart_var.set(not is_autostart_enabled()), w._on_toggle_autostart()))
        self._row(inner, "Snap to Taskbar", "ON" if w.snap_var.get() else "OFF",
                  lambda: (w.snap_var.set(not w.snap_var.get()), w._on_toggle_snap()))
        self._row(inner, "Font size", w.font_size_key.capitalize(),
                  lambda: w.font_menu.post(x, y))
        self._row(inner, "Network adapter", shorten(w.adapter if w.adapter != ALL_ADAPTERS else "All adapters", 18),
                  lambda: w.adapter_menu.post(x, y))
        self._row(inner, "Transparency", f"{int(w.opacity * 100)}%", w._open_opacity_popup)
        # v2.18.2: the two remaining classic-menu-only settings, surfaced here.
        ping_host = str(w.config.get("ping_host", ""))
        if ping_host:
            ping_value = shorten(f"{ping_host}:{w.config.get('ping_port', 53)}", 18)
        else:
            ping_value = "Default (DNS)"
        self._row(inner, "Set ping target", ping_value, w._set_ping_target)
        alert_mbps = float(w.config.get("alert_mbps", 0.0))
        self._row(inner, "Alert threshold",
                  "Off" if alert_mbps == 0 else f"above {alert_mbps:g} MB/s",
                  lambda: w.alert_menu.post(x, y))

        sep = tk.Frame(inner, height=1, bg=BORDER_SOFT)
        sep.pack(fill="x", padx=6, pady=5)

        self._row(inner, "Reset position", "", w.reset_position)
        self._row(inner, "Reset today's totals",
                  format_bytes(w.totals.daily_down + w.totals.daily_up), w.reset_totals)
        self._row(inner, "Check for updates", "", w._check_for_updates_manual)
        self._row(inner, "Exit", "", w.quit)

        self.window.bind("<Escape>", lambda _e: self._close())
        self.window.bind("<FocusOut>", lambda _e: self._deferred_close())
        self.window.update_idletasks()
        area = monitor_work_area(x, y)
        ww, wh = self.window.winfo_width(), self.window.winfo_height()
        if area:
            left, top, right, bottom = area
            x = max(left + 5, min(x, right - ww - 5))
            y = max(top + 5, min(y, bottom - wh - 5))
        self.window.geometry(f"+{x}+{y}")
        self.window.focus_force()

class OpacityPopup:
    def __init__(self, parent: tk.Misc, widget: "SpeedWidget") -> None:
        self.parent = parent
        self.widget = widget
        self.window: Optional[tk.Toplevel] = None
        self.scale: Optional[tk.Scale] = None
        self.value_label: Optional[tk.Label] = None
        self.fill_bar: Optional[tk.Frame] = None
        self.var: Optional[tk.DoubleVar] = None
        self._original_opacity: float = widget.opacity

    @property
    def visible(self) -> bool:
        return self.window is not None and self.window.winfo_exists()

    def toggle(self) -> None:
        if self.visible:
            self.close()
            return
        self._original_opacity = self.widget.opacity
        self._build()
        self._place()

    def _build(self) -> None:
        self.window = tk.Toplevel(self.parent)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.configure(bg=BORDER_COLOR)
        inner = tk.Frame(self.window, bg=BG_CARD, padx=12, pady=10)
        inner.pack(padx=1, pady=1)

        head_row = tk.Frame(inner, bg=BG_CARD)
        head_row.pack(fill="x", pady=(0, 6))
        tk.Label(head_row, text="Background transparency", bg=BG_CARD, fg=FG_TEXT,
                 font=(FONT_FAMILY, 9, "bold")).pack(side="left")
        pct = int(round(self.widget.opacity * 100))
        self.value_label = tk.Label(head_row, text=f"{pct}%", bg=BG_CARD, fg=FG_DOWN,
                                    font=(FONT_FAMILY, 9, "bold"))
        self.value_label.pack(side="right")

        track_holder = tk.Frame(inner, bg=BG_SPEED_ROW, height=8, bd=0, relief="flat")
        track_holder.pack(fill="x", pady=(2, 2))
        track_holder.pack_propagate(False)
        self.fill_bar = tk.Frame(track_holder, bg=FG_DOWN, width=int(180 * self.widget.opacity))
        self.fill_bar.pack(side="left", fill="y")

        # The DoubleVar must be referenced; an inline one gets garbage collected.
        self.var = tk.DoubleVar(value=self.widget.opacity)
        self.scale = tk.Scale(inner, from_=MIN_OPACITY, to=MAX_OPACITY,
                             resolution=0.01, orient="horizontal",
                             variable=self.var,
                             bg=BG_CARD, fg=FG_TEXT, troughcolor=BG_SPEED_ROW,
                             highlightthickness=0, bd=0,
                             activebackground=BG_SPEED_ROW,
                             font=(FONT_FAMILY, 8), sliderrelief="flat",
                             length=180, showvalue=False, command=self._on_change)
        self.scale.pack(fill="x")

        hint = tk.Label(inner, text="drag left = more transparent  ·  right = more solid",
                        bg=BG_CARD, fg=FG_LABEL, font=(FONT_FAMILY, 7), anchor="w")
        hint.pack(fill="x", pady=(4, 0))

        btn_row = tk.Frame(inner, bg=BG_CARD)
        btn_row.pack(fill="x", pady=(8, 0))
        tk.Button(btn_row, text="done", bg=BG_SPEED_ROW, fg=FG_TEXT,
                  activebackground=BG_CARD, activeforeground=FG_TEXT,
                  font=(FONT_FAMILY, 8, "bold"), bd=0, relief="flat",
                  cursor="hand2", padx=12, pady=3, command=self.close).pack(side="left")
        tk.Button(btn_row, text="cancel", bg=BG_CARD, fg=FG_LABEL,
                  activebackground=BG_SPEED_ROW, activeforeground=FG_TEXT,
                  font=(FONT_FAMILY, 8), bd=0, relief="flat",
                  cursor="hand2", padx=10, pady=3,
                  command=self._cancel).pack(side="right")

        for w in (self.window, inner, head_row):
            w.bind("<Button-3>", lambda _e: self.close())
        self.window.bind("<Escape>", lambda _e: self.close())
        self.window.bind("<FocusOut>", lambda _e: self._maybe_close_on_focus_loss())
        _focus_force_later(self.window)

    def _place(self) -> None:
        if self.window is None:
            return
        self.window.update_idletasks()
        w = self.window.winfo_width()
        h = self.window.winfo_height()
        rx = self.widget.root.winfo_x()
        ry = self.widget.root.winfo_y()
        rw = self.widget.root.winfo_width()
        rh = self.widget.root.winfo_height()
        x = rx + rw - w
        y = ry + rh + 6
        area = monitor_work_area(rx + rw // 2, ry + rh // 2)
        if area:
            left, top, right, bottom = area
            x = max(left + 4, min(x, right - w - 4))
            if y + h > bottom - 4:
                y = max(top + 4, ry - h - 6)
        self.window.geometry(f"+{int(x)}+{int(y)}")

    def _on_change(self, _value: str) -> None:
        if self.scale is None:
            return
        value = float(self.scale.get())
        self.widget.set_opacity(value)
        if self.value_label is not None:
            self.value_label.config(text=f"{int(round(value * 100))}%")
        if self.fill_bar is not None:
            self.fill_bar.config(width=max(1, int(180 * value)))

    def _maybe_close_on_focus_loss(self) -> None:
        if self.window is None or self.scale is None:
            return
        self.window.after(200, self._delayed_close_check)

    def _delayed_close_check(self) -> None:
        if self.window is None or not self.window.winfo_exists():
            return
        try:
            focused = self.window.focus_get()
        except tk.TclError:
            focused = None
        if focused is None:
            self.close()

    def _cancel(self) -> None:
        self.widget.set_opacity(self._original_opacity)
        self.close()

    def close(self) -> None:
        if self.window is not None:
            try:
                self.window.destroy()
            except tk.TclError:
                pass
            self.window = None
        self.widget.flush_config()
        self.scale = None
        self.value_label = None
        self.fill_bar = None
        self.var = None


class UpdateDialog:
    def __init__(self, parent: tk.Misc, widget: "SpeedWidget",
                 latest_data: Dict[str, Any], current_version: str) -> None:
        self.parent = parent
        self.widget = widget
        self.latest_data = latest_data
        self.current_version = current_version
        self.window: Optional[tk.Toplevel] = None

    def show(self) -> None:
        latest_version = UpdateChecker.latest_version(self.latest_data)
        is_newer = UpdateChecker.is_newer(latest_version, self.current_version)
        title_text = "Update available" if is_newer else "You're up to date"
        self.window = tk.Toplevel(self.parent)
        self.window.title(title_text)
        self.window.attributes("-topmost", True)
        self.window.configure(bg=BG_CARD)
        self.window.resizable(False, False)
        container = tk.Frame(self.window, bg=BG_CARD, padx=18, pady=16)
        container.pack()
        tk.Label(container, text=title_text, bg=BG_CARD, fg=FG_TEXT,
                 font=(FONT_FAMILY, 11, "bold"), anchor="w").pack(fill="x", pady=(0, 8))
        info_lines = [f"Current version : {self.current_version}",
                      f"Latest version  : {latest_version}"]
        if not is_newer:
            info_lines.append("")
            info_lines.append("No newer release is available.")
        tk.Label(container, text="\n".join(info_lines), bg=BG_CARD, fg=FG_DIM,
                 font=(FONT_FAMILY, 9), justify="left", anchor="w").pack(fill="x", pady=(0, 10))
        body = self.latest_data.get("body") or ""
        if body:
            preview = body if len(body) <= 600 else body[:600] + "\u2026"
            tk.Label(container, text=preview, bg=BG_CARD, fg=FG_TEXT,
                     font=(FONT_FAMILY, 9), justify="left", anchor="w",
                     wraplength=360).pack(fill="x", pady=(0, 10))
        btns = tk.Frame(container, bg=BG_CARD)
        btns.pack(fill="x")
        if is_newer:
            tk.Button(btns, text="Update now", bg=BG_SPEED_ROW, fg=FG_TEXT,
                      activebackground=BG_CARD, activeforeground=FG_TEXT,
                      font=(FONT_FAMILY, 9, "bold"), bd=0, relief="flat",
                      cursor="hand2", padx=14, pady=5,
                      command=self._do_update).pack(side="left")
            tk.Button(btns, text="Open in browser", bg=BG_CARD, fg=FG_DIM,
                      activebackground=BG_SPEED_ROW, activeforeground=FG_TEXT,
                      font=(FONT_FAMILY, 9), bd=0, relief="flat",
                      cursor="hand2", padx=10, pady=5,
                      command=self._open_browser).pack(side="left", padx=(8, 0))
        else:
            tk.Button(btns, text="OK", bg=BG_SPEED_ROW, fg=FG_TEXT,
                      activebackground=BG_CARD, activeforeground=FG_TEXT,
                      font=(FONT_FAMILY, 9, "bold"), bd=0, relief="flat",
                      cursor="hand2", padx=18, pady=5,
                      command=self.close).pack(side="left")
            tk.Button(btns, text="Open in browser", bg=BG_CARD, fg=FG_DIM,
                      activebackground=BG_SPEED_ROW, activeforeground=FG_TEXT,
                      font=(FONT_FAMILY, 9), bd=0, relief="flat",
                      cursor="hand2", padx=10, pady=5,
                      command=self._open_browser).pack(side="left", padx=(8, 0))
        tk.Button(btns, text="Close", bg=BG_CARD, fg=FG_LABEL,
                  activebackground=BG_SPEED_ROW, activeforeground=FG_TEXT,
                  font=(FONT_FAMILY, 9), bd=0, relief="flat",
                  cursor="hand2", padx=12, pady=5,
                  command=self.close).pack(side="right")
        self.window.bind("<Escape>", lambda _e: self.close())
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        _focus_force_later(self.window)
        self._center()

    def _center(self) -> None:
        if self.window is None:
            return
        self.window.update_idletasks()
        w = self.window.winfo_width()
        h = self.window.winfo_height()
        sw = self.window.winfo_screenwidth()
        sh = self.window.winfo_screenheight()
        x = (sw - w) // 2
        y = (sh - h) // 2
        self.window.geometry(f"+{max(0, x)}+{max(0, y)}")

    def _do_update(self) -> None:
        asset = UpdateChecker.find_exe_asset(self.latest_data)
        if asset is None or not getattr(sys, "frozen", False):
            self._open_browser()
            self.close()
            return
        name, url = asset
        temp_dir = tempfile.gettempdir()
        temp_path = os.path.join(temp_dir, f"{APP_NAME}_update_{name}")
        self._show_progress(f"Downloading {name}\u2026")

        def worker() -> None:
            ok = download_update(url, temp_path)
            if self.widget._closing:
                return
            # v2.18.1/v2.18.4: hop back to the UI thread through the
            # widget's thread-safe queue. This worker used to call
            # window.after() directly and then winfo_exists() — both are Tk
            # calls and must never run off the main thread; the window
            # existence check happens inside _after_download on the UI thread.
            self.widget._safe_after(lambda: self._after_download(ok, temp_path))

        threading.Thread(target=worker, daemon=True).start()

    def _show_progress(self, text: str) -> None:
        if self.window is None:
            return
        for child in list(self.window.winfo_children()):
            child.destroy()
        container = tk.Frame(self.window, bg=BG_CARD, padx=18, pady=16)
        container.pack()
        tk.Label(container, text=text, bg=BG_CARD, fg=FG_TEXT,
                 font=(FONT_FAMILY, 10, "bold")).pack(pady=10)
        tk.Label(container, text="please wait\u2026", bg=BG_CARD, fg=FG_DIM,
                 font=(FONT_FAMILY, 9)).pack()
        self.window.update_idletasks()
        self._center()

    def _after_download(self, ok: bool, temp_path: str) -> None:
        if self.window is None or not self.window.winfo_exists():
            return
        if not ok:
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except OSError:
                pass
            self._show_error("Download failed. Please try again from the browser.")
            return
        self.close()
        if install_update(temp_path):
            self.widget.quit()
        else:
            self._open_browser()

    def _show_error(self, text: str) -> None:
        if self.window is None:
            return
        for child in list(self.window.winfo_children()):
            child.destroy()
        container = tk.Frame(self.window, bg=BG_CARD, padx=18, pady=16)
        container.pack()
        tk.Label(container, text=text, bg=BG_CARD, fg=FG_ALERT,
                 font=(FONT_FAMILY, 9), wraplength=320, justify="left").pack(pady=10)
        tk.Button(container, text="Close", bg=BG_SPEED_ROW, fg=FG_TEXT,
                  font=(FONT_FAMILY, 9, "bold"), bd=0, relief="flat",
                  cursor="hand2", padx=14, pady=4, command=self.close).pack()
        self.window.update_idletasks()
        self._center()

    def _open_browser(self) -> None:
        url = self.latest_data.get("html_url") or GITHUB_RELEASES_URL
        try:
            webbrowser.open(url)
        except Exception:
            pass

    def close(self) -> None:
        if self.window is not None:
            try:
                self.window.destroy()
            except tk.TclError:
                pass
            self.window = None


class SpeedWidget:
    def __init__(self) -> None:
        self.config = Config()
        self.config.migrate()
        self.locked = bool(self.config.get("locked", False))
        self.compact = bool(self.config.get("compact", False))
        self.font_size_key = str(self.config.get("font_size", DEFAULT_FONT_SIZE))
        if self.font_size_key not in FONT_SIZE_PROFILES:
            self.font_size_key = DEFAULT_FONT_SIZE
        self._apply_font_profile(self.font_size_key)
        self.opacity = float(self.config.get("opacity", DEFAULT_OPACITY))
        self.adapter = str(self.config.get("adapter", ALL_ADAPTERS))
        self.adapters = list_adapters()
        if self.adapter != ALL_ADAPTERS and self.adapter not in self.adapters:
            self.adapter = ALL_ADAPTERS
            self.config.set("adapter", ALL_ADAPTERS, save=True)
        # Corner-radius appearance choice (v2.7.0). The numeric CORNER_RADIUS
        # constant is recomputed from this key whenever the user changes it.
        self.corner_radius_key = str(self.config.get("corner_radius", DEFAULT_CORNER_RADIUS))
        if self.corner_radius_key not in CORNER_RADIUS_CHOICES:
            self.corner_radius_key = DEFAULT_CORNER_RADIUS

        self.monitor, self.totals = SpeedMonitor(self.adapter), TotalsTracker(self.config)
        self.sysload, self.scanner = SystemLoad(), ProcessScanner()
        self.ping = PingMonitor(str(self.config.get("ping_host", "")),
                                int(self.config.get("ping_port", 53) or 53))
        self.update_checker = UpdateChecker()
        # Resolve the connection verdict quickly after start-up.
        self.ping.maybe_probe(force=True)
        # Sparkline: rolling 60-sample window of download/upload speeds (bytes/s).
        self._spark_down: List[float] = [0.0] * SPARKLINE_SAMPLES
        self._spark_up: List[float] = [0.0] * SPARKLINE_SAMPLES
        # Network info cache (local/public IP, Wi-Fi signal) refreshed lazily.
        self._net_info: Dict[str, str] = {"local_ip": "--", "public_ip": "--", "wifi": "--"}
        self._net_info_last: float = 0.0
        # Per-process speed sampling (best-effort, sampled, not exact).
        self._proc_speed: Dict[str, Tuple[int, int]] = {}  # name -> (down_bps, up_bps)
        self._proc_total: Dict[str, Tuple[int, int]] = {}  # name -> (down_bytes, up_bytes) session totals
        self._proc_io_last: Dict[int, Tuple[int, int]] = {}  # pid -> (last_recv_bytes, last_sent_bytes)
        self._proc_speed_last = 0.0
        # v2.18.1: the per-app IO scan runs on a worker thread; the UI thread
        # only ever reads lock-protected snapshots (see _maybe_sample_proc_speed).
        self._proc_lock = threading.Lock()
        self._proc_busy = False
        self.last_down = self.last_up = 0.0
        self._idle_ticks, self._faded, self._closing = 0, False, False
        self._hovered = False
        # Worker threads never touch Tk directly: they enqueue callbacks here
        # and the UI thread drains the queue every UI_QUEUE_POLL_MS.
        self._ui_queue: "queue.Queue[Tuple[Callable[[], None], int]]" = queue.Queue()
        self._ui_queue_after_id = None
        self._last_system_sample = 0.0
        self._taskbar_docked = False
        self._current_owner_tray: Any = None
        self._last_raise = 0.0
        self._last_tooltip_refresh = 0.0
        self._last_adapter_refresh = time.monotonic()
        self._last_taskbar_probe = 0.0
        self._cached_taskbar: Optional[Tuple[int, int, int, int]] = None
        self._drag_offset: Optional[Tuple[int, int]] = None
        self._after_id = self._tip_after_id = self._hide_after_id = None
        self._flash_after_id = self._save_after_id = None
        self._zorder_after_id = None
        # Adaptive z-order bookkeeping. _zorder_busy tracks the last time we had
        # to fight for z-order; once quiet for ZORDER_IDLE_GRACE we throttle.
        self._zorder_last_active = time.monotonic()
        self._lock_flash = False
        self._high_contrast = False
        self._alert_bps = float(self.config.get("alert_mbps", 0.0)) * 1024.0 * 1024.0
        # v2.14.0 themes + connection verdict. v2.16.0: the card itself is
        # minimal — speeds + CPU/RAM badges only; the verdict feeds the hover
        # tooltip STATUS cell and the app-usage dashboard LIVE badge.
        self.theme_key = str(self.config.get("theme", DEFAULT_THEME))
        if self.theme_key not in THEMES:
            self.theme_key = DEFAULT_THEME
        apply_theme(self.theme_key)
        self._conn_state = "unknown"   # online / offline / unknown
        self._card_shapes: List[int] = []
        self._card_w, self._card_h = WINDOW_WIDTH, 48
        self._suppress_bg_sync = False
        self._text_items: Dict[str, List[int]] = {}
        self._sep_line: Optional[int] = None
        self._icon_photos: List[tk.PhotoImage] = []
        self._font_cache: Dict[Tuple, tkfont.Font] = {}
        self._current_texts: Dict[str, str] = {
            "down_icon": "\u2193", "up_icon": "\u2191",
            "down_value": "0 KB/s", "up_value": "0 KB/s",
            "cpu_badge": "CPU --", "ram_badge": "RAM --",
        }
        self._current_colors: Dict[str, str] = {
            "down_icon": FG_DOWN, "up_icon": FG_UP,
            "down_value": FG_DOWN, "up_value": FG_UP,
            "cpu_badge": FG_CPU, "ram_badge": FG_RAM,
        }

        self.root = tk.Tk()
        # Now that a Tk root exists, re-resolve the font family for real so
        # Windows 10 (which lacks "Segoe UI Variable Text") gets "Segoe UI".
        refresh_font_family()
        self._apply_font_profile(self.font_size_key)
        self.bg_window: Optional[tk.Toplevel] = None
        self.bg_canvas: Optional[tk.Canvas] = None
        self.canvas: Optional[tk.Canvas] = None
        self._build_window()
        self._measure_layout()
        self._build_labels()
        self._build_menu()
        self.tooltip = Tooltip(self.root)
        self.context_panel = ModernContextPanel(self)
        self.opacity_popup = OpacityPopup(self.root, self)
        self._restore_position()
        self._bind_to_taskbar_owner(force=True)
        self._update_lock_indicator()
        self._refresh_layout()
        self._bind_events()
        # Re-measure layout when the window moves to a monitor with a different
        # DPI (WM_DPICHANGED is not exposed to tkinter; we approximate by
        # re-measuring on each <Configure> after the dpi scale may have moved).
        self.root.bind("<Configure>", self._on_configure, add="+")
        self._last_dpi_scale = self.ui_scale
        self.root.after(80, self._first_system_sample)
        self.root.after(UPDATE_CHECK_DELAY_MS, self._maybe_check_updates_on_start)
        # Graceful shutdown on Windows logoff / shutdown / task close. The
        # WM_QUERYENDSESSION/WM_ENDSESSION messages arrive as a WM_CLOSE-equivalent
        # which tkinter routes to WM_DELETE_WINDOW; we also catch atexit as a
        # belt-and-braces flush of the daily totals.
        import atexit
        atexit.register(self._atexit_flush)
        self._ui_queue_after_id = self.root.after(UI_QUEUE_POLL_MS, self._drain_ui_queue)
        self._tick()
        # Dedicated, fast z-order keep-alive. The 1-second _tick is too slow:
        # the secondary taskbar (Shell_SecondaryTrayWnd) re-asserts its topmost
        # position on tray/clock/hover events and, between ticks, jumps above
        # the widget and stays there. Re-raising keeps the widget visible on
        # multi-monitor setups where it ends up on a secondary taskbar (e.g.
        # after swapping the primary display). Frequency is adaptive: fast
        # right after a fight, throttled once the widget has been stable.
        self._zorder_loop()

    def _build_window(self) -> None:
        # One opaque, layered taskbar window. The old two-window transparent
        # stack could lose z-order and slip behind the Windows taskbar.
        self.root.title(APP_NAME)
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 1.0)
        self.root.configure(bg=FG_TRANSPARENT_KEY)
        self.root.resizable(False, False)
        try:
            self.root.attributes("-transparentcolor", FG_TRANSPARENT_KEY)
        except tk.TclError:
            pass
        self.root.update_idletasks()
        self._apply_toolwindow_style(self.root)
        self._set_window_icon(self.root)

        self.bg_window = tk.Toplevel(self.root)
        self.bg_window.overrideredirect(True)
        self.bg_window.attributes("-topmost", True)
        self.bg_window.attributes("-alpha", self._window_alpha())
        self.bg_window.configure(bg=BG_TRANSPARENT_KEY)
        self.bg_window.resizable(False, False)
        try:
            self.bg_window.attributes("-transparentcolor", BG_TRANSPARENT_KEY)
        except tk.TclError:
            pass
        self.bg_window.update_idletasks()
        self._apply_toolwindow_style(self.bg_window)
        self._set_window_icon(self.bg_window)

    def _set_window_icon(self, window: tk.Misc) -> None:
        icon = self._icon_path()
        if icon is None:
            return
        try:
            photo = tk.PhotoImage(file=icon)
            window.iconphoto(False, photo)
            if not hasattr(self, "_icon_photos"):
                self._icon_photos: List[tk.PhotoImage] = []
            self._icon_photos.append(photo)
        except (tk.TclError, OSError):
            pass

    def _icon_path(self) -> Optional[str]:
        if getattr(sys, "frozen", False):
            meipass = getattr(sys, "_MEIPASS", "")
            if meipass:
                p = os.path.join(meipass, "icon.png")
                if os.path.exists(p):
                    return p
            p = os.path.join(os.path.dirname(sys.executable), "icon.png")
            if os.path.exists(p):
                return p
        else:
            script_dir = os.path.dirname(os.path.abspath(__file__))
            for rel in (os.path.join("..", "assets", "icon.png"),
                        os.path.join("assets", "icon.png"),
                        "icon.png"):
                p = os.path.normpath(os.path.join(script_dir, rel))
                if os.path.exists(p):
                    return p
        return None

    def _hwnd(self, window: tk.Misc) -> int:
        u = user32()
        if u is None:
            return 0
        try:
            hwnd = window.winfo_id()
            return u.GetParent(hwnd) or hwnd
        except Exception:
            return 0

    def _bind_to_taskbar_owner(self, force: bool = False) -> None:
        """Dynamically set the owner to the specific taskbar on this monitor.
        On multi-monitor setups, secondary monitors use Shell_SecondaryTrayWnd,
        which has an independent z-order. If we don't own that specific tray,
        clicking monitor 2's taskbar will bury the widget!"""
        u = user32()
        if u is None:
            return
        try:
            cx = self.root.winfo_x() + self.window_width // 2
            cy = self.root.winfo_y() + self._card_h // 2
        except tk.TclError:
            cx = cy = None
        entry = taskbar_entry_near(cx, cy)
        target_tray = entry[0] if entry else u.FindWindowW("Shell_TrayWnd", None)
        if not target_tray or (not force and target_tray == self._current_owner_tray):
            return
        self._current_owner_tray = target_tray
        for window in (self.bg_window, self.root):
            if window is None:
                continue
            try:
                hwnd = self._hwnd(window)
                if hwnd:
                    u.SetWindowLongPtrW(hwnd, GWLP_HWNDPARENT, target_tray)
            except Exception:
                pass

    def _apply_toolwindow_style(self, window: tk.Misc) -> None:
        u = user32()
        if u is None:
            return
        try:
            hwnd = self._hwnd(window)
            style = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            u.SetWindowLongW(hwnd, GWL_EXSTYLE, (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW)
            window.withdraw()
            window.after(10, window.deiconify)
        except Exception:
            pass

    def _apply_font_profile(self, key: str) -> None:
        profile = FONT_SIZE_PROFILES.get(key, FONT_SIZE_PROFILES[DEFAULT_FONT_SIZE])
        self.font_icon = (FONT_FAMILY, profile["icon"], "bold")
        self.font_value = (FONT_FAMILY, profile["value"], "bold")
        self.font_system = (FONT_FAMILY, profile["system"], "bold")

    def set_font_size(self, key: str) -> None:
        if key not in FONT_SIZE_PROFILES:
            return
        self.font_size_key = key
        self.config.set("font_size", key, save=True)
        if hasattr(self, "font_size_var"):
            self.font_size_var.set(key)
        self._apply_font_profile(key)
        self._measure_layout()
        self._refresh_layout()

    def _font_for(self, font: Tuple[str, int, str]) -> tkfont.Font:
        cached = self._font_cache.get(font)
        if cached is None:
            cached = tkfont.Font(root=self.root, font=font)
            self._font_cache[font] = cached
        return cached

    def _text_size(self, text: str, font: Tuple[str, int, str]) -> Tuple[int, int]:
        # Cached font metrics: creating/destroying a Label per measurement was
        # dozens of widget round-trips on every font or layout change.
        measured = self._font_for(font)
        return measured.measure(text), measured.metrics("linespace")

    def _measure_layout(self) -> None:
        self.ui_scale = max(1.0, float(self.root.winfo_fpixels("1i")) / 96.0)
        # Corner radius derives from the user's appearance choice so the menu
        # can switch between sharp / small / medium / large / pill at runtime.
        radius_pts = CORNER_RADIUS_CHOICES.get(self.corner_radius_key,
                                               CORNER_RADIUS_CHOICES[DEFAULT_CORNER_RADIUS])
        self.radius = int(round(radius_pts * self.ui_scale))
        self.border = max(1, int(round(CARD_BORDER * self.ui_scale)))
        pad_x = int(round(GLYPH_PAD_X * self.ui_scale))
        pad_y = int(round(GLYPH_PAD_Y * self.ui_scale))
        self.icon_px = self._text_size("\u2193", self.font_icon)[0] + pad_x
        # v2.18.2: measure every near-maximal sample and reserve the widest
        # (proportional fonts: all-digit strings are wider than the dotted one).
        self._value_px_max = max(self._text_size(sample, self.font_value)[0]
                                 for sample in VALUE_SAMPLES) + pad_x
        self.badge_px = max(self._text_size("CPU 100%", self.font_system)[0],
                            self._text_size("RAM 100%", self.font_system)[0]) + pad_x
        self.row_h = max(self._text_size("0 KB/s", self.font_value)[1],
                         self._text_size("\u2193", self.font_icon)[1],
                         self._text_size("CPU --", self.font_system)[1]) + pad_y
        # v2.16.0: the status-strip metrics are gone with the strip itself —
        # the card content is exactly two speed rows + CPU/RAM badges.
        self.value_px = self._value_px_max
        self._recompute_width()

    def set_corner_radius(self, key: str) -> None:
        """Change the card corner radius at runtime from a menu choice."""
        if key not in CORNER_RADIUS_CHOICES:
            return
        self.corner_radius_key = key
        self.config.set("corner_radius", key, save=True)
        # Force the shape list to rebuild (different radius => different shape
        # count when crossing the r<2 threshold), then redraw.
        self._card_shapes = []
        self._measure_layout()
        self._refresh_layout()

    def _include_sysload(self) -> bool:
        if self.compact:
            return False
        if hasattr(self, "sysload_var"):
            return bool(self.sysload_var.get())
        return bool(self.config.get("show_sysload", True))

    def _compute_card_height(self) -> int:
        """Total card height: speed rows (+ CPU/RAM badges on the right).

        v2.16.0: no status strip — the card shows exactly four values.
        """
        rows = 1 if self.compact else 2
        height = rows * self.row_h
        height += 2 * (self.border + CONTENT_PAD_Y)
        return int(max(height, 2 * self.radius + 4))

    def _recompute_width(self) -> None:
        speed_width = self.icon_px + ICON_GAP + self.value_px
        if self.compact:
            # One tight row: download | upload.
            content = speed_width * 2 + SEP_PAD + 1
        else:
            # Two rows: download/upload | CPU/RAM. Do not reserve a second
            # speed column here, it was the source of the large empty gap.
            content = speed_width
            if self._include_sysload():
                content += SEP_PAD + 1 + self.badge_px
        self.window_width = int(max(WINDOW_WIDTH,
                                    content + 2 * (self.border + CONTENT_PAD_X)))

    def _relayout(self) -> None:
        self._recompute_width()
        self._rebuild_text_items()
        self._apply_geometry()

    def _rebuild_text_items(self) -> None:
        if self.canvas is None:
            return
        for items in self._text_items.values():
            for item in items:
                self.canvas.delete(item)
        self._text_items = {}
        if self.bg_canvas is not None:
            self.bg_canvas.delete("dynamic_sep")
            self.bg_canvas.delete("graph_bg")
        self._sep_line = None

        left = self.border + CONTENT_PAD_X
        speed_right = left + self.icon_px + ICON_GAP + self.value_px
        if self.compact:
            self._make_text("down_icon", left, self._row_y(0), self._current_texts["down_icon"], self.font_icon, self._current_colors["down_icon"], "w")
            self._make_text("down_value", speed_right, self._row_y(0), self._current_texts["down_value"], self.font_value, self._current_colors["down_value"], "e")
            up_left = speed_right + SEP_PAD
            up_right = up_left + self.icon_px + ICON_GAP + self.value_px
            self._make_text("up_icon", up_left, self._row_y(0), self._current_texts["up_icon"], self.font_icon, self._current_colors["up_icon"], "w")
            self._make_text("up_value", up_right, self._row_y(0), self._current_texts["up_value"], self.font_value, self._current_colors["up_value"], "e")
        else:
            self._make_text("down_icon", left, self._row_y(0), self._current_texts["down_icon"], self.font_icon, self._current_colors["down_icon"], "w")
            self._make_text("down_value", speed_right, self._row_y(0), self._current_texts["down_value"], self.font_value, self._current_colors["down_value"], "e")
            self._make_text("up_icon", left, self._row_y(1), self._current_texts["up_icon"], self.font_icon, self._current_colors["up_icon"], "w")
            self._make_text("up_value", speed_right, self._row_y(1), self._current_texts["up_value"], self.font_value, self._current_colors["up_value"], "e")

        if self._include_sysload():
            badge_right = self.window_width - self.border - CONTENT_PAD_X
            self._make_text("cpu_badge", badge_right, self._row_y(0),
                            self._current_texts["cpu_badge"], self.font_system,
                            self._current_colors["cpu_badge"], "e")
            self._make_text("ram_badge", badge_right, self._row_y(1),
                            self._current_texts["ram_badge"], self.font_system,
                            self._current_colors["ram_badge"], "e")
            self._draw_separator(self._rows_bottom())

        # v2.16.0: the v2.14 status strip (connection dot + ping + today's
        # totals) is gone — the user asked for a card with nothing but the
        # four values. Ping/totals remain available in the hover tooltip.

    def _draw_separator(self, bottom_y: float) -> None:
        if self.bg_canvas is None:
            return
        self.bg_canvas.delete("dynamic_sep")
        self._sep_line = None
        if not self._include_sysload():
            return
        sep_x = (self.border + CONTENT_PAD_X + self.icon_px + ICON_GAP + self.value_px + SEP_PAD)
        self._sep_line = self.bg_canvas.create_line(
            sep_x, self.border + CONTENT_PAD_Y + 2,
            sep_x, bottom_y,
            fill=BORDER_SOFT, width=1, tags="dynamic_sep")

    def _row_y(self, row: int) -> float:
        return self.border + CONTENT_PAD_Y + row * self.row_h + self.row_h / 2.0

    def _make_text(self, key: str, x: float, y: float, text: str,
                   font: Tuple[str, int, str], fill: str, anchor: str) -> None:
        self._current_texts[key] = text
        self._current_colors[key] = fill
        shadow = self.canvas.create_text(
            x + TEXT_SHADOW_OFFSET, y + TEXT_SHADOW_OFFSET,
            text=text, font=font, fill=SHADOW_COLOR, anchor=anchor)
        text_item = self.canvas.create_text(x, y, text=text, font=font, fill=fill, anchor=anchor)
        self._text_items[key] = [shadow, text_item]

    def _set_text(self, key: str, text: str, fill: Optional[str] = None) -> None:
        old_text = self._current_texts.get(key)
        old_fill = self._current_colors.get(key)
        next_fill = old_fill if fill is None else fill
        if old_text == text and old_fill == next_fill:
            return
        self._current_texts[key] = text
        if fill is not None:
            self._current_colors[key] = fill
        items = self._text_items.get(key)
        if not items:
            return
        main = items[-1]
        for item in items[:-1]:
            self.canvas.itemconfig(item, text=text)
        if fill is not None:
            self.canvas.itemconfig(main, text=text, fill=fill)
        else:
            self.canvas.itemconfig(main, text=text)

    def _build_labels(self) -> None:
        self.bg_canvas = tk.Canvas(self.bg_window, bg=BG_TRANSPARENT_KEY,
                                  highlightthickness=0, bd=0,
                                  width=self.window_width, height=self._card_h)
        self.bg_canvas.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(self.root, bg=FG_TRANSPARENT_KEY,
                                highlightthickness=0, bd=0,
                                width=self.window_width, height=self._card_h)
        self.canvas.pack(fill="both", expand=True)

        self._text_items = {}
        self._sep_line = None
        self._rebuild_text_items()

    def _rounded_rect(self, canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float,
                      radius: float, fill: str) -> List[int]:
        r = max(0.0, min(radius, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
        if r < 2.0:
            return [canvas.create_rectangle(x1, y1, x2, y2, fill=fill, outline="")]
        items = [
            canvas.create_rectangle(x1 + r, y1, x2 - r, y2, fill=fill, outline=""),
            canvas.create_rectangle(x1, y1 + r, x2, y2 - r, fill=fill, outline=""),
        ]
        for bx, by, start in ((x1, y1, 90), (x2 - 2 * r, y1, 0),
                              (x1, y2 - 2 * r, 180), (x2 - 2 * r, y2 - 2 * r, 270)):
            items.append(canvas.create_arc(bx, by, bx + 2 * r, by + 2 * r,
                                            start=start, extent=90,
                                            style="pieslice", fill=fill, outline=""))
        return items

    def _window_alpha(self) -> float:
        return max(MIN_OPACITY, min(MAX_OPACITY, float(self.opacity)))

    @staticmethod
    def _lerp_hex(c1: str, c2: str, t: float) -> str:
        """Linear interpolation between two ``#RRGGBB`` colors."""
        r1, g1, b1 = (int(c1[i:i + 2], 16) for i in (1, 3, 5))
        r2, g2, b2 = (int(c2[i:i + 2], 16) for i in (1, 3, 5))
        return "#{:02X}{:02X}{:02X}".format(
            int(round(r1 + (r2 - r1) * t)),
            int(round(g1 + (g2 - g1) * t)),
            int(round(b1 + (b2 - b1) * t)))

    def _glass_fills(self, rows: int) -> List[str]:
        """Vertical 3-stop ramp for the glass surface (top -> bottom).

        The first ~22% of the card blends from a soft sheen highlight into
        the main tone (light from above, like frosted glass), then the rest
        deepens toward the bottom edge. High Contrast keeps a flat surface.
        """
        if getattr(self, "_high_contrast", False):
            return [self._surface_color()] * max(1, rows)
        rows = max(1, rows)
        fills: List[str] = []
        for i in range(rows):
            t = i / (rows - 1) if rows > 1 else 0.0
            if t <= 0.22:
                fills.append(self._lerp_hex(GLASS_SHEEN, GLASS_TOP, t / 0.22))
            else:
                fills.append(self._lerp_hex(GLASS_TOP, GLASS_BOTTOM, (t - 0.22) / 0.78))
        return fills

    def _glass_surface(self, canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float,
                       radius: float, fills: List[str]) -> List[int]:
        """Paint the gradient as 1px scanlines clipped to the rounded shape.

        Each row is inset horizontally where it falls inside a corner arc
        (``inset = r - sqrt(r^2 - (r - dy)^2)``), so the glass never paints
        outside the rounded silhouette — the same trick used by chunky
        rounded-rectangle renderers.
        """
        items: List[int] = []
        r = max(0.0, min(radius, (y2 - y1) / 2.0, (x2 - x1) / 2.0))
        height = y2 - y1
        for i, color in enumerate(fills):
            y = y1 + i
            inset_x = 0.0
            if r >= 1.0:
                dy_top = i
                dy_bottom = (height - 1) - i
                if dy_top < r:
                    inset_x = r - math.sqrt(max(0.0, r * r - (r - dy_top) ** 2))
                if dy_bottom < r:
                    inset_x = max(inset_x,
                                  r - math.sqrt(max(0.0, r * r - (r - dy_bottom) ** 2)))
            ix1, ix2 = x1 + inset_x, x2 - inset_x
            if ix2 - ix1 < 0.5:
                continue
            items.append(canvas.create_rectangle(ix1, y, ix2, y + 1, fill=color, outline=""))
        return items

    def _surface_color(self) -> str:
        """Card fill color, swapped to the system window color in High Contrast."""
        if getattr(self, "_high_contrast", False):
            return "#F0F0F0"
        return BG_CARD

    def _draw_card(self, width: int, height: int) -> None:
        """Paint the modern glass card background (v2.17.0).

        Structure (same geometry as v2.16 — only the paint changed):

        * outer rounded ring in the border color (amber while a locked
          drag flashes, neutral otherwise);
        * inner surface as a vertical sheen->top->bottom gradient rendered
          with corner-clipped 1px scanlines — a frosted-glass look without
          touching the card size.

        Shapes are reused across redraws (recolored in place) so toggling
        compact mode, themes or the lock flash does not flicker.
        """
        if self.bg_canvas is None:
            return
        inset = float(self.border)
        radius = min(self.radius, height / 2.0)
        border_fill = self._border_color()
        outer = self._rounded_rect(self.bg_canvas, 0.0, 0.0, float(width), float(height),
                                   radius, border_fill)
        surface_rows = max(1, int(round(height - 2 * inset)))
        inner = self._glass_surface(self.bg_canvas, inset, inset,
                                    width - inset, height - inset,
                                    max(2.0, radius - inset),
                                    self._glass_fills(surface_rows))
        # If we already had shapes, move/recolor them in place and delete the
        # new temp ones; this keeps the z-order stable and avoids the
        # delete/recreate churn.
        if self._card_shapes and len(self._card_shapes) == len(outer) + len(inner):
            for old, new in zip(self._card_shapes, outer + inner):
                try:
                    # v2.18.4: coordinates must be copied too. Only the fill
                    # was updated before, so a width-only layout change (e.g.
                    # toggling Show CPU/RAM) kept the card painted at the old
                    # width while the window and text moved to the new one.
                    self.bg_canvas.coords(old, *self.bg_canvas.coords(new))
                    fill = self.bg_canvas.itemcget(new, "fill")
                    self.bg_canvas.itemconfig(old, fill=fill)
                except tk.TclError:
                    pass
            for item in outer + inner:
                self.bg_canvas.delete(item)
        else:
            # Different shape count (height/radius/contrast change): drop the
            # stale items so repeated toggles cannot leak canvas objects.
            for item in self._card_shapes:
                try:
                    self.bg_canvas.delete(item)
                except tk.TclError:
                    pass
            self._card_shapes = outer + inner
        # Lower in reverse so the outer border ring ends up *below* the inner
        # surface (lowering in list order used to flip the stack, painting the
        # whole card in the border color — a long-standing rendering bug).
        for item in reversed(self._card_shapes):
            self.bg_canvas.tag_lower(item)

    def _border_color(self) -> str:
        """Border color: amber flash when a locked drag is attempted, else
        neutral.

        In High Contrast mode the border is forced to the system window-frame
        color so the card outline remains visible against the high-contrast
        desktop.

        v2.16.0: no offline ring anymore — the card stays minimal (the
        connection verdict lives in the hover tooltip / dashboard).
        """
        if getattr(self, "_high_contrast", False):
            return "#000000"
        return FG_LOCK_FLASH if self._lock_flash else BORDER_COLOR

    def _rows_bottom(self) -> int:
        rows = 1 if self.compact else 2
        return self.border + CONTENT_PAD_Y + rows * self.row_h + 2

    def _link_up(self) -> bool:
        """True when at least one non-loopback interface has link."""
        try:
            stats = psutil.net_if_stats() or {}
        except Exception:
            return True
        if not stats:
            return True
        # v2.18.4: "lo" was matched with startswith(), which also skipped
        # Windows' classic "Local Area Connection" adapters and reported a
        # connected machine as offline. Only an exact "lo" (Linux loopback)
        # or the explicit pseudo-interface prefixes are ignored now.
        pseudo = ("loopback", "isatap", "teredo")
        for name, entry in stats.items():
            if not getattr(entry, "isup", False):
                continue
            low = name.strip().lower()
            if low == "lo" or low.startswith("lo:") or low.startswith(pseudo):
                continue
            return True
        return False

    def _evaluate_connection(self) -> None:
        """Explicit online/offline verdict: link state + probe outcome."""
        if not self._link_up():
            self._set_connection_state("offline")
            return
        online = getattr(self.ping, "online", None)
        if online is True:
            self._set_connection_state("online")
        elif online is False:
            self._set_connection_state("offline")
        else:
            self._set_connection_state("unknown")

    def _set_connection_state(self, state: str) -> None:
        # v2.16.0: the verdict only feeds the hover tooltip STATUS cell and
        # the app-usage dashboard LIVE badge — the minimal card paints
        # nothing for it (no ring, no dot, no OFFLINE text).
        self._conn_state = state

    def _sync_layer_geometry(self, x: int, y: int, width: int, height: int) -> None:
        """Move both layers atomically enough to avoid a one-frame ghost/offset."""
        self.root.geometry(f"{width}x{height}+{int(x)}+{int(y)}")
        if self.bg_window is not None:
            self.bg_window.geometry(f"{width}x{height}+{int(x)}+{int(y)}")

    def _apply_geometry(self, x: Optional[int] = None, y: Optional[int] = None) -> None:
        height = self._compute_card_height()
        self._card_w, self._card_h = self.window_width, height
        if x is None or y is None:
            x, y = self.root.winfo_x(), self.root.winfo_y()
        self._sync_layer_geometry(int(x), int(y), self.window_width, height)
        if self.canvas is not None:
            self.canvas.config(width=self.window_width, height=height)
        if self.bg_window is not None and self.bg_canvas is not None:
            self.bg_canvas.config(width=self.window_width, height=height)
            self._draw_card(self.window_width, height)
            self._draw_separator(self._rows_bottom())
        self.root.update_idletasks()
        self._raise_windows(force=True)

    def _all_widgets(self) -> List[tk.Misc]:
        def collect(widget: tk.Misc) -> List[tk.Misc]:
            result = [widget]
            for child in widget.winfo_children():
                result.extend(collect(child))
            return result
        return collect(self.root)

    def _refresh_layout(self) -> None:
        self._relayout()
        if self._include_sysload():
            self._update_system_labels()
        if self.locked:
            self._enforce_locked_position()

    def _first_system_sample(self) -> None:
        if not self._closing:
            self._update_system_labels()

    def _update_system_labels(self) -> None:
        self.sysload.sample()
        self._last_system_sample = time.monotonic()
        if not self._include_sysload():
            return
        cpu_text, ram_text = self.sysload.text_short()
        self._set_text("cpu_badge", cpu_text)
        self._set_text("ram_badge", ram_text)

    def _build_menu(self) -> None:
        menu_opts = dict(tearoff=0, bg=BG_CARD, fg=FG_TEXT,
                         activebackground=BG_SPEED_ROW, activeforeground=FG_TEXT,
                         selectcolor=FG_CHECK, font=FONT_MENU,
                         disabledforeground=FG_LABEL)
        self.menu = tk.Menu(self.root, **menu_opts)
        self.menu.add_command(label=DEVELOPER_LINE, state="disabled")
        self.menu.add_separator()
        self.lock_var = tk.BooleanVar(value=self.locked)
        self.menu.add_checkbutton(label="Lock position", variable=self.lock_var,
                                   command=self.toggle_lock, selectcolor=FG_CHECK)
        self.adapter_var = tk.StringVar(value=self.adapter)
        self.adapter_menu = tk.Menu(self.menu, **menu_opts)
        self.menu.add_cascade(label="Network adapter", menu=self.adapter_menu)
        self._populate_adapter_menu()
        self.menu.add_separator()
        self.sysload_var = tk.BooleanVar(value=bool(self.config.get("show_sysload", True)))
        self.menu.add_checkbutton(label="Show CPU / RAM", variable=self.sysload_var,
                                   command=self._on_toggle_sysload, selectcolor=FG_CHECK)
        self.compact_var = tk.BooleanVar(value=self.compact)
        self.menu.add_checkbutton(label="Compact taskbar mode", variable=self.compact_var,
                                   command=self._on_toggle_compact, selectcolor=FG_CHECK)
        self.font_size_var = tk.StringVar(value=self.font_size_key)
        self.font_menu = tk.Menu(self.menu, **menu_opts)
        for fkey in ("small", "medium", "large", "xlarge"):
            self.font_menu.add_radiobutton(
                label=fkey.capitalize(), value=fkey,
                variable=self.font_size_var,
                command=lambda k=fkey: self.set_font_size(k),
                selectcolor=FG_CHECK)
        self.menu.add_cascade(label="Font size", menu=self.font_menu)
        # Corner-radius appearance choice (v2.7.0).
        self.corner_var = tk.StringVar(value=self.corner_radius_key)
        self.corner_menu = tk.Menu(self.menu, **menu_opts)
        for ckey in ("sharp", "small", "medium", "large", "pill"):
            self.corner_menu.add_radiobutton(
                label=ckey.capitalize(), value=ckey,
                variable=self.corner_var,
                command=lambda k=ckey: self.set_corner_radius(k),
                selectcolor=FG_CHECK)
        self.menu.add_cascade(label="Corner style", menu=self.corner_menu)
        # Theme choice (v2.14.0): Midnight (modern) or Classic (2.13 look).
        self.theme_var = tk.StringVar(value=self.theme_key)
        self.theme_menu = tk.Menu(self.menu, **menu_opts)
        for tkey in THEMES_ORDER:
            self.theme_menu.add_radiobutton(
                label=tkey.capitalize(), value=tkey,
                variable=self.theme_var,
                command=lambda k=tkey: self.set_theme(k),
                selectcolor=FG_CHECK)
        self.menu.add_cascade(label="Theme", menu=self.theme_menu)
        self.menu.add_command(label="Background transparency\u2026", command=self._open_opacity_popup)
        # Custom ping target (v2.7.0): opens a small prompt to set host[:port].
        self.menu.add_command(label="Set ping target\u2026", command=self._set_ping_target)
        self.autohide_var = tk.BooleanVar(value=bool(self.config.get("auto_hide")))
        self.menu.add_checkbutton(label="Auto-hide when idle", variable=self.autohide_var,
                                   command=self._on_toggle_autohide, selectcolor=FG_CHECK)
        self.snap_var = tk.BooleanVar(value=bool(self.config.get("snap_edges")))
        self.menu.add_checkbutton(label="Snap to screen edges", variable=self.snap_var,
                                   command=self._on_toggle_snap, selectcolor=FG_CHECK)
        self.alert_var = tk.DoubleVar(value=float(self.config.get("alert_mbps", 0.0)))
        self.alert_menu = tk.Menu(self.menu, **menu_opts)
        for value in ALERT_CHOICES:
            self.alert_menu.add_radiobutton(
                label="Off" if value == 0 else f"above {value:g} MB/s",
                value=value, variable=self.alert_var,
                command=self._on_select_alert, selectcolor=FG_CHECK)
        self.menu.add_cascade(label="Alert threshold", menu=self.alert_menu)
        self.menu.add_separator()
        self.menu.add_command(label="Check for updates\u2026", command=self._check_for_updates_manual)
        self.autostart_var = tk.BooleanVar(value=is_autostart_enabled())
        self.menu.add_checkbutton(label="Start with Windows", variable=self.autostart_var,
                                   command=self._on_toggle_autostart, selectcolor=FG_CHECK)
        self.menu.add_separator()
        self.menu.add_command(label="Reset position", command=self.reset_position)
        self.menu.add_command(label="Reset today's totals", command=self.reset_totals)
        self.menu.add_separator()
        self.menu.add_command(label="Exit", command=self.quit)

    def _populate_adapter_menu(self) -> None:
        status = adapter_status_map()
        self.adapter_menu.delete(0, "end")
        self.adapter_menu.add_radiobutton(
            label="All adapters (total)", value=ALL_ADAPTERS,
            variable=self.adapter_var, command=self._on_select_adapter,
            selectcolor=FG_CHECK)
        self.adapter_menu.add_separator()
        if not self.adapters:
            self.adapter_menu.add_command(label="No adapters found", state="disabled")
        for name in self.adapters:
            marker = "" if status.get(name, True) else "   (down)"
            self.adapter_menu.add_radiobutton(
                label=shorten(name) + marker, value=name,
                variable=self.adapter_var, command=self._on_select_adapter,
                selectcolor=FG_CHECK)
        self.adapter_menu.add_separator()
        self.adapter_menu.add_command(label="Refresh list", command=self.refresh_adapters)

    def refresh_adapters(self) -> None:
        adapters = list_adapters()
        if adapters == self.adapters:
            return
        self.adapters = adapters
        self._populate_adapter_menu()
        if self.adapter != ALL_ADAPTERS and self.adapter not in self.adapters:
            self.adapter = ALL_ADAPTERS
            self.adapter_var.set(ALL_ADAPTERS)
            self.config.set("adapter", ALL_ADAPTERS, save=True)
            self.monitor.set_adapter(ALL_ADAPTERS)

    def _on_select_adapter(self) -> None:
        self.adapter = self.adapter_var.get()
        self.config.set("adapter", self.adapter, save=True)
        self.monitor.set_adapter(self.adapter)
        self._refresh_labels(0.0, 0.0)

    def _set_ping_target(self) -> None:
        """Prompt for a custom ping target (``host`` or ``host:port``).

        Empty input reverts to the built-in Cloudflare/Google DNS defaults so
        the user can always get back to a known-good state.
        """
        current = str(self.config.get("ping_host", ""))
        if current:
            if ":" in current:  # bare IPv6 literal needs brackets to be unambiguous
                current = f"[{current}]:{self.config.get('ping_port', 53)}"
            else:
                current = f"{current}:{self.config.get('ping_port', 53)}"
        else:
            current = ""
        value = simpledialog.askstring(
            "Ping target",
            "Host, host:port or [IPv6]:port (empty = Cloudflare/Google DNS):",
            initialvalue=current, parent=self.root)
        if value is None:
            return  # cancelled
        value = value.strip()
        host, port = "", 53
        if value:
            if value.startswith("["):
                # [IPv6] or [IPv6]:port
                end = value.find("]")
                if end > 1:
                    host = value[1:end].strip()
                    rest = value[end + 1:].strip()
                    if rest.startswith(":") and rest[1:].strip().isdigit():
                        port = int(rest[1:].strip())
            elif value.count(":") == 1:
                # host:port (or a malformed "host:" — keep the default port)
                h, _, port_s = value.partition(":")
                host = h.strip()
                if port_s.strip().isdigit():
                    port = int(port_s.strip())
            else:
                # plain hostname, or a bare IPv6 literal (two or more colons)
                host = value
        port = max(1, min(65535, port))
        self.config.set_many({"ping_host": host, "ping_port": port}, save=True)
        self.ping.set_target(host, port)
        self.ping.maybe_probe(force=True)

    def _on_toggle_sysload(self) -> None:
        enabled = bool(self.sysload_var.get())
        self.config.set("show_sysload", enabled, save=True)
        self._refresh_layout()

    def _on_toggle_compact(self) -> None:
        self.compact = bool(self.compact_var.get())
        self.config.set("compact", self.compact, save=True)
        self._refresh_layout()

    def set_theme(self, key: str) -> None:
        """Switch the palette at runtime; every surface rebuilds on demand."""
        if key not in THEMES:
            return
        apply_theme(key)
        self.theme_key = key
        self.config.set("theme", key, save=True)
        if hasattr(self, "theme_var"):
            self.theme_var.set(key)
        # Recolor cached item colors, then rebuild: the menu bakes its colors
        # at build time, and _relayout recreates every canvas item anyway.
        self._apply_theme_colors()
        self._card_shapes = []          # force a full card repaint
        self._build_menu()
        self._refresh_layout()
        self._refresh_labels(self.last_down, self.last_up)  # reapply alert colors

    def _open_opacity_popup(self) -> None:
        self.opacity_popup.toggle()

    def _schedule_config_save(self) -> None:
        """Coalesce writes: dragging the opacity slider used to hit the disk per pixel."""
        if self._save_after_id is not None:
            return
        self._save_after_id = self.root.after(CONFIG_SAVE_DEBOUNCE_MS, self.flush_config)

    def flush_config(self) -> None:
        if self._save_after_id is not None:
            try: self.root.after_cancel(self._save_after_id)
            except tk.TclError: pass
            self._save_after_id = None
        self.config.save()

    def set_opacity(self, value: float) -> None:
        value = min(MAX_OPACITY, max(MIN_OPACITY, float(value)))
        if abs(value - self.opacity) < 0.005:
            return
        self.opacity = value
        self.config.set("opacity", self.opacity)
        self._schedule_config_save()
        # v2.18.4: honour the current fade state instead of unconditionally
        # un-fading — otherwise changing the slider while auto-hidden set the
        # alphas back to full while _faded stayed True, so the card never
        # faded again until the mouse hovered over it.
        try:
            if self._faded:
                self.root.attributes("-alpha", self._idle_alpha())
                if self.bg_window is not None:
                    self.bg_window.attributes("-alpha", self._idle_alpha())
            else:
                self.root.attributes("-alpha", 1.0)
                if self.bg_window is not None:
                    self.bg_window.attributes("-alpha", self._window_alpha())
        except tk.TclError:
            pass

    def _on_toggle_autohide(self) -> None:
        enabled = bool(self.autohide_var.get())
        self.config.set("auto_hide", enabled, save=True)
        if not enabled:
            self._idle_ticks = 0
            self._set_faded(False)

    def _on_toggle_snap(self) -> None:
        self.config.set("snap_edges", bool(self.snap_var.get()), save=True)

    def _on_select_alert(self) -> None:
        self._alert_bps = float(self.alert_var.get()) * 1024.0 * 1024.0
        self.config.set("alert_mbps", float(self.alert_var.get()), save=True)
        self._refresh_labels(self.last_down, self.last_up)

    def _safe_after(self, callback: Callable[[], None], delay: int = 0) -> None:
        """Queue a worker-thread result for the Tk loop (thread-safe).

        v2.18.4: this used to call ``self.root.after(...)`` directly from the
        worker thread. Tk calls from other threads are not safe; the worker
        now only appends to a plain queue, and ``_drain_ui_queue`` (scheduled
        on the UI thread) runs the callbacks in the main loop.
        """
        if self._closing:
            return
        self._ui_queue.put((callback, int(delay)))

    def _drain_ui_queue(self) -> None:
        """UI-thread pump for callbacks posted by worker threads."""
        self._ui_queue_after_id = None
        if self._closing:
            return
        while True:
            try:
                callback, delay = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                if delay > 0:
                    self.root.after(delay, callback)
                else:
                    callback()
            except Exception:
                log.debug("queued UI callback failed", exc_info=True)
        if not self._closing:
            self._ui_queue_after_id = self.root.after(UI_QUEUE_POLL_MS, self._drain_ui_queue)

    def _maybe_check_updates_on_start(self) -> None:
        if not self.config.get("check_updates_on_start", True):
            return
        self.update_checker.check_async(self._on_updates_checked_silent)

    def _on_updates_checked_silent(self, data: Optional[Dict[str, Any]]) -> None:
        if data is None or self._closing:
            return
        latest_version = UpdateChecker.latest_version(data)
        if UpdateChecker.is_newer(latest_version, APP_VERSION):
            self._safe_after(lambda: self._show_update_dialog(data))

    def _check_for_updates_manual(self) -> None:
        if self._closing:
            return
        menu_index = self._find_menu_index("Check for updates\u2026")
        if menu_index is not None:
            try:
                self.menu.entryconfig(menu_index, label="Checking\u2026", state="disabled")
            except tk.TclError:
                pass

        def cb(data: Optional[Dict[str, Any]]) -> None:
            self._safe_after(lambda: self._after_manual_check(data, menu_index))

        self.update_checker.check_async(cb)

    def _find_menu_index(self, label: str) -> Optional[int]:
        try:
            end = self.menu.index("end")
            if end is None:
                return None
            for i in range(end + 1):
                if self.menu.type(i) == "command" and self.menu.entrycget(i, "label") == label:
                    return i
        except tk.TclError:
            return None
        return None

    def _after_manual_check(self, data: Optional[Dict[str, Any]], menu_index: Optional[int]) -> None:
        if menu_index is not None:
            try:
                self.menu.entryconfig(menu_index, label="Check for updates\u2026", state="normal")
            except tk.TclError:
                pass
        if data is None:
            self._show_simple_message(
                "Update check failed",
                f"Could not check for updates.\n{self.update_checker.error}")
            return
        self._show_update_dialog(data)

    def _show_update_dialog(self, data: Dict[str, Any]) -> None:
        if self._closing:
            return
        UpdateDialog(self.root, self, data, APP_VERSION).show()

    def _show_simple_message(self, title: str, text: str) -> None:
        if self._closing:
            return
        win = tk.Toplevel(self.root)
        win.title(title)
        win.attributes("-topmost", True)
        win.configure(bg=BG_CARD)
        win.resizable(False, False)
        f = tk.Frame(win, bg=BG_CARD, padx=18, pady=16)
        f.pack()
        tk.Label(f, text=title, bg=BG_CARD, fg=FG_TEXT,
                 font=(FONT_FAMILY, 11, "bold")).pack(anchor="w", pady=(0, 6))
        tk.Label(f, text=text, bg=BG_CARD, fg=FG_DIM,
                 font=(FONT_FAMILY, 9), justify="left", wraplength=320).pack(anchor="w")
        tk.Button(f, text="OK", bg=BG_SPEED_ROW, fg=FG_TEXT,
                  font=(FONT_FAMILY, 9, "bold"), bd=0, relief="flat",
                  cursor="hand2", padx=18, pady=4,
                  command=win.destroy).pack(pady=(10, 0))
        win.bind("<Escape>", lambda _e: win.destroy())
        win.update_idletasks()
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        win.geometry(f"+{(sw - win.winfo_width()) // 2}+{(sh - win.winfo_height()) // 2}")
        _focus_force_later(win)

    def _window_rect_overlaps(self, x: int, y: int, w: int, h: int,
                              rect: Tuple[int, int, int, int]) -> bool:
        left, top, right, bottom = rect
        return x < right and x + w > left and y < bottom and y + h > top

    def _taskbar_rect_cached(self, force: bool = False) -> Optional[Tuple[int, int, int, int]]:
        now = time.monotonic()
        if force or self._cached_taskbar is None or now - self._last_taskbar_probe >= TASKBAR_PROBE_INTERVAL:
            try:
                cx = self.root.winfo_x() + self.window_width // 2
                cy = self.root.winfo_y() + self._card_h // 2
            except tk.TclError:
                cx = cy = None
            self._cached_taskbar = taskbar_bounds(cx, cy)
            self._last_taskbar_probe = now
        return self._cached_taskbar

    def _position_in_taskbar(self, x: int, y: int) -> bool:
        taskbar = taskbar_bounds(x + self.window_width // 2, y + self._card_h // 2)
        if not taskbar:
            return False
        return self._window_rect_overlaps(x, y, self.window_width, self._card_h, taskbar)

    def _raise_windows(self, force: bool = False) -> None:
        """Keep both layers above an always-on-top Taskbar without stealing focus.

        Two complementary techniques are used so the widget survives the
        aggressive z-order re-assertion of the *secondary* taskbar
        (Shell_SecondaryTrayWnd), which buries a plain HWND_TOPMOST widget:

          1. Re-bind each window's owner to the *nearest* taskbar HWND so an
             owned window always rides above its owner.
          2. Re-assert WS_EX_TOPMOST (top of the topmost band) and *then* park
             the window immediately above that specific taskbar via
             SetWindowPos(hWndInsertAfter = taskbar_hwnd). Inserting above the
             concrete taskbar — instead of only HWND_TOPMOST — is what keeps the
             widget visible when the shell re-asserts the taskbar on top.
        """
        now = time.monotonic()
        if not force and now - self._last_raise < 0.12:
            return
        self._last_raise = now
        # Mark the adaptive z-order loop as "active" so it keeps re-raising
        # fast for a grace period after an explicit raise (drag, display swap).
        if force:
            self._zorder_last_active = now
        self._bind_to_taskbar_owner()
        try:
            self.root.attributes("-topmost", True)
            if self.bg_window is not None:
                self.bg_window.attributes("-topmost", True)
        except tk.TclError:
            pass
        u = user32()
        if u is None:
            return
        # The specific taskbar HWND on this monitor (primary or secondary).
        # _bind_to_taskbar_owner() keeps this cached/updated.
        target_tray = self._current_owner_tray
        flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW
        # Background first, root second so the text layer ends up on top.
        for window in (self.bg_window, self.root):
            if window is None:
                continue
            try:
                hwnd = self._hwnd(window)
                if not hwnd:
                    continue
                # 1) Guarantee WS_EX_TOPMOST membership of the topmost band.
                u.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)
                # 2) Reorder to sit directly above THIS monitor's taskbar so
                #    the shell's own topmost re-assertion can no longer jump
                #    in between the widget and the taskbar.
                if target_tray:
                    u.SetWindowPos(hwnd, target_tray, 0, 0, 0, 0, flags)
            except Exception:
                pass
        try:
            if self.bg_window is not None:
                self.bg_window.lift()
            self.root.lift()
        except tk.TclError:
            pass

    def _zorder_loop(self) -> None:
        """High-frequency, adaptive re-assertion of the taskbar z-order.

        Runs on its own timer independently of the 1-second ``_tick`` so the
        widget can no longer be permanently buried by the secondary taskbar's
        re-assertion between ticks. The interval is **adaptive**: right after
        the widget had to fight for z-order (drag, primary-display swap,
        manual ``force=True`` raise) it re-asserts at
        :data:`ZORDER_INTERVAL_ACTIVE`; once it has been stable for
        :data:`ZORDER_IDLE_GRACE` seconds it throttles to
        :data:`ZORDER_INTERVAL_IDLE` to save CPU. A hidden widget (iconified
        or fully buried) still gets re-raised so it pops back on top.
        """
        if self._closing:
            return
        try:
            self._raise_windows()
        except Exception:
            log.debug("zorder loop failed", exc_info=True)
        now = time.monotonic()
        active = now - self._zorder_last_active < ZORDER_IDLE_GRACE
        interval = ZORDER_INTERVAL_ACTIVE if active else ZORDER_INTERVAL_IDLE
        self._zorder_after_id = self.root.after(
            int(interval * 1000), self._zorder_loop)

    def _on_configure(self, _event: "tk.Event") -> None:
        """Re-measure the layout when the window lands on a different-DPI monitor.

        Tkinter does not expose ``WM_DPICHANGED``; instead we poll the effective
        DPI scale on every ``<Configure>`` (which fires when the window moves)
        and re-measure the card if the scale changed. This keeps the card crisp
        when dragged between a 100% and a 150% monitor.
        """
        if self._closing:
            return
        try:
            current = max(1.0, float(self.root.winfo_fpixels("1i")) / 96.0)
        except tk.TclError:
            return
        if abs(current - self._last_dpi_scale) > 0.05:
            self._last_dpi_scale = current
            self._measure_layout()
            self._refresh_layout()
            self._raise_windows(force=True)

    def _atexit_flush(self) -> None:
        """Belt-and-braces flush of daily totals on interpreter exit.

        Covers the case where Windows sends ``WM_QUERYENDSESSION`` (logoff /
        shutdown) which routes through ``WM_DELETE_WINDOW`` → :meth:`quit`;
        if the normal quit path is skipped (hard kill), atexit still runs and
        persists the last known totals so no more than ~1s of traffic is lost.
        """
        try:
            if getattr(self, "_closing", True):
                return
            self.totals.flush()
        except Exception:
            pass

    def _sparkline_push(self, down_bps: float, up_bps: float) -> None:
        """Append one *rate* sample (bytes/s) to the rolling speed history."""
        self._spark_down.append(max(0.0, down_bps))
        self._spark_up.append(max(0.0, up_bps))
        if len(self._spark_down) > SPARKLINE_SAMPLES:
            self._spark_down.pop(0)
            self._spark_up.pop(0)

    def _refresh_net_info(self) -> None:
        """Refresh cached local/public IP and Wi-Fi signal (off the UI thread).

        Runs at most every ~30s and only while the tooltip is visible (or is
        about to open) — v2.18.4: it used to poll ipify and netsh every 30s
        for the whole session even if the tooltip was never shown. Public IP
        comes from ipify (best-effort, fails silently to "--"). Wi-Fi signal
        uses ``netsh wlan`` parsing which is the only dependency-free way to
        read it on Windows without admin.
        """
        now = time.monotonic()
        if now - self._net_info_last < 30.0:
            return
        self._net_info_last = now
        threading.Thread(target=self._fetch_net_info, daemon=True).start()

    def _fetch_net_info(self) -> None:
        info = dict(self._net_info)
        # Local IPv4 of the active adapter.
        try:
            if self.adapter == ALL_ADAPTERS:
                # Pick the first non-loopback IPv4 across all interfaces.
                for _name, addrs in psutil.net_if_addrs().items():
                    for a in addrs:
                        if a.family == socket.AF_INET and not a.address.startswith("127."):
                            info["local_ip"] = a.address
                            raise _StopLoop
            else:
                addrs = psutil.net_if_addrs().get(self.adapter, [])
                for a in addrs:
                    if a.family == socket.AF_INET:
                        info["local_ip"] = a.address
                        break
        except _StopLoop:
            pass
        except Exception:
            log.debug("local ip read failed", exc_info=True)
        # Public IP (best-effort; never block the UI).
        try:
            req = urllib.request.Request("https://api.ipify.org",
                                         headers={"User-Agent": APP_NAME})
            with urllib.request.urlopen(req, timeout=4) as resp:
                info["public_ip"] = resp.read().decode("ascii", "ignore").strip() or "--"
        except Exception:
            info["public_ip"] = "--"
        # Wi-Fi signal strength (%) via netsh — Windows-only, no admin needed.
        if IS_WINDOWS:
            try:
                out = subprocess.run(["netsh", "wlan", "show", "interfaces"],
                                     capture_output=True, text=True, timeout=4,
                                     creationflags=CREATE_NO_WINDOW)
                # v2.18.4: netsh output is localized ("Signal" is "سیگنال" on a
                # Persian Windows), so the old English-only match never found
                # anything there. Prefer the "signal" label when present,
                # otherwise accept the only value that is a bare percentage
                # (the signal line is the only "%"-valued field netsh prints).
                signal = fallback = ""
                for line in (out.stdout or "").splitlines():
                    label, sep, value = line.partition(":")
                    if not sep:
                        continue
                    value = value.strip()
                    if "%" not in value:
                        continue
                    if "signal" in label.lower():
                        signal = value
                        break
                    if re.fullmatch(r"\d+\s*%", value):
                        fallback = value
                info["wifi"] = signal or fallback or "--"
            except Exception:
                info["wifi"] = "--"
        else:
            info["wifi"] = "--"
        self._net_info = info

    def proc_rows(self, limit: int = 8) -> List[Tuple[str, int, int, int, int]]:
        """Live per-app traffic rows for the App Usage Dashboard.

        Each row: ``(app name, down_bps, up_bps, session_total_bytes, conns)``
        sorted by current activity so the busiest app is always on top.
        """
        rows: List[Tuple[str, int, int, int, int]] = []
        with self._proc_lock:
            speed = dict(self._proc_speed)
            total = dict(self._proc_total)
        for name, (d, u) in speed.items():
            td, tu = total.get(name, (0, 0))
            rows.append((name, d, u, td + tu, self.scanner.counts.get(name, 0)))
        rows.sort(key=lambda r: r[1] + r[2], reverse=True)
        return rows[:limit]

    def _maybe_sample_proc_speed(self) -> None:
        """Kick a background per-app IO sample when the previous one finished.

        v2.18.1: the scan itself used to run inline on the Tk main loop —
        ``psutil.process_iter()`` over the whole process table with
        ``io_counters`` takes tens to hundreds of milliseconds on a busy
        Windows box, and it ran *every second*, freezing the card, the drag
        and every popup for the duration. It now runs on a daemon worker;
        this method never blocks.
        """
        if self._proc_busy:
            return
        if time.monotonic() - self._proc_speed_last < 1.0:
            return
        self._proc_busy = True
        threading.Thread(target=self._sample_proc_speed, daemon=True).start()

    def _sample_proc_speed(self) -> None:
        """Worker: live per-app download/upload rates for the App Usage Dashboard.

        Runs on a daemon thread (see _maybe_sample_proc_speed). v2.15.0
        previously sampled only the top connection holders; this full-table
        version diffs every running process's cumulative IO counters into
        per-app rates + session totals, keyed on executable name.

        Exact per-process *network* bandwidth would need ETW (admin + complex);
        ``io_read_bytes`` / ``io_write_bytes`` approximate network+disk IO and
        track network-heavy apps well — a *sampled approximation*, documented
        as such in the README. PIDs are aggregated by process name so a
        multi-process app (chrome, firefox…) shows one live row.
        """
        try:
            now = time.monotonic()
            result: Dict[str, Tuple[int, int]] = {}
            totals: Dict[str, Tuple[int, int]] = {}
            dt = max(0.001, now - self._proc_speed_last) if self._proc_speed_last else 0.0
            for proc in psutil.process_iter(attrs=["pid", "name", "io_counters"]):
                try:
                    io = proc.info["io_counters"]
                    if io is None:
                        continue
                    pid = proc.pid
                    name = proc.info["name"] or f"pid {pid}"
                    prev = self._proc_io_last.get(pid)
                    self._proc_io_last[pid] = (io.read_bytes, io.write_bytes)
                    if prev is None or dt <= 0.0:
                        continue
                    d_bytes = max(0, io.read_bytes - prev[0])
                    u_bytes = max(0, io.write_bytes - prev[1])
                    if d_bytes == 0 and u_bytes == 0:
                        continue
                    pd, pu = result.get(name, (0, 0))
                    result[name] = (pd + int(d_bytes / dt), pu + int(u_bytes / dt))
                    td, tu = totals.get(name, (0, 0))
                    totals[name] = (td + d_bytes, tu + u_bytes)
                except (psutil.NoSuchProcess, psutil.AccessDenied, KeyError):
                    continue
            # Drop processes that exited so the map does not grow forever.
            # (This second scan also used to run on the UI thread; on the
            # worker it is free.)
            if len(self._proc_io_last) > 1024:
                alive = set()
                for proc in psutil.process_iter(attrs=["pid"]):
                    try:
                        alive.add(proc.pid)
                    except psutil.NoSuchProcess:
                        continue
                for pid in list(self._proc_io_last):
                    if pid not in alive:
                        del self._proc_io_last[pid]
            with self._proc_lock:
                self._proc_speed = result
                for name, (d, u) in totals.items():
                    td, tu = self._proc_total.get(name, (0, 0))
                    self._proc_total[name] = (td + d, tu + u)
                # v2.18.1: bound the session-total map — a machine that churns
                # through many apps in a days-long session used to grow this
                # dict without limit. Keep the busiest entries.
                if len(self._proc_total) > PROC_TOTAL_LIMIT:
                    ranked = sorted(self._proc_total.items(),
                                    key=lambda kv: kv[1][0] + kv[1][1], reverse=True)
                    self._proc_total = dict(ranked[:PROC_TOTAL_LIMIT])
                self._proc_speed_last = now
        except Exception:
            log.debug("per-process speed sample failed", exc_info=True)
        finally:
            self._proc_busy = False

    def _taskbar_dock_target(self) -> Optional[Tuple[int, int]]:
        """Ideal docked position for the card inside the current taskbar.

        v2.17.0: uses ``self.window_width`` / ``self._card_h`` (the
        authoritative geometry) instead of ``winfo_width()``/``winfo_height()`` —
        during a relayout the ``winfo`` values can lag one update behind,
        which fed a stale height into the clamp and moved the card.
        """
        if not self.config.get("snap_edges"):
            return None
        taskbar = self._taskbar_rect_cached()
        if not taskbar:
            return None
        tl, tt, tr, tb = taskbar
        w, h = self.window_width, self._card_h
        if tr - tl >= tb - tt:
            x = max(tl, min(self.root.winfo_x(), tr - w))
            # Keep the widget inside the Taskbar, aligned to its inner bottom edge.
            y = tt if tt == 0 else max(tt, tb - h)
        else:
            x = tl if tl == 0 else tr - w
            y = max(tt, min(self.root.winfo_y(), tb - h))
        return x, y

    def _enforce_taskbar_dock(self) -> None:
        if not self._taskbar_docked:
            return
        target = self._taskbar_dock_target()
        if target is None:
            return
        x, y = target
        # v2.17.0: deadband instead of exact compare — a ±1px winfo/geometry
        # rounding must not re-issue a move every tick (card trembled).
        if (abs(self.root.winfo_x() - x) >= POSITION_DEADBAND or
                abs(self.root.winfo_y() - y) >= POSITION_DEADBAND):
            self._move_windows(x, y)

    def _move_windows(self, x: int, y: int) -> None:
        self._suppress_bg_sync = True
        try:
            self._sync_layer_geometry(int(x), int(y), self._card_w, self._card_h)
        finally:
            self._suppress_bg_sync = False

    def _default_position(self) -> Tuple[int, int]:
        w, h = self.window_width, self._card_h
        taskbar = taskbar_bounds(self.root.winfo_screenwidth() // 2,
                                self.root.winfo_screenheight() - 1)
        work = monitor_work_area(self.root.winfo_screenwidth() // 2,
                                 self.root.winfo_screenheight() // 2)
        if taskbar and work:
            tl, tt, tr, tb = taskbar
            wl, wt, wr, wb = work
            # Bottom/top taskbar: center vertically inside its real rectangle.
            if tb - tt >= h and tr - tl > w * 2:
                target_y = tt + ((tb - tt - h) // 2 if h <= tb - tt else tb - h)
                return max(tl, min(tr - w - 190, wr - w)), target_y
            # Left/right taskbar: center horizontally inside its real rectangle.
            if tr - tl >= w and tb - tt > h * 2:
                target_x = tl + (tr - tl - w) // 2 if w <= tr - tl else (tl if tl == 0 else tr - w)
                return target_x, max(tt, min(tb - h - 12, wb - h))
        if work:
            return work[2] - w - EDGE_MARGIN, work[3] - h - EDGE_MARGIN
        return (self.root.winfo_screenwidth() - w - EDGE_MARGIN,
                self.root.winfo_screenheight() - h - EDGE_MARGIN)

    def _restore_position(self) -> None:
        self._apply_geometry()
        x, y = self.config.get("x"), self.config.get("y")
        if not isinstance(x, int) or not isinstance(y, int) or not self._on_screen(x, y):
            x, y = self._default_position()
        x, y = self._clamp_to_work_area(int(x), int(y))
        if self.config.get("snap_edges"):
            x, y = self._snap_position(x, y)
        self._apply_geometry(x, y)
        self._taskbar_docked = self._position_in_taskbar(x, y)
        self._raise_windows(force=True)
        log.info("startup: widget shown at (%s, %s)", x, y)

    def _on_screen(self, x: int, y: int) -> bool:
        bounds = enum_monitor_bounds()
        return not bounds or any(left <= x < right and top <= y < bottom for left, top, right, bottom in bounds)

    def _clamp_to_work_area(self, x: int, y: int) -> Tuple[int, int]:
        area = monitor_work_area(x + self.window_width // 2, y + self._card_h // 2)
        if area is None:
            return x, y
        left, top, right, bottom = area
        return max(left, min(x, right - self.window_width)), max(top, min(y, bottom - self._card_h))

    def _snap_position(self, x: int, y: int) -> Tuple[int, int]:
        self.root.update_idletasks()
        w, h = self.root.winfo_width(), self.root.winfo_height()
        taskbar = taskbar_bounds(x + w // 2, y + h // 2)
        if taskbar:
            tl, tt, tr, tb = taskbar
            overlap = x < tr and x + w > tl and y < tb and y + h > tt
            near = (x + w > tl and x < tr and
                    (abs(y + h - tt) <= SNAP_DISTANCE or abs(y - tt) <= SNAP_DISTANCE or
                     abs(x + w - tl) <= SNAP_DISTANCE or abs(x - tr) <= SNAP_DISTANCE))
            if overlap or near:
                if tr - tl > tb - tt:
                    return max(tl, min(x, tr - w)), tt if tt == 0 else max(tt, tb - h)
                target_x = tl if tl == 0 else tr - w
                return target_x, max(tt, min(y, tb - h))
        area = monitor_work_area(x + w // 2, y + h // 2)
        if area is None:
            return x, y
        left, top, right, bottom = area
        if abs(x - left) <= SNAP_DISTANCE: x = left + EDGE_MARGIN
        elif abs(x + w - right) <= SNAP_DISTANCE: x = right - w - EDGE_MARGIN
        if abs(y - top) <= SNAP_DISTANCE: y = top + EDGE_MARGIN
        elif abs(y + h - bottom) <= SNAP_DISTANCE: y = bottom - h - EDGE_MARGIN
        return max(left, min(x, right - w)), max(top, min(y, bottom - h))

    def reset_position(self) -> None:
        x, y = self._default_position()
        x, y = self._snap_position(x, y)
        self._apply_geometry(x, y)
        self._taskbar_docked = self._position_in_taskbar(x, y)
        self._raise_windows(force=True)
        self._save_position()

    def _save_position(self) -> None:
        self.config.set("x", int(self.root.winfo_x()))
        self.config.set("y", int(self.root.winfo_y()), save=True)

    def reset_totals(self) -> None:
        self.totals.reset_today()
        if self.tooltip.visible:
            self.tooltip.show(self._tooltip_data(), self.root)

    def toggle_lock(self) -> None:
        self.locked = not self.locked
        self.lock_var.set(self.locked)
        self.config.set("locked", self.locked, save=True)
        self._update_lock_indicator()
        if self.locked:
            # v2.17.0: when the user locks a card that sits on the taskbar,
            # save the *dock-ideal* position, not whatever ±1px winfo value
            # the last round-trip produced — the lock target and the dock
            # target can then never disagree (the locked-card bounce).
            if self._taskbar_docked:
                target = self._taskbar_dock_target()
                if target is not None:
                    self._move_windows(*target)
            self._save_position()

    def _update_lock_indicator(self) -> None:
        self._draw_card(self._card_w, self._card_h)

    def _flash_lock(self) -> None:
        if self._flash_after_id is not None:
            try: self.root.after_cancel(self._flash_after_id)
            except tk.TclError: pass
            self._flash_after_id = None
        self._lock_flash = True
        self._draw_card(self._card_w, self._card_h)
        self._flash_after_id = self.root.after(450, self._clear_lock_flash)

    def _clear_lock_flash(self) -> None:
        self._flash_after_id = None
        self._lock_flash = False
        self._draw_card(self._card_w, self._card_h)

    def _bind_events(self) -> None:
        # Double-click used to quit the app instantly and Escape killed it too;
        # both were far too easy to trigger by accident. Double-click now
        # toggles compact mode and exit lives in the right-click menu only.
        for widget in self._all_widgets():
            widget.bind("<Button-1>", self._on_drag_start)
            widget.bind("<B1-Motion>", self._on_drag_move)
            widget.bind("<ButtonRelease-1>", self._on_drag_end)
            widget.bind("<Button-3>", self._on_right_click)
            widget.bind("<Double-Button-1>", self._on_double_click)
            widget.bind("<Enter>", self._on_enter)
            widget.bind("<Leave>", self._on_leave)
        self.root.bind("<FocusIn>", lambda _event: self._raise_windows(force=True))
        self.root.bind("<Visibility>", lambda _event: self._raise_windows(force=True))
        if self.bg_window is not None:
            self.bg_window.bind("<FocusIn>", lambda _event: self._raise_windows(force=True))
            self.bg_window.bind("<Visibility>", lambda _event: self._raise_windows(force=True))
        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self.root.bind("<Escape>", lambda _event: self.tooltip.hide())

    def _on_double_click(self, _event: "tk.Event") -> None:
        self.tooltip.hide()
        self.compact_var.set(not self.compact_var.get())
        self._on_toggle_compact()

    def _on_enter(self, _event: "tk.Event") -> None:
        # v2.18.4: hovering counts as interaction — reset the idle counter so
        # auto-hide cannot fade the card while the pointer is on it.
        self._hovered = True
        self._idle_ticks = 0
        self._cancel_tip_timers()
        self._set_faded(False)
        self._tip_after_id = self.root.after(TOOLTIP_DELAY_MS, self._show_tooltip)

    def _on_leave(self, _event: "tk.Event") -> None:
        self._hovered = False
        self._cancel_tip_timers()
        self._hide_after_id = self.root.after(120, self.tooltip.hide)

    def _cancel_tip_timers(self) -> None:
        for attr in ("_tip_after_id", "_hide_after_id"):
            handle = getattr(self, attr)
            if handle is not None:
                try: self.root.after_cancel(handle)
                except tk.TclError: pass
                setattr(self, attr, None)

    def _show_tooltip(self) -> None:
        # net_connections() is expensive and the tooltip never showed the
        # process list; only the dashboard needs a scan.
        # v2.18.4: net info (public IP / Wi-Fi) is now refreshed only while
        # the tooltip is actually being looked at — start a fetch on open.
        self._refresh_net_info()
        self.tooltip.show(self._tooltip_data(), self.root)

    def _tooltip_data(self) -> Dict[str, Any]:
        # v2.18.4: when "Show CPU / RAM" is off the badges are not sampled
        # every 3s, so the tooltip used to show the start-up values forever.
        # Take a fresh sample here whenever the cached one is stale.
        if time.monotonic() - self._last_system_sample >= SYSTEM_REFRESH_MS / 1000.0:
            self._update_system_labels()
        cpu_text, ram_text = self.sysload.text_short()
        self.ping.maybe_probe()
        info = self._net_info
        wifi_val = info.get("wifi", "--")
        net_line = f"wifi signal: {wifi_val}" if wifi_val != "--" else ""
        # Top-3 processes by sampled download bandwidth (lock-protected
        # snapshot — the map is written by the worker thread).
        with self._proc_lock:
            proc_items = list(self._proc_speed.items())
        proc_rows = sorted(proc_items, key=lambda kv: kv[1][0], reverse=True)[:3]
        proc_text = "\n".join(
            f"  {shorten(name,18).ljust(18)} \u2193{format_speed_live(d):>11}  \u2191{format_speed_live(u):>11}"
            for name, (d, u) in proc_rows) or "  --"
        # v2.14.0: explicit connection verdict for the STATUS cell + badge.
        status = {"online": "ONLINE", "offline": "OFFLINE"}.get(self._conn_state, "--")
        live = {"online": ("LIVE", FG_OK),
                "offline": ("OFFLINE", FG_OFF)}.get(self._conn_state,
                                                    ("LIVE", FG_DOWN))
        return {
            "status": status,
            "_live": live,
            "down": format_speed(self.last_down),
            "up": format_speed(self.last_up),
            "cpu": cpu_text.replace("CPU ", ""),
            "ram": ram_text.replace("RAM ", ""),
            "ping": self.ping.value,
            "jitter": self.ping.jitter_value,
            "local_ip": info.get("local_ip", "--"),
            "public_ip": info.get("public_ip", "--"),
            "adapter": shorten("All adapters" if self.adapter == ALL_ADAPTERS else self.adapter, 22),
            "session": (f"today {format_bytes(self.totals.daily_down + self.totals.daily_up)}"
                        f"  ·  up {format_duration(self.totals.session_seconds)}"
                        f"  ·  peak {format_speed(self.totals.peak_down)}"),
            "_spark": (list(self._spark_down), list(self._spark_up)),
            "_net": net_line,
            "_proc": proc_text,
        }

    def _on_drag_start(self, event: "tk.Event") -> None:
        if self.locked:
            self._flash_lock()
            return
        self._drag_offset = event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y()

    def _on_drag_move(self, event: "tk.Event") -> None:
        if self.locked or self._drag_offset is None: return
        self.tooltip.hide()
        dx, dy = self._drag_offset
        x = event.x_root - dx
        y = event.y_root - dy
        self._move_windows(x, y)

    def _on_drag_end(self, _event: "tk.Event") -> None:
        if self._drag_offset is None: return
        self._drag_offset = None
        if self.config.get("snap_edges"):
            x, y = self._snap_position(self.root.winfo_x(), self.root.winfo_y())
            self._move_windows(x, y)
        self._bind_to_taskbar_owner(force=True)
        self._taskbar_docked = self._position_in_taskbar(self.root.winfo_x(), self.root.winfo_y())
        self._raise_windows(force=True)
        self._save_position()

    def _on_right_click(self, event: "tk.Event") -> None:
        self.tooltip.hide()
        self.context_panel.show(event.x_root, event.y_root)

    def _on_toggle_autostart(self) -> None:
        wanted = bool(self.autostart_var.get())
        if not set_autostart(wanted): self.autostart_var.set(not wanted)

    def _tick(self) -> None:
        if self._closing: return
        try:
            down, up, down_bytes, up_bytes = self.monitor.sample()
            self.last_down, self.last_up = down, up
            self.totals.add(down_bytes, up_bytes)
            self.totals.note_speed(down, up)
            # Feed the rolling sparkline history with the true rates (bytes/s).
            # v2.18.1: it used to receive the per-tick byte *deltas*, which
            # are only numerically equal to the rate while the tick stays
            # exactly 1.0 s — timer drift skewed the chart.
            self._sparkline_push(down, up)
            self._refresh_labels(down, up)
            self._update_idle_state(down, up)
        except Exception:
            log.debug("sample failed", exc_info=True)
        now = time.monotonic()
        needs_system = self._include_sysload() or self.tooltip.visible
        if needs_system and now - self._last_system_sample >= SYSTEM_REFRESH_MS / 1000.0:
            try:
                self._update_system_labels()
            except Exception:
                log.debug("system sample failed", exc_info=True)
        try:
            # Latency probe runs on its own throttle (non-blocking).
            self.ping.maybe_probe()
            # v2.14.0: explicit online/offline verdict. v2.16.0: the card
            # stays minimal — the verdict feeds the tooltip/dashboard only.
            self._evaluate_connection()
            # v2.18.4: local/public IP + Wi-Fi signal are only fetched while
            # the tooltip is visible (every ~30s). Previously the app polled
            # api.ipify.org and ran netsh every 30s forever, even if the user
            # never opened the tooltip.
            if self.tooltip.visible:
                self._refresh_net_info()
            # Per-process speed sampling — off the UI thread since v2.18.1
            # (the full-table IO scan used to freeze the card every second).
            self._maybe_sample_proc_speed()
            # React to the Windows High Contrast accessibility theme being
            # toggled while the app runs; the card repaints with system colors.
            hc = is_high_contrast()
            if hc != self._high_contrast:
                self._high_contrast = hc
                self._card_shapes = []
                self._draw_card(self._card_w, self._card_h)
                self._apply_theme_colors()
            self._enforce_position()
            self._raise_windows()
            if self.bg_window is not None and not self._suppress_bg_sync:
                rx, ry = self.root.winfo_x(), self.root.winfo_y()
                if (self.bg_window.winfo_x(), self.bg_window.winfo_y()) != (rx, ry):
                    self._sync_layer_geometry(rx, ry, self._card_w, self._card_h)
            if now - self._last_adapter_refresh >= ADAPTER_REFRESH_INTERVAL:
                self.refresh_adapters()
                self._last_adapter_refresh = now
            if self.tooltip.visible and now - self._last_tooltip_refresh >= TOOLTIP_REFRESH_INTERVAL:
                self.tooltip.show(self._tooltip_data(), self.root)
                self._last_tooltip_refresh = now
        except Exception:
            log.debug("tick housekeeping failed", exc_info=True)
        self._after_id = self.root.after(REFRESH_MS, self._tick)

    def _is_interacting(self) -> bool:
        """True while the pointer is on the card or one of its popups is open."""
        if self._hovered or self.tooltip.visible:
            return True
        panel = getattr(self, "context_panel", None)
        if panel is not None:
            if panel.window is not None:
                return True
            dashboard = panel.dashboard
            if dashboard is not None and dashboard.window is not None:
                return True
        popup = getattr(self, "opacity_popup", None)
        return bool(popup is not None and popup.visible)

    def _update_idle_state(self, down: float, up: float) -> None:
        if not self.config.get("auto_hide"): return
        # v2.18.4: never fade while the user is hovering the card or has a
        # popup / tooltip open, and reset the counter on interaction so the
        # full 5 idle ticks have to elapse again afterwards.
        if self._is_interacting() or max(down, up) >= IDLE_BPS:
            self._idle_ticks = 0
            self._set_faded(False)
            return
        self._idle_ticks += 1
        if self._idle_ticks >= IDLE_TICKS:
            self._set_faded(True)

    def _idle_alpha(self) -> float:
        return max(0.12, round(self.opacity * IDLE_FACTOR, 2))

    def _set_faded(self, faded: bool) -> None:
        if faded == self._faded: return
        self._faded = faded
        try:
            # Fade the text layer too: fading only the card left the numbers
            # at full strength, so auto-hide barely did anything.
            self.root.attributes("-alpha", self._idle_alpha() if faded else 1.0)
            if self.bg_window is not None:
                self.bg_window.attributes("-alpha", self._idle_alpha() if faded else self._window_alpha())
        except tk.TclError:
            pass

    def _enforce_locked_position(self) -> None:
        """Pin the widget to the saved (x, y) — the user's explicit lock.

        v2.17.0: the comparison uses :data:`POSITION_DEADBAND` instead of
        exact equality. Under per-monitor DPI scaling Tk's ``geometry()``
        round-trip (set y -> ``winfo_y()``) can differ from the value that
        was set by ±1 px; an exact compare made this run ``geometry()``
        again on *every* tick, which surfaced as the card trembling up and
        down while locked on the taskbar.
        """
        x, y = self.config.get("x"), self.config.get("y")
        if not (isinstance(x, int) and isinstance(y, int)):
            return
        cx, cy = self.root.winfo_x(), self.root.winfo_y()
        if abs(cx - x) >= POSITION_DEADBAND or abs(cy - y) >= POSITION_DEADBAND:
            self._move_windows(x, y)

    def _enforce_position(self) -> None:
        """Single per-tick position arbiter (v2.17.0).

        Exactly ONE mover may reposition the widget per tick:

        * ``locked``  -> the saved position wins (the user pinned it there);
          the taskbar dock re-alignment is skipped entirely.
        * ``docked``  -> keep the card glued to the taskbar's inner edge.

        Before v2.17.0 both enforcers ran in the same ``_tick`` and could
        compute slightly different targets (live taskbar rect vs. the stale
        saved config); each tick the dock moved the card to its ideal and
        the lock moved it back — the widget visibly bounced up and down a
        few pixels every second while locked on the taskbar.
        """
        if self.locked:
            self._enforce_locked_position()
            return
        self._enforce_taskbar_dock()

    def _apply_theme_colors(self) -> None:
        """Refresh the cached text colors for the active theme / High Contrast.

        v2.18.4: in High Contrast mode the card surface is light (#F0F0F0),
        so the dark theme's light readings had ~1.1-1.5:1 contrast and were
        unreadable. Text now switches to dark HC colors on that surface.
        """
        if self._high_contrast:
            colors = {
                "down_icon": HC_TEXT, "up_icon": HC_TEXT,
                "down_value": HC_TEXT, "up_value": HC_TEXT,
                "cpu_badge": HC_DIM, "ram_badge": HC_DIM,
            }
        else:
            colors = {
                "down_icon": FG_DOWN, "up_icon": FG_UP,
                "down_value": FG_DOWN, "up_value": FG_UP,
                "cpu_badge": FG_CPU, "ram_badge": FG_RAM,
            }
        # Let _set_text do the bookkeeping: pre-updating _current_colors here
        # would make _set_text believe the color was unchanged and skip the
        # canvas itemconfig call entirely.
        for key, color in colors.items():
            if key in self._current_texts:
                self._set_text(key, self._current_texts[key], color)
            else:
                self._current_colors[key] = color
        if hasattr(self, "last_down"):
            self._refresh_labels(self.last_down, self.last_up)

    def _refresh_labels(self, down: float, up: float) -> None:
        alert_bps = self._alert_bps
        down_text = format_speed(down)
        up_text = format_speed(up)
        if self._high_contrast:
            down_fg, up_fg, alert_fg = HC_TEXT, HC_TEXT, HC_ALERT
        else:
            down_fg, up_fg, alert_fg = FG_DOWN, FG_UP, FG_ALERT
        self._set_text("down_value", down_text,
                       alert_fg if alert_bps and down >= alert_bps else down_fg)
        self._set_text("up_value", up_text,
                       alert_fg if alert_bps and up >= alert_bps else up_fg)

    def render_state(self) -> Dict[str, Any]:
        """Return the geometry/opacity contract used by visual regression tests."""
        return {
            "version": APP_VERSION,
            "width": int(self._card_w),
            "height": int(self._card_h),
            "text_alpha": 1.0,
            "background_alpha": float(self._window_alpha()),
            "layers_aligned": (
                self.bg_window is None or
                (self.root.winfo_x(), self.root.winfo_y()) ==
                (self.bg_window.winfo_x(), self.bg_window.winfo_y())
            ),
        }

    def quit(self) -> None:
        if self._closing: return
        self._closing = True
        for handle in (self._after_id, self._tip_after_id, self._hide_after_id,
                       self._flash_after_id, self._save_after_id,
                       self._zorder_after_id, self._ui_queue_after_id):
            if handle is not None:
                try: self.root.after_cancel(handle)
                except tk.TclError: pass
        self._after_id = self._tip_after_id = self._hide_after_id = None
        self._flash_after_id = self._save_after_id = None
        self._zorder_after_id = self._ui_queue_after_id = None
        self.tooltip.hide()
        self.context_panel.close()
        self.opacity_popup.close()
        self._save_position()
        self.totals.flush()
        try:
            if self.bg_window is not None:
                self.bg_window.destroy()
        except tk.TclError:
            pass
        try: self.root.destroy()
        except tk.TclError: pass

    def run(self) -> None:
        try: self.root.mainloop()
        except KeyboardInterrupt: self.quit()


_instance_mutex: Any = None


def claim_single_instance() -> bool:
    """A second launch used to stack another widget on the taskbar."""
    global _instance_mutex
    if not IS_WINDOWS:
        return True
    try:
        # v2.18.1: plain ``windll.kernel32.GetLastError()`` can return a stale
        # value — intervening ctypes calls may clobber the thread's last
        # error between the API call and the read. ``use_last_error=True`` +
        # ``ctypes.get_last_error()`` is the documented-safe pattern.
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        _instance_mutex = kernel32.CreateMutexW(None, 1, f"Local\\{APP_NAME}_singleton")
        if not _instance_mutex:
            return True  # could not create the mutex — fail open
        return ctypes.get_last_error() != ERROR_ALREADY_EXISTS
    except Exception:
        return True


def main() -> int:
    setup_logging()
    # Sentinel line: after a reboot, a fresh "startup: launched" entry here
    # proves Windows actually ran the app (any failure happened later);
    # its absence means Windows never launched it (registry/antivirus).
    log.info("startup: launched exe=%s argv=%r frozen=%s",
             sys.executable, sys.argv, bool(getattr(sys, "frozen", False)))
    if "--version" in sys.argv or "-v" in sys.argv:
        print(f"{APP_NAME} {APP_VERSION}")
        return 0
    # NetSpeedTray is Windows-only: the z-order/taskbar glue, the autostart
    # registry key and the high-contrast/DPI helpers all call into user32.
    # Bail out cleanly on macOS/Linux instead of crashing inside Tk.
    if not IS_WINDOWS:
        print(f"{APP_NAME} {APP_VERSION} is Windows-only.", file=sys.stderr)
        print("It uses the Windows taskbar/DPI/registry APIs and does not run "
              "on macOS or Linux.", file=sys.stderr)
        return 1
    # Multi-DPI V2 awareness for crisp rendering across multi-monitor setups.
    # Named constants kept next to their use; the values are documented in the
    # constants block at the top of the file.
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(
            ctypes.c_void_p(DPI_AWARENESS_PER_MONITOR_V2))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(DPI_AWARENESS_PER_MONITOR)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
    if "--enable-autostart" in sys.argv:
        _cli_feedback("Auto-start enabled" if set_autostart(True) else "Failed")
        return 0
    if "--disable-autostart" in sys.argv:
        _cli_feedback("Auto-start disabled" if set_autostart(False) else "Failed")
        return 0
    if "--check-startup" in sys.argv:
        return print_startup_diagnostics()
    if "--reset-config" in sys.argv:
        try:
            os.remove(CONFIG_PATH)
            print(f"Removed {CONFIG_PATH}")
        except OSError:
            print("No config file to remove")
        return 0
    if "--check-updates" in sys.argv:
        checker = UpdateChecker()
        data = checker.fetch_latest()
        if data is None:
            print(f"Update check failed: {checker.error}")
            return 1
        latest = UpdateChecker.latest_version(data)
        print(f"Current: {APP_VERSION}  Latest: {latest}")
        if UpdateChecker.is_newer(latest, APP_VERSION):
            print("Update available.")
            return 2
        print("Up to date.")
        return 0
    if not claim_single_instance():
        log.warning("another instance is already running")
        try:
            ctypes.windll.user32.MessageBoxW(
                0, f"{APP_NAME} is already running.", APP_NAME, MB_ICONINFORMATION)
        except Exception:
            pass
        return 0
    # Repair a "says ON but Windows skips it" autostart entry before the UI
    # comes up (stale exe path after a move, or a Task Manager disable flag).
    ensure_autostart_healthy()
    try:
        SpeedWidget().run()
    except Exception:
        # Windowed exe builds have no console: without this the app would die
        # invisibly at logon. Log it AND show it so the cause is actionable.
        log.exception("fatal error")
        try:
            ctypes.windll.user32.MessageBoxW(
                0, f"{APP_NAME} failed to start:\n\n{traceback.format_exc()[:800]}",
                APP_NAME, MB_ICONERROR)
        except Exception:
            pass
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
