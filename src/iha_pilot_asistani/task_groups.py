from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .models import FormationType, TaskGroup


class TaskGroupStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def list(self) -> list[TaskGroup]:
        if not self.path.exists():
            return []
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return []
        groups = [TaskGroup.model_validate(item) for item in payload if isinstance(item, dict)]
        return [self._normalized(group) for group in groups if group.member_ids]

    def get(self, group_id: str) -> TaskGroup | None:
        return next((group for group in self.list() if group.id == group_id), None)

    def upsert(
        self,
        *,
        name: str,
        member_ids: list[str],
        leader_id: str | None = None,
        group_id: str | None = None,
        child_group_ids: list[str] | None = None,
        parent_group_id: str | None = None,
        coordinator_id: str | None = None,
        formation: str | None = None,
        spacing_m: float | None = None,
    ) -> TaskGroup:
        groups = self.list()
        now = datetime.now(timezone.utc).isoformat()
        normalized_ids = _normalize_member_ids(member_ids)
        selected_leader = leader_id if leader_id in normalized_ids else (normalized_ids[0] if normalized_ids else None)
        selected_coordinator = coordinator_id if coordinator_id in normalized_ids else selected_leader
        clean_name = _sanitize_name(name) or f"Görev Grubu {len(groups) + 1}"
        clean_child_group_ids = _normalize_group_ids(child_group_ids or [])
        clean_parent_group_id = _sanitize_group_id(parent_group_id)
        clean_formation = _normalize_formation(formation)
        existing_index = next((index for index, item in enumerate(groups) if item.id == group_id), None)
        if existing_index is None:
            group = TaskGroup(
                id=group_id or f"grp-{uuid4().hex[:10]}",
                name=clean_name,
                member_ids=normalized_ids,
                leader_id=selected_leader,
                child_group_ids=clean_child_group_ids,
                parent_group_id=clean_parent_group_id,
                coordinator_id=selected_coordinator,
                formation=clean_formation,
                spacing_m=spacing_m,
                created_at=now,
                updated_at=now,
            )
            groups.append(group)
        else:
            current = groups[existing_index]
            group = current.model_copy(
                update={
                    "name": clean_name,
                    "member_ids": normalized_ids,
                    "leader_id": selected_leader,
                    "child_group_ids": clean_child_group_ids,
                    "parent_group_id": clean_parent_group_id,
                    "coordinator_id": selected_coordinator,
                    "formation": clean_formation if formation is not None else current.formation,
                    "spacing_m": spacing_m if spacing_m is not None else current.spacing_m,
                    "updated_at": now,
                }
            )
            groups[existing_index] = group
        self.save(groups)
        return group

    def delete(self, group_id: str) -> bool:
        groups = self.list()
        kept = [group for group in groups if group.id != group_id]
        if len(kept) == len(groups):
            return False
        self.save(kept)
        return True

    def save(self, groups: list[TaskGroup]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = [self._normalized(group).model_dump(mode="json") for group in groups if group.member_ids]
        _atomic_write_text(self.path, json.dumps(payload, ensure_ascii=False, indent=2))

    def _normalized(self, group: TaskGroup) -> TaskGroup:
        member_ids = _normalize_member_ids(group.member_ids)
        # A protected team with no operational successor deliberately has no
        # leader/coordinator. Do not silently reassign the faulted first member
        # while normalizing the persisted state.
        leader_id = group.leader_id if group.leader_id in member_ids else None
        coordinator_id = group.coordinator_id if group.coordinator_id in member_ids else leader_id
        return group.model_copy(
            update={
                "name": _sanitize_name(group.name) or "Görev Grubu",
                "member_ids": member_ids,
                "leader_id": leader_id,
                "child_group_ids": _normalize_group_ids(group.child_group_ids),
                "parent_group_id": _sanitize_group_id(group.parent_group_id),
                "coordinator_id": coordinator_id,
                "formation": group.formation,
                "spacing_m": group.spacing_m,
            }
        )


def group_context_hash(group: TaskGroup | None) -> str | None:
    if group is None:
        return None
    payload = {
        "id": group.id,
        "name": group.name,
        "member_ids": group.member_ids,
        "leader_id": group.leader_id,
        "child_group_ids": group.child_group_ids,
        "parent_group_id": group.parent_group_id,
        "coordinator_id": group.coordinator_id,
        "formation": str(group.formation.value if group.formation else ""),
        "spacing_m": group.spacing_m,
        "updated_at": group.updated_at,
    }
    import hashlib

    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def _normalize_member_ids(values: list[str]) -> list[str]:
    normalized: list[str] = []
    for value in values:
        match = re.search(r"(\d{1,2})", str(value))
        if not match:
            continue
        member_id = f"IHA-{int(match.group(1)):02d}"
        if member_id not in normalized:
            normalized.append(member_id)
    return normalized


def _sanitize_name(value: str) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = re.sub(r"[<>`{}$]", "", text)
    return text[:32]


def _normalize_group_ids(values: list[str]) -> list[str]:
    normalized: list[str] = []
    for value in values:
        group_id = _sanitize_group_id(value)
        if group_id and group_id not in normalized:
            normalized.append(group_id)
    return normalized


def _normalize_formation(value: str | FormationType | None) -> FormationType | None:
    if value is None or value == "":
        return None
    if isinstance(value, FormationType):
        return value
    try:
        return FormationType(str(value))
    except ValueError:
        return None


def _sanitize_group_id(value: str | None) -> str | None:
    text = re.sub(r"\s+", "", str(value or "")).strip()
    text = re.sub(r"[^a-zA-Z0-9_-]", "", text)
    return text[:48] or None


def _atomic_write_text(path: Path, content: str) -> None:
    # A fixed ``.tmp`` name races when two application processes share a
    # state directory. Keep the final replacement atomic while giving every
    # writer an independent staging file.
    tmp_path = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        tmp_path.write_text(content, encoding="utf-8")
        tmp_path.replace(path)
    finally:
        tmp_path.unlink(missing_ok=True)
