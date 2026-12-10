"""Single-line JSON event logging, shared by every module that logs.

uvicorn configures only its own loggers, so without a handler here every event below
WARNING would be dropped silently.
"""

import json
import logging
from typing import Any

logger = logging.getLogger("paygate")
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)


def event(name: str, level: int = logging.INFO, **fields: Any) -> None:
    logger.log(level, json.dumps({"event": name, **fields}, sort_keys=True))


def action_event(name: str, action_id: str, state: str, **fields: Any) -> None:
    event(name, action_id=action_id, state=state, **fields)
