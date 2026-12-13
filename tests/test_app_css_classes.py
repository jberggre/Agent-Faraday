"""Every class used in a CSS selector of web/workbench/app.css
is used somewhere in the App."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "web" / "workbench"


def selector_classes(css_text: str) -> set[str]:
    """Walk *css_text* one character at a time, collecting class names from
    selectors (the prelude before each opening brace that does not start with
    ``@``)."""
    # Strip block comments first.
    css_text = re.sub(r"/\*.*?\*/", "", css_text, flags=re.S)

    classes: set[str] = set()
    buffer: list[str] = []

    for ch in css_text:
        if ch == "{":
            prelude = "".join(buffer).strip()
            buffer.clear()
            if not prelude.startswith("@"):
                # A class inside :not(…) is a negation and can never be used by an element.
                classes.update(re.findall(r"\.(-?[_a-zA-Z][\w-]*)", re.sub(r":not\([^)]*\)", "", prelude)))
        elif ch in ("}", ";"):
            buffer.clear()
        else:
            buffer.append(ch)

    return classes


def _app_text() -> str:
    """Return the contents of every .js and .html file under ROOT whose path
    has no part named ``test``, joined with newlines."""
    parts: list[str] = []
    for ext in ("*.js", "*.html"):
        for p in ROOT.rglob(ext):
            # Skip any path component named "test"
            if any(part == "test" for part in p.parts):
                continue
            parts.append(p.read_text())
    return "\n".join(parts)


def test_every_app_css_class_is_used():
    """Every class from app.css must be used somewhere in the app."""

    text = _app_text()

    # Runtime prefixes — names built when the page runs.
    prefixes: set[str] = set(
        re.findall(r"([A-Za-z][\w-]*)\$\{", text)
    ) | set(
        re.findall(r'["\x27]([A-Za-z][\w-]*)["\x27]\s*\+', text)
    )
    # Keep only those that contain a hyphen.
    prefixes = {p for p in prefixes if "-" in p}

    ALLOWED = {"fa-app-needs--strip"}  # pinned by the grid-row test in app-chat.test.mjs, no element carries it

    unused: list[str] = []
    css_files = ["app.css", *(f"styles/{p.name}" for p in sorted((ROOT / "styles").glob("*.css")))]
    for css_file in css_files:
        css_path = ROOT / css_file
        if not css_path.exists():
            continue
        classes = selector_classes(css_path.read_text())
        for name in sorted(classes):
            if name in text:
                continue
            if any(name.startswith(p) for p in prefixes):
                continue
            if name in ALLOWED:
                continue
            unused.append(name)

    assert unused == [], unused
