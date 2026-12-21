"""awbrowse — a portable client for AitherBrowser-shaped page rendering.

    from awbrowse import BrowseClient

    b = BrowseClient("https://browser.example.com", token="...")
    page = b.browse("https://example.com")
    print(page.title, len(page.text))

For anything authenticated, use a session — `browse()` deliberately cannot carry
cookies. See `client.py` for why that is a feature and not a gap.
"""

from __future__ import annotations

from awbrowse.chuzz import (
    CHUZZ_BIN_ENV,
    CHUZZ_CONTROL_DIR_ENV,
    CHUZZ_CONTROL_ENV,
    CHUZZ_DESCRIPTOR_ENV,
    CHUZZ_JS_ENGINE_ENV,
    DEFAULT_CHUZZ_JS_ENGINE,
    VALID_CHUZZ_JS_ENGINES,
    ChuzzControlEndpoint,
    ChuzzLaunchSpec,
    build_chuzz_cargo_args,
    build_chuzz_launch_env,
    build_chuzz_launch_spec,
    control_runtime_dir,
    discover_chuzz_binary,
    discover_control_descriptor,
    normalize_js_engine,
    parse_control_address,
    probe_control_endpoint,
    resolve_control_endpoint,
)
from awbrowse.client import (
    ACT_FIELDS,
    ACTIONS,
    BROWSE_FIELDS,
    NETWORK_KEY,
    SESSION_OPEN_FIELDS,
    SHOT_KEY,
    BrowseClient,
    BrowseError,
    Observation,
    Page,
    Session,
    act_body,
    browse_body,
)

__version__ = "0.1.0"

__all__ = [
    "BrowseClient",
    "BrowseError",
    "Page",
    "Observation",
    "Session",
    "BROWSE_FIELDS",
    "SHOT_KEY",
    "NETWORK_KEY",
    "ACTIONS",
    "ACT_FIELDS",
    "SESSION_OPEN_FIELDS",
    "browse_body",
    "act_body",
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
    "__version__",
]
