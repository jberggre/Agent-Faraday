"""Hardware detection: parsers against real-format output, and detect() with every probe faked."""
from __future__ import annotations

import subprocess

from faraday_ops import hardware as hw

NVIDIA = "NVIDIA GeForce RTX 4070 Ti SUPER, 16376\n"
MEMINFO = "MemTotal:       32592388 kB\nMemFree:         1200000 kB\n"
CPUINFO = "processor\t: 0\nmodel name\t: Intel(R) Core(TM) i7-14700K\nprocessor\t: 1\n"


def test_nvidia_smi_output_becomes_gpus() -> None:
    gpus = hw.parse_nvidia(NVIDIA + "NVIDIA GeForce GTX 1060 6GB, 6144\n")
    assert [(g.vendor, g.name, g.vram_mb, g.kind) for g in gpus] == [
        ("nvidia", "NVIDIA GeForce RTX 4070 Ti SUPER", 16376, "discrete"),
        ("nvidia", "NVIDIA GeForce GTX 1060 6GB", 6144, "discrete"),
    ]


def test_garbage_nvidia_lines_are_skipped_not_raised() -> None:
    assert hw.parse_nvidia("No devices were found\n\n") == ()


def test_meminfo_and_cpuinfo_parse() -> None:
    assert hw.parse_meminfo(MEMINFO) == 31828
    assert hw.parse_cpu_name(CPUINFO) == "Intel(R) Core(TM) i7-14700K"
    assert hw.parse_meminfo("nonsense") == 0


def test_amd_sysfs_reports_a_discrete_card_and_skips_a_tiny_integrated_one() -> None:
    files = {
        "/sys/class/drm/card0/device/vendor": "0x1002\n",
        "/sys/class/drm/card0/device/mem_info_vram_total": str(16 * 1024**3) + "\n",
        "/sys/class/drm/card1/device/vendor": "0x1002\n",
        "/sys/class/drm/card1/device/mem_info_vram_total": str(512 * 1024**2) + "\n",
    }
    gpus = hw.amd_from_sysfs(["/sys/class/drm/card0", "/sys/class/drm/card1"], lambda p: files[p])
    assert [(g.vendor, g.vram_mb, g.kind) for g in gpus] == [("amd", 16384, "discrete")]


def test_apple_silicon_is_unified_memory_with_a_usable_share() -> None:
    gpu = hw.apple_gpu(ram_mb=32768, cpu="Apple M2 Pro")
    assert (gpu.vendor, gpu.kind, gpu.vram_mb) == ("apple", "unified", int(32768 * hw.APPLE_USABLE_SHARE))


def test_windows_memory_parses() -> None:
    assert hw.parse_wmic_memory("\r\nTotalPhysicalMemory=17179869184\r\n\r\n") == 16384


def _env(**over):
    base = dict(
        system="Linux", machine="x86_64", cpu_count=28,
        run=lambda argv: NVIDIA if argv[0] == "nvidia-smi" else (_ for _ in ()).throw(FileNotFoundError(argv[0])),
        read_text=lambda p: MEMINFO if p == "/proc/meminfo" else CPUINFO,
        glob=lambda pattern: [], which=lambda name: "/usr/bin/ollama" if name == "ollama" else None,
        disk_free_gb=lambda: 1500, ollama_up=lambda: True,
    )
    base.update(over)
    return hw.Env(**base)


def test_detect_assembles_a_linux_nvidia_machine() -> None:
    h = hw.detect(_env())
    assert (h.os, h.cpu, h.cores, h.ram_mb, h.disk_free_gb, h.ollama) == ("Linux", "Intel(R) Core(TM) i7-14700K", 28, 31828, 1500, "running")
    assert h.gpus[0].vram_mb == 16376 and h.best_gpu_mb == 16376


def test_detect_with_no_gpu_tools_and_no_ollama_is_cpu_only_not_an_error() -> None:
    def no_tools(argv):
        raise FileNotFoundError(argv[0])

    h = hw.detect(_env(run=no_tools, which=lambda n: None, ollama_up=lambda: False))
    assert h.gpus == () and h.best_gpu_mb == 0 and h.ollama == "missing"


def test_a_command_that_times_out_or_fails_is_treated_as_absent() -> None:
    def hangs(argv):
        raise subprocess.TimeoutExpired(argv, 5)

    assert hw.detect(_env(run=hangs)).gpus == ()


def test_installed_but_not_running_ollama_is_reported_as_installed() -> None:
    assert hw.detect(_env(ollama_up=lambda: False)).ollama == "installed"


def test_apple_machine_detects_unified_memory() -> None:
    def mac(argv):
        return {"hw.memsize": "17179869184\n", "machdep.cpu.brand_string": "Apple M1\n"}[argv[-1]]

    h = hw.detect(_env(system="Darwin", machine="arm64", run=mac, which=lambda n: None, ollama_up=lambda: False))
    assert h.ram_mb == 16384 and h.gpus[0].kind == "unified" and h.cpu == "Apple M1"
