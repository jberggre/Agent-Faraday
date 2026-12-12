"""The hub side of hub-driven desktop control (plan task D6).

This module is the owner's client: it sends a desktop action to a node via the
hub, waits for the result, and checks any screenshot that comes back.

The hub can never create or extend a grant; it may only send `revoke` as a kill
switch. The node's own policy decides whether the action is allowed.
"""
from __future__ import annotations

import base64
import hashlib
import json
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def request(
    base_url: str,
    owner_token: str,
    node: str,
    action: str,
    args: dict[str, Any],
    *,
    timeout: float = 30.0,
    capture_dir: Path | None = None,
) -> dict[str, Any]:
    """Send a desktop action to a node and wait for the result.

    POSTs to `/node/enqueue` with `{"node": node, "kind": "desktop", "payload":
    {"action": action, "args": args}}`, then waits on `/node/jobs/<id>?wait=`
    until the job is done or failed.

    If the result carries `"png_b64"`, decode it, check its sha256 against
    `"sha256"`, write it to `capture_dir` (if provided), and add `"path"` to the
    result. Raise `ValueError` if the sha256 does not match.

    Returns the result dict.
    """
    base_url = str(base_url).rstrip("/")
    payload = {"node": node, "kind": "desktop", "payload": {"action": action, "args": args}}
    data = json.dumps(payload).encode("utf-8")

    # Enqueue the job.
    request_obj = Request(f"{base_url}/node/enqueue", data=data, method="POST")
    request_obj.add_header("Accept", "application/json")
    request_obj.add_header("Authorization", f"Bearer {owner_token}")
    request_obj.add_header("Content-Type", "application/json")

    try:
        with urlopen(request_obj, timeout=timeout) as response:
            raw = response.read()
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise ValueError(f"the hub answered {exc.code}: {detail[:200]}") from exc
    except URLError as exc:
        raise ValueError(f"cannot reach the hub at {base_url}: {exc.reason}") from exc

    queued = json.loads(raw or b"{}")
    job_id = str((queued.get("job") or {}).get("id") or "")
    if not job_id:
        raise ValueError("the hub did not return a job id")

    # Wait for the job to finish.
    deadline = time.monotonic() + timeout
    job: dict[str, Any] = {}
    while True:
        wait_request = Request(f"{base_url}/node/jobs/{job_id}?wait=1", method="GET")
        wait_request.add_header("Accept", "application/json")
        wait_request.add_header("Authorization", f"Bearer {owner_token}")
        try:
            with urlopen(wait_request, timeout=2) as response:
                raw = response.read()
        except (HTTPError, URLError):
            # The job may not be ready yet; keep waiting.
            if time.monotonic() >= deadline:
                raise ValueError(f"the job {job_id} did not finish in time")
            time.sleep(0.5)
            continue

        waited = json.loads(raw or b"{}")
        job = waited.get("job") or {}
        if job.get("state") in {"done", "failed"} or time.monotonic() >= deadline:
            break
        time.sleep(0.5)

    if job.get("state") != "done":
        raise ValueError(job.get("error") or f"the job {job_id} failed ({job.get('state')})")

    result = dict(job.get("result") or {})

    # Check and save the screenshot if present.
    if "png_b64" in result:
        try:
            payload_bytes = base64.b64decode(result["png_b64"])
        except Exception as exc:
            raise ValueError(f"the screenshot base64 did not decode: {exc}") from exc

        actual_sha256 = hashlib.sha256(payload_bytes).hexdigest()
        expected_sha256 = str(result.get("sha256") or "")
        if actual_sha256 != expected_sha256:
            raise ValueError(
                f"the screenshot sha256 does not match: expected {expected_sha256}, got {actual_sha256}"
            )

        if capture_dir is not None:
            capture_dir = Path(capture_dir)
            capture_dir.mkdir(parents=True, exist_ok=True)
            path = capture_dir / f"screen-{int(time.time())}.png"
            path.write_bytes(payload_bytes)
            result["path"] = str(path)

    return result