from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, Field

from .models import CommandIntent


class PendingConfirmation(BaseModel):
    id: str
    raw_command: str
    intent: CommandIntent
    created_at: str
    expires_at: str
    context: dict[str, str] = Field(default_factory=dict)

    def is_expired(self) -> bool:
        return datetime.now(timezone.utc) >= datetime.fromisoformat(self.expires_at)


class ConfirmationStore:
    def __init__(self, path: Path, ttl_seconds: int = 600) -> None:
        self.path = path
        self.ttl_seconds = ttl_seconds

    def create(self, raw_command: str, intent: CommandIntent, context: dict[str, str] | None = None) -> PendingConfirmation:
        now = datetime.now(timezone.utc)
        pending = PendingConfirmation(
            id=uuid4().hex[:10],
            raw_command=raw_command,
            intent=intent,
            created_at=now.isoformat(),
            expires_at=(now + timedelta(seconds=self.ttl_seconds)).isoformat(),
            context=context or {},
        )
        items = self._load()
        items[pending.id] = pending
        self._save(items)
        return pending

    def get(self, confirmation_id: str) -> PendingConfirmation | None:
        items = self._load()
        pending = items.get(confirmation_id)
        if pending is None:
            return None
        if pending.is_expired():
            del items[confirmation_id]
            self._save(items)
            return None
        return pending

    def list(self) -> list[PendingConfirmation]:
        return sorted(self._load().values(), key=lambda item: item.created_at, reverse=True)

    def delete(self, confirmation_id: str) -> bool:
        items = self._load()
        existed = confirmation_id in items
        if existed:
            del items[confirmation_id]
            self._save(items)
        return existed

    def clear(self) -> None:
        self._save({})

    def _load(self) -> dict[str, PendingConfirmation]:
        if not self.path.exists():
            return {}
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        items = {
            key: PendingConfirmation.model_validate(value)
            for key, value in raw.items()
        }
        live_items = {key: item for key, item in items.items() if not item.is_expired()}
        if len(live_items) != len(items):
            self._save(live_items)
        return live_items

    def _save(self, items: dict[str, PendingConfirmation]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {key: item.model_dump(mode="json") for key, item in items.items()}
        _atomic_write_text(self.path, json.dumps(payload, ensure_ascii=False, indent=2))


def _atomic_write_text(path: Path, content: str) -> None:
    temp_path = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temp_path.write_text(content, encoding="utf-8")
        temp_path.replace(path)
    finally:
        if temp_path.exists():
            temp_path.unlink()
