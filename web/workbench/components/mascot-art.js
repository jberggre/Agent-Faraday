/* The three mascots as ASCII sprites. Each non-space cell becomes a particle
 * that the roaming mascot forms, bobs, flows and re-forms across the wings.
 *
 * All three share the Helix Nebula deep cobalt-blue, luminous cyan, and warm
 * ember-orange/gold palette: Nebula is the ovular God's Eye, Sparky is the
 * friendly chubby-faced humanoid formed from the clouds, and Vesper is the
 * wise, curious owl that realigns when the nebula spins.
 */

export const SPRITES = Object.freeze({
  nebula: [
    "            .   : * :   .            ",
    "       ..::;===++OOO++===;::..       ",
    "     .:;=++OOOO##@@@##OOOO++=;:.     ",
    "   .:;=+OO###@@oo:::oo@@###OO+=;:.   ",
    "  :;+O##@@oo::.       .::oo@@##O+;:  ",
    " :+O##@oo:.     .ooo.     .:oo@##O+: ",
    ":+O#@o:.     .:o@@*@@o:.     .:o@#O+:",
    " :+O##@oo:.     .ooo.     .:oo@##O+: ",
    "  :;+O##@@oo::.       .::oo@@##O+;:  ",
    "   .:;=+OO###@@oo:::oo@@###OO+=;:.   ",
    "     .:;=++OOOO##@@@##OOOO++=;:.     ",
    "       ..::;===++OOO++===;::..       ",
    "            .   : * :   .            ",
  ],
  sparky: [
    "           .   : * :   .           ",
    "       ..:;==+OOOOOOO+==;:..       ",
    "     .:;=+O##@@ooooo@@##O+=;:.     ",
    "   .:;+O#@o::.       .::o@#O+;:.   ",
    "  :;+O#@o:.  .-.   .-.  .:o@#O+;:  ",
    " :+O#@o:.   (@*)   (*@)   .:o@#O+: ",
    " :+O#@o:   ~           ~   :o@#O+: ",
    " :;+O#@o:  ~~  \\___/  ~~  :o@#O+;: ",
    "  :;+O##@o:.   `---'   .:o@##O+;:  ",
    "   .:;=+O##@o:.     .:o@##O+=;:.   ",
    "     ..:;==+OO##ooo##OO+==;:..     ",
    "         ..::;===+===;::..         ",
    "              .  *  .              ",
  ],
  vesper: [
    "             .   *   .             ",
    "      .:;=~o+:.     .:+o~=;:.      ",
    "    .:;+O#@@o;=======;o@@#O+;:.    ",
    "   :;+O#@o:.  .-----.  .:o@#O+;:   ",
    "  :+O#@o:. .( (O) (O) ). .:o@#O+:  ",
    " :+O#@o:  (   `-.v.-'   )  :o@#O+: ",
    "  :;+O#@o:  \\  ~ ~ ~  /  :o@#O+;:  ",
    "   :;+O#@o: ( ^ ^ ^ ^ ) :o@#O+;:   ",
    "    .:;+O#@: \\ ~ ~ ~ / :@#O+;:.    ",
    "      .:;=+O# `-----' #O+=;:.      ",
    '        ..:;==--"-"--==;:..        ',
    "           ..::;===;::..           ",
    "              .  *  .              ",
  ],
});

/** Colours by cell, per mascot — unified deep cobalt blue & ember gold. */
export const PALETTES = Object.freeze({
  nebula: {
    ".": "#2b5cb8",
    ":": "#3575de",
    ";": "#3e88f0",
    "=": "#4a97ff",
    "+": "#e87224",
    O: "#ff9238",
    "#": "#ffba4c",
    "@": "#5cc8ff",
    o: "#9be6ff",
    "*": "#f4fbff",
  },
  sparky: {
    ".": "#2b5cb8",
    ":": "#3575de",
    ";": "#3e88f0",
    "=": "#4a97ff",
    "@": "#68d8ff",
    o: "#9be6ff",
    "+": "#e87224",
    O: "#ff9238",
    "#": "#ffba4c",
    "~": "#ff9e5e",
    "\\": "#ffc46b",
    "/": "#ffc46b",
    _: "#ffc46b",
    "`": "#ffe0a8",
    "'": "#ffe0a8",
    "(": "#58beff",
    ")": "#58beff",
    "-": "#9be6ff",
    "*": "#f4fbff",
  },
  vesper: {
    ".": "#2b5cb8",
    ":": "#316dd1",
    ";": "#3b80ea",
    "=": "#4a97ff",
    "@": "#5cc8ff",
    o: "#8ee3ff",
    "(": "#78d9ff",
    ")": "#78d9ff",
    "/": "#59abef",
    "\\": "#59abef",
    "~": "#9be6ff",
    "^": "#bceeff",
    "`": "#78d9ff",
    "'": "#78d9ff",
    "-": "#5498d8",
    "+": "#e87224",
    O: "#ffbe44",
    "#": "#ff9436",
    v: "#ffbe44",
    '"': "#ffbe44",
    "*": "#fff4d2",
  },
});

export const FALLBACK_COLOUR = "#9aa7bd";

function cellRole(id, x, y) {
  if (id === "nebula") {
    return y >= 5 && y <= 7 && x >= 13 && x <= 23 ? "eye" : "body";
  }
  if (id === "sparky") {
    if (y === 4 && x >= 12 && x <= 22) return "brow";
    if (y === 5 && x >= 11 && x <= 23) return "eye";
    if (y >= 6 && y <= 8 && x >= 10 && x <= 24) return "face";
    return "body";
  }
  if (id === "vesper") {
    if (y === 4 && x >= 13 && x <= 21) return "eye";
    if (y === 5 && x >= 13 && x <= 21) return "face";
    return "body";
  }
  return "body";
}

/** One entry per non-space cell: its column, row, glyph, colour, and facial role. */
export function spriteCells(id) {
  const rows = SPRITES[id] || SPRITES.nebula;
  const palette = PALETTES[id] || PALETTES.nebula;
  const cells = [];
  rows.forEach((line, y) => {
    [...line].forEach((ch, x) => {
      if (ch !== " ") {
        cells.push({
          x,
          y,
          ch,
          colour: palette[ch] || FALLBACK_COLOUR,
          role: cellRole(id, x, y),
        });
      }
    });
  });
  return cells;
}

export function spriteSize(id) {
  const rows = SPRITES[id] || SPRITES.nebula;
  return { cols: Math.max(...rows.map((line) => line.length)), rows: rows.length };
}
