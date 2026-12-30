"""Tests for the lossless OpenSCAD Customizer parameter parser."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PARSER_PATH = ROOT / "dashboard" / "scad_parser.py"


def load_parser():
    name = "hermes_3d_studio_scad_parser_test"
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(name, PARSER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def parser():
    return load_parser()


def by_name(params):
    return {p["name"]: p for p in params}


def test_parse_literal_types_negatives_and_special(parser):
    source = """\
count = 12;
ratio = 0.5;
leading = .25;
negative = -7;
negfloat = -1.5;
sci = 1e3;
enabled = true;
disabled = false;
label = "clean";
escaped = "a \\"quoted\\" value";
$fn = 32;
"""
    params = by_name(parser.parse_parameters(source))
    assert params["count"]["value"] == 12 and params["count"]["type"] == "number"
    assert params["ratio"]["value"] == 0.5
    assert params["leading"]["value"] == 0.25
    assert params["negative"]["value"] == -7
    assert params["negfloat"]["value"] == -1.5
    assert params["sci"]["value"] == 1000.0
    assert params["enabled"]["value"] is True and params["enabled"]["type"] == "boolean"
    assert params["disabled"]["value"] is False
    assert params["label"]["value"] == "clean" and params["label"]["type"] == "string"
    assert params["escaped"]["value"] == 'a "quoted" value'
    assert params["$fn"]["value"] == 32


def test_skips_computed_expressions_arrays_calls_and_bodies(parser):
    source = """\
width = 20;
half_w = width / 2;
arr = [1, 2, 3];
calc = max(1, 2);
inset = chamfer ? 1 : 0;

module thing(a = 1) {
    local_x = 5;
    cube([local_x, a, 1]);
}

function double_it(x = 2) = x * 2;

/* block comment */
later = 3;
"""
    params = parser.parse_parameters(source)
    assert [p["name"] for p in params] == ["width", "later"]


def test_sections_and_hidden(parser):
    source = """\
root = 1;
/* [Dimensions] */
width = 20; // @param min=5 max=100 step=1 unit=mm
/* [Details] */
enabled = true; // Toggle detail
/* [Hidden] */
secret = 42;
internal = "x";
/* [Visible Again] */
visible = 2;
"""
    params = by_name(parser.parse_parameters(source))
    assert params["root"]["section"] is None
    assert params["width"]["section"] == "Dimensions"
    assert params["enabled"]["section"] == "Details"
    assert "secret" not in params
    assert "internal" not in params
    assert params["visible"]["section"] == "Visible Again"


def test_param_directive_and_customizer_ranges(parser):
    source = """\
width = 20; // @param min=5 max=100 step=1 unit=mm
depth = 20; // [5:1:100]
height = 15; // [2:80]
$fn = 32; // [12:4:96]
label_style = "clean"; // [clean, recessed, raised]
chamfer = true; // Add top bevel
"""
    params = by_name(parser.parse_parameters(source))
    width = params["width"]
    assert width["min"] == 5 and width["max"] == 100 and width["step"] == 1
    assert width["unit"] == "mm"
    assert width["comment"] is None

    depth = params["depth"]
    assert depth["min"] == 5 and depth["step"] == 1 and depth["max"] == 100

    height = params["height"]
    assert height["min"] == 2 and height["max"] == 80 and height["step"] is None

    fn = params["$fn"]
    assert fn["min"] == 12 and fn["step"] == 4 and fn["max"] == 96

    style = params["label_style"]
    assert style["options"] == ["clean", "recessed", "raised"]

    chamfer = params["chamfer"]
    assert chamfer["comment"] == "Add top bevel"
    assert chamfer["min"] is None


def test_real_bundled_example_parameters(parser):
    source = (ROOT / "examples" / "test-cube.scad").read_text(encoding="utf-8")
    params = by_name(parser.parse_parameters(source))
    assert list(params) == ["width", "depth", "height", "chamfer", "label_style", "$fn"]
    assert params["width"]["section"] == "Dimensions"
    assert params["width"]["min"] == 5 and params["width"]["max"] == 100
    assert params["width"]["unit"] == "mm"
    assert params["depth"]["step"] == 1
    assert params["height"]["max"] == 80
    assert params["chamfer"]["section"] == "Details"
    assert params["chamfer"]["comment"] == "Add top bevel"
    assert params["label_style"]["options"] == ["clean", "recessed", "raised"]
    assert "$fn" in params
    assert "half_w" not in params
    assert "inset" not in params
    assert "top_w" not in params
    assert "local_size" not in params


def test_comment_markers_inside_strings_do_not_confuse_parser(parser):
    source = """\
url = "not // a comment";
pattern = "/* not a block */";
real = 4; // actual comment
"""
    params = by_name(parser.parse_parameters(source))
    assert params["url"]["value"] == "not // a comment"
    assert params["pattern"]["value"] == "/* not a block */"
    assert params["real"]["comment"] == "actual comment"


def test_value_offsets_point_at_literal_spans(parser):
    source = "  width  =  20 ; // keep\nlabel = \"hi\";\n"
    params = by_name(parser.parse_parameters(source))
    width = params["width"]
    assert source[width["value_start"] : width["value_end"]] == "20"
    label = params["label"]
    assert source[label["value_start"] : label["value_end"]] == '"hi"'


def test_rewrite_is_lossless_and_only_changes_matched_spans(parser):
    source = """\
// Header comment
/* [Dimensions] */
width  =  20 ;  // @param min=5 max=100 step=1 unit=mm
depth = 20; // [5:1:100]
enabled = true; // toggles

half_w = width / 2; // computed, untouched
label = "clean"; // [clean, recessed]
"""
    rewritten, changed = parser.rewrite_parameters(
        source,
        {
            "width": 35,
            "enabled": False,
            "label": 'clean "v2"',
            "unknown": 123,
        },
    )
    assert changed == ["width", "enabled", "label"]
    expected = source.replace("width  =  20 ;", "width  =  35 ;", 1)
    expected = expected.replace("enabled = true;", "enabled = false;", 1)
    expected = expected.replace('label = "clean";', 'label = "clean \\"v2\\"";', 1)
    assert rewritten == expected
    # Every untouched line (including whitespace and comments) is byte-identical.
    assert "half_w = width / 2; // computed, untouched" in rewritten
    assert "/* [Dimensions] */" in rewritten
    parsed = by_name(parser.parse_parameters(rewritten))
    assert parsed["width"]["value"] == 35
    assert parsed["enabled"]["value"] is False
    assert parsed["label"]["value"] == 'clean "v2"'


def test_rewrite_multiple_and_noop(parser):
    source = "a = 1;\nb = .5;\nc = -2;\n"
    rewritten, changed = parser.rewrite_parameters(source, {"a": 9, "c": -10, "b": 0.75})
    assert changed == ["a", "b", "c"]
    assert rewritten == "a = 9;\nb = 0.75;\nc = -10;\n"
    same, none = parser.rewrite_parameters(source, {"missing": 1})
    assert same == source
    assert none == []


def test_rewrite_rejects_bad_value_types(parser):
    source = "a = 1;\n"
    with pytest.raises(ValueError):
        parser.rewrite_parameters(source, {"a": [1, 2]})
    with pytest.raises(ValueError):
        parser.rewrite_parameters(source, {"a": float("nan")})


def test_public_parameters_strip_offsets(parser):
    params = parser.parse_parameters("a = 1;\n")
    public = parser.public_parameters(params)
    assert public == [
        {
            "name": "a",
            "value": 1,
            "type": "number",
            "section": None,
            "comment": None,
            "min": None,
            "max": None,
            "step": None,
            "unit": None,
            "options": None,
        }
    ]


def test_parse_and_rewrite_after_include_and_use(parser):
    source = (
        "include <defs.scad>\n"
        "width = 12; // @param min=5 max=50\n"
        "use <helpers/bevel.scad>\n"
        "height = 8;\n"
    )
    params = parser.parse_parameters(source)
    assert [p["name"] for p in params] == ["width", "height"]
    assert [p["value"] for p in params] == [12, 8]
    rewritten, changed = parser.rewrite_parameters(source, {"width": 20, "height": 14})
    assert changed == ["width", "height"]
    assert "include <defs.scad>\nwidth = 20;" in rewritten
    assert "use <helpers/bevel.scad>\nheight = 14;" in rewritten


# ── v0.2 color parameters, native param merge, and presets ─────────────────


def test_color_type_detection_and_explicit_color_call(parser):
    source = """\
hex_default = "#FF8800";
named_color = "red"; // color
plain = "not a color"; // description
// color([1, 0, 0]) inside comment
label = "color(1,2,3)";
model_color = "#C0C0C0"; // color
color(model_color) cube(5);
"""
    params = by_name(parser.parse_parameters(source))
    assert params["hex_default"]["type"] == "color"
    assert params["named_color"]["type"] == "color"
    assert params["plain"]["type"] == "string"
    assert params["label"]["type"] == "string"
    assert params["model_color"]["type"] == "color"
    assert parser.source_has_explicit_color(source) is True
    assert parser.source_has_explicit_color('x = "color(1)"; // color(2)\n') is False
    assert parser.source_has_explicit_color("color ( model_color ) cube(1);\n") is True


def test_merge_customizer_params_preserves_parser_hints(parser):
    source = """\
width = 20; // @param min=5 max=100 step=1 unit=mm
mode = "clean"; // [clean, recessed]
unused = 1;
"""
    native = {
        "parameters": [
            {
                "name": "width",
                "type": "number",
                "initial": 20,
                "min": 1,
                "max": 50,
                "step": 2,
                "caption": "Width caption",
                "group": "Dimensions",
            },
            {
                "name": "mode",
                "type": "string",
                "options": [
                    {"name": "Clean", "value": "clean"},
                    {"name": "Recessed", "value": "recessed"},
                ],
                "group": "Style",
            },
            {
                "name": "color_a",
                "type": "color",
                "initial": "#112233",
                "description": "Accent color",
                "group": "Colors",
            },
            {
                "name": "axes",
                "type": "vector",
                "initial": [1, 2, 3],
                "group": "Geometry",
            },
        ]
    }
    assert parser.merge_customizer_params(None, source) == parser.parse_parameters(source)
    merged = {p["name"]: p for p in parser.merge_customizer_params(native, source)}
    width = merged["width"]
    assert width["min"] == 5 and width["max"] == 100 and width["step"] == 1
    assert width["unit"] == "mm"
    assert width["comment"] == "Width caption"
    assert width["section"] == "Dimensions"
    assert merged["mode"]["options"] == ["clean", "recessed"]
    assert merged["mode"]["section"] == "Style"
    assert merged["unused"]["value"] == 1
    assert merged["color_a"]["type"] == "color"
    assert merged["color_a"]["comment"] == "Accent color"
    assert merged["axes"]["type"] == "vector"
    assert merged["axes"]["value"] == [1, 2, 3]


def test_merge_enriches_native_options_and_offsets(parser):
    source = 'style = "a";\n'
    native = {
        "parameters": [
            {
                "name": "style",
                "type": "string",
                "initial": "a",
                "options": [{"name": "Alpha", "value": "a"}, {"name": "Beta", "value": "b"}],
                "group": "Presentation",
            }
        ]
    }
    merged = parser.merge_customizer_params(native, source)
    assert len(merged) == 1
    item = merged[0]
    assert item["options"] == [
        {"name": "Alpha", "value": "a"},
        {"name": "Beta", "value": "b"},
    ]
    assert item["section"] == "Presentation"
    assert source[item["value_start"] : item["value_end"]] == '"a"'


def test_preset_validation_and_atomic_crud(parser, tmp_path):
    for good in ("Default", "My Preset", "v1-fast", "preset_2"):
        assert parser.validate_preset_name(good) == good
    for bad in ("", "   ", "../evil", "a/b", "a\\b", "a\x00b", 5, None, "x" * 129):
        with pytest.raises(ValueError):
            parser.validate_preset_name(bad)

    path = tmp_path / "design.json"
    assert parser.read_parameter_sets(path) == {}
    assert parser.save_parameter_set(path, "Draft", {"width": 20, "flag": True}) == {
        "Draft": {"width": 20, "flag": True}
    }
    import json

    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["fileFormatVersion"] == "1"
    assert doc["parameterSets"]["Draft"] == {"width": 20, "flag": True}

    # Unrelated top-level keys survive updates and deletes.
    doc["extraKey"] = {"keep": True}
    path.write_text(json.dumps(doc), encoding="utf-8")
    sets = parser.save_parameter_set(path, "Second", {"label": "clean"})
    assert set(sets) == {"Draft", "Second"}
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["extraKey"] == {"keep": True}
    assert doc["fileFormatVersion"] == "1"

    remaining = parser.delete_parameter_set(path, "Draft")
    assert remaining == {"Second": {"label": "clean"}}
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["extraKey"] == {"keep": True}
    assert "Draft" not in doc["parameterSets"]
    with pytest.raises(KeyError):
        parser.delete_parameter_set(path, "Draft")
    with pytest.raises(ValueError):
        parser.save_parameter_set(path, "Bad", {"bad": float("nan")})
