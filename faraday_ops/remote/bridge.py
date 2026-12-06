"""WorkbenchRemoteBridge — real WorkbenchService-backed RemoteBridge."""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Callable
from typing import Any

from ..remote.gateway import RemoteBridge
from ..safety.approvals import can_offer_dont_ask_again

_TERMINAL_KINDS = frozenset({"run.done", "run.failed", "run.cancelled"})


class WorkbenchRemoteBridge(RemoteBridge):
    """Bridge that delegates Remote Control calls to a live WorkbenchService."""

    def __init__(self, service: Any) -> None:
        super().__init__()
        self._service = service
        self._event_publisher: Callable[[str, dict[str, Any]], None] | None = None
        self._publisher_lock = threading.Lock()

    def set_event_publisher(self, fn: Callable[[str, dict[str, Any]], None] | None) -> None:
        with self._publisher_lock:
            self._event_publisher = fn

    def _publish_event(self, event_type: str, data: dict[str, Any]) -> None:
        with self._publisher_lock:
            pub = self._event_publisher
        if pub is not None:
            with contextlib.suppress(Exception):
                pub(event_type, data)

    def _start_event_forwarder(self, run_id: str, session_id: str) -> None:
        """Forward live EventBus events for *run_id* to paired phones via the gateway."""
        with self._publisher_lock:
            if self._event_publisher is None:
                return
        events_bus = getattr(self._service, "events", None)
        if events_bus is None:
            return

        def _forward() -> None:
            with contextlib.suppress(Exception):
                for ev in events_bus.subscribe(run_id, after=0, heartbeat_s=2.0):
                    with self._publisher_lock:
                        if self._event_publisher is None:
                            return
                    kind = str(ev.get("kind") or "")
                    if kind == "stream.keepalive":
                        continue
                    data = ev.get("data")
                    payload = dict(data) if isinstance(data, dict) else {"value": data}
                    payload.setdefault("run_id", run_id)
                    payload.setdefault("session_id", session_id)
                    self._publish_event(kind, payload)
                    if kind in _TERMINAL_KINDS:
                        return

        t = threading.Thread(target=_forward, daemon=True)
        t.start()

    def list_sessions(self) -> list[dict[str, Any]]:
        svc = self._service
        conv_index = svc.conversations_index
        store = svc.store

        try:
            index_results = conv_index.search(limit=30)
        except Exception:  # noqa: BLE001
            index_results = []

        sessions: list[dict[str, Any]] = []
        for idx_rec in index_results:
            sid = idx_rec.get("id") or idx_rec.get("session_id")
            if not sid:
                continue
            try:
                record = conv_index.get(sid)
            except Exception:  # noqa: BLE001
                record = None

            if not record or not record.get("available"):
                continue

            title = record.get("title") or sid
            loaded = record.get("record") or {}
            transcript = loaded.get("transcript") or []
            messages: list[dict[str, str]] = []
            for entry in transcript:
                if not isinstance(entry, dict):
                    continue
                role = str(entry.get("role") or "")
                if role not in ("user", "assistant"):
                    continue
                content = entry.get("content", "")
                if not isinstance(content, str):
                    content = json.dumps(content) if content else ""
                messages.append({"role": role, "text": content})

            run_id: str | None = None
            status = "idle"
            with contextlib.suppress(Exception):
                row = store.connection().execute(
                    "SELECT id, status FROM runs WHERE session_id = ? ORDER BY created_at DESC LIMIT 1",
                    (sid,),
                ).fetchone()
                if row:
                    run_id = row[0]
                    status = row[1]

            sessions.append({
                "id": sid,
                "title": title,
                "status": status,
                "run_id": run_id,
                "messages": messages,
            })

        return sessions

    def list_approvals(self) -> list[dict[str, Any]]:
        svc = self._service
        store = svc.store
        result: list[dict[str, Any]] = []

        # 1. Live pending runtime approvals from SQLite
        with contextlib.suppress(Exception):
            rows = store.connection().execute(
                "SELECT id, run_id, kind, target, payload, status, created_at "
                "FROM approvals WHERE status = 'pending' ORDER BY created_at"
            ).fetchall()
            for row in rows:
                aid, rid, kind, target, payload_raw, _, _created = row
                try:
                    payload = json.loads(payload_raw) if isinstance(payload_raw, str) else (payload_raw or {})
                except (json.JSONDecodeError, TypeError):
                    payload = {}
                if not isinstance(payload, dict):
                    payload = {}

                action_kind = str(payload.get("action_kind") or kind)
                recipients = payload.get("recipients") if isinstance(payload.get("recipients"), list) else []
                allow_daa = (
                    can_offer_dont_ask_again(action_kind, recipients)
                    if kind == "outward"
                    else False
                )
                content = str(payload.get("content") or payload.get("reason") or target or "")

                result.append({
                    "card_id": aid,
                    "run_id": rid,
                    "kind": kind,
                    "action_kind": action_kind,
                    "title": str(payload.get("summary") or target or kind),
                    "recipients": recipients,
                    "content": content,
                    "allow_dont_ask_again": allow_daa,
                })

        # 2. Live pending D4 outward approval cards
        if hasattr(svc, "list_outward_approvals"):
            for card in svc.list_outward_approvals():
                card_id = str(card.get("id") or card.get("card_id") or "")
                action_kind = str(card.get("action_kind") or "")
                recipients = card.get("recipients") if isinstance(card.get("recipients"), list) else []
                allow_daa = can_offer_dont_ask_again(action_kind, recipients)

                entry: dict[str, Any] = {
                    "card_id": card_id,
                    "kind": str(card.get("kind") or "outward"),
                    "action_kind": action_kind,
                    "title": str(card.get("summary") or action_kind or "Approval"),
                    "recipients": recipients,
                    "content": str(card.get("content") or ""),
                    "allow_dont_ask_again": allow_daa,
                }
                if action_kind == "purchase":
                    entry["item"] = str(card.get("item") or "")
                    entry["store"] = str(card.get("store") or "")
                    entry["total_with_fees"] = str(card.get("total_with_fees") or "")
                    entry["payment_method"] = str(card.get("payment_method") or "")

                result.append(entry)

        return result

    def send_prompt(self, session_id: str, prompt: str, *, device_id: str) -> dict[str, Any]:
        svc = self._service
        conv_index = svc.conversations_index

        try:
            conv = conv_index.get(session_id)
        except Exception:  # noqa: BLE001
            conv = None

        if not conv or not conv.get("available"):
            return {"ok": False, "error": "unknown_session"}

        store = svc.store
        run_id: str | None = None
        active_status: str | None = None
        with contextlib.suppress(Exception):
            row = store.connection().execute(
                "SELECT id, status FROM runs WHERE session_id = ? "
                "AND status IN ('queued', 'running', 'awaiting_approval') "
                "ORDER BY created_at DESC LIMIT 1",
                (session_id,),
            ).fetchone()
            if row:
                run_id = row[0]
                active_status = row[1]

        if run_id and active_status in ("queued", "running", "awaiting_approval"):
            runtime = getattr(svc, "runtime", None)
            controls = getattr(runtime, "_controls", {}) if runtime else {}
            if run_id in controls:
                svc.steer(run_id, prompt)
                return {
                    "ok": True,
                    "session_id": session_id,
                    "run_id": run_id,
                    "prompt": prompt,
                    "steered": True,
                }

        loaded = conv.get("record") or {}
        workspace: str | None = str(conv.get("cwd") or loaded.get("cwd") or "").strip() or None
        if not workspace:
            with contextlib.suppress(Exception):
                row = store.connection().execute(
                    "SELECT workspace FROM runs WHERE session_id = ? ORDER BY created_at DESC LIMIT 1",
                    (session_id,),
                ).fetchone()
                if row and row[0]:
                    workspace = str(row[0])

        if not workspace:
            roots = (svc.cfg.get("workspaces") or {}).get("roots") or []
            workspace = str(roots[0]) if roots else str(svc.home)

        result = svc.start_run({"prompt": prompt, "session_id": session_id, "workspace": workspace})
        new_run_id = result.get("run_id") if isinstance(result, dict) else None

        if new_run_id:
            self._start_event_forwarder(str(new_run_id), session_id)

        return {"ok": True, "session_id": session_id, "run_id": new_run_id, "prompt": prompt}

    def stop_run(self, session_id: str, *, device_id: str) -> dict[str, Any]:
        svc = self._service
        conv_index = svc.conversations_index

        try:
            conv = conv_index.get(session_id)
        except Exception:  # noqa: BLE001
            conv = None

        if not conv or not conv.get("available"):
            return {"ok": False, "error": "unknown_session"}

        store = svc.store
        run_id: str | None = None
        with contextlib.suppress(Exception):
            row = store.connection().execute(
                "SELECT id FROM runs WHERE session_id = ? "
                "AND status IN ('queued', 'running', 'awaiting_approval') "
                "ORDER BY created_at DESC LIMIT 1",
                (session_id,),
            ).fetchone()
            if row:
                run_id = row[0]

        if not run_id:
            return {"ok": True, "session_id": session_id, "run_id": None, "stopped": False, "cancelled": False}

        cancelled = False
        with contextlib.suppress(Exception):
            result = svc.cancel(run_id)
            cancelled = bool(result.get("cancelled") if isinstance(result, dict) else False)

        return {"ok": True, "session_id": session_id, "run_id": run_id, "stopped": cancelled, "cancelled": cancelled}

    def decide_approval(
        self,
        card_id: str,
        decision: str,
        *,
        device_id: str = "",
        grant_standing: bool = False,
    ) -> dict[str, Any]:
        svc = self._service
        if decision not in ("approve", "deny"):
            return {"ok": False, "error": "invalid_decision"}

        # 1. Check live SQLite runtime approvals first (same path as App)
        store = svc.store
        row = None
        with contextlib.suppress(Exception):
            row = store.connection().execute(
                "SELECT id, run_id FROM approvals WHERE id = ?",
                (card_id,),
            ).fetchone()
        if row:
            approved = decision == "approve"
            try:
                svc.approve(row[1], card_id, approved=approved, remember=False)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": str(exc)}
            return {
                "ok": True,
                "card_id": card_id,
                "run_id": row[1],
                "decision": decision,
                "standing_granted": False,
                "device_id": device_id,
            }

        # 2. Delegate to D4 outward approval queue (enforcing NEVER_STANDING_ACTIONS)
        if hasattr(svc, "decide_outward_approval"):
            result = svc.decide_outward_approval(
                card_id, decision, grant_standing=grant_standing
            )
            return {**result, "device_id": device_id}

        return {"ok": False, "error": "unknown_card"}
