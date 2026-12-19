from scripts.benchmark import measure, report


async def test_report_and_fixture_are_reproducible(tmp_path):
    first = await measure(tmp_path / "first", 8, browser=None)
    second = await measure(tmp_path / "second", 8, browser=None)
    assert first["sync"]["first"]["calls"] == second["sync"]["first"]["calls"]
    assert first["sync"]["repeat"]["calls"] == second["sync"]["repeat"]["calls"]
    assert report([first, second])["samples"] == 2
    assert first["sync"]["first"]["calls"]["owned"] == 1
