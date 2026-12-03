"""A toggleable code editor with a workspace-rooted file tree.

Writes go through the same ``fs_write`` tool context used by a coding run: the
workspace is canonicalized, traversal and symlink escapes are refused, and the
file is not touched until the owner approves the diff. ``$EDITOR`` is opt-in.
"""
from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from ... import session as session_mod
from ...workbench.tools import ToolContext, ToolError, ToolRegistry
from .. import theme
from ..widgets.approval import ApprovalScreen

MAX_TREE_ENTRIES = 400
MAX_EDITOR_BYTES = 1_000_000


class EditorView(ModalScreen[None]):
    """The optional editor overlay. It is not part of the default shell."""

    BINDINGS = (
        Binding("escape", "close", "Close", show=False, priority=True),
        Binding("ctrl+e", "close", "Close", show=False, priority=True),
        Binding("ctrl+s", "save", "Save", show=False, priority=True),
        Binding("ctrl+o", "external_editor", "External editor", show=False),
    )

    def __init__(self, workspace: str | os.PathLike[str], **kwargs: object) -> None:
        super().__init__(**kwargs)
        self.workspace = Path(workspace).expanduser().resolve()
        self.registry = ToolRegistry()
        self.context = ToolContext(self.workspace, session_mod.Session(), timeout_s=30.0)
        self.current_path = ""
        self._files: list[str] = []
        self._pending_diff = ""

    def compose(self) -> ComposeResult:
        with Vertical(id="editor-panel"):
            yield Static(f"EDITOR  //  {self.workspace.name}", id="editor-head")
            with Horizontal(id="editor-body"):
                with Vertical(id="editor-sidebar"):
                    yield Input(placeholder="file path (relative)", id="editor-path")
                    yield OptionList(id="editor-tree")
                yield TextArea("", language=None, show_line_numbers=True, id="editor-text")
            yield Static("", id="editor-status")
            with Horizontal(id="editor-actions"):
                yield Button("Close", id="editor-close")
                yield Button("Save (Ctrl+S)", id="editor-save", classes="primary")

    def on_mount(self) -> None:
        self._build_tree()
        self._set_status("Select a file, or type a relative path and press Enter.")
        self.query_one("#editor-path", Input).focus()

    def _set_status(self, message: str, *, kind: str = "muted") -> None:
        colour = theme.DANGER if kind == "error" else theme.SUCCESS if kind == "ok" else theme.MUTED
        self.query_one("#editor-status", Static).update(Text(message, style=colour))

    def _build_tree(self) -> None:
        roots: list[str] = []
        try:
            for current, dirs, files in os.walk(self.workspace, followlinks=False):
                dirs[:] = sorted(
                    name for name in dirs
                    if not Path(current, name).is_symlink()
                    and name not in {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache"}
                )
                for name in sorted(files):
                    candidate = Path(current, name)
                    if candidate.is_symlink():
                        continue
                    try:
                        relative = candidate.relative_to(self.workspace).as_posix()
                    except ValueError:
                        continue
                    roots.append(relative)
                    if len(roots) >= MAX_TREE_ENTRIES:
                        break
                if len(roots) >= MAX_TREE_ENTRIES:
                    break
        except OSError as exc:
            self._set_status(f"cannot walk workspace: {exc}", kind="error")
            return
        self._files = roots
        listing = self.query_one("#editor-tree", OptionList)
        listing.set_options([Option(path, id=f"file:{index}") for index, path in enumerate(roots)])
        if not roots:
            self._set_status("No files in this workspace yet.")

    def load_file(self, relative: str) -> bool:
        text = str(relative or "").strip()
        if not text:
            self._set_status("A relative file path is required.", kind="error")
            return False
        try:
            resolved = self.context.resolve(text, must_exist=True)
            if not resolved.is_file():
                raise ToolError("not a regular file")
            if resolved.stat().st_size > MAX_EDITOR_BYTES:
                raise ToolError(f"file is larger than the {MAX_EDITOR_BYTES}-byte editor limit")
            result = self.registry.call("fs_read", {"path": text}, self.context)
            if not result.ok:
                raise ToolError(result.error or "read refused")
        except (OSError, ToolError) as exc:
            self._set_status(str(exc), kind="error")
            return False
        self.current_path = text
        self.query_one("#editor-text", TextArea).text = result.output
        self._set_status(f"opened {text}")
        return True

    def open_file(self, relative: str) -> bool:
        """Compatibility name for callers that model the tree as open/load."""
        return self.load_file(relative)

    def save(self) -> None:
        """Request the same gated write as Ctrl+S (preview, then approval)."""
        self.request_save()

    def _approval_result(self, approved: bool | None) -> None:
        if not approved:
            self._set_status("Save refused; the file was not touched.", kind="error")
            return
        self._write_approved()

    def _write_approved(self) -> None:
        if not self.current_path:
            self._set_status("No file is open.", kind="error")
            return
        content = self.query_one("#editor-text", TextArea).text
        try:
            result = self.registry.call(
                "fs_write",
                {"path": self.current_path, "content": content},
                self.context,
            )
        except (OSError, ToolError) as exc:
            self._set_status(str(exc), kind="error")
            return
        if not result.ok:
            self._set_status(result.error or "write refused", kind="error")
            return
        self._set_status(result.output or f"saved {self.current_path}", kind="ok")

    def request_save(self) -> None:
        if not self.current_path:
            self._set_status("Open a file before saving.", kind="error")
            return
        content = self.query_one("#editor-text", TextArea).text
        try:
            preview = self.registry.preview(
                "fs_write", {"path": self.current_path, "content": content}, self.context
            )
        except (OSError, ToolError) as exc:
            self._set_status(str(exc), kind="error")
            return
        if not preview.diff:
            self._set_status("No changes to save.")
            return
        self._pending_diff = preview.diff
        self.app.push_screen(
            ApprovalScreen(
                "fs_write",
                reason=f"Save {self.current_path}? Review the diff before approving.\n{preview.diff[:1800]}",
                rule="workspace write",
            ),
            callback=self._approval_result,
        )

    def action_save(self) -> None:
        self.request_save()

    def action_close(self) -> None:
        self.dismiss(None)

    def action_external_editor(self) -> None:
        editor = os.environ.get("EDITOR", "").strip()
        if not editor:
            self._set_status("$EDITOR is not configured; the built-in editor is active.")
            return
        if not self.current_path:
            self._set_status("Open a file before launching $EDITOR.", kind="error")
            return
        try:
            argv = [*shlex.split(editor), str(self.context.resolve(self.current_path, must_exist=True))]
            with self.app.suspend():
                subprocess.run(argv, cwd=self.workspace, check=False, timeout=300)
        except (OSError, ValueError, subprocess.SubprocessError, ToolError) as exc:
            self._set_status(f"external editor failed: {exc}", kind="error")
            return
        self.load_file(self.current_path)
        self._set_status(f"returned from $EDITOR with {self.current_path}")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "editor-path":
            self.load_file(event.value)
            event.input.value = ""

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option.id and str(event.option.id).startswith("file:"):
            index = int(str(event.option.id).split(":", 1)[1])
            if 0 <= index < len(self._files):
                self.load_file(self._files[index])

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "editor-save":
            self.request_save()
        elif event.button.id == "editor-close":
            self.dismiss(None)
