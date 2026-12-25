// Draws a preview picture of the printable parts in their colors. Plain math and no display or graphics
// card, so it works the same in a background service and never competes with a render.
import { deflateSync } from "node:zlib";

type Vec = [number, number, number];
export interface PreviewPart { stl: string; hex: string }

const WIDTH = 1000;
const HEIGHT = 750;
const SCALE = 2; // Drawn at twice the size, then averaged down for smooth edges.
const BACKGROUND: Vec = [246, 244, 240];
const TURN = (-28 * Math.PI) / 180;
const TILT = (52 * Math.PI) / 180;
const LIGHT: Vec = normalize([-0.35, 0.55, 0.76]);

function normalize(v: Vec): Vec {
  const length = Math.hypot(...v) || 1;
  return [v[0] / length, v[1] / length, v[2] / length];
}

/** Turns the model for a three-quarter view from above: x right, y up, z toward the viewer. */
function view([x, y, z]: Vec): Vec {
  const rx = x * Math.cos(TURN) - y * Math.sin(TURN);
  const ry = x * Math.sin(TURN) + y * Math.cos(TURN);
  return [rx, ry * Math.sin(TILT) + z * Math.cos(TILT), -ry * Math.cos(TILT) + z * Math.sin(TILT)];
}

function triangles(stl: string): Vec[][] {
  const points: Vec[] = [];
  for (const m of stl.matchAll(/vertex\s+(\S+)\s+(\S+)\s+(\S+)/g)) points.push(view([Number(m[1]), Number(m[2]), Number(m[3])]));
  const out: Vec[][] = [];
  for (let i = 0; i + 2 < points.length; i += 3) out.push([points[i], points[i + 1], points[i + 2]]);
  return out;
}

const CRC = Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});

function chunk(type: string, data: Buffer): Buffer {
  const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
  let crc = 0xffffffff;
  for (const byte of body) crc = CRC[(crc ^ byte) & 255] ^ (crc >>> 8);
  const out = Buffer.alloc(body.length + 8);
  out.writeUInt32BE(data.length, 0);
  body.copy(out, 4);
  out.writeUInt32BE((crc ^ 0xffffffff) >>> 0, body.length + 4);
  return out;
}

function encodePng(rgb: Buffer, width: number, height: number): Buffer {
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header.set([8, 2, 0, 0, 0], 8);
  const rows = Buffer.alloc((width * 3 + 1) * height);
  for (let y = 0; y < height; y++) rgb.copy(rows, y * (width * 3 + 1) + 1, y * width * 3, (y + 1) * width * 3);
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", header), chunk("IDAT", deflateSync(rows)), chunk("IEND", Buffer.alloc(0))]);
}

/** Returns PNG bytes, or null when there is nothing to draw. */
export function drawPreview(parts: PreviewPart[]): Buffer | null {
  const shapes = parts.map((part) => ({ tris: triangles(part.stl), rgb: [1, 3, 5].map((i) => parseInt(part.hex.slice(i, i + 2), 16)) as Vec }));
  let [minX, minY, maxX, maxY] = [Infinity, Infinity, -Infinity, -Infinity];
  for (const { tris } of shapes) for (const tri of tris) for (const [x, y] of tri) {
    minX = Math.min(minX, x); maxX = Math.max(maxX, x); minY = Math.min(minY, y); maxY = Math.max(maxY, y);
  }
  if (!Number.isFinite(minX) || maxX - minX <= 0 || maxY - minY <= 0) return null;

  const w = WIDTH * SCALE;
  const h = HEIGHT * SCALE;
  const zoom = 0.84 * Math.min(w / (maxX - minX), h / (maxY - minY));
  const toScreen = ([x, y, z]: Vec): Vec => [w / 2 + (x - (minX + maxX) / 2) * zoom, h / 2 - (y - (minY + maxY) / 2) * zoom, z];
  const depth = new Float32Array(w * h).fill(-Infinity);
  const color = new Float32Array(w * h * 3);
  for (let i = 0; i < w * h; i++) color.set(BACKGROUND, i * 3);

  for (const { tris, rgb } of shapes) {
    for (const tri of tris) {
      const [a, b, c] = tri;
      const u: Vec = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
      const v: Vec = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
      const n = normalize([u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]);
      if (n[2] <= 0) continue; // Faces away from the viewer.
      const shade = 0.42 + 0.58 * Math.max(0, n[0] * LIGHT[0] + n[1] * LIGHT[1] + n[2] * LIGHT[2]);
      const [p, q, r] = [toScreen(a), toScreen(b), toScreen(c)];
      const area = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]);
      if (area === 0) continue;
      const x0 = Math.max(0, Math.floor(Math.min(p[0], q[0], r[0])));
      const x1 = Math.min(w - 1, Math.ceil(Math.max(p[0], q[0], r[0])));
      const y0 = Math.max(0, Math.floor(Math.min(p[1], q[1], r[1])));
      const y1 = Math.min(h - 1, Math.ceil(Math.max(p[1], q[1], r[1])));
      for (let y = y0; y <= y1; y++) {
        for (let x = x0; x <= x1; x++) {
          const px = x + 0.5;
          const py = y + 0.5;
          const wq = ((px - p[0]) * (r[1] - p[1]) - (py - p[1]) * (r[0] - p[0])) / area;
          const wr = ((q[0] - p[0]) * (py - p[1]) - (q[1] - p[1]) * (px - p[0])) / area;
          if (wq < 0 || wr < 0 || wq + wr > 1) continue;
          const z = p[2] + wq * (q[2] - p[2]) + wr * (r[2] - p[2]);
          const i = y * w + x;
          if (z <= depth[i]) continue;
          depth[i] = z;
          color[i * 3] = rgb[0] * shade; color[i * 3 + 1] = rgb[1] * shade; color[i * 3 + 2] = rgb[2] * shade;
        }
      }
    }
  }

  const out = Buffer.alloc(WIDTH * HEIGHT * 3);
  for (let y = 0; y < HEIGHT; y++) for (let x = 0; x < WIDTH; x++) for (let k = 0; k < 3; k++) {
    let sum = 0;
    for (let sy = 0; sy < SCALE; sy++) for (let sx = 0; sx < SCALE; sx++) sum += color[((y * SCALE + sy) * w + x * SCALE + sx) * 3 + k];
    out[(y * WIDTH + x) * 3 + k] = Math.round(sum / (SCALE * SCALE));
  }
  return encodePng(out, WIDTH, HEIGHT);
}
