"""`page_look`: render one HTML file of the workspace in headless Chrome and say what a visitor would see.

A model that only reads text cannot tell that a heading fades in from nothing, that grey text sits on
white, or that the page is 1500px wide on a phone. This tool loads the page at 1400 and at 400 wide,
measures it (see page_look_js), and returns plain text: the visible text in reading order, what is
invisible or nearly so, sideways overflow, console errors and failed loads. Two screenshots are saved in
the run's record under `<home>/looks/<run id>/`, never in the workspace.

The page is hostile code: it is the model's output. Chrome therefore runs inside bubblewrap (the same
sandbox the shell tools use) with the page's own folder mounted read-only, no network namespace, a
private /tmp for the profile and an empty environment. Chrome's own sandbox is switched off
(`--no-sandbox`) because it cannot nest inside bubblewrap; bubblewrap is the sandbox. On top of that,
every request the page makes is paused over the DevTools protocol and failed unless it is a file inside
the page's folder (or data:/blob:/about:), and the failed ones are reported. The protocol runs over a
pipe (`--remote-debugging-pipe`), so no debugging port is ever opened. Without bubblewrap the tool
refuses rather than run the page unconfined.
"""

from __future__ import annotations

import base64
import contextlib
import io
import json
import mimetypes
import os
import select
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from .. import paths
from . import sandbox
from .page_look_js import MEASURE_JS
from .page_look_report import format_report
from .tools_base import ToolContext, ToolResult, _fail

WIDTHS = ((1400, 900), (400, 800))
MAX_SHOT_HEIGHT = 6000
MAX_SHOT_BYTES = 5 * 1024 * 1024
ATTACH_WIDTH = 1000
ATTACH_HEIGHT = 3000
SETTLE_S = 1.2
LOAD_WAIT_S = 15.0
CHROMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
MAX_EVENTS = 12
MAX_ROOTED_BYTES = 3_000_000


class LookError(RuntimeError):
    """The page could not be rendered; the message is safe to show the model."""


def chrome_binary() -> str | None:
    for name in CHROMES:
        found = shutil.which(name)
        if found:
            return found
    return None


def available() -> tuple[bool, str]:
    """(usable, why not): Chrome and the sandbox are both needed."""
    if chrome_binary() is None:
        return False, "no Chrome or Chromium is installed"
    usable, why = sandbox.diagnose()
    return (True, "") if usable else (False, why)


def _chrome_argv(binary: str, mark: str = "") -> list[str]:
    return [
        binary,
        "--headless=new",
        "--no-sandbox",  # bubblewrap is the sandbox; Chrome's own cannot nest inside it
        "--disable-gpu",
        "--disable-dev-shm-usage",
        "--hide-scrollbars",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-sync",
        "--mute-audio",
        "--host-resolver-rules=MAP * ~NOTFOUND",
        f"--user-data-dir=/tmp/page-look-profile{mark}",
        "--remote-debugging-pipe",
        "about:blank",
    ]


class _Chrome:
    """One sandboxed Chrome and its DevTools pipe; every wait is bounded by one deadline."""

    def __init__(self, folder: Path, deadline: float) -> None:
        self.deadline = deadline
        self.folder = folder.resolve()
        self.buffer = b""
        self.next_id = 0
        self.results: dict[int, dict[str, Any]] = {}
        self.session = ""
        self.loaded = False
        self.reset_findings()
        binary = chrome_binary()
        if binary is None:
            raise LookError("no Chrome or Chromium is installed")
        ok, why = sandbox.diagnose()
        if not ok:
            raise LookError(f"page_look needs the sandbox and will not run a page without it: {why}")
        self.mark = "-" + os.urandom(6).hex()  # names this look's processes, so close can wait for them
        argv = sandbox.wrap(_chrome_argv(binary, self.mark), self.folder, "read-only")
        # Four pipe ends, moved high so that dup2 onto 3 and 4 in the child cannot clobber one.
        to_chrome_r, self._to_chrome = (self._high(fd) for fd in os.pipe())
        self._from_chrome, from_chrome_w = (self._high(fd) for fd in os.pipe())

        def child() -> None:
            os.dup2(to_chrome_r, 3)
            os.dup2(from_chrome_w, 4)

        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/tmp", "LANG": "C.UTF-8"}
        try:
            self.proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                preexec_fn=child,
                pass_fds=(3, 4),
                start_new_session=True,
            )
        finally:
            os.close(to_chrome_r)
            os.close(from_chrome_w)

    @staticmethod
    def _high(fd: int) -> int:
        import fcntl
        moved = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 10)
        os.close(fd)
        return moved

    def reset_findings(self) -> None:
        self.loaded = False
        self.console: list[str] = []
        self.failed: dict[str, str] = {}
        self._urls: dict[str, str] = {}

    def close(self) -> None:
        with contextlib.suppress(OSError):
            os.close(self._to_chrome)
        with contextlib.suppress(OSError):
            os.close(self._from_chrome)
        proc = getattr(self, "proc", None)
        if proc is not None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            with contextlib.suppress(Exception):
                proc.wait(timeout=5)
        self._wait_gone(getattr(self, "mark", ""))

    @staticmethod
    def _wait_gone(mark: str, limit_s: float = 5.0) -> None:
        """The sandbox dying ends Chrome, but not at once: wait until none of this look's processes is left."""
        if not mark:
            return
        needle = f"page-look-profile{mark}".encode()
        deadline = time.monotonic() + limit_s
        while True:
            left = []
            for entry in os.scandir("/proc"):
                if not entry.name.isdigit():
                    continue
                with contextlib.suppress(OSError):
                    with open(f"/proc/{entry.name}/cmdline", "rb") as handle:
                        if needle in handle.read():
                            left.append(int(entry.name))
            if not left:
                return
            if time.monotonic() >= deadline:
                for pid in left:
                    with contextlib.suppress(OSError):
                        os.kill(pid, signal.SIGKILL)
                return
            time.sleep(0.05)

    # -- protocol ----------------------------------------------------------------------------

    def send(self, method: str, params: dict[str, Any] | None = None, *, session: bool = True) -> int:
        self.next_id += 1
        message: dict[str, Any] = {"id": self.next_id, "method": method, "params": params or {}}
        if session and self.session:
            message["sessionId"] = self.session
        try:
            os.write(self._to_chrome, json.dumps(message).encode() + b"\0")
        except OSError as exc:
            raise LookError(f"Chrome stopped answering: {exc}") from exc
        return self.next_id

    def pump(self, wait: float) -> None:
        """Read and handle what Chrome has sent, waiting up to `wait` seconds for the first byte."""
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise LookError("the page took too long to render")
        ready, _, _ = select.select([self._from_chrome], [], [], max(0.0, min(wait, left)))
        if not ready:
            return
        try:
            data = os.read(self._from_chrome, 1 << 20)
        except OSError as exc:
            raise LookError(f"Chrome stopped answering: {exc}") from exc
        if not data:
            raise LookError("Chrome exited before it finished")
        self.buffer += data
        while b"\0" in self.buffer:
            raw, self.buffer = self.buffer.split(b"\0", 1)
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            if "id" in message:
                self.results[message["id"]] = message
            else:
                self.on_event(message)

    def call(self, method: str, params: dict[str, Any] | None = None, *, session: bool = True) -> dict[str, Any]:
        wanted = self.send(method, params, session=session)
        while wanted not in self.results:
            self.pump(0.5)
        message = self.results.pop(wanted)
        if "error" in message:
            raise LookError(f"{method}: {str(message['error'].get('message', message['error']))[:200]}")
        return message.get("result") or {}

    def sleep(self, seconds: float) -> None:
        end = min(time.monotonic() + seconds, self.deadline)
        while time.monotonic() < end:
            self.pump(end - time.monotonic())

    def evaluate(self, expression: str) -> Any:
        result = self.call(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
        )
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            text = (details.get("exception") or {}).get("description") or details.get("text") or "error"
            raise LookError(f"measuring the page failed: {str(text)[:200]}")
        return (result.get("result") or {}).get("value")

    # -- events -------------------------------------------------------------------------------

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        if parts.scheme in ("data", "blob", "about"):
            return True
        if parts.scheme != "file" or parts.netloc not in ("", "localhost"):
            return False
        try:
            return Path(unquote(parts.path)).resolve().is_relative_to(self.folder)
        except (OSError, ValueError):
            return False

    def rooted(self, url: str) -> Path | None:
        """A file the page names from the site root (`/styles.css`), as it would on the page's own server.

        Chrome turns that into file:///styles.css. The page's folder is taken as the site root, so the
        file is found there if it is a plain file inside the folder; anything else stays blocked.
        """
        parts = urlsplit(url)
        if parts.scheme != "file" or parts.netloc not in ("", "localhost"):
            return None
        try:
            found = (self.folder / unquote(parts.path).lstrip("/")).resolve(strict=True)
        except (OSError, ValueError):
            return None
        if found.is_file() and found.is_relative_to(self.folder) and found.stat().st_size <= MAX_ROOTED_BYTES:
            return found
        return None

    def shown(self, url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme == "file":
            with contextlib.suppress(ValueError):
                return Path(unquote(parts.path)).relative_to(self.folder).as_posix()
        return url[:120]

    def on_event(self, message: dict[str, Any]) -> None:
        method = message.get("method", "")
        params = message.get("params") or {}
        if method == "Fetch.requestPaused":
            url = str((params.get("request") or {}).get("url", ""))
            rooted = None if self.allowed(url) else self.rooted(url)
            if self.allowed(url):
                self.send("Fetch.continueRequest", {"requestId": params["requestId"]})
            elif rooted is not None:
                kind = mimetypes.guess_type(rooted.name)[0] or "application/octet-stream"
                self.send(
                    "Fetch.fulfillRequest",
                    {
                        "requestId": params["requestId"],
                        "responseCode": 200,
                        "responseHeaders": [{"name": "Content-Type", "value": kind}],
                        "body": base64.b64encode(rooted.read_bytes()).decode("ascii"),
                    },
                )
            else:
                self.send("Fetch.failRequest", {"requestId": params["requestId"], "errorReason": "BlockedByClient"})
                self.failed.setdefault(url, "blocked: not a file in the page's folder")
        elif method == "Network.requestWillBeSent":
            self._urls[params.get("requestId", "")] = str((params.get("request") or {}).get("url", ""))
        elif method == "Network.loadingFailed":
            url = self._urls.get(params.get("requestId", ""), "")
            if url and not params.get("canceled"):
                self.failed.setdefault(url, str(params.get("errorText", "failed")).removeprefix("net::"))
        elif method == "Page.loadEventFired":
            self.loaded = True
        elif method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails") or {}
            text = (details.get("exception") or {}).get("description") or details.get("text") or "error"
            where = f" ({self.shown(str(details['url']))}:{details.get('lineNumber', 0) + 1})" if details.get("url") else ""
            self._note(f"{str(text).splitlines()[0][:200]}{where}")
        elif method == "Runtime.consoleAPICalled" and params.get("type") in ("error", "assert"):
            args = [str(a.get("value", a.get("description", ""))) for a in params.get("args") or []]
            self._note("console.error: " + " ".join(args)[:200])
        elif method == "Log.entryAdded":
            entry = params.get("entry") or {}
            if entry.get("level") == "error" and entry.get("source") != "network":
                self._note(str(entry.get("text", ""))[:200])

    def _note(self, text: str) -> None:
        if text and text not in self.console and len(self.console) < MAX_EVENTS:
            self.console.append(text)

    # -- one page -----------------------------------------------------------------------------

    def start(self) -> None:
        # The first target is the blank page Chrome opened; drive that one.
        targets = self.call("Target.getTargets", session=False)["targetInfos"]
        page = next((t for t in targets if t.get("type") == "page"), None)
        if page is None:
            raise LookError("Chrome has no page to drive")
        self.session = self.call(
            "Target.attachToTarget", {"targetId": page["targetId"], "flatten": True}, session=False
        )["sessionId"]
        for method in ("Page.enable", "Runtime.enable", "Network.enable", "Log.enable"):
            self.call(method)
        self.call("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})

    def view(self, url: str, width: int, height: int) -> tuple[dict[str, Any], dict[str, Any], bytes]:
        """Load the page at one width: (measured at load, measured after scrolling through, PNG)."""
        self.reset_findings()
        self.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
        )
        navigated = self.call("Page.navigate", {"url": url})
        if navigated.get("errorText"):
            raise LookError(f"the page did not load: {navigated['errorText']}")
        limit = min(self.deadline, time.monotonic() + LOAD_WAIT_S)
        while not self.loaded and time.monotonic() < limit:
            self.pump(0.2)
        self.sleep(SETTLE_S)
        at_load = self.evaluate(MEASURE_JS)
        self.evaluate(_SCROLL_THROUGH)
        after = self.evaluate(MEASURE_JS)
        if not isinstance(at_load, dict) or not isinstance(after, dict):
            raise LookError("measuring the page returned nothing")
        metrics = self.call("Page.getLayoutMetrics")
        tall = int((metrics.get("cssContentSize") or {}).get("height") or height)
        shot = self.call(
            "Page.captureScreenshot",
            {
                "format": "png",
                "captureBeyondViewport": True,
                "clip": {"x": 0, "y": 0, "width": width, "height": max(1, min(tall, MAX_SHOT_HEIGHT)), "scale": 1},
            },
        )
        return at_load, after, base64.b64decode(shot.get("data", ""))


# Scroll to the bottom in steps so that reveal-on-scroll code runs, then back to the top.
_SCROLL_THROUGH = """(async () => {
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const step = Math.max(200, innerHeight * 0.7);
  for (let y = 0; y < Math.min(document.documentElement.scrollHeight, 14000); y += step) {
    scrollTo(0, y); await wait(180);
  }
  scrollTo(0, 0); await wait(500); return true;
})()"""


def _shrink(png: bytes, limit: int) -> bytes:
    """A PNG no larger than `limit` bytes: scaled down by halves, since a vision model gets this one."""
    if len(png) <= limit:
        return png
    from PIL import Image  # Pillow is a dependency of Faraday itself

    image = Image.open(io.BytesIO(png))
    image.load()
    while True:
        image = image.resize((max(1, image.width // 2), max(1, image.height // 2)))
        out = io.BytesIO()
        image.save(out, format="PNG", optimize=True)
        if out.tell() <= limit or image.width <= 100:
            return out.getvalue()


def _for_model(png: bytes) -> bytes:
    """The 1400 screenshot cut down for a model: at most ATTACH_WIDTH wide and ATTACH_HEIGHT tall."""
    from PIL import Image

    image = Image.open(io.BytesIO(png))
    image.load()
    scale = min(1.0, ATTACH_WIDTH / image.width)
    image = image.resize((max(1, int(image.width * scale)), max(1, int(image.height * scale))))
    image = image.crop((0, 0, image.width, min(image.height, ATTACH_HEIGHT)))
    out = io.BytesIO()
    image.convert("RGB").save(out, format="PNG", optimize=True)
    return _shrink(out.getvalue(), MAX_SHOT_BYTES)


def look(page: Path, out_dir: Path, *, timeout_s: float = 45.0, label: str = "") -> dict[str, Any]:
    """Render `page` (an HTML file) at both widths; the report data, the PNG paths and the 1400 PNG bytes."""
    page = page.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = "".join(c if c.isalnum() or c in "-_" else "_" for c in (label or page.stem))[:60] or "page"
    chrome = _Chrome(page.parent, time.monotonic() + max(10.0, min(timeout_s, 90.0)))
    views: dict[str, Any] = {}
    shots: dict[str, str] = {}
    title = ""
    first = b""
    try:
        chrome.start()
        for width, height in WIDTHS:
            at_load, after, png = chrome.view(page.as_uri(), width, height)
            title = title or str(after.get("title") or "")
            png = _shrink(png, MAX_SHOT_BYTES)
            target = out_dir / f"{stem}-{width}.png"
            target.write_bytes(png)
            shots[str(width)] = str(target)
            if width == WIDTHS[0][0]:
                first = png
            overflow = None
            if int(after.get("scroll_width") or 0) > width:
                overflow = {"scroll_width": int(after["scroll_width"]), "offenders": after.get("offenders") or []}
            views[str(width)] = {
                "text": after.get("text") or [],
                "hidden_at_load": at_load.get("hidden") or [],
                "hidden_after_scroll": after.get("hidden") or [],
                "overflow": overflow,
                "blank_bands": after.get("blank_bands") or [],
                "console": list(chrome.console),
                "failed": [
                    {"url": chrome.shown(url), "why": why} for url, why in list(chrome.failed.items())[:MAX_EVENTS]
                ],
                "page_height": int(after.get("page_height") or 0),
                "no_viewport_meta": bool(after.get("no_viewport_meta")),
            }
    finally:
        chrome.close()
    return {"title": title, "screenshots": shots, "views": views, "first_png": first}


def page_look(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    from .tools import vision_enabled

    path = ctx.resolve(args.get("path"), must_exist=True)
    relative = path.relative_to(ctx.workspace)
    if not path.is_file() or path.suffix.lower() not in (".html", ".htm"):
        return _fail(f"{relative} is not an .html file")
    out_dir = paths.home() / "looks" / (ctx.run_id or "run")
    label = relative.as_posix().replace("/", "_")
    try:
        found = look(path, out_dir, timeout_s=ctx.timeout_s, label=label)
    except LookError as exc:
        return _fail(f"page_look: {exc}")
    first = found.pop("first_png")
    found["file"] = relative.as_posix()
    report = format_report(found, limit=min(ctx.max_output, 7000))
    image = None
    if first and vision_enabled(ctx.cfg, ctx.agent):
        try:
            image = {"mime": "image/png", "b64": base64.b64encode(_for_model(first)).decode("ascii")}
        except Exception:  # noqa: BLE001 - a picture the model cannot get must not lose the text report
            image = None
    hidden = sum(len(v["hidden_after_scroll"]) for v in found["views"].values())
    return ToolResult(
        True,
        output=report,
        data={"path": relative.as_posix(), "screenshots": found["screenshots"], "hidden_after_scroll": hidden},
        image=image,
    )
