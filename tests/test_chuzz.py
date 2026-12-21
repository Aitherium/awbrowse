"""Unit tests for awbrowse.chuzz binary discovery, control transport, and CLI."""
from __future__ import annotations

import json
import os
import socket
from pathlib import Path

import pytest
from awbrowse.chuzz import (
    CHUZZ_BIN_ENV,
    CHUZZ_CONTROL_DIR_ENV,
    CHUZZ_CONTROL_ENV,
    CHUZZ_DESCRIPTOR_ENV,
    CHUZZ_JS_ENGINE_ENV,
    build_chuzz_cargo_args,
    build_chuzz_launch_spec,
    discover_chuzz_binary,
    parse_control_address,
    probe_control_endpoint,
    resolve_control_endpoint,
)
from awbrowse.cli import main as awbrowse_main
from awbrowse.client import BrowseError


def test_windows_chuzz_exe_discovery_via_localappdata(tmp_path: Path):
    exe = tmp_path / "LocalAppData" / "Chuzz" / "chuzz.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")

    found = discover_chuzz_binary(
        env={"LOCALAPPDATA": str(tmp_path / "LocalAppData")},
        platform="win32",
        which=lambda _: None,
        home=tmp_path,
    )
    assert found == exe


def test_linux_chuzz_discovery_via_local_bin(tmp_path: Path):
    binary = tmp_path / ".local" / "bin" / "chuzz"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\n", encoding="utf-8")

    found = discover_chuzz_binary(
        env={},
        platform="linux",
        which=lambda _: None,
        home=tmp_path,
    )
    assert found == binary


def test_parse_control_address_windows_tcp_vs_unix():
    ep = parse_control_address("tcp://127.0.0.1:41234", platform="win32")
    assert ep.transport == "tcp"
    assert ep.host == "127.0.0.1"
    assert ep.port == 41234

    with pytest.raises(BrowseError, match="loopback"):
        parse_control_address("tcp://10.0.0.5:41234", platform="win32")

    with pytest.raises(BrowseError, match="unsupported control address"):
        parse_control_address("unix:///tmp/chuzz-1.sock", platform="win32")


def test_parse_control_address_linux_unix_socket():
    ep = parse_control_address("unix:///tmp/chuzz-99.sock", platform="linux")
    assert ep.transport == "unix"
    assert ep.socket_path == "/tmp/chuzz-99.sock"
    assert ep.host is None
    assert ep.port is None


def test_resolve_newest_descriptor_and_probe_tcp(tmp_path: Path):
    old_desc = tmp_path / "chuzz-100.json"
    new_desc = tmp_path / "chuzz-200.json"
    old_desc.write_text(
        json.dumps({"protocolVersion": 2, "pid": 100, "address": "tcp://127.0.0.1:19991", "renderer": "blitz"}),
        encoding="utf-8",
    )
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        new_desc.write_text(
            json.dumps({"protocolVersion": 2, "pid": 200, "address": f"tcp://127.0.0.1:{port}", "renderer": "blitz"}),
            encoding="utf-8",
        )
        os.utime(old_desc, (1_700_000_000, 1_700_000_000))
        os.utime(new_desc, (1_700_000_100, 1_700_000_100))

        ep = resolve_control_endpoint(
            env={CHUZZ_CONTROL_DIR_ENV: str(tmp_path)},
            platform="win32",
            which=lambda _: None,
            home=tmp_path,
        )
        assert ep is not None
        assert ep.pid == 200
        assert ep.transport == "tcp"
        assert ep.port == port
        assert ep.js_engine == "boa"

        ok, detail = probe_control_endpoint(ep, timeout=1.0)
        assert ok is True, detail


def test_public_boa_cargo_args_and_launch_spec(tmp_path: Path):
    args = build_chuzz_cargo_args()
    assert args == ["cargo", "build", "-p", "chuzz", "--features", "boa,debug-control"]
    assert "ekojit" not in " ".join(args)

    exe = tmp_path / "chuzz.exe"
    exe.write_bytes(b"MZ")
    spec = build_chuzz_launch_spec(
        "https://example.com",
        env={CHUZZ_BIN_ENV: str(exe), "TEMP": str(tmp_path)},
        platform="win32",
    )
    assert spec.binary == exe
    assert spec.js_engine == "boa"
    assert spec.env[CHUZZ_CONTROL_ENV] == "1"
    assert spec.env[CHUZZ_JS_ENGINE_ENV] == "boa"
    assert spec.env[CHUZZ_CONTROL_DIR_ENV] == str(tmp_path)
    assert spec.argv == (str(exe), "https://example.com")


def test_cli_chuzz_subcommand_json(tmp_path: Path, monkeypatch, capsys):
    desc = tmp_path / "chuzz-321.json"
    desc.write_text(
        json.dumps({"protocolVersion": 2, "pid": 321, "address": "tcp://127.0.0.1:45555", "renderer": "blitz"}),
        encoding="utf-8",
    )
    monkeypatch.setenv(CHUZZ_DESCRIPTOR_ENV, str(desc))
    monkeypatch.delenv(CHUZZ_BIN_ENV, raising=False)
    rc = awbrowse_main(["chuzz", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["js_engine"] == "boa"
    assert out["endpoint"]["transport"] == "tcp"
    assert out["endpoint"]["port"] == 45555
