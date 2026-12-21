"""Compare the listed Steam PC requirements with a profile's hardware."""
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from backlog.catalog import Catalog, Component, memory_suffix
from backlog.sources.machine import Machine

Status = Literal["pass", "fail", "unknown"]
Verdict = Literal["excellent", "runs", "no", "unknown"]
_MEMORY = re.compile(r"(?<!\w)(\d+(?:[.,]\d+)?)\s*(gb|gib|mb|mib|гб|мб)\b", re.I)
_MODEL_PREFIX = r"(?:(?:Intel|AMD|ATI|NVIDIA|GeForce|Radeon|Core|Ryzen|RTX|GTX|RX|Arc)\b|i[3579][ -]?\d)"
_ALT = re.compile(rf"\s+(?:or|или)\s+|\s*[/,]\s*(?={_MODEL_PREFIX})", re.I)
_EQUIVALENT = re.compile(r"\b(?:or|или)\s+(?:better|higher|equivalent|greater|выше|лучше|аналог)\w*", re.I)
_CPU = re.compile(r"\b(?:Core\s+Ultra\s+[3579]\s+\d{3}[A-Z]{0,3}|(?:Core\s+)?i[3579][ -]?\d{3,5}[A-Z]{0,4}|Ryzen\s+[3579]\s+\d{4}[A-Z0-9]{0,4}|FX[ -]?\d{4}|Phenom\s+II\s+X[2346]\s+\d{3,4}[A-Z]{0,2}|Core\s+(?:2\s+)?(?:Duo|Quad)\s+[EQ]\d{4})\b", re.I)
_GPU = re.compile(r"\b(?:(?:RTX|GTX|GT|RX|R[579])[ -]?\d{3,4}(?:\s*(?:Ti(?:\s*Super)?|Super|XTX|XT|GRE|M|S))?(?:\s+(?:Laptop|Mobile|Notebook)(?:\s+GPU)?)?|Arc\s+[AB]\d{3}M?)\b", re.I)
_GPU_FAMILY = re.compile(r"\b(?:Radeon\s+HD\s+[2-8]000|GeForce\s+[6-9])(?![\w.])", re.I)
_DIRECTX = re.compile(r"\b(?:directx|dx)\s*(?:version\s*)?(\d+(?:\.\d+)?)(?![\d_.])\s*(?:[a-z]\b)?", re.I)
_CORE_COUNT = re.compile(r"\b(\d+)\s*[- ]?\s*cores?\b", re.I)
_GHZ = re.compile(r"\b(\d+(?:[.,]\d+)?)\s*(ghz|mhz)\b", re.I)
_GPU_TECH = re.compile(
    r"\b(?:Vulkan|OpenGL|CUDA|shader(?:\s+model)?|ray[ -]?tracing|feature[ -]?level|DXR|"
    r"DirectX\s*12\s+Ultimate|(?:directx|dx)\s*(?:version\s*)?\d+_\d+|"
    r"(?:discrete|discreet|integrated|dedicated)\s+(?:video card|GPU|graphics))\b",
    re.I,
)


@dataclass(frozen=True)
class Check:
    status: Status
    reason: str
    required: float | None = None
    available: float | None = None


@dataclass(frozen=True)
class Level:
    ram: Check
    cpu: Check
    gpu: Check

    @property
    def status(self) -> Status:
        checks = (self.ram, self.cpu, self.gpu)
        if any(check.status == "fail" for check in checks):
            return "fail"
        return "pass" if all(check.status == "pass" for check in checks) else "unknown"


@dataclass(frozen=True)
class Compatibility:
    minimum: Level
    recommended: Level

    @property
    def verdict(self) -> Verdict:
        if self.minimum.status == "fail":
            return "no"
        if self.minimum.status == "pass":
            return "excellent" if self.recommended.status == "pass" else "runs"
        return "unknown"


@lru_cache(maxsize=4096)
def _sections(text: str) -> dict[str, str]:
    labels = {"memory": "ram", "ram": "ram", "оперативная память": "ram",
              "processor": "cpu", "cpu": "cpu", "процессор": "cpu",
              "graphics": "gpu", "gpu": "gpu", "video card": "gpu", "графика": "gpu", "видеокарта": "gpu",
              "directx": "directx", "additional notes": "notes", "дополнительно": "notes"}
    sections: dict[str, str] = {}
    for line in text.splitlines():
        label, separator, value = re.sub(r"^(minimum|recommended)\s*:\s*", "", line, flags=re.I).partition(":")
        field = labels.get(label.strip().casefold())
        if separator and field:
            value = value.strip()
            sections[field] = f"{sections[field]} / {value}" if sections.get(field) else value
    return sections


def _memory(text: str) -> float | None:
    if re.search(r"\d\s*[/–—-]\s*\d", text):
        return None
    values = {float(number.replace(",", ".")) / (1024 if unit.casefold() in {"mb", "mib", "мб"} else 1)
              for number, unit in _MEMORY.findall(text)}
    return values.pop() if len(values) == 1 else None


def system_ram(text: str) -> float | None:
    field = _sections(text).get("ram", "")
    return _memory(field) if not re.search(r"\b(?:vram|video ram|video memory|storage|disk)\b", field, re.I) else None


def _threshold(required: float | None, available: float | None, label: str, unit: str) -> Check:
    need = f"{required:g}{unit}" if required is not None else "не указано однозначно"
    have = f"{available:g}{unit}" if available is not None else "неизвестно"
    reason = f"{label}: требуется {need}, у вас {have}."
    if required is None or available is None:
        return Check("unknown", reason, required, available)
    return Check("pass" if available >= required else "fail", reason, required, available)


def _alternatives(text: str) -> list[str]:
    return [part.strip() for part in _ALT.split(_EQUIVALENT.sub("", text)) if part.strip()]


def _combine(checks: list[Check], empty: str, *, alternatives: bool = False, show_status: bool = True) -> Check:
    if not checks:
        return Check("unknown", empty)
    states = {check.status for check in checks}
    if alternatives:
        status = "pass" if "pass" in states else ("fail" if states == {"fail"} else "unknown")
    else:
        status = "fail" if "fail" in states else ("unknown" if "unknown" in states else "pass")
    labels = {"pass": "подходит", "fail": "не подходит", "unknown": "неизвестно"}
    reasons = (f"{labels[check.status]} · {check.reason}" if show_status else check.reason for check in checks)
    return Check(status, " / ".join(reasons))


def _score(own: Component | None, required: Component | None, name: str) -> Check:
    if required is None:
        return Check("unknown", f"{name}: в справочнике нет однозначной модели.")
    if own is None:
        return Check("unknown", f"{required.name}: ваша модель не определена.")
    if own.id == required.id:
        return Check("pass", f"{own.name}: совпадает с требованием.")
    if own.metric != required.metric or not own.score or not required.score:
        return Check("unknown", f"{own.name} и {required.name}: нет сопоставимых результатов.")
    status = "pass" if own.score >= required.score else "fail"
    return Check(status, f"{own.name} {own.score:g} / {required.name} {required.score:g} ({own.metric}).")


def _cpu(option: str, own: Component | None, catalog: Catalog) -> Check:
    if model := _CPU.search(option):
        return _score(own, catalog.requirement("cpu", model[0]), model[0])
    cores = _CORE_COUNT.search(option)
    ghz = _GHZ.search(option)
    minimum_cores = int(cores[1]) if cores else next(
        (count for word, count in (("dual", 2), ("quad", 4), ("hexa", 6), ("octa", 8))
         if re.search(rf"\b{word}[ -]?core\b", option, re.I)), None
    )
    minimum_ghz = float(ghz[1].replace(",", ".")) / (1000 if ghz[2].lower() == "mhz" else 1) if ghz else None
    checks = []
    if minimum_cores is not None:
        checks.append(_threshold(minimum_cores, own.cores if own else None, "Ядра", ""))
    if minimum_ghz is not None and (minimum_cores is not None or ghz and ghz.start() == 0):
        checks.append(_threshold(minimum_ghz, own.ghz if own else None, "Базовая частота", " ГГц"))
    elif minimum_cores is not None and re.search(r"\d+[.,]\d+", option):
        checks.append(Check("unknown", "Частота задана без однозначной единицы."))
    return _combine(checks, f"Процессор: не удалось разобрать «{option}».")


def _gpu(option: str, own: Component | None, vram: float | None, shared: str, catalog: Catalog) -> Check:
    checks = []
    ram = _memory(option)
    model = _GPU.search(option)
    if model:
        name = model[0]
        required = catalog.requirement("gpu", f"{name} {ram:g} GB") if ram is not None else None
        checks.append(_score(own, required or catalog.requirement("gpu", name), name))
    elif family := _GPU_FAMILY.search(option):
        checks.append(Check("unknown", f"Видеокарта: указана серия {family[0]}, нет сравнения производительности."))
    elif re.search(r"\b(?:ati|radeon|geforce|nvidia|amd|intel)\b", option, re.I):
        checks.append(Check("unknown", f"Видеокарта: не удалось разобрать «{option}»."))
    if ram is not None:
        checks.append(_threshold(ram, vram, "Видеопамять", " ГБ"))
    elif _MEMORY.search(option):
        checks.append(Check("unknown", "Видеопамять: перечислено несколько объёмов."))
    if _MEMORY.search(shared):
        checks.append(_threshold(_memory(shared), vram, "Общая видеопамять", " ГБ"))
    checks.extend(_gpu_api(f"{option}\n{shared}", own))
    return _combine(checks, f"Видеокарта: не удалось разобрать «{option}».", show_status=False)


def _gpu_api(technologies: str, own: Component | None) -> list[Check]:
    checks = []
    versions = [float(match[1]) for match in _DIRECTX.finditer(technologies)]
    if versions:
        checks.append(_threshold(max(versions), own.directx if own else None, "DirectX", ""))
    if extra := _GPU_TECH.search(technologies):
        checks.append(Check("unknown", f"Нет подтверждённых данных о поддержке {extra[0]}."))
    return checks


@lru_cache(maxsize=4096)
def _evaluate(catalog: Catalog, minimum: str, recommended: str, cpu: Component | None, gpu: Component | None,
              ram: int | None, vram: float | None) -> Compatibility:
    def level(text: str) -> Level:
        parts = _sections(text)
        graphics = parts.get("gpu", "")
        shared = ""
        tail = re.search(r"[,;]\s*(?=(?:DirectX|DX)\b)|;\s*(?=[^;]*\b(?:all GPUs|all cards)\b)", graphics, re.I)
        if tail:
            graphics, shared = graphics[:tail.start()], graphics[tail.end():]
        notes = parts.get("notes", "")
        if re.search(r"\b(?:vram|video memory)\b", notes, re.I) and re.search(r"\b(?:required|minimum)\b", notes, re.I):
            if _memory(notes) is not None:
                shared = f"{shared}\n{notes}"
        gpu_parts = _alternatives(graphics)
        gpu_checks = []
        if gpu_parts or shared:
            gpu_checks.append(_combine([_gpu(option, gpu, vram, shared, catalog) for option in gpu_parts or [""]],
                                       "Требование к видеокарте не указано.", alternatives=True))
        if directx := parts.get("directx"):
            gpu_checks.extend(_gpu_api(f"DirectX {directx}", gpu)
                              or [Check("unknown", f"Не удалось разобрать требование DirectX «{directx}».")])
        return Level(
            _threshold(system_ram(text), ram, "Оперативная память", " ГБ"),
            _combine([_cpu(option, cpu, catalog) for option in _alternatives(parts.get("cpu", ""))],
                     "Требование к процессору не указано.", alternatives=True),
            _combine(gpu_checks, "Требование к видеокарте не указано.", show_status=False),
        )

    return Compatibility(level(minimum), level(recommended))


def evaluate(machine: Machine | None, minimum: str | None, recommended: str | None, catalog: Catalog) -> Compatibility:
    cpu = catalog.get("cpu", machine.cpu, machine.cpu_id) if machine else None
    gpu = catalog.get("gpu", machine.gpu, machine.gpu_id) if machine else None
    vram = (machine.vram_gb or memory_suffix(machine.gpu)) if machine else None
    return _evaluate(catalog, minimum or "", recommended or "", cpu, gpu,
                     (machine.ram_gb or None) if machine else None, vram or (gpu.vram_gb if gpu else None))
