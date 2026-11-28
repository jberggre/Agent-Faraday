"""Remove provider reasoning-channel text from replies and history.

One linear state machine serves both the streamed text and the saved text, so what a person
saw while it streamed is what is saved. It understands:

* `<think>` and `<thinking>` blocks, with attributes (`<think id="1">`), nested to any depth;
* that `<think-tank>` or `<thinker>` are not think tags;
* a closing tag with no opener, which is ordinary text;
* tags split across chunks at any byte, and a lone `<` at the end of the stream, which is kept;
* Markdown code fences: a think tag inside a fence is the answer talking about tags, not
  reasoning, so it passes through untouched (an unclosed tag in a fence cannot delete the rest).
"""

from __future__ import annotations

import re

# A complete tag. The lookahead needs whitespace or `>` after the name, so `<think-tank>` is not one.
_TAG = re.compile(r"<(/?)(?:think|thinking)(?=[\s>])[^>]*>", re.IGNORECASE)
# The start of a tag that may still become one: "<", "</", "<th", "<think", `<think id="1`.
_PARTIAL = re.compile(
    r"<(?:/?)(?:t(?:h(?:i(?:n(?:k(?:i(?:n(?:g)?)?)?)?)?)?)?)?(?:\s[^>]*)?\Z", re.IGNORECASE
)
_NEXT = re.compile(r"<|```")
MAX_HELD = 256  # a held fragment longer than this cannot be a tag; it is plain text


class ReasoningStreamFilter:
    """Incrementally suppress reasoning blocks; `feed` text in, visible text out."""

    def __init__(self) -> None:
        self._buf = ""
        self._depth = 0
        self._fence = False

    def feed(self, chunk: str) -> str:
        self._buf += str(chunk or "")
        return self._drain(final=False)

    def flush(self) -> str:
        """End of the text: release anything held, drop an unfinished block, reset."""
        out = self._drain(final=True)
        self._buf = ""
        self._depth = 0
        self._fence = False
        return out

    def _drain(self, *, final: bool) -> str:
        out: list[str] = []
        buf = self._buf
        i = 0
        n = len(buf)
        while i < n:
            found = _NEXT.search(buf, i)
            stop = found.start() if found else n
            if self._depth == 0:
                out.append(buf[i:stop])
            i = stop
            if not found:
                break
            if buf.startswith("```", i):
                if self._depth == 0:
                    self._fence = not self._fence
                    out.append("```")
                i += 3
                continue
            # a "<"
            if self._fence and self._depth == 0:
                out.append("<")
                i += 1
                continue
            tag = _TAG.match(buf, i)
            if tag:
                if tag.group(1) == "":
                    self._depth += 1
                elif self._depth > 0:
                    self._depth -= 1
                else:
                    out.append(tag.group(0))  # a closer with no opener is plain text
                i = tag.end()
                continue
            tail = buf[i:]
            if not final and len(tail) <= MAX_HELD and _PARTIAL.match(tail):
                self._buf = tail  # may still become a tag; wait for more text
                return "".join(out)
            if self._depth == 0:
                out.append("<")
            i += 1
        self._buf = ""
        return "".join(out)


def strip_reasoning(text: str) -> str:
    """The text with every reasoning block removed, trimmed."""
    stream = ReasoningStreamFilter()
    return (stream.feed(str(text or "")) + stream.flush()).strip()
