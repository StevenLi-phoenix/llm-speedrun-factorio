"""Supervisor.game_loop survives a failed RCON call (server restarting) and keeps sampling."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import run  # noqa: E402


def test_failed_speed_set_does_not_end_the_loop(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "KPI_EVERY", 0)
    calls = {"kpi": 0}

    async def main():
        stop = asyncio.Event()

        async def read_kpi():
            calls["kpi"] += 1
            if calls["kpi"] >= 3:
                stop.set()
            return {"tick": calls["kpi"] * 60, "speed": 1.0}

        async def rcon_exec(cmd):
            raise ConnectionError("RCON down")

        async def _sleep(s):
            await asyncio.sleep(0)

        s = SimpleNamespace(stop=stop, read_kpi=read_kpi, rcon_exec=rcon_exec, _sleep=_sleep, kpi=None, kpi_hist=[],
                            ups=0.0, root=tmp_path, speed=2.0)
        await asyncio.wait_for(run.Supervisor.game_loop(s), 5)

    asyncio.run(main())
    assert calls["kpi"] == 3
    assert len((tmp_path / "kpi.jsonl").read_text().splitlines()) == 3
