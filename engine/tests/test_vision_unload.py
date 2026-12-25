"""The screenshot model takes gigabytes, so it's unloaded when it isn't used."""
import asyncio

from test_agent_loop import Worker
from voxdom.vision import vlm


def test_it_is_unloaded_when_not_used_for_a_while(monkeypatch):
    monkeypatch.setattr(vlm, "KEEP_S", 0.05)

    async def go():
        v = vlm.Vision(Worker())
        v.model = v.processor = object()
        v._unload_later()
        await asyncio.sleep(0.03)
        v._unload_later()          # used again: counted from here
        await asyncio.sleep(0.03)
        assert v.model is not None
        await asyncio.sleep(0.06)
        assert v.model is None and v.processor is None
    asyncio.run(go())
