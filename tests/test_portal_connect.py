"""The setup page must really join the network the user picked.

Bugs found 2026-12-06 by joining the hotspot from another machine:
- connect_to_wifi passed `--passwd-file` as a global nmcli option, which nmcli
  rejects, so the typed password was never used. It only "worked" because the
  saved network reconnected by itself once the hotspot went down.
- Saved connections were matched by name, but the frame's is named
  `netplan-wlan0-<SSID>`, and success meant "on any WiFi", not the chosen one.
- The captive-portal DNS still pointed at the old hotspot address.
"""

import os
import pathlib

import pytest

import wifi_manager

REPO = pathlib.Path(__file__).resolve().parent.parent
NEW_UUID = "0f6c5a52-6d1e-4c38-9b7e-2f1d9a3c4e5b"


@pytest.fixture
def nm(monkeypatch):
    """Fake NetworkManager: records commands and the password file contents."""
    state = {"cmds": [], "pw_files": [], "current": None, "joins": "HomeNet",
             "saved": {"netplan-wlan0-HomeNet": "HomeNet"}}

    def run_cmd(cmd, check=True):
        state["cmds"].append(cmd)
        if cmd[1:3] == ["con", "add"]:
            name = cmd[cmd.index("con-name") + 1]
            return f"Connection '{name}' ({NEW_UUID}) successfully added."
        if cmd[1:3] == ["con", "up"] or cmd[3:5] == ["con", "up"]:
            if "passwd-file" in cmd:
                path = cmd[cmd.index("passwd-file") + 1]
                state["pw_files"].append((path, pathlib.Path(path).read_text()))
            state["current"] = state["joins"]
        return ""

    monkeypatch.setattr(wifi_manager, "run_cmd", run_cmd)
    monkeypatch.setattr(wifi_manager, "is_ap_mode", lambda: False)
    monkeypatch.setattr(wifi_manager, "get_wifi_interface", lambda: "wlan0")
    monkeypatch.setattr(wifi_manager, "get_saved_ssids", lambda: dict(state["saved"]))
    monkeypatch.setattr(wifi_manager, "get_current_ssid", lambda: state["current"])
    monkeypatch.setattr(wifi_manager.time, "sleep", lambda s: None)
    return state


def _con_up(state):
    return next(c for c in state["cmds"] if "up" in c and "con" in c)


def test_typed_password_reaches_nmcli_as_passwd_file(nm):
    assert wifi_manager.connect_to_wifi("HomeNet", "s3cret pass") is True
    up = _con_up(nm)
    assert up[0] == "nmcli" and "--passwd-file" not in up
    assert up[up.index("up") + 1] == "netplan-wlan0-HomeNet"
    assert up[up.index("up") + 2] == "passwd-file"
    path, content = nm["pw_files"][0]
    assert content == "802-11-wireless-security.psk:s3cret pass\n"
    assert not os.path.exists(path)  # removed after use
    assert not any("s3cret pass" in " ".join(c) for c in nm["cmds"])


def test_saved_network_is_found_by_ssid_not_name(nm):
    wifi_manager.connect_to_wifi("HomeNet", "pw")
    assert not any(c[1:3] == ["con", "add"] for c in nm["cmds"])


def test_new_network_gets_a_saved_wpa_connection(nm):
    nm["joins"] = "NewRouter"
    assert wifi_manager.connect_to_wifi("NewRouter", "pw12345678") is True
    add = next(c for c in nm["cmds"] if c[1:3] == ["con", "add"])
    assert add[add.index("ssid") + 1] == "NewRouter"
    assert add[add.index("con-name") + 1] == "NewRouter"
    assert add[add.index("wifi-sec.key-mgmt") + 1] == "wpa-psk"
    assert "pw12345678" not in add
    assert nm["cmds"].index(add) < nm["cmds"].index(_con_up(nm))


def test_ending_up_on_another_network_is_a_failure(nm):
    nm["joins"] = "HomeNet"  # the old network came back instead
    assert wifi_manager.connect_to_wifi("NewRouter", "wrong-password") is False


def test_failed_new_network_is_not_left_saved(nm):
    nm["joins"] = None
    assert wifi_manager.connect_to_wifi("NewRouter", "wrong-password") is False
    assert ["nmcli", "con", "delete", "uuid", NEW_UUID] in nm["cmds"]


def test_ssid_named_like_another_connection_never_touches_it(nm):
    """A typed SSID can match an existing connection's name ("Hotspot", the
    home network's profile): only the profile made here may be used or deleted."""
    nm["joins"] = None
    assert wifi_manager.connect_to_wifi("Hotspot", "pw12345678") is False
    up = _con_up(nm)
    assert up[up.index("up") + 1:up.index("up") + 3] == ["uuid", NEW_UUID]
    deletes = [c for c in nm["cmds"] if c[1:3] == ["con", "delete"]]
    assert deletes == [["nmcli", "con", "delete", "uuid", NEW_UUID]]


def test_failed_saved_network_is_kept(nm):
    nm["joins"] = None
    assert wifi_manager.connect_to_wifi("HomeNet", "wrong-password") is False
    assert not any(c[1:3] == ["con", "delete"] for c in nm["cmds"])


def test_open_network_needs_no_password(nm):
    nm["joins"] = "CafeWiFi"
    assert wifi_manager.connect_to_wifi("CafeWiFi", "") is True
    add = next(c for c in nm["cmds"] if c[1:3] == ["con", "add"])
    assert "wifi-sec.key-mgmt" not in add
    assert "passwd-file" not in _con_up(nm)


def test_captive_dns_points_at_the_hotspot_address():
    lines = (REPO / "captive-dnsmasq.conf").read_text().split("\n")
    rules = [ln for ln in lines if ln.startswith("address=")]
    assert rules == [f"address=/#/{wifi_manager.AP_IP}"]
