from pathlib import Path

from fastapi.testclient import TestClient

from iha_pilot_asistani.config import AppConfig
from iha_pilot_asistani.osm_world import DEFAULT_PROFILE, import_osm_world, normalize_osm_world
from iha_pilot_asistani.web import create_app


def app_config(tmp_path: Path) -> AppConfig:
    return AppConfig(
        data_dir=tmp_path,
        openai_model="gpt-5.4-mini",
        max_altitude_m=120,
        max_distance_m=500,
        low_battery_percent=20,
        critical_battery_percent=10,
        certificate_dir=tmp_path / "certificates",
        world_mode="osm",
        world_profile=DEFAULT_PROFILE,
    )


def osm_fixture() -> dict:
    return {
        "osm3s": {"timestamp_osm_base": "2026-06-26T18:23:20Z"},
        "elements": [
            {
                "type": "way",
                "id": 1,
                "tags": {"building": "house", "name": "Demo Konut"},
                "geometry": [
                    {"lat": 39.7930, "lon": 32.8020},
                    {"lat": 39.7930, "lon": 32.8022},
                    {"lat": 39.7932, "lon": 32.8022},
                    {"lat": 39.7932, "lon": 32.8020},
                    {"lat": 39.7930, "lon": 32.8020},
                ],
            },
            {
                "type": "way",
                "id": 2,
                "tags": {"building": "school", "amenity": "school", "name": "Demo Okul"},
                "center": {"lat": 39.7952, "lon": 32.8071},
                "geometry": [
                    {"lat": 39.7950, "lon": 32.8070},
                    {"lat": 39.7950, "lon": 32.8074},
                    {"lat": 39.7954, "lon": 32.8074},
                    {"lat": 39.7954, "lon": 32.8070},
                    {"lat": 39.7950, "lon": 32.8070},
                ],
            },
            {
                "type": "way",
                "id": 3,
                "tags": {"highway": "residential", "name": "Demo Sokak"},
                "geometry": [
                    {"lat": 39.7920, "lon": 32.8010},
                    {"lat": 39.7960, "lon": 32.8080},
                ],
            },
            {
                "type": "way",
                "id": 4,
                "tags": {"natural": "water", "name": "Demo Su Alanı"},
                "geometry": [
                    {"lat": 39.7900, "lon": 32.8100},
                    {"lat": 39.7900, "lon": 32.8120},
                    {"lat": 39.7920, "lon": 32.8120},
                    {"lat": 39.7920, "lon": 32.8100},
                    {"lat": 39.7900, "lon": 32.8100},
                ],
            },
            {"type": "node", "id": 5, "lat": 39.7940, "lon": 32.8060, "tags": {"amenity": "clinic", "name": "Demo Klinik"}},
            {"type": "node", "id": 6, "lat": 39.7960, "lon": 32.8090, "tags": {"shop": "supermarket", "name": "Demo Market"}},
        ],
    }


def test_osm_fixture_normalizes_to_world_layers() -> None:
    world = normalize_osm_world(osm_fixture())

    assert world["source"]["kind"] == "osm_snapshot"
    assert world["source"]["profile"] == DEFAULT_PROFILE
    assert world["source"]["attribution"].startswith("Map data from OpenStreetMap")
    assert world["research_layers"]["building_summary"]["count"] >= 2
    assert len(world["research_layers"]["road_segments"]) >= 1
    assert any(zone["type"] == "water" for zone in world["research_layers"]["terrain_zones"])
    assert any(item["type"] == "school" for item in world["research_layers"]["landmarks"])
    assert any(item["type"] == "hospital" for item in world["research_layers"]["landmarks"])
    assert any(item["type"] == "market" for item in world["research_layers"]["landmarks"])


def test_import_world_from_input_and_api_uses_snapshot(tmp_path: Path) -> None:
    raw_file = tmp_path / "fixture_raw.json"
    raw_file.write_text(__import__("json").dumps(osm_fixture()), encoding="utf-8")

    result = import_osm_world(tmp_path, input_file=raw_file)

    assert Path(result["raw_path"]).exists()
    assert Path(result["world_path"]).exists()
    client = TestClient(create_app(app_config(tmp_path), parser_mode="rule"))
    world = client.get("/api/world").json()
    assert world["source"]["kind"] == "osm_snapshot"
    assert world["source"]["profile"] == DEFAULT_PROFILE
    assert world["source"]["fallback"] is False
    assert world["swarm_defaults"]["default_size"] == 10
