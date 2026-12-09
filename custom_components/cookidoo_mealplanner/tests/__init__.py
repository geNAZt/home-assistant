"""Test helpers for running cookidoo_mealplanner unit tests standalone."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import types

PACKAGE_NAME = "cookidoo_mealplanner"
PACKAGE_DIR = Path(__file__).resolve().parent.parent


def _ensure_external_stubs() -> None:
    """Stub optional runtime deps (aiohttp, cookidoo_api) when absent in standalone tests."""
    if "aiohttp" not in sys.modules:
        try:
            import aiohttp  # noqa: F401
        except ImportError:
            aiohttp_stub = types.ModuleType("aiohttp")

            class ClientError(Exception):
                pass

            class ClientSession:
                pass

            aiohttp_stub.ClientError = ClientError  # type: ignore[attr-defined]
            aiohttp_stub.ClientSession = ClientSession  # type: ignore[attr-defined]
            sys.modules["aiohttp"] = aiohttp_stub

    if "cookidoo_api" not in sys.modules:
        try:
            import cookidoo_api  # noqa: F401
        except ImportError:
            cookidoo_stub = types.ModuleType("cookidoo_api")

            class Cookidoo:
                pass

            cookidoo_stub.Cookidoo = Cookidoo  # type: ignore[attr-defined]
            sys.modules["cookidoo_api"] = cookidoo_stub


def _load_mod(mod_short: str) -> types.ModuleType:
    if PACKAGE_NAME not in sys.modules:
        pkg = types.ModuleType(PACKAGE_NAME)
        pkg.__path__ = [str(PACKAGE_DIR)]
        sys.modules[PACKAGE_NAME] = pkg

    full_name = f"{PACKAGE_NAME}.{mod_short}"
    if full_name in sys.modules:
        return sys.modules[full_name]

    spec = importlib.util.spec_from_file_location(
        full_name, PACKAGE_DIR / f"{mod_short}.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = module
    spec.loader.exec_module(module)
    return module


def load_component_modules() -> tuple[types.ModuleType, types.ModuleType, types.ModuleType]:
    """Load const, normalizer, and planner without importing Home Assistant."""
    return _load_mod("const"), _load_mod("normalizer"), _load_mod("planner")


def load_catalog_search_module() -> tuple[types.ModuleType, types.ModuleType]:
    """Load const and catalog_search standalone for search & filter tests."""
    _ensure_external_stubs()
    return _load_mod("const"), _load_mod("catalog_search")
