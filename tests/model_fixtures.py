"""Made-up models and pictures for the model tests, so no real product is tested on.

Each bad draft has the one flaw the gate must name; the pictures are drawn here, at known sizes.
"""
from __future__ import annotations

from pathlib import Path

# A shape cut from a thin shell: the wall collapses (0.2 mm), so print_wall must refuse it.
THIN_CUTTER = """$fn = 64;
difference() { cylinder(h = 12, d = 80); translate([0, 0, -1]) cylinder(h = 14, d = 79.6); }
"""

# A head whose face is inside a hull: nothing is cut, so face_probe must find no face.
FACELESS_HEAD = """$fn = 48;
part = "head";
module mass() { hull() { sphere(d = 40); translate([0, 0, -15]) sphere(d = 30); } }
module features() { for (x = [-8, 8]) translate([x, 0, 4]) sphere(d = 6); }
module head() { hull() { mass(); features(); } }
if (part == "probe") intersection() { difference() { mass(); head(); } features(); }
else if (part == "features") features();
else head();
"""

# A socket with a pin floating inside its bore: two solids, so print_components must refuse it.
LOOSE_HINGE = """$fn = 64;
difference() { cylinder(h = 15, d = 25); translate([0, 0, -1]) cylinder(h = 17, d = 22.2); }
translate([0, 0, 7.5]) cylinder(h = 10, d = 6);
"""


def drawing(path: Path) -> Path:
    """A pen head 825 px wide on paper, with a pencil tab 470 px wide on top: at 82.55 mm, a 47 mm tab."""
    from PIL import Image, ImageDraw

    image = Image.new("L", (1200, 1000), 185)
    pen = ImageDraw.Draw(image)
    pen.ellipse([187, 360, 1012, 830], fill=40)
    # Taper from the 470 px tab top down to a 300 px neck inside the upper arc so
    # trace.tab() finds the neck where the silhouette flares back out.
    pen.polygon(
        [(365, 190), (835, 190), (750, 375), (750, 420), (450, 420), (450, 375)],
        fill=140,
    )
    image.convert("RGB").save(path, quality=95)
    return path


def product(path: Path) -> Path:
    """A plain coloured figure on white, the shape a product photo gives."""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (600, 800), (255, 255, 255))
    pen = ImageDraw.Draw(image)
    # Contrasting torso below so edge flooding from the bottom of the head crop
    # stops cleanly at the neck rather than washing through the head colour.
    pen.rectangle([235, 315, 305, 760], fill=(170, 60, 60))
    pen.ellipse([180, 48, 360, 320], fill=(60, 120, 60))
    image.save(path, quality=95)
    return path
