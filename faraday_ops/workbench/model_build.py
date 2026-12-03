"""The model_build tool: openscad to an STL and a preview image, the same way every time."""
from __future__ import annotations

from pathlib import Path

from .. import printcheck
from ..geometry import read_stl_triangles
from .tools_base import ToolContext, ToolError, ToolPreview, ToolResult


def stl_argv(scad: str) -> list[str]:
    return ["openscad", "-o", scad.removesuffix(".scad") + ".stl", scad]


def png_argv(scad: str, size: int) -> list[str]:
    return [
        "xvfb-run", "-a", "openscad", "-o", scad.removesuffix(".scad") + ".png", "--render",
        f"--imgsize={size},{size}", "--viewall", "--autocenter", "--colorscheme=Tomorrow", scad,
    ]


_DISPLAY_SETUP = (
    "mkdir -p -m 1777 /tmp/.X11-unix 2>/dev/null; "
    "mesa=/usr/share/glvnd/egl_vendor.d/50_mesa.json; "
    '[ -f "$mesa" ] && export __EGL_VENDOR_LIBRARY_FILENAMES="$mesa"; '
    'exec "$@"'
)


def png_command(scad: str, size: int) -> list[str]:
    """png_argv behind the small setup Xvfb needs inside the sandbox (see the test for why)."""
    return ["sh", "-c", _DISPLAY_SETUP, "model_build", *png_argv(scad, size)]


def stl_facts(stl: Path) -> dict[str, object]:
    triangles = read_stl_triangles(Path(stl))
    return {
        "components": printcheck.components(triangles)["count"],
        "triangles": len(triangles),
        "size_mm": printcheck.fits_plate(triangles)["size_mm"],
    }


def build(ctx: ToolContext, args: dict, run) -> ToolResult:
    scad = str(args["scad"])
    if not scad.endswith(".scad"):
        raise ToolError("scad must end in .scad")
    resolved = ctx.resolve(scad, must_exist=True)
    rel = resolved.relative_to(ctx.workspace).as_posix()

    try:
        size = int(args.get("png_size", 800))
    except (TypeError, ValueError):
        size = 800
    size = max(100, min(2000, size))

    first = run(stl_argv(rel))
    if not first.ok:
        return ToolResult(False, output=first.output or first.error)

    second = run(png_command(rel, size))

    stl_rel = rel.removesuffix(".scad") + ".stl"
    png_rel = rel.removesuffix(".scad") + ".png"
    stl_path = ctx.workspace / stl_rel
    png_path = ctx.workspace / png_rel

    stl_bytes = 0
    facts = None
    components = 0
    triangles = 0
    size_mm: list[float] = [0.0, 0.0, 0.0]
    try:
        stl_bytes = stl_path.stat().st_size
    except FileNotFoundError:
        pass
    if stl_bytes > 0:
        try:
            facts = stl_facts(stl_path)
            components = int(facts["components"])
            triangles = int(facts["triangles"])
            size_mm = list(facts["size_mm"])  # type: ignore[arg-type]
        except (ValueError, OSError):
            pass
    try:
        png_bytes = png_path.stat().st_size
    except FileNotFoundError:
        png_bytes = 0

    lines = [
        f"STL: {stl_rel} ({stl_bytes} bytes, {triangles} triangles)",
        "Solids: 1 piece" if components == 1 else f"Solids: {components} separate pieces",
        f"Size: {size_mm[0]:.1f} x {size_mm[1]:.1f} x {size_mm[2]:.1f} mm",
        f"Preview image: {png_rel} ({png_bytes} bytes)",
    ]
    for result in (first, second):
        for line in str(result.output or "").splitlines():
            if "WARNING" in line:
                lines.append(line)

    reasons: list[str] = []
    if not second.ok:
        failure_msg = f"preview image run failed: {second.error}"
        lines.append(failure_msg)
        for line in str(second.output or "").splitlines():
            lines.append(line)
        reasons.append(failure_msg)
    if stl_bytes <= 0:
        reasons.append("STL is empty")
    if components != 1:
        reasons.append(f"{components} separate pieces")
    if png_bytes <= 0:
        reasons.append("preview image is empty")
    if any(side > 200 for side in size_mm):
        reasons.append("a side is over 200 mm")

    ok = not reasons
    lines.append("OK" if ok else "NOT OK: " + ", ".join(reasons))
    return ToolResult(ok, output="\n".join(lines))

def preview(ctx: ToolContext, args: dict) -> ToolPreview:
    scad = str(args.get("scad") or "").strip()
    if not scad.endswith(".scad"):
        raise ToolError("scad must end in .scad")
    rel = ctx.resolve(scad, must_exist=True).relative_to(ctx.workspace).as_posix()
    base = rel.removesuffix(".scad")
    return ToolPreview(
        "write",
        f"{base}.stl, {base}.png",
        reason="model_build would run openscad on this file and write these two files",
    )
