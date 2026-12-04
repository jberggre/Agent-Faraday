/* Small, self-contained ambient wallpaper. The Nebula image is local to the
 * workbench; the fallback stays procedural so a missing asset never leaves a
 * blank surface. It stops animating when reduced motion is requested.
 */

const NEBULA_IMAGE = "/faraday/assets/media/nebula-wallpaper.webp";

export class Wallpaper {
  constructor(canvas) {
    this.canvas = canvas || null;
    this.mode = "off";
    this.reducedMotion = false;
    this.frame = 0;
    this.started = false;
    this.width = 0;
    this.height = 0;
    this.nebulaImage = null;
    this.nebulaImageState = "idle";
  }

  setMode(mode, { reducedMotion = false } = {}) {
    this.mode = ["off", "nebula", "buddy", "vesper", "bare"].includes(mode) ? mode : "off";
    this.reducedMotion = Boolean(reducedMotion) || globalThis.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    this.stop();
    if (!this.canvas || this.mode === "off" || this.mode === "bare") {
      this.clear();
      return;
    }
    if (this.mode === "nebula") this.loadNebula();
    this.resize();
    this.draw(0);
    if (!this.reducedMotion) this.start();
  }

  clear() {
    if (!this.canvas) return;
    const context = this.canvas.getContext?.("2d");
    if (context) context.clearRect(0, 0, this.canvas.width || 0, this.canvas.height || 0);
    this.canvas.style.opacity = "0";
  }

  resize() {
    if (!this.canvas) return;
    const scale = Math.min(2, globalThis.devicePixelRatio || 1);
    this.width = this.canvas.clientWidth || 900;
    this.height = this.canvas.clientHeight || 600;
    this.canvas.width = Math.max(1, Math.floor(this.width * scale));
    this.canvas.height = Math.max(1, Math.floor(this.height * scale));
    this.context = this.canvas.getContext?.("2d");
    this.context?.setTransform(scale, 0, 0, scale, 0, 0);
    this.canvas.style.opacity = "1";
  }

  loadNebula() {
    if (this.nebulaImageState !== "idle") return;
    const ImageCtor = globalThis.Image;
    if (!ImageCtor) {
      this.nebulaImageState = "failed";
      return;
    }
    this.nebulaImageState = "loading";
    const image = new ImageCtor();
    image.decoding = "async";
    image.onload = () => {
      this.nebulaImageState = "ready";
      if (this.mode === "nebula" && this.context) this.draw(this.frame);
    };
    image.onerror = () => {
      this.nebulaImageState = "failed";
    };
    this.nebulaImage = image;
    image.src = NEBULA_IMAGE;
  }

  start() {
    if (this.started || !this.canvas) return;
    this.started = true;
    const tick = (time) => {
      if (!this.started) return;
      this.frame = time / 1000;
      this.draw(this.frame);
      this.animation = requestAnimationFrame(tick);
    };
    this.animation = requestAnimationFrame(tick);
  }

  stop() {
    this.started = false;
    if (this.animation) cancelAnimationFrame(this.animation);
    this.animation = 0;
  }

  destroy() {
    this.stop();
    this.clear();
    if (this.nebulaImage) {
      this.nebulaImage.onload = null;
      this.nebulaImage.onerror = null;
    }
    this.nebulaImage = null;
    this.nebulaImageState = "idle";
    this.canvas = null;
  }

  draw(time) {
    if (!this.context) return;
    const context = this.context;
    context.clearRect(0, 0, this.width, this.height);
    if (this.mode === "nebula") this.drawNebula(context, time);
    else if (this.mode === "buddy") this.drawBuddy(context, time);
    else if (this.mode === "vesper") this.drawVesper(context, time);
  }

  drawNebula(context, time) {
    const image = this.nebulaImage;
    if (image?.complete && image.naturalWidth > 0) {
      this.drawNebulaImage(context, time, image);
      return;
    }
    this.drawNebulaFallback(context, time);
  }

  drawNebulaImage(context, time, image) {
    const width = this.width;
    const height = this.height;
    const motion = this.reducedMotion ? 0 : time;
    const zoom = 1.055 + Math.sin(motion * 0.02) * 0.008;
    const scale = Math.max(width / image.naturalWidth, height / image.naturalHeight) * zoom;
    const drawWidth = image.naturalWidth * scale;
    const drawHeight = image.naturalHeight * scale;
    const x = (width - drawWidth) / 2 + Math.sin(motion * 0.028) * 7;
    const y = (height - drawHeight) / 2 + Math.cos(motion * 0.023) * 4;

    context.save();
    context.fillStyle = "#040810";
    context.fillRect(0, 0, width, height);
    try {
      context.drawImage(image, x, y, drawWidth, drawHeight);
    } catch {
      context.restore();
      this.drawNebulaFallback(context, time);
      return;
    }
    context.restore();

    const radius = Math.max(width, height) * 0.7;
    const vignette = context.createRadialGradient(width * 0.52, height * 0.44, Math.min(width, height) * 0.2, width * 0.52, height * 0.44, radius);
    vignette.addColorStop(0, "rgba(4, 8, 16, 0)");
    vignette.addColorStop(0.7, "rgba(4, 8, 16, 0.08)");
    vignette.addColorStop(1, "rgba(4, 8, 16, 0.62)");
    context.fillStyle = vignette;
    context.fillRect(0, 0, width, height);
  }

  drawNebulaFallback(context, time) {
    const bg = context.createLinearGradient(0, 0, this.width, this.height);
    bg.addColorStop(0, "#040810");
    bg.addColorStop(0.55, "#08132a");
    bg.addColorStop(1, "#100b24");
    context.fillStyle = bg;
    context.fillRect(0, 0, this.width, this.height);
    const cx = this.width * 0.62;
    const cy = this.height * 0.48;
    for (let index = 0; index < 5; index += 1) {
      const radius = 100 + index * 52 + Math.sin(time * 0.18 + index) * 8;
      context.beginPath();
      context.ellipse(cx, cy, radius, radius * 0.48, -0.45 + Math.sin(time * 0.08 + index) * 0.04, 0, Math.PI * 2);
      context.strokeStyle = `rgba(${index % 2 ? "88, 196, 255" : "255, 157, 77"}, ${0.13 - index * 0.018})`;
      context.lineWidth = 1.2;
      context.stroke();
    }
    for (let index = 0; index < 42; index += 1) {
      const x = ((index * 137.5) % this.width + time * (index % 3 + 1) * 0.6) % this.width;
      const y = (index * 83.1) % this.height;
      context.fillStyle = `rgba(214, 232, 255, ${0.12 + (index % 5) * 0.045})`;
      context.fillRect(x, y, index % 7 === 0 ? 2 : 1, index % 7 === 0 ? 2 : 1);
    }
  }

  drawBuddy(context, time) {
    const bg = context.createRadialGradient(this.width * 0.62, this.height * 0.38, 20, this.width * 0.62, this.height * 0.38, this.width * 0.7);
    bg.addColorStop(0, "#10182a");
    bg.addColorStop(1, "#070a12");
    context.fillStyle = bg;
    context.fillRect(0, 0, this.width, this.height);
    const bob = Math.sin(time * 0.7) * 3;
    const x = this.width * 0.68;
    const y = this.height * 0.42 + bob;
    context.save();
    context.globalAlpha = 0.22;
    context.fillStyle = "#ffd166";
    context.beginPath();
    context.moveTo(x - 62, y - 44);
    context.lineTo(x - 30, y - 122);
    context.lineTo(x + 4, y - 54);
    context.closePath();
    context.fill();
    context.beginPath();
    context.moveTo(x + 24, y - 54);
    context.lineTo(x + 62, y - 122);
    context.lineTo(x + 88, y - 38);
    context.closePath();
    context.fill();
    context.fillStyle = "#8be9fd";
    context.beginPath();
    context.arc(x + 4, y, 96, 0, Math.PI * 2);
    context.fill();
    context.fillStyle = "#0b1020";
    context.beginPath();
    context.arc(x - 22, y - 10, 12, 0, Math.PI * 2);
    context.arc(x + 42, y - 10, 12, 0, Math.PI * 2);
    context.fill();
    context.strokeStyle = "#0b1020";
    context.lineWidth = 5;
    context.beginPath();
    context.arc(x + 10, y + 18, 26, 0.1, Math.PI - 0.1);
    context.stroke();
    context.restore();
  }

  drawVesper(context, time) {
    const motion = this.reducedMotion ? 0 : time;
    const bg = context.createRadialGradient(this.width * 0.65, this.height * 0.36, 24, this.width * 0.65, this.height * 0.36, Math.max(this.width, this.height) * 0.72);
    bg.addColorStop(0, "#17112b");
    bg.addColorStop(0.55, "#0b0b1a");
    bg.addColorStop(1, "#05070e");
    context.fillStyle = bg;
    context.fillRect(0, 0, this.width, this.height);
    context.save();
    for (let index = 0; index < 36; index += 1) {
      const x = ((index * 151.3) % Math.max(1, this.width) + motion * (index % 2 ? 0.5 : -0.35) + this.width) % Math.max(1, this.width);
      const y = (index * 97.7) % Math.max(1, this.height);
      const radius = index % 6 === 0 ? 1.8 : 1;
      context.fillStyle = index % 5 === 0
        ? `rgba(255, 196, 120, ${0.14 + (index % 4) * 0.04})`
        : `rgba(176, 152, 255, ${0.13 + (index % 4) * 0.045})`;
      context.fillRect(x, y, radius, radius);
    }
    context.restore();
  }
}
