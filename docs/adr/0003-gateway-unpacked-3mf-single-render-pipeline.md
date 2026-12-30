---
status: accepted
---

# Unpack 3MF on the gateway and derive STL from a single Manifold render

OpenSCAD exports multi-color geometry as `.3mf` archives (`-O export-3mf/color-mode=model`), and Hermes Desktop renders the viewer inside an opaque-origin `<SandboxedFrame>` bundled from `data:text/javascript;base64,...` import-map entries with zero runtime network requests. We therefore unpack OpenSCAD `.3mf` exports on the Gateway Half inside `dashboard/mesh_3mf.py` into per-color typed-array JSON (`preview_parts`) rendered by `dashboard/static/viewer-scene.js`, and derive binary `exports/<design>.stl` directly from that single Manifold `.3mf` render instead of invoking OpenSCAD twice.

## Considered Options

- **Vendor Three.js `3MFLoader.js` + `fflate.module.js` in the browser**: Rejected because upstream `3MFLoader.js` uses relative imports (`../libs/fflate.module.js`) incompatible with `data:`-URL import maps without patching, inflates bundle weight, and pushes XML namespace literals (`http://...`) that violate the offline `/viewer-bundle` invariant.
- **Run OpenSCAD twice on every Save (once for `.stl`, once for `.3mf`)**: Rejected because CSG evaluation dominates save latency; deriving binary STL triangles directly from the parsed 3MF mesh in pure Python gives identical `openscad-mcp-v2` and `GET /model/{name}` compatibility at near-zero cost.
- **Gateway-unpacked 3MF + single-render 3MF→STL (chosen)**: Keeps the viewer bundle lightweight and offline, avoids XML parsing in the browser, preserves full STL backward compatibility, and falls back transparently to native STL export if an older OpenSCAD lacks 3MF color export.

## Consequences

- `dashboard/mesh_3mf.py` becomes the single stdlib-only source of truth for STL/3MF mesh analysis, smart monochrome `#F9D72C` detection, `paint_color` TriangleSelector encoding, and multi-plate/solid-region splitting.
- `dashboard/static/viewer-scene.js` owns the multi-submesh Three.js scene graph, per-submesh materials, clipping propagation, recursive raycasting, and GPU disposal; single-color unannotated models still render with `--viewer-accent`.
- Multi-plate designs (`3d:plates` / `pi:plates`) render only the active plate during interactive previews and render plates `2..N` on demand during `GET /export/{name}/3mf`.
