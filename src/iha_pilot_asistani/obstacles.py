from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .config import AppConfig
from .contract import SafetyContract
from .models import Action, ObstacleEvidence, SafeAlternative


DEFAULT_OBSTACLE_CLEARANCE_M = 5.0
_RUNTIME_OBSTACLE_CACHE: dict[str, list["ObstacleVolume"]] = {}


@dataclass(frozen=True)
class ObstacleVolume:
    id: str
    label: str
    address: str | None
    category: str
    x: float
    y: float
    height_m: float
    clearance_m: float
    footprint: list[tuple[float, float]]


@dataclass(frozen=True)
class ObstacleAnalysis:
    allowed: bool
    reason: str
    evidence: list[ObstacleEvidence]
    safe_alternative: SafeAlternative | None = None


class ObstacleAnalyzer:
    def __init__(self, config: AppConfig, contract: SafetyContract) -> None:
        self.config = config
        self.contract = contract

    def analyze_route(
        self,
        start_x: float,
        start_y: float,
        end_x: float,
        end_y: float,
        altitude: float,
        *,
        allow_roof_target: bool = False,
    ) -> ObstacleAnalysis:
        volumes = _load_runtime_obstacles(self.contract, self.config)
        roof_target_evidence: list[ObstacleEvidence] = []
        target_hits = [volume for volume in volumes if _point_in_polygon(end_x, end_y, volume.footprint)]
        if target_hits:
            volume = _highest_volume(target_hits)
            required_altitude = volume.height_m + volume.clearance_m
            if allow_roof_target and altitude + 1e-6 >= required_altitude:
                roof_target_evidence.append(
                    _evidence(
                        "obstacle.roof_target",
                        volume,
                        altitude,
                        [round(end_x, 2), round(end_y, 2)],
                        (
                            f"Koordinat {volume.label} footprint'i içinde; görev bina içine değil "
                            f"{required_altitude:.1f} m güvenli üst seviye/standoff hedefine yorumlandı."
                        ),
                    )
                )
                volumes = [item for item in volumes if item.id != volume.id]
            elif allow_roof_target:
                evidence = _evidence(
                    "obstacle.roof_clearance",
                    volume,
                    altitude,
                    [round(end_x, 2), round(end_y, 2)],
                    f"Bu bina üstü hedef için en az {required_altitude:.1f} m irtifa gerekir.",
                )
                return ObstacleAnalysis(
                    allowed=False,
                    reason=(
                        f"Hedef {volume.label} çatı/standoff ankrajında; istenen irtifa {altitude:.1f} m, "
                        f"gereken minimum irtifa {required_altitude:.1f} m."
                    ),
                    evidence=[evidence],
                    safe_alternative=SafeAlternative(
                        action=Action.GO_TO,
                        message=f"Aynı hedefi {required_altitude:.1f} m irtifayla uygula.",
                        parameters={"x": end_x, "y": end_y, "altitude": round(required_altitude, 1)},
                    ),
                )
            else:
                evidence = _evidence(
                    "obstacle.target_inside_building",
                    volume,
                    altitude,
                    [round(end_x, 2), round(end_y, 2)],
                    "Hedef bina footprint'i içinde; hedefi bina dışındaki açık bir noktaya taşı.",
                )
                return ObstacleAnalysis(
                    allowed=False,
                    reason=(
                        f"Hedef {volume.label} bina hacminin içinde. Araç mevcut konumda HOLD modunda bekler; "
                        "bina içine hedef atanmaz. Çatı/üst hedef için 'üstüne git' gibi açık standoff komutu ver."
                    ),
                    evidence=[evidence],
                    safe_alternative=SafeAlternative(
                        action=Action.GO_TO,
                        message="Hedefi bina footprint'i dışındaki açık bir noktaya taşı veya çatı/standoff hedefi belirt.",
                        parameters={"x": end_x, "y": end_y, "altitude": altitude},
                    ),
                )

        blocked: list[ObstacleEvidence] = []
        for volume in volumes:
            collision_point = _segment_polygon_collision_point(start_x, start_y, end_x, end_y, volume.footprint)
            if collision_point is None:
                continue
            required_altitude = volume.height_m + volume.clearance_m
            if altitude + 1e-6 >= required_altitude:
                continue
            blocked.append(
                _evidence(
                    "obstacle.route_intersection",
                    volume,
                    altitude,
                    [round(collision_point[0], 2), round(collision_point[1], 2)],
                    f"Bu bina üzerinden geçiş için en az {required_altitude:.1f} m irtifa gerekir.",
                )
            )

        if not blocked:
            if roof_target_evidence:
                roof = roof_target_evidence[0]
                return ObstacleAnalysis(
                    allowed=True,
                    reason=(
                        f"Hedef koordinat {roof.label} bina üst seviyesi olarak yorumlandı; "
                        f"{roof.required_altitude_m:.1f} m güvenli açıklık sağlandı."
                    ),
                    evidence=roof_target_evidence,
                )
            return ObstacleAnalysis(
                allowed=True,
                reason="Düz rota bina hacimleri için yeterli açıklığa sahip.",
                evidence=[],
            )

        primary = max(blocked, key=lambda item: item.required_altitude_m)
        if primary.required_altitude_m <= self.contract.limits.max_altitude_m:
            alternative = SafeAlternative(
                action=Action.GO_TO,
                message=(
                    f"Aynı hedefi {primary.required_altitude_m:.1f} m veya daha yüksek irtifayla yeniden dene; "
                    f"sözleşme limiti {self.contract.limits.max_altitude_m:.1f} m."
                ),
                parameters={"x": end_x, "y": end_y, "altitude": round(primary.required_altitude_m, 1)},
            )
        else:
            alternative = SafeAlternative(
                action=Action.GO_TO,
                message=(
                    "Gereken güvenli irtifa sözleşme limitini aşıyor; hedefi bina dışına veya yakındaki açık noktaya taşı."
                ),
                parameters={"x": end_x, "y": end_y, "altitude": altitude},
            )
        return ObstacleAnalysis(
            allowed=False,
            reason=(
                f"Düz rota {primary.label} bina hacmiyle kesişiyor. İstenen irtifa {altitude:.1f} m, "
                f"gereken minimum irtifa {primary.required_altitude_m:.1f} m. Araç mevcut konumda HOLD modunda bekler."
            ),
            evidence=blocked,
            safe_alternative=alternative,
        )


def _load_runtime_obstacles(contract: SafetyContract, config: AppConfig) -> list[ObstacleVolume]:
    key = _obstacle_cache_key(contract, config)
    cached = _RUNTIME_OBSTACLE_CACHE.get(key)
    if cached is not None:
        return cached

    from .web import _world_model

    world = _world_model(contract, config)
    layers = world.get("research_layers") or {}
    volumes: list[ObstacleVolume] = []
    for building in layers.get("buildings") or []:
        volume = _building_to_volume(building)
        if volume is not None:
            volumes.append(volume)
    _RUNTIME_OBSTACLE_CACHE[key] = volumes
    return volumes


def _obstacle_cache_key(contract: SafetyContract, config: AppConfig) -> str:
    contract_payload = contract.model_dump_json()
    path = str(config.safety_contract_path) if config.safety_contract_path else ""
    return "|".join(
        [
            contract_payload,
            config.safety_profile,
            path,
            config.world_mode,
            config.world_profile,
        ]
    )


def _building_to_volume(building: dict[str, Any]) -> ObstacleVolume | None:
    footprint = building.get("footprint")
    if footprint:
        points = [(float(point[0]), float(point[1])) for point in footprint]
    elif all(key in building for key in ["x", "y", "width", "depth"]):
        points = _rotated_rectangle(
            float(building["x"]),
            float(building["y"]),
            float(building["width"]),
            float(building["depth"]),
            float(building.get("rotation_deg", 0.0)),
        )
    else:
        return None
    if len(points) < 3:
        return None
    height = float(building.get("height_m", building.get("height", 0.0)) or 0.0)
    clearance = float(building.get("clearance_m", DEFAULT_OBSTACLE_CLEARANCE_M) or DEFAULT_OBSTACLE_CLEARANCE_M)
    return ObstacleVolume(
        id=str(building.get("id", "building")),
        label=str(building.get("display_label") or building.get("name") or building.get("label") or building.get("id", "Bina")),
        address=str(building.get("address") or "") or None,
        category=str(building.get("category", "")),
        x=float(building.get("x", sum(point[0] for point in points) / len(points))),
        y=float(building.get("y", sum(point[1] for point in points) / len(points))),
        height_m=height,
        clearance_m=clearance,
        footprint=points,
    )


def _evidence(
    rule: str,
    volume: ObstacleVolume,
    altitude: float,
    collision_point: list[float],
    recommendation: str,
) -> ObstacleEvidence:
    return ObstacleEvidence(
        rule=rule,
        obstacle_id=volume.id,
        label=volume.label,
        address=volume.address,
        category=volume.category,
        x=round(volume.x, 2),
        y=round(volume.y, 2),
        height_m=round(volume.height_m, 2),
        clearance_m=round(volume.clearance_m, 2),
        requested_altitude_m=round(altitude, 2),
        required_altitude_m=round(volume.height_m + volume.clearance_m, 2),
        first_collision_point=collision_point,
        recommendation=recommendation,
    )


def _highest_volume(volumes: list[ObstacleVolume]) -> ObstacleVolume:
    return max(volumes, key=lambda item: item.height_m + item.clearance_m)


def _rotated_rectangle(
    center_x: float,
    center_y: float,
    width: float,
    depth: float,
    rotation_deg: float,
) -> list[tuple[float, float]]:
    angle = math.radians(rotation_deg)
    cos_a = math.cos(angle)
    sin_a = math.sin(angle)
    half_w = width / 2
    half_d = depth / 2
    points: list[tuple[float, float]] = []
    for dx, dy in [(-half_w, -half_d), (half_w, -half_d), (half_w, half_d), (-half_w, half_d)]:
        points.append((center_x + dx * cos_a - dy * sin_a, center_y + dx * sin_a + dy * cos_a))
    return points


def _segment_polygon_collision_point(
    start_x: float,
    start_y: float,
    end_x: float,
    end_y: float,
    polygon: list[tuple[float, float]],
) -> tuple[float, float] | None:
    if _point_in_polygon(start_x, start_y, polygon):
        return (start_x, start_y)
    if _point_in_polygon(end_x, end_y, polygon):
        return (end_x, end_y)
    best: tuple[float, float, float] | None = None
    for index, point in enumerate(polygon):
        next_point = polygon[(index + 1) % len(polygon)]
        hit = _segment_intersection((start_x, start_y), (end_x, end_y), point, next_point)
        if hit is None:
            continue
        hit_x, hit_y, t = hit
        if best is None or t < best[2]:
            best = (hit_x, hit_y, t)
    if best is None:
        return None
    return (best[0], best[1])


def _segment_intersection(
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    p4: tuple[float, float],
) -> tuple[float, float, float] | None:
    x1, y1 = p1
    x2, y2 = p2
    x3, y3 = p3
    x4, y4 = p4
    denominator = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(denominator) < 1e-9:
        return None
    t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / denominator
    u = -((x1 - x2) * (y1 - y3) - (y1 - y2) * (x1 - x3)) / denominator
    if 0 <= t <= 1 and 0 <= u <= 1:
        return (x1 + t * (x2 - x1), y1 + t * (y2 - y1), t)
    return None


def _point_in_polygon(x: float, y: float, polygon: list[tuple[float, float]]) -> bool:
    inside = False
    j = len(polygon) - 1
    for i, point in enumerate(polygon):
        xi, yi = point
        xj, yj = polygon[j]
        intersects = (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-9) + xi
        if intersects:
            inside = not inside
        j = i
    return inside
