from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel


class JsonlLogger:
    def __init__(self, path: Path) -> None:
        self.path = path

    def write(self, payload: BaseModel | dict) -> str:
        log_id = uuid4().hex[:12]
        if isinstance(payload, BaseModel):
            data = payload.model_dump(mode="json")
        else:
            data = payload
        data = {"id": log_id, "timestamp": datetime.now(timezone.utc).isoformat(), **data}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(data, ensure_ascii=False) + "\n")
        return log_id

    def tail(self, limit: int = 50) -> list[dict]:
        if not self.path.exists():
            return []
        selected_limit = max(1, min(limit, 200))
        lines = self.path.read_text(encoding="utf-8").splitlines()
        result: list[dict] = []
        for line in lines[-selected_limit:]:
            if not line.strip():
                continue
            try:
                result.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return result
