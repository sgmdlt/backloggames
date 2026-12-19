"""Build the offline catalogue from Blender Open Data grouped query exports."""
import argparse
from datetime import date
import json
from math import isfinite
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

from backlog.catalog import memory_suffix, model_id

BACKENDS = ("CPU", "CUDA", "OPTIX", "HIP", "ONEAPI", "METAL")
URL = "https://opendata.blender.org/benchmarks/query/"


def build(version, sources, facts):
    components = {}
    for backend, rows in sources.items():
        kind = "cpu" if backend == "CPU" else "gpu"
        for name, score, count in rows:
            if not name or count < 3 or not isfinite(score) or score <= 0 or "[ZLUDA]" in name:
                continue
            ident = model_id(kind, name)
            previous = components.get(ident)
            if previous and previous["samples"] >= count:
                continue
            vram = memory_suffix(name) if kind == "gpu" else None
            components[ident] = {
                "id": ident, "kind": kind, "name": name, "score": round(score, 3),
                "metric": f"blender-{version}-{backend}", "samples": count,
                **({"vram_gb": vram} if vram is not None else {}),
            }
    for row in facts:
        kind, name = row["kind"], row["name"]
        ident = model_id(kind, name)
        source = components.get(row.get("from", ident))
        # Expand only official variants. A variant with no separate benchmark
        # can still be selected, but cannot claim a score.
        if source is None:
            continue
        distinct_variant = ident != source["id"]
        components[ident] = {
            **source, "id": ident, "name": name,
            **({"score": 0, "samples": 0} if distinct_variant else {}),
            **{key: row[key] for key in ("vram_gb", "directx", "cores", "ghz") if key in row},
        }
    return [components[key] for key in sorted(components)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blender", default="4.3.0")
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--exports", type=Path, help="Read CPU.json, CUDA.json etc. from here.")
    parser.add_argument("--facts", type=Path, default=Path("backlog/data/hardware-facts.json"))
    parser.add_argument("--output", type=Path, default=Path("backlog/data/hardware.json"))
    args = parser.parse_args()
    sources = {}
    for backend in BACKENDS:
        if args.exports:
            path = args.exports / f"{backend}.json"
            if not path.is_file():
                continue
            result = json.loads(path.read_text())
        else:
            query = urlencode(dict(compute_type=backend, group_by="device_name",
                                   blender_version=args.blender, response_type="datatables"))
            with urlopen(f"{URL}?{query}", timeout=30) as response:
                result = json.load(response)
        sources[backend] = result["rows"]
    if not sources.get("CPU") or not any(rows for name, rows in sources.items() if name != "CPU"):
        parser.error("A CPU export and at least one GPU export are required.")
    facts = json.loads(args.facts.read_text()) if args.facts.is_file() else []
    components = build(args.blender, sources, facts)
    data = {"version": f"Blender {args.blender}, {args.date}", "source": URL, "license": "CC0-1.0",
            "components": components}
    tmp = args.output.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(args.output)
    print(f"{len(components)} models in {args.output}")


if __name__ == "__main__":
    main()
