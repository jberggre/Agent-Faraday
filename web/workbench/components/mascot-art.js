/* The three mascots as ASCII sprites. Each non-space cell becomes a particle
 * that the roaming mascot forms, bobs, dissolves and re-forms.
 *
 * Nebula is the God's Eye (the Helix nebula: an ember ring around a blue iris),
 * Buddy is the little guy with ears, and Vesper is the owl. They are drawn by
 * hand to echo the main artwork; they are not sampled from the live face
 * renderer.
 */

export const SPRITES = Object.freeze({
  nebula: [
    "         .  *   .         ",
    "      .:+oOOOOOOo+:.      ",
    "    .+oO#@@@@@@@@#Oo+.    ",
    "   :oO@@##########@@Oo:   ",
    "  :o@@#####+oo+#####@@o:  ",
    " .+O@##+o:.      .:o+##@O+.",
    " :O@#+o.    .oo.    .o+#@O:",
    " +O@#+:    :o@@o:    :+#@O+",
    " :O@#+o.    .oo.    .o+#@O:",
    " .+O@##+o:.      .:o+##@O+.",
    "  :o@@#####+oo+#####@@o:  ",
    "   :oO@@##########@@Oo:   ",
    "    .+oO#@@@@@@@@#Oo+.    ",
    "      .:+oOOOOOOo+:.      ",
    "         .  *   .         ",
  ],
  buddy: [
    "   /\\                /\\   ",
    "  /##\\              /##\\  ",
    " /####\\____________/####\\ ",
    " \\######################/ ",
    "  |####################|  ",
    "  |###  (O)    (O)  ###|  ",
    "  |###   `      `   ###|  ",
    "  |####     __     ####|  ",
    "  |####   \\____/   ####|  ",
    "   \\##################/   ",
    "    `-.____________.-'    ",
    "      /|   ||   |\\        ",
    "     /_|___||___|_\\       ",
  ],
  vesper: [
    "  /\\                  /\\  ",
    " /##\\__.----------.__/##\\ ",
    " \\######################/ ",
    "  /####################\\  ",
    " |###  (@@)    (@@)  ###| ",
    " |###   ``      ``   ###| ",
    " |#####    \\/    #######| ",
    "  \\####   .vvvv.   #####/ ",
    "   \\###  /|||||\\  ####/  ",
    "    `\\## /|||||||\\ ##/'   ",
    "      `-/|||||||||\\-'     ",
    "        ^^^    ^^^        ",
  ],
});

/** Colours by cell, per mascot: [bright, body, dim]. */
export const PALETTES = Object.freeze({
  nebula: { "@": "#9fe3ff", O: "#ff8c42", o: "#5cc8ff", "#": "#2f7fb8", "+": "#ff8c42", ":": "#3f6f9a", ".": "#4a5a78", "*": "#ffd9a8" },
  buddy: { "(": "#3b9eff", ")": "#3b9eff", O: "#9fd2ff", "#": "#e07a1f", "/": "#ffb454", "\\": "#ffb454", _: "#ffb454", "|": "#ffb454", "`": "#ffd9a8", "-": "#ffb454", "'": "#ffb454", ".": "#ffb454" },
  vesper: { "@": "#63e6ff", "(": "#a855f7", ")": "#a855f7", "#": "#5b3fa0", v: "#c4a3ff", "|": "#8a6bd6", "/": "#a855f7", "\\": "#a855f7", _: "#a855f7", "`": "#63e6ff", "^": "#63e6ff", ".": "#a855f7", "-": "#a855f7", "'": "#a855f7" },
});

export const FALLBACK_COLOUR = "#9aa7bd";

/** One entry per non-space cell: its column, row, glyph and colour. */
export function spriteCells(id) {
  const rows = SPRITES[id] || SPRITES.nebula;
  const palette = PALETTES[id] || PALETTES.nebula;
  const cells = [];
  rows.forEach((line, y) => {
    [...line].forEach((ch, x) => {
      if (ch !== " ") cells.push({ x, y, ch, colour: palette[ch] || FALLBACK_COLOUR });
    });
  });
  return cells;
}

export function spriteSize(id) {
  const rows = SPRITES[id] || SPRITES.nebula;
  return { cols: Math.max(...rows.map((line) => line.length)), rows: rows.length };
}
