# SPDX-License-Identifier: Apache-2.0
"""Exercise the real peer cache without requiring a tailnet or any sockets."""
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import szl_backend_hardening as bh


@pytest.fixture
def status(monkeypatch):
    for key in (*bh._NODE_RESOLVE["chaski"]["url_envs"], "A11OY_GPU_NODE_CHASKI_IP",
                *bh._NODE_RESOLVE["omen-betterwithage"]["url_envs"],
                *bh._NODE_RESOLVE["rtx-betterwithage"]["url_envs"],
                "A11OY_GPU_NODE_RTX_BETTERWITHAGE_IP", "A11OY_GPU_NODE_OMEN_BETTERWITHAGE_IP"):
        monkeypatch.delenv(key, raising=False)
    reader = Mock()
    monkeypatch.setattr(bh, "_TAILSCALE_CACHE", bh.TTLCache(ttl=30))
    monkeypatch.setattr(bh._subprocess, "run", reader)
    return reader


def node(name, ip):
    return {"HostName": name, "TailscaleIPs": ["fd00::1", ip]}


def response(*peers):
    return SimpleNamespace(returncode=0, stdout=json.dumps({"Peer": dict(enumerate(peers))}))


def test_live_peer_read_is_cached_and_invalidatable(status):
    status.return_value = response(dict(node("Chaski", "100.64.0.5"), DNSName="worker.example."))
    first = bh._tailscale_peers()
    assert first == {"chaski": "100.64.0.5", "worker": "100.64.0.5"}
    first.clear()
    assert bh._resolve_node_target("chaski", "192.0.2.1", 8080) == (
        "100.64.0.5", 8080, "tailscale-live")
    status.assert_called_once_with(["tailscale", "status", "--json"],
                                   capture_output=True, text=True, timeout=1.0)
    bh._TAILSCALE_CACHE.invalidate("peers")
    status.return_value = response(node("Chaski", "100.64.0.7"))
    assert bh._tailscale_peers() == {"chaski": "100.64.0.7"}


@pytest.mark.parametrize("failure", [FileNotFoundError(), subprocess.TimeoutExpired("tailscale", 1)])
def test_unavailable_status_is_bounded_and_negative_cached(status, failure):
    status.side_effect = failure
    for _ in range(3):
        assert bh._resolve_node_target("chaski", "192.0.2.1", 90) == (
            "192.0.2.1", 90, "static-fallback")
    assert status.call_count == 1


@pytest.mark.parametrize("names", [
    ("chaski", "CHASKI"), ("replit", "replit-chaski"), ("chaski-1", "chaski-2"),
    ("chaski-unrelated", "notchaski"),
])
def test_conflicting_or_unrelated_names_do_not_change_target(status, names):
    status.return_value = response(node(names[0], "100.64.0.5"), node(names[1], "100.64.0.6"))
    assert bh._resolve_node_target("chaski", "192.0.2.1", 90) == (
        "192.0.2.1", 90, "static-fallback")


def test_shared_machine_names_do_not_assign_two_roles(status):
    status.return_value = response(node("betterwithage", "100.64.0.5"),
                                     node("betterwithage-1", "100.64.0.6"))
    for name in ("omen-betterwithage", "rtx-betterwithage"):
        assert bh._resolve_node_target(name, "192.0.2.1", 90)[2] == "static-fallback"


def test_host_and_dns_alias_for_same_device_count_once(status):
    status.return_value = response(dict(node("omen-1", "100.64.0.5"),
                                         DNSName="omen-betterwithage-1.example."))
    assert bh._resolve_node_target("omen-betterwithage", "192.0.2.1", 90) == (
        "100.64.0.5", 90, "tailscale-lead")


def test_out_of_range_address_and_malformed_data_fail_closed(status):
    for reply in (response(node("chaski", "192.0.2.5")), SimpleNamespace(returncode=0, stdout="{"),
                  SimpleNamespace(returncode=1, stdout="{}")):
        bh._TAILSCALE_CACHE.invalidate("peers")
        status.return_value = reply
        assert bh._tailscale_peers() == {}


def test_operator_pin_wins_without_consulting_tailnet(status, monkeypatch):
    monkeypatch.setenv("A11OY_GPU_NODE_CHASKI_IP", "192.0.2.2")
    assert bh._resolve_node_target("chaski", "192.0.2.1", 90) == ("192.0.2.2", 90, "env-pin")
    status.assert_not_called()
