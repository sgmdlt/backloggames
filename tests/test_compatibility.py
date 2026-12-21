import pytest

from backlog.catalog import Catalog, Component
from backlog.compatibility import evaluate, system_ram
from backlog.sources.machine import Machine

CATALOG = Catalog("fixture", [
    Component("cpu:core-i5-8400", "cpu", "Intel Core i5-8400", 100, "cpu", cores=6, ghz=2.8),
    Component("cpu:ryzen-5-2600", "cpu", "AMD Ryzen 5 2600", 100, "cpu"),
    Component("cpu:core-i5-12600k", "cpu", "Intel Core i5-12600K", 150, "cpu"),
    Component("cpu:core-i5-10400", "cpu", "Intel Core i5-10400", 80, "cpu"),
    Component("gpu:rtx-3060", "gpu", "NVIDIA RTX 3060", 200, "cuda", vram_gb=8, directx=12),
    Component("gpu:rtx-3060-laptop", "gpu", "NVIDIA RTX 3060 Laptop GPU", 150, "cuda", vram_gb=6, directx=12),
    Component("gpu:gtx-1060", "gpu", "NVIDIA GTX 1060", 80, "cuda", vram_gb=6, directx=11),
    Component("gpu:rtx-4070ti", "gpu", "NVIDIA RTX 4070 Ti", 300, "cuda", vram_gb=12, directx=12),
    Component("gpu:rtx-4070ti-super", "gpu", "NVIDIA RTX 4070 Ti Super", 350, "cuda", vram_gb=16, directx=12),
])


@pytest.mark.parametrize("text, expected", [
    ("Memory: 8192 MB RAM\nGraphics: 12 GB VRAM\nStorage: 40 GB", 8),
    ("Оперативная память: 8 ГБ", 8),
    ("Graphics: 16 GB VRAM\nStorage: 40 GB", None),
    ("Memory: 8 GB (Windows) or 16 GB (Linux)", None),
    ("Memory: Video RAM 8 GB", None),
    ("Memory: 8–16 GB", None),
])
def test_ram_uses_the_system_memory_field(text, expected):
    assert system_ram(text) == expected


def test_minimum_and_recommended_are_evaluated_independently():
    minimum = "Processor: AMD Ryzen 5 2600\nMemory: 8 GB\nGraphics: GTX 1060 (6 GB VRAM)\nDirectX: 12"
    machine = Machine("Intel Core i5-8400", "RTX 3060", 8, "")
    recommended = minimum.replace("8 GB\n", "16 GB\n")
    assert evaluate(machine, minimum, recommended, CATALOG).verdict == "runs"
    assert evaluate(machine, minimum, minimum, CATALOG).verdict == "excellent"
    assert evaluate(machine, minimum.replace("8 GB\n", "9 GB\n"), None, CATALOG).verdict == "no"


def test_gpu_does_not_combine_performance_and_vram_of_different_alternatives():
    machine = Machine("Intel Core i5-8400", "RTX 3060 Laptop GPU", 16, "")
    text = ("Processor: Dual Core 2.4 GHz\nMemory: 8 GB\n"
            "Graphics: RTX 3060 with 4 GB VRAM or GTX 1060 with 8 GB VRAM")
    results = evaluate(machine, text, None, CATALOG)
    assert results.minimum.gpu.status == "fail"
    assert results.verdict == "no"


def test_unknown_alternative_prevents_cpu_rejection():
    machine = Machine("Intel Core i5-8400", "RTX 3060", 16, "")
    text = "Processor: 8 cores 3 GHz or Intel Core i9-99999\nMemory: 8 GB\nGraphics: RTX 3060"
    assert evaluate(machine, text, None, CATALOG).verdict == "unknown"


def test_last_cpu_alternative_can_be_referred_to_without_a_vendor_name():
    machine = Machine("Intel Core i5-8400", "RTX 3060", 16, "")
    text = "Processor: Intel Core i5-12600K/i5-10400\nMemory: 8 GB\nGraphics: RTX 3060"
    assert evaluate(machine, text, None, CATALOG).verdict == "runs"


@pytest.mark.parametrize("graphics, extra, verdict", [
    ("RTX 4070 Ti SUPER", "", "no"),
    ("GTX 1060 / RTX 3060, DirectX 12 Ultimate", "", "unknown"),
    ("RTX 3060 8 GB or RTX 4070 Ti SUPER; 16 GB VRAM required for all GPUs", "", "no"),
    ("RTX 3060", "\nAdditional Notes: 16 GB dedicated VRAM required", "no"),
    ("RTX 3060", "\nDirectX: Version 12_2", "unknown"),
])
def test_shared_graphics_constraints_and_model_modifiers(graphics, extra, verdict):
    machine = Machine("Intel Core i5-8400", "RTX 4070 Ti", 16, "")
    text = f"Processor: Core i5-8400\nMemory: 8 GB\nGraphics: {graphics}{extra}"
    assert evaluate(machine, text, None, CATALOG).verdict == verdict


def test_real_game_sample_matches_reviewed_requirements():
    from scripts.hardware_accuracy import measure
    report = measure()
    assert report["count"] == 21
    assert [case for case in report["games"] if case["expected"] != case["actual"]] == []


def test_scanner_sombre_recognizes_legacy_gpu_families_and_checks_directx():
    from backlog.catalog import load_catalog

    machine = Machine("Intel Core i5-8300H CPU @ 2.30GHz", "NVIDIA GeForce GTX 1050 3 GB", 16, "Windows 10")
    minimum = ("Processor: Intel Core i5-2500K @ 3.3 GHz or AMD Phenom II x4 940 @ 3.0 GHz or AMD FX-8350 @ 4.0 GHz\n"
               "Memory: 4 GB RAM\nGraphics: Radeon HD 2000/GeForce 8\nDirectX: Version 10")
    result = evaluate(machine, minimum, None, load_catalog())
    assert result.minimum.ram.status == "pass"
    assert result.minimum.cpu.status == "pass"
    assert "Phenom II x4 940: в справочнике" in result.minimum.cpu.reason
    assert result.minimum.gpu.status == "unknown"
    assert "серия Radeon HD 2000" in result.minimum.gpu.reason
    assert "серия GeForce 8" in result.minimum.gpu.reason
    assert result.minimum.gpu.reason.count("DirectX: требуется 10, у вас 12.") == 1
    assert "неизвестно · неизвестно" not in result.minimum.gpu.reason
    assert result.verdict == "unknown"


def test_shared_directx_requirement_applies_even_if_a_gpu_alternative_passes():
    machine = Machine("Intel Core i5-8400", "GTX 1060", 16, "Windows 10")
    requirements = "Processor: Core i5-8400\nMemory: 4 GB\nGraphics: GeForce 8 or GTX 1060\nDirectX: 12"
    result = evaluate(machine, requirements, None, CATALOG)
    assert result.minimum.gpu.status == "fail"
    assert result.minimum.gpu.reason.count("DirectX: требуется 12, у вас 11.") == 1
    assert result.verdict == "no"
