export type NebulaPhase =
  | 'idle'
  | 'thinking'
  | 'wonder'
  | 'affection'
  | 'excited'
  | 'melancholy'
  | 'overheating'
  | 'sleeping';

export type PersonaId = 'nebula' | 'sparky' | 'vesper';

export type CycleMode = 'auto' | 'manual';

export type DensityPreset = 'fine' | 'medium' | 'bold';

export type ColorPaletteId = 'classic' | 'supernova' | 'deep-space' | 'aurora' | 'custom';

export interface CustomPaletteHex {
  primary: string;
  secondary: string;
  core: string;
}

export interface ColorPalettePreset {
  id: Exclude<ColorPaletteId, 'custom'>;
  label: string;
  description: string;
  colors: CustomPaletteHex;
}

export interface AvatarThemeColors {
  primaryDeep: RGB;
  primaryBright: RGB;
  primaryIdle: RGB;
  secondaryDeep: RGB;
  secondaryBright: RGB;
  secondaryIdle: RGB;
  coreGlow: RGB;
}

export interface RGB {
  r: number;
  g: number;
  b: number;
}

export interface PhasePalette {
  bg: RGB;
  outerNebula: RGB;
  midSwirl: RGB;
  iris: RGB;
  core: RGB;
  catchlight: RGB;
  lidTint: RGB;
}

export interface PhaseParameters {
  eyelidOpenness: number; // 0.12 (sleeping slit) .. 1.0 (wide open)
  browFurrow: number; // -0.2 (arched) .. 0 (neutral) .. +0.82 (fierce V-scowl)
  pupilRadius: number; // 0.11 (overheating glare) .. 0.24 (excited dilation)
  swirlSpeed: number; // radians/sec base rotation speed
  swirlTwist: number; // vortex shear intensity
  turbulence: number; // FBM domain warp intensity
  breathRate: number; // breathing frequency (rad/sec)
  breathAmp: number; // breathing expansion amplitude
  ringResonance: number; // concentric thinking waves (0..1)
  flareIntensity: number; // cometary bursts & plasma arcs (0..1)
  sparkleRate: number; // animated ASCII scintillation
  tremor: number; // seismic jitter amplitude (overheating)
  luminance: number; // overall brightness scale
  gazeWanderAmp: number; // autonomous eye gaze drift amplitude
  gazeWanderSpeed: number; // autonomous gaze movement speed
  smileCurve: number; // -0.7 (overheating grimace) .. 0.1 (idle resting) .. +0.96 (excited grin)
  mouthOpenness: number; // 0.04 (closed line) .. 0.56 (excited open)
  cheekGlow: number; // warm orange blush/energy on Sparky's cheeks (0..1)
  idleCalm: number; // 1 in idle, 0 in active moods — shapes calm neutral posture & distinct look
  wonderWeight: number; // 0..1 cosmic awe & wide-eyed stargazing wonder
  affectionWeight: number; // 0..1 warm celestial love, smiling eyes & floating star-hearts
  melancholyWeight: number; // 0..1 tender wistful longing & soft stardust teardrops
  palette: PhasePalette;
}

export interface SpeechEnvelope {
  level: number; // 0..1 instantaneous vocal loudness/aperture
  syllable: number; // 0..1 fast jaw/pulse articulation
  vowelWidth: number; // -1 (narrow "oo") .. +1 (wide "ee/ah")
  cadencePhase: number; // running phase for acoustic wavefront propagation
}

export interface PhaseMeta {
  id: NebulaPhase;
  label: string;
  subtitle: string;
  sparkySubtitle: string;
  vesperSubtitle: string;
  glyphRamp: string;
  accentHex: string;
  shortcut: string;
}

export interface PersonaMeta {
  id: PersonaId;
  label: string;
  displayTitle: string;
}

export interface Ripple {
  x: number; // normalized eye space
  y: number;
  startTime: number;
  strength: number;
}

export type SatelliteKind = 'moon' | 'ringed' | 'probe';

export interface SatelliteState {
  id: number;
  kind: SatelliteKind;
  x: number;
  y: number;
  z: number; // -1 behind avatar .. +1 in front of avatar
  vx: number;
  vy: number;
  radius: number;
  angle: number;
  baseColor: RGB;
  highlightColor: RGB;
  trail: Array<{ x: number; y: number; z: number }>;
  focusGlow: number;
}

export interface SatelliteInteraction {
  focusedIndex: number;
  focusStrength: number;
  targetGazeX: number;
  targetGazeY: number;
  moonX: number;
  moonY: number;
  moonZ: number;
  interactionPhase: number;
  kind: 'glance' | 'scan' | 'play' | 'cool' | 'dream';
}

export interface CommuningEntity {
  id: number;
  x: number;
  y: number;
  kind: 'weaver' | 'choir' | 'echo';
  primaryColor: RGB;
  accentColor: RGB;
  activity: number; // 0..1 how strongly this entity is currently transmitting/receiving
  direction: number; // +1 outbound (avatar -> entity), -1 inbound (entity -> avatar)
  streamPhase: number;
  streamCurve: number; // signed perpendicular bow of the collaboration arc
}

export interface CommuningState {
  blend: number; // 0..1 smooth fade-in/out
  cameraZoom: number; // 1.0 (close-up) .. ~2.15 (pulled back / zoomed out into cosmic huddle)
  avatarOffsetY: number; // 0.0 .. ~0.42 (seats avatar at front-bottom of the huddle)
  nexusX: number; // shared confluence center X in screen coords
  nexusY: number; // shared confluence center Y in screen coords
  entities: CommuningEntity[];
  activeEntityIndex: number;
  targetGazeX: number;
  targetGazeY: number;
  pulseLevel: number; // 0..1 ethereal telepathic resonance pulse
}

export interface NebulaFrameState {
  time: number;
  phase: NebulaPhase;
  persona: PersonaId;
  fromPersona?: PersonaId;
  morphProgress?: number; // 0..1 smooth transition from fromPersona to persona
  personaMorph: number; // legacy 0..1 (0 = Nebula, 1 = Sparky)
  isTalking: boolean;
  talkBlend: number; // 0..1 smooth fade-in/out of talking state
  isCommuning?: boolean;
  communeBlend?: number; // 0..1 smooth fade-in/out of communing mode
  communing?: CommuningState | null;
  speech: SpeechEnvelope;
  params: PhaseParameters;
  glyphRamp: string;
  gazeX: number;
  gazeY: number;
  blinkFactor: number; // 0 (open) .. 1 (closed)
  ripples: Ripple[];
  satellites?: SatelliteState[];
  satelliteInteraction?: SatelliteInteraction | null;
  themeColors?: AvatarThemeColors;
  reducedMotion: boolean;
}

export interface AsciiCell {
  char: string;
  r: number;
  g: number;
  b: number;
  alpha: number;
}

export interface DensityConfig {
  id: DensityPreset;
  label: string;
  fontSizeDesktop: number;
  fontSizeMobile: number;
  charWidthRatio: number;
  lineHeightRatio: number;
}
