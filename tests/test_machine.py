from backlog.sources.machine import Machine, describe, parse_linux, parse_windows

CPUINFO = "processor\t: 0\nmodel name\t: Intel(R) Core(TM) i5-9400F CPU @ 2.90GHz\nmodel name\t: other\n"
MEMINFO = "MemTotal:       16300000 kB\nMemFree: 1 kB\n"


def test_parse_linux():
    assert parse_linux(CPUINFO, MEMINFO, "NVIDIA GeForce RTX 2060, 6144\n", "Linux") == Machine(
        "Intel(R) Core(TM) i5-9400F CPU @ 2.90GHz", "NVIDIA GeForce RTX 2060 6 GB", 16, "Linux")


def test_parse_linux_gpu_without_memory():
    assert parse_linux(CPUINFO, MEMINFO, "AMD Radeon RX 6600\n", "Linux").gpu == "AMD Radeon RX 6600"


def test_parse_windows_prefers_gpu_with_most_memory():
    data = {"cpu": "AMD Ryzen 5 5600 ", "ram": 17095000064, "os": "Майкрософт Windows 11 Pro",
            "gpus": [{"name": "AMD Radeon Graphics", "vram": 536870912}, {"name": "Virtual display", "vram": None},
                     {"name": "RTX 3060", "vram": 12884901888}]}
    assert parse_windows(data) == Machine("AMD Ryzen 5 5600", "RTX 3060 12 GB", 16, "Майкрософт Windows 11 Pro")


def test_describe():
    assert describe(Machine("Ryzen 5", "RTX 3060 12 GB", 16, "Windows 11")) == (
        "CPU: Ryzen 5. GPU: RTX 3060 12 GB. RAM: 16 GB. OS: Windows 11.")


def test_parse_linux_gpu_name_with_comma():
    name = "Advanced Micro Devices, Inc. [AMD/ATI] Navi 23 [Radeon RX 6600] (rev c7)"
    assert parse_linux(CPUINFO, MEMINFO, name, "Linux").gpu == name
