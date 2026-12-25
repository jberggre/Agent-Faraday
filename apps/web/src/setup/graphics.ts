// What the setup screens say about this computer's graphics. Says what was seen and what was not tried.
import type { SetupMachine } from "@faraday/protocol";

const UNSIZED = {
  nvidia: "NVIDIA graphics found, but its driver did not answer, so Faraday can't see how much memory it has. Estimates assume models run on the processor.",
  amd: "AMD graphics found, without enough memory of its own to size models against. Estimates assume models run on the processor.",
  intel: "Intel graphics found. Faraday can't tell whether models can use it, so estimates assume they run on the processor.",
  apple: "Apple graphics found. It shares the computer's memory and Ollama can use it. Faraday has not been tested on a Mac, so estimates are cautious.",
};

export function graphicsLine(machine: Pick<SetupMachine, "gpu" | "otherGraphics">): string {
  const { gpu, otherGraphics } = machine;
  if (gpu) {
    const size = `${gpu.name}, ${(gpu.vramMb / 1024).toFixed(1)} GB of graphics memory`;
    if (gpu.vendor !== "amd") return size;
    return `${size}. Faraday has not been tested with AMD, and Ollama does not support every AMD card. If yours is not supported, models run on the processor.`;
  }
  if (otherGraphics) return UNSIZED[otherGraphics];
  return "Faraday found no graphics card it can read. Estimates assume models run on the processor, which is slower.";
}
