from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from .defaults import DEFAULT_HOME_X, DEFAULT_HOME_Y
from .models import Telemetry


class StateStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> Telemetry:
        if not self.path.exists():
            return Telemetry()
        data = json.loads(self.path.read_text(encoding="utf-8"))
        telemetry = Telemetry.model_validate(data)
        if _is_legacy_center_spawn(telemetry):
            telemetry = Telemetry()
            self.save(telemetry)
        return telemetry

    def save(self, telemetry: Telemetry) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(self.path, json.dumps(telemetry.model_dump(mode="json"), ensure_ascii=False, indent=2))

    def reset(self) -> Telemetry:
        telemetry = Telemetry()
        self.save(telemetry)
        return telemetry


def _atomic_write_text(path: Path, content: str) -> None:
    temp_path = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temp_path.write_text(content, encoding="utf-8")
        temp_path.replace(path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def _is_legacy_center_spawn(telemetry: Telemetry) -> bool:
    return (
        abs(telemetry.home_x) < 0.01
        and abs(telemetry.home_y) < 0.01
        and abs(telemetry.x) < 0.01
        and abs(telemetry.y) < 0.01
        and abs(telemetry.altitude) < 0.01
        and not telemetry.in_air
        and telemetry.target_x is None
        and telemetry.target_y is None
        and (abs(DEFAULT_HOME_X) > 0.01 or abs(DEFAULT_HOME_Y) > 0.01)
    )
