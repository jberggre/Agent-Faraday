// Ready-made, tested shapes for 3D designs. A small local model draws a heart or a card slot badly from scratch, but
// combines finished ones well. The code is added to every design, and tests/suggestions-pack.test.ts prints each example.

export type ProductKind = "bookmark" | "coaster" | "keychain" | "ornament" | "sign" | "tray" | "card holder" | "other";

/** What sells and works in use, in mm: the longest side seen from above, and the height off the printer's plate. */
export const KIND_SIZES: Record<Exclude<ProductKind, "other">, { long: [number, number]; high: [number, number] }> = {
  bookmark: { long: [90, 160], high: [1, 2.4] },
  coaster: { long: [80, 110], high: [3, 8] },
  keychain: { long: [30, 80], high: [2, 6] },
  ornament: { long: [40, 110], high: [2, 8] },
  sign: { long: [60, 190], high: [2, 10] },
  tray: { long: [60, 190], high: [8, 50] },
  "card holder": { long: [50, 120], high: [15, 70] },
};

export const SHAPES_SOURCE = `// Ready-made shapes from Faraday.
module heart(w) { s = w / 1.7071; translate([0, -0.0732 * s]) { rotate(45) square(s, center = true); for (x = [-1, 1]) translate([x * s * 0.35355, s * 0.35355]) circle(d = s, $fn = 64); } }
module star(w, points = 5) { polygon([for (i = [0 : 2 * points - 1]) let (r = i % 2 == 0 ? w / 2 : w / 4.6, a = 90 + i * 180 / points) [r * cos(a), r * sin(a)]]); }
module flower(w, petals = 6) { circle(d = w * 0.45, $fn = 64); for (i = [0 : petals - 1]) rotate(i * 360 / petals) translate([0, w * 0.31]) circle(d = w * 0.38, $fn = 48); }
module leaf(w) { r = w * 0.625; intersection() { translate([0, r - w * 0.25]) circle(r = r, $fn = 128); translate([0, w * 0.25 - r]) circle(r = r, $fn = 128); } }
module shamrock(w) { for (a = [0, 90, -90]) rotate(a) translate([0, w * 0.215]) heart(w * 0.48); translate([-w * 0.035, -w * 0.5]) square([w * 0.07, w * 0.54]); }
module egg(w) { hull() { translate([0, -w * 0.12]) circle(d = w, $fn = 96); translate([0, w * 0.42]) circle(d = w * 0.52, $fn = 96); } }
module pine_tree(w) { for (i = [0 : 2]) translate([0, i * w * 0.3 - w * 0.4]) polygon([[-w * (0.5 - i * 0.1), 0], [w * (0.5 - i * 0.1), 0], [0, w * 0.5]]); translate([-w * 0.08, -w * 0.6]) square([w * 0.16, w * 0.25]); }
module moon(w) { difference() { circle(d = w, $fn = 96); translate([w * 0.24, w * 0.08]) circle(d = w * 0.8, $fn = 96); } }
module hexagon(w) { circle(d = w, $fn = 6); }
module rounded_rect(w, d, r = 4) { offset(r = r, $fn = 48) square([w - 2 * r, d - 2 * r], center = true); }
module words(t, size = 10) { text(t, size = size, font = "Liberation Sans:style=Bold", halign = "center", valign = "center", $fn = 32); }
module outline(line = 2) { difference() { children(); offset(delta = -line) children(); } }
module body(h = 3) { linear_extrude(h) children(); }
module on_top(z, h = 1) { translate([0, 0, z - 0.4]) linear_extrude(h + 0.4) children(); }
module hole_through(h) { translate([0, 0, -1]) linear_extrude(h + 2) children(); }
module loop(y, h = 3, x = 0) { translate([x, y + 2, 0]) linear_extrude(h) difference() { circle(d = 9, $fn = 48); circle(d = 4, $fn = 48); } }
module tray(h = 15, floor = 2, wall = 2.4) { difference() { linear_extrude(h) children(); translate([0, 0, floor]) linear_extrude(h) offset(delta = -wall) children(); } }
module card_holder(w = 80, d = 40, h = 30, slot = 4) { difference() { linear_extrude(h) rounded_rect(w, d, 4); translate([0, d * 0.08, h]) rotate([-12, 0, 0]) translate([-w, -slot / 2, -h * 0.6]) cube([2 * w, slot, h * 2]); } }
module on_front(d, z, h = 1) { translate([0, 0.4 - d / 2, z]) rotate([90, 0, 0]) linear_extrude(h + 0.4) children(); }
`;

/** Names a design may use but not define again. */
export const SHAPE_NAMES = ["heart", "star", "flower", "leaf", "shamrock", "egg", "pine_tree", "moon", "hexagon", "rounded_rect", "words", "outline", "body", "on_top", "hole_through", "loop", "tray", "card_holder", "on_front"];

export const SHAPES_GUIDE = `These modules are already there and tested. Use them, and do not define them again.
Flat outlines, all centered at 0, 0 and upright (their top is toward +y), w = width in mm:
- heart(w), star(w, points), flower(w, petals), leaf(w), shamrock(w), egg(w), pine_tree(w), moon(w), hexagon(w), rounded_rect(w, d, r), words("TEXT", size)
- outline(line) shape; keeps only a line of that width along the inside edge of the shape
Turning outlines into solid parts:
- body(h) shape; the main body, h mm thick, flat on the plate
- on_top(z, h) shape; a raised detail h mm high on a surface at height z, already joined to it
- hole_through(h) shape; use inside difference() to cut the shape right through a body h thick
- loop(y, h) a ring for a cord or key ring. y is the top edge of the body there. The dip of heart(w) is at y = 0.37 * w
- tray(h, floor, wall) shape; an open tray with that outline
- card_holder(w, d, h, slot) a finished block with a slanted slot for cards. on_front(d, z, h) shape; a raised detail on its front, centered at height z. Use the same d
Move flat outlines with translate([x, y]) inside these. For a round outline use circle(d = 90, $fn = 64).`;

export interface Example {
  name: string;
  kind: ProductKind;
  colors: number;
  source: string;
}

export const EXAMPLES: Example[] = [
  { name: "Heart coaster", kind: "coaster", colors: 2, source: `module color1() { body(4) hexagon(100); }
module color2() { on_top(4, 1) { translate([0, -2]) heart(52); outline(2.4) hexagon(94); } }` },
  { name: "Heart bookmark", kind: "bookmark", colors: 2, source: `module color1() { difference() { body(1.4) rounded_rect(32, 130, 6); hole_through(1.4) translate([0, 42]) heart(20); } }
module color2() { on_top(1.4, 0.6) { translate([0, -12]) rotate(90) words("READ", 14); outline(1.8) rounded_rect(28, 126, 4); } }` },
  { name: "Star keychain", kind: "keychain", colors: 2, source: `module color1() { body(3) rounded_rect(56, 28, 6); loop(14, 3); }
module color2() { on_top(3, 1) { translate([-18, 0]) star(14, 5); translate([8, 0]) words("HERO", 7.5); } }` },
  { name: "Tree ornament", kind: "ornament", colors: 2, source: `module color1() { body(3) pine_tree(60); loop(41, 3); }
module color2() { on_top(3, 1) { translate([0, 24]) star(12, 5); translate([-9, -14]) circle(d = 7); translate([10, -10]) circle(d = 7); translate([0, 4]) circle(d = 7); } }` },
  { name: "Moon ornament", kind: "ornament", colors: 1, source: `module color1() { body(3) moon(70); loop(34, 3); }` },
  { name: "Welcome sign", kind: "sign", colors: 3, source: `module color1() { body(3) rounded_rect(150, 60, 8); }
module color2() { on_top(3, 1.2) { words("WELCOME", 15); outline(2.4) rounded_rect(144, 54, 6); } }
module color3() { on_top(3, 1.2) { for (x = [-58, 58]) translate([x, 17]) flower(13, 6); for (x = [-58, 58]) translate([x, -17]) leaf(18); } }` },
  { name: "Egg tray", kind: "tray", colors: 2, source: `module color1() { tray(16, 2, 2.4) egg(90); }
module color2() { on_top(2, 1) flower(40, 6); }` },
  { name: "Shamrock coaster", kind: "coaster", colors: 2, source: `module color1() { body(4) circle(d = 95, $fn = 96); }
module color2() { on_top(4, 1) { shamrock(62); outline(2.4) circle(d = 90, $fn = 96); } }` },
  { name: "Heart card holder", kind: "card holder", colors: 2, source: `module color1() { card_holder(84, 44, 34, 4); }
module color2() { on_front(44, 17, 1) heart(24); }` },
];
