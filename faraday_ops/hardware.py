"""What this machine has, read without the network and without sending anything anywhere.

Every probe goes through `Env`, so the parsers are tested against real-format
output and `detect()` is tested with all probes faked. A probe that is missing,
fails or hangs is treated as "not present", never as an error: a machine with no
GPU tools is a valid machine, and the answer for it is "CPU only".
"""
from __future__ import annotations

import glob as _glob
import os
import platform
import re
import shutil
import subprocess
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

# macOS lets the GPU use roughly this share of unified memory by default.
APPLE_USABLE_SHARE = 0.70
MIN_DISCRETE_AMD_MB = 2048  # below this a sysfs "GPU" is an integrated slice, not a card


@dataclass(frozen=True)
class Gpu:
    vendor: str  # nvidia | amd | apple
    name: str
    vram_mb: int  # for unified memory: the usable share of RAM
    kind: str  # discrete | unified


@dataclass(frozen=True)
class Hardware:
    os: str
    arch: str
    cpu: str
    cores: int
    ram_mb: int
    disk_free_gb: int
    gpus: tuple[Gpu, ...]
    ollama: str  # running | installed | missing

    @property
    def best_gpu_mb(self) -> int:
        return max((g.vram_mb for g in self.gpus), default=0)


@dataclass(frozen=True)
class Env:
    system: str
    machine: str
    cpu_count: int
    run: Callable[[list[str]], str]
    read_text: Callable[[str], str]
    glob: Callable[[str], list[str]]
    which: Callable[[str], str | None]
    disk_free_gb: Callable[[], int]
    ollama_up: Callable[[], bool]


def parse_nvidia(text: str) -> tuple[Gpu, ...]:
    gpus = []
    for line in text.splitlines():
        name, _, mem = line.rpartition(",")
        if name.strip() and mem.strip().isdigit():
            gpus.append(Gpu("nvidia", name.strip(), int(mem.strip()), "discrete"))
    return tuple(gpus)


def parse_meminfo(text: str) -> int:
    match = re.search(r"^MemTotal:\s+(\d+)\s*kB", text, re.M)
    return int(match.group(1)) // 1024 if match else 0


def parse_cpu_name(text: str) -> str:
    match = re.search(r"^model name\s*:\s*(.+)$", text, re.M)
    return match.group(1).strip() if match else ""


def parse_wmic_memory(text: str) -> int:
    match = re.search(r"TotalPhysicalMemory=(\d+)", text)
    return int(match.group(1)) // (1024 * 1024) if match else 0


def amd_from_sysfs(cards: list[str], read: Callable[[str], str]) -> tuple[Gpu, ...]:
    gpus = []
    for card in cards:
        try:
            vendor = read(f"{card}/device/vendor").strip()
            vram = int(read(f"{card}/device/mem_info_vram_total").strip()) // (1024 * 1024)
        except (OSError, ValueError, KeyError):
            continue
        if vendor == "0x1002" and vram >= MIN_DISCRETE_AMD_MB:
            gpus.append(Gpu("amd", f"AMD GPU ({card.rsplit('/', 1)[-1]})", vram, "discrete"))
    return tuple(gpus)


def apple_gpu(ram_mb: int, cpu: str) -> Gpu:
    return Gpu("apple", cpu or "Apple Silicon", int(ram_mb * APPLE_USABLE_SHARE), "unified")


def _try(env: Env, argv: list[str]) -> str:
    try:
        return env.run(argv)
    except (OSError, subprocess.SubprocessError, KeyError):
        return ""


def detect(env: Env | None = None) -> Hardware:
    env = env or default_env()
    system = env.system
    ram_mb, cpu, gpus = 0, "", ()
    if system == "Darwin":
        ram_mb = int((_try(env, ["sysctl", "-n", "hw.memsize"]).strip() or "0")) // (1024 * 1024)
        cpu = _try(env, ["sysctl", "-n", "machdep.cpu.brand_string"]).strip()
        if env.machine == "arm64" and ram_mb:
            gpus = (apple_gpu(ram_mb, cpu),)
    elif system == "Windows":
        ram_mb = parse_wmic_memory(_try(env, ["wmic", "computersystem", "get", "totalphysicalmemory", "/value"]))
        cpu = _try(env, ["wmic", "cpu", "get", "name", "/value"]).partition("=")[2].strip()
        gpus = parse_nvidia(_try(env, ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"]))
    else:
        try:
            ram_mb = parse_meminfo(env.read_text("/proc/meminfo"))
            cpu = parse_cpu_name(env.read_text("/proc/cpuinfo"))
        except OSError:
            pass
        gpus = parse_nvidia(_try(env, ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"]))
        if not gpus:
            gpus = amd_from_sysfs(env.glob("/sys/class/drm/card[0-9]*"), env.read_text)
    if env.which("ollama") is None:
        ollama = "missing"
    else:
        ollama = "running" if env.ollama_up() else "installed"
    return Hardware(system, env.machine, cpu, env.cpu_count, ram_mb, env.disk_free_gb(), tuple(gpus), ollama)


def default_env() -> Env:
    def run(argv: list[str]) -> str:
        return subprocess.run(argv, capture_output=True, text=True, timeout=8, check=True).stdout

    def ollama_up() -> bool:
        try:
            with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=2) as response:
                return response.status == 200
        except (OSError, ValueError):
            return False

    return Env(
        system=platform.system(), machine=platform.machine(), cpu_count=os.cpu_count() or 1,
        run=run, read_text=lambda p: Path(p).read_text(encoding="utf-8", errors="replace"),
        glob=lambda pattern: sorted(_glob.glob(pattern)), which=shutil.which,
        disk_free_gb=lambda: int(shutil.disk_usage(Path.home()).free // 1024**3), ollama_up=ollama_up,
    )
