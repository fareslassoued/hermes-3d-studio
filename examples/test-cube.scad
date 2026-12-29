// Parametric test cube used as the bundled read-only viewer example.
// Copy it into your workspace to edit parameters or source.

/* [Dimensions] */
width = 20; // @param min=5 max=100 step=1 unit=mm
depth = 20; // [5:1:100]
height = 15; // @param min=2 max=80 step=1 unit=mm

/* [Details] */
chamfer = true; // Add top bevel
label_style = "clean"; // [clean, recessed, raised]
$fn = 32; // [12:4:96]

// Computed values (not Customizer parameters).
half_w = width / 2;

module body(w, d, h, bevel_inset) {
    // Local variables exercise top-level-only parameter parsing.
    top_w = max(w - 2 * bevel_inset, 0.1);
    top_d = max(d - 2 * bevel_inset, 0.1);
    if (bevel_inset > 0) {
        hull() {
            cube([w, d, 0.01]);
            translate([bevel_inset, bevel_inset, h - 1])
                cube([top_w, top_d, 1]);
        }
    } else {
        cube([w, d, h]);
    }
}

module label_placeholder() {
    // Unused helper carrying a local variable for parser filtering.
    local_size = min(width, depth) / 5;
    translate([half_w - local_size / 2, depth / 2 - local_size / 2, height])
        cube([local_size, local_size, 0.01]);
}

// Non-literal top-level expression (skipped by the parameter parser).
inset = chamfer ? 1 : 0;

body(width, depth, height, inset);
