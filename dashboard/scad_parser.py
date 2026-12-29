"""Lossless top-level OpenSCAD Customizer parameter parser and rewriter."""

from __future__ import annotations

import bisect
import json
import math
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

_NAME_RE = re.compile(r"\$?[A-Za-z_][A-Za-z0-9_]*")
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
