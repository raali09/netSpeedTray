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
        self.opacity_popup = types.SimpleNamespace(visible=False)
        self.fades = []
        # Use the real interaction check against these fake attributes.
        self._is_interacting = lambda: nst.SpeedWidget._is_interacting(self)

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
        fake.opacity_popup.visible = True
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
            assert pm.online is True
            assert pm.value.endswith(" ms")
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
            assert pm.online is True, "IPv6 literal target should be reachable"
            assert pm.value.endswith(" ms")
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
        assert pm.online is False
        assert pm.value == "--"
