"""Answers and notes reach a run over the control socket."""
from __future__ import annotations

import json
from pathlib import Path

from faraday_ops.workbench.model import ModelReply
from tests.test_workbench_runtime_http import request, start, wait_status


def test_a_question_is_answered_and_a_note_refused_after_the_end(tmp_path: Path) -> None:
    server, sock, token, thread, workspace, _rt = start(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "ask_owner", "arguments": {"question": "Which?"}}]),
            ModelReply(text="thanks"),
        ],
    )
    try:
        _s, raw = request(sock, "/v1/workbench/runs", token, "POST", {"prompt": "x", "workspace": str(workspace)})
        run_id = json.loads(raw)["run_id"]
        base = f"/v1/workbench/runs/{run_id}"
        waiting = wait_status(sock, token, run_id, {"awaiting_approval"})
        ask = waiting["approvals"][0]["id"]
        assert request(sock, f"{base}/steer", token, "POST", {"text": ""})[0] == 400
        assert request(sock, f"{base}/steer", "wrong", "POST", {"text": "hi"})[0] in (401, 403)
        assert request(sock, f"{base}/steer", token, "POST", {"text": "be brief"})[0] == 200
        assert request(sock, f"{base}/approvals/{ask}", token, "POST", {"answer": "this"})[0] == 200
        done = wait_status(sock, token, run_id, {"succeeded"})
        assert "run.steer" in [e["kind"] for e in done["events"]]
        assert request(sock, f"{base}/steer", token, "POST", {"text": "late"})[0] == 409
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()
