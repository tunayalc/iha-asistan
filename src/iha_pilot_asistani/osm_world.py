from __future__ import annotations

import json
import math
import time
from collections import Counter
from pathlib import Path
from typing import Any
from urllib import parse, request


OSM_ATTRIBUTION = "Map data from OpenStreetMap contributors, ODbL"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
DEFAULT_PROFILE = "golbasi_mogan"
WORLD_SCHEMA_VERSION = "1.0"

WORLD_PROFILES: dict[str, dict[str, Any]] = {
    DEFAULT_PROFILE: {
        "label": "Ankara Gölbaşı / Mogan OSM Snapshot",
        "bbox": {
            "south": 39.765,
            "west": 32.765,
            "north": 39.825,
            "east": 32.845,
        },
        "visual_radius_m": 320,
        "max_buildings": 2600,
        "max_road_segments": 1000,
        "max_terrain_zones": 180,
        "max_landmarks": 180,
        "visual_clearance_m": 3.0,
    }
}


def world_paths(data_dir: Path, profile: str = DEFAULT_PROFILE) -> tuple[Path, Path]:
    directory = data_dir / "world"
    return directory / f"{profile}_raw.json", directory / f"{profile}_world.json"


def import_osm_world(
    data_dir: Path,
    profile: str = DEFAULT_PROFILE,
    refresh: bool = False,
    input_file: Path | None = None,
) -> dict[str, Any]:
    raw_path, world_path = world_paths(data_dir, profile)
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    config = profile_config(profile)

    if input_file:
        raw_payload = json.loads(input_file.read_text(encoding="utf-8"))
        raw_path.write_text(json.dumps(raw_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    elif refresh or not raw_path.exists():
        raw_payload = fetch_overpass_payload(config)
        raw_path.write_text(json.dumps(raw_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        raw_payload = json.loads(raw_path.read_text(encoding="utf-8"))

    world_payload = normalize_osm_world(raw_payload, profile=profile, config=config)
    world_path.write_text(json.dumps(world_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "profile": profile,
        "raw_path": str(raw_path),
        "world_path": str(world_path),
        "source": world_payload["source"],
        "building_count": world_payload["research_layers"]["building_summary"]["count"],
        "road_count": len(world_payload["research_layers"]["road_segments"]),
        "landmark_count": len(world_payload["research_layers"]["landmarks"]),
        "terrain_count": len(world_payload["research_layers"]["terrain_zones"]),
    }


def load_cached_osm_world(data_dir: Path, profile: str = DEFAULT_PROFILE) -> dict[str, Any] | None:
    _, world_path = world_paths(data_dir, profile)
    if not world_path.exists():
        return None
    return json.loads(world_path.read_text(encoding="utf-8"))


def profile_config(profile: str) -> dict[str, Any]:
    if profile not in WORLD_PROFILES:
        known = ", ".join(sorted(WORLD_PROFILES))
        raise ValueError(f"Bilinmeyen dünya profili: {profile}. Bilinen profiller: {known}")
    return WORLD_PROFILES[profile]


def fetch_overpass_payload(config: dict[str, Any]) -> dict[str, Any]:
    bbox = config["bbox"]
    bbox_text = f'{bbox["south"]},{bbox["west"]},{bbox["north"]},{bbox["east"]}'
    query = f"""
[out:json][timeout:90];
(
  way[building]({bbox_text});
  relation[building]({bbox_text});
  way[highway]({bbox_text});
  way[landuse]({bbox_text});
  relation[landuse]({bbox_text});
  way[natural]({bbox_text});
  relation[natural]({bbox_text});
  way[leisure]({bbox_text});
  relation[leisure]({bbox_text});
  node[amenity]({bbox_text});
  way[amenity]({bbox_text});
  relation[amenity]({bbox_text});
  node[shop]({bbox_text});
  way[shop]({bbox_text});
  relation[shop]({bbox_text});
);
out tags center geom qt;
"""
    encoded = parse.urlencode({"data": query}).encode()
    req = request.Request(
        OVERPASS_URL,
        data=encoded,
        headers={"User-Agent": "iha-pilot-asistani-osm-import/0.1"},
    )
    with request.urlopen(req, timeout=120) as response:
        return json.loads(response.read().decode("utf-8"))


def normalize_osm_world(raw_payload: dict[str, Any], profile: str = DEFAULT_PROFILE, config: dict[str, Any] | None = None) -> dict[str, Any]:
    selected_config = config or profile_config(profile)
    elements = raw_payload.get("elements", [])
    transform = _coordinate_transform(selected_config)
    raw_counts = _raw_feature_counts(elements)

    buildings, removed_building_candidates = _normalize_buildings(elements, transform, selected_config)
    roads = _normalize_roads(elements, transform, selected_config)
    terrain = _normalize_terrain(elements, transform, selected_config)
    landmarks = _normalize_landmarks(elements, transform, selected_config)
    districts = _districts_from_layers(buildings)
    visual_clearance = selected_config["visual_clearance_m"]
    spacing_summary = _building_spacing_summary(buildings, removed_building_candidates)

    osm_timestamp = raw_payload.get("osm3s", {}).get("timestamp_osm_base")
    generated_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return {
        "schema_version": WORLD_SCHEMA_VERSION,
        "id": "osm_golbasi_training_site",
        "name": selected_config["label"],
        "description": (
            "OpenStreetMap tabanlı Gölbaşı/Mogan şehir dokusu; İHA simülasyonu için "
            "metre tabanlı eğitim koordinatlarına normalize edilmiştir."
        ),
        "units": "meters",
        "bounds": {
            "min_x": -selected_config["visual_radius_m"],
            "max_x": selected_config["visual_radius_m"],
            "min_y": -selected_config["visual_radius_m"],
            "max_y": selected_config["visual_radius_m"],
            "max_altitude": 30,
        },
        "grid": {"spacing_m": 10, "major_spacing_m": 50},
        "home": {"x": 0, "y": 0, "altitude": 0, "label": "OSM kalkış noktası"},
        "source": {
            "kind": "osm_snapshot",
            "profile": profile,
            "label": selected_config["label"],
            "bbox": selected_config["bbox"],
            "osm_base_timestamp": osm_timestamp,
            "generated_at": generated_at,
            "attribution": OSM_ATTRIBUTION,
            "fallback": False,
            "raw_feature_counts": raw_counts,
            "visual_clearance_m": visual_clearance,
        },
        "terrain": {
            "type": "osm_snapshot",
            "label": "Gölbaşı/Mogan OSM eğitim zemini",
            "claim": "osm_derived_training_map",
        },
        "research_layers": {
            "mission_sectors": _osm_mission_sectors(),
            "mission_corridors": _corridors_from_roads(roads),
            "road_segments": roads,
            "districts": districts,
            "buildings": buildings,
            "building_summary": {
                "count": len(buildings),
                "district_count": len(districts),
                "housing_units": _housing_count(buildings),
                "block_pattern": "osm_golbasi_mogan_snapshot",
                "typical_gap_m": "OSM footprint + 3 m visual clearance",
                "minimum_clearance_rule_m": visual_clearance,
                "measured_min_clearance_m": spacing_summary["measured_min_clearance_m"],
                "removed_overlapping_candidates": spacing_summary["removed_overlapping_candidates"],
                "claim": "osm_snapshot_normalized",
                "detail": (
                    "Binalar OpenStreetMap building footprint/etiketlerinden türetilir; "
                    "yükseklikler OSM height/building:levels varsa oradan, yoksa kategori "
                    "heuristiğinden gelir."
                ),
            },
            "landmarks": landmarks,
            "landing_pads": _osm_landing_pads(landmarks),
            "charging_points": _osm_charging_points(landmarks),
            "obstacles": [],
            "terrain_zones": terrain,
            "communication_towers": _osm_towers(),
            "weather_cells": [
                {"id": "wind-mogan-shore", "label": "Mogan kıyı rüzgar bandı", "center": [70, -68], "radius": 22, "severity": "low", "vector": [1.1, 0.4]},
            ],
            "gps_degraded_zones": [
                {"id": "gps-campus-shadow", "label": "Kampüs yapı gölgesi", "center": [-42, 76], "radius": 16, "severity": "low"},
            ],
            "search_targets": [
                {"id": "target-osm-a", "label": "Kıyı gözlem noktası", "x": 54, "y": -84, "confidence": 0.74},
                {"id": "target-osm-b", "label": "Yerleşim inceleme noktası", "x": -66, "y": 42, "confidence": 0.69},
            ],
            "risk_segments": _risk_segments_from_roads(roads),
            "bounds_note": (
                "OSM Gölbaşı/Mogan verisi eğitim koordinatlarına ölçeklenmiştir; "
                "gerçek uçuş veya regülasyon iddiası taşımaz."
            ),
        },
    }


def build_runtime_osm_world(cached_world: dict[str, Any], fallback_world: dict[str, Any]) -> dict[str, Any]:
    world = {
        **fallback_world,
        "id": cached_world["id"],
        "name": cached_world["name"],
        "description": cached_world["description"],
        "bounds": {**fallback_world["bounds"], **cached_world["bounds"]},
        "grid": cached_world.get("grid", fallback_world["grid"]),
        "home": cached_world.get("home", fallback_world["home"]),
        "terrain": cached_world["terrain"],
        "research_layers": cached_world["research_layers"],
        "source": cached_world["source"],
    }
    world["source"]["fallback"] = False
    return world


def _coordinate_transform(config: dict[str, Any]) -> dict[str, float]:
    bbox = config["bbox"]
    center_lat = (bbox["south"] + bbox["north"]) / 2
    center_lon = (bbox["west"] + bbox["east"]) / 2
    lat_scale = 110_540.0
    lon_scale = 111_320.0 * math.cos(math.radians(center_lat))
    corners = [
        _latlon_to_meters(bbox["south"], bbox["west"], center_lat, center_lon, lat_scale, lon_scale),
        _latlon_to_meters(bbox["south"], bbox["east"], center_lat, center_lon, lat_scale, lon_scale),
        _latlon_to_meters(bbox["north"], bbox["west"], center_lat, center_lon, lat_scale, lon_scale),
        _latlon_to_meters(bbox["north"], bbox["east"], center_lat, center_lon, lat_scale, lon_scale),
    ]
    max_abs = max(max(abs(x), abs(y)) for x, y in corners) or 1
    visual_radius = config["visual_radius_m"]
    return {
        "center_lat": center_lat,
        "center_lon": center_lon,
        "lat_scale": lat_scale,
        "lon_scale": lon_scale,
        "scene_scale": visual_radius * 0.96 / max_abs,
    }


def _latlon_to_xy(point: dict[str, float], transform: dict[str, float]) -> tuple[float, float]:
    raw_x, raw_y = _latlon_to_meters(
        point["lat"],
        point["lon"],
        transform["center_lat"],
        transform["center_lon"],
        transform["lat_scale"],
        transform["lon_scale"],
    )
    return raw_x * transform["scene_scale"], raw_y * transform["scene_scale"]


def _latlon_to_meters(lat: float, lon: float, center_lat: float, center_lon: float, lat_scale: float, lon_scale: float) -> tuple[float, float]:
    return (lon - center_lon) * lon_scale, (lat - center_lat) * lat_scale


def _normalize_buildings(elements: list[dict[str, Any]], transform: dict[str, float], config: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    candidates: list[dict[str, Any]] = []
    for element in elements:
        tags = element.get("tags", {})
        geometry = element.get("geometry") or []
        if not tags.get("building") or len(geometry) < 3:
            continue
        points = [_round_point(_latlon_to_xy(point, transform)) for point in geometry]
        if _polygon_area(points) < 0.2:
            continue
        category = _building_category(tags)
        bbox = _oriented_bbox(points)
        if not bbox:
            continue
        width = max(bbox["width"], _min_visual_building_size(category))
        depth = max(bbox["depth"], _min_visual_building_size(category))
        height = _building_height(tags, category, str(element.get("id", "")))
        candidates.append(
            {
                "id": f"osm-bld-{element['type']}-{element['id']}",
                "osm_id": element["id"],
                "label": tags.get("name") or _building_label(category),
                "district": _building_district(category),
                "type": "building",
                "x": round(bbox["center"][0], 1),
                "y": round(bbox["center"][1], 1),
                "width": round(width, 1),
                "depth": round(depth, 1),
                "height": round(height, 1),
                "rotation_deg": round(bbox["rotation_deg"], 1),
                "roof": _roof_from_tags(tags, category),
                "category": category,
                "floors": max(1, round(height / 3.2)),
                "footprint": points[:16],
                "osm_tags": _selected_tags(tags, ["building", "amenity", "shop", "name", "building:levels", "height"]),
                "minimum_clearance_target_m": config["visual_clearance_m"],
            }
        )
    selected = sorted(candidates, key=_osm_building_sort_key)[: config["max_buildings"]]
    accepted = _enforce_building_clearance(selected, config["visual_clearance_m"])
    return accepted, len(candidates) - len(accepted)


def _normalize_roads(elements: list[dict[str, Any]], transform: dict[str, float], config: dict[str, Any]) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    for element in elements:
        tags = element.get("tags", {})
        geometry = element.get("geometry") or []
        road_class = tags.get("highway")
        if not road_class or len(geometry) < 2:
            continue
        points = [_round_point(_latlon_to_xy(point, transform)) for point in geometry]
        for index, (start, end) in enumerate(zip(points, points[1:]), start=1):
            length = math.hypot(end[0] - start[0], end[1] - start[1])
            if length < 1.2:
                continue
            segments.append(
                {
                    "id": f"osm-road-{element['id']}-{index:03d}",
                    "osm_id": element["id"],
                    "label": tags.get("name") or _road_label(road_class),
                    "from": [round(start[0], 1), round(start[1], 1)],
                    "to": [round(end[0], 1), round(end[1], 1)],
                    "width_m": _road_width(road_class),
                    "class": road_class,
                    "osm_tags": _selected_tags(tags, ["highway", "name", "surface", "lanes"]),
                }
            )
    return sorted(segments, key=_road_sort_key)[: config["max_road_segments"]]


def _normalize_terrain(elements: list[dict[str, Any]], transform: dict[str, float], config: dict[str, Any]) -> list[dict[str, Any]]:
    zones: list[dict[str, Any]] = []
    for element in elements:
        tags = element.get("tags", {})
        geometry = element.get("geometry") or []
        terrain_type = _terrain_type(tags)
        if not terrain_type or len(geometry) < 3:
            continue
        points = [_round_point(_latlon_to_xy(point, transform)) for point in geometry]
        area = abs(_polygon_area(points))
        if area < 3:
            continue
        center = _centroid(points)
        radius = max(4.0, math.sqrt(area / math.pi))
        zones.append(
            {
                "id": f"osm-terrain-{element['type']}-{element['id']}",
                "osm_id": element["id"],
                "label": tags.get("name") or _terrain_label(terrain_type),
                "type": terrain_type,
                "center": [round(center[0], 1), round(center[1], 1)],
                "radius": round(radius, 1),
                "points": points[:80],
                "area_m2_visual": round(area, 1),
                "osm_tags": _selected_tags(tags, ["natural", "landuse", "leisure", "name"]),
            }
        )
    return sorted(zones, key=lambda item: item["area_m2_visual"], reverse=True)[: config["max_terrain_zones"]]


def _normalize_landmarks(elements: list[dict[str, Any]], transform: dict[str, float], config: dict[str, Any]) -> list[dict[str, Any]]:
    landmarks: list[dict[str, Any]] = []
    for element in elements:
        tags = element.get("tags", {})
        landmark_type = _landmark_type(tags)
        if not landmark_type:
            continue
        point = _element_point(element)
        if not point:
            continue
        x, y = _round_point(_latlon_to_xy(point, transform))
        name = tags.get("name") or tags.get("name:tr") or _landmark_label(landmark_type)
        landmarks.append(
            {
                "id": f"osm-lm-{element['type']}-{element['id']}",
                "osm_id": element["id"],
                "label": name,
                "type": landmark_type,
                "x": round(x, 1),
                "y": round(y, 1),
                "note": "OpenStreetMap POI; hassas bölge/iş yeri referansı olarak gösterilir.",
                "osm_tags": _selected_tags(tags, ["amenity", "shop", "name", "operator", "building"]),
            }
        )
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for item in sorted(landmarks, key=_landmark_sort_key):
        key = (item["type"], item["label"])
        unique.setdefault(key, item)
    return list(unique.values())[: config["max_landmarks"]]


def _raw_feature_counts(elements: list[dict[str, Any]]) -> dict[str, Any]:
    keys = ["building", "highway", "landuse", "amenity", "shop", "natural", "leisure"]
    return {
        "total_elements": len(elements),
        **{
            key: dict(Counter(element.get("tags", {}).get(key) for element in elements if key in element.get("tags", {})).most_common(24))
            for key in keys
        },
    }


def _element_point(element: dict[str, Any]) -> dict[str, float] | None:
    if element.get("type") == "node" and "lat" in element and "lon" in element:
        return {"lat": element["lat"], "lon": element["lon"]}
    if element.get("center"):
        return element["center"]
    geometry = element.get("geometry") or []
    if geometry:
        return geometry[len(geometry) // 2]
    return None


def _round_point(point: tuple[float, float]) -> list[float]:
    return [round(point[0], 2), round(point[1], 2)]


def _polygon_area(points: list[list[float]]) -> float:
    if len(points) < 3:
        return 0.0
    area = 0.0
    for first, second in zip(points, points[1:] + points[:1]):
        area += first[0] * second[1] - second[0] * first[1]
    return area / 2


def _centroid(points: list[list[float]]) -> tuple[float, float]:
    return sum(point[0] for point in points) / len(points), sum(point[1] for point in points) / len(points)


def _oriented_bbox(points: list[list[float]]) -> dict[str, Any] | None:
    if len(points) < 2:
        return None
    longest = max(zip(points, points[1:] + points[:1]), key=lambda edge: math.hypot(edge[1][0] - edge[0][0], edge[1][1] - edge[0][1]))
    angle = math.atan2(longest[1][1] - longest[0][1], longest[1][0] - longest[0][0])
    cos_a = math.cos(-angle)
    sin_a = math.sin(-angle)
    rotated = [(point[0] * cos_a - point[1] * sin_a, point[0] * sin_a + point[1] * cos_a) for point in points]
    min_x, max_x = min(point[0] for point in rotated), max(point[0] for point in rotated)
    min_y, max_y = min(point[1] for point in rotated), max(point[1] for point in rotated)
    center_r = ((min_x + max_x) / 2, (min_y + max_y) / 2)
    cos_b = math.cos(angle)
    sin_b = math.sin(angle)
    center = (center_r[0] * cos_b - center_r[1] * sin_b, center_r[0] * sin_b + center_r[1] * cos_b)
    return {
        "center": center,
        "width": abs(max_x - min_x),
        "depth": abs(max_y - min_y),
        "rotation_deg": math.degrees(angle),
    }


def _building_category(tags: dict[str, str]) -> str:
    amenity = tags.get("amenity", "")
    shop = tags.get("shop", "")
    building = tags.get("building", "")
    if amenity in {"hospital", "clinic", "doctors"} or building == "hospital":
        return "medical"
    if amenity in {"school", "kindergarten"} or building == "school":
        return "education"
    if amenity in {"university", "college"} or building in {"university", "college", "dormitory"}:
        return "university"
    if shop or building in {"commercial", "retail", "hotel"}:
        return "commercial"
    if building in {"industrial", "factory"}:
        return "industrial"
    if building == "warehouse":
        return "warehouse"
    if building in {"apartments", "residential", "dormitory"}:
        return "apartment"
    if building in {"house", "detached", "semidetached_house", "bungalow", "terrace"}:
        return "detached_house"
    if building in {"public", "civic", "mosque", "religious"} or amenity in {"townhall", "police", "fire_station", "place_of_worship"}:
        return "civic"
    return "osm_building"


def _building_district(category: str) -> str:
    return {
        "medical": "osm_health",
        "education": "osm_education",
        "university": "osm_campus",
        "commercial": "osm_commercial",
        "industrial": "osm_industrial",
        "warehouse": "osm_logistics",
        "apartment": "osm_apartment",
        "detached_house": "osm_residential",
        "civic": "osm_civic",
    }.get(category, "osm_mixed")


def _building_label(category: str) -> str:
    return {
        "medical": "Sağlık yapısı",
        "education": "Okul yapısı",
        "university": "Kampüs yapısı",
        "commercial": "İş yeri",
        "industrial": "Sanayi yapısı",
        "warehouse": "Depo",
        "apartment": "Apartman",
        "detached_house": "Konut",
        "civic": "Kamu yapısı",
    }.get(category, "OSM bina")


def _building_height(tags: dict[str, str], category: str, seed: str) -> float:
    explicit = _parse_float(tags.get("height"))
    if explicit:
        return min(70.0, max(3.0, explicit))
    levels = _parse_float(tags.get("building:levels") or tags.get("levels"))
    if levels:
        return min(70.0, max(3.0, levels * 3.2))
    base = {
        "medical": 18,
        "education": 14,
        "university": 18,
        "commercial": 16,
        "industrial": 14,
        "warehouse": 11,
        "apartment": 22,
        "detached_house": 7,
        "civic": 14,
        "osm_building": 9,
    }.get(category, 9)
    jitter = (_stable_int(seed) % 7) - 3
    return max(4.0, base + jitter * 1.8)


def _parse_float(value: str | None) -> float | None:
    if not value:
        return None
    cleaned = str(value).replace(",", ".")
    number = ""
    for char in cleaned:
        if char.isdigit() or char == ".":
            number += char
        elif number:
            break
    try:
        return float(number) if number else None
    except ValueError:
        return None


def _stable_int(value: str) -> int:
    total = 0
    for char in value:
        total = (total * 33 + ord(char)) % 10_000_000
    return total


def _min_visual_building_size(category: str) -> float:
    return {
        "medical": 5.0,
        "education": 5.0,
        "university": 5.5,
        "commercial": 3.8,
        "industrial": 5.5,
        "warehouse": 5.5,
        "apartment": 3.8,
        "detached_house": 2.4,
        "civic": 4.5,
    }.get(category, 2.2)


def _roof_from_tags(tags: dict[str, str], category: str) -> str:
    if category == "medical":
        return "helipad"
    if category in {"commercial", "university", "industrial", "warehouse"}:
        return "solar"
    if category == "civic":
        return "antenna"
    if category == "detached_house":
        return "gable"
    return "flat"


def _osm_building_sort_key(building: dict[str, Any]) -> tuple[int, float, str]:
    priority = {
        "medical": 100,
        "education": 96,
        "university": 94,
        "civic": 90,
        "commercial": 84,
        "apartment": 78,
        "industrial": 76,
        "warehouse": 72,
        "detached_house": 66,
        "osm_building": 55,
    }.get(building["category"], 50)
    return -priority, -(building["width"] * building["depth"]), building["id"]


def _road_label(road_class: str) -> str:
    return {
        "motorway": "Otoyol",
        "trunk": "Ana arter",
        "secondary": "İkincil yol",
        "tertiary": "Tali yol",
        "residential": "Konut sokağı",
        "service": "Servis yolu",
        "footway": "Yaya yolu",
        "pedestrian": "Yaya aksı",
        "cycleway": "Bisiklet yolu",
    }.get(road_class, f"OSM {road_class}")


def _road_width(road_class: str) -> float:
    return {
        "motorway": 16,
        "motorway_link": 10,
        "trunk": 14,
        "trunk_link": 9,
        "secondary": 10,
        "secondary_link": 7,
        "tertiary": 8,
        "tertiary_link": 6,
        "unclassified": 5.5,
        "residential": 4.8,
        "living_street": 4.2,
        "service": 3.4,
        "pedestrian": 3,
        "footway": 1.8,
        "path": 1.7,
        "track": 2.2,
        "cycleway": 1.8,
    }.get(road_class, 3.2)


def _road_sort_key(road: dict[str, Any]) -> tuple[int, str]:
    priority = {
        "motorway": 100,
        "trunk": 95,
        "secondary": 88,
        "tertiary": 82,
        "unclassified": 75,
        "residential": 70,
        "service": 62,
        "pedestrian": 56,
        "footway": 50,
        "cycleway": 48,
        "track": 46,
    }.get(road["class"], 40)
    return -priority, road["id"]


def _terrain_type(tags: dict[str, str]) -> str | None:
    natural = tags.get("natural")
    landuse = tags.get("landuse")
    leisure = tags.get("leisure")
    if natural == "water":
        return "water"
    if natural in {"wood", "tree_row"} or landuse == "forest":
        return "forest"
    if landuse in {"grass", "meadow", "farmland", "orchard", "recreation_ground"}:
        return landuse
    if leisure in {"park", "garden", "pitch"}:
        return "park"
    if landuse in {"commercial", "industrial", "residential", "military"}:
        return landuse
    return None


def _terrain_label(terrain_type: str) -> str:
    return {
        "water": "Mogan/Eymir su dokusu",
        "forest": "Ağaçlık alan",
        "grass": "Çim alan",
        "farmland": "Tarım alanı",
        "meadow": "Çayır",
        "park": "Park",
        "commercial": "Ticari alan",
        "industrial": "Sanayi alanı",
        "residential": "Konut alanı",
    }.get(terrain_type, terrain_type)


def _landmark_type(tags: dict[str, str]) -> str | None:
    amenity = tags.get("amenity", "")
    shop = tags.get("shop", "")
    building = tags.get("building", "")
    if amenity in {"hospital", "clinic", "doctors"} or building == "hospital":
        return "hospital"
    if amenity == "pharmacy":
        return "pharmacy"
    if amenity in {"school", "kindergarten", "prep_school"} or building == "school":
        return "school"
    if amenity in {"university", "college"} or building in {"university", "college"}:
        return "university"
    if amenity in {"police", "fire_station", "townhall", "courthouse", "library", "community_centre"}:
        return "civic"
    if amenity in {"cafe", "restaurant", "fast_food", "food_court"}:
        return "cafe"
    if amenity in {"fuel", "parking", "bus_station"}:
        return "transit"
    if shop in {"supermarket", "convenience", "bakery", "kiosk", "mall", "marketplace"}:
        return "market"
    if shop:
        return "shop"
    return None


def _landmark_label(landmark_type: str) -> str:
    return {
        "hospital": "Sağlık noktası",
        "pharmacy": "Eczane",
        "school": "Okul",
        "university": "Kampüs",
        "civic": "Kamu noktası",
        "cafe": "Yeme-içme",
        "market": "Market",
        "shop": "İş yeri",
        "transit": "Ulaşım noktası",
    }.get(landmark_type, "POI")


def _landmark_sort_key(landmark: dict[str, Any]) -> tuple[int, str]:
    priority = {
        "hospital": 100,
        "school": 96,
        "university": 92,
        "civic": 88,
        "pharmacy": 80,
        "market": 70,
        "cafe": 64,
        "shop": 58,
        "transit": 54,
    }.get(landmark["type"], 40)
    return -priority, landmark["label"]


def _selected_tags(tags: dict[str, str], keys: list[str]) -> dict[str, str]:
    return {key: tags[key] for key in keys if key in tags}


def _districts_from_layers(buildings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    labels = {
        "osm_health": ("Sağlık dokusu", "sağlık"),
        "osm_education": ("Okul dokusu", "eğitim"),
        "osm_campus": ("Kampüs dokusu", "kampüs"),
        "osm_commercial": ("İş yeri ve ticaret", "ticaret"),
        "osm_industrial": ("Sanayi dokusu", "sanayi"),
        "osm_logistics": ("Depo/lojistik", "lojistik"),
        "osm_apartment": ("Apartman dokusu", "apartman"),
        "osm_residential": ("Konut dokusu", "konut"),
        "osm_civic": ("Kamu dokusu", "kamu"),
        "osm_mixed": ("Karma yapı dokusu", "karma"),
    }
    districts: list[dict[str, Any]] = []
    for district in sorted({building["district"] for building in buildings}):
        items = [building for building in buildings if building["district"] == district]
        center = (sum(item["x"] for item in items) / len(items), sum(item["y"] for item in items) / len(items))
        radius = max(18.0, max(math.hypot(item["x"] - center[0], item["y"] - center[1]) for item in items))
        label, land_use = labels.get(district, (district, district))
        districts.append(
            {
                "id": f"district-{district}",
                "district": district,
                "label": label,
                "center": [round(center[0], 1), round(center[1], 1)],
                "radius": round(radius, 1),
                "land_use": land_use,
                "building_count": len(items),
            }
        )
    return districts


def _housing_count(buildings: list[dict[str, Any]]) -> int:
    return sum(1 for building in buildings if building["category"] in {"detached_house", "garden_house", "row_house", "apartment", "osm_building"})


def _corridors_from_roads(roads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    major = [road for road in roads if road["class"] in {"motorway", "trunk", "secondary", "tertiary"}]
    return [
        {"id": f"osm-corridor-{index}", "label": road["label"], "from": road["from"], "to": road["to"], "width_m": max(8, road["width_m"])}
        for index, road in enumerate(major[:8], start=1)
    ]


def _osm_mission_sectors() -> list[dict[str, Any]]:
    return [
        {"id": "golbasi-mogan-shore", "label": "Mogan kıyı gözlem sektörü", "polygon": [[-112, -122], [92, -118], [144, -42], [-84, -22]], "priority": "survey"},
        {"id": "golbasi-campus", "label": "Kampüs ve okul inceleme sektörü", "polygon": [[-158, 42], [-22, 122], [76, 66], [-58, -2]], "priority": "inspection"},
        {"id": "golbasi-residential", "label": "Konut sokakları arama sektörü", "polygon": [[-218, -72], [-92, 18], [-18, -74], [-146, -164]], "priority": "medium"},
    ]


def _osm_landing_pads(landmarks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    pads = [{"id": "pad-home", "label": "OSM kalkış noktası", "x": 0, "y": 0, "capacity": 4}]
    for index, landmark in enumerate([item for item in landmarks if item["type"] in {"university", "civic", "transit"}][:3], start=1):
        pads.append({"id": f"pad-osm-{index}", "label": f"{landmark['label']} yakın iniş", "x": landmark["x"], "y": landmark["y"], "capacity": 2})
    return pads


def _osm_charging_points(landmarks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    points = []
    for index, landmark in enumerate([item for item in landmarks if item["type"] in {"market", "transit", "university"}][:4], start=1):
        points.append({"id": f"charge-osm-{index}", "label": f"{landmark['label']} batarya noktası", "x": landmark["x"], "y": landmark["y"], "slots": 2 + index % 3})
    return points


def _osm_towers() -> list[dict[str, Any]]:
    return [
        {"id": "mesh-golbasi-west", "label": "Gölbaşı Batı Mesh", "x": -164, "y": -18, "radius_m": 120},
        {"id": "mesh-golbasi-campus", "label": "Kampüs Mesh", "x": -26, "y": 92, "radius_m": 110},
        {"id": "mesh-mogan-shore", "label": "Mogan Kıyı Mesh", "x": 124, "y": -96, "radius_m": 118},
    ]


def _risk_segments_from_roads(roads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    risky = [road for road in roads if road["class"] in {"motorway", "trunk"}][:4]
    return [
        {"id": f"risk-osm-road-{index}", "label": f"{road['label']} üst geçiş riski", "from": road["from"], "to": road["to"], "risk": "medium"}
        for index, road in enumerate(risky, start=1)
    ]


def _building_spacing_summary(buildings: list[dict[str, Any]], removed_overlapping_candidates: int) -> dict[str, Any]:
    return {
        "measured_min_clearance_m": _minimum_building_clearance(buildings),
        "removed_overlapping_candidates": max(0, removed_overlapping_candidates),
    }


def _minimum_building_clearance(buildings: list[dict[str, Any]]) -> float:
    if len(buildings) < 2:
        return 0.0
    polygons = [_building_polygon(building) for building in buildings]
    radii = [math.hypot(building["width"], building["depth"]) / 2 + 3 for building in buildings]
    minimum = float("inf")
    for index, building in enumerate(buildings):
        for other_index in range(index + 1, len(buildings)):
            other = buildings[other_index]
            if abs(building["x"] - other["x"]) > radii[index] + radii[other_index]:
                continue
            if abs(building["y"] - other["y"]) > radii[index] + radii[other_index]:
                continue
            minimum = min(minimum, _polygon_distance(polygons[index], polygons[other_index]))
    return round(minimum if minimum != float("inf") else 0.0, 1)


def _enforce_building_clearance(buildings: list[dict[str, Any]], min_clearance: float) -> list[dict[str, Any]]:
    accepted: list[dict[str, Any]] = []
    polygons: list[list[tuple[float, float]]] = []
    radii: list[float] = []
    for building in buildings:
        polygon = _building_polygon(building)
        radius = math.hypot(building["width"], building["depth"]) / 2 + min_clearance
        if all(
            abs(other["x"] - building["x"]) > radius + other_radius
            or abs(other["y"] - building["y"]) > radius + other_radius
            or _polygon_distance(polygon, other_polygon) >= min_clearance
            for other, other_polygon, other_radius in zip(accepted, polygons, radii)
        ):
            accepted.append(building)
            polygons.append(polygon)
            radii.append(radius)
    return accepted


def _building_polygon(building: dict[str, Any]) -> list[tuple[float, float]]:
    if building.get("footprint"):
        return [(point[0], point[1]) for point in building["footprint"]]
    angle = math.radians(float(building.get("rotation_deg", 0)))
    cos_a = math.cos(angle)
    sin_a = math.sin(angle)
    points: list[tuple[float, float]] = []
    for dx, dy in [
        (-building["width"] / 2, -building["depth"] / 2),
        (building["width"] / 2, -building["depth"] / 2),
        (building["width"] / 2, building["depth"] / 2),
        (-building["width"] / 2, building["depth"] / 2),
    ]:
        points.append((building["x"] + dx * cos_a - dy * sin_a, building["y"] + dx * sin_a + dy * cos_a))
    return points


def _polygon_distance(first: list[tuple[float, float]], second: list[tuple[float, float]]) -> float:
    first_edges = list(zip(first, first[1:] + first[:1]))
    second_edges = list(zip(second, second[1:] + second[:1]))
    for first_edge in first_edges:
        for second_edge in second_edges:
            if _segments_intersect(first_edge[0], first_edge[1], second_edge[0], second_edge[1]):
                return 0.0
    distances = [_point_to_segment_distance(point, edge[0], edge[1]) for point in first for edge in second_edges]
    distances.extend(_point_to_segment_distance(point, edge[0], edge[1]) for point in second for edge in first_edges)
    return min(distances)


def _segments_intersect(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float], d: tuple[float, float]) -> bool:
    def orientation(first: tuple[float, float], second: tuple[float, float], third: tuple[float, float]) -> float:
        return (second[0] - first[0]) * (third[1] - first[1]) - (second[1] - first[1]) * (third[0] - first[0])

    return orientation(a, b, c) * orientation(a, b, d) < 0 and orientation(c, d, a) * orientation(c, d, b) < 0


def _point_to_segment_distance(point: tuple[float, float], start: tuple[float, float], end: tuple[float, float]) -> float:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    if dx == 0 and dy == 0:
        return math.hypot(point[0] - start[0], point[1] - start[1])
    t = ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / (dx * dx + dy * dy)
    clamped = max(0.0, min(1.0, t))
    projection = (start[0] + clamped * dx, start[1] + clamped * dy)
    return math.hypot(point[0] - projection[0], point[1] - projection[1])
