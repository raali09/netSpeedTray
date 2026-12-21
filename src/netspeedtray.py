from __future__ import annotations

import atexit
from contextlib import contextmanager
import ctypes
from datetime import date
import hashlib
import json
import logging
import os
import queue
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
import urllib.error
import urllib.request
import webbrowser

APP_NAME = "NetSpeedTray"
DEVELOPER_LINE = "Design and Developer: Ali Rahmani  (github.com/raali09)"
GITHUB_REPO = "raali09/NetSpeedTray"
GITHUB_LATEST_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"

CONFIG_DIR = os.path.join(
    os.environ.get("APPDATA") or os.path.expanduser("~"), APP_NAME
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
UPDATER_DIR = os.path.join(CONFIG_DIR, "updater")
LOG_PATH = os.path.join(CONFIG_DIR, "netspeedtray.log")

log = logging.getLogger(APP_NAME)


def setup_logging() -> None:
    """INFO by default (captures launch sentinel); NETSPEEDTRAY_DEBUG=1 for DEBUG.

    Called as early as possible — at import time, before the third-party
    imports below — so that a failure under pythonw.exe (no console, CWD
    often C:\\Windows\\System32 at logon) still leaves a log line behind.
    """
    if log.handlers:
        return
    log.setLevel(
        logging.DEBUG if os.environ.get("NETSPEEDTRAY_DEBUG") else logging.INFO
    )
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 512 * 1024:
            os.replace(LOG_PATH, LOG_PATH + ".old")
        handler: logging.Handler = logging.FileHandler(LOG_PATH, encoding="utf-8")
    except OSError:
        handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)


def _show_fatal_error(message: str) -> None:
    """Best-effort error dialog + stderr print for windowed (no-console) builds."""
    try:
        # 0x10 == MB_ICONERROR; the named constant is defined further down.
        ctypes.windll.user32.MessageBoxW(0, message, APP_NAME, 0x10)
    except Exception:
        pass
    try:
        if sys.stderr is not None:
            print(message, file=sys.stderr)
    except Exception:
        pass


def _fail_import(module: str, exc: BaseException, hint: str = "") -> None:
    """Log, show a dialog and exit when a required module cannot be imported."""
    message = f"{APP_NAME} could not start: failed to import {module}.\n\n{exc}"
    if hint:
        message += f"\n\n{hint}"
    log.critical("import failed for %s: %s", module, exc, exc_info=True)
    _show_fatal_error(message)
    raise SystemExit(1)


# Logging must be live before any non-stdlib import: under pythonw.exe an
# ImportError at module import time used to kill the process silently.
setup_logging()

try:
    import tkinter as tk
    import tkinter.font as tkfont
    from tkinter import simpledialog
except Exception as _exc:  # pragma: no cover - depends on the Python build
    _fail_import(
        "tkinter", _exc, "Reinstall Python with the 'tcl/tk and IDLE' option enabled."
    )

try:
    import psutil
except ImportError as _exc:
    _fail_import("psutil", _exc, "Install it with:\n    pip install psutil")

try:
    from net_speed.utils import (
        list_adapters,
        adapter_status_map,
        format_speed,
        format_bytes,
        format_duration,
        shorten,
        compare_versions,
    )
except ImportError as _exc:
    _fail_import(
        "net_speed.utils",
        _exc,
        "Run NetSpeedTray from the project folder (src/ must contain net_speed/).",
    )

try:
    import winreg
except ImportError:
    winreg = None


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
    return "2.18.5"


APP_VERSION = _read_version()

# ---------------------------------------------------------------------------
# Constants & Theme Palette
# ---------------------------------------------------------------------------
IS_WINDOWS = sys.platform == "win32"
REFRESH_MS = 1000
TOOLTIP_DELAY_MS = 320
PROCESS_SCAN_INTERVAL = 5.0
ADAPTER_REFRESH_INTERVAL = 30.0
TOOLTIP_REFRESH_INTERVAL = 2.0
SYSTEM_REFRESH_MS = 3000
TOTALS_SAVE_INTERVAL = 30.0
NET_INFO_REFRESH_INTERVAL = 30.0
EDGE_MARGIN = 10
SNAP_DISTANCE = 24
DRAG_THRESHOLD_PX = 3
UPDATE_CHECK_DELAY_MS = 1800
CONFIG_SAVE_DEBOUNCE_MS = 700
PING_INTERVAL = 8.0
OFFLINE_CONFIRM_ROUNDS = 3
TASKBAR_PROBE_INTERVAL = 1.0
TASKBAR_CACHE_TTL = 2.0
# Adaptive z-order: run fast while the widget keeps losing z-order (e.g. right
# after a primary-display swap or while dragging), then throttle back to idle.
ZORDER_INTERVAL_ACTIVE = 0.15
ZORDER_INTERVAL_IDLE = 0.75
ZORDER_IDLE_GRACE = 5.0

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
BG_HOVER = "#243343"

BG_TRANSPARENT_KEY = "#0A0B0C"
FG_TRANSPARENT_KEY = "#0D0E0F"
SHADOW_COLOR = "#071019"
TEXT_SHADOW_OFFSET = 1


def dpi_scale(widget: tk.Misc) -> float:
    """Return effective DPI scaling factor for a widget (1.0 at 96 DPI).

    Prefers ``user32.GetDpiForWindow(hwnd)`` (Windows 10 1607+) so the real
    per-monitor DPI of the window is used — Tk's ``winfo_fpixels("1i")`` can
    lag behind when the widget is moved to a monitor with a different scale.
    Falls back to Tk on older Windows or if the call fails.
    """
    u = user32()
    if u is not None:
        try:
            get_dpi = getattr(u, "GetDpiForWindow", None)
            if get_dpi is not None:
                hwnd = int(widget.winfo_id())
                parent = u.GetParent(hwnd)
                dpi = int(get_dpi(parent or hwnd))
                if dpi > 0:
                    return max(1.0, dpi / 96.0)
        except Exception:
            pass
    try:
        return max(1.0, float(widget.winfo_fpixels("1i")) / 96.0)
    except Exception:
        return 1.0


def scale_pts(widget: tk.Misc, pts: int) -> int:
    """Scale a font point size according to the widget's system DPI."""
    return max(6, int(round(pts * dpi_scale(widget))))


def scale_px(widget: tk.Misc, px: int) -> int:
    """Scale a pixel dimension according to the widget's system DPI."""
    return max(1, int(round(px * dpi_scale(widget))))


def format_speed_live(bytes_per_sec: float) -> str:
    """Format live throughput with stable decimals across unit boundaries."""
    try:
        bps = max(0.0, float(bytes_per_sec))
    except (TypeError, ValueError):
        return "0.0 KB/s"
    kb = bps / 1024.0
    if kb < 1023.95:
        return f"{kb:.1f} KB/s"
    mb = kb / 1024.0
    if mb < 1023.5:
        return f"{mb:.0f} MB/s" if mb >= 99.95 else f"{mb:.1f} MB/s"
    gb = mb / 1024.0
    return f"{gb:.0f} GB/s" if gb >= 99.95 else f"{gb:.1f} GB/s"


def _resolve_font_family() -> str:
    """Pick the best available UI font on this Windows install."""
    candidates = (
        "Segoe UI Variable Text",
        "Segoe UI",
        "Tahoma",
        "Microsoft YaHei UI",
        "DejaVu Sans",
    )
    try:
        available = set(tkfont.families())
    except Exception:
        # No Tk root yet (import time). Re-resolved once root exists.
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
UI_VERSION = 22

# Corner-radius appearance choices (user-selectable from the menu).
CORNER_RADIUS_CHOICES = {
    "sharp": 0,
    "small": 4,
    "medium": 7,  # historic default
    "large": 11,
    "pill": 16,
}
DEFAULT_CORNER_RADIUS = "medium"

# Sparkline (mini speed chart) configuration.
SPARKLINE_SAMPLES = 60  # 60 seconds of history at 1 Hz
SPARKLINE_WIDTH = 150
SPARKLINE_HEIGHT = 38

WINDOW_WIDTH = 0
CARD_BORDER = 1
CONTENT_PAD_X = 2
CONTENT_PAD_Y = 0
ICON_GAP = 1
SEP_PAD = 1
VALUE_SAMPLE = "999 MB/s"
VALUE_SAMPLES = (
    "1023.9 KB/s",
    "999.9 KB/s",
    "1023 MB/s",
    "99.9 MB/s",
    "1023 GB/s",
)
GLYPH_PAD_X = 4
GLYPH_PAD_Y = 4

# Win32 constants
GWL_EXSTYLE = -20
GWLP_HWNDPARENT = -8
GWLP_WNDPROC = -4
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
MONITOR_DEFAULTTONEAREST = 2
SWP_NOACTIVATE = 0x0010
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_FRAMECHANGED = 0x0020
HWND_TOPMOST = -1
CREATE_NO_WINDOW = 0x08000000
MB_ICONERROR = 0x00000010
MB_ICONINFORMATION = 0x00000040
ERROR_ALREADY_EXISTS = 183
DPI_AWARENESS_PER_MONITOR_V2 = -4
DPI_AWARENESS_PER_MONITOR = 2
SPI_GETHIGHCONTRAST = 0x0042
HCF_HIGHCONTRASTON = 0x00000001
COLOR_WINDOW = 5
COLOR_WINDOWFRAME = 6
COLOR_WINDOWTEXT = 8
COLOR_HIGHLIGHT = 13
WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016

DEFAULT_CONFIG: Dict[str, Any] = {
    "x": None,
    "y": None,
    "locked": False,
    "opacity": DEFAULT_OPACITY,
    "adapter": ALL_ADAPTERS,
    "show_sysload": True,
    "compact": False,
    "ui_version": UI_VERSION,
    "auto_hide": False,
    "snap_edges": True,
    "alert_mbps": 0.0,
    "font_size": DEFAULT_FONT_SIZE,
    "corner_radius": DEFAULT_CORNER_RADIUS,
    "ping_host": "",
    "ping_port": 53,
    "show_public_ip": False,
    "daily_date": "",
    "daily_down": 0,
    "daily_up": 0,
    "check_updates_on_start": True,
}
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_APPROVED_KEY = (
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
)
AUTOSTART_TASK_NAME = APP_NAME
# 12-byte REG_BINARY written under StartupApproved\Run: first byte 0x02 means
# "enabled" (0x03 / odd values mean disabled by Task Manager / Settings).
STARTUP_ENABLED_HEADER = b"\x02" + b"\x00" * 11


class _StopLoop(Exception):
    """Internal control-flow signal to break out of a nested adapter scan."""


# ---------------------------------------------------------------------------
# Win32 API & System Helpers
# ---------------------------------------------------------------------------
class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", ctypes.c_ulong),
    ]


class HIGHCONTRASTW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("dwFlags", ctypes.c_uint),
        ("lpszDefaultScheme", ctypes.c_void_p),
    ]


MONITOR_ENUM_PROC = (
    ctypes.WINFUNCTYPE(
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(RECT),
        ctypes.c_ssize_t,
    )
    if IS_WINDOWS
    else None
)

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
        u.FindWindowW.restype = vp
        u.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        u.FindWindowExW.restype = vp
        u.FindWindowExW.argtypes = [vp, vp, ctypes.c_wchar_p, ctypes.c_wchar_p]
        u.GetWindowRect.restype = ci
        u.GetWindowRect.argtypes = [vp, ctypes.POINTER(RECT)]
        u.GetParent.restype = vp
        u.GetParent.argtypes = [vp]
        u.MonitorFromPoint.restype = vp
        u.MonitorFromPoint.argtypes = [POINT, cu]
        u.MonitorFromWindow.restype = vp
        u.MonitorFromWindow.argtypes = [vp, cu]
        u.GetMonitorInfoW.restype = ci
        u.GetMonitorInfoW.argtypes = [vp, ctypes.POINTER(MONITORINFO)]
        u.GetWindowLongW.restype = cl
        u.GetWindowLongW.argtypes = [vp, ci]
        u.SetWindowLongW.restype = cl
        u.SetWindowLongW.argtypes = [vp, ci, cl]
        if hasattr(u, "SetWindowLongPtrW"):
            u.SetWindowLongPtrW.restype = vp
            u.SetWindowLongPtrW.argtypes = [vp, ci, vp]
        else:
            u.SetWindowLongPtrW = u.SetWindowLongW
        u.SetWindowPos.restype = ci
        u.SetWindowPos.argtypes = [vp, vp, ci, ci, ci, ci, cu]
        u.EnumDisplayMonitors.restype = ci
        u.EnumDisplayMonitors.argtypes = [vp, vp, MONITOR_ENUM_PROC, ctypes.c_ssize_t]
        u.GetForegroundWindow.restype = vp
        u.GetForegroundWindow.argtypes = []
        u.GetClassNameW.restype = ci
        u.GetClassNameW.argtypes = [vp, ctypes.c_wchar_p, ci]
        u.SystemParametersInfoW.restype = ci
        u.SystemParametersInfoW.argtypes = [cu, cu, vp, cu]
        u.GetSysColor.restype = cu
        u.GetSysColor.argtypes = [ci]
        u.IsWindow.restype = ci
        u.IsWindow.argtypes = [vp]
        u.IsWindowVisible.restype = ci
        u.IsWindowVisible.argtypes = [vp]
        u.CallWindowProcW.restype = ctypes.c_ssize_t
        u.CallWindowProcW.argtypes = [
            vp, vp, cu, ctypes.c_size_t, ctypes.c_ssize_t,
        ]
        try:
            # Windows 10 1607+; absent on older builds (fallback in dpi_scale).
            u.GetDpiForWindow.restype = cu
            u.GetDpiForWindow.argtypes = [vp]
        except Exception:
            pass
    except Exception:
        pass
    _USER32 = u
    return u


def _colorref_to_hex(colorref: int) -> str:
    r = colorref & 0xFF
    g = (colorref >> 8) & 0xFF
    b = (colorref >> 16) & 0xFF
    return f"#{r:02X}{g:02X}{b:02X}"


def _is_light_hex(color_hex: str) -> bool:
    try:
        h = color_hex.lstrip("#")
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
        return lum >= 128.0
    except Exception:
        return False


def get_high_contrast_palette() -> Dict[str, Any]:
    """Build a readable palette from live Windows High Contrast system colors."""
    surface = "#FFFFFF"
    border = "#000000"
    text = "#000000"
    accent = "#0033AA"
    u = user32()
    if u is not None:
        try:
            surface = _colorref_to_hex(int(u.GetSysColor(COLOR_WINDOW)))
            border = _colorref_to_hex(int(u.GetSysColor(COLOR_WINDOWFRAME)))
            text = _colorref_to_hex(int(u.GetSysColor(COLOR_WINDOWTEXT)))
            accent = _colorref_to_hex(int(u.GetSysColor(COLOR_HIGHLIGHT)))
        except Exception:
            pass
    light = _is_light_hex(surface)
    return {
        "surface": surface,
        "border": border,
        "separator": border,
        "text": text,
        "down": accent if not light else "#0033AA",
        "up": "#FFCC00" if not light else "#883300",
        "cpu": text,
        "ram": text,
        "alert": "#FF4444" if not light else "#B00020",
        "shadow": False,
    }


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


def is_fullscreen_app_active(own_hwnds: Tuple[int, ...] = ()) -> bool:
    """True when the foreground window covers its entire monitor (game/video)."""
    u = user32()
    if u is None:
        return False
    try:
        fg = u.GetForegroundWindow()
        if not fg or fg in own_hwnds:
            return False
        cls_buf = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(fg, cls_buf, 64)
        cls_name = cls_buf.value
        if cls_name in (
            "Progman",
            "WorkerW",
            "Shell_TrayWnd",
            "Shell_SecondaryTrayWnd",
            "Windows.UI.Core.CoreWindow",
        ):
            return False
        rect = _window_rect(u, fg)
        if not rect:
            return False
        hmon = u.MonitorFromWindow(fg, MONITOR_DEFAULTTONEAREST)
        if not hmon:
            return False
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if not u.GetMonitorInfoW(hmon, ctypes.byref(info)):
            return False
        m = info.rcMonitor
        l, t, r, b = rect
        return l <= m.left and t <= m.top and r >= m.right and b >= m.bottom
    except Exception:
        return False


_taskbar_cache: Tuple[float, List[Tuple[Any, Tuple[int, int, int, int]]]] = (0.0, [])


def _valid_taskbar_hwnd(u, hwnd) -> bool:
    """True when ``hwnd`` is a live, visible taskbar window.

    Early in the logon sequence Explorer may have created the tray window but
    not shown it yet; binding to such a handle leaves the widget owned by an
    invisible window. Such handles are skipped and re-queried on the next tick.
    """
    if not hwnd:
        return False
    try:
        if not u.IsWindow(hwnd) or not u.IsWindowVisible(hwnd):
            return False
    except Exception:
        return False
    return True


def taskbar_entries(force: bool = False) -> List[Tuple[Any, Tuple[int, int, int, int]]]:
    """Every visible taskbar HWND and its bounding rect (primary + secondary)."""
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
        if _valid_taskbar_hwnd(u, primary_hwnd):
            rect = _window_rect(u, primary_hwnd)
            if rect:
                entries.append((primary_hwnd, rect))
        sec_hwnd = None
        for _ in range(16):
            sec_hwnd = u.FindWindowExW(None, sec_hwnd, "Shell_SecondaryTrayWnd", None)
            if not sec_hwnd:
                break
            if not _valid_taskbar_hwnd(u, sec_hwnd):
                continue
            rect = _window_rect(u, sec_hwnd)
            if rect:
                entries.append((sec_hwnd, rect))
    except Exception:
        log.debug("taskbar_entries failed", exc_info=True)
    _taskbar_cache = (now, entries)
    return entries


def is_high_contrast() -> bool:
    """True when the Windows High Contrast accessibility theme is active."""
    if not IS_WINDOWS:
        return False
    u = user32()
    if u is None:
        return False
    try:
        hc = HIGHCONTRASTW()
        hc.cbSize = ctypes.sizeof(HIGHCONTRASTW)
        if u.SystemParametersInfoW(
            SPI_GETHIGHCONTRAST, ctypes.sizeof(hc), ctypes.byref(hc), 0
        ):
            return bool(hc.dwFlags & HCF_HIGHCONTRASTON)
    except Exception:
        log.debug("high-contrast probe failed", exc_info=True)
    return False


def taskbar_entry_near(
    near_x: Optional[int] = None,
    near_y: Optional[int] = None,
) -> Optional[Tuple[Any, Tuple[int, int, int, int]]]:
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


def taskbar_bounds(
    near_x: Optional[int] = None,
    near_y: Optional[int] = None,
) -> Optional[Tuple[int, int, int, int]]:
    entry = taskbar_entry_near(near_x, near_y)
    return entry[1] if entry else None


# ---------------------------------------------------------------------------
# Configuration & Usage Totals
# ---------------------------------------------------------------------------
class Config:
    def __init__(self, path: str = CONFIG_PATH) -> None:
        self.path = path
        self.data: Dict[str, Any] = dict(DEFAULT_CONFIG)
        self.loaded_keys: set[str] = set()
        self._batch_suspended = False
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
        if self.data.get("corner_radius") not in CORNER_RADIUS_CHOICES:
            self.data["corner_radius"] = DEFAULT_CORNER_RADIUS
        if not isinstance(self.data.get("adapter"), str):
            self.data["adapter"] = ALL_ADAPTERS
        if not isinstance(self.data.get("ping_host"), str):
            self.data["ping_host"] = ""
        else:
            self.data["ping_host"] = self.data["ping_host"].strip()
        try:
            self.data["ping_port"] = max(
                1, min(65535, int(self.data.get("ping_port", 53)))
            )
        except (TypeError, ValueError):
            self.data["ping_port"] = 53
        try:
            self.data["ui_version"] = max(0, int(self.data.get("ui_version", 0)))
        except (TypeError, ValueError):
            self.data["ui_version"] = 0
        for flag in (
            "locked",
            "show_sysload",
            "compact",
            "auto_hide",
            "snap_edges",
            "check_updates_on_start",
            "show_public_ip",
        ):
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
        """Run forward-only schema migrations keyed on ``ui_version``."""
        # ``self.data`` starts as a copy of DEFAULT_CONFIG, which already holds
        # the *current* UI_VERSION. Reading it directly would make every
        # migration a no-op for old config files that predate the key, while
        # treating a brand-new install (no file at all) as version 0 would
        # write a config file on first launch for no reason.
        if "ui_version" in self.loaded_keys:
            raw_version = self.data.get("ui_version", 0)
        elif self.loaded_keys:
            raw_version = 0          # existing config from before ui_version existed
        else:
            raw_version = self.data.get("ui_version", UI_VERSION)  # fresh install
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
            self.data.setdefault("corner_radius", DEFAULT_CORNER_RADIUS)
            self.data.setdefault("ping_host", "")
            self.data.setdefault("ping_port", 53)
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
        if save and not self._batch_suspended:
            self.save()

    def set_many(self, items: Dict[str, Any], save: bool = True) -> None:
        self.data.update(items)
        if save and not self._batch_suspended:
            self.save()

    @contextmanager
    def batch(self) -> Iterator[Config]:
        self._batch_suspended = True
        try:
            yield self
        finally:
            self._batch_suspended = False
            self.save()


class SpeedMonitor:
    def __init__(self, adapter: str = ALL_ADAPTERS) -> None:
        self.adapter = adapter
        self._last_recv = self._last_sent = 0
        self._last_recv, self._last_sent = self._read_counters()
        self._last_time = time.monotonic()

    def set_adapter(self, adapter: str) -> None:
        self.adapter = adapter
        # Reset before reading so a missing new adapter cannot inherit the
        # previous adapter's byte counters.
        self._last_recv = self._last_sent = 0
        self._last_recv, self._last_sent = self._read_counters()
        self._last_time = time.monotonic()

    def _read_counters(self) -> Tuple[int, int]:
        try:
            if self.adapter == ALL_ADAPTERS:
                # Sum per-NIC counters and skip loopback interfaces: on some
                # systems the aggregate counter includes loopback traffic,
                # which would double-count localhost transfers. Falls back to
                # the aggregate call if per-NIC data is unavailable.
                try:
                    per_nic = psutil.net_io_counters(pernic=True) or {}
                except Exception:
                    per_nic = {}
                if isinstance(per_nic, dict) and per_nic:
                    recv = sent = 0
                    for name, entry in per_nic.items():
                        low = str(name).strip().lower()
                        if low == "lo" or "loopback" in low:
                            continue
                        recv += int(entry.bytes_recv)
                        sent += int(entry.bytes_sent)
                    return recv, sent
                c = psutil.net_io_counters()
                return (c.bytes_recv, c.bytes_sent) if c else (0, 0)
            entry = (psutil.net_io_counters(pernic=True) or {}).get(self.adapter)
            return (
                (entry.bytes_recv, entry.bytes_sent)
                if entry
                else (self._last_recv, self._last_sent)
            )
        except Exception:
            return self._last_recv, self._last_sent

    def sample(self) -> Tuple[float, float, int, int]:
        recv, sent = self._read_counters()
        now = time.monotonic()
        elapsed = now - self._last_time
        if elapsed <= 0:
            return 0.0, 0.0, 0, 0
        down_bytes = max(0, recv - self._last_recv)
        up_bytes = max(0, sent - self._last_sent)
        self._last_recv, self._last_sent, self._last_time = recv, sent, now
        return down_bytes / elapsed, up_bytes / elapsed, down_bytes, up_bytes


class TotalsTracker:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.peak_down = self.peak_up = 0.0
        self.session_down = self.session_up = 0
        self.session_start = time.monotonic()
        today = date.today().isoformat()
        stored = str(config.get("daily_date", ""))
        # Match add(): only roll over when the calendar genuinely advanced so
        # a backwards clock adjustment before startup cannot wipe saved totals.
        if stored and today > stored:
            config.set_many(
                {"daily_date": today, "daily_down": 0, "daily_up": 0}, save=False
            )
        elif not stored:
            config.set("daily_date", today, save=False)
        self.daily_down = int(config.get("daily_down", 0))
        self.daily_up = int(config.get("daily_up", 0))
        self._last_save = time.monotonic()

    def add(self, down_bytes: int, up_bytes: int) -> None:
        today = date.today().isoformat()
        stored = str(self.config.get("daily_date", ""))
        if stored and today > stored:
            self.config.set_many(
                {"daily_date": today, "daily_down": 0, "daily_up": 0}, save=False
            )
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
        self.config.set_many(
            {
                "daily_date": date.today().isoformat(),
                "daily_down": 0,
                "daily_up": 0,
            },
            save=True,
        )
        self._last_save = time.monotonic()

    def flush(self) -> None:
        self.config.set_many(
            {"daily_down": self.daily_down, "daily_up": self.daily_up}, save=True
        )
        self._last_save = time.monotonic()

    @property
    def session_seconds(self) -> float:
        return time.monotonic() - self.session_start


# ---------------------------------------------------------------------------
# System Load, Process Scanner & Ping Monitor
# ---------------------------------------------------------------------------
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
        return (
            ("CPU --", "RAM --")
            if self.error
            else (f"CPU {self.cpu:2.0f}%", f"RAM {self.ram_percent:2.0f}%")
        )

    def text_full(self) -> str:
        if self.error:
            return "CPU/RAM unavailable"
        return (
            f"CPU {self.cpu:>3.0f}%   RAM {self.ram_percent:>3.0f}%  "
            f"({format_bytes(self.ram_used)} / {format_bytes(self.ram_total)})"
        )


class ProcessScanner:
    def __init__(self, top_n: int = 5) -> None:
        self.top_n = top_n
        self.rows: List[str] = ["scanning\u2026"]
        self._top_names: List[str] = []
        self._lock = threading.Lock()
        self._busy = False
        self._last_scan = 0.0
        # Keyed by (pid, create_time) to avoid PID reuse collisions.
        self._name_cache: Dict[Tuple[int, float], str] = {}

    def _name_for(self, pid: int, live_keys: set[Tuple[int, float]]) -> str:
        try:
            proc = psutil.Process(pid)
            key = (pid, proc.create_time())
            live_keys.add(key)
            with self._lock:
                cached = self._name_cache.get(key)
            if cached is not None:
                return cached
            name = proc.name()
            with self._lock:
                self._name_cache[key] = name
            return name
        except Exception:
            return f"pid {pid}"

    def maybe_scan(self, force: bool = False) -> None:
        now = time.monotonic()
        with self._lock:
            if self._busy or (
                not force and now - self._last_scan < PROCESS_SCAN_INTERVAL
            ):
                return
            self._busy = True
        threading.Thread(target=self._scan, daemon=True).start()

    def snapshot(self) -> List[str]:
        with self._lock:
            return list(self.rows)

    def top_names_snapshot(self) -> List[str]:
        """Exact (untruncated) process names from the most recent scan."""
        with self._lock:
            return list(self._top_names)

    def _scan(self) -> None:
        rows: List[str] = []
        top_names: List[str] = []
        live_keys: set[Tuple[int, float]] = set()
        try:
            counts: Dict[int, int] = {}
            denied = False
            try:
                connections = psutil.net_connections(kind="inet")
            except psutil.AccessDenied:
                connections, denied = [], True
            except Exception:
                connections = []
            for conn in connections:
                if conn.pid and conn.raddr:
                    counts[conn.pid] = counts.get(conn.pid, 0) + 1
            if not counts:
                rows = (
                    ["run as administrator for details"]
                    if denied
                    else ["no active connections"]
                )
            else:
                merged: Dict[str, int] = {}
                for pid, count in counts.items():
                    name = self._name_for(pid, live_keys)
                    merged[name] = merged.get(name, 0) + count
                ranked = sorted(merged.items(), key=lambda item: item[1], reverse=True)
                top_names = [name for name, _count in ranked[: self.top_n]]
                rows = [
                    f"  {shorten(name, 22).ljust(22)}{count:>3} conn"
                    for name, count in ranked[: self.top_n]
                ]
                if len(ranked) > self.top_n:
                    rows.append(f"  +{len(ranked) - self.top_n} more")
        except Exception:
            rows = ["unavailable"]
        finally:
            with self._lock:
                self.rows = rows
                self._top_names = top_names
                if live_keys:
                    self._name_cache = {
                        k: v for k, v in self._name_cache.items() if k in live_keys
                    }
                elif len(self._name_cache) > 512:
                    self._name_cache.clear()
                self._last_scan = time.monotonic()
                self._busy = False


class PingMonitor:
    """Non-blocking, thread-safe TCP latency and jitter probe (IPv4 + IPv6)."""

    DEFAULT_TARGETS: List[Tuple[str, int]] = [("1.1.1.1", 53), ("8.8.8.8", 53)]

    def __init__(self, host: str = "", port: int = 53) -> None:
        self._value = "--"
        self._jitter_value = "--"
        self._last = 0.0
        self._busy = False
        self._fail_streak = 0
        self._samples: List[float] = []
        self._lock = threading.Lock()
        self._targets: List[Tuple[str, int]] = []
        self.set_target(host, port)

    @property
    def value(self) -> str:
        with self._lock:
            return self._value

    @property
    def jitter_value(self) -> str:
        with self._lock:
            return self._jitter_value

    def snapshot(self) -> Tuple[str, str]:
        with self._lock:
            return self._value, self._jitter_value

    def set_target(self, host: str, port: int) -> None:
        host = (host or "").strip()
        if host:
            try:
                port_num = int(port)
            except (TypeError, ValueError):
                port_num = 53
            targets = [(host, max(1, min(65535, port_num)))]
        else:
            targets = list(self.DEFAULT_TARGETS)
        with self._lock:
            self._targets = targets
            self._samples.clear()
            self._fail_streak = 0
            self._value = "--"
            self._jitter_value = "--"

    def maybe_probe(self, force: bool = False) -> None:
        now = time.monotonic()
        with self._lock:
            if self._busy or (not force and now - self._last < PING_INTERVAL):
                return
            self._busy = True
            targets = list(self._targets)
        threading.Thread(target=self._probe, args=(targets,), daemon=True).start()

    def _probe(self, targets: Optional[List[Tuple[str, int]]] = None) -> None:
        if targets is None:
            with self._lock:
                targets = list(self._targets)
        result = "--"
        sample_ms: Optional[float] = None
        try:
            for host, port in targets:
                try:
                    t0 = time.perf_counter()
                    with socket.create_connection((host, port), timeout=0.75):
                        sample_ms = (time.perf_counter() - t0) * 1000.0
                        result = f"{sample_ms:.0f} ms"
                    break
                except OSError:
                    continue
        finally:
            with self._lock:
                if sample_ms is not None:
                    self._fail_streak = 0
                    self._samples.append(sample_ms)
                    if len(self._samples) > 10:
                        self._samples.pop(0)
                    if len(self._samples) >= 2:
                        diffs = [
                            abs(self._samples[i] - self._samples[i - 1])
                            for i in range(1, len(self._samples))
                        ]
                        jitter_res = f"{sum(diffs) / len(diffs):.0f} ms"
                    else:
                        jitter_res = "--"
                else:
                    self._fail_streak += 1
                    jitter_res = self._jitter_value if self._samples else "--"
                    if self._fail_streak >= OFFLINE_CONFIRM_ROUNDS:
                        result = "offline"

                self._value = result
                self._jitter_value = jitter_res
                self._last = time.monotonic()
                self._busy = False


# ---------------------------------------------------------------------------
# Autostart & Startup Diagnostics
# ---------------------------------------------------------------------------
def is_elevated() -> bool:
    """True when the current process runs with an elevated (admin) token."""
    if not IS_WINDOWS:
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _is_windows_store_path(path: str) -> bool:
    """True for Microsoft Store Python aliases living under ...\\WindowsApps."""
    return "windowsapps" in (path or "").lower()


def autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    exe = sys.executable
    pythonw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.exists(pythonw):
        exe = pythonw
    if _is_windows_store_path(exe):
        # Store Python is an app-execution alias; it is not always launchable
        # from the Run key at logon. Register it anyway, but log the caveat.
        log.warning(
            "startup: Python is the Microsoft Store build (%s); if logon start "
            "fails, install python.org Python or use the frozen exe",
            exe,
        )
    return f'"{exe}" "{os.path.abspath(__file__)}"'


def _command_paths(command: str) -> List[str]:
    """Split a Run command line into its path tokens (quoted or bare)."""
    paths: List[str] = []
    rest = (command or "").strip()
    while rest:
        if rest.startswith('"'):
            end = rest.find('"', 1)
            if end == -1:
                paths.append(rest[1:])
                break
            paths.append(rest[1:end])
            rest = rest[end + 1:].strip()
        else:
            token, _, rest = rest.partition(" ")
            paths.append(token)
            rest = rest.strip()
    return [p for p in paths if p]


def _parse_command_path(command: str) -> Optional[str]:
    paths = _command_paths(command)
    return paths[0] if paths else None


def _autostart_target_exists(command: str) -> bool:
    """True when every path registered in ``command`` still exists.

    App-execution aliases under ``WindowsApps`` may not be stat-able from
    every context, so they are not reported as missing.
    """
    paths = _command_paths(command)
    if not paths:
        return False
    for path in paths:
        if os.path.exists(path):
            continue
        if _is_windows_store_path(path):
            continue
        return False
    return True


def _autostart_matches_current(command: str) -> bool:
    """True when ``command`` is exactly what autostart_command() builds now."""
    return os.path.normcase(command.strip()) == os.path.normcase(
        autostart_command().strip()
    )


def _read_run_value() -> Optional[str]:
    if winreg is None:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            command, _type = winreg.QueryValueEx(key, APP_NAME)
        return str(command) if command else ""
    except (OSError, FileNotFoundError, TypeError):
        return None


def _delete_run_value() -> None:
    if winreg is None:
        return
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass
    except OSError:
        pass


def _run_schtasks(args: List[str]) -> Tuple[int, str]:
    """Run schtasks without flashing a console; returns (returncode, output)."""
    try:
        proc = subprocess.run(
            ["schtasks", *args],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
        )
        return proc.returncode, f"{proc.stdout or ''}{proc.stderr or ''}"
    except Exception as exc:
        log.debug("schtasks %r failed: %s", args, exc)
        return 1, str(exc)


_logon_task_cache: Tuple[float, bool] = (0.0, False)


def _logon_task_exists(force: bool = False) -> bool:
    """True when the elevated logon scheduled task is registered.

    Cached briefly (3 s) because ``schtasks`` is a process spawn and this is
    called while building menus and toggling the setting.
    """
    global _logon_task_cache
    if not IS_WINDOWS:
        return False
    now = time.monotonic()
    cached_at, cached = _logon_task_cache
    if not force and cached_at and now - cached_at < 3.0:
        return cached
    code, _ = _run_schtasks(["/Query", "/TN", AUTOSTART_TASK_NAME])
    exists = code == 0
    _logon_task_cache = (now, exists)
    return exists


def _create_logon_task() -> bool:
    """Register (or refresh) an ONLOGON task with the highest run level."""
    global _logon_task_cache
    code, out = _run_schtasks(
        [
            "/Create",
            "/TN", AUTOSTART_TASK_NAME,
            "/TR", autostart_command(),
            "/SC", "ONLOGON",
            "/RL", "HIGHEST",
            "/F",
        ]
    )
    if code != 0:
        log.warning("startup: schtasks /Create failed (%s): %s", code, out.strip())
    else:
        _logon_task_cache = (time.monotonic(), True)
    return code == 0


def _delete_logon_task() -> bool:
    global _logon_task_cache
    if not _logon_task_exists(force=True):
        return True
    code, out = _run_schtasks(["/Delete", "/TN", AUTOSTART_TASK_NAME, "/F"])
    if code != 0:
        log.warning("startup: schtasks /Delete failed (%s): %s", code, out.strip())
    else:
        _logon_task_cache = (time.monotonic(), False)
    return code == 0


def _startup_approved_disabled() -> bool:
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
    """Re-enable the Run entry in Task Manager / Settings > Startup apps.

    Deleting the value resets the toggle to its default (enabled). If the
    value cannot be deleted, the documented enabled REG_BINARY header
    (``0x02`` + eleven zero bytes) is written instead.
    """
    if winreg is None:
        return
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            try:
                winreg.DeleteValue(key, APP_NAME)
                return
            except FileNotFoundError:
                return
            except OSError:
                winreg.SetValueEx(
                    key, APP_NAME, 0, winreg.REG_BINARY, STARTUP_ENABLED_HEADER
                )
                return
    except FileNotFoundError:
        return
    except OSError:
        pass
    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(
                key, APP_NAME, 0, winreg.REG_BINARY, STARTUP_ENABLED_HEADER
            )
    except OSError:
        log.debug("startup: could not clear StartupApproved flag", exc_info=True)


def is_autostart_enabled() -> bool:
    """True when autostart is registered for *this* build and not disabled.

    Elevated builds are registered as an ONLOGON scheduled task (Windows
    silently skips HKCU\\Run entries whose target needs elevation); normal
    builds use HKCU\\Run. A stale path (exe moved / script renamed) or a
    Startup-apps disable flag counts as disabled.
    """
    if _logon_task_exists():
        return True
    command = _read_run_value()
    if not command or not command.strip():
        return False
    if not _autostart_matches_current(command):
        return False
    if not _autostart_target_exists(command):
        return False
    return not _startup_approved_disabled()


def set_autostart(enabled: bool) -> bool:
    if not IS_WINDOWS or winreg is None:
        return False
    elevated = is_elevated()
    try:
        if enabled:
            if elevated:
                # Windows skips HKCU\Run entries that require elevation, so an
                # elevated build registers a logon task with /RL HIGHEST.
                ok = _create_logon_task()
                if ok:
                    _delete_run_value()
                return ok
            _delete_logon_task()  # drop a stale elevated task if one exists
            with winreg.CreateKeyEx(
                winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.SetValueEx(
                    key, APP_NAME, 0, winreg.REG_SZ, autostart_command()
                )
            _clear_startup_approved_block()
            return True
        task_ok = _delete_logon_task()
        _delete_run_value()
        return task_ok
    except OSError as exc:
        log.warning("startup: could not update autostart: %s", exc)
        return False


def ensure_autostart_healthy() -> None:
    """Repair a broken autostart entry whose intent is ON."""
    if not IS_WINDOWS:
        return
    if _logon_task_exists():
        if is_elevated():
            # Refresh the task so a moved exe / renamed script is repaired.
            if not _create_logon_task():
                log.warning("startup: could not refresh logon task %s", AUTOSTART_TASK_NAME)
        else:
            log.info(
                "startup: logon task %s is registered (elevated task)", AUTOSTART_TASK_NAME
            )
        return
    command = _read_run_value()
    if command is None:
        return  # Autostart is off by intent; nothing to repair.
    if (
        not command.strip()
        or not _autostart_matches_current(command)
        or not _autostart_target_exists(command)
    ):
        log.warning(
            "startup: Run entry is stale (registered %r, expected %r); repairing",
            command,
            autostart_command(),
        )
        if not set_autostart(True):
            log.warning("startup: automatic repair of the Run entry failed")
        return
    if _startup_approved_disabled():
        log.warning(
            "startup: Windows had %s disabled in Startup apps; re-enabling", APP_NAME
        )
        _clear_startup_approved_block()


def _last_launch_line() -> str:
    try:
        with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as fh:
            launches = [line.strip() for line in fh if "startup: launched" in line]
    except OSError:
        return ""
    return launches[-1] if launches else ""


def startup_diagnostics_report() -> str:
    lines = [
        f"{APP_NAME} {APP_VERSION} - startup diagnostics",
        f"exe: {sys.executable}",
        f"frozen build: {bool(getattr(sys, 'frozen', False))}",
        f"elevated: {is_elevated()}",
        f"command to register: {autostart_command()}",
    ]
    if _is_windows_store_path(sys.executable):
        lines.append(
            "note: Microsoft Store Python (WindowsApps) — the Run key may not "
            "launch it reliably; prefer the frozen exe"
        )
    if winreg is None:
        lines.append("winreg unavailable on this platform")
        return "\n".join(lines)
    task_present = _logon_task_exists()
    lines.append(f"logon task '{AUTOSTART_TASK_NAME}' present: {task_present}")
    if task_present:
        lines.append("autostart is provided by the scheduled task (elevated build).")
        if not is_elevated():
            lines.append(
                "note: run as administrator to refresh/delete the elevated task."
            )
        last = _last_launch_line()
        lines.append(f"log file: {LOG_PATH}")
        lines.append(f"last recorded launch: {last or 'none yet'}")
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
    if not _autostart_matches_current(command):
        lines.append("PROBLEM: the Run entry does not match the current build")
        lines.append("       (it points at an older exe/script location).")
        lines.append("fix: run NetSpeedTray.exe --enable-autostart")
    if _startup_approved_disabled():
        lines.append("PROBLEM: Windows has this entry DISABLED in Startup apps")
        lines.append("       (Task Manager > Startup apps / Settings > Apps > Startup).")
        lines.append("fix: run NetSpeedTray.exe --enable-autostart")
    if is_elevated() and not task_present:
        lines.append(
            "note: this process is elevated; Windows skips HKCU\\Run entries that "
            "need elevation — enabling autostart from here uses a logon task."
        )
    last = _last_launch_line()
    lines.append(f"log file: {LOG_PATH}")
    lines.append(f"last recorded launch: {last or 'none yet'}")
    if (
        not _startup_approved_disabled()
        and _autostart_matches_current(command)
        and target
        and os.path.exists(target)
    ):
        lines.append(
            "Registry looks healthy. If the app still does not start after reboot:"
        )
        lines.append(
            " - reboot, then re-check the log above: a fresh 'startup: launched'"
        )
        lines.append("   line means the app ran and died later (see the log tail);")
        lines.append("   no new line means Windows never launched it.")
        lines.append(" - then check antivirus/Windows Security 'Protection history'.")
    return "\n".join(lines)


def _cli_feedback(message: str) -> None:
    if sys.stdout:
        print(message)
    if getattr(sys, "frozen", False):
        try:
            ctypes.windll.user32.MessageBoxW(0, message, APP_NAME, MB_ICONINFORMATION)
        except Exception:
            pass


def print_startup_diagnostics() -> int:
    report = startup_diagnostics_report()
    _cli_feedback(report)
    return 0 if "PROBLEM" not in report else 2


# ---------------------------------------------------------------------------
# Updater
# ---------------------------------------------------------------------------
class UpdateChecker:
    def __init__(self) -> None:
        self.latest: Optional[Dict[str, Any]] = None
        self.error = ""

    def fetch_latest(self) -> Optional[Dict[str, Any]]:
        """Fetch the latest published stable release metadata from GitHub."""
        headers = {"User-Agent": APP_NAME, "Accept": "application/vnd.github+json"}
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
                # Fallback: inspect releases list while ignoring drafts/pre-releases.
                try:
                    rel_url = f"https://api.github.com/repos/{GITHUB_REPO}/releases"
                    req2 = urllib.request.Request(rel_url, headers=headers)
                    with urllib.request.urlopen(req2, timeout=10) as resp2:
                        releases = json.loads(resp2.read().decode("utf-8"))
                        if isinstance(releases, list):
                            stable = [
                                r
                                for r in releases
                                if isinstance(r, dict)
                                and not r.get("draft")
                                and not r.get("prerelease")
                                and r.get("tag_name")
                            ]
                            if stable:
                                self.latest = stable[0]
                                self.error = ""
                                return self.latest
                except Exception:
                    log.debug("releases fallback failed", exc_info=True)
                self.latest = None
                self.error = "No stable releases published yet."
                return None
            self.error = f"HTTP Error {exc.code}: {exc.reason}"
            return None
        except Exception as exc:
            self.error = str(exc)
            return None
        self.latest = None
        self.error = "Unexpected response from GitHub."
        return None

    def check_async(self, callback: Callable[[Optional[Dict[str, Any]]], None]) -> None:
        def worker() -> None:
            data = self.fetch_latest()
            try:
                callback(data)
            except Exception:
                log.debug("update callback failed", exc_info=True)

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def latest_version(data: Dict[str, Any]) -> str:
        tag = data.get("tag_name") or data.get("name") or ""
        return str(tag).lstrip("vV")

    @staticmethod
    def find_exe_asset(data: Dict[str, Any]) -> Optional[Tuple[str, str]]:
        for asset in data.get("assets", []) or []:
            name = str(asset.get("name", ""))
            url = str(asset.get("browser_download_url", ""))
            if name.lower().endswith(".exe") and url.startswith("https://"):
                return name, url
        return None

    @staticmethod
    def find_checksum_for_asset(
        data: Dict[str, Any], asset_name: str
    ) -> Optional[str]:
        """Return expected SHA-256 hex digest if the release publishes one."""
        lower_name = asset_name.lower()
        candidates: List[str] = []
        for asset in data.get("assets", []) or []:
            name = str(asset.get("name", "")).lower()
            url = str(asset.get("browser_download_url", ""))
            if not url.startswith("https://"):
                continue
            if name in (
                f"{lower_name}.sha256",
                f"{lower_name}.sha256sum",
                "sha256sums",
                "sha256sums.txt",
            ):
                candidates.append(url)
        for url in candidates:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": APP_NAME})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    content = resp.read().decode("utf-8", errors="replace")
                for line in content.splitlines():
                    parts = line.strip().split()
                    if not parts:
                        continue
                    digest = parts[0].strip().lower()
                    if len(digest) != 64 or not all(
                        c in "0123456789abcdef" for c in digest
                    ):
                        continue
                    if len(parts) == 1:
                        return digest
                    target = parts[-1].lstrip("*").replace("\\", "/").split("/")[-1]
                    if target.lower() == lower_name:
                        return digest
            except Exception:
                log.debug("checksum fetch failed for %s", url, exc_info=True)
        return None

    @staticmethod
    def is_newer(latest: str, current: str) -> bool:
        return compare_versions(latest, current) > 0


def _ensure_updater_dir() -> str:
    try:
        os.makedirs(UPDATER_DIR, exist_ok=True)
        return UPDATER_DIR
    except OSError:
        return tempfile.gettempdir()


def _cleanup_old_backup() -> None:
    """Best-effort cleanup of leftover .old binary from a previous update."""
    if not getattr(sys, "frozen", False):
        return
    backup_exe = sys.executable + ".old"
    try:
        if os.path.exists(backup_exe):
            os.remove(backup_exe)
    except OSError:
        pass


def _safe_remove(path: str) -> None:
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def download_update(
    asset_url: str,
    dest_path: str,
    progress_cb: Optional[Callable[[float], None]] = None,
    expected_sha256: Optional[str] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Tuple[bool, str]:
    """Download an update exe, validating size and optional SHA-256 digest."""
    if not asset_url.startswith("https://"):
        return False, "Refusing non-HTTPS download URL."
    tmp_dest = dest_path + ".part"
    hasher = hashlib.sha256()
    try:
        os.makedirs(os.path.dirname(dest_path) or ".", exist_ok=True)
        req = urllib.request.Request(asset_url, headers={"User-Agent": APP_NAME})
        with urllib.request.urlopen(req, timeout=60) as resp:
            total = int(resp.headers.get("Content-Length", "0") or 0)
            read = 0
            with open(tmp_dest, "wb") as fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("Download cancelled.")
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
                    hasher.update(chunk)
                    read += len(chunk)
                    if progress_cb and total > 0:
                        try:
                            progress_cb(min(1.0, read / total))
                        except Exception:
                            pass
        if read == 0 or (total > 0 and read != total):
            raise IOError(f"Incomplete download ({read}/{total} bytes).")
        if expected_sha256:
            actual = hasher.hexdigest().lower()
            if actual != expected_sha256.lower():
                raise ValueError("SHA-256 checksum mismatch.")
        os.replace(tmp_dest, dest_path)
        return True, ""
    except InterruptedError:
        _safe_remove(tmp_dest)
        return False, "Download cancelled."
    except Exception as exc:
        _safe_remove(tmp_dest)
        log.warning("update download failed: %s", exc)
        return False, str(exc) or "Download failed."


def _bat_escape(path: str) -> str:
    """Escape percent signs so paths survive expansion inside a .bat script."""
    return path.replace("%", "%%")


def install_update(temp_exe: str) -> bool:
    """Spawn a helper batch that atomically swaps the running exe and restarts."""
    if not getattr(sys, "frozen", False):
        return False
    current_exe = sys.executable
    if not current_exe or not os.path.exists(current_exe) or not os.path.exists(temp_exe):
        return False
    updater_dir = _ensure_updater_dir()
    updater_path = os.path.join(updater_dir, "netspeedtray_updater.bat")
    backup_exe = current_exe + ".old"
    cur_name = os.path.basename(current_exe)
    backup_name = os.path.basename(backup_exe)

    e_cur = _bat_escape(current_exe)
    e_bak = _bat_escape(backup_exe)
    e_tmp = _bat_escape(temp_exe)
    e_cur_name = _bat_escape(cur_name)
    e_bak_name = _bat_escape(backup_name)

    try:
        with open(updater_path, "w", encoding="utf-8") as fh:
            fh.write("@echo off\r\n")
            # Avoid `timeout` which exits immediately when stdin is closed under CREATE_NO_WINDOW.
            fh.write("ping -n 3 127.0.0.1 >nul\r\n")
            fh.write(f'del /f /q "{e_bak}" >nul 2>&1\r\n')
            # Retry the rename: the exiting exe can hold its file lock for a
            # moment after the process ends (antivirus / slow handle release).
            fh.write("set /a renames=0\r\n")
            fh.write(":renameloop\r\n")
            fh.write(f'rename "{e_cur}" "{e_bak_name}" >nul 2>&1\r\n')
            fh.write(f'if not exist "{e_cur}" goto renamed\r\n')
            fh.write("set /a renames+=1\r\n")
            fh.write("if %renames% lss 10 (ping -n 2 127.0.0.1 >nul & goto renameloop)\r\n")
            # Rename never succeeded: the old exe is still in place — relaunch it.
            fh.write("goto launch_old\r\n")
            fh.write(":renamed\r\n")
            fh.write("set /a tries=0\r\n")
            fh.write(":copyloop\r\n")
            fh.write(f'copy /y "{e_tmp}" "{e_cur}" >nul 2>&1\r\n')
            fh.write("if not errorlevel 1 (\r\n")
            fh.write(f'  for %%F in ("{e_cur}") do if %%~zF gtr 0 goto copied\r\n')
            fh.write(")\r\n")
            fh.write("set /a tries+=1\r\n")
            fh.write("if %tries% lss 10 (ping -n 2 127.0.0.1 >nul & goto copyloop)\r\n")
            # Restore backup if replacement failed so the user is never left broken.
            fh.write(f'del /f /q "{e_cur}" >nul 2>&1\r\n')
            fh.write(
                f'if exist "{e_bak}" rename "{e_bak}" "{e_cur_name}" >nul 2>&1\r\n'
            )
            fh.write(":copied\r\n")
            fh.write('set "PYINSTALLER_RESET_ENVIRONMENT=1"\r\n')
            fh.write(f'start "" "{e_cur}" --wait-for-exit\r\n')
            fh.write("ping -n 2 127.0.0.1 >nul\r\n")
            fh.write(f'del /f /q "{e_bak}" >nul 2>&1\r\n')
            fh.write(f'del /f /q "{e_tmp}" >nul 2>&1\r\n')
            fh.write('del /f /q "%~f0" >nul 2>&1\r\n')
            fh.write("exit /b 0\r\n")
            fh.write(":launch_old\r\n")
            fh.write(f'start "" "{e_cur}" --wait-for-exit\r\n')
            fh.write(f'del /f /q "{e_tmp}" >nul 2>&1\r\n')
            fh.write('del /f /q "%~f0" >nul 2>&1\r\n')
            fh.write("exit /b 0\r\n")
    except OSError:
        log.warning("updater script write failed", exc_info=True)
        return False
    try:
        subprocess.Popen(
            ["cmd", "/c", updater_path],
            creationflags=CREATE_NO_WINDOW,
            close_fds=True,
        )
        return True
    except Exception:
        log.warning("updater launch failed", exc_info=True)
        return False


# ---------------------------------------------------------------------------
# UI Components (Tooltip, Dashboard, Context Panel, Opacity Popup, Update Dialog)
# ---------------------------------------------------------------------------
class Tooltip:
    """Hover flyout with live metrics, mini sparkline, net info and top apps."""

    def __init__(self, parent: tk.Misc) -> None:
        self.parent = parent
        self.window: Optional[tk.Toplevel] = None
        self.value_labels: Dict[str, tk.Label] = {}
        self.spark_canvas: Optional[tk.Canvas] = None
        self.net_label: Optional[tk.Label] = None
        self.proc_label: Optional[tk.Label] = None
        self.foot: Optional[tk.Label] = None
        self.hint: Optional[tk.Label] = None

    @property
    def visible(self) -> bool:
        return self.window is not None and self.window.winfo_exists()

    def _metric(self, parent: tk.Misc, key: str, title: str, color: str) -> None:
        cell = tk.Frame(parent, bg=BG_SPEED_ROW, padx=7, pady=5)
        cell.pack(side="left", fill="both", expand=True, padx=(0, 3))
        tk.Label(
            cell,
            text=title,
            bg=BG_SPEED_ROW,
            fg=FG_LABEL,
            font=(FONT_FAMILY, scale_pts(self.parent, 7)),
            anchor="w",
        ).pack(anchor="w")
        label = tk.Label(
            cell,
            text="--",
            bg=BG_SPEED_ROW,
            fg=color,
            font=(FONT_FAMILY, scale_pts(self.parent, 9), "bold"),
            anchor="w",
        )
        label.pack(anchor="w", pady=(1, 0))
        self.value_labels[key] = label

    def show(self, data: Dict[str, Any], anchor: tk.Misc) -> None:
        if self.window is not None and not self.window.winfo_exists():
            self.hide()
        if self.window is None:
            self.window = tk.Toplevel(self.parent)
            self.window.overrideredirect(True)
            self.window.attributes("-topmost", True)
            self.window.configure(bg=BORDER_COLOR)
            inner = tk.Frame(self.window, bg=BG_CARD, padx=9, pady=8)
            inner.pack(padx=1, pady=1)

            head = tk.Frame(inner, bg=BG_CARD)
            head.pack(fill="x", pady=(0, 7))
            tk.Label(
                head,
                text=APP_NAME,
                bg=BG_CARD,
                fg=FG_TEXT,
                font=(FONT_FAMILY, scale_pts(self.parent, 9), "bold"),
            ).pack(side="left")
            tk.Label(
                head,
                text="LIVE",
                bg=BG_CARD,
                fg=FG_DOWN,
                font=(FONT_FAMILY, scale_pts(self.parent, 7), "bold"),
            ).pack(side="right")

            speed_row = tk.Frame(inner, bg=BG_CARD)
            speed_row.pack(fill="x", pady=(0, 4))
            self._metric(speed_row, "down", "DOWNLOAD", FG_DOWN)
            self._metric(speed_row, "up", "UPLOAD", FG_UP)

            spark_holder = tk.Frame(inner, bg=BG_SPEED_ROW, padx=4, pady=4)
            spark_holder.pack(fill="x", pady=(0, 4))
            tk.Label(
                spark_holder,
                text="speed (last 60s)",
                bg=BG_SPEED_ROW,
                fg=FG_LABEL,
                font=(FONT_FAMILY, scale_pts(self.parent, 7)),
                anchor="w",
            ).pack(anchor="w")
            self.spark_canvas = tk.Canvas(
                spark_holder,
                bg=BG_SPEED_ROW,
                highlightthickness=0,
                bd=0,
                width=scale_px(self.parent, SPARKLINE_WIDTH),
                height=scale_px(self.parent, SPARKLINE_HEIGHT),
            )
            self.spark_canvas.pack(fill="x", pady=(2, 0))

            system_row = tk.Frame(inner, bg=BG_CARD)
            system_row.pack(fill="x", pady=(0, 4))
            self._metric(system_row, "cpu", "CPU", FG_CPU)
            self._metric(system_row, "ram", "RAM", FG_RAM)
            self._metric(system_row, "ping", "PING", FG_DIM)
            self._metric(system_row, "jitter", "JITTER", FG_DIM)

            net_row = tk.Frame(inner, bg=BG_CARD)
            net_row.pack(fill="x", pady=(0, 5))
            self._metric(net_row, "local_ip", "LOCAL IP", FG_TEXT)
            self._metric(net_row, "public_ip", "PUBLIC IP", FG_TEXT)

            self.net_label = tk.Label(
                inner,
                text="",
                bg=BG_CARD,
                fg=FG_DIM,
                font=(FONT_FAMILY, scale_pts(self.parent, 7)),
                anchor="w",
                justify="left",
            )
            self.net_label.pack(fill="x", pady=(0, 4))

            tk.Frame(inner, height=1, bg=BORDER_SOFT).pack(fill="x", pady=(2, 4))

            tk.Label(
                inner,
                text="TOP APPS (approx. I/O)",
                bg=BG_CARD,
                fg=FG_LABEL,
                font=(FONT_FAMILY, scale_pts(self.parent, 7)),
                anchor="w",
            ).pack(fill="x")
            self.proc_label = tk.Label(
                inner,
                text="",
                bg=BG_CARD,
                fg=FG_TEXT,
                font=("Consolas", scale_pts(self.parent, 8)),
                anchor="w",
                justify="left",
            )
            self.proc_label.pack(fill="x", pady=(2, 4))

            foot = tk.Frame(inner, bg=BG_CARD)
            foot.pack(fill="x")
            self.foot = tk.Label(
                foot,
                text="",
                bg=BG_CARD,
                fg=FG_LABEL,
                font=(FONT_FAMILY, scale_pts(self.parent, 7)),
                anchor="w",
            )
            self.foot.pack(side="left")
            self.hint = tk.Label(
                foot,
                text="right-click: settings",
                bg=BG_CARD,
                fg=FG_LABEL,
                font=(FONT_FAMILY, scale_pts(self.parent, 7)),
                anchor="e",
            )
            self.hint.pack(side="right")

        for key, value in data.items():
            if not isinstance(value, str):
                continue
            label = self.value_labels.get(key)
            if label is not None:
                label.config(text=value)
        if self.foot is not None:
            self.foot.config(
                text=f"{data.get('adapter', '')}  \u00b7  {data.get('session', '')}"
            )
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
        c = self.spark_canvas
        if c is None or not isinstance(spark, tuple) or len(spark) != 2:
            return
        down, up = spark
        c.delete("spark")
        # An unmapped canvas reports 1x1 — treat that as "not laid out yet"
        # and draw at the nominal size so the first hover is not blank.
        try:
            c.update_idletasks()
        except tk.TclError:
            return
        w = int(c.winfo_width())
        h = int(c.winfo_height())
        if w <= 1:
            w = scale_px(self.parent, SPARKLINE_WIDTH)
        if h <= 1:
            h = scale_px(self.parent, SPARKLINE_HEIGHT)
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
            try:
                self.window.destroy()
            except tk.TclError:
                pass
        self.window = None
        self.value_labels = {}
        self.spark_canvas = None
        self.net_label = None
        self.proc_label = None
        self.foot = None
        self.hint = None


class AppUsageDashboard:
    """Flyout dashboard displaying real-time per-app active network connections."""

    def __init__(self, parent: tk.Misc, widget: SpeedWidget) -> None:
        self.parent = parent
        self.widget = widget
        self.window: Optional[tk.Toplevel] = None
        self._timer: Optional[str] = None
        self._close_after_id: Optional[str] = None
        self._row_labels: List[tk.Label] = []
        self._last_rows: List[str] = []

    def close(self) -> None:
        for attr in ("_timer", "_close_after_id"):
            handle = getattr(self, attr)
            if handle is not None:
                try:
                    self.parent.after_cancel(handle)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        if self.window is not None:
            try:
                self.window.destroy()
            except tk.TclError:
                pass
            self.window = None
        self._row_labels = []
        self._last_rows = []

    def show(self, x: int, y: int) -> None:
        self.close()
        self.widget.scanner.maybe_scan(force=True)
        self.window = tk.Toplevel(self.parent)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.configure(bg=BORDER_COLOR)

        inner = tk.Frame(self.window, bg=BG_CARD, padx=12, pady=10)
        inner.pack(padx=1, pady=1)

        head = tk.Frame(inner, bg=BG_CARD)
        head.pack(fill="x", pady=(0, 8))
        tk.Label(
            head,
            text="Network Activity Dashboard",
            bg=BG_CARD,
            fg=FG_TEXT,
            font=(FONT_FAMILY, scale_pts(self.parent, 9), "bold"),
        ).pack(side="left")
        close_btn = tk.Label(
            head,
            text="\u2715",
            bg=BG_CARD,
            fg=FG_LABEL,
            font=(FONT_FAMILY, scale_pts(self.parent, 9), "bold"),
            cursor="hand2",
        )
        close_btn.pack(side="right")
        close_btn.bind("<Button-1>", lambda _e: self.close())

        tk.Label(
            inner,
            text="Active processes with network connections:",
            bg=BG_CARD,
            fg=FG_LABEL,
            font=(FONT_FAMILY, scale_pts(self.parent, 7)),
            anchor="w",
        ).pack(fill="x", pady=(0, 6))

        self.list_frame = tk.Frame(inner, bg=BG_SPEED_ROW, padx=8, pady=8)
        self.list_frame.pack(fill="both", expand=True)
        self._row_labels = []
        self._last_rows = []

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
        self._schedule_refresh()

    def _deferred_close(self) -> None:
        if self.window is None or not self.window.winfo_exists():
            return
        if self._close_after_id is not None:
            try:
                self.parent.after_cancel(self._close_after_id)
            except tk.TclError:
                pass
        self._close_after_id = self.parent.after(200, self._delayed_close_check)

    def _delayed_close_check(self) -> None:
        self._close_after_id = None
        if self.window is None or not self.window.winfo_exists():
            return
        try:
            focused = self.window.focus_get()
        except tk.TclError:
            focused = None
        if focused is None:
            self.close()

    def _schedule_refresh(self) -> None:
        if self.window is not None and self.window.winfo_exists():
            self._timer = self.parent.after(2500, self._tick_refresh)

    def _tick_refresh(self) -> None:
        self._timer = None
        if self.window is None or not self.window.winfo_exists():
            return
        self.widget.scanner.maybe_scan(force=True)
        self._refresh_list()
        self._schedule_refresh()

    def _refresh_list(self) -> None:
        if self.window is None or not self.window.winfo_exists():
            return
        rows = self.widget.scanner.snapshot() or ["No active network connections"]
        if rows == self._last_rows:
            return
        self._last_rows = list(rows)
        font_spec = ("Consolas", scale_pts(self.parent, 8))
        while len(self._row_labels) < len(rows):
            label = tk.Label(
                self.list_frame,
                text="",
                bg=BG_SPEED_ROW,
                fg=FG_TEXT,
                font=font_spec,
                anchor="w",
                justify="left",
            )
            label.pack(fill="x", pady=1)
            self._row_labels.append(label)
        for index, label in enumerate(self._row_labels):
            if index < len(rows):
                label.config(text=rows[index])
                if not label.winfo_ismapped():
                    label.pack(fill="x", pady=1)
            else:
                label.pack_forget()


class ModernContextPanel:
    """Primary right-click panel exposing all settings and v2.7+ features."""

    def __init__(self, widget: SpeedWidget) -> None:
        self.widget = widget
        self.window: Optional[tk.Toplevel] = None
        self.dashboard: Optional[AppUsageDashboard] = None
        self._close_after_id: Optional[str] = None

    def close(self) -> None:
        if self.dashboard is not None:
            self.dashboard.close()
        self._close()

    def _close(self) -> None:
        if self._close_after_id is not None:
            try:
                self.widget.root.after_cancel(self._close_after_id)
            except tk.TclError:
                pass
            self._close_after_id = None
        if self.window is not None:
            try:
                self.window.destroy()
            except tk.TclError:
                pass
            self.window = None

    def _row(
        self,
        parent: tk.Misc,
        title: str,
        value: str,
        command: Callable[[int, int], None],
        accent: Optional[str] = None,
    ) -> None:
        w = self.widget
        row = tk.Frame(parent, bg=BG_CARD, cursor="hand2")
        row.pack(fill="x", pady=1)
        tk.Label(
            row,
            text=title,
            bg=BG_CARD,
            fg=accent or FG_TEXT,
            font=(FONT_FAMILY, scale_pts(w.root, 8)),
            anchor="w",
        ).pack(side="left", padx=8, pady=4)
        tk.Label(
            row,
            text=value,
            bg=BG_CARD,
            fg=FG_LABEL,
            font=(FONT_FAMILY, scale_pts(w.root, 7)),
            anchor="e",
        ).pack(side="right", padx=8)

        def paint(color: str) -> None:
            row.config(bg=color)
            for child in row.winfo_children():
                try:
                    child.config(bg=color)
                except tk.TclError:
                    pass

        def on_click(event: tk.Event) -> None:
            ex, ey = event.x_root, event.y_root
            self._close()
            command(ex, ey)

        for item in (row, *row.winfo_children()):
            item.bind("<Button-1>", on_click)
            item.bind("<Enter>", lambda _e: paint(BG_SPEED_ROW))
            item.bind("<Leave>", lambda _e: paint(BG_CARD))

    def _deferred_close(self) -> None:
        if self.window is None or not self.window.winfo_exists():
            return
        if self._close_after_id is not None:
            try:
                self.widget.root.after_cancel(self._close_after_id)
            except tk.TclError:
                pass
        self._close_after_id = self.widget.root.after(160, self._delayed_close_check)

    def _delayed_close_check(self) -> None:
        self._close_after_id = None
        if self.window is None or not self.window.winfo_exists():
            return
        try:
            focused = self.window.focus_get()
        except tk.TclError:
            focused = None
        if focused is None:
            self._close()

    def _open_dashboard(self, x: int, y: int) -> None:
        if self.dashboard is None:
            self.dashboard = AppUsageDashboard(self.widget.root, self.widget)
        self.dashboard.show(x, y)

    def _open_github(self) -> None:
        webbrowser.open_new_tab(f"https://github.com/{GITHUB_REPO}")

    def show(self, x: int, y: int) -> None:
        self._close()
        w = self.widget
        self.window = tk.Toplevel(w.root)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.configure(bg=BORDER_COLOR)

        inner = tk.Frame(self.window, bg=BG_CARD, padx=6, pady=7)
        inner.pack(padx=1, pady=1)

        head = tk.Frame(inner, bg=BG_CARD)
        head.pack(fill="x", padx=8, pady=(2, 4))
        tk.Label(
            head,
            text=APP_NAME,
            bg=BG_CARD,
            fg=FG_TEXT,
            font=(FONT_FAMILY, scale_pts(w.root, 9), "bold"),
        ).pack(side="left")
        tk.Label(
            head,
            text=f"v{APP_VERSION}",
            bg=BG_CARD,
            fg=FG_LABEL,
            font=(FONT_FAMILY, scale_pts(w.root, 7)),
        ).pack(side="right")

        dev_frame = tk.Frame(inner, bg=BG_SPEED_ROW, cursor="hand2", padx=8, pady=5)
        dev_frame.pack(fill="x", padx=4, pady=(2, 6))
        tk.Label(
            dev_frame,
            text="Developer: Ali Rahmani",
            bg=BG_SPEED_ROW,
            fg=FG_DOWN,
            font=(FONT_FAMILY, scale_pts(w.root, 8), "bold"),
            anchor="w",
        ).pack(anchor="w")
        tk.Label(
            dev_frame,
            text="\u2197  github.com/raali09",
            bg=BG_SPEED_ROW,
            fg=FG_DIM,
            font=(FONT_FAMILY, scale_pts(w.root, 7)),
            anchor="w",
        ).pack(anchor="w", pady=(1, 0))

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

        self._row(
            inner,
            "\u25c6  App Network Usage",
            "Open",
            self._open_dashboard,
            accent=FG_DOWN,
        )
        self._row(
            inner,
            "Lock position",
            "ON" if w.locked else "OFF",
            lambda _x, _y: w.toggle_lock(),
        )
        self._row(
            inner,
            "Show CPU / RAM",
            "ON" if w.sysload_var.get() else "OFF",
            lambda _x, _y: (
                w.sysload_var.set(not w.sysload_var.get()),
                w._on_toggle_sysload(),
            ),
        )
        self._row(
            inner,
            "Compact taskbar mode",
            "ON" if w.compact_var.get() else "OFF",
            lambda _x, _y: (
                w.compact_var.set(not w.compact_var.get()),
                w._on_toggle_compact(),
            ),
        )
        self._row(
            inner,
            "Auto-hide when idle",
            "ON" if w.autohide_var.get() else "OFF",
            lambda _x, _y: (
                w.autohide_var.set(not w.autohide_var.get()),
                w._on_toggle_autohide(),
            ),
        )
        self._row(
            inner,
            "Snap to screen / taskbar",
            "ON" if w.snap_var.get() else "OFF",
            lambda _x, _y: (w.snap_var.set(not w.snap_var.get()), w._on_toggle_snap()),
        )
        self._row(
            inner,
            "Start with Windows",
            "ON" if is_autostart_enabled() else "OFF",
            lambda _x, _y: (
                w.autostart_var.set(not is_autostart_enabled()),
                w._on_toggle_autostart(),
            ),
        )
        self._row(
            inner,
            "Check updates on start",
            "ON" if w.updates_on_start_var.get() else "OFF",
            lambda _x, _y: (
                w.updates_on_start_var.set(not w.updates_on_start_var.get()),
                w._on_toggle_updates_on_start(),
            ),
        )
        self._row(
            inner,
            "Show public IP (ipify)",
            "ON" if w.show_public_ip_var.get() else "OFF",
            lambda _x, _y: (
                w.show_public_ip_var.set(not w.show_public_ip_var.get()),
                w._on_toggle_public_ip(),
            ),
        )

        tk.Frame(inner, height=1, bg=BORDER_SOFT).pack(fill="x", padx=6, pady=4)

        self._row(
            inner,
            "Font size",
            w.font_size_key.capitalize(),
            lambda ex, ey: w.popup_submenu(w.font_menu, ex, ey),
        )
        self._row(
            inner,
            "Corner style",
            w.corner_radius_key.capitalize(),
            lambda ex, ey: w.popup_submenu(w.corner_menu, ex, ey),
        )
        alert_val = float(w.alert_var.get())
        alert_txt = "Off" if alert_val <= 0 else f">{alert_val:g} MB/s"
        self._row(
            inner,
            "Alert threshold",
            alert_txt,
            lambda ex, ey: w.popup_submenu(w.alert_menu, ex, ey),
        )
        ping_host = str(w.config.get("ping_host", "")).strip()
        ping_label = (
            shorten(f"{ping_host}:{w.config.get('ping_port', 53)}", 16)
            if ping_host
            else "Default DNS"
        )
        self._row(
            inner,
            "Ping target\u2026",
            ping_label,
            lambda _x, _y: w._set_ping_target(),
        )
        self._row(
            inner,
            "Network adapter",
            shorten(
                w.adapter if w.adapter != ALL_ADAPTERS else "All adapters", 18
            ),
            lambda ex, ey: w.popup_submenu(w.adapter_menu, ex, ey),
        )
        self._row(
            inner,
            "Transparency",
            f"{int(round(w.opacity * 100))}%",
            lambda _x, _y: w._open_opacity_popup(),
        )

        tk.Frame(inner, height=1, bg=BORDER_SOFT).pack(fill="x", padx=6, pady=4)

        self._row(inner, "Reset position", "", lambda _x, _y: w.reset_position())
        self._row(
            inner,
            "Reset today's totals",
            format_bytes(w.totals.daily_down + w.totals.daily_up),
            lambda _x, _y: w.reset_totals(),
        )
        update_label = (
            "Checking for updates\u2026"
            if w._checking_updates
            else "Check for updates\u2026"
        )
        self._row(
            inner,
            update_label,
            "",
            lambda _x, _y: w._check_for_updates_manual(),
        )
        self._row(inner, "Exit", "", lambda _x, _y: w.quit())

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
    def __init__(self, parent: tk.Misc, widget: SpeedWidget) -> None:
        self.parent = parent
        self.widget = widget
        self.window: Optional[tk.Toplevel] = None
        self.scale: Optional[tk.Scale] = None
        self.value_label: Optional[tk.Label] = None
        self.fill_bar: Optional[tk.Frame] = None
        self.var: Optional[tk.DoubleVar] = None
        self._track_width = 180
        self._original_opacity: float = widget.opacity
        self._close_after_id: Optional[str] = None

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

    def _fill_width(self, opacity: float) -> int:
        span = max(0.001, MAX_OPACITY - MIN_OPACITY)
        frac = max(0.0, min(1.0, (opacity - MIN_OPACITY) / span))
        return max(1, int(round(self._track_width * frac)))

    def _build(self) -> None:
        self._track_width = scale_px(self.parent, 180)
        self.window = tk.Toplevel(self.parent)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.configure(bg=BORDER_COLOR)
        inner = tk.Frame(self.window, bg=BG_CARD, padx=12, pady=10)
        inner.pack(padx=1, pady=1)

        head_row = tk.Frame(inner, bg=BG_CARD)
        head_row.pack(fill="x", pady=(0, 6))
        tk.Label(
            head_row,
            text="Background transparency",
            bg=BG_CARD,
            fg=FG_TEXT,
            font=(FONT_FAMILY, scale_pts(self.parent, 9), "bold"),
        ).pack(side="left")
        pct = int(round(self.widget.opacity * 100))
        self.value_label = tk.Label(
            head_row,
            text=f"{pct}%",
            bg=BG_CARD,
            fg=FG_DOWN,
            font=(FONT_FAMILY, scale_pts(self.parent, 9), "bold"),
        )
        self.value_label.pack(side="right")

        track_holder = tk.Frame(
            inner, bg=BG_SPEED_ROW, height=scale_px(self.parent, 8), bd=0, relief="flat"
        )
        track_holder.pack(fill="x", pady=(2, 2))
        track_holder.pack_propagate(False)
        self.fill_bar = tk.Frame(
            track_holder, bg=FG_DOWN, width=self._fill_width(self.widget.opacity)
        )
        self.fill_bar.pack(side="left", fill="y")

        self.var = tk.DoubleVar(value=self.widget.opacity)
        self.scale = tk.Scale(
            inner,
            from_=MIN_OPACITY,
            to=MAX_OPACITY,
            resolution=0.01,
            orient="horizontal",
            variable=self.var,
            bg=BG_CARD,
            fg=FG_TEXT,
            troughcolor=BG_SPEED_ROW,
            highlightthickness=0,
            bd=0,
            activebackground=BG_SPEED_ROW,
            font=(FONT_FAMILY, scale_pts(self.parent, 8)),
            sliderrelief="flat",
            length=self._track_width,
            showvalue=False,
            command=self._on_change,
        )
        self.scale.pack(fill="x")

        tk.Label(
            inner,
            text="drag left = more transparent  \u00b7  right = more solid",
            bg=BG_CARD,
            fg=FG_LABEL,
            font=(FONT_FAMILY, scale_pts(self.parent, 7)),
            anchor="w",
        ).pack(fill="x", pady=(4, 0))

        btn_row = tk.Frame(inner, bg=BG_CARD)
        btn_row.pack(fill="x", pady=(8, 0))
        tk.Button(
            btn_row,
            text="done",
            bg=BG_SPEED_ROW,
            fg=FG_TEXT,
            activebackground=BG_CARD,
            activeforeground=FG_TEXT,
            font=(FONT_FAMILY, scale_pts(self.parent, 8), "bold"),
            bd=0,
            relief="flat",
            cursor="hand2",
            padx=12,
            pady=3,
            command=self.close,
        ).pack(side="left")
        tk.Button(
            btn_row,
            text="cancel",
            bg=BG_CARD,
            fg=FG_LABEL,
            activebackground=BG_SPEED_ROW,
            activeforeground=FG_TEXT,
            font=(FONT_FAMILY, scale_pts(self.parent, 8)),
            bd=0,
            relief="flat",
            cursor="hand2",
            padx=10,
            pady=3,
            command=self._cancel,
        ).pack(side="right")

        def bind_right_click(w: tk.Misc) -> None:
            w.bind("<Button-3>", lambda _e: self.close(), add="+")
            for child in w.winfo_children():
                bind_right_click(child)

        bind_right_click(self.window)
        self.window.bind("<Escape>", lambda _e: self.close())
        self.window.bind("<FocusOut>", lambda _e: self._maybe_close_on_focus_loss())
        self.window.after(
            60,
            lambda: self.window.focus_force()
            if self.window is not None and self.window.winfo_exists()
            else None,
        )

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
            self.fill_bar.config(width=self._fill_width(value))

    def _maybe_close_on_focus_loss(self) -> None:
        if self.window is None or self.scale is None:
            return
        if self._close_after_id is not None:
            try:
                self.parent.after_cancel(self._close_after_id)
            except tk.TclError:
                pass
        self._close_after_id = self.parent.after(200, self._delayed_close_check)

    def _delayed_close_check(self) -> None:
        self._close_after_id = None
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
        if self._close_after_id is not None:
            try:
                self.parent.after_cancel(self._close_after_id)
            except tk.TclError:
                pass
            self._close_after_id = None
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
    """Update notification and downloader using a thread-safe queue."""

    def __init__(
        self,
        parent: tk.Misc,
        widget: SpeedWidget,
        latest_data: Dict[str, Any],
        current_version: str,
    ) -> None:
        self.parent = parent
        self.widget = widget
        self.latest_data = latest_data
        self.current_version = current_version
        self.window: Optional[tk.Toplevel] = None
        self._dl_queue: queue.Queue[Tuple[str, Any]] = queue.Queue()
        self._cancel_event = threading.Event()
        self._poll_id: Optional[str] = None
        self._progress_bar: Optional[tk.Frame] = None
        self._progress_label: Optional[tk.Label] = None
        self._progress_track_w = 240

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
        tk.Label(
            container,
            text=title_text,
            bg=BG_CARD,
            fg=FG_TEXT,
            font=(FONT_FAMILY, scale_pts(self.parent, 11), "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 8))
        info_lines = [
            f"Current version : {self.current_version}",
            f"Latest version  : {latest_version}",
        ]
        if not is_newer:
            info_lines.append("")
            info_lines.append("No newer release is available.")
        tk.Label(
            container,
            text="\n".join(info_lines),
            bg=BG_CARD,
            fg=FG_DIM,
            font=(FONT_FAMILY, scale_pts(self.parent, 9)),
            justify="left",
            anchor="w",
        ).pack(fill="x", pady=(0, 10))
        body = str(self.latest_data.get("body") or "")
        if body:
            preview = body if len(body) <= 600 else body[:600] + "\u2026"
            tk.Label(
                container,
                text=preview,
                bg=BG_CARD,
                fg=FG_TEXT,
                font=(FONT_FAMILY, scale_pts(self.parent, 9)),
                justify="left",
                anchor="w",
                wraplength=scale_px(self.parent, 360),
            ).pack(fill="x", pady=(0, 10))
        btns = tk.Frame(container, bg=BG_CARD)
        btns.pack(fill="x")
        if is_newer:
            tk.Button(
                btns,
                text="Update now",
                bg=BG_SPEED_ROW,
                fg=FG_TEXT,
                activebackground=BG_HOVER,
                activeforeground=FG_TEXT,
                font=(FONT_FAMILY, scale_pts(self.parent, 9), "bold"),
                bd=0,
                relief="flat",
                cursor="hand2",
                padx=14,
                pady=5,
                command=self._do_update,
            ).pack(side="left")
            tk.Button(
                btns,
                text="Open in browser",
                bg=BG_CARD,
                fg=FG_DIM,
                activebackground=BG_SPEED_ROW,
                activeforeground=FG_TEXT,
                font=(FONT_FAMILY, scale_pts(self.parent, 9)),
                bd=0,
                relief="flat",
                cursor="hand2",
                padx=10,
                pady=5,
                command=self._open_browser,
            ).pack(side="left", padx=(8, 0))
        else:
            tk.Button(
                btns,
                text="OK",
                bg=BG_SPEED_ROW,
                fg=FG_TEXT,
                activebackground=BG_HOVER,
                activeforeground=FG_TEXT,
                font=(FONT_FAMILY, scale_pts(self.parent, 9), "bold"),
                bd=0,
                relief="flat",
                cursor="hand2",
                padx=18,
                pady=5,
                command=self.close,
            ).pack(side="left")
            tk.Button(
                btns,
                text="Open in browser",
                bg=BG_CARD,
                fg=FG_DIM,
                activebackground=BG_SPEED_ROW,
                activeforeground=FG_TEXT,
                font=(FONT_FAMILY, scale_pts(self.parent, 9)),
                bd=0,
                relief="flat",
                cursor="hand2",
                padx=10,
                pady=5,
                command=self._open_browser,
            ).pack(side="left", padx=(8, 0))
        tk.Button(
            btns,
            text="Close",
            bg=BG_CARD,
            fg=FG_LABEL,
            activebackground=BG_SPEED_ROW,
            activeforeground=FG_TEXT,
            font=(FONT_FAMILY, scale_pts(self.parent, 9)),
            bd=0,
            relief="flat",
            cursor="hand2",
            padx=12,
            pady=5,
            command=self.close,
        ).pack(side="right")
        self.window.bind("<Escape>", lambda _e: self.close())
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.after(
            60,
            lambda: self.window.focus_force()
            if self.window is not None and self.window.winfo_exists()
            else None,
        )
        self._center()

    def _center(self) -> None:
        if self.window is None or not self.window.winfo_exists():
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
        updater_dir = _ensure_updater_dir()
        safe_name = os.path.basename(name)
        dest_path = os.path.join(updater_dir, f"{APP_NAME}_update_{safe_name}")
        self._cancel_event.clear()
        self._show_progress(f"Downloading {safe_name}\u2026")

        def worker() -> None:
            expected_sha = UpdateChecker.find_checksum_for_asset(
                self.latest_data, safe_name
            )
            ok, err = download_update(
                url,
                dest_path,
                progress_cb=lambda frac: self._dl_queue.put(("progress", frac)),
                expected_sha256=expected_sha,
                cancel_event=self._cancel_event,
            )
            self._dl_queue.put(("done", (ok, err, dest_path)))

        threading.Thread(target=worker, daemon=True).start()
        self._schedule_poll()

    def _schedule_poll(self) -> None:
        if self.window is not None and self.window.winfo_exists():
            self._poll_id = self.window.after(80, self._poll_queue)

    def _poll_queue(self) -> None:
        self._poll_id = None
        if self.window is None or not self.window.winfo_exists():
            return
        done_payload = None
        while True:
            try:
                kind, payload = self._dl_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                frac = max(0.0, min(1.0, float(payload)))
                if self._progress_bar is not None:
                    self._progress_bar.config(
                        width=max(1, int(round(self._progress_track_w * frac)))
                    )
                if self._progress_label is not None:
                    self._progress_label.config(text=f"{int(round(frac * 100))}%")
            elif kind == "done":
                done_payload = payload
        if done_payload is not None:
            ok, err, dest_path = done_payload
            self._after_download(ok, err, dest_path)
            return
        self._schedule_poll()

    def _show_progress(self, text: str) -> None:
        if self.window is None or not self.window.winfo_exists():
            return
        for child in list(self.window.winfo_children()):
            child.destroy()
        self._progress_track_w = scale_px(self.parent, 260)
        container = tk.Frame(self.window, bg=BG_CARD, padx=18, pady=16)
        container.pack()
        tk.Label(
            container,
            text=text,
            bg=BG_CARD,
            fg=FG_TEXT,
            font=(FONT_FAMILY, scale_pts(self.parent, 10), "bold"),
        ).pack(pady=(4, 8))
        track = tk.Frame(
            container,
            bg=BG_SPEED_ROW,
            width=self._progress_track_w,
            height=scale_px(self.parent, 8),
        )
        track.pack(fill="x", pady=(0, 6))
        track.pack_propagate(False)
        self._progress_bar = tk.Frame(track, bg=FG_DOWN, width=1)
        self._progress_bar.pack(side="left", fill="y")
        self._progress_label = tk.Label(
            container,
            text="preparing\u2026",
            bg=BG_CARD,
            fg=FG_DIM,
            font=(FONT_FAMILY, scale_pts(self.parent, 9)),
        )
        self._progress_label.pack()
        tk.Button(
            container,
            text="Cancel",
            bg=BG_CARD,
            fg=FG_LABEL,
            activebackground=BG_SPEED_ROW,
            activeforeground=FG_TEXT,
            font=(FONT_FAMILY, scale_pts(self.parent, 8)),
            bd=0,
            relief="flat",
            cursor="hand2",
            padx=12,
            pady=3,
            command=self.close,
        ).pack(pady=(8, 0))
        self._center()

    def _after_download(self, ok: bool, err: str, dest_path: str) -> None:
        if self.window is None or not self.window.winfo_exists():
            _safe_remove(dest_path)
            return
        if not ok:
            _safe_remove(dest_path)
            msg = err or "Download failed. Please try again from the browser."
            self._show_error(msg)
            return
        self.close()
        if install_update(dest_path):
            self.widget.quit()
        else:
            _safe_remove(dest_path)
            self._open_browser()

    def _show_error(self, text: str) -> None:
        if self.window is None or not self.window.winfo_exists():
            return
        for child in list(self.window.winfo_children()):
            child.destroy()
        self._progress_bar = None
        self._progress_label = None
        container = tk.Frame(self.window, bg=BG_CARD, padx=18, pady=16)
        container.pack()
        tk.Label(
            container,
            text=text,
            bg=BG_CARD,
            fg=FG_ALERT,
            font=(FONT_FAMILY, scale_pts(self.parent, 9)),
            wraplength=scale_px(self.parent, 320),
            justify="left",
        ).pack(pady=10)
        tk.Button(
            container,
            text="Close",
            bg=BG_SPEED_ROW,
            fg=FG_TEXT,
            font=(FONT_FAMILY, scale_pts(self.parent, 9), "bold"),
            bd=0,
            relief="flat",
            cursor="hand2",
            padx=14,
            pady=4,
            command=self.close,
        ).pack()
        self._center()

    def _open_browser(self) -> None:
        url = str(self.latest_data.get("html_url") or GITHUB_RELEASES_URL)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    def close(self) -> None:
        self._cancel_event.set()
        if self._poll_id is not None and self.window is not None:
            try:
                self.window.after_cancel(self._poll_id)
            except tk.TclError:
                pass
            self._poll_id = None
        if self.window is not None:
            try:
                self.window.destroy()
            except tk.TclError:
                pass
            self.window = None
        self._progress_bar = None
        self._progress_label = None


# ---------------------------------------------------------------------------
# Main Taskbar Speed Widget
# ---------------------------------------------------------------------------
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
        self.corner_radius_key = str(
            self.config.get("corner_radius", DEFAULT_CORNER_RADIUS)
        )
        if self.corner_radius_key not in CORNER_RADIUS_CHOICES:
            self.corner_radius_key = DEFAULT_CORNER_RADIUS

        self.monitor = SpeedMonitor(self.adapter)
        self.totals = TotalsTracker(self.config)
        self.sysload = SystemLoad()
        self.scanner = ProcessScanner()
        try:
            ping_port = max(1, min(65535, int(self.config.get("ping_port", 53))))
        except (TypeError, ValueError):
            ping_port = 53
        self.ping = PingMonitor(str(self.config.get("ping_host", "")), ping_port)
        self.update_checker = UpdateChecker()

        self._spark_down: List[float] = [0.0] * SPARKLINE_SAMPLES
        self._spark_up: List[float] = [0.0] * SPARKLINE_SAMPLES
        self._net_info: Dict[str, str] = {
            "local_ip": "--",
            "public_ip": "--",
            "wifi": "--",
        }
        self._net_info_last: float = 0.0
        self._net_info_busy: bool = False
        self._proc_speed: Dict[str, Tuple[int, int]] = {}
        self._proc_io_last: Dict[Tuple[int, float], Tuple[int, int]] = {}
        self._proc_speed_last: float = time.monotonic()
        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._checking_updates: bool = False
        self._ui_drain_after_id: Optional[str] = None

        self.last_down = self.last_up = 0.0
        self._idle_ticks = 0
        self._hovered = False
        self._faded = False
        self._closing = False
        self._old_wndproc: Any = None
        self._wndproc_ref: Any = None
        self._last_system_sample = 0.0
        self._taskbar_docked = False
        self._current_owner_tray: Any = None
        self._last_raise = 0.0
        self._last_tooltip_refresh = 0.0
        self._last_adapter_refresh = time.monotonic()
        self._last_taskbar_probe = 0.0
        self._cached_taskbar: Optional[Tuple[int, int, int, int]] = None
        self._drag_offset: Optional[Tuple[int, int]] = None
        self._drag_start_root: Tuple[int, int] = (0, 0)
        self._drag_moved = False
        self._after_id = self._tip_after_id = self._hide_after_id = None
        self._flash_after_id = self._save_after_id = None
        self._zorder_after_id = None
        self._zorder_last_active = time.monotonic()
        self._lock_flash = False
        self._high_contrast = is_high_contrast()
        self._hc_palette: Dict[str, Any] = (
            get_high_contrast_palette() if self._high_contrast else {}
        )
        self._alert_bps = float(self.config.get("alert_mbps", 0.0)) * 1024.0 * 1024.0

        self._card_shapes: List[int] = []
        self._card_outer_shapes: List[int] = []
        self._card_inner_shapes: List[int] = []
        self._card_geom: Optional[Tuple[int, int, float, float]] = None
        self._card_w, self._card_h = WINDOW_WIDTH, 48
        self._suppress_bg_sync = False
        self._text_items: Dict[str, List[int]] = {}
        self._icon_photos: List[tk.PhotoImage] = []
        self._font_cache: Dict[Tuple[str, int, str], tkfont.Font] = {}
        self._current_texts: Dict[str, str] = {
            "down_icon": "\u2193",
            "up_icon": "\u2191",
            "down_value": "0 KB/s",
            "up_value": "0 KB/s",
            "cpu_badge": "CPU --",
            "ram_badge": "RAM --",
        }
        self._current_colors: Dict[str, str] = {
            "down_icon": FG_DOWN,
            "up_icon": FG_UP,
            "down_value": FG_DOWN,
            "up_value": FG_UP,
            "cpu_badge": FG_CPU,
            "ram_badge": FG_RAM,
        }

        self.root = tk.Tk()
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
        self._install_session_end_hook()
        self.root.bind("<Configure>", self._on_configure, add="+")
        self._last_dpi_scale = self.ui_scale
        self.root.after(80, self._first_system_sample)
        self.root.after(UPDATE_CHECK_DELAY_MS, self._maybe_check_updates_on_start)
        atexit.register(self._atexit_flush)
        self._tick()
        self._zorder_loop()

    def _link_up(self) -> bool:
        """True when at least one non-loopback, non-pseudo adapter is up."""
        try:
            stats = psutil.net_if_stats() or {}
        except Exception:
            return True  # fail open
        if not stats:
            return True  # fail open
        ignore_tokens = ("loopback", "pseudo", "teredo", "isatap")
        for name, st in stats.items():
            low = str(name).lower()
            if low == "lo" or any(tok in low for tok in ignore_tokens):
                continue
            if getattr(st, "isup", False):
                return True
        return False

    def _build_window(self) -> None:
        """Two-layer transparent-key stack: bg_window (card+alpha) and root (crisp text)."""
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
            for rel in (
                os.path.join("..", "assets", "icon.png"),
                os.path.join("assets", "icon.png"),
                "icon.png",
            ):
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
        """Bind both layers as owned windows of the taskbar on this monitor.

        Owned windows always ride above their owner, which is what keeps the
        widget above the taskbar without any z-order tricks. An invisible or
        not-yet-created tray window (early logon, Explorer restart) is skipped
        so the next retry binds to the real one.
        """
        u = user32()
        if u is None:
            return
        try:
            cx = self.root.winfo_x() + self.window_width // 2
            cy = self.root.winfo_y() + self._card_h // 2
        except tk.TclError:
            cx = cy = None
        entry = taskbar_entry_near(cx, cy)
        target_tray = entry[0] if entry else None
        if not target_tray or not _valid_taskbar_hwnd(u, target_tray):
            return
        if not force and target_tray == self._current_owner_tray:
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
        """Hide the window from the taskbar / Alt-Tab without withdraw+deiconify.

        The old ``withdraw(); after(10, deiconify)`` raced ``_restore_position``
        and ``_raise_windows`` at startup. The extended style is applied before
        the window is first mapped, so no visibility dance is needed;
        SWP_FRAMECHANGED makes Windows re-evaluate the non-client frame.
        """
        u = user32()
        if u is None:
            return
        try:
            hwnd = self._hwnd(window)
            if not hwnd:
                return
            style = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            u.SetWindowLongW(
                hwnd, GWL_EXSTYLE, (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
            )
            u.SetWindowPos(
                hwnd,
                None,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
            )
        except Exception:
            log.debug("toolwindow style failed", exc_info=True)

    def _theme_color(self, role: str) -> str:
        """Resolve foreground/surface colors respecting live High Contrast mode."""
        if self._high_contrast and self._hc_palette:
            return str(self._hc_palette.get(role, FG_TEXT))
        defaults = {
            "surface": BG_CARD,
            "border": BORDER_COLOR,
            "separator": BORDER_SOFT,
            "text": FG_TEXT,
            "down": FG_DOWN,
            "up": FG_UP,
            "cpu": FG_CPU,
            "ram": FG_RAM,
            "alert": FG_ALERT,
        }
        return defaults[role]

    def _use_text_shadow(self) -> bool:
        if self._high_contrast and self._hc_palette:
            return bool(self._hc_palette.get("shadow", False))
        return True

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
        measured = self._font_for(font)
        return measured.measure(text), measured.metrics("linespace")

    def _measure_layout(self) -> None:
        self.ui_scale = dpi_scale(self.root)
        radius_pts = CORNER_RADIUS_CHOICES.get(
            self.corner_radius_key, CORNER_RADIUS_CHOICES[DEFAULT_CORNER_RADIUS]
        )
        self.radius = int(round(radius_pts * self.ui_scale))
        self.border = max(1, int(round(CARD_BORDER * self.ui_scale)))
        pad_x = int(round(GLYPH_PAD_X * self.ui_scale))
        pad_y = int(round(GLYPH_PAD_Y * self.ui_scale))
        self.icon_px = self._text_size("\u2193", self.font_icon)[0] + pad_x
        self._value_px_max = (
            max(self._text_size(s, self.font_value)[0] for s in VALUE_SAMPLES) + pad_x
        )
        self.badge_px = (
            max(
                self._text_size("CPU 100%", self.font_system)[0],
                self._text_size("RAM 100%", self.font_system)[0],
            )
            + pad_x
        )
        self.row_h = (
            max(
                self._text_size("0 KB/s", self.font_value)[1],
                self._text_size("\u2193", self.font_icon)[1],
                self._text_size("CPU --", self.font_system)[1],
            )
            + pad_y
        )
        self.value_px = self._value_px_max
        self._recompute_width()

    def set_corner_radius(self, key: str) -> None:
        if key not in CORNER_RADIUS_CHOICES:
            return
        self.corner_radius_key = key
        self.config.set("corner_radius", key, save=True)
        if hasattr(self, "corner_var"):
            self.corner_var.set(key)
        self._measure_layout()
        self._refresh_layout()

    def _include_sysload(self) -> bool:
        if self.compact:
            return False
        if hasattr(self, "sysload_var"):
            return bool(self.sysload_var.get())
        return bool(self.config.get("show_sysload", True))

    def _recompute_width(self) -> None:
        speed_width = self.icon_px + ICON_GAP + self.value_px
        if self.compact:
            content = speed_width * 2 + SEP_PAD + 1
        else:
            content = speed_width
            if self._include_sysload():
                content += SEP_PAD + 1 + self.badge_px
        self.window_width = int(
            max(WINDOW_WIDTH, content + 2 * (self.border + CONTENT_PAD_X))
        )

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

        left = self.border + CONTENT_PAD_X
        speed_right = left + self.icon_px + ICON_GAP + self.value_px
        down_col = self._theme_color("down")
        up_col = self._theme_color("up")
        cpu_col = self._theme_color("cpu")
        ram_col = self._theme_color("ram")
        alert_col = self._theme_color("alert")
        down_val_col = (
            alert_col if self._alert_bps and self.last_down >= self._alert_bps else down_col
        )
        up_val_col = (
            alert_col if self._alert_bps and self.last_up >= self._alert_bps else up_col
        )

        if self.compact:
            self._make_text(
                "down_icon", left, self._row_y(0), self._current_texts["down_icon"], self.font_icon, down_col, "w"
            )
            self._make_text(
                "down_value", speed_right, self._row_y(0), self._current_texts["down_value"], self.font_value, down_val_col, "e"
            )
            up_left = speed_right + SEP_PAD
            up_right = up_left + self.icon_px + ICON_GAP + self.value_px
            self._make_text(
                "up_icon", up_left, self._row_y(0), self._current_texts["up_icon"], self.font_icon, up_col, "w"
            )
            self._make_text(
                "up_value", up_right, self._row_y(0), self._current_texts["up_value"], self.font_value, up_val_col, "e"
            )
        else:
            self._make_text(
                "down_icon", left, self._row_y(0), self._current_texts["down_icon"], self.font_icon, down_col, "w"
            )
            self._make_text(
                "down_value", speed_right, self._row_y(0), self._current_texts["down_value"], self.font_value, down_val_col, "e"
            )
            self._make_text(
                "up_icon", left, self._row_y(1), self._current_texts["up_icon"], self.font_icon, up_col, "w"
            )
            self._make_text(
                "up_value", speed_right, self._row_y(1), self._current_texts["up_value"], self.font_value, up_val_col, "e"
            )

        if self._include_sysload():
            badge_right = self.window_width - self.border - CONTENT_PAD_X
            self._make_text(
                "cpu_badge", badge_right, self._row_y(0), self._current_texts["cpu_badge"], self.font_system, cpu_col, "e"
            )
            self._make_text(
                "ram_badge", badge_right, self._row_y(1), self._current_texts["ram_badge"], self.font_system, ram_col, "e"
            )

    def _draw_separator(self, height: int) -> None:
        if self.bg_canvas is None:
            return
        self.bg_canvas.delete("dynamic_sep")
        if not self._include_sysload():
            return
        sep_x = (
            self.border + CONTENT_PAD_X + self.icon_px + ICON_GAP + self.value_px + SEP_PAD
        )
        self.bg_canvas.create_line(
            sep_x,
            self.border + CONTENT_PAD_Y + 2,
            sep_x,
            height - self.border - CONTENT_PAD_Y - 2,
            fill=self._theme_color("separator"),
            width=1,
            tags="dynamic_sep",
        )

    def _row_y(self, row: int) -> float:
        return self.border + CONTENT_PAD_Y + row * self.row_h + self.row_h / 2.0

    def _make_text(
        self,
        key: str,
        x: float,
        y: float,
        text: str,
        font: Tuple[str, int, str],
        fill: str,
        anchor: str,
    ) -> None:
        if self.canvas is None:
            return
        self._current_texts[key] = text
        self._current_colors[key] = fill
        items: List[int] = []
        if self._use_text_shadow():
            shadow = self.canvas.create_text(
                x + TEXT_SHADOW_OFFSET,
                y + TEXT_SHADOW_OFFSET,
                text=text,
                font=font,
                fill=SHADOW_COLOR,
                anchor=anchor,
            )
            items.append(shadow)
        text_item = self.canvas.create_text(
            x, y, text=text, font=font, fill=fill, anchor=anchor
        )
        items.append(text_item)
        self._text_items[key] = items

    def _set_text(self, key: str, text: str, fill: Optional[str] = None) -> None:
        if self.canvas is None:
            return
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
        self.bg_canvas = tk.Canvas(
            self.bg_window,
            bg=BG_TRANSPARENT_KEY,
            highlightthickness=0,
            bd=0,
            width=self.window_width,
            height=self._card_h,
        )
        self.bg_canvas.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(
            self.root,
            bg=FG_TRANSPARENT_KEY,
            highlightthickness=0,
            bd=0,
            width=self.window_width,
            height=self._card_h,
        )
        self.canvas.pack(fill="both", expand=True)

        self._text_items = {}
        self._rebuild_text_items()

    def _rounded_rect(
        self,
        canvas: tk.Canvas,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        radius: float,
        fill: str,
    ) -> List[int]:
        r = max(0.0, min(radius, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
        if r < 2.0:
            return [canvas.create_rectangle(x1, y1, x2, y2, fill=fill, outline="")]
        items = [
            canvas.create_rectangle(x1 + r, y1, x2 - r, y2, fill=fill, outline=""),
            canvas.create_rectangle(x1, y1 + r, x2, y2 - r, fill=fill, outline=""),
        ]
        for bx, by, start in (
            (x1, y1, 90),
            (x2 - 2 * r, y1, 0),
            (x1, y2 - 2 * r, 180),
            (x2 - 2 * r, y2 - 2 * r, 270),
        ):
            items.append(
                canvas.create_arc(
                    bx,
                    by,
                    bx + 2 * r,
                    by + 2 * r,
                    start=start,
                    extent=90,
                    style="pieslice",
                    fill=fill,
                    outline="",
                )
            )
        return items

    def _window_alpha(self) -> float:
        return max(MIN_OPACITY, min(MAX_OPACITY, float(self.opacity)))

    def _surface_color(self) -> str:
        return self._theme_color("surface")

    def _border_color(self) -> str:
        if self._high_contrast:
            return FG_LOCK_FLASH if self._lock_flash else self._theme_color("border")
        return FG_LOCK_FLASH if self._lock_flash else BORDER_COLOR

    def _draw_card(self, width: int, height: int) -> None:
        """Paint or recolor the rounded card background without leaking items."""
        if self.bg_canvas is None:
            return
        inset = float(self.border)
        radius = float(min(self.radius, height / 2.0))
        border_fill = self._border_color()
        surface_fill = self._surface_color()
        geom = (int(width), int(height), radius, inset)

        if self._card_shapes and self._card_geom == geom:
            for item in self._card_outer_shapes:
                try:
                    self.bg_canvas.itemconfig(item, fill=border_fill)
                except tk.TclError:
                    pass
            for item in self._card_inner_shapes:
                try:
                    self.bg_canvas.itemconfig(item, fill=surface_fill)
                except tk.TclError:
                    pass
            return

        for item in self._card_shapes:
            try:
                self.bg_canvas.delete(item)
            except tk.TclError:
                pass
        outer = self._rounded_rect(
            self.bg_canvas, 0.0, 0.0, float(width), float(height), radius, border_fill
        )
        inner = self._rounded_rect(
            self.bg_canvas,
            inset,
            inset,
            float(width) - inset,
            float(height) - inset,
            max(0.0, radius - inset),
            surface_fill,
        )
        self._card_outer_shapes = outer
        self._card_inner_shapes = inner
        self._card_shapes = outer + inner
        self._card_geom = geom
        for item in self._card_shapes:
            self.bg_canvas.tag_lower(item)

    def _sync_layer_geometry(
        self, x: int, y: int, width: int, height: int
    ) -> None:
        self.root.geometry(f"{width}x{height}+{int(x)}+{int(y)}")
        if self.bg_window is not None:
            self.bg_window.geometry(f"{width}x{height}+{int(x)}+{int(y)}")

    def _apply_geometry(
        self, x: Optional[int] = None, y: Optional[int] = None
    ) -> None:
        rows = 1 if self.compact else 2
        height = max(
            rows * self.row_h + 2 * (self.border + CONTENT_PAD_Y),
            2 * self.radius + 4,
        )
        self._card_w, self._card_h = self.window_width, int(height)
        if x is None or y is None:
            x, y = self.root.winfo_x(), self.root.winfo_y()
        self._sync_layer_geometry(int(x), int(y), self.window_width, int(height))
        if self.canvas is not None:
            self.canvas.config(width=self.window_width, height=int(height))
        if self.bg_window is not None and self.bg_canvas is not None:
            self.bg_canvas.config(width=self.window_width, height=int(height))
            self._draw_card(self.window_width, int(height))
            self._draw_separator(int(height))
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
        self._set_text("cpu_badge", cpu_text, self._theme_color("cpu"))
        self._set_text("ram_badge", ram_text, self._theme_color("ram"))

    def _build_menu(self) -> None:
        menu_opts = dict(
            tearoff=0,
            bg=BG_CARD,
            fg=FG_TEXT,
            activebackground=BG_SPEED_ROW,
            activeforeground=FG_TEXT,
            selectcolor=FG_CHECK,
            font=FONT_MENU,
            disabledforeground=FG_LABEL,
        )
        self._menu_host = tk.Menu(self.root, **menu_opts)
        self.lock_var = tk.BooleanVar(value=self.locked)
        self.adapter_var = tk.StringVar(value=self.adapter)
        self.sysload_var = tk.BooleanVar(
            value=bool(self.config.get("show_sysload", True))
        )
        self.compact_var = tk.BooleanVar(value=self.compact)
        self.font_size_var = tk.StringVar(value=self.font_size_key)
        self.corner_var = tk.StringVar(value=self.corner_radius_key)
        self.autohide_var = tk.BooleanVar(value=bool(self.config.get("auto_hide")))
        self.snap_var = tk.BooleanVar(value=bool(self.config.get("snap_edges")))
        self.alert_var = tk.DoubleVar(
            value=float(self.config.get("alert_mbps", 0.0))
        )
        self.autostart_var = tk.BooleanVar(value=is_autostart_enabled())
        self.updates_on_start_var = tk.BooleanVar(
            value=bool(self.config.get("check_updates_on_start", True))
        )
        self.show_public_ip_var = tk.BooleanVar(
            value=bool(self.config.get("show_public_ip", False))
        )

        self.adapter_menu = tk.Menu(self._menu_host, **menu_opts)
        self._populate_adapter_menu()

        self.font_menu = tk.Menu(self._menu_host, **menu_opts)
        for fkey in ("small", "medium", "large", "xlarge"):
            self.font_menu.add_radiobutton(
                label=fkey.capitalize(),
                value=fkey,
                variable=self.font_size_var,
                command=lambda k=fkey: self.set_font_size(k),
                selectcolor=FG_CHECK,
            )

        self.corner_menu = tk.Menu(self._menu_host, **menu_opts)
        for ckey in ("sharp", "small", "medium", "large", "pill"):
            self.corner_menu.add_radiobutton(
                label=ckey.capitalize(),
                value=ckey,
                variable=self.corner_var,
                command=lambda k=ckey: self.set_corner_radius(k),
                selectcolor=FG_CHECK,
            )

        self.alert_menu = tk.Menu(self._menu_host, **menu_opts)
        for value in ALERT_CHOICES:
            self.alert_menu.add_radiobutton(
                label="Off" if value == 0 else f"above {value:g} MB/s",
                value=value,
                variable=self.alert_var,
                command=self._on_select_alert,
                selectcolor=FG_CHECK,
            )

    def popup_submenu(self, menu: tk.Menu, x: int, y: int) -> None:
        """Open a submenu reliably on Windows using tk_popup + grab_release."""
        try:
            menu.tk_popup(int(x), int(y))
        except tk.TclError:
            pass
        finally:
            try:
                menu.grab_release()
            except tk.TclError:
                pass

    def _populate_adapter_menu(self) -> None:
        status = adapter_status_map()
        self.adapter_menu.delete(0, "end")
        self.adapter_menu.add_radiobutton(
            label="All adapters (total)",
            value=ALL_ADAPTERS,
            variable=self.adapter_var,
            command=self._on_select_adapter,
            selectcolor=FG_CHECK,
        )
        self.adapter_menu.add_separator()
        if not self.adapters:
            self.adapter_menu.add_command(label="No adapters found", state="disabled")
        for name in self.adapters:
            marker = "" if status.get(name, True) else "   (down)"
            self.adapter_menu.add_radiobutton(
                label=shorten(name) + marker,
                value=name,
                variable=self.adapter_var,
                command=self._on_select_adapter,
                selectcolor=FG_CHECK,
            )
        self.adapter_menu.add_separator()
        self.adapter_menu.add_command(
            label="Refresh list", command=self.refresh_adapters
        )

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
        self._net_info_last = 0.0
        self._refresh_net_info()
        self._refresh_labels(0.0, 0.0)

    def _set_ping_target(self) -> None:
        current = str(self.config.get("ping_host", "")).strip()
        if current:
            current = f"{current}:{self.config.get('ping_port', 53)}"
        value = simpledialog.askstring(
            "Ping target",
            "Host or host:port (empty = Cloudflare/Google DNS):",
            initialvalue=current,
            parent=self.root,
        )
        if value is None:
            return
        value = value.strip()
        host, port = "", 53
        if value:
            if ":" in value:
                host, _, port_s = value.rpartition(":")
                host = host.strip()
                try:
                    port = max(1, min(65535, int(port_s)))
                except ValueError:
                    self._show_simple_message(
                        "Invalid port",
                        "Port must be a number between 1 and 65535. Using 53.",
                    )
                    port = 53
            else:
                host = value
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

    def _on_toggle_updates_on_start(self) -> None:
        self.config.set(
            "check_updates_on_start", bool(self.updates_on_start_var.get()), save=True
        )

    def _on_toggle_public_ip(self) -> None:
        """Public-IP lookup (api.ipify.org) is opt-in; toggling it re-fetches."""
        enabled = bool(self.show_public_ip_var.get())
        self.config.set("show_public_ip", enabled, save=True)
        self._net_info_last = 0.0
        if not enabled:
            self._net_info["public_ip"] = "--"

    def _open_opacity_popup(self) -> None:
        self.opacity_popup.toggle()

    def _schedule_config_save(self) -> None:
        if self._save_after_id is not None:
            return
        self._save_after_id = self.root.after(
            CONFIG_SAVE_DEBOUNCE_MS, self.flush_config
        )

    def flush_config(self) -> None:
        if self._save_after_id is not None:
            try:
                self.root.after_cancel(self._save_after_id)
            except tk.TclError:
                pass
            self._save_after_id = None
        self.config.save()

    def set_opacity(self, value: float) -> None:
        value = min(MAX_OPACITY, max(MIN_OPACITY, float(value)))
        if abs(value - self.opacity) < 0.005:
            return
        self.opacity = value
        self.config.set("opacity", self.opacity)
        self._schedule_config_save()
        try:
            if not self._faded:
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

    # ------------------------------------------------------------------
    # Thread-safe UI queue (no direct Tk calls from worker threads)
    # ------------------------------------------------------------------
    def _post_ui(self, callback: Callable[[], None]) -> None:
        self._ui_queue.put(callback)

    def _drain_ui_queue(self) -> None:
        while not self._closing:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                log.debug("ui queue callback failed", exc_info=True)

    def _schedule_fast_ui_drain(self) -> None:
        if self._closing or self._ui_drain_after_id is not None:
            return
        self._ui_drain_after_id = self.root.after(120, self._poll_ui_queue_fast)

    def _poll_ui_queue_fast(self) -> None:
        self._ui_drain_after_id = None
        if self._closing:
            return
        self._drain_ui_queue()
        if self._checking_updates:
            self._schedule_fast_ui_drain()

    def _maybe_check_updates_on_start(self) -> None:
        if not self.config.get("check_updates_on_start", True):
            return
        self.update_checker.check_async(self._on_updates_checked_silent)

    def _on_updates_checked_silent(self, data: Optional[Dict[str, Any]]) -> None:
        if data is None:
            return
        latest_version = UpdateChecker.latest_version(data)
        if UpdateChecker.is_newer(latest_version, APP_VERSION):
            self._post_ui(lambda: self._show_update_dialog(data))

    def _check_for_updates_manual(self) -> None:
        if self._closing or self._checking_updates:
            return
        self._checking_updates = True
        self._schedule_fast_ui_drain()

        def cb(data: Optional[Dict[str, Any]]) -> None:
            self._post_ui(lambda: self._after_manual_check(data))

        self.update_checker.check_async(cb)

    def _after_manual_check(self, data: Optional[Dict[str, Any]]) -> None:
        self._checking_updates = False
        if data is None:
            self._show_simple_message(
                "Update check failed",
                f"Could not check for updates.\n{self.update_checker.error}",
            )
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
        tk.Label(
            f,
            text=title,
            bg=BG_CARD,
            fg=FG_TEXT,
            font=(FONT_FAMILY, scale_pts(self.root, 11), "bold"),
        ).pack(anchor="w", pady=(0, 6))
        tk.Label(
            f,
            text=text,
            bg=BG_CARD,
            fg=FG_DIM,
            font=(FONT_FAMILY, scale_pts(self.root, 9)),
            justify="left",
            wraplength=scale_px(self.root, 320),
        ).pack(anchor="w")
        tk.Button(
            f,
            text="OK",
            bg=BG_SPEED_ROW,
            fg=FG_TEXT,
            font=(FONT_FAMILY, scale_pts(self.root, 9), "bold"),
            bd=0,
            relief="flat",
            cursor="hand2",
            padx=18,
            pady=4,
            command=win.destroy,
        ).pack(pady=(10, 0))
        win.bind("<Escape>", lambda _e: win.destroy())
        win.update_idletasks()
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        win.geometry(
            f"+{(sw - win.winfo_width()) // 2}+{(sh - win.winfo_height()) // 2}"
        )
        win.after(60, lambda: win.focus_force() if win.winfo_exists() else None)

    # ------------------------------------------------------------------
    # Positioning, Taskbar Docking & Z-Order
    # ------------------------------------------------------------------
    def _window_rect_overlaps(
        self, x: int, y: int, w: int, h: int, rect: Tuple[int, int, int, int]
    ) -> bool:
        left, top, right, bottom = rect
        return x < right and x + w > left and y < bottom and y + h > top

    def _taskbar_rect_cached(
        self, force: bool = False
    ) -> Optional[Tuple[int, int, int, int]]:
        now = time.monotonic()
        if (
            force
            or self._cached_taskbar is None
            or now - self._last_taskbar_probe >= TASKBAR_PROBE_INTERVAL
        ):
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
        return self._window_rect_overlaps(
            x, y, self.window_width, self._card_h, taskbar
        )

    def _center_in_taskbar(
        self, x: int, y: int, w: int, h: int, taskbar: Tuple[int, int, int, int]
    ) -> Tuple[int, int]:
        """Keep widget centered inside the taskbar axis consistently."""
        tl, tt, tr, tb = taskbar
        if tr - tl >= tb - tt:
            target_x = max(tl, min(x, tr - w))
            target_y = (
                tt + (tb - tt - h) // 2
                if h <= tb - tt
                else (tt if tt == 0 else tb - h)
            )
            return target_x, target_y
        target_x = (
            tl + (tr - tl - w) // 2
            if w <= tr - tl
            else (tl if tl == 0 else tr - w)
        )
        target_y = max(tt, min(y, tb - h))
        return target_x, target_y

    def _own_hwnds(self) -> Tuple[int, ...]:
        hwnds = [self._hwnd(self.root)]
        if self.bg_window is not None:
            hwnds.append(self._hwnd(self.bg_window))
        return tuple(h for h in hwnds if h)

    def _raise_windows(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_raise < 0.12:
            return
        if not force and is_fullscreen_app_active(self._own_hwnds()):
            return
        self._last_raise = now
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
        # No SWP_SHOWWINDOW: periodic raises must never fight withdraw/deiconify
        # (e.g. while Explorer restarts the taskbar).
        flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
        try:
            root_hwnd = self._hwnd(self.root)
            bg_hwnd = self._hwnd(self.bg_window) if self.bg_window is not None else 0
            if root_hwnd:
                # Root (text layer) stays at the top of the topmost band. Do
                # NOT pass the taskbar handle as hWndInsertAfter: SetWindowPos
                # places the window *behind* that handle, which buried the card
                # behind the taskbar instead of above it. Ownership (see
                # _bind_to_taskbar_owner) keeps owned windows above the taskbar.
                u.SetWindowPos(
                    root_hwnd, ctypes.c_void_p(HWND_TOPMOST), 0, 0, 0, 0, flags
                )
            if bg_hwnd:
                if root_hwnd:
                    # hWndInsertAfter = root puts the background layer directly
                    # behind the text layer, keeping the two layers paired.
                    u.SetWindowPos(bg_hwnd, root_hwnd, 0, 0, 0, 0, flags)
                else:
                    u.SetWindowPos(
                        bg_hwnd, ctypes.c_void_p(HWND_TOPMOST), 0, 0, 0, 0, flags
                    )
        except Exception:
            pass
        try:
            if self.bg_window is not None:
                self.bg_window.lift()
            self.root.lift()
        except tk.TclError:
            pass

    def _zorder_loop(self) -> None:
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
            int(interval * 1000), self._zorder_loop
        )

    def _on_configure(self, _event: tk.Event) -> None:
        if self._closing:
            return
        current = dpi_scale(self.root)
        if abs(current - self._last_dpi_scale) > 0.05:
            self._last_dpi_scale = current
            self._measure_layout()
            self._refresh_layout()
            self._raise_windows(force=True)

    def _install_session_end_hook(self) -> None:
        """Flush daily totals when Windows logs off or shuts down.

        Windows sends WM_QUERYENDSESSION / WM_ENDSESSION to top-level windows
        before terminating the process, where ``atexit`` may never run. The
        Tk root's window procedure is subclassed to flush synchronously; any
        failure is non-fatal and leaves the periodic + atexit flushes in charge.
        """
        if not IS_WINDOWS:
            return
        u = user32()
        if u is None:
            return
        try:
            hwnd = self._hwnd(self.root)
            if not hwnd:
                return
            proc_type = ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t,
                ctypes.c_void_p,
                ctypes.c_uint,
                ctypes.c_size_t,
                ctypes.c_ssize_t,
            )

            def _wndproc(h, msg, wparam, lparam):
                if msg in (WM_QUERYENDSESSION, WM_ENDSESSION):
                    try:
                        self.totals.flush()
                        self.config.save()
                    except Exception:
                        log.debug("session-end flush failed", exc_info=True)
                old_proc = self._old_wndproc
                if old_proc:
                    return u.CallWindowProcW(old_proc, h, msg, wparam, lparam)
                return 0

            self._wndproc_ref = proc_type(_wndproc)
            old = u.SetWindowLongPtrW(
                hwnd, GWLP_WNDPROC, ctypes.cast(self._wndproc_ref, ctypes.c_void_p)
            )
            if not old:
                log.debug("session-end hook not installed (SetWindowLongPtrW failed)")
                self._wndproc_ref = None
                return
            self._old_wndproc = old
        except Exception:
            log.debug("session-end hook failed", exc_info=True)
            self._wndproc_ref = None
            self._old_wndproc = None

    def _atexit_flush(self) -> None:
        try:
            if getattr(self, "_closing", True):
                return
            self.totals.flush()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Sparkline, Network Info & Sampled Per-Process Speed
    # ------------------------------------------------------------------
    def _sparkline_push(self, down_bps: float, up_bps: float) -> None:
        self._spark_down.append(max(0.0, down_bps))
        self._spark_up.append(max(0.0, up_bps))
        if len(self._spark_down) > SPARKLINE_SAMPLES:
            self._spark_down.pop(0)
            self._spark_up.pop(0)

    def _refresh_net_info(self) -> None:
        now = time.monotonic()
        if (
            self._net_info_busy
            or now - self._net_info_last < NET_INFO_REFRESH_INTERVAL
        ):
            return
        self._net_info_last = now
        self._net_info_busy = True
        adapter_snapshot = self.adapter
        fetch_public = bool(self.config.get("show_public_ip", False))
        threading.Thread(
            target=self._fetch_net_info,
            args=(adapter_snapshot, fetch_public),
            daemon=True,
        ).start()

    def _fetch_net_info(self, adapter: str, fetch_public: bool = False) -> None:
        info = {"local_ip": "--", "public_ip": "--", "wifi": "--"}
        try:
            try:
                if adapter == ALL_ADAPTERS:
                    for _name, addrs in psutil.net_if_addrs().items():
                        for a in addrs:
                            if a.family == socket.AF_INET and not a.address.startswith(
                                "127."
                            ):
                                info["local_ip"] = a.address
                                raise _StopLoop
                else:
                    for a in psutil.net_if_addrs().get(adapter, []):
                        if a.family == socket.AF_INET:
                            info["local_ip"] = a.address
                            break
            except _StopLoop:
                pass
            except Exception:
                log.debug("local ip read failed", exc_info=True)

            # Public IP is opt-in (config: show_public_ip): it contacts an
            # external service (api.ipify.org) and is off by default.
            if fetch_public:
                try:
                    req = urllib.request.Request(
                        "https://api.ipify.org", headers={"User-Agent": APP_NAME}
                    )
                    with urllib.request.urlopen(req, timeout=4) as resp:
                        info["public_ip"] = (
                            resp.read().decode("ascii", "ignore").strip() or "--"
                        )
                except Exception:
                    info["public_ip"] = "--"
            else:
                info["public_ip"] = "--"

            if IS_WINDOWS:
                try:
                    out = subprocess.run(
                        ["netsh", "wlan", "show", "interfaces"],
                        capture_output=True,
                        text=True,
                        timeout=4,
                        creationflags=CREATE_NO_WINDOW,
                    )
                    # netsh output is localized ("Signal" is e.g. "سیگنال" on
                    # a Persian Windows): prefer the English label when present,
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
        finally:
            self._net_info = info
            self._net_info_busy = False

    def _sample_proc_speed(self) -> None:
        """Best-effort sampled disk+network I/O delta for top connection holders."""
        now = time.monotonic()
        dt = max(0.001, now - self._proc_speed_last)
        self._proc_speed_last = now
        try:
            target_names = set(self.scanner.top_names_snapshot())
            if not target_names:
                self._proc_speed.clear()
                self._proc_io_last.clear()
                return
            result: Dict[str, Tuple[int, int]] = {}
            live_keys: set[Tuple[int, float]] = set()
            for proc in psutil.process_iter(attrs=["pid", "name", "create_time"]):
                try:
                    pname = proc.info["name"] or ""
                    if pname not in target_names:
                        continue
                    key = (proc.info["pid"], float(proc.info["create_time"] or 0.0))
                    live_keys.add(key)
                    io = proc.io_counters()
                    last = self._proc_io_last.get(key)
                    self._proc_io_last[key] = (io.read_bytes, io.write_bytes)
                    if last is None:
                        continue
                    down_bps = max(0, io.read_bytes - last[0]) / dt
                    up_bps = max(0, io.write_bytes - last[1]) / dt
                    prev = result.get(pname, (0, 0))
                    result[pname] = (int(prev[0] + down_bps), int(prev[1] + up_bps))
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            self._proc_io_last = {
                k: v for k, v in self._proc_io_last.items() if k in live_keys
            }
            self._proc_speed = result
        except Exception:
            log.debug("per-process speed sample failed", exc_info=True)

    def _enforce_taskbar_dock(self) -> None:
        if not self._taskbar_docked or not self.config.get("snap_edges"):
            return
        taskbar = self._taskbar_rect_cached()
        if not taskbar:
            return
        w, h = self.root.winfo_width(), self.root.winfo_height()
        x, y = self._center_in_taskbar(
            self.root.winfo_x(), self.root.winfo_y(), w, h, taskbar
        )
        if (self.root.winfo_x(), self.root.winfo_y()) != (x, y):
            self._move_windows(x, y)

    def _move_windows(self, x: int, y: int) -> None:
        self._suppress_bg_sync = True
        try:
            self._sync_layer_geometry(int(x), int(y), self._card_w, self._card_h)
        finally:
            self._suppress_bg_sync = False

    def _default_position(self) -> Tuple[int, int]:
        w, h = self.window_width, self._card_h
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        taskbar = taskbar_bounds(sw // 2, sh - 1)
        work = monitor_work_area(sw // 2, sh // 2)
        if taskbar and work:
            tl, tt, tr, tb = taskbar
            wl, wt, wr, wb = work
            if tb - tt >= h and tr - tl > w * 2:
                pref_x = max(tl, min(tr - w - 190, wr - w))
                return self._center_in_taskbar(pref_x, tt, w, h, taskbar)
            if tr - tl >= w and tb - tt > h * 2:
                pref_y = max(tt, min(tb - h - 12, wb - h))
                return self._center_in_taskbar(tl, pref_y, w, h, taskbar)
        if work:
            return work[2] - w - EDGE_MARGIN, work[3] - h - EDGE_MARGIN
        return sw - w - EDGE_MARGIN, sh - h - EDGE_MARGIN

    def _restore_position(self) -> None:
        self._apply_geometry()
        x, y = self.config.get("x"), self.config.get("y")
        if not isinstance(x, int) or not isinstance(y, int) or not self._on_screen(x, y):
            x, y = self._default_position()
        if not self._position_in_taskbar(int(x), int(y)):
            x, y = self._clamp_to_work_area(int(x), int(y))
        if self.config.get("snap_edges"):
            x, y = self._snap_position(int(x), int(y))
        self._apply_geometry(int(x), int(y))
        self._taskbar_docked = self._position_in_taskbar(int(x), int(y))
        self._raise_windows(force=True)
        log.info("startup: widget shown at (%s, %s)", x, y)

    def _on_screen(self, x: int, y: int) -> bool:
        bounds = enum_monitor_bounds()
        return not bounds or any(
            left <= x < right and top <= y < bottom
            for left, top, right, bottom in bounds
        )

    def _clamp_to_work_area(self, x: int, y: int) -> Tuple[int, int]:
        area = monitor_work_area(x + self.window_width // 2, y + self._card_h // 2)
        if area is None:
            return x, y
        left, top, right, bottom = area
        return (
            max(left, min(x, right - self.window_width)),
            max(top, min(y, bottom - self._card_h)),
        )

    def _snap_position(self, x: int, y: int) -> Tuple[int, int]:
        self.root.update_idletasks()
        w, h = self.root.winfo_width(), self.root.winfo_height()
        taskbar = taskbar_bounds(x + w // 2, y + h // 2)
        if taskbar:
            tl, tt, tr, tb = taskbar
            overlap = x < tr and x + w > tl and y < tb and y + h > tt
            near = x + w > tl and x < tr and (
                abs(y + h - tt) <= SNAP_DISTANCE
                or abs(y - tt) <= SNAP_DISTANCE
                or abs(x + w - tl) <= SNAP_DISTANCE
                or abs(x - tr) <= SNAP_DISTANCE
            )
            if overlap or near:
                return self._center_in_taskbar(x, y, w, h, taskbar)
        area = monitor_work_area(x + w // 2, y + h // 2)
        if area is None:
            return x, y
        left, top, right, bottom = area
        if abs(x - left) <= SNAP_DISTANCE:
            x = left + EDGE_MARGIN
        elif abs(x + w - right) <= SNAP_DISTANCE:
            x = right - w - EDGE_MARGIN
        if abs(y - top) <= SNAP_DISTANCE:
            y = top + EDGE_MARGIN
        elif abs(y + h - bottom) <= SNAP_DISTANCE:
            y = bottom - h - EDGE_MARGIN
        return max(left, min(x, right - w)), max(top, min(y, bottom - h))

    def reset_position(self) -> None:
        x, y = self._default_position()
        if self.config.get("snap_edges"):
            x, y = self._snap_position(x, y)
        self._apply_geometry(x, y)
        self._taskbar_docked = self._position_in_taskbar(x, y)
        self._raise_windows(force=True)
        self._save_position()

    def _save_position(self) -> None:
        self.config.set_many(
            {"x": int(self.root.winfo_x()), "y": int(self.root.winfo_y())}, save=True
        )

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
            self._save_position()

    def _update_lock_indicator(self) -> None:
        self._draw_card(self._card_w, self._card_h)

    def _flash_lock(self) -> None:
        if self._flash_after_id is not None:
            try:
                self.root.after_cancel(self._flash_after_id)
            except tk.TclError:
                pass
            self._flash_after_id = None
        self._lock_flash = True
        self._draw_card(self._card_w, self._card_h)
        self._flash_after_id = self.root.after(450, self._clear_lock_flash)

    def _clear_lock_flash(self) -> None:
        self._flash_after_id = None
        self._lock_flash = False
        self._draw_card(self._card_w, self._card_h)

    # ------------------------------------------------------------------
    # Events & Tooltip
    # ------------------------------------------------------------------
    def _bind_events(self) -> None:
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
            self.bg_window.bind(
                "<FocusIn>", lambda _event: self._raise_windows(force=True)
            )
            self.bg_window.bind(
                "<Visibility>", lambda _event: self._raise_windows(force=True)
            )
        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self.root.bind("<Escape>", lambda _event: self.tooltip.hide())

    def _on_double_click(self, _event: tk.Event) -> None:
        self._drag_offset = None
        self._drag_moved = False
        self.tooltip.hide()
        self.compact_var.set(not self.compact_var.get())
        self._on_toggle_compact()

    def _on_enter(self, _event: tk.Event) -> None:
        self._hovered = True
        self._cancel_tip_timers()
        self._set_faded(False)
        self._tip_after_id = self.root.after(TOOLTIP_DELAY_MS, self._show_tooltip)

    def _on_leave(self, _event: tk.Event) -> None:
        self._hovered = False
        self._cancel_tip_timers()
        self._hide_after_id = self.root.after(120, self.tooltip.hide)

    def _cancel_tip_timers(self) -> None:
        for attr in ("_tip_after_id", "_hide_after_id"):
            handle = getattr(self, attr)
            if handle is not None:
                try:
                    self.root.after_cancel(handle)
                except tk.TclError:
                    pass
                setattr(self, attr, None)

    def _show_tooltip(self) -> None:
        # Opening the tooltip kicks the background workers immediately; they
        # are otherwise only polled while the tooltip stays visible.
        self.ping.maybe_probe()
        self._refresh_net_info()
        self.scanner.maybe_scan(force=True)
        self._sample_proc_speed()
        self.tooltip.show(self._tooltip_data(), self.root)

    def _tooltip_data(self) -> Dict[str, Any]:
        cpu_text, ram_text = self.sysload.text_short()
        self.ping.maybe_probe()
        ping_val, jitter_val = self.ping.snapshot()
        info = self._net_info
        wifi_val = info.get("wifi", "--")
        net_line = f"wifi signal: {wifi_val}" if wifi_val != "--" else ""
        proc_rows = sorted(
            self._proc_speed.items(), key=lambda kv: kv[1][0], reverse=True
        )[:3]
        proc_text = (
            "\n".join(
                f"  {shorten(name, 18).ljust(18)} "
                f"\u2193{format_speed(d):>9}  \u2191{format_speed(u):>9}"
                for name, (d, u) in proc_rows
            )
            or "  --"
        )
        return {
            "down": format_speed(self.last_down),
            "up": format_speed(self.last_up),
            "cpu": cpu_text.replace("CPU ", ""),
            "ram": ram_text.replace("RAM ", ""),
            "ping": ping_val,
            "jitter": jitter_val,
            "local_ip": info.get("local_ip", "--"),
            "public_ip": info.get("public_ip", "--"),
            "adapter": shorten(
                "All adapters" if self.adapter == ALL_ADAPTERS else self.adapter, 22
            ),
            "session": (
                f"today {format_bytes(self.totals.daily_down + self.totals.daily_up)}"
                f"  \u00b7  up {format_duration(self.totals.session_seconds)}"
                f"  \u00b7  peak {format_speed(self.totals.peak_down)}"
            ),
            "_spark": (list(self._spark_down), list(self._spark_up)),
            "_net": net_line,
            "_proc": proc_text,
        }

    def _on_drag_start(self, event: tk.Event) -> None:
        if self.locked:
            self._flash_lock()
            return
        self._drag_offset = (
            event.x_root - self.root.winfo_x(),
            event.y_root - self.root.winfo_y(),
        )
        self._drag_start_root = (event.x_root, event.y_root)
        self._drag_moved = False

    def _on_drag_move(self, event: tk.Event) -> None:
        if self.locked or self._drag_offset is None:
            return
        if not self._drag_moved:
            if (
                abs(event.x_root - self._drag_start_root[0]) < DRAG_THRESHOLD_PX
                and abs(event.y_root - self._drag_start_root[1]) < DRAG_THRESHOLD_PX
            ):
                return
            self._drag_moved = True
        self.tooltip.hide()
        dx, dy = self._drag_offset
        self._move_windows(event.x_root - dx, event.y_root - dy)

    def _on_drag_end(self, _event: tk.Event) -> None:
        if self._drag_offset is None:
            return
        moved = self._drag_moved
        self._drag_offset = None
        self._drag_moved = False
        if not moved:
            return
        if self.config.get("snap_edges"):
            x, y = self._snap_position(self.root.winfo_x(), self.root.winfo_y())
            self._move_windows(x, y)
        self._bind_to_taskbar_owner(force=True)
        self._taskbar_docked = self._position_in_taskbar(
            self.root.winfo_x(), self.root.winfo_y()
        )
        self._raise_windows(force=True)
        self._save_position()

    def _on_right_click(self, event: tk.Event) -> None:
        self.tooltip.hide()
        self.context_panel.show(event.x_root, event.y_root)

    def _on_toggle_autostart(self) -> None:
        wanted = bool(self.autostart_var.get())
        if not set_autostart(wanted):
            self.autostart_var.set(not wanted)

    # ------------------------------------------------------------------
    # Main Tick Loop
    # ------------------------------------------------------------------
    def _tick(self) -> None:
        if self._closing:
            return
        self._drain_ui_queue()
        try:
            down, up, down_bytes, up_bytes = self.monitor.sample()
            self.last_down, self.last_up = down, up
            self.totals.add(down_bytes, up_bytes)
            self.totals.note_speed(down, up)
            # Feed bytes/sec rates (not raw per-tick bytes) to the sparkline.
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
            # Latency probe, network-info lookup and per-app I/O sampling only
            # run while the tooltip is visible: the idle widget does no
            # background probing, no external requests and no process scans.
            if self.tooltip.visible:
                self.ping.maybe_probe()
                self._refresh_net_info()
                self.scanner.maybe_scan()
                if now - self._proc_speed_last >= 1.0:
                    self._sample_proc_speed()
            hc = is_high_contrast()
            if hc != self._high_contrast:
                self._high_contrast = hc
                self._hc_palette = get_high_contrast_palette() if hc else {}
                self._rebuild_text_items()
                self._draw_card(self._card_w, self._card_h)
                self._draw_separator(self._card_h)
            self._enforce_taskbar_dock()
            self._raise_windows()
            if self.bg_window is not None and not self._suppress_bg_sync:
                rx, ry = self.root.winfo_x(), self.root.winfo_y()
                if (self.bg_window.winfo_x(), self.bg_window.winfo_y()) != (rx, ry):
                    self._sync_layer_geometry(rx, ry, self._card_w, self._card_h)
            if now - self._last_adapter_refresh >= ADAPTER_REFRESH_INTERVAL:
                self.refresh_adapters()
                self._last_adapter_refresh = now
            if self.locked:
                self._enforce_locked_position()
            if (
                self.tooltip.visible
                and now - self._last_tooltip_refresh >= TOOLTIP_REFRESH_INTERVAL
            ):
                self.tooltip.show(self._tooltip_data(), self.root)
                self._last_tooltip_refresh = now
        except Exception:
            log.debug("tick housekeeping failed", exc_info=True)
        self._after_id = self.root.after(REFRESH_MS, self._tick)

    def _update_idle_state(self, down: float, up: float) -> None:
        if not self.config.get("auto_hide"):
            return
        hovered = bool(getattr(self, "_hovered", False))
        tooltip = getattr(self, "tooltip", None)
        tip_open = bool(tooltip and getattr(tooltip, "visible", False))
        ctx = getattr(self, "context_panel", None)
        ctx_open = bool(ctx and getattr(ctx, "window", None) is not None)
        dash = getattr(ctx, "dashboard", None) if ctx else None
        dash_open = bool(dash and getattr(dash, "window", None) is not None)
        pop = getattr(self, "opacity_popup", None)
        pop_open = bool(pop and getattr(pop, "window", None) is not None)
        if hovered or tip_open or ctx_open or dash_open or pop_open:
            self._idle_ticks = 0
            self._set_faded(False)
            return
        if max(down, up) < IDLE_BPS:
            self._idle_ticks += 1
            if self._idle_ticks >= IDLE_TICKS:
                self._set_faded(True)
        else:
            self._idle_ticks = 0
            self._set_faded(False)

    def _idle_alpha(self) -> float:
        return max(0.12, round(self.opacity * IDLE_FACTOR, 2))

    def _set_faded(self, faded: bool) -> None:
        if faded == self._faded:
            return
        self._faded = faded
        try:
            self.root.attributes("-alpha", self._idle_alpha() if faded else 1.0)
            if self.bg_window is not None:
                self.bg_window.attributes(
                    "-alpha", self._idle_alpha() if faded else self._window_alpha()
                )
        except tk.TclError:
            pass

    def _enforce_locked_position(self) -> None:
        x, y = self.config.get("x"), self.config.get("y")
        if not (isinstance(x, int) and isinstance(y, int)):
            return
        if not self._on_screen(x, y):
            nx, ny = self._default_position()
            self._move_windows(nx, ny)
            self._taskbar_docked = self._position_in_taskbar(nx, ny)
            self._save_position()
            return
        if (self.root.winfo_x(), self.root.winfo_y()) != (x, y):
            self._move_windows(x, y)

    def _refresh_labels(self, down: float, up: float) -> None:
        alert_bps = self._alert_bps
        alert_col = self._theme_color("alert")
        down_col = alert_col if alert_bps and down >= alert_bps else self._theme_color("down")
        up_col = alert_col if alert_bps and up >= alert_bps else self._theme_color("up")
        self._set_text("down_value", format_speed(down), down_col)
        self._set_text("up_value", format_speed(up), up_col)

    def render_state(self) -> Dict[str, Any]:
        """Return the geometry/opacity contract used by visual regression tests."""
        text_alpha = self._idle_alpha() if self._faded else 1.0
        bg_alpha = self._idle_alpha() if self._faded else float(self._window_alpha())
        return {
            "version": APP_VERSION,
            "width": int(self._card_w),
            "height": int(self._card_h),
            "faded": bool(self._faded),
            "text_alpha": float(text_alpha),
            "background_alpha": float(bg_alpha),
            "layers_aligned": (
                self.bg_window is None
                or (self.root.winfo_x(), self.root.winfo_y())
                == (self.bg_window.winfo_x(), self.bg_window.winfo_y())
            ),
        }

    def quit(self) -> None:
        if self._closing:
            return
        self._closing = True
        for handle in (
            self._after_id,
            self._tip_after_id,
            self._hide_after_id,
            self._flash_after_id,
            self._save_after_id,
            self._zorder_after_id,
            self._ui_drain_after_id,
        ):
            if handle is not None:
                try:
                    self.root.after_cancel(handle)
                except tk.TclError:
                    pass
        self._after_id = self._tip_after_id = self._hide_after_id = None
        self._flash_after_id = self._save_after_id = None
        self._zorder_after_id = self._ui_drain_after_id = None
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
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def run(self) -> None:
        try:
            self.root.mainloop()
        except KeyboardInterrupt:
            self.quit()


# ---------------------------------------------------------------------------
# Entry Point & Single-Instance Guard
# ---------------------------------------------------------------------------
_instance_mutex: Any = None


def claim_single_instance(wait_seconds: float = 0.0) -> bool:
    """Prevent duplicate taskbar widgets; optionally wait for updater restart."""
    global _instance_mutex
    if not IS_WINDOWS:
        return True
    try:
        # use_last_error=True + ctypes.get_last_error() is the documented-safe
        # pattern: a plain GetLastError() call can be clobbered by intervening
        # ctypes activity between CreateMutexW and the read.
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CreateMutexW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_wchar_p,
        ]
        kernel32.CloseHandle.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

        deadline = time.monotonic() + max(0.0, wait_seconds)
        while True:
            handle = kernel32.CreateMutexW(None, 1, f"Local\\{APP_NAME}_singleton")
            err = ctypes.get_last_error()
            if handle and err != ERROR_ALREADY_EXISTS:
                _instance_mutex = handle
                return True
            if handle:
                kernel32.CloseHandle(handle)
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.25)
    except Exception:
        return True


def main() -> int:
    setup_logging()
    _cleanup_old_backup()
    log.info(
        "startup: launched exe=%s argv=%r frozen=%s",
        sys.executable,
        sys.argv,
        bool(getattr(sys, "frozen", False)),
    )
    if "--version" in sys.argv or "-v" in sys.argv:
        print(f"{APP_NAME} {APP_VERSION}")
        return 0
    if not IS_WINDOWS:
        print(f"{APP_NAME} {APP_VERSION} is Windows-only.", file=sys.stderr)
        print(
            "It uses the Windows taskbar/DPI/registry APIs and does not run "
            "on macOS or Linux.",
            file=sys.stderr,
        )
        return 1
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(
            ctypes.c_void_p(DPI_AWARENESS_PER_MONITOR_V2)
        )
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

    wait_sec = 8.0 if "--wait-for-exit" in sys.argv else 0.0
    if not claim_single_instance(wait_seconds=wait_sec):
        log.warning("another instance is already running")
        try:
            ctypes.windll.user32.MessageBoxW(
                0, f"{APP_NAME} is already running.", APP_NAME, MB_ICONINFORMATION
            )
        except Exception:
            pass
        return 0

    ensure_autostart_healthy()
    try:
        SpeedWidget().run()
    except Exception:
        log.exception("fatal error")
        try:
            ctypes.windll.user32.MessageBoxW(
                0,
                f"{APP_NAME} failed to start:\n\n{traceback.format_exc()[:800]}",
                APP_NAME,
                MB_ICONERROR,
            )
        except Exception:
            pass
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())