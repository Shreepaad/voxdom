from pathlib import Path

import pytest

from voxdom.browser.tree import build, load_raw

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def tree():
    def _load(name: str):
        return build(load_raw(str(FIX / f"{name}.json.gz")), target_id="t")
    return _load


@pytest.fixture(autouse=True)
def _keep_traces_out_of_real_logs(tmp_path, monkeypatch):
    """Agent runs in tests write traces; keep them out of ~/.voxdom/logs (they showed up as fake "do it" commands)."""
    from voxdom.brain import agent
    monkeypatch.setattr(agent, "LOG_DIR", tmp_path)
