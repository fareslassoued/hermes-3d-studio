"""Shared standalone/package sibling module loader.

Hermes loads ``dashboard/plugin_api.py`` by file path with ``__package__ == ""``
and without ``dashboard/`` on ``sys.path``.  Every cross-module import under
``dashboard/`` therefore goes through :func:`load_sibling`, which registers the
loaded module in ``sys.modules`` as ``hermes_3d_studio_<name>`` so repeated loads
share one module instance.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path
from typing import Any

_DEFAULT_HERE = Path(__file__).resolve().parent


def load_sibling(name: str, here: Path | None = None) -> Any:
    """Load a sibling module in package mode or standalone by file path."""
    if __package__:
        return importlib.import_module(f"{__package__}.{name}")
    base = Path(here) if here is not None else _DEFAULT_HERE
    module_name = f"hermes_3d_studio_{name}"
    existing = sys.modules.get(module_name)
    if existing is not None:
        return existing
    path = base / f"{name}.py"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load sibling module {name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    return module
