"""Tests for UI-adjacent logic that can run without creating Tk windows.

Covers the v2.18.4 fixes:
  * ``_link_up`` must not treat "Local Area Connection" as a loopback adapter;
  * auto-hide must never fade while hovered or while a popup/tooltip is open;
  * ``PingMonitor`` probes localhost over IPv4 and IPv6.
"""
from __future__ import annotations

import socket
import types

import pytest

pytest.importorskip("tkinter")

import netspeedtray as nst  # noqa: E402


class _Stat:
    def __init__(self, isup: bool = True) -> None:
        self.isup = isup


# ---------------------------------------------------------------------------
# SpeedWidget._link_up
# ---------------------------------------------------------------------------
class TestLinkUp:
    def _link_up(self, monkeypatch, stats):
        monkeypatch.setattr(nst.psutil, "net_if_stats", lambda: stats)
        return nst.SpeedWidget._link_up(object())

    def test_local_area_connection_counts_as_link(self, monkeypatch):
        # Regression: startswith("lo") skipped "Local Area Connection".
        assert self._link_up(monkeypatch, {"Local Area Connection": _Stat(True)}) is True

    def test_real_loopback_only_is_not_a_link(self, monkeypatch):
        assert self._link_up(monkeypatch, {"Loopback Pseudo-Interface 1": _Stat(True)}) is False
        assert self._link_up(monkeypatch, {"lo": _Stat(True)}) is False

    def test_pseudo_interfaces_are_ignored(self, monkeypatch):
        stats = {
            "Teredo Tunneling Pseudo-Interface": _Stat(True),
            "isatap.example": _Stat(True),
        }
        assert self._link_up(monkeypatch, stats) is False

    def test_down_adapters_are_ignored(self, monkeypatch):
        assert self._link_up(monkeypatch, {"Ethernet": _Stat(False)}) is False
        assert self._link_up(monkeypatch, {"Ethernet": _Stat(False), "Wi-Fi": _Stat(True)}) is True

    def test_empty_stats_fails_open(self, monkeypatch):
        assert self._link_up(monkeypatch, {}) is True


# ---------------------------------------------------------------------------
# Auto-hide state machine (exercised on a lightweight fake widget)
# ---------------------------------------------------------------------------
class _FakeWidget:
    def __init__(self, auto_hide: bool = True) -> None:
        self.config = {"auto_hide": auto_hide}
        self._idle_ticks = 0
        self._hovered = False
        self._faded = False
        self.tooltip = types.SimpleNamespace(visible=False)
        self.context_panel = types.SimpleNamespace(window=None, dashboard=None)
        self.opacity_popup = types.SimpleNamespace(window=None)
        self.fades = []

    def _set_faded(self, faded: bool) -> None:
        self._faded = faded
        self.fades.append(faded)


def _tick_idle(fake, n=1, down=0.0, up=0.0):
    for _ in range(n):
        nst.SpeedWidget._update_idle_state(fake, down, up)


class TestAutoHide:
    def test_fades_after_idle_ticks(self):
        fake = _FakeWidget()
        _tick_idle(fake, nst.IDLE_TICKS - 1)
        assert fake._faded is False
        _tick_idle(fake, 1)
        assert fake._faded is True

    def test_does_not_fade_while_hovered(self):
        fake = _FakeWidget()
        fake._hovered = True
        _tick_idle(fake, 10)
        assert fake._faded is False
        assert fake._idle_ticks == 0

    def test_does_not_fade_while_tooltip_visible(self):
        fake = _FakeWidget()
        fake.tooltip.visible = True
        _tick_idle(fake, 10)
        assert fake._faded is False

    def test_does_not_fade_while_popups_open(self):
        fake = _FakeWidget()
        fake.context_panel.window = object()
        _tick_idle(fake, 10)
        assert fake._faded is False

        fake = _FakeWidget()
        fake.context_panel.dashboard = types.SimpleNamespace(window=object())
        _tick_idle(fake, 10)
        assert fake._faded is False

        fake = _FakeWidget()
        fake.opacity_popup.window = object()
        _tick_idle(fake, 10)
        assert fake._faded is False

    def test_traffic_unfades_and_resets_counter(self):
        fake = _FakeWidget()
        _tick_idle(fake, nst.IDLE_TICKS)
        assert fake._faded is True
        _tick_idle(fake, 1, down=5000.0)
        assert fake._faded is False
        assert fake._idle_ticks == 0

    def test_disabled_auto_hide_does_nothing(self):
        fake = _FakeWidget(auto_hide=False)
        _tick_idle(fake, 10)
        assert fake._faded is False
        assert fake.fades == []


# ---------------------------------------------------------------------------
# PingMonitor (TCP connect probe)
# ---------------------------------------------------------------------------
class TestPingMonitorProbe:
    def test_probe_localhost_ipv4(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            srv.bind(("127.0.0.1", 0))
            srv.listen(4)
            port = srv.getsockname()[1]
            pm = nst.PingMonitor("127.0.0.1", port)
            pm._probe()
            assert pm.value.endswith(" ms")
            assert pm.snapshot()[0] == pm.value
        finally:
            srv.close()

    def test_probe_localhost_ipv6(self):
        if not socket.has_ipv6:
            pytest.skip("IPv6 not available")
        try:
            srv = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            srv.bind(("::1", 0))
        except OSError:
            pytest.skip("IPv6 loopback unavailable")
        try:
            srv.listen(4)
            port = srv.getsockname()[1]
            pm = nst.PingMonitor("::1", port)
            pm._probe()
            assert pm.value.endswith(" ms"), "IPv6 literal target should be reachable"
        finally:
            srv.close()

    def test_probe_closed_port_marks_offline_after_confirm_rounds(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.close()  # nothing listens on this port any more
        pm = nst.PingMonitor("127.0.0.1", port)
        for _ in range(nst.OFFLINE_CONFIRM_ROUNDS):
            pm._probe()
        assert pm.value == "offline"


# ---------------------------------------------------------------------------
# Autostart helpers (command parsing / staleness detection)
# ---------------------------------------------------------------------------
class TestAutostartHelpers:
    def test_command_paths_parses_quoted_and_bare(self):
        assert nst._command_paths('"C://a b//pythonw.exe" "C://x y//app.py"') == [
            "C://a b//pythonw.exe",
            "C://x y//app.py",
        ]
        assert nst._command_paths("C://app//NetSpeedTray.exe") == [
            "C://app//NetSpeedTray.exe"
        ]
        assert nst._command_paths("") == []

    def test_matches_current_accepts_current_command(self, monkeypatch):
        monkeypatch.setattr(
            nst, "autostart_command", lambda: '"C://Apps//NetSpeedTray.exe"'
        )
        assert nst._autostart_matches_current('"c://apps//netspeedtray.exe"') is True
        assert nst._autostart_matches_current('"D://Old//NetSpeedTray.exe"') is False

    def test_target_exists_checks_every_registered_path(self, tmp_path):
        exe = tmp_path / "pythonw.exe"
        script = tmp_path / "app.py"
        exe.write_text("")
        script.write_text("")
        cmd = f'"{exe}" "{script}"'
        assert nst._autostart_target_exists(cmd) is True
        script.unlink()
        assert nst._autostart_target_exists(cmd) is False

    def test_windows_store_alias_is_tolerated(self):
        alias = (
            '"C://Program Files//WindowsApps//'
            'PythonSoftwareFoundation.Python.3.12_qbz5n2kfra8p0//pythonw.exe"'
        )
        assert nst._autostart_target_exists(alias) is True
        # ...but a missing script next to it is still reported as stale.
        assert nst._autostart_target_exists(alias + ' "C://missing//app.py"') is False

    def test_is_elevated_returns_bool(self):
        assert isinstance(nst.is_elevated(), bool)

    def test_startup_enabled_header_is_12_bytes(self):
        assert nst.STARTUP_ENABLED_HEADER == b"\x02" + b"\x00" * 11


# ---------------------------------------------------------------------------
# Network info worker (public-IP opt-in, localized netsh parsing)
# ---------------------------------------------------------------------------
class _FakeNetInfoWidget:
    def __init__(self):
        self._net_info = {}
        self._net_info_busy = True


class TestFetchNetInfo:
    def test_public_ip_lookup_is_opt_in(self, monkeypatch):
        called = []
        monkeypatch.setattr(
            nst.urllib.request, "urlopen", lambda *a, **k: called.append(1)
        )
        monkeypatch.setattr(nst.psutil, "net_if_addrs", lambda: {})
        monkeypatch.setattr(
            nst.subprocess,
            "run",
            lambda *a, **k: types.SimpleNamespace(stdout=""),
        )
        fake = _FakeNetInfoWidget()
        nst.SpeedWidget._fetch_net_info(fake, nst.ALL_ADAPTERS, False)
        assert called == [], "ipify must not be contacted unless show_public_ip is on"
        assert fake._net_info["public_ip"] == "--"
        assert fake._net_info_busy is False

    def test_wifi_signal_parsed_without_english_keyword(self, monkeypatch):
        monkeypatch.setattr(nst.psutil, "net_if_addrs", lambda: {})
        english = (
            "    Name                   : Wi-Fi\r\n"
            "    State                  : connected\r\n"
            "    Signal                 : 87%\r\n"
        )
        localized = (
            "    نام                    : Wi-Fi\r\n"
            "    وضعیت                  : متصل\r\n"
            "    سیگنال                 : 73%\r\n"
        )
        for output, expected in ((english, "87%"), (localized, "73%")):
            monkeypatch.setattr(
                nst.subprocess,
                "run",
                lambda *a, _o=output, **k: types.SimpleNamespace(stdout=_o),
            )
            fake = _FakeNetInfoWidget()
            nst.SpeedWidget._fetch_net_info(fake, nst.ALL_ADAPTERS, False)
            assert fake._net_info["wifi"] == expected


# ---------------------------------------------------------------------------
# Tooltip sparkline: first render before the canvas has been laid out
# ---------------------------------------------------------------------------
class _FakeSparkCanvas:
    def __init__(self):
        self.lines = []

    def delete(self, _tag):
        self.lines.clear()

    def update_idletasks(self):
        pass

    def winfo_width(self):
        return 1  # Tk reports 1x1 for a not-yet-mapped canvas

    def winfo_height(self):
        return 1

    def create_line(self, pts, **kwargs):
        self.lines.append((list(pts), kwargs))


class _FakeParent:
    def winfo_id(self):
        raise RuntimeError("no hwnd")

    def winfo_fpixels(self, _unit):
        raise RuntimeError("no tk")


class TestSparklineFirstRender:
    def test_unmapped_canvas_uses_nominal_size(self):
        tip = nst.Tooltip(_FakeParent())
        canvas = _FakeSparkCanvas()
        tip.spark_canvas = canvas
        tip._draw_sparkline(([0.0, 100.0, 50.0], [0.0, 10.0, 20.0]))
        assert len(canvas.lines) == 2
        xs = [pt[0] for pt in canvas.lines[0][0]]
        assert max(xs) == nst.SPARKLINE_WIDTH
        assert min(xs) == 0.0
