export interface ThermalReading {
  gpuC?: number | null;
  cpuC?: number | null;
}

export interface ThermalThresholds {
  gpuPauseC: number;
  gpuResumeC: number;
  cpuPauseC: number;
  cpuResumeC: number;
}

export interface ThermalState {
  paused: boolean;
  reason?: string;
  gpuC?: number;
  cpuC?: number;
}

export type ThermalReader = () => ThermalReading | Promise<ThermalReading>;

export const DEFAULT_THERMAL_THRESHOLDS: Readonly<ThermalThresholds> = {
  gpuPauseC: 78,
  gpuResumeC: 70,
  cpuPauseC: 95,
  cpuResumeC: 85,
};

export const INITIAL_THERMAL_STATE: Readonly<ThermalState> = {
  paused: false,
};

function sanitizeTemp(value: number | null | undefined): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function resolveThresholds(overrides?: Partial<ThermalThresholds>): ThermalThresholds {
  return {
    gpuPauseC: sanitizeTemp(overrides?.gpuPauseC) ?? DEFAULT_THERMAL_THRESHOLDS.gpuPauseC,
    gpuResumeC: sanitizeTemp(overrides?.gpuResumeC) ?? DEFAULT_THERMAL_THRESHOLDS.gpuResumeC,
    cpuPauseC: sanitizeTemp(overrides?.cpuPauseC) ?? DEFAULT_THERMAL_THRESHOLDS.cpuPauseC,
    cpuResumeC: sanitizeTemp(overrides?.cpuResumeC) ?? DEFAULT_THERMAL_THRESHOLDS.cpuResumeC,
  };
}

function buildState(paused: boolean, reason: string | undefined, gpuC: number | undefined, cpuC: number | undefined): ThermalState {
  const next: ThermalState = { paused };
  if (reason !== undefined) next.reason = reason;
  if (gpuC !== undefined) next.gpuC = gpuC;
  if (cpuC !== undefined) next.cpuC = cpuC;
  return next;
}

export function evaluateThermal(
  state: ThermalState,
  reading: ThermalReading,
  thresholds?: Partial<ThermalThresholds>,
): ThermalState {
  const t = resolveThresholds(thresholds);
  const gpuC = sanitizeTemp(reading?.gpuC);
  const cpuC = sanitizeTemp(reading?.cpuC);

  const gpuHot = gpuC !== undefined && gpuC >= t.gpuPauseC;
  const cpuHot = cpuC !== undefined && cpuC >= t.cpuPauseC;

  if (gpuHot || cpuHot) {
    const reasons: string[] = [];
    if (gpuHot) reasons.push(`GPU ${gpuC}C >= ${t.gpuPauseC}C`);
    if (cpuHot) reasons.push(`CPU ${cpuC}C >= ${t.cpuPauseC}C`);
    return buildState(true, `Thermal pause: ${reasons.join(", ")}`, gpuC, cpuC);
  }

  if (state.paused) {
    const gpuStillWarm = gpuC !== undefined && gpuC > t.gpuResumeC;
    const cpuStillWarm = cpuC !== undefined && cpuC > t.cpuResumeC;
    const missingReadings = gpuC === undefined && cpuC === undefined;
    if (gpuStillWarm || cpuStillWarm || missingReadings) {
      return buildState(true, state.reason ?? "Thermal pause: awaiting cooldown", gpuC, cpuC);
    }
    return buildState(false, undefined, gpuC, cpuC);
  }

  return buildState(false, undefined, gpuC, cpuC);
}

export interface ThermalGuard {
  sample(): Promise<ThermalState>;
  getState(): ThermalState;
  reset(): ThermalState;
}

export function createThermalGuard(options: {
  reader?: ThermalReader;
  thresholds?: Partial<ThermalThresholds>;
  initialState?: ThermalState;
} = {}): ThermalGuard {
  const reader: ThermalReader = options.reader ?? (() => ({}));
  const thresholds = options.thresholds;
  let state: ThermalState = options.initialState ? { ...options.initialState } : { ...INITIAL_THERMAL_STATE };

  return {
    async sample(): Promise<ThermalState> {
      const reading = await reader();
      state = evaluateThermal(state, reading ?? {}, thresholds);
      return state;
    },
    getState(): ThermalState {
      return state;
    },
    reset(): ThermalState {
      state = { ...INITIAL_THERMAL_STATE };
      return state;
    },
  };
}
