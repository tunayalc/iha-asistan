from __future__ import annotations

import math
from dataclasses import dataclass, field

from .contract import NoFlyZone, SafetyContract


@dataclass(frozen=True)
class RouteRepair:
    allowed: bool
    altitude: float
    waypoints: list[dict] = field(default_factory=list)
    reason: str = ""
    repaired_by: str | None = None
    blocked_rule: str | None = None
    blocked_zone: str | None = None
    first_violation: list[float] | None = None

    def safe_parameters(self, x: float, y: float) -> dict:
        return {
            "x": round(x, 2),
            "y": round(y, 2),
            "altitude": round(self.altitude, 2),
            "waypoints": self.waypoints,
            "route_repaired": bool(self.repaired_by),
            "repaired_by": self.repaired_by,
            "repair_reason": self.reason,
        }


def policy_has(route_policy: str | None, token: str) -> bool:
    return token in {item.strip() for item in (route_policy or "").split() if item.strip()}


def plan_restricted_detour(
    contract: SafetyContract,
    start_x: float,
    start_y: float,
    end_x: float,
    end_y: float,
    altitude: float,
) -> RouteRepair:
    direct = _route_violation(contract, start_x, start_y, end_x, end_y)
    if direct is None:
        return RouteRepair(True, altitude, reason="Düz rota zaten kısıtlı bölgeden geçmiyor.")
    zone, hit = direct
    if zone.type != "circle" or zone.center is None or zone.radius is None:
        return RouteRepair(
            False,
            altitude,
            reason="Kısıtlı bölge dikdörtgen/karma tipte; bu tur otomatik dolaşım üretilemedi.",
            blocked_rule="no_fly_zone.route_intersection",
            blocked_zone=zone.name,
            first_violation=[round(hit[0], 2), round(hit[1], 2)],
        )

    waypoint = _choose_circle_detour(contract, start_x, start_y, end_x, end_y, zone)
    if waypoint is None:
        return RouteRepair(
            False,
            altitude,
            reason=f"{zone.name} çevresinden güvenli waypoint üretilemedi.",
            blocked_rule="no_fly_zone.route_intersection",
            blocked_zone=zone.name,
            first_violation=[round(hit[0], 2), round(hit[1], 2)],
        )
    return RouteRepair(
        True,
        altitude,
        waypoints=[{"x": waypoint[0], "y": waypoint[1], "altitude": round(altitude, 2), "reason": f"{zone.name} çevre waypoint'i"}],
        reason=f"Rota {zone.name} çevresinden tek ara noktayla dolaştırıldı.",
        repaired_by="no_fly_zone.detour",
    )


def _choose_circle_detour(
    contract: SafetyContract,
    start_x: float,
    start_y: float,
    end_x: float,
    end_y: float,
    zone: NoFlyZone,
) -> tuple[float, float] | None:
    assert zone.center is not None and zone.radius is not None
    center_x, center_y = zone.center
    dx = end_x - start_x
    dy = end_y - start_y
    length = math.hypot(dx, dy) or 1.0
    nx = -dy / length
    ny = dx / length
    padding_values = [8.0, 14.0, 22.0, 32.0]
    candidates: list[tuple[float, float]] = []
    for padding in padding_values:
        radius = zone.radius + padding
        candidates.extend(
            [
                (center_x + nx * radius, center_y + ny * radius),
                (center_x - nx * radius, center_y - ny * radius),
                (center_x + radius, center_y),
                (center_x - radius, center_y),
                (center_x, center_y + radius),
                (center_x, center_y - radius),
            ]
        )
    valid: list[tuple[float, tuple[float, float]]] = []
    for candidate_x, candidate_y in candidates:
        if _outside_geofence(contract, candidate_x, candidate_y):
            continue
        if contract.no_fly_zone_for(candidate_x, candidate_y) is not None:
            continue
        if _route_violation(contract, start_x, start_y, candidate_x, candidate_y) is not None:
            continue
        if _route_violation(contract, candidate_x, candidate_y, end_x, end_y) is not None:
            continue
        distance = math.hypot(candidate_x - start_x, candidate_y - start_y) + math.hypot(end_x - candidate_x, end_y - candidate_y)
        valid.append((distance, (round(candidate_x, 2), round(candidate_y, 2))))
    if not valid:
        return None
    return min(valid, key=lambda item: item[0])[1]


def _route_violation(
    contract: SafetyContract,
    start_x: float,
    start_y: float,
    end_x: float,
    end_y: float,
) -> tuple[NoFlyZone, tuple[float, float]] | None:
    for sample_x, sample_y in _sample_route(start_x, start_y, end_x, end_y):
        if _outside_geofence(contract, sample_x, sample_y):
            return (
                NoFlyZone(name="Görev emniyet yarıçapı", type="circle", center=contract.geofence.center, radius=contract.geofence.radius),
                (sample_x, sample_y),
            )
        zone = contract.no_fly_zone_for(sample_x, sample_y)
        if zone is not None:
            return (zone, (sample_x, sample_y))
    return None


def _outside_geofence(contract: SafetyContract, x: float, y: float) -> bool:
    geofence = contract.geofence
    if geofence.type != "circle":
        return False
    center_x, center_y = geofence.center
    return math.hypot(x - center_x, y - center_y) > geofence.radius


def _sample_route(start_x: float, start_y: float, end_x: float, end_y: float) -> list[tuple[float, float]]:
    distance = math.hypot(end_x - start_x, end_y - start_y)
    steps = max(1, math.ceil(distance))
    return [
        (
            start_x + (end_x - start_x) * index / steps,
            start_y + (end_y - start_y) * index / steps,
        )
        for index in range(steps + 1)
    ]
