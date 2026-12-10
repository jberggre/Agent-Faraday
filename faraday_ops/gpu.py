"""The single VRAM owner every heavy path goes through.

Decision #3 of the harness plan says one lease, one preflight and one abort
ceiling. This module is that one place: CAD, Track D generation and Blender
normalisation/bake do not talk to the GPU until they hold a `GpuSession`, and a
session that cannot keep the card inside the configured budget refuses before
the work starts rather than failing halfway through a bake.

The guard is a *usage ceiling*, not a free-memory floor. On this node the card is
16,376 MB and the ceiling is 12,800 MB, which leaves ~3.5 GB for the desktop and
the compositor. A job declares how much it expects to need; the session refuses
when ``used + need`` would cross the ceiling, after unloading resident Ollama
models with ``keep_alive: 0`` and re-reading the card once. Models that were
resident before the session are the only ones restored when it ends.

The temperature ceiling is resolved from both config locations the plan named
(`daemon.gpu_abort_c` and `modeling.track_d.abort_c`). Two different values are a
configuration error, not a silent winner: one number owns the abort.

Every external effect is injectable — the `nvidia-smi` runner, the Ollama GET and
POST — so the guard, the abort and the restore can be exercised without a GPU.
"""
from __future__ import annotations

import collections
import contextlib
import json
import os
import shutil
import signal
import subprocess
import time
import types
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import sprint as sprint_mod

DEFAULT_GUARD_MB = 12_800.0
DEFAULT_ABORT_C = 78.0
DEFAULT_NEED_MB = 4_096.0
DEFAULT_POLL_S = 2.0
DEFAULT_TTL_S = 3_600.0
QUERY = "memory.total,memory.used,memory.free,temperature.gpu"


class GpuError(RuntimeError):
    """The session cannot be configured or run safely."""


class GpuRefused(GpuError):
    """The preflight refused: the card is too hot or the budget is spent."""


class GpuAborted(GpuError):
    """A running job crossed the temperature ceiling and was killed."""


@dataclass(frozen=True)
class Reading:
    """One `nvidia-smi` sample, or why it is unknown."""

    total_mb: float | None = None
    used_mb: float | None = None
    free_mb: float | None = None
    temp_c: float | None = None
    measured: bool = False
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "total_mb": self.total_mb,
            "used_mb": self.used_mb,
            "free_mb": self.free_mb,
            "temp_c": self.temp_c,
            "measured": self.measured,
            "detail": self.detail,
        }


# One reading per poll; a long bake must not grow this without bound.
MAX_SAMPLES = 512


def _kill_group(process: subprocess.Popen[Any]) -> None:
    """SIGKILL the child's whole session, so a grandchild cannot keep the card."""
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(process.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        process.kill()


@dataclass
class GpuSession:
    """A held lease plus the evidence of what it did."""

    cfg: dict[str, Any]
    owner: str
    lease_file: Path
    guard_mb: float
    abort_c: float
    need_mb: float
    reading: Reading
    resident_before: tuple[str, ...] = ()
    unloaded: tuple[str, ...] = ()
    poll_s: float = DEFAULT_POLL_S
    ttl_s: float = DEFAULT_TTL_S
    lease_token: str = ""
    smi_runner: Callable[[Sequence[str]], Any] | None = None
    http_get: Callable[[str, float], dict[str, Any]] | None = None
    http_post: Callable[[str, dict[str, Any], float], dict[str, Any]] | None = None
    acquisitions: int = 1
    samples: collections.deque[dict[str, Any]] = field(
        default_factory=lambda: collections.deque(maxlen=MAX_SAMPLES)
    )
    _released: bool = False

    # -- readings -----------------------------------------------------------
    def read(self) -> Reading:
        return read_gpu(self.smi_runner)

    def check_temperature(self) -> Reading:
        current = self.read()
        if current.measured and current.temp_c is not None and current.temp_c >= self.abort_c:
            raise GpuAborted(
                f"{self.owner}: GPU reached {current.temp_c:g} C, ceiling {self.abort_c:g} C"
            )
        return current

    # -- running a GPU subprocess under the ceiling -------------------------
    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float | None = None,
        capture_output: bool = True,
        text: bool = True,
        check: bool = False,
        stdin: Any = None,
        cwd: str | os.PathLike[str] | None = None,
        env: dict[str, str] | None = None,
        poll_s: float | None = None,
        **_: Any,
    ) -> subprocess.CompletedProcess[str]:
        """Run one child and kill it if the card crosses the ceiling.

        The poll re-reads `nvidia-smi` rather than trusting the acquire-time
        sample: a bake can heat the card long after preflight passed. Waiting is
        `communicate` with a short timeout, which drains both pipes (a child
        that prints more than a pipe buffer would otherwise block forever) and
        keeps the partial output across retries. The child leads its own
        session so a timeout or a hot card kills its grandchildren too.
        """
        if self._released:
            raise GpuError(f"{self.owner}: session already released")
        interval = self.poll_s if poll_s is None else poll_s
        process = subprocess.Popen(
            list(argv),
            stdout=subprocess.PIPE if capture_output else None,
            stderr=subprocess.PIPE if capture_output else None,
            text=text,
            stdin=stdin,
            cwd=cwd,
            env=env,
            start_new_session=True,
        )
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            wait = max(0.01, interval)
            if deadline is not None:
                wait = max(0.01, min(wait, deadline - time.monotonic()))
            try:
                out, err = process.communicate(timeout=wait)
                break
            except subprocess.TimeoutExpired:
                pass
            if deadline is not None and time.monotonic() >= deadline:
                _kill_group(process)
                out, err = process.communicate()
                raise subprocess.TimeoutExpired(list(argv), timeout, output=out, stderr=err)
            try:
                current = self.read()
            except Exception:  # noqa: BLE001 - a probe failure must not kill the job
                current = Reading(detail="probe failed mid-run")
            self.samples.append(current.as_dict())
            if current.measured and current.temp_c is not None and current.temp_c >= self.abort_c:
                _kill_group(process)
                process.communicate()
                raise GpuAborted(
                    f"{self.owner}: GPU reached {current.temp_c:g} C, ceiling {self.abort_c:g} C; "
                    "job killed"
                )
        if check and process.returncode not in (0, None):
            raise subprocess.CalledProcessError(process.returncode, list(argv), output=out, stderr=err)
        return subprocess.CompletedProcess(list(argv), process.returncode, out, err)

    # -- ending -------------------------------------------------------------
    def release(self) -> dict[str, Any]:
        """Drop the lease and restore only the models that were resident before."""
        if self._released:
            return {"ok": True, "already": True, "restored": [], "released": False}
        self._released = True
        restored: list[str] = []
        failures: list[str] = []
        # Only what was resident before the session is reloaded. A model the job
        # itself loaded is left unloaded: it was not the owner's.
        before = set(self.resident_before)
        released = sprint_mod.release(
            self.lease_file, self.owner, token=self.lease_token or None
        )
        for name in sorted(before):
            try:
                self._post(
                    "/api/generate",
                    {
                        "model": name,
                        "prompt": "",
                        "keep_alive": config_mod.get(
                            self.cfg, "gpu", "restore_keep_alive", default="5m"
                        ),
                    },
                    120.0,
                )
                restored.append(name)
            except (OSError, ValueError) as exc:
                failures.append(f"restore {name} failed: {exc}")
        return {
            "ok": not failures,
            "owner": self.owner,
            "lease": str(self.lease_file),
            "released": released,
            "resident_before": list(self.resident_before),
            "unloaded": list(self.unloaded),
            "restored": restored,
            "failures": failures,
        }

    def report(self) -> dict[str, Any]:
        return {
            "ok": True,
            "owner": self.owner,
            "lease": str(self.lease_file),
            "guard_mb": self.guard_mb,
            "abort_c": self.abort_c,
            "need_mb": self.need_mb,
            "acquire_reading": self.reading.as_dict(),
            "resident_before": list(self.resident_before),
            "unloaded": list(self.unloaded),
            "acquisitions": self.acquisitions,
            "samples": len(self.samples),
        }

    # -- helpers ------------------------------------------------------------
    def _host(self) -> str:
        return str(
            config_mod.get(
                self.cfg, "models", "local_ollama_host", default="http://127.0.0.1:11434"
            )
        ).rstrip("/")

    def _post(self, path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        sender = self.http_post or http_post
        return sender(f"{self._host()}{path}", payload, timeout)


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
def limits(cfg: dict[str, Any]) -> dict[str, float]:
    """`guard_mb` and one `abort_c`, or an error naming the disagreeing keys."""
    guard = float(config_mod.get(cfg, "gpu", "guard_mb", default=DEFAULT_GUARD_MB))
    if guard <= 0:
        raise GpuError("gpu.guard_mb must be positive")
    named: list[tuple[str, float]] = []
    for path in (("daemon", "gpu_abort_c"), ("modeling", "track_d", "abort_c")):
        value = config_mod.get(cfg, *path, default=None)
        if value is not None:
            named.append((".".join(path), float(value)))
    if len({value for _, value in named}) > 1:
        detail = ", ".join(f"{name}={value:g}" for name, value in named)
        raise GpuError(f"the abort ceiling disagrees ({detail}); set one value")
    abort = named[0][1] if named else DEFAULT_ABORT_C
    if abort <= 0:
        raise GpuError("the abort ceiling must be positive")
    return {"guard_mb": guard, "abort_c": abort}


# --------------------------------------------------------------------------
# nvidia-smi
# --------------------------------------------------------------------------
def _number(raw: str) -> float | None:
    text = raw.strip()
    if not text or text.lower() in ("n/a", "[not supported]", "[unknown error]"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_reading(text: str) -> Reading:
    line = text.strip().splitlines()[0].strip() if text.strip() else ""
    if not line:
        return Reading(detail="nvidia-smi printed nothing")
    parts = [_number(part) for part in line.split(",")]
    while parts and parts[-1] is None and len(parts) > 4:
        parts.pop()
    if len(parts) < 3:
        return Reading(detail=f"unexpected nvidia-smi row {line!r}")
    total, used, free = parts[0], parts[1], parts[2]
    temp = parts[3] if len(parts) > 3 else None
    if used is None and free is None and temp is None:
        return Reading(total_mb=total, detail=f"no usable numbers in {line!r}")
    if free is None and total is not None and used is not None:
        free = max(0.0, total - used)
    return Reading(
        total_mb=total,
        used_mb=used,
        free_mb=free,
        temp_c=temp,
        measured=used is not None or free is not None or temp is not None,
    )


def read_gpu(runner: Callable[[Sequence[str]], Any] | None = None) -> Reading:
    """One total/used/free/temperature row. Missing driver is refused, not faked."""
    binary = shutil.which("nvidia-smi")
    if runner is None and not binary:
        return Reading(detail="nvidia-smi not installed on this node")
    argv = [binary or "nvidia-smi", f"--query-gpu={QUERY}", "--format=csv,noheader,nounits"]
    try:
        if runner is not None:
            result = runner(argv)
        else:
            result = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return Reading(detail=f"query failed: {exc}")
    if getattr(result, "returncode", 0) != 0:
        detail = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
        return Reading(detail=f"exit {result.returncode}: {detail[:200]}")
    return parse_reading(getattr(result, "stdout", "") or "")


# --------------------------------------------------------------------------
# Ollama residency
# --------------------------------------------------------------------------
def http_get(url: str, timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        parsed = json.loads(response.read().decode("utf-8"))
    return parsed if isinstance(parsed, dict) else {}


def http_post(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read().decode("utf-8")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def resident_models(
    cfg: dict[str, Any], *, getter: Callable[[str, float], dict[str, Any]] | None = None
) -> list[str]:
    """What Ollama reports as loaded. Unknown residency is an empty list, not a guess."""
    host = str(
        config_mod.get(
            cfg, "models", "local_ollama_host", default="http://127.0.0.1:11434"
        )
    ).rstrip("/")
    try:
        payload = (getter or http_get)(f"{host}/api/ps", 5.0)
    except (OSError, ValueError, urllib.error.URLError):
        return []
    names: list[str] = []
    for entry in payload.get("models") or []:
        if isinstance(entry, dict):
            name = str(entry.get("name") or entry.get("model") or "").strip()
            if name:
                names.append(name)
    return names


def llama_swap_root(cfg: dict[str, Any]) -> str:
    """Base URL of the local llama-swap/llama-server proxy, or '' when unconfigured."""
    raw = str(config_mod.get(cfg, "models", "local_llama_host", default="") or "").strip().rstrip("/")
    if not raw:
        return ""
    return raw[:-3] if raw.endswith("/v1") else raw


def llama_running_models(
    cfg: dict[str, Any], *, getter: Callable[[str, float], dict[str, Any]] | None = None
) -> list[str]:
    """Models currently loaded under llama-swap (`GET /running`)."""
    root = llama_swap_root(cfg)
    if not root:
        return []
    try:
        payload = (getter or http_get)(f"{root}/running", 5.0)
    except (OSError, ValueError, urllib.error.URLError):
        return []
    names: list[str] = []
    for entry in payload.get("running") or []:
        if isinstance(entry, dict):
            name = str(entry.get("model") or entry.get("name") or "").strip()
            if name:
                names.append(name)
        elif isinstance(entry, str) and entry.strip():
            names.append(entry.strip())
    return names


def unload_ollama_models(
    cfg: dict[str, Any],
    *,
    getter: Callable[[str, float], dict[str, Any]] | None = None,
    poster: Callable[[str, dict[str, Any], float], dict[str, Any]] | None = None,
    settle_s: float = 15.0,
) -> list[str]:
    """Evict all resident Ollama models (`keep_alive: 0`) and wait until unloaded."""
    names = resident_models(cfg, getter=getter)
    if not names:
        return []
    host = _host(cfg)
    for name in names:
        with contextlib.suppress(OSError, ValueError, urllib.error.URLError):
            (poster or http_post)(
                f"{host}/api/generate",
                {"model": name, "keep_alive": 0, "prompt": ""},
                30.0,
            )
    deadline = time.monotonic() + max(0.0, settle_s)
    while resident_models(cfg, getter=getter) and time.monotonic() < deadline:
        time.sleep(0.25)
    return names


def unload_llama_models(
    cfg: dict[str, Any],
    *,
    getter: Callable[[str, float], dict[str, Any]] | None = None,
    poster: Callable[[str, dict[str, Any], float], dict[str, Any]] | None = None,
    settle_s: float = 15.0,
) -> list[str]:
    """Evict all models loaded under llama-swap (`POST /api/models/unload`)."""
    root = llama_swap_root(cfg)
    if not root:
        return []
    running = llama_running_models(cfg, getter=getter)
    if not running:
        return []
    with contextlib.suppress(OSError, ValueError, urllib.error.URLError):
        (poster or http_post)(f"{root}/api/models/unload", {}, 30.0)
    deadline = time.monotonic() + max(0.0, settle_s)
    while llama_running_models(cfg, getter=getter) and time.monotonic() < deadline:
        time.sleep(0.25)
    return running


def prepare_provider_vram(
    cfg: dict[str, Any],
    target_provider: str,
    *,
    getter: Callable[[str, float], dict[str, Any]] | None = None,
    poster: Callable[[str, dict[str, Any], float], dict[str, Any]] | None = None,
) -> list[str]:
    """Ensure the competing local engine does not hold VRAM before loading a model.

    No-op unless ``models.local_llama_host`` is configured.
    """
    if not llama_swap_root(cfg):
        return []
    provider = str(target_provider or "").strip().lower()
    if provider not in ("llama_cpp", "llama-cpp", "openai", "ollama"):
        return []

    # A live lease held by another process means that process owns the card;
    # evicting its models would preempt a run that is already in flight.
    try:
        lease = sprint_mod.read_lease(sprint_mod.lease_path(cfg))
        if lease and _lease_is_live(lease) and lease.get("pid") != os.getpid():
            import logging

            logging.getLogger(__name__).info(
                "gpu.prepare_provider_vram: lease held by %s (pid %s); not evicting",
                lease.get("owner"),
                lease.get("pid"),
            )
            return []
    except (OSError, ValueError):
        pass

    if provider in ("llama_cpp", "llama-cpp", "openai"):
        return unload_ollama_models(cfg, getter=getter, poster=poster)
    return unload_llama_models(cfg, getter=getter, poster=poster)


# --------------------------------------------------------------------------
# Acquire
# --------------------------------------------------------------------------
def _reload(cfg: dict[str, Any], names: Sequence[str], poster: Any = None) -> list[str]:
    """Reload only these models, with the configured keep-alive."""
    keep = config_mod.get(cfg, "gpu", "restore_keep_alive", default="5m")
    done: list[str] = []
    for name in names:
        try:
            (poster or http_post)(
                f"{_host(cfg)}/api/generate",
                {"model": name, "prompt": "", "keep_alive": keep},
                120.0,
            )
            done.append(name)
        except (OSError, ValueError, urllib.error.URLError):
            pass
    return done


def _lease_is_live(payload: dict[str, Any]) -> bool:
    from datetime import UTC, datetime

    try:
        expires = datetime.fromisoformat(str(payload.get("expires") or ""))
    except ValueError:
        return False
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    return expires > datetime.now(UTC)


def _record_local_gpu(cfg: dict[str, Any], job_id: str, seconds: float) -> None:
    """Fold a local-model run into the GPU budget; accounting must not fail the run."""
    from . import budget as budget_mod

    with contextlib.suppress(Exception):
        budget_mod.record_job_cost(cfg, job_id, seconds / 60.0)
    with contextlib.suppress(Exception):
        budget_mod.record_sample(cfg)


def _refuse_if_over_budget(cfg: dict[str, Any], owner: str) -> None:
    """Refuse to start a local model on a hot card or after the day's GPU minutes are spent.

    Only a measured card is judged: a machine without an NVIDIA reading (CPU only, Apple) has
    nothing to gate on and must still be able to run a local model. The message names the way out.
    """
    from . import budget as budget_mod

    sample = budget_mod.sample_gpu()
    if not sample.measured:
        if sample.driver_present:
            raise GpuRefused(
                f"{owner}: the GPU driver is installed but did not answer ({sample.detail}); "
                "not starting a local model on a card that cannot be watched"
            )
        return
    allowed, reason = budget_mod.may_spend_gpu(cfg, sample)
    if not allowed:
        hint = " Extend today with `faraday gpu extend`." if "minutes" in reason else ""
        raise GpuRefused(f"{owner}: {reason}.{hint}")


@contextlib.contextmanager
def local_model_lease(
    cfg: dict[str, Any], owner: str, *, ttl_s: float
) -> Iterator[dict[str, Any]]:
    """Hold the GPU lease around one local-model call, or raise GpuRefused.

    A local model (`family: local`, Ollama) shares the card with the
    interactive dispatcher; with one loaded model at a time, loading it evicts
    the owner's. So it takes the same lease a sprint does and never steals it.
    A lease already held by this process (a sprint or a session calling a local
    model as one of its steps) covers the call. The run's wall time is recorded
    as the job's cost, and a budget sample is folded in.
    """
    path = sprint_mod.lease_path(cfg)
    existing = sprint_mod.read_lease(path) or {}
    started = time.monotonic()
    if existing and _lease_is_live(existing) and int(existing.get("pid") or 0) == os.getpid():
        try:
            yield {"ok": True, "nested": True, "owner": existing.get("owner")}
        finally:
            _record_local_gpu(cfg, owner, time.monotonic() - started)
        return
    _refuse_if_over_budget(cfg, owner)
    holder = f"{owner}:{os.getpid()}"
    taken = sprint_mod.acquire(path, holder, ttl_s=max(60.0, float(ttl_s)))
    if not taken.get("ok"):
        raise GpuRefused(f"{owner}: {taken.get('reason') or 'gpu lease held'}")
    try:
        yield taken
    finally:
        sprint_mod.release(path, holder, token=taken.get("token"))
        _record_local_gpu(cfg, owner, time.monotonic() - started)


def acquire(
    cfg: dict[str, Any],
    owner: str,
    *,
    need_mb: float | None = None,
    session: GpuSession | None = None,
    lease_file: str | os.PathLike[str] | None = None,
    smi_runner: Callable[[Sequence[str]], Any] | None = None,
    getter: Callable[[str, float], dict[str, Any]] | None = None,
    poster: Callable[[str, dict[str, Any], float], dict[str, Any]] | None = None,
    poll_s: float | None = None,
    ttl_s: float = DEFAULT_TTL_S,
    settle_s: float | None = None,
) -> GpuSession:
    """Take the lease and prove the card can take this job.

    A session already held by the caller is returned untouched: a CAD batch, or
    the Track D pipeline, loads the card once and passes the session down.
    """
    if session is not None:
        return session
    ceiling = limits(cfg)
    need = float(need_mb if need_mb is not None else DEFAULT_NEED_MB)
    if need < 0:
        raise GpuError("need_mb cannot be negative")
    lease = sprint_mod.lease_path(cfg, lease_file)
    current = read_gpu(smi_runner)
    if not current.measured or current.temp_c is None or current.used_mb is None:
        raise GpuRefused(
            f"{owner}: GPU is unmeasured ({current.detail or 'no reading'}); refusing to start"
        )
    if current.temp_c >= ceiling["abort_c"]:
        raise GpuRefused(
            f"{owner}: GPU already at {current.temp_c:g} C, ceiling {ceiling['abort_c']:g} C"
        )
    if current.used_mb + need > ceiling["guard_mb"]:
        taken = sprint_mod.acquire(lease, owner, ttl_s=ttl_s)
        if not taken.get("ok"):
            raise GpuRefused(f"{owner}: {taken.get('reason')}")
        token = str(taken.get("token") or "")
        resident = tuple(resident_models(cfg, getter=getter))
        if resident:
            for name in resident:
                try:
                    (poster or http_post)(
                        f"{_host(cfg)}/api/generate",
                        {"model": name, "keep_alive": 0, "prompt": ""},
                        30.0,
                    )
                except (OSError, ValueError, urllib.error.URLError):
                    pass
        llama_unloaded = tuple(unload_llama_models(cfg, getter=getter, poster=poster, settle_s=5.0))
        current = read_gpu(smi_runner)
        if not current.measured or current.used_mb is None:
            sprint_mod.release(lease, owner, token=token)
            _reload(cfg, resident, poster)
            raise GpuRefused(f"{owner}: GPU became unmeasured after unload; refusing to start")
        # Ollama frees VRAM asynchronously. Give the unload a bounded moment to
        # land rather than refusing on the first post-unload sample.
        settle = (
            settle_s
            if settle_s is not None
            else float(config_mod.get(cfg, "gpu", "settle_s", default=10.0))
        )
        deadline = time.monotonic() + max(0.0, settle)
        while (
            current.measured
            and current.used_mb is not None
            and current.used_mb + need > ceiling["guard_mb"]
            and time.monotonic() < deadline
        ):
            time.sleep(0.25)
            current = read_gpu(smi_runner)
        if not current.measured or current.used_mb is None:
            sprint_mod.release(lease, owner, token=token)
            _reload(cfg, resident, poster)
            raise GpuRefused(f"{owner}: GPU became unmeasured while settling; refusing to start")
        if current.used_mb + need > ceiling["guard_mb"]:
            sprint_mod.release(lease, owner, token=token)
            _reload(cfg, resident, poster)
            raise GpuRefused(
                f"{owner}: needs {need:g} MB but {current.used_mb:g} MB is in use and the "
                f"ceiling is {ceiling['guard_mb']:g} MB (after unloading {len(resident)} model(s))"
            )
        if current.free_mb is not None and current.free_mb < need:
            sprint_mod.release(lease, owner, token=token)
            _reload(cfg, resident, poster)
            raise GpuRefused(
                f"{owner}: needs {need:g} MB, only {current.free_mb:g} MB free; refusing to start"
            )
        held = GpuSession(
            cfg=cfg,
            owner=owner,
            lease_file=lease,
            guard_mb=ceiling["guard_mb"],
            abort_c=ceiling["abort_c"],
            need_mb=need,
            reading=current,
            resident_before=resident,
            unloaded=resident + llama_unloaded,
            poll_s=poll_s if poll_s is not None else DEFAULT_POLL_S,
            ttl_s=ttl_s,
            lease_token=token,
            smi_runner=smi_runner,
            http_get=getter,
            http_post=poster,
        )
        return held
    taken = sprint_mod.acquire(lease, owner, ttl_s=ttl_s)
    if not taken.get("ok"):
        raise GpuRefused(f"{owner}: {taken.get('reason')}")
    token = str(taken.get("token") or "")
    if current.free_mb is not None and current.free_mb < need:
        sprint_mod.release(lease, owner, token=token)
        raise GpuRefused(
            f"{owner}: needs {need:g} MB, only {current.free_mb:g} MB free; refusing to start"
        )
    return GpuSession(
        cfg=cfg,
        owner=owner,
        lease_file=lease,
        guard_mb=ceiling["guard_mb"],
        abort_c=ceiling["abort_c"],
        need_mb=need,
        reading=current,
        resident_before=tuple(resident_models(cfg, getter=getter)),
        poll_s=poll_s if poll_s is not None else DEFAULT_POLL_S,
        ttl_s=ttl_s,
        lease_token=token,
        smi_runner=smi_runner,
        http_get=getter,
        http_post=poster,
    )


def _host(cfg: dict[str, Any]) -> str:
    return str(
        config_mod.get(
            cfg, "models", "local_ollama_host", default="http://127.0.0.1:11434"
        )
    ).rstrip("/")


# --------------------------------------------------------------------------
# One-shot use
# --------------------------------------------------------------------------
class held:
    """`with held(cfg, owner, need_mb=...) as session:` for a single entrypoint."""

    def __init__(self, cfg: dict[str, Any], owner: str, **kwargs: Any) -> None:
        self._cfg = cfg
        self._owner = owner
        self._kwargs = kwargs
        self.session: GpuSession | None = None
        self.result: dict[str, Any] = {}

    def __enter__(self) -> GpuSession:
        self.session = acquire(self._cfg, self._owner, **self._kwargs)
        return self.session

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: types.TracebackType | None,
    ) -> bool:
        if self.session is not None:
            self.result = self.session.release()
        return False
