"""Bambu Studio profile discovery, inheritance flattening, and bundle resolution.

Pure standard-library module shared by the gateway backend and the standalone
``scripts/bambu_settle.py`` CLI.  Every profile file is checked for root
containment after resolving symlinks before it is read.
"""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

_ABSTRACT_PROFILE_KEYS = ("instantiation", "abstract")


def _env_lookup(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def _candidate_roots(env: Mapping[str, str] | None) -> List[Path]:
    env_map = _env_lookup(env)
    candidates: List[Path] = []
    override = str(env_map.get("BAMBU_PROFILES_ROOT", "") or "").strip()
    if override:
        expanded = Path(override).expanduser()
        if os.pathsep in override and not expanded.exists():
            for part in override.split(os.pathsep):
                part = part.strip()
                if part:
                    candidates.append(Path(part).expanduser())
        else:
            candidates.append(expanded)
    if os.name == "nt":
        candidates.extend(
            [
                Path(r"C:\Program Files\Bambu Studio\resources\profiles\BBL"),
                Path(r"C:\Program Files (x86)\Bambu Studio\resources\profiles\BBL"),
            ]
        )
    # Standard install locations are also checked on other platforms; missing
    # Windows/macOS paths simply don't exist and are filtered below.
    candidates.extend(
        [
            Path("C:/Program Files/Bambu Studio/resources/profiles/BBL"),
            Path("/Applications/BambuStudio.app/Contents/Resources/profiles/BBL"),
            Path("/usr/share/BambuStudio/resources/profiles/BBL"),
            Path("/opt/bambu-studio/resources/profiles/BBL"),
            Path("/usr/local/share/BambuStudio/resources/profiles/BBL"),
        ]
    )
    home = Path.home()
    candidates.extend(
        [
            home / ".var/app/com.bambulab.BambuStudio/config/BambuStudio/profiles/BBL",
            home / ".var/app/com.bambulab.BambuStudio/config/BambuStudio/resources/profiles/BBL",
            home / ".var/app/com.bambulab.BambuStudio/data/BambuStudio/profiles/BBL",
            home / ".var/app/com.bambulab.BambuStudio/data/BambuStudio/resources/profiles/BBL",
        ]
    )
    return candidates


def discover_profile_roots(env: Mapping[str, str] | None = None) -> List[Path]:
    """Return existing Bambu Lab BBL profile roots, deduplicated in order."""
    roots: List[Path] = []
    seen = set()
    for candidate in _candidate_roots(env):
        try:
            expanded = candidate.expanduser()
            if not expanded.is_dir():
                continue
            resolved = expanded.resolve()
        except OSError:
            continue
        key = str(resolved)
        if key in seen:
            continue
        seen.add(key)
        roots.append(resolved)
    return roots


def _normalize_input_roots(
    roots: Optional[Sequence[Any]],
    env: Mapping[str, str] | None,
) -> List[Path]:
    if roots is None:
        return discover_profile_roots(env)
    if isinstance(roots, (str, os.PathLike, Path)):
        roots = [roots]
    resolved_roots: List[Path] = []
    seen = set()
    for item in roots:
        try:
            path = Path(item).expanduser()
            if not path.is_dir():
                continue
            resolved = path.resolve()
        except (OSError, TypeError):
            continue
        key = str(resolved)
        if key in seen:
            continue
        seen.add(key)
        resolved_roots.append(resolved)
    return resolved_roots


def _ensure_within_root(path: Path, root: Path) -> Optional[Path]:
    try:
        resolved_root = root.resolve()
        resolved = path.resolve()
        resolved.relative_to(resolved_root)
        return resolved
    except (ValueError, OSError):
        return None


def _iter_profile_files(root: Path, category: str) -> Iterable[Path]:
    base = root / category
    try:
        if not base.is_dir():
            return
        safe_base = _ensure_within_root(base, root)
        if safe_base is None or not safe_base.is_dir():
            return
        candidates = sorted(safe_base.rglob("*.json"))
    except OSError:
        return
    for candidate in candidates:
        try:
            if not candidate.is_file():
                continue
            safe = _ensure_within_root(candidate, root)
            if safe is None:
                continue
            yield safe
        except OSError:
            continue


def _is_abstract(data: Mapping[str, Any]) -> bool:
    if data.get("abstract") is True:
        return True
    instantiation = data.get("instantiation")
    if isinstance(instantiation, str) and instantiation.strip().lower() == "false":
        return True
    if instantiation is False:
        return True
    return False


def _profile_name(data: Mapping[str, Any], path: Path) -> str:
    name = data.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return path.stem


class _ProfileCatalog:
    def __init__(self, roots: Sequence[Path]) -> None:
        self.roots = list(roots)
        self.entries: Dict[str, List[Dict[str, Any]]] = {
            "machine": [],
            "process": [],
            "filament": [],
        }
        self.indexes: Dict[str, Dict[str, Dict[str, Any]]] = {
            "machine": {},
            "process": {},
            "filament": {},
        }
        self.resolved_cache: Dict[str, Dict[str, Dict[str, Any]]] = {
            "machine": {},
            "process": {},
            "filament": {},
        }
        self._load()

    def _load(self) -> None:
        for category in ("machine", "process", "filament"):
            seen_names = set()
            for root in self.roots:
                for path in _iter_profile_files(root, category):
                    try:
                        raw = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, UnicodeDecodeError, ValueError, TypeError):
                        continue
                    if not isinstance(raw, dict):
                        continue
                    name = _profile_name(raw, path)
                    # Abstract/base profiles are kept in the inheritance index,
                    # but never listed or offered as selectable presets.
                    if name not in self.indexes[category]:
                        self.indexes[category][name] = raw
                    if path.stem and path.stem not in self.indexes[category]:
                        self.indexes[category][path.stem] = raw
                    if _is_abstract(raw):
                        continue
                    if name in seen_names:
                        continue
                    seen_names.add(name)
                    entry = {
                        "name": name,
                        "stem": path.stem,
                        "path": path,
                        "root": root,
                        "raw": raw,
                    }
                    self.entries[category].append(entry)

    def resolve(self, category: str, name: str) -> Dict[str, Any]:
        cached = self.resolved_cache[category].get(name)
        if cached is not None:
            return cached
        resolved = resolve_profile_dict(self.indexes[category], name)
        self.resolved_cache[category][name] = resolved
        return resolved

    def find_entry(self, category: str, name: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(name, str):
            return None
        wanted = name.strip()
        if not wanted:
            return None
        wanted_lower = wanted.lower()
        for entry in self.entries[category]:
            if entry["name"] == wanted or entry["stem"] == wanted:
                return entry
        for entry in self.entries[category]:
            if entry["name"].lower() == wanted_lower or entry["stem"].lower() == wanted_lower:
                return entry
        return None


def resolve_profile_dict(index: Dict[str, Dict[str, Any]], name: str) -> Dict[str, Any]:
    """Recursively flatten an ``inherits`` chain (parents first) without mutation."""
    if not isinstance(index, dict):
        raise ValueError("Profile index must be a mapping.")
    if not isinstance(name, str) or not name:
        raise KeyError(name)

    resolved_cache: Dict[str, Dict[str, Any]] = {}

    def resolve(current: str, stack: List[str]) -> Dict[str, Any]:
        if current in stack:
            cycle = " -> ".join(stack + [current])
            raise ValueError(f"Cyclic profile inheritance: {cycle}")
        if current in resolved_cache:
            return copy.deepcopy(resolved_cache[current])
        raw = index.get(current)
        if raw is None:
            # Try matching a unique stem/name alias case-insensitively.
            lowered = current.lower()
            found_key = None
            for key in index:
                if isinstance(key, str) and key.lower() == lowered:
                    found_key = key
                    break
            if found_key is not None:
                raw = index.get(found_key)
        if not isinstance(raw, dict):
            raise KeyError(current)
        inherits = raw.get("inherits")
        parents: List[str] = []
        if isinstance(inherits, str) and inherits.strip():
            parents = [inherits.strip()]
        elif isinstance(inherits, (list, tuple)):
            parents = [p.strip() for p in inherits if isinstance(p, str) and p.strip()]
        merged: Dict[str, Any] = {}
        for parent in parents:
            parent_resolved = resolve(parent, stack + [current])
            merged.update(parent_resolved)
        for key, value in raw.items():
            if key == "inherits":
                continue
            merged[key] = copy.deepcopy(value)
        merged.pop("inherits", None)
        resolved_cache[current] = merged
        return copy.deepcopy(merged)

    return resolve(str(name), [])


def _parse_coord_pair(text: str) -> Optional[Tuple[float, float]]:
    value = text.strip()
    if not value:
        return None
    lowered = value.lower()
    if "x" in lowered:
        parts = lowered.split("x")
    elif "," in value:
        parts = value.split(",")
    elif ";" in value:
        parts = value.split(";")
    elif len(value.split()) >= 2:
        parts = value.split()
    else:
        return None
    if len(parts) < 2:
        return None
    try:
        return float(parts[0]), float(parts[1])
    except ValueError:
        return None


def _parse_polygon(value: Any) -> Optional[List[Tuple[float, float]]]:
    points: List[Tuple[float, float]] = []
    if isinstance(value, str):
        for part in value.split():
            pair = _parse_coord_pair(part)
            if pair is not None:
                points.append(pair)
    elif isinstance(value, (list, tuple)):
        for item in value:
            if isinstance(item, str):
                pair = _parse_coord_pair(item)
                if pair is not None:
                    points.append(pair)
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                try:
                    points.append((float(item[0]), float(item[1])))
                except (TypeError, ValueError):
                    continue
    return points or None


def _clean_number(value: float) -> Any:
    number = float(value)
    if abs(number - round(number)) < 1e-9:
        return int(round(number))
    return round(number, 6)


def _first_number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if number == number and abs(number) != float("inf") else None
    if isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
        return number if number == number and abs(number) != float("inf") else None
    if isinstance(value, (list, tuple)) and value:
        return _first_number(value[0])
    return None


def _extract_area(settings: Mapping[str, Any]) -> List[Any]:
    points = _parse_polygon(settings.get("printable_area"))
    if points:
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        return [
            _clean_number(min(xs)),
            _clean_number(min(ys)),
            _clean_number(max(xs)),
            _clean_number(max(ys)),
        ]
    center = settings.get("bed_size")
    if isinstance(center, (list, tuple)) and len(center) >= 2:
        half_x = _first_number(center[0]) or 0.0
        half_y = _first_number(center[1]) or 0.0
        return [
            _clean_number(-half_x / 2.0),
            _clean_number(-half_y / 2.0),
            _clean_number(half_x / 2.0),
            _clean_number(half_y / 2.0),
        ]
    return [0, 0, 256, 256]


def _extract_height(settings: Mapping[str, Any]) -> Any:
    for key in ("printable_height", "max_print_height", "printable_z"):
        value = _first_number(settings.get(key))
        if value is not None and value > 0:
            return _clean_number(value)
    return 256


def _extract_nozzle(settings: Mapping[str, Any]) -> str:
    raw = settings.get("nozzle_diameter")
    values: List[str] = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            number = _first_number(item)
            if number is not None:
                values.append(_clean_number_string(number))
    else:
        number = _first_number(raw)
        if number is not None:
            values.append(_clean_number_string(number))
    if not values:
        return "0.4"
    unique: List[str] = []
    for value in values:
        if value not in unique:
            unique.append(value)
    return "/".join(unique)


def _clean_number_string(number: float) -> str:
    if abs(number - round(number)) < 1e-9:
        return str(int(round(number)))
    return format(number, ".9g")


def _extract_model(settings: Mapping[str, Any], name: str) -> str:
    model = settings.get("printer_model") or settings.get("model")
    if isinstance(model, str) and model.strip():
        return model.strip()
    cleaned = re.sub(r"^Bambu\s+Lab\s+", "", name, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*\d+(?:\.\d+)?\s*nozzle\s*$", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip() or name


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _machine_tokens(entry: Mapping[str, Any], settings: Mapping[str, Any]) -> set:
    name = str(entry.get("name") or settings.get("name") or "")
    model = str(settings.get("printer_model") or _extract_model(settings, name))
    tokens = {
        name.lower(),
        str(entry.get("stem") or "").lower(),
        model.lower(),
        _compact(name),
        _compact(model),
    }
    return {token for token in tokens if token}


def _compatibility_condition_matches(condition: str, machine_identifiers: Mapping[str, str]) -> Optional[bool]:
    """Return True/False when recognized, or None if the condition is opaque."""
    text = condition.strip()
    if not text:
        return True
    recognized = False
    model = machine_identifiers.get("model_lower", "")
    name = machine_identifiers.get("name_lower", "")
    # Equality comparisons: printer_model == "A1"
    for match in re.finditer(
        r'(printer_model|printer_settings_id)\s*(==|!=)\s*["\']([^"\']+)["\']',
        text,
        flags=re.IGNORECASE,
    ):
        recognized = True
        field, op, value = match.group(1), match.group(2), match.group(3).strip().lower()
        target = model if "model" in field.lower() else name
        equals = target == value or target == _compact(value) or value in target
        if op == "==" and not equals:
            return False
        if op == "!=" and equals:
            return False
    # Regex comparisons: printer_model =~ /(A1|A1 mini)/
    for match in re.finditer(
        r'(printer_model|printer_settings_id)\s*=~\s*/([^/]+)/',
        text,
        flags=re.IGNORECASE,
    ):
        recognized = True
        field, pattern = match.group(1), match.group(2)
        target = model if "model" in field.lower() else name
        try:
            if re.search(pattern, target, flags=re.IGNORECASE) is None:
                return False
        except re.error:
            if pattern.lower() not in target:
                return False
    for match in re.finditer(
        r'(printer_model|printer_settings_id)\s*=~\s*["\']([^"\']+)["\']',
        text,
        flags=re.IGNORECASE,
    ):
        recognized = True
        field, pattern = match.group(1), match.group(2)
        target = model if "model" in field.lower() else name
        try:
            if re.search(pattern, target, flags=re.IGNORECASE) is None:
                return False
        except re.error:
            if pattern.lower() not in target:
                return False
    if recognized:
        return True
    if model and model in text.lower():
        return True
    if name and name in text.lower():
        return True
    return None


def _profile_compatible_with_machine(
    settings: Mapping[str, Any],
    identifiers: Mapping[str, str],
    machine_name: str,
    machine_model: str,
) -> bool:
    compatible = settings.get("compatible_printers")
    if isinstance(compatible, str):
        compatible = [compatible]
    if isinstance(compatible, (list, tuple)) and compatible:
        machine_names = {
            machine_name.lower(),
            machine_model.lower(),
            _compact(machine_name),
            _compact(machine_model),
        }
        for item in compatible:
            if not isinstance(item, str):
                continue
            text = item.strip()
            if not text:
                continue
            lowered = text.lower()
            if lowered in machine_names or _compact(text) in machine_names:
                return True
        return False
    condition = settings.get("compatible_printers_condition")
    if isinstance(condition, str) and condition.strip():
        matched = _compatibility_condition_matches(condition, identifiers)
        if matched is not None:
            return matched
        return False
    return True


def _machine_identifiers(entry: Mapping[str, Any], settings: Mapping[str, Any], model: str) -> Dict[str, str]:
    name = str(entry.get("name") or settings.get("name") or "")
    return {
        "name_lower": name.lower(),
        "name_compact": _compact(name),
        "model_lower": model.lower(),
        "model_compact": _compact(model),
        "stem_lower": str(entry.get("stem") or "").lower(),
    }


class _MachineSummary:
    def __init__(
        self,
        entry: Mapping[str, Any],
        settings: Mapping[str, Any],
        catalog: _ProfileCatalog,
    ) -> None:
        name = str(entry.get("name") or settings.get("name") or entry.get("stem"))
        model = _extract_model(settings, name)
        identifiers = _machine_identifiers(entry, settings, model)
        self.name = name
        self.model = model
        self.identifiers = identifiers
        self.settings = settings
        self.area = _extract_area(settings)
        self.volume = [
            _clean_number(float(self.area[2]) - float(self.area[0])),
            _clean_number(float(self.area[3]) - float(self.area[1])),
            _extract_height(settings),
        ]
        reach_raw = settings.get("wipe_tower_reach")
        if isinstance(reach_raw, (list, tuple)) and len(reach_raw) == 4:
            numbers = [_first_number(v) for v in reach_raw]
            if all(v is not None for v in numbers):
                self.reach = [_clean_number(v) for v in numbers]  # type: ignore[arg-type]
            else:
                self.reach = list(self.area)
        else:
            self.reach = list(self.area)
        self.nozzle = _extract_nozzle(settings)

        # Compatible processes and default selection.
        compatible_processes: List[Tuple[str, Dict[str, Any]]] = []
        for process_entry in catalog.entries["process"]:
            try:
                p_settings = catalog.resolve("process", process_entry["name"])
            except (KeyError, ValueError):
                continue
            if _profile_compatible_with_machine(
                p_settings, identifiers, name, model
            ):
                compatible_processes.append((process_entry["name"], p_settings))
        compatible_processes.sort(key=lambda item: item[0])
        self.processes = [item[0] for item in compatible_processes]
        default_process = _pick_default(
            [item[0] for item in compatible_processes],
            preferred=("0.20mm standard", "0.20 standard", "standard"),
        )
        self.process = default_process
        self.process_settings = next(
            (settings for pname, settings in compatible_processes if pname == default_process),
            {},
        )
        # Compatible filaments and default selection.
        compatible_filaments: List[Tuple[str, Dict[str, Any]]] = []
        for filament_entry in catalog.entries["filament"]:
            try:
                f_settings = catalog.resolve("filament", filament_entry["name"])
            except (KeyError, ValueError):
                continue
            if _profile_compatible_with_machine(
                f_settings, identifiers, name, model
            ):
                compatible_filaments.append((filament_entry["name"], f_settings))
        compatible_filaments.sort(key=lambda item: item[0])
        self.compatible_filaments = compatible_filaments
        default_filament = _pick_default(
            [item[0] for item in compatible_filaments],
            preferred=("pla basic", "pla"),
        )
        self.filament = default_filament

        # Wipe tower default: machine override, then default process, else center.
        tower_x = _first_number(settings.get("wipe_tower_x"))
        tower_y = _first_number(settings.get("wipe_tower_y"))
        if tower_x is None:
            tower_x = _first_number(self.process_settings.get("wipe_tower_x"))
        if tower_y is None:
            tower_y = _first_number(self.process_settings.get("wipe_tower_y"))
        if tower_x is None:
            tower_x = (float(self.area[0]) + float(self.area[2])) / 2.0
        if tower_y is None:
            tower_y = (float(self.area[1]) + float(self.area[3])) / 2.0
        self.tower = [_clean_number(tower_x), _clean_number(tower_y)]

    def to_public(self) -> Dict[str, Any]:
        return {
            "machine": self.name,
            "model": self.model,
            "nozzle": self.nozzle,
            "volume": self.volume,
            "area": self.area,
            "reach": self.reach,
            "tower": self.tower,
            "process": self.process,
            "processes": list(self.processes),
            "filament": self.filament,
        }


def _pick_default(names: Sequence[str], preferred: Sequence[str]) -> Optional[str]:
    if not names:
        return None
    for needle in preferred:
        for name in names:
            if needle in name.lower():
                return name
    return sorted(names)[0]


def _build_machine_summaries(catalog: _ProfileCatalog) -> Dict[str, _MachineSummary]:
    summaries: Dict[str, _MachineSummary] = {}
    for entry in catalog.entries["machine"]:
        try:
            settings = catalog.resolve("machine", entry["name"])
        except (KeyError, ValueError):
            continue
        summaries[entry["name"]] = _MachineSummary(entry, settings, catalog)
    return summaries


def list_profiles(
    roots: Optional[Sequence[Any]] = None,
    env: Mapping[str, str] | None = None,
) -> Dict[str, Any]:
    """Summarize discoverable Bambu Studio machine/process/filament profiles."""
    resolved_roots = _normalize_input_roots(roots, env)
    catalog = _ProfileCatalog(resolved_roots)
    summaries = _build_machine_summaries(catalog)
    machines = [
        summaries[name].to_public()
        for name in sorted(summaries)
    ]
    process_names = sorted(entry["name"] for entry in catalog.entries["process"])
    filament_names = sorted(entry["name"] for entry in catalog.entries["filament"])
    return {
        "available": bool(machines or process_names or filament_names),
        "roots": [str(root) for root in resolved_roots],
        "machines": machines,
        "processes": process_names,
        "filaments": filament_names,
    }


def _normalize_hex_color(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.lower().startswith("0x"):
        text = "#" + text[2:]
    if not text.startswith("#"):
        text = "#" + text
    body = text[1:]
    if len(body) >= 6:
        body = body[:6]
    if len(body) != 6 or any(ch not in "0123456789abcdefABCDEF" for ch in body):
        return None
    return "#" + body.upper()


def _rgb(color: str) -> Tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def _rgb_distance(a: str, b: str) -> float:
    ar, ag, ab = _rgb(a)
    br, bg, bb = _rgb(b)
    return ((ar - br) ** 2 + (ag - bg) ** 2 + (ab - bb) ** 2) ** 0.5


def _match_machine(catalog: _ProfileCatalog, requested: Any) -> _MachineSummary:
    if not isinstance(requested, str) or not requested.strip():
        raise ValueError("A printer machine name or shorthand is required.")
    raw = requested.strip()
    summaries = _build_machine_summaries(catalog)
    if not summaries:
        raise ValueError("No Bambu Lab machine profiles were found.")
    # Exact name/stem match.
    for entry in catalog.entries["machine"]:
        if entry["name"] == raw or entry["stem"] == raw:
            summary = summaries.get(entry["name"])
            if summary is not None:
                return summary
    lowered = raw.lower()
    for entry in catalog.entries["machine"]:
        if entry["name"].lower() == lowered or entry["stem"].lower() == lowered:
            summary = summaries.get(entry["name"])
            if summary is not None:
                return summary
    compact = _compact(raw)
    alias_tokens: List[str]
    if compact in ("a1mini", "mini"):
        alias_tokens = ["a1mini"]
    elif compact in ("a1p1sx1c", "a1p1s"):
        alias_tokens = ["a1", "p1s", "x1c"]
    elif compact == "a1":
        alias_tokens = ["a1"]
    elif compact in ("p1s", "p1p"):
        alias_tokens = ["p1s", "p1p"]
    elif compact in ("x1c", "x1carbon", "x1"):
        alias_tokens = ["x1c", "x1carbon", "x1"]
    elif compact == "h2d":
        alias_tokens = ["h2d"]
    else:
        alias_tokens = [compact]

    entries = sorted(
        summaries.values(),
        key=lambda summary: summary.name,
    )
    for token in alias_tokens:
        # Prefer an exact model match so "a1" never selects "a1 mini".
        for summary in entries:
            if _compact(summary.model) == token:
                return summary
        for summary in entries:
            if _compact(summary.name).startswith(token):
                return summary
        for summary in entries:
            if token in _compact(summary.name) or token in _compact(summary.model):
                return summary
    raise ValueError(f"Unknown Bambu Lab printer: {requested}")


def _resolve_filament_choice(
    catalog: _ProfileCatalog,
    summary: _MachineSummary,
    requested: Any,
) -> Tuple[str, Dict[str, Any]]:
    compatible = summary.compatible_filaments
    if requested is not None:
        wanted = str(requested).strip()
        if wanted:
            for entry in catalog.entries["filament"]:
                if entry["name"] == wanted or entry["stem"] == wanted:
                    return entry["name"], catalog.resolve("filament", entry["name"])
            lowered = wanted.lower()
            for name, _settings in compatible:
                if name.lower() == lowered:
                    return name, catalog.resolve("filament", name)
            for name, _settings in compatible:
                if lowered in name.lower():
                    return name, catalog.resolve("filament", name)
            for entry in catalog.entries["filament"]:
                if entry["name"].lower() == lowered or entry["stem"].lower() == lowered:
                    return entry["name"], catalog.resolve("filament", entry["name"])
            raise KeyError(f"Unknown filament profile: {requested}")
    if summary.filament is None:
        available = sorted(entry["name"] for entry in catalog.entries["filament"])
        if available:
            return available[0], catalog.resolve("filament", available[0])
        raise ValueError("No filament profile compatible with the selected printer was found.")
    return summary.filament, catalog.resolve("filament", summary.filament)


def _default_color_for_filament(settings: Mapping[str, Any]) -> str:
    value = settings.get("default_filament_colour")
    if isinstance(value, (list, tuple)) and value:
        value = value[0]
    normalized = _normalize_hex_color(value)
    return normalized or "#FFFFFF"


def _tray_color(tray: Mapping[str, Any]) -> Optional[str]:
    for key in ("color", "colour", "filament_colour", "hex"):
        normalized = _normalize_hex_color(tray.get(key))
        if normalized:
            return normalized
    return None


def _lookup_filament_by_tray_profile(
    catalog: _ProfileCatalog,
    summary: _MachineSummary,
    trays_entry: Mapping[str, Any],
) -> Optional[Tuple[str, Dict[str, Any]]]:
    profile_id = trays_entry.get("profile")
    if not isinstance(profile_id, str) or not profile_id.strip():
        profile_id = trays_entry.get("filament_id")
    if not isinstance(profile_id, str) or not profile_id.strip():
        return None
    wanted = profile_id.strip()
    candidates: List[Tuple[str, Dict[str, Any]]] = []
    for name, _settings in summary.compatible_filaments:
        candidates.append((name, catalog.resolve("filament", name)))
    for name, settings in candidates:
        filament_id = settings.get("filament_id")
        if isinstance(filament_id, str) and filament_id.strip() == wanted:
            return name, settings
    for name, settings in candidates:
        if name == wanted or name.lower() == wanted.lower():
            return name, settings
    return None


def resolve_profile_bundle(
    machine: str,
    process: Optional[str] = None,
    filament: Optional[str] = None,
    *,
    colors: Optional[Sequence[str]] = None,
    trays: Optional[Sequence[Mapping[str, Any]]] = None,
    single_spool: bool = False,
    roots: Optional[Sequence[Any]] = None,
    env: Mapping[str, str] | None = None,
) -> Dict[str, Any]:
    """Resolve a flattened machine/process/filament bundle for settling."""
    resolved_roots = _normalize_input_roots(roots, env)
    catalog = _ProfileCatalog(resolved_roots)
    summary = _match_machine(catalog, machine)
    machine_settings = catalog.resolve("machine", summary.name)

    # Resolve process profile.
    if process is not None and str(process).strip():
        wanted_process = str(process).strip()
        chosen_process = None
        for entry in catalog.entries["process"]:
            if entry["name"] == wanted_process or entry["stem"] == wanted_process:
                chosen_process = entry["name"]
                break
        if chosen_process is None:
            lowered = wanted_process.lower()
            for entry in catalog.entries["process"]:
                if entry["name"].lower() == lowered or entry["stem"].lower() == lowered:
                    chosen_process = entry["name"]
                    break
        if chosen_process is None:
            for candidate in summary.processes:
                if lowered in candidate.lower():
                    chosen_process = candidate
                    break
        if chosen_process is None:
            raise KeyError(f"Unknown process profile: {process}")
        process_name = chosen_process
        process_settings = catalog.resolve("process", process_name)
    else:
        if summary.process is None:
            available_processes = sorted(entry["name"] for entry in catalog.entries["process"])
            if not available_processes:
                raise ValueError("No process profile compatible with the selected printer was found.")
            process_name = available_processes[0]
        else:
            process_name = summary.process
        process_settings = catalog.resolve("process", process_name)

    default_filament_name, default_filament_settings = _resolve_filament_choice(
        catalog, summary, filament
    )

    raw_colors: List[str] = []
    if isinstance(colors, (list, tuple)):
        for color in colors:
            normalized = _normalize_hex_color(color)
            if normalized:
                raw_colors.append(normalized)

    parsed_trays: List[Dict[str, Any]] = []
    if isinstance(trays, (list, tuple)):
        for tray in trays:
            if not isinstance(tray, Mapping):
                continue
            color = _tray_color(tray)
            if color is None:
                continue
            parsed_trays.append({"raw": tray, "color": color})

    bundle_filaments: List[Dict[str, Any]] = []
    bundle_colors: List[str] = []

    def add_filament(
        profile_name: str,
        settings: Mapping[str, Any],
        color: Optional[str],
        tray: Optional[Mapping[str, Any]] = None,
    ) -> None:
        chosen_color = _normalize_hex_color(color) or _default_color_for_filament(settings)
        bundle_colors.append(chosen_color)
        bundle_filaments.append(
            {
                "name": profile_name,
                "settings": copy.deepcopy(dict(settings)),
                "color": chosen_color,
                "tray": copy.deepcopy(dict(tray)) if tray is not None else None,
            }
        )

    if single_spool:
        add_filament(
            default_filament_name,
            default_filament_settings,
            raw_colors[0] if raw_colors else None,
        )
    elif parsed_trays and raw_colors:
        for color in raw_colors:
            nearest = min(
                parsed_trays,
                key=lambda item: _rgb_distance(color, item["color"]),
            )
            if _rgb_distance(color, nearest["color"]) < 120:
                matched = _lookup_filament_by_tray_profile(
                    catalog, summary, nearest["raw"]
                )
                if matched is not None:
                    name, settings = matched
                    add_filament(name, settings, color, nearest["raw"])
                else:
                    add_filament(
                        default_filament_name,
                        default_filament_settings,
                        color,
                        nearest["raw"],
                    )
            else:
                add_filament(
                    default_filament_name,
                    default_filament_settings,
                    color,
                )
    elif parsed_trays and not raw_colors:
        add_filament(
            default_filament_name,
            default_filament_settings,
            parsed_trays[0]["color"],
            parsed_trays[0]["raw"],
        )
    elif not raw_colors or len(raw_colors) <= 1:
        add_filament(
            default_filament_name,
            default_filament_settings,
            raw_colors[0] if raw_colors else None,
        )
    else:
        for color in raw_colors:
            add_filament(default_filament_name, default_filament_settings, color)

    machine_public = summary.to_public()
    return {
        "machine": {
            **machine_public,
            "name": summary.name,
            "settings": copy.deepcopy(machine_settings),
        },
        "process": {
            "name": process_name,
            "settings": copy.deepcopy(process_settings),
        },
        "filaments": bundle_filaments,
        "colors": bundle_colors,
        "single_spool": bool(single_spool),
    }
