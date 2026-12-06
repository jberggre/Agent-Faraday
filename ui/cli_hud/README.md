# Terminal God's Eye Nebula

`nebula_hud.py` is Faraday's avatar in a shell: an orange-and-blue eye rendered
as ASCII art with ANSI truecolor, pulled back until it reads as a distant, alive
thing - the eye of a nebula rather than a logo. The orange is burnt rather than
bright, the glyphs are the fine end of the ramp, and most of the frame is the
cold dust the eye has shed. It targets the Ubuntu Desktop workstation and the
portal HUD.

Standard library only. No numpy, no pygame, no fonts — the desktop's own GNOME
Terminal is enough, and the whole file is the renderer.

```bash
python ui/cli_hud/nebula_hud.py            # live, sized to the terminal
python ui/cli_hud/nebula_hud.py --demo     # every mood, hands free
python ui/cli_hud/nebula_hud.py --state thinking
python ui/cli_hud/nebula_hud.py --speak "the gate is armed"
python ui/cli_hud/nebula_hud.py --frames 1 --plain   # one frame, no colour, for a log
python ui/cli_hud/nebula_hud.py --follow  # mood from the agent's pulse, keys off
```

## What is on screen

The nebula is an eye. Two ragged lid lines meet at tapered corners, and a small
dark pupil sits between them, breathing with the mood. Inside the lens the gas
swirls: the middle turns faster than the rim, so the filaments wind into spirals
instead of orbiting as one ring. The lid line runs burnt orange to warm gold
where the strands are brightest, the gas inside it is warm with a dim blue haze
around the pupil, and the cold maroon dust it shed fills most of the frame in
lanes and wisps before fading into the stars. The lens spans 88% of the canvas
width and 62% of its half-height, so there is more sky than gas. Every cell is
one letter or number from a fine brightness ramp (punctuation and thin strokes
first), apart from the `*` and `+` cross of the brightest stars, so the picture
is the same in a colour terminal and in a log.

Angular harmonics at different wavelengths cut the gas into thin strands with
dark gaps. A handful of field stars carry the cross a camera gives them, and
nearly every star has its own phase, speed and glint, so the field shimmers
rather than blinking in step; `--plain` drops the colour and keeps the letters.

## Moods

The HUD events from ARCHITECTURE.md are the states. Each one changes the spin,
the turbulence, the orange/blue balance, the shadow rim and the caption.

| state | key | what changes | caption |
|---|---|---|---|
| `idle` | `i` | slow turn, blue-dominant | "the eye is open." |
| `listening` | `l` | faster turn, brighter rim | "go ahead - I'm here." |
| `thinking` | `t` | 4x spin, more turbulence, lid narrowed to 0.20 | "this one wants the architect." |
| `coding` | `c` | steady turn, tight filaments, focused stare | "writing the diff. holding still." |
| `speaking` | `s` | a line types out; each streamed chunk sends a ripple outward | the line itself |
| `verifying_code` | `v` | fastest turn, cool palette, tight rim | "no artifact leaves unverified." |
| `print_complete` | `p` | slow bloom, warm | "print complete. it is watertight." |
| `sleeping` | `z` | lid down to 0.62: a slit, barely turning, dimmed but still lit | "sleeping. the queue is set to wake me." |
| `thermal_alert` | `a` | jittering rotation, warm flare, lid snapped to 0.32 | "78 C. backing off before it costs us." |

The lid is the eye's expression. A mood carries `lid` (0 open, 1 shut) and the
frame squashes the eye vertically by it, so sleeping is a narrow warm slit,
thinking and coding are narrowed stares, and the alert eye is open and jittering.
Sparky has the same idea in `sparky_hud.MOODS`: `brow`, `eyes` and `mouth`
describe an expression, so a sleeping sun closes its eyes and drifts `Z`s while a
coding one knits its brows and flattens its mouth.

`space` pauses the clock, `d` starts or stops the demo cycle, `q` quits. A slow
blink narrows the eye every 6-11 seconds, with an occasional double-blink, and a
handful of field stars carry a cross. A spoken or streamed line sends a visible
wave out through the eye.

## The console follows the turn

In `faraday` (the console) the face moves on its own; no key is pressed. A
submitted line is `thinking`, a write or shell command (and a workbench tool
call) is `coding`, arriving answer text is `speaking`, and a finished turn waits
in `listening`. After `harness.idle_sleep_s` seconds with no input (default 180)
the waiting face drifts to `sleeping`, and the next input wakes it to
`listening` before the turn starts. `/mood <name>` pins a face by hand; the pin
holds until the next real activity. The state machine is `faraday_ops/mood.py`,
which takes the clock as an argument, so the whole sequence is covered by
`tests/test_mood.py` and a scripted console session in
`tests/test_console_moods.py`.

## Seeing what the terminal is actually told to draw

A palette constant is not what reaches the screen. The console runs in a
pseudo-terminal, and the captured byte stream is decoded back into the final
grid, so the preview reports the luminance the operator would see at each colour
depth:

```bash
python -m faraday_ops.tui.art_preview                      # nebula, idle, truecolor\.
python -m faraday_ops.tui.art_preview --state thinking     # a specific face
python -m faraday_ops.tui.art_preview --character sparky --state coding
python -m faraday_ops.tui.art_preview --term xterm-256color   # the 256-colour fallback
python -m faraday_ops.tui.art_preview --no-art --json      # numbers only
```

It prints the decoded frame in the colours the terminal was given, then the mean
and peak luminance of the art region. `tests/test_art_visibility.py` runs the
same capture for both characters in idle/thinking-or-coding/sleeping, at
truecolor, 256 colours and 16 colours, and asserts the decoded values rather
than the source palette.

## The console column

The conversation console (`faraday`) draws the same picture in a column beside
the text. `NebulaHUD.frame()` returns the cells instead of ANSI so a Textual
widget can paint them. The eye itself is sized from the panel; `NebulaHUD(scale=...)`
sizes the dust field and star camera around it (standalone 0.64, the panel
passes 0.78 so the dust still fills a 28-cell column without being cropped
away). Sparky has the same treatment in `sparky_hud.SparkyScene`.

The column is off by default, cycles with `Ctrl+N` (`off`, nebula, sparky),
persists as a workbench preference, and is pinned per run with
`faraday repl --backdrop nebula`.

## Measured

Rendering cost per frame, Python 3.12, on the development VM (the renderer only;
terminal writes are excluded):

| canvas | ms/frame |
|---|---|
| 96 x 30 | 9.1 |
| 120 x 44 | 17.6 |
| 160 x 50 | 25.8 |

Best of six frames after eight warm-up frames, measured on the dust-heavy
picture with the fine ramp (2026-11-25, Python 3.12). The interactive loop
targets 24 fps (41.7 ms) and sleeps the remainder, so all three canvases hold
the target with headroom; the terminal write is not included in those numbers.
The dust field costs roughly twice the old ring-only pass, which is why the
standalone default also pulls back to 0.64.

And the console column, which advances a frame and builds every row strip, best
of six, at the panel's 10 fps:

| scene | 28x37 | 34x37 | 34x45 |
|---|---|---|---|
| nebula | 3.21 ms | 4.11 ms | 4.79 ms |
| sparky | 0.70 ms | 0.83 ms | 0.96 ms |
