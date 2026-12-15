import copy
import os
import sys
from pathlib import Path
from typing import Any, Dict

import pytest
from nicegui import Client, ui

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DEFAULT_ANSWER: Dict[str, Any] = {
    "global": {
        "keyboard": "de",
        "country": "at",
        "fqdn": "pveauto.testinstall",
        "mailto": "mail@no.invalid",
        "timezone": "Europe/Vienna",
        "root-password": "123456",
    },
    "network": {
        "source": "from-dhcp",
    },
    "disk-setup": {
        "filesystem": "zfs",
        "zfs.raid": "raid1",
        "disk-list": ["sda", "sdb"],
    },
}


class FakeRequest:
    """Minimal stand-in for FastAPI Request in unit tests."""

    def __init__(self, payload: Dict[str, Any]) -> None:
        self._payload = payload

    async def json(self) -> Dict[str, Any]:
        return self._payload


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate working directory, data/logs, and in-memory autopve singletons per test."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data" / "files").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "playbooks").mkdir(parents=True, exist_ok=True)
    (tmp_path / "logs").mkdir(parents=True, exist_ok=True)
    static_src = REPO_ROOT / "static"
    if static_src.exists() and not (tmp_path / "static").exists():
        os.symlink(static_src, tmp_path / "static", target_is_directory=True)

    import main
    from autopve import storage
    from autopve.tabs import Share, Tab, history

    # Reset in-memory storage and shared history state cleanly for every test.
    storage.answers.clear()
    storage.answers["Default"] = copy.deepcopy(DEFAULT_ANSWER)
    history.histories.clear()
    Tab._share = Share()
    history.Answer._share = Tab._share
    history.Playbook._share = Tab._share

    return {
        "tmp_path": tmp_path,
        "main": main,
        "storage": storage,
        "history": history,
    }


@pytest.fixture
def nicegui_client(isolated_env):
    """Provide a fresh NiceGUI Client; enter `with nicegui_client:` inside tests."""
    return Client(page=ui.page("/"), request=None)
