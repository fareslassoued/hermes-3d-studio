"""Lossless top-level OpenSCAD Customizer parameter parser and rewriter."""

from __future__ import annotations

import bisect
import copy
import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

_NAME_RE = re.compile(r"\$?[A-Za-z_][A-Za-z0-9_]*")
_COLOR_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_COLOR_CALL_RE = re.compile(r"\bcolor\s*\(")
_COLOR_COMMENT_RE = re.compile(r"^\s*color\b", re.IGNORECASE)
_INCLUDE_USE_RE = re.compile(r"\b(?:include|use)\s*<[^>\n]*>")
_NUMBER_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_INT_RE = re.compile(r"^[+-]?\d+$")
_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
_PARAM_TOKEN_RE = re.compile(
    r"\b(min|max|step|unit|options|label|description|comment)\s*=\s*"
    r"(\"[^\"]*\"|'[^']*'|.+?)(?=\s+(?:min|max|step|unit|options|label|description|comment)\s*=|$)",
    re.IGNORECASE,
)


def _mask_comments(source: str) -> Tuple[str, List[Dict[str, Any]]]:
    chars = list(source)
    comments: List[Dict[str, Any]] = []
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        if ch == '"':
            i += 1
            while i < n:
                if source[i] == "\\":
                    i += 2
                    continue
                if source[i] == '"':
                    i += 1
                    break
                i += 1
            continue
        if ch == "/" and i + 1 < n and source[i + 1] == "/":
            start = i
            end = source.find("\n", i + 2)
            if end == -1:
                end = n
            comments.append(
                {"start": start, "end": end, "text": source[i + 2 : end], "kind": "line"}
            )
            for k in range(start, end):
                if chars[k] != "\n":
                    chars[k] = " "
            i = end
            continue
        if ch == "/" and i + 1 < n and source[i + 1] == "*":
            start = i
            found = source.find("*/", i + 2)
            if found == -1:
                end = n
                content_end = n
            else:
                end = found + 2
                content_end = found
            comments.append(
                {"start": start, "end": end, "text": source[i + 2 : content_end], "kind": "block"}
            )
            for k in range(start, end):
                if chars[k] != "\n":
                    chars[k] = " "
            i = end
            continue
        i += 1
    return "".join(chars), comments


def _mask_strings(code: str) -> str:
    """Replace string literal contents (including quotes) with spaces."""
    chars = list(code)
    i = 0
    n = len(code)
    while i < n:
        if code[i] == '"':
            start = i
            i += 1
            while i < n:
                if code[i] == "\\":
                    i += 2
                    continue
                if code[i] == '"':
                    i += 1
                    break
                i += 1
            for k in range(start, min(i, n)):
                if chars[k] not in "\r\n":
                    chars[k] = " "
            continue
        i += 1
    return "".join(chars)


def source_has_explicit_color(source: str) -> bool:
    """True when source calls the OpenSCAD ``color(...)`` module outside comments/strings."""
    if not isinstance(source, str):
        return False
    masked, _comments = _mask_comments(source)
    masked = _mask_strings(masked)
    return _COLOR_CALL_RE.search(masked) is not None


def _compute_depths(code: str) -> List[int]:
    n = len(code)
    depths = [0] * (n + 1)
    depth = 0
    in_string = False
    escaped = False
    for idx, ch in enumerate(code):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            depths[idx + 1] = depth
            continue
        if ch == '"':
            in_string = True
            depths[idx + 1] = depth
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        depths[idx + 1] = depth
    return depths


def _skip_string(code: str, start: int) -> int:
    n = len(code)
    i = start + 1
    while i < n:
        if code[i] == "\\":
            i += 2
            continue
        if code[i] == '"':
            return i + 1
        i += 1
    return n


def _find_matching_brace(code: str, depths: List[int], open_pos: int) -> int:
    n = len(code)
    depth_before = depths[open_pos]
    for q in range(open_pos + 1, n):
        if code[q] == "}" and depths[q + 1] == depth_before:
            return q
    return n


def _find_semicolon(code: str, start: int) -> int:
    n = len(code)
    i = start
    while i < n:
        ch = code[i]
        if ch == '"':
            i = _skip_string(code, i)
            continue
        if ch == ";":
            return i
        i += 1
    return n


def _parse_number(text: str) -> Optional[Any]:
    text = text.strip()
    if not _NUMBER_RE.fullmatch(text):
        return None
    if _INT_RE.fullmatch(text):
        try:
            return int(text)
        except ValueError:
            return None
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _parse_string_literal(raw: str) -> Optional[str]:
    if len(raw) < 2 or raw[0] != '"' or raw[-1] != '"':
        return None
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, str):
            return parsed
    except Exception:
        pass
    inner = raw[1:-1]
    escapes = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "/": "/"}
    return re.sub(r"\\(.)", lambda m: escapes.get(m.group(1), m.group(1)), inner)


def _parse_literal(raw: str) -> Optional[Tuple[Any, str]]:
    if not raw:
        return None
    number = _parse_number(raw)
    if number is not None:
        return number, "number"
    if raw == "true":
        return True, "boolean"
    if raw == "false":
        return False, "boolean"
    if raw.startswith('"') and raw.endswith('"'):
        value = _parse_string_literal(raw)
        if value is not None:
            return value, "string"
    return None


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    return value


def _split_options(value: str) -> List[str]:
    cleaned = _unquote(value)
    parts = re.split(r"[,|]", cleaned)
    return [part.strip() for part in parts if part.strip()]


def _section_name(comment: Dict[str, Any], depth: int) -> Optional[str]:
    if comment["kind"] != "block" or depth != 0:
        return None
    match = _SECTION_RE.match(comment["text"])
    if not match:
        return None
    return match.group(1).strip()


def _is_section_comment(comment: Dict[str, Any]) -> bool:
    return comment["kind"] == "block" and _SECTION_RE.match(comment["text"]) is not None


def _parse_hints(comment_texts: Iterable[str]) -> Dict[str, Any]:
    hints: Dict[str, Any] = {
        "min": None,
        "max": None,
        "step": None,
        "unit": None,
        "options": None,
        "comment": None,
    }
    descriptions: List[str] = []

    for raw_text in comment_texts:
        text = raw_text.strip()
        if not text:
            continue
        bracket = _SECTION_RE.match(text)
        if bracket:
            content = bracket.group(1).strip()
            if "," in content:
                options = _split_options(content)
                if options:
                    hints["options"] = options
            elif ":" in content:
                parts = [part.strip() for part in content.split(":")]
                numbers = [_parse_number(part) for part in parts]
                if all(num is not None for num in numbers):
                    if len(numbers) == 2:
                        hints["min"], hints["max"] = numbers[0], numbers[1]
                    elif len(numbers) == 3:
                        hints["min"], hints["step"], hints["max"] = (
                            numbers[0],
                            numbers[1],
                            numbers[2],
                        )
            elif content:
                hints["options"] = [content]
            continue

        lower = text.lower()
        param_idx = lower.find("@param")
        if param_idx != -1:
            before = text[:param_idx].strip(" \t-:;,")
            after = text[param_idx + len("@param") :].strip()
            matches = list(_PARAM_TOKEN_RE.finditer(after))
            for match in matches:
                key = match.group(1).lower()
                value_text = match.group(2).strip().rstrip(",;")
                if key in ("min", "max", "step"):
                    number = _parse_number(value_text)
                    if number is not None:
                        hints[key] = number
                elif key == "unit":
                    hints["unit"] = _unquote(value_text)
                elif key == "options":
                    options = _split_options(value_text)
                    if options:
                        hints["options"] = options
                elif key in ("label", "description", "comment"):
                    desc = _unquote(value_text).strip()
                    if desc:
                        descriptions.append(desc)
            residual = _PARAM_TOKEN_RE.sub("", after).strip(" \t-:;,")
            if before:
                descriptions.append(before)
            if residual:
                descriptions.append(residual)
            continue

        descriptions.append(text)

    if descriptions:
        hints["comment"] = " ".join(descriptions).strip() or None
    return hints


def parse_parameters(source: str) -> List[Dict[str, Any]]:
    """Parse top-level literal OpenSCAD assignments with Customizer hints."""
    if not isinstance(source, str):
        raise TypeError("source must be a string")

    code, comments = _mask_comments(source)
    depths = _compute_depths(code)
    section_events: List[Tuple[int, str]] = []
    for comment in comments:
        name = _section_name(comment, depths[comment["start"]])
        if name is not None:
            section_events.append((comment["start"], name))
    section_positions = [pos for pos, _name in section_events]

    def section_at(position: int) -> Optional[str]:
        idx = bisect.bisect_right(section_positions, position) - 1
        if idx < 0:
            return None
        return section_events[idx][1]

    params: List[Dict[str, Any]] = []
    n = len(code)
    i = 0
    stmt_start = True

    while i < n:
        ch = code[i]
        if ch.isspace():
            i += 1
            continue
        if ch == ";":
            i += 1
            stmt_start = True
            continue
        if ch == "{":
            close = _find_matching_brace(code, depths, i)
            i = close + 1
            stmt_start = True
            continue
        if ch == "}":
            i += 1
            stmt_start = True
            continue
        if ch == '"':
            i = _skip_string(code, i)
            stmt_start = False
            continue

        if stmt_start:
            inc = _INCLUDE_USE_RE.match(code, i)
            if inc:
                i = inc.end()
                stmt_start = True
                continue
            stmt_start = False
            match = _NAME_RE.match(code, i)
            if match:
                name = match.group(0)
                j = match.end()
                k = j
                while k < n and code[k].isspace():
                    k += 1
                if k < n and code[k] == "=" and (k + 1 >= n or code[k + 1] != "="):
                    semi = _find_semicolon(code, k + 1)
                    value_start = k + 1
                    while value_start < semi and code[value_start].isspace():
                        value_start += 1
                    value_end = semi
                    while value_end > value_start and code[value_end - 1].isspace():
                        value_end -= 1
                    raw_value = code[value_start:value_end]
                    parsed = _parse_literal(raw_value)
                    if parsed is not None:
                        value, value_type = parsed
                        section = section_at(i)
                        if not (section and section.lower() == "hidden"):
                            line_end = code.find("\n", semi)
                            if line_end == -1:
                                line_end = n
                            trailing_texts = [
                                c["text"]
                                for c in comments
                                if c["start"] >= value_end
                                and c["start"] < line_end
                                and not _is_section_comment(c)
                            ]
                            hints = _parse_hints(trailing_texts)
                            if value_type == "string" and (
                                _COLOR_HEX_RE.fullmatch(value)
                                or any(
                                    _COLOR_COMMENT_RE.search(text or "")
                                    for text in trailing_texts
                                )
                            ):
                                value_type = "color"
                            params.append(
                                {
                                    "name": name,
                                    "value": value,
                                    "type": value_type,
                                    "section": section,
                                    "comment": hints["comment"],
                                    "min": hints["min"],
                                    "max": hints["max"],
                                    "step": hints["step"],
                                    "unit": hints["unit"],
                                    "options": hints["options"],
                                    "value_start": value_start,
                                    "value_end": value_end,
                                }
                            )
                    i = semi + 1 if semi < n else n
                    stmt_start = True
                    continue
                i = j
                stmt_start = False
                continue
            stmt_start = False
        i += 1

    return params


def serialize_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Parameter value must be finite")
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    raise ValueError("Unsupported parameter value type")


_serialize_value = serialize_value


def rewrite_parameters(source: str, updates: Mapping[str, Any]) -> Tuple[str, List[str]]:
    """Rewrite only matched top-level literal spans, preserving all other bytes."""
    if not isinstance(source, str):
        raise TypeError("source must be a string")
    if not isinstance(updates, Mapping):
        raise TypeError("updates must be a mapping")
    params = parse_parameters(source)
    edits: List[Tuple[int, int, str]] = []
    changed: List[str] = []
    for param in params:
        name = param["name"]
        if name not in updates:
            continue
        serialized = _serialize_value(updates[name])
        edits.append((param["value_start"], param["value_end"], serialized))
        changed.append(name)
    result = source
    for start, end, replacement in sorted(edits, key=lambda item: item[0], reverse=True):
        result = result[:start] + replacement + result[end:]
    return result, changed


def public_parameters(params: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Strip internal rewrite offsets from parameters for JSON responses."""
    public: List[Dict[str, Any]] = []
    for param in params:
        public.append({key: value for key, value in param.items() if key not in ("value_start", "value_end")})
    return public


# ── OpenSCAD native param enrichment ────────────────────────────────────────


def _normalize_number(value: Any) -> Optional[Any]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    if isinstance(value, int):
        return value
    if number.is_integer():
        return int(number)
    return number


def _native_param_entries(native_param_json: Any) -> Dict[str, Dict[str, Any]]:
    entries: List[Any] = []
    if isinstance(native_param_json, dict):
        if isinstance(native_param_json.get("parameters"), list):
            entries = native_param_json["parameters"]
        else:
            # Tolerate a simple mapping of name -> parameter metadata.
            entries = [
                dict(meta, name=key)
                for key, meta in native_param_json.items()
                if isinstance(meta, dict)
            ]
    elif isinstance(native_param_json, list):
        entries = native_param_json
    indexed: Dict[str, Dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if isinstance(name, str) and name:
            indexed[name] = entry
    return indexed


def _native_text(entry: Mapping[str, Any]) -> Optional[str]:
    for key in ("caption", "description", "comment", "label"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _native_options(entry: Mapping[str, Any]) -> Optional[List[Dict[str, Any]]]:
    raw = entry.get("options")
    if not isinstance(raw, list):
        return None
    options: List[Dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict):
            value = item.get("value", item.get("name"))
            name = item.get("name", value)
            options.append({"name": str(name), "value": value})
        else:
            options.append({"name": str(item), "value": item})
    return options or None


def merge_customizer_params(
    native_param_json: Optional[Dict[str, Any]],
    source: str,
) -> List[Dict[str, Any]]:
    """Merge lossless parser hints with OpenSCAD ``--export-format param`` JSON.

    The parser's value spans, ``unit``, ``@param`` hints, and ``$fn`` metadata
    always win; native metadata only fills gaps (caption/description, section,
    min/max/step, options, and vector/color types).
    """
    parsed = parse_parameters(source)
    if not native_param_json:
        return parsed
    native = _native_param_entries(native_param_json)
    if not native:
        return parsed

    merged: List[Dict[str, Any]] = []
    seen = set()
    for original in parsed:
        param = dict(original)
        seen.add(param["name"])
        entry = native.get(param["name"])
        if entry is not None:
            if param.get("comment") is None:
                text = _native_text(entry)
                if text:
                    param["comment"] = text
            if param.get("section") is None:
                group = entry.get("group")
                if isinstance(group, str) and group.strip():
                    param["section"] = group.strip()
            for key in ("min", "max", "step"):
                if param.get(key) is None and key in entry:
                    number = _normalize_number(entry.get(key))
                    if number is not None:
                        param[key] = number
            if param.get("unit") is None:
                unit = entry.get("unit")
                if isinstance(unit, str) and unit.strip():
                    param["unit"] = unit.strip()
            if param.get("options") is None:
                options = _native_options(entry)
                if options:
                    param["options"] = options
            native_type = entry.get("type")
            if isinstance(native_type, str):
                lowered = native_type.strip().lower()
                if lowered in ("color", "vector") and param.get("type") != lowered:
                    param["type"] = lowered
                elif (
                    lowered == "color"
                    and isinstance(param.get("value"), str)
                    and _COLOR_HEX_RE.fullmatch(param["value"])
                ):
                    param["type"] = "color"
        merged.append(param)

    # Include vector/color literals that the lossless rewrite parser skips.
    for name, entry in native.items():
        if name in seen:
            continue
        initial = entry.get("initial")
        native_type = entry.get("type")
        lowered = native_type.strip().lower() if isinstance(native_type, str) else ""
        is_vector = lowered == "vector" or isinstance(initial, list)
        is_color = lowered == "color" or (
            isinstance(initial, str) and _COLOR_HEX_RE.fullmatch(initial) is not None
        )
        if not (is_vector or is_color):
            continue
        param = {
            "name": name,
            "value": copy.deepcopy(initial),
            "type": "vector" if is_vector else "color",
            "section": entry.get("group") if isinstance(entry.get("group"), str) else None,
            "comment": _native_text(entry),
            "min": _normalize_number(entry.get("min")),
            "max": _normalize_number(entry.get("max")),
            "step": _normalize_number(entry.get("step")),
            "unit": entry.get("unit") if isinstance(entry.get("unit"), str) else None,
            "options": _native_options(entry),
            "value_start": None,
            "value_end": None,
        }
        merged.append(param)
    return merged


# ── OpenSCAD-compatible <design>.json parameter presets ─────────────────────

_PRESET_NAME_MAX = 128


def validate_preset_name(name: Any) -> str:
    """Validate an OpenSCAD parameter set name used as a JSON object key."""
    if not isinstance(name, str):
        raise ValueError("Preset name must be a string.")
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("Preset name must not be empty.")
    if len(cleaned) > _PRESET_NAME_MAX:
        raise ValueError(f"Preset name must be at most {_PRESET_NAME_MAX} characters.")
    if "\x00" in cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValueError("Preset name contains invalid characters.")
    if any(ord(ch) < 32 for ch in cleaned):
        raise ValueError("Preset name contains control characters.")
    return cleaned


def _preset_document(path: Any) -> Dict[str, Any]:
    target = Path(path)
    if not target.exists():
        return {"fileFormatVersion": "1", "parameterSets": {}}
    if not target.is_file():
        raise ValueError("Parameter preset file is not a regular file.")
    try:
        raw = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"Unable to read parameter presets: {exc}")
    if not raw.strip():
        return {"fileFormatVersion": "1", "parameterSets": {}}
    try:
        doc = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Parameter preset file could not be parsed: {exc}")
    if not isinstance(doc, dict):
        raise ValueError("Parameter preset file must contain a JSON object.")
    sets = doc.get("parameterSets")
    if sets is not None and not isinstance(sets, dict):
        raise ValueError("parameterSets must be a JSON object.")
    return doc


def _atomic_write_json(path: Any, document: Dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def read_parameter_sets(path: Any) -> Dict[str, Dict[str, Any]]:
    """Read OpenSCAD ``parameterSets`` from a design JSON file."""
    doc = _preset_document(path)
    sets = doc.get("parameterSets")
    if not isinstance(sets, dict):
        return {}
    result: Dict[str, Dict[str, Any]] = {}
    for name, params in sets.items():
        if isinstance(name, str) and isinstance(params, dict):
            result[name] = copy.deepcopy(params)
    return result


def save_parameter_set(
    path: Any,
    name: Any,
    params: Mapping[str, Any],
) -> Dict[str, Dict[str, Any]]:
    """Atomically upsert a parameter set, preserving unrelated top-level keys."""
    preset_name = validate_preset_name(name)
    if not isinstance(params, Mapping):
        raise ValueError("Preset parameters must be a JSON object.")
    cleaned: Dict[str, Any] = {}
    for key, value in params.items():
        if not isinstance(key, str) or not key:
            raise ValueError("Preset parameter names must be non-empty strings.")
        cleaned[key] = copy.deepcopy(value)
    # Validate JSON-serializability (rejects NaN/inf and unsupported objects).
    try:
        json.dumps(cleaned, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Preset parameters are not JSON-serializable: {exc}")

    doc = _preset_document(path)
    sets = doc.get("parameterSets")
    if not isinstance(sets, dict):
        sets = {}
    sets[preset_name] = cleaned
    doc["parameterSets"] = sets
    if not isinstance(doc.get("fileFormatVersion"), str) or not doc["fileFormatVersion"]:
        doc["fileFormatVersion"] = "1"
    _atomic_write_json(path, doc)
    return copy.deepcopy(sets)


def delete_parameter_set(path: Any, name: Any) -> Dict[str, Dict[str, Any]]:
    """Atomically remove a parameter set, preserving unrelated top-level keys."""
    preset_name = validate_preset_name(name)
    doc = _preset_document(path)
    sets = doc.get("parameterSets")
    if not isinstance(sets, dict) or preset_name not in sets:
        raise KeyError(preset_name)
    del sets[preset_name]
    doc["parameterSets"] = sets
    if not isinstance(doc.get("fileFormatVersion"), str) or not doc["fileFormatVersion"]:
        doc["fileFormatVersion"] = "1"
    _atomic_write_json(path, doc)
    return copy.deepcopy(sets)
