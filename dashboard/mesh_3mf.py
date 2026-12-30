"""Pure-stdlib STL / 3MF mesh analysis, unpacking, painting, and settling.

All geometry handling stays in bytes/lists of plain Python values so the
gateway can unpack OpenSCAD's ``.3mf`` export without third-party libraries and
derive binary STL bytes for legacy routes.
"""

from __future__ import annotations

import base64
import copy
import io
import json
import math
import re
import shutil
import struct
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

DEFAULT_3MF_COLOR = "#F9D72C"
DEFAULT_3MF_CUT_COLOR = "#9DCB51"
DEFAULT_3MF_COLORS = frozenset({DEFAULT_3MF_COLOR, DEFAULT_3MF_CUT_COLOR})
DEFAULT_STL_COLOR = "#C0C0C0"
MAX_ZIP_ENTRY_BYTES = 128 * 1024 * 1024
MAX_ZIP_TOTAL_BYTES = 256 * 1024 * 1024
_ZIP_CHUNK_BYTES = 64 * 1024


def _read_zip_member(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    total_state: List[int],
) -> bytes:
    """Read a ZIP member with strict streaming entry and total size caps."""
    if info.file_size > MAX_ZIP_ENTRY_BYTES:
        raise ValueError("3MF archive exceeds maximum decompressed size.")
    chunks: List[bytes] = []
    entry_read = 0
    try:
        with archive.open(info, "r") as handle:
            while True:
                chunk = handle.read(_ZIP_CHUNK_BYTES)
                if not chunk:
                    break
                entry_read += len(chunk)
                total_state[0] += len(chunk)
                if entry_read > MAX_ZIP_ENTRY_BYTES or total_state[0] > MAX_ZIP_TOTAL_BYTES:
                    raise ValueError("3MF archive exceeds maximum decompressed size.")
                chunks.append(chunk)
    except ValueError:
        raise
    except (KeyError, zipfile.BadZipFile, OSError):
        raise ValueError("invalid_3mf")
    return b"".join(chunks)

_NUM = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_VERTEX_RE = re.compile(
    rf"\bvertex\s+({_NUM})\s+({_NUM})\s+({_NUM})",
    re.IGNORECASE,
)

_CORE_NS = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
_PROD_NS = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"
_BAMBU_NS = "http://schemas.bambulab.com/package/2021"
_BAMBU_VERSION = "02.00.00.00"
_BAMBU_APPLICATION = f"BambuStudio-{_BAMBU_VERSION}"

for _prefix, _uri in (
    ("", _CORE_NS),
    ("p", _PROD_NS),
    ("BambuStudio", _BAMBU_NS),
):
    try:
        ET.register_namespace(_prefix, _uri)
    except Exception:
        pass


def _serialize_3mf_model(root: ET.Element) -> bytes:
    """Serialize a 3MF model XML element, retaining xmlns:BambuStudio."""
    xml_text = ET.tostring(root, encoding="utf-8", xml_declaration=True).decode("utf-8")
    if "xmlns:BambuStudio=" not in xml_text:
        model_start = xml_text.find("<model ")
        if model_start == -1:
            model_start = xml_text.find("<model>")
        if model_start != -1:
            model_end = xml_text.find(">", model_start)
            if model_end != -1:
                xml_text = (
                    xml_text[:model_end]
                    + f' xmlns:BambuStudio="{_BAMBU_NS}"'
                    + xml_text[model_end:]
                )
    return xml_text.encode("utf-8")


# ── STL parsing / analysis ──────────────────────────────────────────────────


def _parse_binary_stl(
    data: bytes,
    strict_size: bool = True,
) -> Optional[List[Tuple[Tuple[float, float, float], ...]]]:
    if len(data) < 84:
        return None
    count = struct.unpack_from("<I", data, 80)[0]
    if count == 0:
        return None
    expected = 84 + count * 50
    if strict_size and expected != len(data):
        return None
    if not strict_size and expected > len(data):
        return None
    triangles: List[Tuple[Tuple[float, float, float], ...]] = []
    unpack = struct.Struct("<12fH").unpack_from
    offset = 84
    try:
        for _ in range(count):
            values = unpack(data, offset)
            v1 = (float(values[3]), float(values[4]), float(values[5]))
            v2 = (float(values[6]), float(values[7]), float(values[8]))
            v3 = (float(values[9]), float(values[10]), float(values[11]))
            triangles.append((v1, v2, v3))
            offset += 50
    except struct.error:
        return None
    return triangles


def _parse_ascii_stl(
    data: bytes,
) -> Optional[List[Tuple[Tuple[float, float, float], ...]]]:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1", errors="ignore")
    matches = _VERTEX_RE.findall(text)
    if not matches or len(matches) % 3 != 0:
        return None
    if "facet" not in text.lower() and "solid" not in text.lower():
        return None
    triangles = []
    for i in range(0, len(matches), 3):
        tri = tuple(
            (float(matches[j][0]), float(matches[j][1]), float(matches[j][2]))
            for j in (i, i + 1, i + 2)
        )
        triangles.append(tri)  # type: ignore[arg-type]
    return triangles


def _stl_triangles(data: bytes) -> List[Tuple[Tuple[float, float, float], ...]]:
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError("invalid_stl")
    raw = bytes(data)
    if not raw:
        raise ValueError("empty_stl")
    triangles = _parse_binary_stl(raw)
    if triangles is None:
        triangles = _parse_ascii_stl(raw)
    if triangles is None:
        triangles = _parse_binary_stl(raw, strict_size=False)
        if triangles is None:
            raise ValueError("invalid_stl")
    if not triangles:
        raise ValueError("empty_stl")
    return triangles


def _quantize(point: Tuple[float, float, float]) -> Tuple[float, float, float]:
    return (
        round(float(point[0]), 4),
        round(float(point[1]), 4),
        round(float(point[2]), 4),
    )


def _metrics_from_triangles(
    triangles: Sequence[Tuple[Tuple[float, float, float], ...]]
) -> Dict[str, Any]:
    if not triangles:
        raise ValueError("empty_stl")
    min_v = [math.inf, math.inf, math.inf]
    max_v = [-math.inf, -math.inf, -math.inf]
    volume_sum = 0.0
    directed: Dict[
        Tuple[Tuple[float, float, float], Tuple[float, float, float]], int
    ] = {}

    for tri in triangles:
        a, b, c = tri
        for p in tri:
            for axis in range(3):
                value = float(p[axis])
                if value < min_v[axis]:
                    min_v[axis] = value
                if value > max_v[axis]:
                    max_v[axis] = value
        volume_sum += (
            a[0] * (b[1] * c[2] - b[2] * c[1])
            - a[1] * (b[0] * c[2] - b[2] * c[0])
            + a[2] * (b[0] * c[1] - b[1] * c[0])
        ) / 6.0
        qa, qb, qc = _quantize(a), _quantize(b), _quantize(c)
        for edge in ((qa, qb), (qb, qc), (qc, qa)):
            directed[edge] = directed.get(edge, 0) + 1

    watertight = bool(directed) and all(
        count == 1 and directed.get((edge[1], edge[0]), 0) == 1
        for edge, count in directed.items()
    )
    size = [max_v[i] - min_v[i] for i in range(3)]
    return {
        "bbox": {
            "min": [round(v, 6) for v in min_v],
            "max": [round(v, 6) for v in max_v],
            "size": [round(v, 6) for v in size],
        },
        "volume": abs(volume_sum),
        "triangles": len(triangles),
        "watertight": watertight,
    }


def _triangles_from_mesh(mesh: Mapping[str, Any]) -> List[Tuple[Tuple[float, float, float], ...]]:
    verts = mesh.get("verts") or []
    tris = mesh.get("tris") or []
    triangles: List[Tuple[Tuple[float, float, float], ...]] = []
    for i in range(0, len(tris) - 2, 3):
        i0, i1, i2 = int(tris[i]), int(tris[i + 1]), int(tris[i + 2])
        try:
            a = (float(verts[i0 * 3]), float(verts[i0 * 3 + 1]), float(verts[i0 * 3 + 2]))
            b = (float(verts[i1 * 3]), float(verts[i1 * 3 + 1]), float(verts[i1 * 3 + 2]))
            c = (float(verts[i2 * 3]), float(verts[i2 * 3 + 1]), float(verts[i2 * 3 + 2]))
        except (IndexError, ValueError, TypeError):
            raise ValueError("invalid_mesh")
        triangles.append((a, b, c))
    return triangles


# ── 3MF parsing ─────────────────────────────────────────────────────────────


def _local(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.rsplit("}", 1)[-1]
    return tag


def _local_attr(elem: ET.Element, name: str) -> Optional[str]:
    if name in elem.attrib:
        return elem.attrib[name]
    for key, value in elem.attrib.items():
        if _local(key) == name:
            return value
    return None


def _normalize_hex(raw: Any) -> Optional[str]:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if not text.startswith("#"):
        text = "#" + text
    body = text[1:]
    # 3MF display colors are #RRGGBB or #RRGGBBAA.
    if len(body) > 6:
        body = body[:6]
    if len(body) != 6 or any(ch not in "0123456789abcdefABCDEF" for ch in body):
        return None
    return "#" + body.upper()


def _parse_transform(text: Optional[str]) -> Tuple[float, ...]:
    identity = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0)
    if not text:
        return identity
    parts = text.replace(",", " ").split()
    if len(parts) != 12:
        return identity
    try:
        values = tuple(float(p) for p in parts)
    except ValueError:
        return identity
    if not all(math.isfinite(v) for v in values):
        return identity
    return values


def _mat_mul(a: Sequence[float], b: Sequence[float]) -> Tuple[float, ...]:
    """Compose row-vector affine transforms: apply *a* then *b*."""
    a00, a01, a02, a10, a11, a12, a20, a21, a22, a30, a31, a32 = a
    b00, b01, b02, b10, b11, b12, b20, b21, b22, b30, b31, b32 = b
    return (
        a00 * b00 + a01 * b10 + a02 * b20,
        a00 * b01 + a01 * b11 + a02 * b21,
        a00 * b02 + a01 * b12 + a02 * b22,
        a10 * b00 + a11 * b10 + a12 * b20,
        a10 * b01 + a11 * b11 + a12 * b21,
        a10 * b02 + a11 * b12 + a12 * b22,
        a20 * b00 + a21 * b10 + a22 * b20,
        a20 * b01 + a21 * b11 + a22 * b21,
        a20 * b02 + a21 * b12 + a22 * b22,
        a30 * b00 + a31 * b10 + a32 * b20 + b30,
        a30 * b01 + a31 * b11 + a32 * b21 + b31,
        a30 * b02 + a31 * b12 + a32 * b22 + b32,
    )


def _apply_transform(matrix: Sequence[float], x: float, y: float, z: float) -> Tuple[float, float, float]:
    return (
        x * matrix[0] + y * matrix[3] + z * matrix[6] + matrix[9],
        x * matrix[1] + y * matrix[4] + z * matrix[7] + matrix[10],
        x * matrix[2] + y * matrix[5] + z * matrix[8] + matrix[11],
    )


class _ModelFile:
    def __init__(self, path: str) -> None:
        self.path = path
        self.colors: Dict[str, List[Optional[str]]] = {}
        self.objects: Dict[str, Dict[str, Any]] = {}
        self.build_items: List[Dict[str, Any]] = []


def _parse_model_xml(path: str, data: bytes) -> _ModelFile:
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"invalid_3mf: {exc}")
    model = _ModelFile(path)
    resources_elem = None
    build_elem = None
    for child in list(root):
        local = _local(child.tag)
        if local == "resources":
            resources_elem = child
        elif local == "build":
            build_elem = child
    if resources_elem is not None:
        for res in list(resources_elem):
            local = _local(res.tag)
            rid = _local_attr(res, "id")
            if local == "basematerials" and rid is not None:
                colors: List[Optional[str]] = []
                for base in list(res):
                    if _local(base.tag) != "base":
                        continue
                    colors.append(_normalize_hex(_local_attr(base, "displaycolor")))
                model.colors[rid] = colors
            elif local == "colorgroup" and rid is not None:
                colors = []
                for color_elem in list(res):
                    if _local(color_elem.tag) != "color":
                        continue
                    colors.append(_normalize_hex(_local_attr(color_elem, "color")))
                model.colors[rid] = colors
            elif local == "object" and rid is not None:
                obj: Dict[str, Any] = {
                    "id": rid,
                    "pid": _local_attr(res, "pid"),
                    "pindex": _local_attr(res, "pindex"),
                    "verts": [],
                    "tris": [],
                    "components": [],
                }
                mesh_elem = None
                comps_elem = None
                for child in list(res):
                    child_local = _local(child.tag)
                    if child_local == "mesh":
                        mesh_elem = child
                    elif child_local == "components":
                        comps_elem = child
                if mesh_elem is not None:
                    verts_elem = None
                    tris_elem = None
                    for child in list(mesh_elem):
                        child_local = _local(child.tag)
                        if child_local == "vertices":
                            verts_elem = child
                        elif child_local == "triangles":
                            tris_elem = child
                    if verts_elem is not None:
                        for vertex in list(verts_elem):
                            if _local(vertex.tag) != "vertex":
                                continue
                            try:
                                obj["verts"].append(
                                    (
                                        float(_local_attr(vertex, "x") or 0.0),
                                        float(_local_attr(vertex, "y") or 0.0),
                                        float(_local_attr(vertex, "z") or 0.0),
                                    )
                                )
                            except ValueError:
                                raise ValueError("invalid_3mf")
                    if tris_elem is not None:
                        for triangle in list(tris_elem):
                            if _local(triangle.tag) != "triangle":
                                continue
                            try:
                                v1 = int(_local_attr(triangle, "v1") or 0)
                                v2 = int(_local_attr(triangle, "v2") or 0)
                                v3 = int(_local_attr(triangle, "v3") or 0)
                            except ValueError:
                                raise ValueError("invalid_3mf")
                            p1_raw = _local_attr(triangle, "p1")
                            try:
                                p1 = int(p1_raw) if p1_raw is not None else None
                            except ValueError:
                                p1 = None
                            obj["tris"].append((v1, v2, v3, _local_attr(triangle, "pid"), p1))
                if comps_elem is not None:
                    for component in list(comps_elem):
                        if _local(component.tag) != "component":
                            continue
                        obj["components"].append(
                            {
                                "objectid": _local_attr(component, "objectid"),
                                "path": _local_attr(component, "path"),
                                "transform": _parse_transform(
                                    _local_attr(component, "transform")
                                ),
                            }
                        )
                model.objects[rid] = obj
    if build_elem is not None:
        for item in list(build_elem):
            if _local(item.tag) != "item":
                continue
            model.build_items.append(
                {
                    "objectid": _local_attr(item, "objectid"),
                    "path": _local_attr(item, "path"),
                    "transform": _parse_transform(_local_attr(item, "transform")),
                }
            )
    return model


def _normalize_zip_path(path: str) -> str:
    normalized = str(path).replace("\\", "/").lstrip("/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def _read_3mf_models(data: bytes) -> Dict[str, _ModelFile]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError):
        raise ValueError("invalid_3mf")
    with archive:
        model_names = [
            name
            for name in archive.namelist()
            if name.lower().endswith(".model") and not name.endswith("/")
        ]
        if not model_names:
            raise ValueError("invalid_3mf")
        models: Dict[str, _ModelFile] = {}
        lower_map: Dict[str, str] = {}
        total_state = [0]
        for actual in sorted(model_names):
            norm = _normalize_zip_path(actual)
            raw = _read_zip_member(archive, archive.getinfo(actual), total_state)
            parsed = _parse_model_xml(norm, raw)
            models[norm] = parsed
            lower_map[norm.lower()] = norm
        # Attach canonical-case lookup helper on the dict via a sentinel key.
        models["__lower__"] = lower_map  # type: ignore[assignment]
        return models


def _lookup_model(models: Dict[str, _ModelFile], path: Optional[str], fallback: str) -> _ModelFile:
    lower_map: Dict[str, str] = models.get("__lower__", {})  # type: ignore[assignment]
    if path:
        norm = _normalize_zip_path(path)
        if norm in models:
            return models[norm]
        actual = lower_map.get(norm.lower())
        if actual:
            return models[actual]
    if fallback in models:
        return models[fallback]
    actual = lower_map.get(fallback.lower())
    if actual:
        return models[actual]
    raise ValueError(f"invalid_3mf: missing model {path or fallback}")


def _pick_root_model_path(models: Dict[str, _ModelFile]) -> str:
    lower_map: Dict[str, str] = models.get("__lower__", {})  # type: ignore[assignment]
    if "3d/3dmodel.model" in lower_map:
        return lower_map["3d/3dmodel.model"]
    candidates = [
        key
        for key in models
        if key != "__lower__" and not key.lower().startswith("3d/objects/")
    ]
    if not candidates:
        candidates = [key for key in models if key != "__lower__"]
    for candidate in sorted(candidates):
        if models[candidate].build_items:
            return candidate
    return sorted(candidates)[0]


def _resolve_color(
    model: _ModelFile,
    pid: Optional[str],
    pindex: Optional[int],
) -> Optional[str]:
    if pid is None:
        return None
    colors = model.colors.get(str(pid))
    if colors is None:
        # ids may be normalized numeric strings
        for key, value in model.colors.items():
            if str(key) == str(pid):
                colors = value
                break
    if not colors:
        return None
    index = pindex if isinstance(pindex, int) and pindex >= 0 else 0
    if index >= len(colors):
        return None
    color = colors[index]
    return color if color else None


def read_3mf(data: bytes) -> Dict[str, Any]:
    """Parse a 3MF archive into flat vertices, triangle indices, and colors."""
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError("invalid_3mf")
    raw = bytes(data)
    if not raw:
        raise ValueError("empty_3mf")
    models = _read_3mf_models(raw)
    root_path = _pick_root_model_path(models)
    verts: List[float] = []
    tris: List[int] = []
    colors: List[str] = []

    def emit_object(
        model: _ModelFile,
        object_id: str,
        transform: Sequence[float],
        stack: Tuple[Tuple[str, str], ...],
    ) -> None:
        key = (model.path, str(object_id))
        if key in stack:
            raise ValueError("invalid_3mf: cyclic component reference")
        obj = model.objects.get(str(object_id))
        if obj is None:
            for oid, candidate in model.objects.items():
                if str(oid) == str(object_id):
                    obj = candidate
                    break
        if obj is None:
            raise ValueError(f"invalid_3mf: missing object {object_id}")
        next_stack = stack + (key,)
        if obj.get("verts") and obj.get("tris"):
            local_verts = obj["verts"]
            base = len(verts) // 3
            for x, y, z in local_verts:
                tx, ty, tz = _apply_transform(transform, x, y, z)
                verts.extend((tx, ty, tz))
            obj_pid = obj.get("pid")
            obj_pindex_raw = obj.get("pindex")
            try:
                obj_pindex = int(obj_pindex_raw) if obj_pindex_raw is not None else 0
            except ValueError:
                obj_pindex = 0
            for v1, v2, v3, tri_pid, tri_p1 in obj["tris"]:
                if not (0 <= v1 < len(local_verts) and 0 <= v2 < len(local_verts) and 0 <= v3 < len(local_verts)):
                    raise ValueError("invalid_3mf")
                tris.extend((base + v1, base + v2, base + v3))
                if tri_pid is not None:
                    pid = tri_pid
                    pindex = tri_p1 if tri_p1 is not None else 0
                elif obj_pid is not None:
                    pid = obj_pid
                    pindex = tri_p1 if tri_p1 is not None else obj_pindex
                else:
                    pid = None
                    pindex = None
                color = _resolve_color(model, pid, pindex)
                colors.append(color or DEFAULT_3MF_COLOR)
        for component in obj.get("components") or []:
            target_path = component.get("path")
            target_model = _lookup_model(models, target_path, model.path)
            child_transform = _mat_mul(component.get("transform") or _parse_transform(None), transform)
            emit_object(
                target_model,
                str(component.get("objectid")),
                child_transform,
                next_stack,
            )

    root_model = models[root_path]
    if root_model.build_items:
        for item in root_model.build_items:
            object_id = item.get("objectid")
            if object_id is None:
                continue
            target_path = item.get("path")
            target_model = _lookup_model(models, target_path, root_path)
            emit_object(
                target_model,
                str(object_id),
                item.get("transform") or _parse_transform(None),
                (),
            )
    else:
        for oid, obj in sorted(root_model.objects.items(), key=lambda kv: str(kv[0])):
            if obj.get("components") or obj.get("tris"):
                emit_object(root_model, oid, _parse_transform(None), ())

    if not tris:
        raise ValueError("empty_3mf")
    return {"verts": verts, "tris": tris, "colors": colors}


def read_stl(data: bytes) -> Dict[str, Any]:
    """Parse STL bytes into flat vertices, sequential triangle indices, and colors."""
    triangles = _stl_triangles(data)
    verts: List[float] = []
    tris: List[int] = []
    colors: List[str] = []
    next_index = 0
    for tri in triangles:
        for x, y, z in tri:
            verts.extend((float(x), float(y), float(z)))
        tris.extend((next_index, next_index + 1, next_index + 2))
        next_index += 3
        colors.append(DEFAULT_STL_COLOR)
    return {"verts": verts, "tris": tris, "colors": colors}


def analyze_mesh(data: bytes, fmt: str = "stl") -> Dict[str, Any]:
    """Analyze STL or 3MF mesh bytes for bbox, volume, triangles, and topology."""
    normalized = (
        fmt.strip().lower().lstrip(".")
        if isinstance(fmt, str) and fmt.strip()
        else "stl"
    )
    if normalized.endswith("stl"):
        normalized = "stl"
    elif normalized.endswith("3mf"):
        normalized = "3mf"
    raw_peek = ""
    if isinstance(data, (bytes, bytearray)):
        raw_peek = bytes(data[:4])
    if normalized in ("3mf", "model") or (normalized == "stl" and raw_peek == b"PK\x03\x04"):
        mesh = read_3mf(data)
        return _metrics_from_triangles(_triangles_from_mesh(mesh))
    if normalized == "stl":
        return _metrics_from_triangles(_stl_triangles(data))
    raise ValueError(f"unsupported_mesh_format: {fmt}")


# ── 3MF unpacking / STL writing ─────────────────────────────────────────────


def _triangle_area(tri: Tuple[Tuple[float, float, float], ...]) -> float:
    a, b, c = tri
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    cx = uy * vz - uz * vy
    cy = uz * vx - ux * vz
    cz = ux * vy - uy * vx
    return 0.5 * math.sqrt(cx * cx + cy * cy + cz * cz)


def _rgb_distance(a: str, b: str) -> float:
    ar, ag, ab = int(a[1:3], 16), int(a[3:5], 16), int(a[5:7], 16)
    br, bg, bb = int(b[1:3], 16), int(b[3:5], 16), int(b[5:7], 16)
    return math.sqrt((ar - br) ** 2 + (ag - bg) ** 2 + (ab - bb) ** 2)


def _nearest_color(color: str, kept: Sequence[str]) -> str:
    return min(kept, key=lambda candidate: _rgb_distance(color, candidate))


def _encode_preview_parts(
    mesh: Mapping[str, Any],
    remapped_colors: Sequence[str],
    ordered_colors: Sequence[str],
    stats: Mapping[str, Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    verts = mesh.get("verts") or []
    tris = mesh.get("tris") or []
    parts: List[Dict[str, Any]] = []
    for index, color in enumerate(ordered_colors):
        positions: List[float] = []
        indices: List[int] = []
        vertex_map: Dict[int, int] = {}
        tri_count = min(len(tris) // 3, len(remapped_colors))
        for t_idx in range(tri_count):
            if remapped_colors[t_idx] != color:
                continue
            for offset in range(3):
                original_index = int(tris[t_idx * 3 + offset])
                new_index = vertex_map.get(original_index)
                if new_index is None:
                    new_index = len(positions) // 3
                    vertex_map[original_index] = new_index
                    base = original_index * 3
                    positions.extend(
                        (
                            float(verts[base]),
                            float(verts[base + 1]),
                            float(verts[base + 2]),
                        )
                    )
                indices.append(new_index)
        if not indices:
            continue
        positions_bytes = struct.pack(f"<{len(positions)}f", *positions)
        indices_bytes = struct.pack(f"<{len(indices)}I", *indices)
        stats_entry = stats.get(color, {})
        parts.append(
            {
                "name": f"Color {index + 1}",
                "color": color,
                "filament": index + 1,
                "triangles": int(stats_entry.get("triangles", len(indices) // 3)),
                "area": round(float(stats_entry.get("area", 0.0)), 6),
                "positions_b64": base64.b64encode(positions_bytes).decode("ascii"),
                "indices_b64": base64.b64encode(indices_bytes).decode("ascii"),
            }
        )
    return parts


def unpack_3mf(
    data: bytes,
    *,
    source_has_color: bool = False,
    max_filaments: int = 9,
) -> Dict[str, Any]:
    """Unpack a 3MF export into metrics, palette, preview parts, and raw mesh."""
    mesh = read_3mf(data)
    triangles = _triangles_from_mesh(mesh)
    metrics = _metrics_from_triangles(triangles)
    colors = [str(c).upper() for c in mesh.get("colors") or []]
    if len(colors) < len(triangles):
        colors.extend([DEFAULT_3MF_COLOR] * (len(triangles) - len(colors)))
    colors = colors[: len(triangles)]
    if (
        not source_has_color
        and colors
        and all(color in DEFAULT_3MF_COLORS for color in colors)
    ):
        colors = [DEFAULT_3MF_COLOR] * len(colors)
    mesh = {"verts": mesh["verts"], "tris": mesh["tris"], "colors": colors}

    stats: Dict[str, Dict[str, float]] = {}
    triangle_areas: List[float] = []
    for tri, color in zip(triangles, colors):
        area = _triangle_area(tri)
        triangle_areas.append(area)
        entry = stats.setdefault(color, {"area": 0.0, "triangles": 0})
        entry["area"] += area
        entry["triangles"] += 1

    ranked = sorted(stats.items(), key=lambda item: item[1]["area"], reverse=True)
    try:
        limit = int(max_filaments)
    except (TypeError, ValueError):
        limit = 9
    limit = max(1, limit)
    kept_colors = [color for color, _ in ranked[:limit]]
    mapping: Dict[str, str] = {}
    for color in kept_colors:
        mapping[color] = color
    for color, _entry in ranked[limit:]:
        mapping[color] = _nearest_color(color, kept_colors)

    final_stats: Dict[str, Dict[str, Any]] = {
        color: {"area": 0.0, "triangles": 0} for color in kept_colors
    }
    remapped_colors: List[str] = []
    for color, area in zip(colors, triangle_areas):
        target = mapping.get(color, color)
        if target not in final_stats:
            target = kept_colors[0]
            mapping[color] = target
        final_stats[target]["area"] += area
        final_stats[target]["triangles"] += 1
        remapped_colors.append(target)

    raw_palette = [
        {
            "name": f"Color {index + 1}",
            "color": color,
            "filament": index + 1,
            "triangles": int(final_stats[color]["triangles"]),
            "area": round(float(final_stats[color]["area"]), 6),
        }
        for index, color in enumerate(kept_colors)
    ]
    monochrome = (
        len(raw_palette) == 1
        and raw_palette[0]["color"] == DEFAULT_3MF_COLOR
        and not source_has_color
    )
    preview_parts = _encode_preview_parts(mesh, remapped_colors, kept_colors, final_stats)
    return {
        "bbox": metrics["bbox"],
        "volume": metrics["volume"],
        "triangles": metrics["triangles"],
        "watertight": metrics["watertight"],
        "metrics": metrics,
        "palette": [] if monochrome else raw_palette,
        "monochrome": monochrome,
        "preview_parts": preview_parts,
        "mesh": mesh,
    }


def _normalize_vec(a: Tuple[float, float, float], b: Tuple[float, float, float], c: Tuple[float, float, float]) -> Tuple[float, float, float]:
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    length = math.sqrt(nx * nx + ny * ny + nz * nz)
    if length <= 1e-12:
        return 0.0, 0.0, 0.0
    return nx / length, ny / length, nz / length


def mesh_to_binary_stl(mesh: Mapping[str, Any]) -> bytes:
    """Write valid binary STL bytes from flat mesh verts/tris with unit normals."""
    verts = mesh.get("verts") or []
    tris = mesh.get("tris") or []
    count = len(tris) // 3
    header = b"solid hermes-3d-studio".ljust(80, b" ")
    out = bytearray(header)
    out += struct.pack("<I", count)
    for index in range(count):
        try:
            i0, i1, i2 = int(tris[index * 3]), int(tris[index * 3 + 1]), int(tris[index * 3 + 2])
            a = (float(verts[i0 * 3]), float(verts[i0 * 3 + 1]), float(verts[i0 * 3 + 2]))
            b = (float(verts[i1 * 3]), float(verts[i1 * 3 + 1]), float(verts[i1 * 3 + 2]))
            c = (float(verts[i2 * 3]), float(verts[i2 * 3 + 1]), float(verts[i2 * 3 + 2]))
        except (IndexError, ValueError, TypeError):
            raise ValueError("invalid_mesh")
        nx, ny, nz = _normalize_vec(a, b, c)
        out += struct.pack("<12fH", nx, ny, nz, *a, *b, *c, 0)
    return bytes(out)


# ── Slicer markers ──────────────────────────────────────────────────────────


def _is_number(value: Any) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
    )


def _parse_marker_payload(candidate: str) -> Tuple[bool, Any]:
    try:
        return True, json.loads(candidate)
    except Exception:
        pass
    try:
        return True, json.loads("[" + candidate + "]")
    except Exception:
        return False, None


def parse_slicer_markers(echoes: Iterable[str]) -> Dict[str, Any]:
    """Parse ``3d:``/``pi:`` slicer directives out of OpenSCAD ECHO lines."""
    plates: Optional[Dict[str, Any]] = None
    solid_regions: List[Tuple[float, float, float, float]] = []
    user_echo: List[str] = []
    marker_tags = ("3d:plates", "pi:plates", "3d:solid", "pi:solid")
    if isinstance(echoes, str):
        echoes = [echoes]

    for raw in echoes or []:
        if raw is None:
            continue
        for line in str(raw).splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.upper().startswith("ECHO:"):
                stripped = stripped[5:].strip()
            if not stripped:
                continue
            ok, parsed = _parse_marker_payload(stripped)
            tag = None
            if ok and isinstance(parsed, list) and parsed and isinstance(parsed[0], str):
                if parsed[0] in marker_tags:
                    tag = parsed[0]
            if tag is None:
                if any(marker in stripped for marker in marker_tags):
                    raise ValueError("Malformed slicer marker")
                user_echo.append(stripped)
                continue
            if tag in ("3d:plates", "pi:plates"):
                if len(parsed) != 4:
                    raise ValueError("Malformed multi-plate marker")
                key = parsed[1]
                count = parsed[2]
                current = parsed[3]
                if not isinstance(key, str) or not key.strip():
                    raise ValueError("Malformed multi-plate marker: missing parameter name")
                if (
                    isinstance(count, bool)
                    or not isinstance(count, int)
                    or isinstance(current, bool)
                    or not isinstance(current, int)
                ):
                    raise ValueError("Malformed multi-plate marker: count/current must be integers")
                if not (1 <= current <= count <= 16):
                    raise ValueError("Malformed multi-plate marker: plate range out of bounds")
                plates = {"param": key, "count": count, "current": current}
            else:
                if len(parsed) != 2 or not isinstance(parsed[1], list) or len(parsed[1]) != 4:
                    raise ValueError("Malformed solid-infilled region marker")
                values = parsed[1]
                if not all(_is_number(value) for value in values):
                    raise ValueError("Malformed solid region: values must be finite numbers")
                xmin, ymin, xmax, ymax = (float(v) for v in values)
                if not (xmin < xmax and ymin < ymax):
                    raise ValueError("Malformed solid region: bounds must be increasing")
                solid_regions.append((xmin, ymin, xmax, ymax))

    marker_notes: List[str] = []
    if plates is not None:
        marker_notes.append(f"Multi-plate: Plate {plates['current']}/{plates['count']}")
    if solid_regions:
        marker_notes.append(f"Solid infill: {len(solid_regions)} region(s)")
    return {
        "plates": plates,
        "solid_regions": solid_regions,
        "user_echo": user_echo,
        "marker_notes": marker_notes,
    }


def paint_code(filament_index: int) -> str:
    """Bambu TriangleSelector hex paint code for a 1-based extruder index."""
    n = int(filament_index)
    if n <= 0:
        raise ValueError("filament_index must be >= 1")
    if n < 3:
        return f"{n << 2:X}"
    return f"{n - 3:X}C"


# ── 3MF project writer ──────────────────────────────────────────────────────


def _fmt_num(value: float) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite coordinate")
    if number == 0:
        return "0"
    return format(number, ".9g")


def _fmt_transform(matrix: Sequence[float]) -> str:
    return " ".join(_fmt_num(v) for v in matrix)


def _plate_grid(count: int, index: int) -> Tuple[int, int]:
    if count <= 1:
        return 0, 0
    cols = max(1, int(math.ceil(math.sqrt(count))))
    return index % cols, index // cols


def _tri_xy(points: Sequence[Tuple[float, float, float]]) -> List[Tuple[float, float]]:
    return [(p[0], p[1]) for p in points]


def _point_in_rect(x: float, y: float, rect: Tuple[float, float, float, float]) -> bool:
    xmin, ymin, xmax, ymax = rect
    return xmin <= x <= xmax and ymin <= y <= ymax


def _triangle_rect_relation(
    tri: Tuple[Tuple[float, float, float], ...],
    rect: Tuple[float, float, float, float],
) -> str:
    """Return ``inside``, ``crossing``, or ``outside`` for XY rect vs triangle."""
    xmin, ymin, xmax, ymax = rect
    pts = _tri_xy(tri)
    inside_flags = [_point_in_rect(x, y, rect) for x, y in pts]
    if all(inside_flags):
        return "inside"
    if any(inside_flags):
        return "crossing"

    # No vertex is inside; test strict interior overlap using SAT.
    tri_min_x = min(p[0] for p in pts)
    tri_max_x = max(p[0] for p in pts)
    tri_min_y = min(p[1] for p in pts)
    tri_max_y = max(p[1] for p in pts)
    if (
        tri_max_x <= xmin
        or tri_min_x >= xmax
        or tri_max_y <= ymin
        or tri_min_y >= ymax
    ):
        return "outside"

    rect_pts = [(xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)]
    axes: List[Tuple[float, float]] = [(1.0, 0.0), (0.0, 1.0)]
    for i in range(3):
        p1 = pts[i]
        p2 = pts[(i + 1) % 3]
        dx = p2[0] - p1[0]
        dy = p2[1] - p1[1]
        if abs(dx) <= 1e-12 and abs(dy) <= 1e-12:
            continue
        axes.append((-dy, dx))
    for ax, ay in axes:
        tri_proj = [p[0] * ax + p[1] * ay for p in pts]
        rect_proj = [p[0] * ax + p[1] * ay for p in rect_pts]
        if max(tri_proj) <= min(rect_proj) or max(rect_proj) <= min(tri_proj):
            return "outside"
    return "crossing"


def _part_mesh(
    verts: Sequence[float],
    tris: Sequence[int],
    triangle_indices: Sequence[int],
    transform: Tuple[float, float, float, float, float, float] | None = None,
) -> Dict[str, Any]:
    out_verts: List[float] = []
    out_tris: List[int] = []
    remap: Dict[int, int] = {}
    for tri_index in triangle_indices:
        for offset in range(3):
            original = int(tris[tri_index * 3 + offset])
            mapped = remap.get(original)
            if mapped is None:
                mapped = len(out_verts) // 3
                remap[original] = mapped
                x = float(verts[original * 3])
                y = float(verts[original * 3 + 1])
                z = float(verts[original * 3 + 2])
                if transform is not None:
                    x -= transform[0]
                    y -= transform[1]
                    z -= transform[2]
                out_verts.extend((x, y, z))
            out_tris.append(mapped)
    return {"verts": out_verts, "tris": out_tris}


def _filament_for_color(
    color: str,
    palette: Sequence[Mapping[str, Any]],
    mapping: Optional[Mapping[str, Any]],
    monochrome: bool,
) -> int:
    if monochrome:
        return 1
    normalized = str(color).upper()
    palette_by_color: Dict[str, int] = {}
    palette_by_name: Dict[str, int] = {}
    for index, entry in enumerate(palette or []):
        if not isinstance(entry, Mapping):
            continue
        entry_color = str(entry.get("color", "")).upper()
        try:
            filament = int(entry.get("filament", index + 1))
        except (TypeError, ValueError):
            filament = index + 1
        if filament < 1:
            filament = index + 1
        if entry_color.startswith("#") and len(entry_color) == 7:
            palette_by_color[entry_color] = filament
        name = entry.get("name")
        if isinstance(name, str) and name:
            palette_by_name[name] = filament

    if isinstance(mapping, Mapping) and mapping:
        mapping_upper = {str(k).upper(): v for k, v in mapping.items()}
        value = mapping_upper.get(normalized)
        if value is not None:
            if isinstance(value, bool):
                return 1 if value else 1
            if isinstance(value, (int, float)):
                candidate = int(value)
                if candidate >= 1:
                    return candidate
            elif isinstance(value, str):
                text = value.strip()
                if text.isdigit():
                    candidate = int(text)
                    if candidate >= 1:
                        return candidate
                upper_val = text.upper()
                if upper_val in palette_by_color:
                    return palette_by_color[upper_val]
                if text in palette_by_name:
                    return palette_by_name[text]
    if normalized in palette_by_color:
        return palette_by_color[normalized]
    return 1


def _cube_mesh(size: float) -> Dict[str, Any]:
    s = float(size)
    verts = [
        0.0, 0.0, 0.0,
        s, 0.0, 0.0,
        s, s, 0.0,
        0.0, s, 0.0,
        0.0, 0.0, s,
        s, 0.0, s,
        s, s, s,
        0.0, s, s,
    ]
    faces = [
        (0, 3, 2), (0, 2, 1),
        (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4),
        (3, 7, 6), (3, 6, 2),
        (0, 4, 7), (0, 7, 3),
        (1, 2, 6), (1, 6, 5),
    ]
    tris: List[int] = []
    for a, b, c in faces:
        tris.extend((a, b, c))
    return {"verts": verts, "tris": tris, "colors": [DEFAULT_3MF_COLOR] * len(faces)}


def _build_model_settings(
    name: str,
    plates_meta: Sequence[Mapping[str, Any]],
) -> bytes:
    root = ET.Element("config")
    single = len(plates_meta) == 1
    for plate_index, plate_entry in enumerate(plates_meta):
        wrapper_id = str(plate_entry["wrapper_id"])
        parts = plate_entry["parts"]
        label = str(name) if single else f"Plate {plate_index + 1}"
        object_elem = ET.SubElement(root, "object", {"id": wrapper_id})
        ET.SubElement(
            object_elem,
            "metadata",
            {"key": "name", "value": label},
        )
        ET.SubElement(object_elem, "metadata", {"key": "extruder", "value": "1"})
        for part in parts:
            part_id = str(part["id"])
            part_elem = ET.SubElement(
                object_elem,
                "part",
                {"id": part_id, "subtype": "normal_part"},
            )
            ET.SubElement(
                part_elem,
                "metadata",
                {"key": "name", "value": part.get("name", f"part_{part_id}")},
            )
            ET.SubElement(
                part_elem,
                "metadata",
                {"key": "matrix", "value": "1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"},
            )
            ET.SubElement(
                part_elem,
                "metadata",
                {"key": "extruder", "value": str(part.get("extruder", 1))},
            )
            if part.get("solid"):
                ET.SubElement(
                    part_elem,
                    "metadata",
                    {"key": "sparse_infill_density", "value": "100%"},
                )
                ET.SubElement(
                    part_elem,
                    "metadata",
                    {"key": "sparse_infill_pattern", "value": "zig-zag"},
                )
    for plate_index, plate_entry in enumerate(plates_meta):
        wrapper_id = str(plate_entry["wrapper_id"])
        plater_name = "" if single else f"Plate {plate_index + 1}"
        plate_elem = ET.SubElement(root, "plate")
        ET.SubElement(plate_elem, "metadata", {"key": "plater_id", "value": str(plate_index + 1)})
        ET.SubElement(plate_elem, "metadata", {"key": "plater_name", "value": plater_name})
        ET.SubElement(plate_elem, "metadata", {"key": "locked", "value": "false"})
        instance_elem = ET.SubElement(plate_elem, "model_instance")
        ET.SubElement(instance_elem, "metadata", {"key": "object_id", "value": wrapper_id})
        ET.SubElement(instance_elem, "metadata", {"key": "instance_id", "value": "0"})
        ET.SubElement(instance_elem, "metadata", {"key": "identify_id", "value": str(plate_index + 1)})
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def build_bambu_3mf(
    plates: Sequence[Mapping[str, Any]],
    *,
    palette: Sequence[Mapping[str, Any]],
    mapping: Mapping[str, Any],
    monochrome: bool,
    name: str,
    bed_size: Tuple[float, float] = (256.0, 256.0),
) -> bytes:
    """Build a raw painted multi-plate Bambu 3MF archive."""
    if not isinstance(plates, (list, tuple)) or not plates:
        raise ValueError("At least one plate is required")
    if len(plates) > 16:
        raise ValueError("At most 16 plates are supported")
    if (
        not isinstance(bed_size, (list, tuple))
        or len(bed_size) != 2
        or float(bed_size[0]) <= 0
        or float(bed_size[1]) <= 0
    ):
        raise ValueError("Invalid bed_size")
    bed_w, bed_h = float(bed_size[0]), float(bed_size[1])

    entries: Dict[str, bytes] = {}
    root_resources = ET.Element("resources")
    build_elem = ET.Element("build")
    build_elem.set(f"{{{_PROD_NS}}}UUID", str(uuid.uuid4()))
    root_model = ET.Element(
        "model",
        {
            "unit": "millimeter",
            "xml:lang": "en-US",
            "xmlns": _CORE_NS,
            "requiredextensions": "p",
        },
    )
    ET.SubElement(root_model, "metadata", {"name": "Application"}).text = _BAMBU_APPLICATION
    ET.SubElement(root_model, "metadata", {"name": "BambuStudio:3mfVersion"}).text = "1"
    ET.SubElement(root_model, "metadata", {"name": "Title"}).text = str(name)

    plates_meta: List[Dict[str, Any]] = []
    rels_parts: List[Tuple[str, str]] = []
    id_offset = 0

    for plate_index, plate in enumerate(plates):
        if not isinstance(plate, Mapping):
            raise ValueError("Each plate must be a mapping")
        mesh = plate.get("mesh")
        if not isinstance(mesh, Mapping):
            raise ValueError("Each plate must include a mesh")
        raw_verts = [float(v) for v in (mesh.get("verts") or [])]
        raw_tris = [int(v) for v in (mesh.get("tris") or [])]
        colors = [str(c).upper() for c in (mesh.get("colors") or [])]
        tri_count = len(raw_tris) // 3
        if len(raw_verts) % 3 != 0 or len(raw_tris) % 3 != 0:
            raise ValueError("Invalid plate mesh")
        if tri_count == 0:
            raise ValueError("Plate mesh contains no triangles")
        if len(colors) < tri_count:
            colors.extend([DEFAULT_3MF_COLOR] * (tri_count - len(colors)))
        colors = colors[:tri_count]

        # Classify triangles before centering: solid regions are model-space.
        solid_regions_raw = plate.get("solid_regions") or []
        solid_regions: List[Tuple[float, float, float, float]] = []
        for region in solid_regions_raw:
            if not isinstance(region, (list, tuple)) or len(region) != 4:
                raise ValueError("Invalid solid region")
            xmin, ymin, xmax, ymax = (float(v) for v in region)
            if not all(math.isfinite(v) for v in (xmin, ymin, xmax, ymax)) or not (
                xmin < xmax and ymin < ymax
            ):
                raise ValueError("Invalid solid region bounds")
            solid_regions.append((xmin, ymin, xmax, ymax))

        def tri_points(tri_index: int) -> Tuple[Tuple[float, float, float], ...]:
            pts = []
            for offset in range(3):
                vi = raw_tris[tri_index * 3 + offset]
                pts.append(
                    (
                        raw_verts[vi * 3],
                        raw_verts[vi * 3 + 1],
                        raw_verts[vi * 3 + 2],
                    )
                )
            return tuple(pts)  # type: ignore[return-value]

        if solid_regions:
            region_tris: List[List[int]] = [[] for _ in solid_regions]
            main_tris: List[int] = []
            for t_index in range(tri_count):
                pts = tri_points(t_index)
                relation = "outside"
                hit_region = None
                for r_index, rect in enumerate(solid_regions):
                    rel = _triangle_rect_relation(pts, rect)
                    if rel == "inside":
                        hit_region = r_index
                        relation = "inside"
                        break
                    if rel == "crossing":
                        relation = "crossing"
                if relation == "crossing":
                    raise ValueError("Triangle crosses a solid region boundary")
                if hit_region is not None:
                    region_tris[hit_region].append(t_index)
                else:
                    main_tris.append(t_index)
            for r_index, region in enumerate(solid_regions):
                if not region_tris[r_index]:
                    raise ValueError("Solid region contains no pieces")
            grouped_parts: List[Tuple[List[int], bool]] = []
            if main_tris:
                grouped_parts.append((main_tris, False))
            for tris_for_region in region_tris:
                grouped_parts.append((tris_for_region, True))
        else:
            grouped_parts = [(list(range(tri_count)), False)]

        min_x = min(raw_verts[0::3])
        max_x = max(raw_verts[0::3])
        min_y = min(raw_verts[1::3])
        max_y = max(raw_verts[1::3])
        min_z = min(raw_verts[2::3])
        offset = ((min_x + max_x) / 2.0, (min_y + max_y) / 2.0, min_z)

        object_model = ET.Element(
            "model",
            {
                "unit": "millimeter",
                "xml:lang": "en-US",
                "xmlns": _CORE_NS,
                "requiredextensions": "p",
            },
        )
        ET.SubElement(object_model, "metadata", {"name": "BambuStudio:3mfVersion"}).text = "1"
        resources_elem = ET.SubElement(object_model, "resources")
        ET.SubElement(object_model, "build")
        plate_parts_meta: List[Dict[str, Any]] = []
        object_file_path = f"/3D/Objects/object_{plate_index + 1}.model"
        wrapper_id_num = id_offset + 2
        wrapper_id = str(wrapper_id_num)
        wrapper = ET.SubElement(
            root_resources,
            "object",
            {"id": wrapper_id, "type": "model"},
        )
        wrapper.set(f"{{{_PROD_NS}}}UUID", str(uuid.uuid4()))
        components_elem = ET.SubElement(wrapper, "components")

        for part_idx, (part_tri_indices, is_solid) in enumerate(grouped_parts):
            part_id_num = id_offset + (part_idx + 2 if part_idx > 0 else 1)
            part_id = str(part_id_num)
            part_number = part_idx + 1
            part_extruder = (
                1
                if monochrome or not is_solid or not part_tri_indices
                else _filament_for_color(
                    colors[part_tri_indices[0]], palette, mapping, False
                )
            )
            part = _part_mesh(raw_verts, raw_tris, part_tri_indices, offset)
            obj_elem = ET.SubElement(
                resources_elem,
                "object",
                {"id": part_id, "type": "model"},
            )
            obj_elem.set(f"{{{_PROD_NS}}}UUID", str(uuid.uuid4()))
            mesh_elem = ET.SubElement(obj_elem, "mesh")
            verts_elem = ET.SubElement(mesh_elem, "vertices")
            part_verts = part["verts"]
            for vi in range(len(part_verts) // 3):
                ET.SubElement(
                    verts_elem,
                    "vertex",
                    {
                        "x": _fmt_num(part_verts[vi * 3]),
                        "y": _fmt_num(part_verts[vi * 3 + 1]),
                        "z": _fmt_num(part_verts[vi * 3 + 2]),
                    },
                )
            tris_elem = ET.SubElement(mesh_elem, "triangles")
            part_tris = part["tris"]
            for local_index, original_tri_index in enumerate(part_tri_indices):
                filament = _filament_for_color(
                    colors[original_tri_index], palette, mapping, bool(monochrome)
                )
                attrs = {
                    "v1": str(part_tris[local_index * 3]),
                    "v2": str(part_tris[local_index * 3 + 1]),
                    "v3": str(part_tris[local_index * 3 + 2]),
                }
                if not monochrome and filament != part_extruder:
                    attrs["paint_color"] = paint_code(filament)
                ET.SubElement(tris_elem, "triangle", attrs)
            component = ET.SubElement(
                components_elem,
                "component",
                {
                    "objectid": part_id,
                    "transform": "1 0 0 0 1 0 0 0 1 0 0 0",
                },
            )
            component.set(f"{{{_PROD_NS}}}path", object_file_path)
            component.set(f"{{{_PROD_NS}}}UUID", str(uuid.uuid4()))
            plate_parts_meta.append(
                {
                    "id": part_id_num,
                    "solid": bool(is_solid),
                    "extruder": int(part_extruder),
                    "name": f"{name}{'_solid_' + str(part_number) if is_solid else ''}",
                }
            )
        id_offset += len(grouped_parts) + 1
        plates_meta.append({"wrapper_id": wrapper_id_num, "parts": plate_parts_meta})
        entries[f"3D/Objects/object_{plate_index + 1}.model"] = _serialize_3mf_model(
            object_model
        )
        rels_parts.append(
            (f"rId{plate_index + 1}", f"/3D/Objects/object_{plate_index + 1}.model")
        )

        col, row = _plate_grid(len(plates), plate_index)
        tx = bed_w * (0.5 + 1.2 * col)
        ty = bed_h * (0.5 - 1.2 * row)
        item = ET.SubElement(
            build_elem,
            "item",
            {
                "objectid": wrapper_id,
                "transform": _fmt_transform((1, 0, 0, 0, 1, 0, 0, 0, 1, tx, ty, 0)),
                "printable": "1",
            },
        )
        item.set(f"{{{_PROD_NS}}}UUID", str(uuid.uuid4()))

    root_model.append(root_resources)
    root_model.append(build_elem)
    entries["3D/3dmodel.model"] = _serialize_3mf_model(root_model)
    entries["Metadata/model_settings.config"] = _build_model_settings(name, plates_meta)

    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
        '<Default Extension="png" ContentType="image/png"/>'
        '<Default Extension="config" ContentType="text/xml"/>'
        "</Types>"
    )
    entries["[Content_Types].xml"] = content_types.encode("utf-8")

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Target="/3D/3dmodel.model" Id="rel0" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
        "</Relationships>"
    )
    entries["_rels/.rels"] = root_rels.encode("utf-8")

    rel_items = "".join(
        f'<Relationship Target="{target}" Id="{rid}" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
        for rid, target in rels_parts
    )
    model_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{rel_items}"
        "</Relationships>"
    )
    entries["3D/_rels/3dmodel.model.rels"] = model_rels.encode("utf-8")

    return _write_zip(entries)


def _write_zip(entries: Mapping[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def _read_zip(data: bytes) -> Tuple[List[str], Dict[str, bytes]]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError):
        raise ValueError("invalid_3mf")
    with archive:
        order: List[str] = []
        entries: Dict[str, bytes] = {}
        total_state = [0]
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = info.filename
            order.append(name)
            entries[name] = _read_zip_member(archive, info, total_state)
        return order, entries


# ── Settling ────────────────────────────────────────────────────────────────


def _entry_settings(entry: Any, ignore: Iterable[str] = ()) -> Dict[str, Any]:
    if not isinstance(entry, Mapping):
        return {}
    if isinstance(entry.get("settings"), Mapping):
        return copy.deepcopy(dict(entry["settings"]))
    if isinstance(entry.get("profile"), Mapping):
        return copy.deepcopy(dict(entry["profile"]))
    ignored = set(ignore)
    return {
        str(key): copy.deepcopy(value)
        for key, value in entry.items()
        if key not in ignored and key not in ("settings", "profile")
    }


def _bundle_sections(bundle: Mapping[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any], List[Dict[str, Any]]]:
    machine_entry = bundle.get("machine") if isinstance(bundle.get("machine"), Mapping) else {}
    machine_settings = _entry_settings(
        machine_entry,
        ignore=("name", "model", "nozzle", "volume", "area", "reach", "tower"),
    )
    process_entry = bundle.get("process") if isinstance(bundle.get("process"), Mapping) else {}
    process_settings = _entry_settings(process_entry, ignore=("name",))
    raw_filaments = bundle.get("filaments")
    if not isinstance(raw_filaments, list):
        if isinstance(bundle.get("filament"), list):
            raw_filaments = bundle["filament"]
        elif isinstance(bundle.get("filament"), Mapping):
            raw_filaments = [bundle["filament"]]
        else:
            raw_filaments = []
    filaments: List[Dict[str, Any]] = []
    for entry in raw_filaments:
        if not isinstance(entry, Mapping):
            continue
        settings = _entry_settings(entry, ignore=("name", "color", "tray"))
        settings.setdefault("name", entry.get("name"))
        filaments.append(
            {
                "name": entry.get("name") or settings.get("name") or "Filament",
                "color": entry.get("color"),
                "settings": settings,
            }
        )
    if not filaments:
        filaments = [{"name": "Filament 1", "color": None, "settings": {}}]
    return machine_settings, process_settings, filaments


def _config_override_value(value: Any) -> Any:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            raise ValueError("override value must be finite")
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return [_config_override_value(item) for item in value]
    if value is None:
        return ""
    return str(value)


def _parse_float(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def _coerce_like(value: float, template: Any) -> Any:
    if isinstance(template, str):
        return _fmt_num(value)
    if isinstance(template, int) and not isinstance(template, bool):
        rounded = round(value)
        return int(rounded) if abs(value - rounded) < 1e-9 else value
    if isinstance(template, float):
        rounded = round(value)
        return float(rounded) if abs(value - rounded) < 1e-9 else value
    rounded = round(value)
    return int(rounded) if abs(value - rounded) < 1e-9 else value


def _finalize_project_settings(
    config: Dict[str, Any],
    overrides: Optional[Mapping[str, Any]],
    bed_type: str,
    bundle: Mapping[str, Any],
    plate_count: int,
    filament_count: int,
) -> Dict[str, Any]:
    result = copy.deepcopy(config)
    result["curr_bed_type"] = bed_type
    override_map = overrides if isinstance(overrides, Mapping) else {}
    applied_keys: List[str] = []
    for raw_key, raw_value in override_map.items():
        key = str(raw_key)
        result[key] = _config_override_value(raw_value)
        if key not in applied_keys:
            applied_keys.append(key)

    print_id = result.get("print_settings_id")
    if not isinstance(print_id, str) or not print_id.strip():
        process_entry = bundle.get("process") if isinstance(bundle.get("process"), Mapping) else {}
        process_name = process_entry.get("name") if isinstance(process_entry, Mapping) else None
        print_id = process_name if isinstance(process_name, str) and process_name.strip() else "Process"
    if not print_id.endswith("- Copy") and not print_id.endswith(" - Copy"):
        print_id = f"{print_id} - Copy"
    result["print_settings_id"] = print_id

    slots_count = max(1, int(filament_count)) + 2
    existing = result.get("different_settings_to_system")
    if isinstance(existing, list):
        slots = list(existing)
    elif isinstance(existing, str) and existing:
        slots = [existing]
    else:
        slots = []
    while len(slots) < slots_count:
        slots.append("")
    slot0 = slots[0]
    if isinstance(slot0, list):
        keys = [str(k) for k in slot0 if str(k)]
    elif isinstance(slot0, str):
        keys = [k for k in slot0.split(";") if k]
    else:
        keys = []
    for key in applied_keys:
        if key not in keys:
            keys.append(key)
    slots[0] = ";".join(keys)
    result["different_settings_to_system"] = slots

    machine_entry = bundle.get("machine") if isinstance(bundle.get("machine"), Mapping) else {}
    area_raw = machine_entry.get("area") if isinstance(machine_entry, Mapping) else None
    area = [0.0, 0.0, 256.0, 256.0]
    if isinstance(area_raw, (list, tuple)) and len(area_raw) == 4:
        parsed = [_parse_float(v) for v in area_raw]
        if all(v is not None for v in parsed):
            area = [float(v) for v in parsed]  # type: ignore[arg-type]
    reach_raw = machine_entry.get("reach") if isinstance(machine_entry, Mapping) else None
    reach = list(area)
    if isinstance(reach_raw, (list, tuple)) and len(reach_raw) == 4:
        parsed = [_parse_float(v) for v in reach_raw]
        if all(v is not None for v in parsed):
            reach = [float(v) for v in parsed]  # type: ignore[arg-type]
    tower_raw = machine_entry.get("tower") if isinstance(machine_entry, Mapping) else None
    tower = [(area[0] + area[2]) / 2.0, (area[1] + area[3]) / 2.0]
    if isinstance(tower_raw, (list, tuple)) and len(tower_raw) == 2:
        parsed = [_parse_float(v) for v in tower_raw]
        if all(v is not None for v in parsed):
            tower = [float(v) for v in parsed]  # type: ignore[arg-type]

    for key, axis in (("wipe_tower_x", 0), ("wipe_tower_y", 1)):
        default_value = tower[axis]
        if key in result:
            raw_value = result[key]
        else:
            raw_value = default_value
        if isinstance(raw_value, (list, tuple)):
            values = list(raw_value)
            if not values:
                values = [default_value]
        else:
            values = [raw_value]
        target_len = max(1, int(plate_count))
        if len(values) < target_len:
            values.extend([values[-1]] * (target_len - len(values)))
        low, high = (reach[0], reach[2]) if axis == 0 else (reach[1], reach[3])
        if low > high:
            low, high = high, low
        clamped: List[str] = []
        for item in values:
            number = _parse_float(item)
            if number is None:
                clamped.append(_config_override_value(item))
                continue
            bound = min(max(number, low), high)
            clamped.append(_fmt_num(bound))
        result[key] = clamped
    return result


def _reposition_model_items(raw_3mf: bytes, area: Sequence[float]) -> bytes:
    order, entries = _read_zip(raw_3mf)
    lower = {name.lower(): name for name in entries}
    root_key = lower.get("3d/3dmodel.model")
    if root_key is None:
        candidates = [
            name for name in entries if name.lower().endswith(".model") and not name.lower().startswith("3d/objects/")
        ]
        if not candidates:
            raise ValueError("invalid_3mf: missing root model")
        root_key = sorted(candidates)[0]
    try:
        root = ET.fromstring(entries[root_key])
    except ET.ParseError as exc:
        raise ValueError(f"invalid_3mf: {exc}")
    build = None
    for child in list(root):
        if _local(child.tag) == "build":
            build = child
            break
    count = 0
    if build is not None:
        items = [child for child in list(build) if _local(child.tag) == "item"]
        count = len(items)
        try:
            x0, y0, x1, y1 = (float(v) for v in area)
        except (TypeError, ValueError):
            x0, y0, x1, y1 = 0.0, 0.0, 256.0, 256.0
        width = max(1e-6, x1 - x0)
        height = max(1e-6, y1 - y0)
        for index, item in enumerate(items):
            matrix = list(_parse_transform(_local_attr(item, "transform")))
            col, row = _plate_grid(max(1, count), index)
            matrix[9] = x0 + width * (0.5 + 1.2 * col)
            matrix[10] = y0 + height * (0.5 - 1.2 * row)
            item.set("transform", _fmt_transform(matrix))
    if build is not None:
        entries[root_key] = _serialize_3mf_model(root)
    return _write_zip({name: entries[name] for name in order if name in entries})


def _inject_project_settings(raw_3mf: bytes, config: Mapping[str, Any]) -> bytes:
    order, entries = _read_zip(raw_3mf)
    entries["Metadata/project_settings.config"] = (
        json.dumps(config, ensure_ascii=False, indent=4) + "\n"
    ).encode("utf-8")
    if "Metadata/project_settings.config" not in order:
        order.append("Metadata/project_settings.config")
    return _write_zip({name: entries[name] for name in order if name in entries})


def _count_plates(raw_3mf: bytes) -> int:
    order, entries = _read_zip(raw_3mf)
    lower = {name.lower(): name for name in entries}
    root_key = lower.get("3d/3dmodel.model")
    if root_key is None:
        return 1
    try:
        root = ET.fromstring(entries[root_key])
    except ET.ParseError:
        return 1
    for child in list(root):
        if _local(child.tag) == "build":
            items = [c for c in list(child) if _local(c.tag) == "item"]
            return max(1, len(items))
    return 1


def _run_studio_cli(
    cli_path: str,
    machine_settings: Mapping[str, Any],
    process_settings: Mapping[str, Any],
    filaments: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="hermes-bambu-settle-") as tmp:
        tmp_path = Path(tmp)
        machine_path = tmp_path / "machine.json"
        process_path = tmp_path / "process.json"
        machine_path.write_text(json.dumps(machine_settings, ensure_ascii=False), encoding="utf-8")
        process_path.write_text(json.dumps(process_settings, ensure_ascii=False), encoding="utf-8")
        filament_paths: List[str] = []
        for index, filament in enumerate(filaments, start=1):
            path = tmp_path / f"filament{index}.json"
            path.write_text(
                json.dumps(filament.get("settings") or {}, ensure_ascii=False), encoding="utf-8"
            )
            filament_paths.append(str(path))
        cube_path = tmp_path / "cube.stl"
        cube_path.write_bytes(mesh_to_binary_stl(_cube_mesh(20.0)))
        command = [
            str(cli_path),
            "--allow-mix-temp",
            "--load-settings",
            f"{machine_path};{process_path}",
            "--load-filaments",
            ";".join(filament_paths),
            "--slice",
            "0",
            "--outputdir",
            str(tmp_path),
            "--export-3mf",
            "template.3mf",
            "cube.stl",
        ]
        completed = subprocess.run(
            command,
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            timeout=300,
            shell=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                (completed.stderr or completed.stdout or "Bambu Studio CLI failed").strip()
            )
        template_path = tmp_path / "template.3mf"
        if not template_path.is_file():
            raise RuntimeError("Bambu Studio CLI did not produce template.3mf")
        _order, entries = _read_zip(template_path.read_bytes())
        config_bytes = None
        for name, payload in entries.items():
            if name.lower() == "metadata/project_settings.config":
                config_bytes = payload
                break
        if config_bytes is None:
            raise RuntimeError("template.3mf has no project_settings.config")
        parsed = json.loads(config_bytes.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise RuntimeError("invalid project_settings.config")
        return parsed


def _synthesize_project_settings(
    machine_settings: Mapping[str, Any],
    process_settings: Mapping[str, Any],
    filaments: Sequence[Mapping[str, Any]],
    colors: Sequence[str],
    machine_name: str,
    process_name: str,
    bed_type: str,
) -> Dict[str, Any]:
    config: Dict[str, Any] = {}
    config.update(copy.deepcopy(machine_settings))
    config.update(copy.deepcopy(process_settings))
    for catalog_key in (
        "inherits",
        "type",
        "name",
        "instantiation",
        "setting_id",
        "compatible_printers",
        "compatible_printers_condition",
        "compatible_prints",
        "compatible_prints_condition",
        "renamed_from",
        "description",
    ):
        config.pop(catalog_key, None)
    config = {str(k): _config_override_value(v) for k, v in config.items()}
    config["name"] = "project_settings"
    config["from"] = "project"
    config["version"] = _BAMBU_VERSION

    filament_settings = [f.get("settings") or {} for f in filaments]
    filament_names: List[str] = []
    filament_colors: List[str] = []
    for index, filament in enumerate(filaments):
        settings = filament_settings[index]
        name = filament.get("name") or settings.get("name") or f"Filament {index + 1}"
        filament_names.append(str(name))
        color = None
        if index < len(colors):
            color = colors[index]
        if not color:
            color = filament.get("color")
        if not color:
            candidate = settings.get("default_filament_colour")
            if isinstance(candidate, list) and candidate:
                candidate = candidate[0]
            if isinstance(candidate, str) and candidate.strip():
                color = candidate.strip()
        normalized = _normalize_hex(color) if isinstance(color, str) else None
        filament_colors.append(normalized or "#FFFFFF")

    config["printer_settings_id"] = machine_name
    config["print_settings_id"] = process_name
    config["curr_bed_type"] = bed_type
    config["filament_settings_id"] = filament_names
    config["filament_colour"] = filament_colors
    filament_ids = [str(settings.get("filament_id") or "") for settings in filament_settings]
    if any(filament_ids):
        config["filament_ids"] = filament_ids

    skip_keys = {
        "inherits",
        "type",
        "name",
        "filament_id",
        "from",
        "instantiation",
        "setting_id",
        "version",
        "renamed_from",
        "description",
        "compatible_printers",
        "compatible_printers_condition",
        "compatible_prints",
        "compatible_prints_condition",
        "filament_settings_id",
        "filament_colour",
    }
    key_order: List[str] = []
    for settings in filament_settings:
        for key in settings:
            if key in skip_keys or key in key_order:
                continue
            key_order.append(key)
    for key in key_order:
        values: List[Any] = []
        for settings in filament_settings:
            value = settings.get(key)
            if isinstance(value, (list, tuple)):
                values.append(_config_override_value(value[0]) if value else "")
            else:
                values.append(_config_override_value(value if value is not None else ""))
        config[key] = values
    return config


def settle_bambu_3mf(
    raw_3mf: bytes,
    *,
    bundle: Optional[Mapping[str, Any]] = None,
    overrides: Optional[Mapping[str, Any]] = None,
    cli_path: Optional[str] = None,
    allow_profile_json: bool = True,
    bed_type: str = "Textured PEI Plate",
) -> Tuple[bytes, str]:
    """Settle a raw painted 3MF into a slicer-ready Bambu project archive."""
    raw = bytes(raw_3mf)
    if bundle is None:
        return raw, "geometry_only"

    machine_settings, process_settings, filaments = _bundle_sections(bundle)
    machine_entry = bundle.get("machine") if isinstance(bundle.get("machine"), Mapping) else {}
    machine_name = (
        machine_entry.get("name")
        if isinstance(machine_entry, Mapping)
        else None
    )
    if not isinstance(machine_name, str) or not machine_name:
        machine_name = machine_settings.get("name") or machine_settings.get("printer_settings_id") or "Bambu Lab"
    process_entry = bundle.get("process") if isinstance(bundle.get("process"), Mapping) else {}
    process_name = process_entry.get("name") if isinstance(process_entry, Mapping) else None
    if not isinstance(process_name, str) or not process_name:
        process_name = process_settings.get("name") or process_settings.get("print_settings_id") or "Process"
    colors: List[str] = []
    raw_colors = bundle.get("colors")
    if isinstance(raw_colors, (list, tuple)):
        for color in raw_colors:
            if isinstance(color, str):
                normalized = _normalize_hex(color)
                if normalized:
                    colors.append(normalized)

    try:
        plate_count = _count_plates(raw)
    except Exception:
        plate_count = 1
    area_raw = machine_entry.get("area") if isinstance(machine_entry, Mapping) else None
    area = [0.0, 0.0, 256.0, 256.0]
    if isinstance(area_raw, (list, tuple)) and len(area_raw) == 4:
        parsed = [_parse_float(v) for v in area_raw]
        if all(v is not None for v in parsed):
            area = [float(v) for v in parsed]  # type: ignore[arg-type]

    tier = "profile_json"
    config: Optional[Dict[str, Any]] = None
    if cli_path and bundle is not None:
        try:
            config = _run_studio_cli(cli_path, machine_settings, process_settings, filaments)
            tier = "studio_cli"
        except Exception:
            config = None
    if config is None:
        if not allow_profile_json:
            return raw, "geometry_only"
        config = _synthesize_project_settings(
            machine_settings,
            process_settings,
            filaments,
            colors,
            machine_name,
            process_name,
            bed_type,
        )
        tier = "profile_json"
    config = _finalize_project_settings(
        config,
        overrides,
        bed_type,
        bundle,
        plate_count,
        len(filaments),
    )
    repositioned = _reposition_model_items(raw, area)
    settled = _inject_project_settings(repositioned, config)
    return settled, tier
