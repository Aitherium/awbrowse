"""Discovery and control-transport wiring for the Chuzz (Blitz) browser engine.

Chuzz (``pathscale/chuzz``) is a native Rust/Blitz browser whose local control
channel (``crates/chuzz-control``) speaks length-delimited JSON-RPC over:

* Unix domain sockets (``unix://<path>``) on Linux/macOS, with a sibling
  ``chuzz-<pid>.json`` descriptor file in ``$CHUZZ_CONTROL_DIR`` (or the temp
  directory); and
* Loopback TCP (``tcp://127.0.0.1:<port>`` / ``tcp://[::1]:<port>``) on
  Windows (``x86_64-pc-windows-msvc``, ``pathscale/chuzz#58``), refusing any
  non-loopback address fail-closed.

Public builds use the opt-in ``boa`` JS engine feature (``--features boa``,
``ps-boa-engine``) so unauthenticated builds never require private engine
crates.

Stdlib only, matching ``awbrowse.obscura``: importable on any host without
extra runtime dependencies.
"""
from __future__ import annotations

import ipaddress
import json
import os
import shutil
import socket
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Optional
from urllib.parse import urlparse

from awbrowse.client import BrowseError

__all__ = [
    "CHUZZ_BIN_ENV",
    "CHUZZ_CONTROL_DIR_ENV",
    "CHUZZ_CONTROL_ENV",
    "CHUZZ_DESCRIPTOR_ENV",
    "CHUZZ_JS_ENGINE_ENV",
    "DEFAULT_CHUZZ_JS_ENGINE",
    "VALID_CHUZZ_JS_ENGINES",
    "ChuzzControlEndpoint",
    "ChuzzLaunchSpec",
    "build_chuzz_cargo_args",
    "build_chuzz_launch_env",
    "build_chuzz_launch_spec",
    "control_runtime_dir",
    "discover_chuzz_binary",
    "discover_control_descriptor",
    "normalize_js_engine",
    "parse_control_address",
    "probe_control_endpoint",
    "resolve_control_endpoint",
]

#: Explicit binary override (file path or command name on PATH).
CHUZZ_BIN_ENV = "CHUZZ_BIN"

#: Enables the local control server when starting chuzz.
CHUZZ_CONTROL_ENV = "CHUZZ_CONTROL"

#: Directory where ``chuzz-<pid>.json`` control descriptors are written.
CHUZZ_CONTROL_DIR_ENV = "CHUZZ_CONTROL_DIR"

#: Explicit control descriptor path (also read by ``chuzz-control`` client).
CHUZZ_DESCRIPTOR_ENV = "TAURI_BLITZ_CONTROL_DESCRIPTOR"

#: JS engine selector: ``boa`` (public default), ``ekojit``, or ``auto``.
CHUZZ_JS_ENGINE_ENV = "CHUZZ_JS_ENGINE"
DEFAULT_CHUZZ_JS_ENGINE = "boa"
VALID_CHUZZ_JS_ENGINES = ("boa", "ekojit", "auto")


@dataclass(frozen=True)
class ChuzzControlEndpoint:
    """Resolved local control endpoint for a running Chuzz instance."""

    transport: str  # "tcp" | "unix"
    address: str
    host: Optional[str] = None
    port: Optional[int] = None
    socket_path: Optional[str] = None
    pid: Optional[int] = None
    protocol_version: int = 2
    renderer: str = "blitz"
    js_engine: str = DEFAULT_CHUZZ_JS_ENGINE
    descriptor_path: Optional[str] = None
    binary_path: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "transport": self.transport,
            "address": self.address,
            "host": self.host,
            "port": self.port,
            "socket_path": self.socket_path,
            "pid": self.pid,
            "protocol_version": self.protocol_version,
            "renderer": self.renderer,
            "js_engine": self.js_engine,
            "descriptor_path": self.descriptor_path,
            "binary_path": self.binary_path,
        }


@dataclass(frozen=True)
class ChuzzLaunchSpec:
    """Launch specification for starting a local Chuzz browser process."""

    binary: Path
    argv: tuple[str, ...]
    env: dict[str, str]
    js_engine: str
    control_dir: Path
    platform: str


def _is_windows(platform: Optional[str] = None) -> bool:
    plat = (platform or sys.platform).lower()
    return plat.startswith("win")


def normalize_js_engine(
    engine: Optional[str] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
) -> str:
    """Resolve and validate the Chuzz JS engine (defaults to public ``boa``)."""
    source = os.environ if env is None else env
    raw = (engine if engine is not None else source.get(CHUZZ_JS_ENGINE_ENV, "")).strip().lower()
    if not raw:
        return DEFAULT_CHUZZ_JS_ENGINE
    if raw not in VALID_CHUZZ_JS_ENGINES:
        raise ValueError(
            f"chuzz js_engine must be one of {VALID_CHUZZ_JS_ENGINES}, got {raw!r}"
        )
    return raw


def build_chuzz_cargo_args(
    *,
    js_engine: Optional[str] = None,
    debug_control: bool = True,
    release: bool = False,
    env: Optional[Mapping[str, str]] = None,
) -> list[str]:
    """Build cargo feature flags for building Chuzz.

    Public builds default to ``boa`` (``--features boa``) so no private crates
    are pulled into the dependency graph.
    """
    selected = normalize_js_engine(js_engine, env=env)
    features: list[str] = []
    if selected == "boa":
        features.append("boa")
    elif selected == "ekojit":
        features.append("ekojit")
    if debug_control:
        features.append("debug-control")

    args = ["cargo", "build", "-p", "chuzz"]
    if release:
        args.append("--release")
    if features:
        args.extend(["--features", ",".join(features)])
    return args


def _candidate_binary_paths(
    *,
    windows: bool,
    env: Mapping[str, str],
    home: Path,
) -> list[Path]:
    if windows:
        candidates: list[Path] = []
        local_app = (env.get("LOCALAPPDATA") or "").strip()
        if local_app:
            base = Path(local_app)
            candidates.extend([
                base / "Chuzz" / "chuzz.exe",
                base / "Programs" / "chuzz" / "chuzz.exe",
                base / "AitherOS" / "chuzz.exe",
            ])
        user_profile = (env.get("USERPROFILE") or "").strip()
        profile_root = Path(user_profile) if user_profile else home
        candidates.extend([
            profile_root / ".aither" / "bin" / "chuzz.exe",
            profile_root / ".cargo" / "bin" / "chuzz.exe",
        ])
        return candidates

    return [
        home / ".aither" / "bin" / "chuzz",
        home / ".local" / "bin" / "chuzz",
        home / ".cargo" / "bin" / "chuzz",
    ]


def discover_chuzz_binary(
    *,
    env: Optional[Mapping[str, str]] = None,
    platform: Optional[str] = None,
    which: Optional[Callable[[str], Optional[str]]] = None,
    home: Optional[Path] = None,
) -> Optional[Path]:
    """Locate the local ``chuzz`` / ``chuzz.exe`` binary, or return None.

    Order:
      1. Explicit ``CHUZZ_BIN`` (existing file path, else resolved via ``which``).
      2. ``PATH`` lookup (``chuzz.exe`` then ``chuzz`` on Windows; ``chuzz`` on Unix).
      3. Standard per-user install locations (``%LOCALAPPDATA%\\Chuzz\\chuzz.exe``,
         ``~/.aither/bin/``, ``~/.local/bin/``, ``~/.cargo/bin/``).
    """
    env_map = os.environ if env is None else env
    windows = _is_windows(platform)
    which_fn = shutil.which if which is None else which
    home_dir = Path(home) if home is not None else Path.home()

    explicit = (env_map.get(CHUZZ_BIN_ENV) or "").strip()
    if explicit:
        explicit_path = Path(explicit).expanduser()
        if explicit_path.is_file():
            return explicit_path
        found = which_fn(explicit)
        if found:
            return Path(found)
        return None

    names = ("chuzz.exe", "chuzz") if windows else ("chuzz",)
    for name in names:
        hit = which_fn(name)
        if hit:
            return Path(hit)

    for candidate in _candidate_binary_paths(windows=windows, env=env_map, home=home_dir):
        if candidate.is_file():
            return candidate
    return None


def control_runtime_dir(
    *,
    env: Optional[Mapping[str, str]] = None,
    platform: Optional[str] = None,
) -> Path:
    """Return the runtime directory where Chuzz writes ``chuzz-<pid>.json``."""
    env_map = os.environ if env is None else env
    explicit_dir = (env_map.get(CHUZZ_CONTROL_DIR_ENV) or "").strip()
    if explicit_dir:
        return Path(explicit_dir).expanduser()
    explicit_desc = (env_map.get(CHUZZ_DESCRIPTOR_ENV) or "").strip()
    if explicit_desc:
        desc_path = Path(explicit_desc).expanduser()
        if desc_path.parent != Path(""):
            return desc_path.parent
    if _is_windows(platform):
        win_tmp = (env_map.get("TEMP") or env_map.get("TMP") or "").strip()
        if win_tmp:
            return Path(win_tmp)
    return Path(tempfile.gettempdir())


def build_chuzz_launch_env(
    base_env: Optional[Mapping[str, str]] = None,
    *,
    control_dir: Optional[Path] = None,
    js_engine: Optional[str] = None,
    enable_control: bool = True,
    platform: Optional[str] = None,
) -> dict[str, str]:
    """Prepare environment variables for launching Chuzz with local control."""
    merged = dict(os.environ if base_env is None else base_env)
    resolved_engine = normalize_js_engine(js_engine, env=merged)
    merged[CHUZZ_JS_ENGINE_ENV] = resolved_engine
    if enable_control:
        merged[CHUZZ_CONTROL_ENV] = "1"
        cdir = control_dir or control_runtime_dir(env=merged, platform=platform)
        merged[CHUZZ_CONTROL_DIR_ENV] = str(cdir)
    return merged


def build_chuzz_launch_spec(
    url: Optional[str] = None,
    *,
    binary: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
    platform: Optional[str] = None,
    which: Optional[Callable[[str], Optional[str]]] = None,
    home: Optional[Path] = None,
    control_dir: Optional[Path] = None,
    js_engine: Optional[str] = None,
    extra_args: tuple[str, ...] = (),
) -> ChuzzLaunchSpec:
    """Build a complete launch specification for a local Chuzz browser."""
    plat = platform or sys.platform
    env_map = os.environ if env is None else env
    resolved_bin = binary or discover_chuzz_binary(
        env=env_map, platform=plat, which=which, home=home
    )
    if resolved_bin is None:
        exe_name = "chuzz.exe" if _is_windows(plat) else "chuzz"
        raise BrowseError(
            f"chuzz binary ({exe_name}) not found; install it or set {CHUZZ_BIN_ENV}"
        )
    resolved_engine = normalize_js_engine(js_engine, env=env_map)
    resolved_dir = control_dir or control_runtime_dir(env=env_map, platform=plat)
    launch_env = build_chuzz_launch_env(
        env_map,
        control_dir=resolved_dir,
        js_engine=resolved_engine,
        enable_control=True,
        platform=plat,
    )
    argv: list[str] = [str(resolved_bin), *extra_args]
    if url:
        argv.append(url)
    return ChuzzLaunchSpec(
        binary=resolved_bin,
        argv=tuple(argv),
        env=launch_env,
        js_engine=resolved_engine,
        control_dir=resolved_dir,
        platform=plat,
    )


def parse_control_address(
    address: str,
    *,
    platform: Optional[str] = None,
    pid: Optional[int] = None,
    protocol_version: int = 2,
    renderer: str = "blitz",
    js_engine: str = DEFAULT_CHUZZ_JS_ENGINE,
    descriptor_path: Optional[str] = None,
    binary_path: Optional[str] = None,
) -> ChuzzControlEndpoint:
    """Parse and validate a ``chuzz-control`` address string.

    Matches ``crates/chuzz-control/src/client.rs``:
      * ``tcp://<loopback-ip>:<port>`` is accepted on every platform and MUST
        resolve to a loopback IP (non-loopback hosts are refused fail-closed).
      * ``unix://<path>`` (or a bare Unix path) is accepted on Unix platforms
        and refused on Windows.
    """
    raw = (address or "").strip()
    if not raw:
        raise BrowseError("chuzz control address is empty")

    if raw.startswith("tcp://"):
        parsed = urlparse(raw)
        host = parsed.hostname
        try:
            port = parsed.port
        except ValueError as exc:
            raise BrowseError(f"invalid tcp control port in {raw!r}: {exc}") from exc
        if not host or port is None or not (1 <= port <= 65535):
            raise BrowseError(f"invalid tcp control address: {raw!r}")
        try:
            ip_obj = ipaddress.ip_address(host)
        except ValueError as exc:
            raise BrowseError(
                f"control address must be a loopback IP literal, got {raw!r}"
            ) from exc
        if not ip_obj.is_loopback:
            raise BrowseError(f"control address must be loopback, got {raw!r}")
        return ChuzzControlEndpoint(
            transport="tcp",
            address=raw,
            host=host,
            port=port,
            socket_path=None,
            pid=pid,
            protocol_version=protocol_version,
            renderer=renderer,
            js_engine=js_engine,
            descriptor_path=descriptor_path,
            binary_path=binary_path,
        )

    if _is_windows(platform):
        raise BrowseError(f"unsupported control address on this platform: {raw}")

    if raw.startswith("unix://"):
        sock_path = raw[len("unix://"):]
    elif "://" in raw:
        raise BrowseError(f"unsupported control address scheme: {raw}")
    else:
        sock_path = raw

    if not sock_path:
        raise BrowseError(f"empty unix socket control address: {raw!r}")

    normalized_addr = raw if raw.startswith("unix://") else f"unix://{sock_path}"
    return ChuzzControlEndpoint(
        transport="unix",
        address=normalized_addr,
        host=None,
        port=None,
        socket_path=sock_path,
        pid=pid,
        protocol_version=protocol_version,
        renderer=renderer,
        js_engine=js_engine,
        descriptor_path=descriptor_path,
        binary_path=binary_path,
    )


def discover_control_descriptor(
    *,
    control_dir: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
    platform: Optional[str] = None,
) -> Optional[Path]:
    """Find the newest Chuzz control descriptor JSON file, or return None.

    Checks ``TAURI_BLITZ_CONTROL_DESCRIPTOR`` first, then newest-mtime
    ``chuzz-*.json`` in ``control_dir`` / ``CHUZZ_CONTROL_DIR`` / temp dir,
    and finally ``<temp>/tauri-blitz-agent/*.json``.
    """
    env_map = os.environ if env is None else env
    if control_dir is None:
        explicit = (env_map.get(CHUZZ_DESCRIPTOR_ENV) or "").strip()
        if explicit:
            explicit_path = Path(explicit).expanduser()
            return explicit_path if explicit_path.is_file() else None

    search_dirs: list[tuple[Path, str]] = []
    primary = Path(control_dir) if control_dir is not None else control_runtime_dir(
        env=env_map, platform=platform
    )
    search_dirs.append((primary, "chuzz-*.json"))
    if control_dir is None:
        agent_dir = primary / "tauri-blitz-agent"
        if agent_dir != primary:
            search_dirs.append((agent_dir, "*.json"))

    newest: Optional[tuple[float, Path]] = None
    for directory, pattern in search_dirs:
        if not directory.is_dir():
            continue
        for candidate in directory.glob(pattern):
            if not candidate.is_file() or candidate.is_symlink():
                continue
            try:
                mtime = candidate.stat().st_mtime
            except OSError:
                continue
            if newest is None or mtime > newest[0]:
                newest = (mtime, candidate)
    return newest[1] if newest is not None else None


def resolve_control_endpoint(
    *,
    descriptor_path: Optional[Path] = None,
    control_dir: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
    platform: Optional[str] = None,
    which: Optional[Callable[[str], Optional[str]]] = None,
    home: Optional[Path] = None,
) -> Optional[ChuzzControlEndpoint]:
    """Read and validate the active Chuzz control descriptor into an endpoint."""
    env_map = os.environ if env is None else env
    desc_path = (
        Path(descriptor_path)
        if descriptor_path is not None
        else discover_control_descriptor(
            control_dir=control_dir, env=env_map, platform=platform
        )
    )
    if desc_path is None:
        return None
    try:
        raw_bytes = desc_path.read_bytes()
    except OSError as exc:
        raise BrowseError(f"cannot read chuzz descriptor {desc_path}: {exc}") from exc
    if len(raw_bytes) > 65_536:
        raise BrowseError(f"chuzz descriptor too large: {desc_path}")
    try:
        doc = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BrowseError(f"invalid chuzz descriptor JSON in {desc_path}: {exc}") from exc
    if not isinstance(doc, dict):
        raise BrowseError(f"chuzz descriptor must be a JSON object: {desc_path}")

    address = doc.get("address")
    if not isinstance(address, str) or not address.strip():
        raise BrowseError(f"chuzz descriptor missing address: {desc_path}")

    proto = doc.get("protocolVersion", doc.get("protocol_version", 2))
    pid = doc.get("pid")
    renderer = str(doc.get("renderer") or "blitz")
    js_engine = normalize_js_engine(None, env=env_map)
    binary = discover_chuzz_binary(
        env=env_map, platform=platform, which=which, home=home
    )
    return parse_control_address(
        address,
        platform=platform,
        pid=int(pid) if isinstance(pid, int) else None,
        protocol_version=int(proto) if isinstance(proto, int) else 2,
        renderer=renderer,
        js_engine=js_engine,
        descriptor_path=str(desc_path),
        binary_path=str(binary) if binary is not None else None,
    )


def probe_control_endpoint(
    endpoint: ChuzzControlEndpoint,
    *,
    timeout: float = 1.0,
) -> tuple[bool, str]:
    """Test whether *endpoint* accepts a connection right now. Never raises."""
    if endpoint.transport == "tcp":
        if not endpoint.host or not endpoint.port:
            return False, "tcp endpoint missing host or port"
        try:
            with socket.create_connection((endpoint.host, endpoint.port), timeout=timeout):
                return True, f"{endpoint.host}:{endpoint.port} accepts connections"
        except OSError as exc:
            return False, f"{endpoint.host}:{endpoint.port} unreachable: {exc}"

    if endpoint.transport == "unix":
        if not endpoint.socket_path:
            return False, "unix endpoint missing socket_path"
        af_unix = getattr(socket, "AF_UNIX", None)
        if af_unix is None:
            return False, "AF_UNIX is not supported on this platform"
        sock = socket.socket(af_unix, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(endpoint.socket_path)
            return True, f"{endpoint.socket_path} accepts connections"
        except OSError as exc:
            return False, f"{endpoint.socket_path} unreachable: {exc}"
        finally:
            sock.close()

    return False, f"unsupported transport {endpoint.transport!r}"
