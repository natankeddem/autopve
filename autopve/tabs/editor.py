from typing import Any, Dict, Optional
from nicegui import ui
from nicegui.events import ValueChangeEventArguments
from autopve import storage
import logging

logger = logging.getLogger(__name__)


class Editor:
    def __init__(self, playbook: str, file: str) -> None:
        self.playbook = playbook
        self.file = file
        self._build()

    def _build(self):
        async def handle_change(e: ValueChangeEventArguments) -> None:
            if isinstance(e.value, str):
                storage.set_playbook(self.playbook, self.file, e.value)

        data = storage.get_playbook(self.playbook, self.file) or ""
        self.codemirror = ui.codemirror(data, language="YAML" if self.file.endswith(".yaml") else "TOML", theme="vscodeDark", on_change=handle_change).classes("w-full h-full")
