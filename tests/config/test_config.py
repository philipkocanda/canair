"""Tests for the `canair config` command and canair.config edit helpers."""

from __future__ import annotations

import argparse

import pytest
import yaml

from canair.cli.commands.config import edit as edit_cmd
from canair.cli.commands.config import show as show_cmd


def _reset():
    from canair.config import file as config_file

    config_file.load_config.cache_clear()


class TestCoerceScalar:
    def test_int(self):
        from canair.config.file import coerce_scalar

        assert coerce_scalar("35000") == 35000
        assert coerce_scalar("-1") == -1

    def test_bool_and_null(self):
        from canair.config.file import coerce_scalar

        assert coerce_scalar("true") is True
        assert coerce_scalar("False") is False
        assert coerce_scalar("null") is None

    def test_strings_stay_strings(self):
        from canair.config.file import coerce_scalar

        assert coerce_scalar("10.0.2.86") == "10.0.2.86"  # IP: not an int
        assert coerce_scalar("slcan-tcp") == "slcan-tcp"

    def test_float(self):
        from canair.config.file import coerce_scalar

        assert coerce_scalar("2.0") == 2.0
        assert coerce_scalar("0.5") == 0.5

    def test_non_finite_floats_stay_strings(self):
        from canair.config.file import coerce_scalar

        # float() accepts inf/nan; we must not silently store non-finite values.
        assert coerce_scalar("inf") == "inf"
        assert coerce_scalar("nan") == "nan"


class TestSetConfigKey:
    def test_nested_key_creates_block(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file

        _reset()
        config_file.set_config_key("transport.type", "slcan-tcp")
        config_file.set_config_key("transport.port", 35000)
        _reset()
        cfg = config_file.load_config()
        assert cfg["transport"] == {"type": "slcan-tcp", "port": 35000}

    def test_map_key(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file

        _reset()
        config_file.set_config_key("wican_addresses.home", "10.0.2.86")
        _reset()
        assert config_file.load_config()["wican_addresses"]["home"] == "10.0.2.86"

    def test_preserves_starter_comments(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file

        _reset()
        path = config_file.set_config_key("default_wican", "home")
        text = path.read_text()
        assert "# canair configuration" in text  # seeded comment block survives
        assert "default_wican: home" in text

    def test_updates_existing_nested_in_place(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file

        _reset()
        config_file.set_config_key("transport.type", "wican-ws")
        config_file.set_config_key("transport.type", "slcan-tcp")
        _reset()
        assert config_file.load_config()["transport"]["type"] == "slcan-tcp"


class TestUnsetConfigKey:
    def test_removes_key(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file

        _reset()
        config_file.set_config_key("transport.type", "slcan-tcp")
        config_file.set_config_key("transport.port", 35000)
        _path, removed = config_file.unset_config_key("transport.port")
        assert removed
        _reset()
        cfg = config_file.load_config()
        assert "port" not in cfg["transport"]
        assert cfg["transport"]["type"] == "slcan-tcp"

    def test_absent_key_returns_false(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file

        _reset()
        _path, removed = config_file.unset_config_key("nope")
        assert removed is False


class TestGetConfigKey:
    def test_dotted_lookup(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file

        _reset()
        config_file.set_config_key("transport.port", 35000)
        _reset()
        assert config_file.get_config_key("transport.port") == 35000
        assert config_file.get_config_key("transport.missing") is None
        assert config_file.get_config_key("missing") is None


class TestWicanModel:
    def test_defaults_to_pro(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import devices as config_devices

        _reset()
        assert config_devices.wican_model() == "pro"
        assert config_devices.is_wican_pro() is True

    def test_classic(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import devices as config_devices
        from canair.config import file as config_file

        _reset()
        config_file.set_config_key("wican_model", "classic")
        _reset()
        assert config_devices.wican_model() == "classic"
        assert config_devices.is_wican_pro() is False

    def test_normalizes_case_and_whitespace(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import devices as config_devices
        from canair.config import file as config_file

        _reset()
        config_file.set_config_key("wican_model", "  Classic ")
        _reset()
        assert config_devices.wican_model() == "classic"

    def test_unknown_value_falls_back_to_pro(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import devices as config_devices
        from canair.config import file as config_file

        _reset()
        config_file.set_config_key("wican_model", "deluxe")
        _reset()
        assert config_devices.wican_model() == "pro"


class TestConfigCommand:
    def test_show_json(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        _reset()
        rc = show_cmd.cmd_show(argparse.Namespace(json=True))
        assert rc == 0
        import json

        out = json.loads(capsys.readouterr().out)
        assert "files" in out and "wican" in out

    def test_set_then_get(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        _reset()
        rc = edit_cmd.cmd_set(argparse.Namespace(key="transport.port", value="35000", string=False))
        assert rc == 0
        _reset()
        capsys.readouterr()
        rc = edit_cmd.cmd_get(argparse.Namespace(key="transport.port"))
        assert rc == 0
        assert capsys.readouterr().out.strip() == "35000"

    def test_set_string_flag_skips_coercion(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file

        _reset()
        edit_cmd.cmd_set(argparse.Namespace(key="some_id", value="007", string=True))
        _reset()
        assert config_file.load_config()["some_id"] == "007"

    def test_set_reports_before_after(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        _reset()
        edit_cmd.cmd_set(argparse.Namespace(key="default_wican", value="home", string=False))
        _reset()
        capsys.readouterr()
        rc = edit_cmd.cmd_set(argparse.Namespace(key="default_wican", value="vpn", string=False))
        assert rc == 0
        assert "default_wican: 'home' → 'vpn'" in capsys.readouterr().out

    def test_set_already_set_is_unchanged(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        _reset()
        edit_cmd.cmd_set(argparse.Namespace(key="default_wican", value="home", string=False))
        _reset()
        capsys.readouterr()
        rc = edit_cmd.cmd_set(argparse.Namespace(key="default_wican", value="home", string=False))
        assert rc == 0
        out = capsys.readouterr().out
        assert "already 'home' (unchanged)" in out
        assert "Saved" not in out

    def test_set_invalid_transport_type_errors(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        _reset()
        rc = edit_cmd.cmd_set(argparse.Namespace(key="transport.type", value="bogus", string=False))
        assert rc == 2
        err = capsys.readouterr().err
        assert "slcan-tcp" in err and "wican-ws" in err

    def test_set_invalid_wican_model_errors(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        _reset()
        rc = edit_cmd.cmd_set(argparse.Namespace(key="wican_model", value="deluxe", string=False))
        assert rc == 2
        assert "pro, classic" in capsys.readouterr().err

    def test_set_invalid_grid_region_errors(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        _reset()
        rc = edit_cmd.cmd_set(argparse.Namespace(key="grid_region", value="mars", string=False))
        assert rc == 2
        err = capsys.readouterr().err
        assert "invalid grid_region" in err and "US" in err

    def test_set_valid_grid_region_writes(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file

        _reset()
        # Case-insensitive: lower-case token accepted (enum check upper-cases).
        rc = edit_cmd.cmd_set(argparse.Namespace(key="grid_region", value="us", string=False))
        assert rc == 0
        _reset()
        assert config_file.load_config()["grid_region"] == "us"

    def test_set_unknown_key_warns_but_writes(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file

        _reset()
        rc = edit_cmd.cmd_set(argparse.Namespace(key="defualt_wican", value="home", string=False))
        assert rc == 0
        assert "not a recognized config key" in capsys.readouterr().err
        _reset()
        assert config_file.load_config()["defualt_wican"] == "home"

    def test_get_missing_returns_1(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        _reset()
        rc = edit_cmd.cmd_get(argparse.Namespace(key="nope"))
        assert rc == 1

    def test_unset_missing_returns_1(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        _reset()
        rc = edit_cmd.cmd_unset(argparse.Namespace(key="nope"))
        assert rc == 1

    def test_path_prints_user_config(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        _reset()
        rc = edit_cmd.cmd_path(argparse.Namespace())
        assert rc == 0
        assert str(tmp_path) in capsys.readouterr().out

    def test_example_prints_the_example_file(self, capsys):
        rc = edit_cmd.cmd_example(argparse.Namespace())
        assert rc == 0
        out = capsys.readouterr().out
        assert "canair configuration" in out
        assert "default_profile" in out

    def test_example_missing_file_errors(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(edit_cmd, "CONFIG_EXAMPLE_FILE", tmp_path / "nope.yaml")
        rc = edit_cmd.cmd_example(argparse.Namespace())
        assert rc == 1
        err = capsys.readouterr().err
        assert "not found" in err
        assert "reference/config" in err

    def test_written_config_roundtrips_with_pyyaml(self, tmp_path, monkeypatch):
        # Guard: config readers use PyYAML; ensure ruamel output parses cleanly.
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file

        _reset()
        config_file.set_config_key("transport.type", "slcan-tcp")
        config_file.set_config_key("wican_addresses.home", "10.0.2.86")
        data = yaml.safe_load(config_file.user_config_file().read_text())
        assert data["transport"]["type"] == "slcan-tcp"
        assert data["wican_addresses"]["home"] == "10.0.2.86"


def _ns(**kw):
    kw.setdefault("string", False)
    return argparse.Namespace(**kw)


class TestDevicesAndFallbackConfig:
    def test_wican_devices_from_devices_block(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import devices as config_devices
        from canair.config import file as config_file

        _reset()
        config_file.set_config_key("devices.home.host", "10.0.0.9")
        config_file.set_config_key("devices.home.transport", "wican-ws")
        config_file.set_config_key("devices.home.port", 3333)
        _reset()
        devices, _ = config_devices.wican_devices()
        assert devices["home"].host == "10.0.0.9"
        assert devices["home"].transport == "wican-ws"
        assert devices["home"].port == 3333

    def test_devices_supersede_wican_addresses(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import devices as config_devices
        from canair.config import file as config_file

        _reset()
        config_file.set_config_key("wican_addresses.legacy", "1.1.1.1")
        config_file.set_config_key("devices.home.host", "10.0.0.9")
        _reset()
        devices, _ = config_devices.wican_devices()
        assert set(devices) == {"home"}  # wican_addresses ignored when devices present

    def test_wican_addresses_used_when_no_devices(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import devices as config_devices
        from canair.config import file as config_file

        _reset()
        config_file.set_config_key("wican_addresses.home", "10.0.0.9")
        _reset()
        devices, _ = config_devices.wican_devices()
        assert devices["home"].host == "10.0.0.9" and devices["home"].transport is None

    def test_wican_settings_backcompat_shim(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import devices as config_devices
        from canair.config import file as config_file

        _reset()
        config_file.set_config_key("devices.home.host", "10.0.0.9")
        config_file.set_config_key("devices.home.transport", "wican-ws")
        _reset()
        addresses, _ = config_devices.wican_settings()
        assert addresses == {"home": "10.0.0.9"}  # flattened to alias->host

    def test_fallback_defaults(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import devices as config_devices

        _reset()
        enabled, timeout, order = config_devices.fallback_settings()
        assert enabled is True and timeout == config_devices._DEFAULT_CONNECT_TIMEOUT
        assert order is None

    def test_fallback_settings_read(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import devices as config_devices
        from canair.config import file as config_file

        _reset()
        config_file.set_config_key("transport.fallback", False)
        config_file.set_config_key("transport.connect_timeout", 1.5)
        _reset()
        enabled, timeout, _ = config_devices.fallback_settings()
        assert enabled is False and timeout == 1.5

    def test_bad_connect_timeout_falls_back_to_default(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import devices as config_devices
        from canair.config import file as config_file

        _reset()
        config_file.set_config_key("transport.connect_timeout", -3)
        _reset()
        _, timeout, _ = config_devices.fallback_settings()
        assert timeout == config_devices._DEFAULT_CONNECT_TIMEOUT

    def test_ws_ping_interval_default(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import transport as config_transport

        _reset()
        assert config_transport.ws_ping_interval() == 20.0

    def test_ws_ping_interval_read(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file
        from canair.config import transport as config_transport

        _reset()
        config_file.set_config_key("transport.ws_ping_interval", 5.0)
        _reset()
        assert config_transport.ws_ping_interval() == 5.0

    def test_ws_ping_interval_zero_disables(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file
        from canair.config import transport as config_transport

        _reset()
        config_file.set_config_key("transport.ws_ping_interval", 0)
        _reset()
        assert config_transport.ws_ping_interval() is None

    def test_bad_ws_ping_interval_falls_back_to_default(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file
        from canair.config import transport as config_transport

        _reset()
        config_file.set_config_key("transport.ws_ping_interval", -1)
        _reset()
        assert config_transport.ws_ping_interval() == 20.0

    def test_new_session_after_default_zero_and_bad(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file
        from canair.config import transport as config_transport

        _reset()
        assert config_transport.new_session_after() == 300.0
        config_file.set_config_key("transport.new_session_after", 90)
        _reset()
        assert config_transport.new_session_after() == 90.0
        config_file.set_config_key("transport.new_session_after", 0)
        _reset()
        assert config_transport.new_session_after() is None
        config_file.set_config_key("transport.new_session_after", -5)
        _reset()
        assert config_transport.new_session_after() == 300.0

    def test_stale_cycles_default(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import transport as config_transport

        _reset()
        assert config_transport.stale_cycles_before_reconnect() == 3

    def test_stale_cycles_read_and_zero_disables(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file
        from canair.config import transport as config_transport

        _reset()
        config_file.set_config_key("transport.stale_cycles_before_reconnect", 8)
        _reset()
        assert config_transport.stale_cycles_before_reconnect() == 8
        config_file.set_config_key("transport.stale_cycles_before_reconnect", 0)
        _reset()
        assert config_transport.stale_cycles_before_reconnect() == 0

    def test_bad_stale_cycles_falls_back_to_default(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file
        from canair.config import transport as config_transport

        _reset()
        config_file.set_config_key("transport.stale_cycles_before_reconnect", -2)
        _reset()
        assert config_transport.stale_cycles_before_reconnect() == 3

    def test_expected_responses_defaults_on(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import transport as config_transport

        _reset()
        assert config_transport.expected_responses() is True

    def test_expected_responses_can_be_disabled(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file
        from canair.config import transport as config_transport

        _reset()
        config_file.set_config_key("transport.expected_responses", False)
        _reset()
        assert config_transport.expected_responses() is False

    def test_null_expected_responses_falls_back_to_default(self, tmp_path, monkeypatch):
        """An explicitly blank key means "unset", not "off".

        YAML turns a bare ``expected_responses:`` into None, which would otherwise
        silently disable the optimization for anyone who uncommented the line in
        ``config.example.yaml`` without filling in a value.
        """
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file
        from canair.config import transport as config_transport

        _reset()
        config_file.set_config_key("transport.expected_responses", None)
        _reset()
        assert config_transport.expected_responses() is True


class TestConfigCommandDevices:
    def test_set_device_transport_valid(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file

        _reset()
        rc = edit_cmd.cmd_set(_ns(key="devices.home.transport", value="wican-ws"))
        assert rc == 0
        _reset()
        assert config_file.load_config()["devices"]["home"]["transport"] == "wican-ws"

    def test_set_device_transport_invalid(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        _reset()
        rc = edit_cmd.cmd_set(_ns(key="devices.home.transport", value="bogus"))
        assert rc == 2
        err = capsys.readouterr().err
        assert "devices.home.transport" in err and "slcan-tcp" in err

    def test_fallback_order_comma_split(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file

        _reset()
        rc = edit_cmd.cmd_set(_ns(key="transport.fallback_order", value="home, vpn ,ap"))
        assert rc == 0
        _reset()
        assert config_file.load_config()["transport"]["fallback_order"] == ["home", "vpn", "ap"]

    def test_wican_addresses_deprecation_warning(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        _reset()
        rc = edit_cmd.cmd_set(_ns(key="wican_addresses.home", value="10.0.0.9"))
        assert rc == 0
        err = capsys.readouterr().err
        assert "deprecated" in err and "devices.home.host" in err

    def test_wican_addresses_ignored_warning_when_devices_present(
        self, tmp_path, monkeypatch, capsys
    ):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file

        _reset()
        config_file.set_config_key("devices.home.host", "10.0.0.9")
        _reset()
        capsys.readouterr()
        edit_cmd.cmd_set(_ns(key="wican_addresses.legacy", value="1.1.1.1"))
        assert "ignored at runtime" in capsys.readouterr().err

    def test_show_json_has_devices_and_fallback(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        from canair.config import file as config_file

        _reset()
        config_file.set_config_key("devices.home.host", "10.0.0.9")
        config_file.set_config_key("devices.home.transport", "wican-ws")
        _reset()
        rc = show_cmd.cmd_show(argparse.Namespace(json=True))
        assert rc == 0
        import json

        out = json.loads(capsys.readouterr().out)
        assert out["devices"]["home"]["host"] == "10.0.0.9"
        assert out["devices"]["home"]["transport"] == "wican-ws"
        assert out["fallback"]["enabled"] is True
        # back-compat: wican.addresses stays {alias: host}
        assert out["wican"]["addresses"]["home"] == "10.0.0.9"


class TestDefaultsAreSizedForAMobileLink:
    """These defaults exist to make a phone-hotspot session survivable.

    Exact values are a judgement call and may be retuned, but the *direction* is
    not: each was originally a LAN number that failed on a cellular link, so a
    change back below these floors would reintroduce a known failure.
    """

    def test_the_liveness_probe_outlasts_a_radio_wakeup(self):
        from canair.config import devices as config_devices

        # A cellular radio's idle-to-connected transition can take a second or two
        # before the SYN leaves; probing for less declares a live device dead.
        assert config_devices._DEFAULT_CONNECT_TIMEOUT >= 4.0

    def test_the_reconnect_window_outlasts_a_cell_handover(self):
        from canair.config import transport as config_transport

        # A hotspot changing cells, or a VPN re-key, is routinely out for tens of
        # seconds. Giving up sooner loses the rest of a drive's recording.
        assert config_transport._DEFAULT_RECONNECT_MAX_WAIT >= 30.0

    def test_the_ws_ping_outlasts_a_cellular_round_trip(self):
        from canair.config import transport as config_transport

        # The ping has to detect a half-open link without severing a slow-but-live
        # one, so its timeout must comfortably exceed a cellular+VPN round trip.
        assert config_transport._DEFAULT_WS_PING_INTERVAL >= 10.0


class _Stdin:
    """A stand-in for ``sys.stdin`` that reports a terminal and answers one line."""

    def __init__(self, answer: str, tty: bool = True):
        self._answer = answer
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty

    def readline(self) -> str:
        return self._answer


def _set_allow_unsafe(value: str = "true", **kw) -> int:
    return edit_cmd.cmd_set(
        argparse.Namespace(key="safety.allow_unsafe", value=value, string=False, **kw)
    )


class TestSetAllowUnsafe:
    """Enabling ``--unsafe`` takes typed consent at a terminal, and no flag skips it."""

    def _setup(self, tmp_path, monkeypatch, stdin):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        monkeypatch.setattr("sys.stdin", stdin)
        _reset()

    def test_typing_yes_enables_it(self, tmp_path, monkeypatch, capsys):
        from canair.config.file import unsafe_allowed

        self._setup(tmp_path, monkeypatch, _Stdin("YES\n"))
        assert _set_allow_unsafe() == 0
        assert unsafe_allowed() is True
        assert "Type YES" in capsys.readouterr().err

    @pytest.mark.parametrize("answer", ["yes\n", "y\n", "\n", ""])
    def test_anything_else_declines(self, tmp_path, monkeypatch, answer):
        from canair.config.file import unsafe_allowed

        self._setup(tmp_path, monkeypatch, _Stdin(answer))
        assert _set_allow_unsafe() == 1
        assert unsafe_allowed() is False

    def test_no_terminal_is_refused_and_names_no_flag(self, tmp_path, monkeypatch, capsys):
        from canair.config.file import unsafe_allowed

        self._setup(tmp_path, monkeypatch, _Stdin("YES\n", tty=False))
        assert _set_allow_unsafe() == 2
        assert unsafe_allowed() is False
        err = capsys.readouterr().err
        assert "interactive terminal" in err
        assert "--yes" not in err

    def test_a_yes_attribute_does_not_skip_the_prompt(self, tmp_path, monkeypatch):
        from canair.config.file import unsafe_allowed

        self._setup(tmp_path, monkeypatch, _Stdin("", tty=False))
        assert _set_allow_unsafe(yes=True) == 2
        assert unsafe_allowed() is False

    def test_turning_it_off_needs_no_prompt(self, tmp_path, monkeypatch):
        self._setup(tmp_path, monkeypatch, _Stdin("", tty=False))
        assert _set_allow_unsafe("false") == 0
        _reset()
        assert edit_cmd.get_config_key("safety.allow_unsafe") is False

    def test_a_non_boolean_is_rejected(self, tmp_path, monkeypatch, capsys):
        self._setup(tmp_path, monkeypatch, _Stdin("YES\n"))
        assert _set_allow_unsafe("yes") == 2
        assert "valid: true, false" in capsys.readouterr().err

    def test_a_legacy_repo_value_does_not_make_it_unchanged(self, tmp_path, monkeypatch):
        """The legacy file shows the key as true, but only the user file enables it."""
        from canair.config import file as config_file
        from canair.config.file import unsafe_allowed

        legacy = tmp_path / "repo-config.yaml"
        legacy.write_text("safety:\n  allow_unsafe: true\n")
        monkeypatch.setattr(config_file, "CONFIG_FILE", legacy)
        self._setup(tmp_path, monkeypatch, _Stdin("YES\n"))
        assert _set_allow_unsafe() == 0
        assert unsafe_allowed() is True


def _set_allow_reset(value: str = "true") -> int:
    return edit_cmd.cmd_set(argparse.Namespace(key="safety.allow_reset", value=value, string=False))


class TestSetAllowReset:
    """``safety.allow_reset`` is a safety gate like ``allow_unsafe``: typed consent, no flag."""

    def _setup(self, tmp_path, monkeypatch, stdin):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        monkeypatch.setattr("sys.stdin", stdin)
        _reset()

    def test_typing_yes_enables_it(self, tmp_path, monkeypatch, capsys):
        from canair.config.file import reset_allowed, unsafe_allowed

        self._setup(tmp_path, monkeypatch, _Stdin("YES\n"))
        assert _set_allow_reset() == 0
        assert reset_allowed() is True
        assert unsafe_allowed() is False
        assert "lets `canair reset` restart an ECU" in capsys.readouterr().err

    def test_a_decline_leaves_it_off(self, tmp_path, monkeypatch):
        from canair.config.file import reset_allowed

        self._setup(tmp_path, monkeypatch, _Stdin("yes\n"))
        assert _set_allow_reset() == 1
        assert reset_allowed() is False

    def test_no_terminal_is_refused(self, tmp_path, monkeypatch, capsys):
        from canair.config.file import reset_allowed

        self._setup(tmp_path, monkeypatch, _Stdin("YES\n", tty=False))
        assert _set_allow_reset() == 2
        assert reset_allowed() is False
        assert "safety.allow_reset can only be enabled at an interactive terminal" in (
            capsys.readouterr().err
        )

    def test_a_non_boolean_is_rejected(self, tmp_path, monkeypatch, capsys):
        self._setup(tmp_path, monkeypatch, _Stdin("YES\n"))
        assert _set_allow_reset("on") == 2
        assert "valid: true, false" in capsys.readouterr().err


def _set_allow_frames(value: str = "true") -> int:
    return edit_cmd.cmd_set(
        argparse.Namespace(key="safety.allow_frame_injection", value=value, string=False)
    )


class TestSetAllowFrameInjection:
    """``safety.allow_frame_injection`` is a safety gate: typed consent, no flag."""

    def _setup(self, tmp_path, monkeypatch, stdin):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        monkeypatch.setattr("sys.stdin", stdin)
        _reset()

    def test_typing_yes_enables_it(self, tmp_path, monkeypatch, capsys):
        from canair.config.file import frame_injection_allowed

        self._setup(tmp_path, monkeypatch, _Stdin("YES\n"))
        assert _set_allow_frames() == 0
        assert frame_injection_allowed() is True
        assert "broadcast CAN frame" in capsys.readouterr().err

    def test_a_decline_leaves_it_off(self, tmp_path, monkeypatch):
        from canair.config.file import frame_injection_allowed

        self._setup(tmp_path, monkeypatch, _Stdin("yes\n"))
        assert _set_allow_frames() == 1
        assert frame_injection_allowed() is False

    def test_no_terminal_is_refused(self, tmp_path, monkeypatch, capsys):
        from canair.config.file import frame_injection_allowed

        self._setup(tmp_path, monkeypatch, _Stdin("YES\n", tty=False))
        assert _set_allow_frames() == 2
        assert frame_injection_allowed() is False
        assert "safety.allow_frame_injection can only be enabled at an interactive terminal" in (
            capsys.readouterr().err
        )

    def test_only_a_yaml_true_enables_it(self, tmp_path, monkeypatch):
        """A quoted string in the user file does not count (parity with the other gates)."""
        from canair.config.file import frame_injection_allowed, user_config_file

        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        _reset()
        user_config_file().parent.mkdir(parents=True, exist_ok=True)
        user_config_file().write_text('safety:\n  allow_frame_injection: "true"\n')
        assert frame_injection_allowed() is False
