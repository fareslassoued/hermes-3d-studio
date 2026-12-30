"""OpenSCAD CLI engine: capabilities, cancellable renders, native params, coalescer."""

from __future__ import annotations

import copy
import hashlib
import importlib
import importlib.util
import json
import math
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

DEFAULT_RENDER_TIMEOUT = 60.0
MAX_PARAM_OVERRIDES = 128
MAX_PARAM_STRING_CHARS = 4096
MAX_PARAM_TOTAL_BYTES = 64 * 1024
PARAM_KEY_RE = re.compile(r"^\$?[A-Za-z_][A-Za-z0-9_]*$")

_HERE = Path(__file__).resolve().parent


def _bootstrap_loader():
    if __package__:
        module = importlib.import_module(f"{__package__}._loader")
    else:
        module_name = "hermes_3d_studio__loader"
        module = sys.modules.get(module_name)
        if module is None:
            spec = importlib.util.spec_from_file_location(module_name, _HERE / "_loader.py")
            if spec is None or spec.loader is None:
                raise ImportError("Cannot load sibling module _loader")
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            try:
                spec.loader.exec_module(module)
            except Exception:
                sys.modules.pop(module_name, None)
                raise
    return module


_loader = _bootstrap_loader()


def _load_sibling(name: str):
    return _loader.load_sibling(name, _HERE)


scad_parser = _load_sibling("scad_parser")


# ── Domain errors ───────────────────────────────────────────────────────────


class DesignStoreError(Exception):
    """Domain error carrying a clean HTTP response contract."""

    def __init__(self, status: int, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


class OpenScadNotFoundError(DesignStoreError):
    def __init__(self, message: str = "OpenSCAD not found — set OPENSCAD_PATH.") -> None:
        super().__init__(503, "openscad_not_found", message)


class RenderTimeoutError(DesignStoreError):
    def __init__(self, timeout: float) -> None:
        super().__init__(
            504,
            "render_timeout",
            f"OpenSCAD render timed out after {timeout:g}s.",
        )


class RenderFailedError(DesignStoreError):
    def __init__(self, message: str, **extra: Any) -> None:
        super().__init__(422, "render_failed", message, **extra)


class RenderSupersededError(DesignStoreError):
    def __init__(self, message: str = "Preview render superseded by a newer request.") -> None:
        super().__init__(409, "render_superseded", message)


class InvalidParamsError(DesignStoreError):
    def __init__(self, message: str) -> None:
        super().__init__(400, "invalid_params", message)


# ── Binary discovery and helpers ────────────────────────────────────────────


def resolve_openscad_binary() -> Optional[str]:
    """$OPENSCAD_PATH (strict when set) then PATH then common install locations."""
    env_path = os.environ.get("OPENSCAD_PATH", "").strip()
    if env_path:
        candidate = Path(env_path).expanduser()
        if candidate.is_file() and os.access(str(candidate), os.X_OK):
            return str(candidate)
        return None
    which = shutil.which("openscad")
    if which:
        return which
    candidates = [
        Path.home() / ".local/bin/openscad",
        Path("/usr/bin/openscad"),
        Path("/usr/local/bin/openscad"),
        Path("/snap/bin/openscad"),
        Path("/Applications/OpenSCAD.app/Contents/MacOS/OpenSCAD"),
    ]
    for candidate in candidates:
        try:
            if candidate.is_file() and os.access(str(candidate), os.X_OK):
                return str(candidate)
        except OSError:
            continue
    return None


def has_openscad() -> bool:
    return resolve_openscad_binary() is not None


def _render_timeout() -> float:
    raw = os.environ.get("OPENSCAD_RENDER_TIMEOUT", "").strip()
    if raw:
        try:
            value = float(raw)
            if value > 0 and math.isfinite(value):
                return value
        except ValueError:
            pass
    return float(DEFAULT_RENDER_TIMEOUT)


def _validate_param_overrides(params: Any) -> Dict[str, Any]:
    if params is None:
        return {}
    if not isinstance(params, Mapping):
        raise InvalidParamsError("params must be a JSON object.")
    if len(params) > MAX_PARAM_OVERRIDES:
        raise DesignStoreError(
            413,
            "params_too_large",
            f"Too many parameter overrides (max {MAX_PARAM_OVERRIDES}).",
        )
    cleaned: Dict[str, Any] = {}
    total_bytes = 0
    for key, value in params.items():
        if not isinstance(key, str) or not PARAM_KEY_RE.fullmatch(key):
            raise InvalidParamsError(f"Invalid parameter name: {key!r}")
        if isinstance(value, bool):
            cleaned[key] = value
        elif isinstance(value, int):
            cleaned[key] = value
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise InvalidParamsError(f"Parameter '{key}' must be finite.")
            cleaned[key] = value
        elif isinstance(value, str):
            if len(value) > MAX_PARAM_STRING_CHARS:
                raise DesignStoreError(
                    413,
                    "params_too_large",
                    f"Parameter '{key}' exceeds the {MAX_PARAM_STRING_CHARS}-character limit.",
                )
            cleaned[key] = value
        else:
            raise InvalidParamsError(f"Unsupported value for parameter '{key}'.")
        try:
            serialized = scad_parser.serialize_value(cleaned[key])
        except ValueError as exc:
            raise InvalidParamsError(str(exc))
        total_bytes += len(f"{key}={serialized}".encode("utf-8"))
        if total_bytes > MAX_PARAM_TOTAL_BYTES:
            raise DesignStoreError(
                413,
                "params_too_large",
                "Parameter overrides exceed the 64 KB limit.",
            )
    return cleaned


# ── Capabilities probing ────────────────────────────────────────────────────

_CAPS_LOCK = threading.Lock()
_CAPS_CACHE: Dict[Tuple[str, int], Dict[str, bool]] = {}


def _probe_output(binary: str, flag: str, timeout: float) -> str:
    try:
        proc = subprocess.run(
            [binary, flag],
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
        )
        return (proc.stdout or "") + "\n" + (proc.stderr or "")
    except Exception:
        return ""


def probe_capabilities(binary: str, timeout: float = 5.0) -> Dict[str, bool]:
    """Probe ``--help``/``--help-export`` once per binary path + mtime."""
    try:
        mtime_ns = Path(binary).stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    key = (str(binary), int(mtime_ns))
    with _CAPS_LOCK:
        cached = _CAPS_CACHE.get(key)
        if cached is not None:
            return dict(cached)
    probe_timeout = max(0.2, min(5.0, float(timeout)))
    help_output = _probe_output(binary, "--help", probe_timeout)
    export_output = _probe_output(binary, "--help-export", probe_timeout)
    combined = (help_output + "\n" + export_output).lower()
    lower_help = help_output.lower()
    lower_export = export_output.lower()
    manifold = "manifold" in lower_help or "manifold" in lower_export
    export_3mf = (
        "export-3mf" in combined
        or re.search(r"\b3mf\b", combined) is not None
    )
    export_param = re.search(r"\bparam\b", combined) is not None
    caps = {
        "manifold": bool(manifold),
        "export_3mf": bool(export_3mf),
        "export_param": bool(export_param),
    }
    with _CAPS_LOCK:
        _CAPS_CACHE[key] = dict(caps)
    return caps


# ── Native parameter export cache ───────────────────────────────────────────

_EXPORT_PARAM_LOCK = threading.Lock()
_EXPORT_PARAM_CACHE: Dict[Tuple[str, str], Optional[Dict[str, Any]]] = {}


def export_params(
    scad_path: Path,
    source: str,
    *,
    binary: Optional[str] = None,
    timeout: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Return OpenSCAD ``--export-format param`` JSON, cached by binary+source hash."""
    if not isinstance(source, str):
        return None
    scad = Path(scad_path)
    if not scad.is_file():
        return None
    resolved_binary = binary or resolve_openscad_binary()
    if not resolved_binary:
        return None
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    cache_key = (str(resolved_binary), digest)
    with _EXPORT_PARAM_LOCK:
        if cache_key in _EXPORT_PARAM_CACHE:
            cached = _EXPORT_PARAM_CACHE[cache_key]
            return copy.deepcopy(cached) if cached is not None else None
    try:
        proc_timeout = max(1.0, min(float(timeout or 15.0), 60.0))
    except (TypeError, ValueError):
        proc_timeout = 15.0
    try:
        completed = subprocess.run(
            [
                str(resolved_binary),
                "--export-format",
                "param",
                "-o",
                "-",
                str(scad),
            ],
            capture_output=True,
            text=True,
            timeout=proc_timeout,
            shell=False,
            cwd=str(scad.parent),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    parsed: Optional[Dict[str, Any]] = None
    if completed.returncode == 0:
        stdout = (completed.stdout or "").strip()
        if stdout:
            try:
                candidate = json.loads(stdout)
            except (ValueError, TypeError):
                start = stdout.find("{")
                end = stdout.rfind("}")
                candidate = None
                if start != -1 and end > start:
                    try:
                        candidate = json.loads(stdout[start : end + 1])
                    except (ValueError, TypeError):
                        candidate = None
            if isinstance(candidate, dict):
                parsed = candidate
    with _EXPORT_PARAM_LOCK:
        _EXPORT_PARAM_CACHE[cache_key] = copy.deepcopy(parsed) if parsed is not None else None
    return copy.deepcopy(parsed) if parsed is not None else None


# ── Process helpers ─────────────────────────────────────────────────────────

_CANCEL_LOCK = threading.Lock()
_CANCEL_TARGETS: Dict[int, Callable[[], None]] = {}


def _kill_process(
    proc: subprocess.Popen[Any],
    proc_lock: Optional[threading.Lock] = None,
    state: Optional[Dict[str, bool]] = None,
) -> None:
    lock = proc_lock if proc_lock is not None else threading.Lock()
    with lock:
        if state is not None and state.get("reaped"):
            return
        if proc.poll() is not None:
            return
        try:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except ProcessLookupError:
            return
        except Exception:
            try:
                if proc.poll() is None:
                    proc.kill()
            except Exception:
                pass


def _reap_process(
    proc: subprocess.Popen[Any],
    proc_lock: Optional[threading.Lock] = None,
    state: Optional[Dict[str, bool]] = None,
) -> None:
    try:
        proc.wait(timeout=2)
    except Exception:
        pass
    finally:
        if state is not None:
            lock = proc_lock if proc_lock is not None else threading.Lock()
            with lock:
                state["reaped"] = True


def _drain_pipe(stream: Any, chunks: list) -> None:
    try:
        for line in iter(stream.readline, ""):
            chunks.append(line)
    except Exception:
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


class OpenScadRunner:
    """Safe OpenSCAD CLI adapter (shell=False, validated -D expressions)."""

    def __init__(self, binary: Optional[str] = None, timeout: Optional[float] = None) -> None:
        self._binary_arg = binary
        self.timeout = float(timeout) if timeout is not None else _render_timeout()

    def binary(self) -> Optional[str]:
        if self._binary_arg is not None:
            candidate = Path(self._binary_arg).expanduser()
            if candidate.is_file() and os.access(str(candidate), os.X_OK):
                return str(candidate)
            return None
        return resolve_openscad_binary()

    def require_binary(self) -> str:
        binary = self.binary()
        if not binary:
            raise OpenScadNotFoundError()
        return binary

    def capabilities(self, binary: Optional[str] = None) -> Dict[str, bool]:
        resolved = binary or self.require_binary()
        return probe_capabilities(resolved, self.timeout)

    def supports_manifold(self, binary: Optional[str] = None) -> bool:
        return bool(self.capabilities(binary).get("manifold"))

    def export_params(self, scad_path: Path, source: str) -> Optional[Dict[str, Any]]:
        binary = self.binary()
        if not binary:
            return None
        return export_params(
            scad_path,
            source,
            binary=binary,
            timeout=self.timeout,
        )

    def render_file(
        self,
        scad_path: Path,
        out_path: Path,
        params: Optional[Mapping[str, Any]] = None,
        *,
        fmt: Optional[str] = None,
        timeout: Optional[float] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        binary = self.require_binary()
        validated = _validate_param_overrides(params)
        scad_path = Path(scad_path)
        out_path = Path(out_path)
        if not scad_path.is_file():
            raise DesignStoreError(404, "no_source", "The .scad source file was not found.")
        if cancel_event is not None and cancel_event.is_set():
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise RenderSupersededError()
        normalized_fmt: str
        if fmt is None:
            normalized_fmt = "3mf" if out_path.suffix.lower() == ".3mf" else "stl"
        else:
            normalized_fmt = str(fmt).strip().lower().lstrip(".")
            if normalized_fmt in ("binstl", "asciistl"):
                normalized_fmt = "stl"
        if normalized_fmt not in ("stl", "3mf"):
            raise InvalidParamsError(f"Unsupported export format: {fmt}")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        caps = self.capabilities(binary)
        backend_manifold = bool(caps.get("manifold"))
        command: list[str] = [binary]
        if backend_manifold:
            command.append("--backend=Manifold")
        if normalized_fmt == "3mf":
            command.append("--export-format=3mf")
            command.extend(["-O", "export-3mf/color-mode=model"])
        command.extend(["-o", str(out_path)])
        for key, value in validated.items():
            try:
                serialized = scad_parser.serialize_value(value)
            except ValueError as exc:
                raise InvalidParamsError(str(exc))
            command.extend(["-D", f"{key}={serialized}"])
        command.append(str(scad_path))

        effective_timeout = float(timeout) if timeout is not None else float(self.timeout)
        started = time.perf_counter()
        popen_kwargs: Dict[str, Any] = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "bufsize": 1,
            "shell": False,
            "cwd": str(scad_path.parent),
        }
        if os.name == "posix":
            popen_kwargs["start_new_session"] = True
        else:
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            proc = subprocess.Popen(command, **popen_kwargs)
        except (FileNotFoundError, PermissionError) as exc:
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise OpenScadNotFoundError(
                f"Unable to start OpenSCAD: {exc.strerror or exc}"
            )
        except OSError as exc:
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise RenderFailedError(
                f"Unable to run OpenSCAD: {exc.strerror or exc}"
            )

        proc_lock = threading.Lock()
        proc_state = {"reaped": False}
        cancel_id = id(cancel_event) if cancel_event is not None else None
        if cancel_event is not None:
            with _CANCEL_LOCK:
                _CANCEL_TARGETS[cancel_id] = lambda: _kill_process(proc, proc_lock, proc_state)
            if cancel_event.is_set():
                _kill_process(proc, proc_lock, proc_state)

        stdout_chunks: list = []
        stderr_chunks: list = []
        out_thread = threading.Thread(
            target=_drain_pipe, args=(proc.stdout, stdout_chunks), daemon=True
        )
        err_thread = threading.Thread(
            target=_drain_pipe, args=(proc.stderr, stderr_chunks), daemon=True
        )
        out_thread.start()
        err_thread.start()

        deadline = started + effective_timeout
        canceled = False
        timed_out = False
        try:
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    canceled = True
                    _kill_process(proc, proc_lock, proc_state)
                    break
                if time.perf_counter() >= deadline:
                    timed_out = True
                    _kill_process(proc, proc_lock, proc_state)
                    break
                time.sleep(0.025)
            if not canceled and not timed_out:
                if cancel_event is not None and cancel_event.is_set():
                    canceled = True
        finally:
            if cancel_id is not None:
                with _CANCEL_LOCK:
                    _CANCEL_TARGETS.pop(cancel_id, None)
            _reap_process(proc, proc_lock, proc_state)
            out_thread.join(timeout=2)
            err_thread.join(timeout=2)

        if canceled:
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise RenderSupersededError()
        if timed_out:
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise RenderTimeoutError(effective_timeout)

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        stdout = "".join(stdout_chunks)
        stderr = "".join(stderr_chunks)
        warnings: list = []
        echoes: list = []
        for raw_line in stdout.splitlines() + stderr.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            upper = line.upper()
            if upper.startswith("ECHO:"):
                echoes.append(line[5:].strip())
            elif upper.startswith("WARNING:"):
                warnings.append(line[8:].strip())
        ok_file = out_path.is_file() and out_path.stat().st_size > 0
        if proc.returncode != 0 or not ok_file:
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass
            message = stderr.strip() or stdout.strip() or f"OpenSCAD exited with status {proc.returncode}."
            if len(message) > 4000:
                message = message[:4000].rstrip() + "…"
            raise RenderFailedError(
                message,
                warnings=warnings,
                echo=echoes,
            )
        return {
            "elapsed_ms": elapsed_ms,
            "backend": "manifold" if backend_manifold else "default",
            "fmt": normalized_fmt,
            "warnings": warnings,
            "echo": echoes,
        }


OpenScadEngine = OpenScadRunner


# ── Per-design preview coalescer ────────────────────────────────────────────

_PREVIEW_LOCK = threading.Lock()
_PREVIEWS: Dict[str, Dict[str, Any]] = {}


def begin_preview(design_name: str) -> str:
    """Start a new preview generation, canceling the design's previous preview."""
    token = secrets.token_hex(16)
    cancel_event = threading.Event()
    previous = None
    with _PREVIEW_LOCK:
        previous = _PREVIEWS.get(str(design_name))
        _PREVIEWS[str(design_name)] = {"token": token, "cancel_event": cancel_event}
    if previous is not None:
        old_event = previous.get("cancel_event")
        if isinstance(old_event, threading.Event):
            old_event.set()
            with _CANCEL_LOCK:
                kill_target = _CANCEL_TARGETS.get(id(old_event))
            if kill_target is not None:
                try:
                    kill_target()
                except Exception:
                    pass
    return token


def finish_preview(design_name: str, token: str) -> None:
    with _PREVIEW_LOCK:
        current = _PREVIEWS.get(str(design_name))
        if current is not None and current.get("token") == token:
            _PREVIEWS.pop(str(design_name), None)


def is_preview_current(design_name: str, token: str) -> bool:
    with _PREVIEW_LOCK:
        current = _PREVIEWS.get(str(design_name))
        return current is not None and current.get("token") == token


def preview_cancel_event(design_name: str, token: str) -> Optional[threading.Event]:
    with _PREVIEW_LOCK:
        current = _PREVIEWS.get(str(design_name))
        if current is not None and current.get("token") == token:
            event = current.get("cancel_event")
            if isinstance(event, threading.Event):
                return event
    return None
