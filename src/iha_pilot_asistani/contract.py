from __future__ import annotations

import math
import os
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from .defaults import DEFAULT_HOME_X, DEFAULT_HOME_Y, DEFAULT_MAX_DISTANCE_FROM_HOME_M


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONTRACT_PATH = PROJECT_ROOT / "configs" / "safety_contract.yaml"
PROFILE_DIR = PROJECT_ROOT / "configs" / "contracts"
PROFILE_PATHS = {
    "strict_demo": DEFAULT_CONTRACT_PATH,
    "relaxed_demo": PROFILE_DIR / "relaxed_demo.yaml",
    "competition_demo": PROFILE_DIR / "competition_demo.yaml",
}


class ContractLimits(BaseModel):
    max_altitude_m: float = 30.0
    max_distance_from_home_m: float = DEFAULT_MAX_DISTANCE_FROM_HOME_M


class BatteryPolicy(BaseModel):
    min_takeoff_battery: float = 25.0
    rtl_threshold: float = 30.0
    critical_land: float = 15.0


class ConfirmationPolicy(BaseModel):
    required_actions: list[str] = Field(default_factory=list)
    ttl_seconds: int = 600


class Geofence(BaseModel):
    type: str = "circle"
    center: tuple[float, float] = (DEFAULT_HOME_X, DEFAULT_HOME_Y)
    radius: float = DEFAULT_MAX_DISTANCE_FROM_HOME_M


class NoFlyZone(BaseModel):
    name: str
    type: str
    center: tuple[float, float] | None = None
    radius: float | None = None
    min_x: float | None = None
    max_x: float | None = None
    min_y: float | None = None
    max_y: float | None = None

    def contains(self, x: float, y: float) -> bool:
        if self.type == "circle" and self.center is not None and self.radius is not None:
            return math.hypot(x - self.center[0], y - self.center[1]) <= self.radius
        if self.type == "rectangle":
            return (
                self.min_x is not None
                and self.max_x is not None
                and self.min_y is not None
                and self.max_y is not None
                and self.min_x <= x <= self.max_x
                and self.min_y <= y <= self.max_y
            )
        return False


class SafetyContract(BaseModel):
    contract_id: str = "iha-safety-contract"
    profile: str = "strict_demo"
    version: str = "1.0.0"
    description: str = "Sıkı eğitim sahası güvenlik sözleşmesi."
    updated_at: str | date = "2026-06-23"
    limits: ContractLimits = Field(default_factory=ContractLimits)
    battery: BatteryPolicy = Field(default_factory=BatteryPolicy)
    confirmation: ConfirmationPolicy = Field(default_factory=ConfirmationPolicy)
    geofence: Geofence = Field(default_factory=Geofence)
    no_fly_zones: list[NoFlyZone] = Field(default_factory=list)

    def is_confirmation_required(self, action: str) -> bool:
        return action in self.confirmation.required_actions

    def distance_from_home(self, x: float, y: float) -> float:
        center_x, center_y = self.geofence.center
        return math.hypot(x - center_x, y - center_y)

    def no_fly_zone_for(self, x: float, y: float) -> NoFlyZone | None:
        for zone in self.no_fly_zones:
            if zone.contains(x, y):
                return zone
        return None


def load_contract(path: str | Path | None = None, profile: str | None = None) -> SafetyContract:
    default_path = Path.cwd() / "configs" / "safety_contract.yaml"
    selected = Path(
        path
        or os.getenv("IHA_SAFETY_CONTRACT")
        or _profile_path(profile or os.getenv("IHA_SAFETY_PROFILE") or "strict_demo", default_path)
    )
    if not selected.exists():
        return SafetyContract()
    with selected.open("r", encoding="utf-8") as handle:
        payload = yaml.safe_load(handle) or {}
    return SafetyContract.model_validate(payload)


def available_contract_profiles() -> list[dict[str, Any]]:
    profiles: list[dict[str, Any]] = []
    for profile, path in PROFILE_PATHS.items():
        contract = load_contract(path=path) if path.exists() else SafetyContract(profile=profile)
        profiles.append(
            {
                "profile": contract.profile,
                "contract_id": contract.contract_id,
                "version": contract.version,
                "description": contract.description,
                "path": str(path),
                "available": path.exists(),
            }
        )
    return profiles


def diff_contract_profiles(from_profile: str, to_profile: str) -> dict[str, Any]:
    source = load_contract(profile=from_profile)
    target = load_contract(profile=to_profile)
    return {
        "from_profile": source.profile,
        "to_profile": target.profile,
        "from_version": source.version,
        "to_version": target.version,
        "changes": diff_contracts(source, target),
    }


def diff_contracts(source: SafetyContract, target: SafetyContract) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    _collect_diff(source.model_dump(mode="json"), target.model_dump(mode="json"), "", changes)
    return changes


def _profile_path(profile: str, default_path: Path) -> Path:
    if profile == "strict_demo" and default_path.exists():
        return default_path
    return PROFILE_PATHS.get(profile, DEFAULT_CONTRACT_PATH)


def _collect_diff(source: Any, target: Any, prefix: str, changes: list[dict[str, Any]]) -> None:
    if isinstance(source, dict) and isinstance(target, dict):
        for key in sorted(set(source) | set(target)):
            path = f"{prefix}.{key}" if prefix else key
            _collect_diff(source.get(key), target.get(key), path, changes)
        return
    if isinstance(source, list) or isinstance(target, list):
        if source != target:
            changes.append({"path": prefix, "from": source, "to": target})
        return
    if source != target:
        changes.append({"path": prefix, "from": source, "to": target})
