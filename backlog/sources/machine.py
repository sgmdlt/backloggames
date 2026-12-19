"""The computer games are played on: read from this PC, or typed in by hand."""
import json
import logging
import math
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

# GPU memory comes from the registry: Win32_VideoController.AdapterRAM cannot exceed 4 GB.
_POWERSHELL = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$class = 'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0*'
@{
  cpu = (Get-CimInstance Win32_Processor | Select-Object -First 1).Name
  ram = (Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory
  os = (Get-CimInstance Win32_OperatingSystem).Caption
  gpus = @(Get-ItemProperty $class -ErrorAction SilentlyContinue | ForEach-Object {
    @{ name = $_.DriverDesc; vram = $_.'HardwareInformation.qwMemorySize' }
  })
} | ConvertTo-Json -Depth 4
"""


@dataclass
class Machine:
    cpu: str
    gpu: str
    ram_gb: int
    os: str
    cpu_id: str | None = None
    gpu_id: str | None = None
    vram_gb: float | None = None
    llm_fallback: bool = False


def describe(m: Machine) -> str:
    vram = f" ({m.vram_gb:g} GB VRAM)" if m.vram_gb else ""
    return f"CPU: {m.cpu}. GPU: {m.gpu}{vram}. RAM: {m.ram_gb} GB. OS: {m.os}."


def _ram_gb(size: int) -> int:
    """The OS reports a little less than installed, so round up to an even number."""
    return math.ceil(size / 2**30 / 2) * 2


def parse_windows(data: dict) -> Machine:
    gpu = max(data["gpus"], key=lambda g: g["vram"] or 0)
    memory = f" {round(gpu['vram'] / 2**30)} GB" if gpu["vram"] else ""
    return Machine(data["cpu"].strip(), gpu["name"] + memory, _ram_gb(data["ram"]), data["os"])


def parse_linux(cpuinfo: str, meminfo: str, gpu: str, os_name: str) -> Machine:
    """`gpu` is a "name, MiB" line from nvidia-smi or a bare name."""
    cpu, ram = re.search(r"model name\s*: (.+)", cpuinfo), re.search(r"MemTotal:\s*(\d+) kB", meminfo)
    assert cpu and ram
    gpu = (gpu.strip().splitlines() or [""])[0]
    if m := re.fullmatch(r"(.+), (\d+)", gpu):
        gpu = f"{m[1]} {round(int(m[2]) / 1024)} GB"
    return Machine(cpu[1], gpu, _ram_gb(int(ram[1]) * 1024), os_name)


def _run(*cmd: str) -> str:
    return subprocess.run(cmd, capture_output=True, check=True, timeout=30).stdout.decode()


def _linux_gpu() -> str:
    try:
        return _run("nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits")
    except (OSError, subprocess.SubprocessError):
        return "\n".join(re.findall(r"(?:VGA|3D).*?: (.+)", _run("lspci")))


def detect() -> Machine | None:
    try:
        if sys.platform == "win32":
            return parse_windows(json.loads(_run("powershell", "-NoProfile", "-Command", _POWERSHELL)))
        return parse_linux(Path("/proc/cpuinfo").read_text(), Path("/proc/meminfo").read_text(), _linux_gpu(), "Linux")
    except Exception as e:  # unknown system: the user types it in
        log.warning("hardware detection failed: %s", e)
        return None
