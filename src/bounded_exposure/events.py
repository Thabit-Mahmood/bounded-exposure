"""An append-only record of what a gateway did, for audit.

A gateway given a recorder reports every proposal with its decision and price,
every plan, every certificate or rejection with its delay, every rollback,
every fallback, every confirmation point and every confirmation point taken
back, each with its time where it has one.
"""

from __future__ import annotations

import json
from pathlib import Path


class EventLog:
    """Writes each event of one run as a JSON object on its own line.

    ``context`` is added to every event, for example the guard and the seed of
    the run. The file is started afresh, so a run that is repeated leaves one
    log and not two.
    """

    def __init__(self, path: Path | str, **context) -> None:
        self.path = Path(path)
        self.context = context
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = self.path.open("w", buffering=1)

    def __call__(self, event: dict) -> None:
        self._handle.write(json.dumps({**self.context, **event}) + "\n")

    def close(self) -> None:
        self._handle.close()
