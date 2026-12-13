export async function captureStill(stream, video, canvas) {
  try {
    video.srcObject = stream;
    await video.play?.();
    if (!video.videoWidth || !video.videoHeight) {
      await new Promise((resolve, reject) => {
        const timeout = setTimeout(() => reject(new Error("The picture did not become ready.")), 5000);
        video.addEventListener("loadeddata", () => {
          clearTimeout(timeout);
          resolve();
        }, { once: true });
        video.addEventListener("error", () => {
          clearTimeout(timeout);
          reject(new Error("The picture could not be read."));
        }, { once: true });
      });
    }
    const scale = Math.min(1, 2048 / Math.max(video.videoWidth, video.videoHeight));
    canvas.width = Math.max(1, Math.floor(video.videoWidth * scale));
    canvas.height = Math.max(1, Math.floor(video.videoHeight * scale));
    const context = canvas.getContext("2d");
    if (!context) throw new Error("Picture capture is unavailable.");
    context.drawImage(video, 0, 0, canvas.width, canvas.height);
    for (const track of stream?.getTracks?.() || []) track.stop();
    return await new Promise((resolve, reject) => {
      canvas.toBlob((blob) => blob ? resolve(blob) : reject(new Error("The picture could not be saved.")), "image/jpeg", 0.88);
    });
  } finally {
    for (const track of stream?.getTracks?.() || []) track.stop();
    video.srcObject = null;
  }
}

export class Sight {
  constructor({ api, indicator, note, onPicture }) {
    this.api = api;
    this.indicator = indicator;
    this.note = note;
    this.onPicture = onPicture;
    this.activeStream = null;
    this.onPageHide = () => this.stopTracks();
    this._onVisibilityChange = () => {
      if (globalThis.document?.hidden) this.stopTracks();
    };
    globalThis.addEventListener?.("pagehide", this.onPageHide);
    globalThis.document?.addEventListener?.("visibilitychange", this._onVisibilityChange);
  }

  async take(kind) {
    const media = globalThis.navigator?.mediaDevices;
    if (!media) {
      this.note.textContent = "This device cannot capture pictures.";
      return;
    }
    const acquire = kind === "camera"
      ? () => media.getUserMedia({ video: true, audio: false })
      : () => media.getDisplayMedia({ video: true, audio: false });
    let stream;
    const video = globalThis.document.createElement("video");
    const canvas = globalThis.document.createElement("canvas");
    try {
      stream = await acquire();
      this.activeStream = stream;
      this.indicator.hidden = false;
      this.note.textContent = kind === "camera" ? "Camera is open for one picture." : "Screen sharing is open for one picture.";
      const blob = await captureStill(stream, video, canvas);
      this.activeStream = null;
      this.indicator.hidden = true;
      const url = URL.createObjectURL(blob);
      this.onPicture({ blob, url, name: `${kind}-picture.jpg` });
      this.note.textContent = "Picture captured. Review it before attaching.";
    } catch (error) {
      this.stopTracks();
      this.note.textContent = error?.message || "The picture could not be captured.";
    }
  }

  stopTracks() {
    for (const track of this.activeStream?.getTracks?.() || []) track.stop();
    this.activeStream = null;
    if (this.indicator) this.indicator.hidden = true;
  }

  destroy() {
    this.stopTracks();
    globalThis.removeEventListener?.("pagehide", this.onPageHide);
    globalThis.document?.removeEventListener?.("visibilitychange", this._onVisibilityChange);
  }
}
