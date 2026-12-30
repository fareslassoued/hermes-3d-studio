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
from typing import Any, Optional, Tuple

_DEFAULT_HERE = Path(__file__).resolve().parent
_NAMESPACE_PREFIX = "hermes_3d_studio_"
_LOADER_MODULE_NAME = "hermes_3d_studio__loader"


def _file_sig(path: Path) -> Optional[Tuple[str, int, int]]:
    try:
        resolved = path.resolve()
        st = resolved.stat()
        return (str(resolved), st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def invalidate_if_stale(here: Path | None = None) -> bool:
    """Evict cached sibling modules when any file on disk changed or predates signatures."""
    try:
        base = (Path(here) if here is not None else _DEFAULT_HERE).resolve()
    except OSError:
        return False
    stale = False
    matching_keys = []
    for mod_name, module in list(sys.modules.items()):
        if not mod_name.startswith(_NAMESPACE_PREFIX) or mod_name == _LOADER_MODULE_NAME:
            continue
        matching_keys.append(mod_name)
        sig = getattr(module, "_hermes_loader_sig", None)
        if isinstance(sig, tuple) and len(sig) == 3:
            if _file_sig(Path(sig[0])) != sig:
                stale = True
        else:
            mod_file = getattr(module, "__file__", None)
            if isinstance(mod_file, str) and mod_file:
                try:
                    Path(mod_file).resolve().relative_to(base)
                    stale = True
                except (ValueError, OSError):
                    pass
    if stale:
        for mod_name in matching_keys:
            sys.modules.pop(mod_name, None)
    return stale


def load_sibling(name: str, here: Path | None = None) -> Any:
    """Load a sibling module in package mode or standalone by file path."""
    if __package__:
        return importlib.import_module(f"{__package__}.{name}")
    base = Path(here) if here is not None else _DEFAULT_HERE
    module_name = f"{_NAMESPACE_PREFIX}{name}"
    existing = sys.modules.get(module_name)
    if existing is not None:
        sig = getattr(existing, "_hermes_loader_sig", None)
        if isinstance(sig, tuple) and len(sig) == 3 and _file_sig(Path(sig[0])) != sig:
            invalidate_if_stale(base)
            sys.modules.pop(module_name, None)
        else:
            return existing
    path = base / f"{name}.py"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load sibling module {name}")
    module = importlib.util.module_from_spec(spec)
    module._hermes_loader_sig = _file_sig(path)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    return module
