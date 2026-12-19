"""Versioned local CPU and GPU catalogue."""
import json
import logging
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

Kind = Literal["cpu", "gpu"]
DEFAULT_CATALOG = Path(__file__).parent / "data" / "hardware.json"
log = logging.getLogger(__name__)

# Keep mobile suffixes, Ti/Super and explicit VRAM. Strip presentation differences.
_BRANDS = re.compile(r"\b(?:intel|amd|nvidia|geforce|radeon|processor|graphics|gpu|cpu)\b")
_CLOCK_SUFFIX = re.compile(r"\s*@\s*\d+(?:[.,]\d+)?\s*(?:ghz|mhz)\s*$")
_VRAM_SUFFIX = re.compile(r"(?:\(|\b)\s*(\d+(?:[.,]\d+)?)\s*(?:gb|gib)\)?\s*$", re.I)


def normalize(name: str) -> str:
    text = name.casefold().replace("®", "").replace("™", "")
    text = re.sub(r"\((?:tm|r)\)|\b\d+(?:th|st|nd|rd) gen\b|\b(?:\d+|six|eight|twelve|sixteen|four|ten|twenty[- ]four)[- ]core\b|\bwith radeon graphics\b", " ", text)
    text = _CLOCK_SUFFIX.sub("", text)
    text = re.sub(r"\b(?<=t)\s+(?=i\b)|\s+-\s+|(?<=\d)\s+(?=(?:ti|super|xt|xtx)\b)", "", text)
    text = re.sub(r"\b(?:notebook|mobile)\b", "laptop", text)
    text = re.sub(r"\b(rtx|gtx|rx|gt|arc|ryzen)(?=\d)", r"\1 ", text)
    # Preserve feature names and suffixes while making display punctuation irrelevant.
    text = _BRANDS.sub(" ", text)
    text = re.sub(r"(?<=\d)\s*gb\b", "gb", text)
    return " ".join(re.findall(r"[a-z0-9]+", text))


def model_id(kind: Kind, name: str) -> str:
    return f"{kind}:" + normalize(name).replace(" ", "-")


def _lookup_key(name: str) -> str:
    return re.sub(r"\bcore (?=i[3579]\b)", "", normalize(name))


def memory_suffix(name: str) -> float | None:
    match = _VRAM_SUFFIX.search(name)
    return float(match[1].replace(",", ".")) if match else None


def name_without_memory(name: str) -> str:
    return _VRAM_SUFFIX.sub("", name).strip()


@dataclass(frozen=True)
class Component:
    id: str
    kind: Kind
    name: str
    score: float
    metric: str
    samples: int = 0
    vram_gb: float | None = None
    directx: float | None = None
    cores: int | None = None
    ghz: float | None = None


class Catalog:
    def __init__(self, version: str, components: list[Component], revision: int = 0):
        self.version = version
        self.revision = revision
        self.components = {model.id: model for model in components}
        self._names = {(model.kind, _lookup_key(model.name)): model for model in self.components.values()}
        self._gpu_variants: dict[str, list[Component]] = {}
        for model in self.components.values():
            if model.kind == "gpu":
                key = normalize(name_without_memory(model.name))
                self._gpu_variants.setdefault(key, []).append(model)

    def get(self, kind: Kind, name: str, selected: str | None = None) -> Component | None:
        if selected and (model := self.components.get(selected)) and model.kind == kind:
            return model
        key = _lookup_key(name)
        if not key:
            return None
        if kind == "gpu":
            base = normalize(name_without_memory(name))
            variants = self._gpu_variants.get(base, [])
            vram = memory_suffix(name)
            if vram is not None:
                exact = [model for model in variants if model.vram_gb == vram]
                if exact:
                    return exact[0] if len(exact) == 1 else None
            # A model without an explicit VRAM suffix can't select one of several variants.
            if len(variants) > 1:
                return None
            if len(variants) == 1:
                model = variants[0]
                return model if vram is None or model.vram_gb is None or model.vram_gb == vram else None
        return self._names.get((kind, key))

    def requirement(self, kind: Kind, name: str) -> Component | None:
        return self._names.get((kind, _lookup_key(name))) or self.get(kind, name)

    def search(self, kind: Kind, query: str, limit: int = 20) -> list[Component]:
        terms = _lookup_key(query).split()
        if not terms:
            return []
        matches = [
            (name != " ".join(terms), not name.startswith(" ".join(terms)), name, model)
            for (category, name), model in self._names.items()
            if category == kind and all(term in name for term in terms)
        ]
        return [item[-1] for item in sorted(matches, key=lambda item: item[:3])[:limit]]


@lru_cache(maxsize=4)
def _read(path: Path, modified: int) -> Catalog:
    data = json.loads(path.read_text(encoding="utf-8"))
    version = data["version"]
    components = [Component(**item) for item in data["components"]]
    if not isinstance(version, str) or not version or len({item.id for item in components}) != len(components):
        raise ValueError("invalid catalogue version or duplicate model")
    for item in components:
        if item.kind not in ("cpu", "gpu") or not all(isinstance(s, str) and s for s in (item.id, item.name, item.metric)):
            raise ValueError("invalid model identifiers")
        optional = (item.vram_gb, item.directx, item.cores, item.ghz)
        if any(type(n) not in (int, float) or not math.isfinite(n) or n < 0
               for n in (item.score, item.samples, *(n for n in optional if n is not None))):
            raise ValueError("invalid model statistics")
    return Catalog(version, components, modified)


def load_catalog(path: Path | None = None) -> Catalog:
    path = path or DEFAULT_CATALOG
    try:
        return _read(path, path.stat().st_mtime_ns)
    except (OSError, ValueError, KeyError, TypeError) as error:
        log.warning("Cannot load hardware catalogue %s: %s", path, error)
        if path != DEFAULT_CATALOG:
            return load_catalog()
        return Catalog("unavailable", [])
