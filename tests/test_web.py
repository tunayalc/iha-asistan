import json
import math
from dataclasses import replace
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from iha_pilot_asistani.config import AppConfig
from iha_pilot_asistani.defaults import DEFAULT_HOME_X, DEFAULT_HOME_Y, DEFAULT_MAX_DISTANCE_FROM_HOME_M
from iha_pilot_asistani.web import TREE_CROWN_SPACING_M, TREE_TERRAIN_EDGE_CLEARANCE_M, create_app


def config(tmp_path: Path) -> AppConfig:
    return AppConfig(
        data_dir=tmp_path,
        openai_model="gpt-5.4-mini",
        max_altitude_m=120,
        max_distance_m=500,
        low_battery_percent=20,
        critical_battery_percent=10,
        certificate_dir=tmp_path / "certificates",
    )


def test_e2e_fixture_is_opt_in_and_preserves_full_swarm_state(tmp_path: Path) -> None:
    disabled_client = TestClient(create_app(config(tmp_path), parser_mode="rule"))
    assert disabled_client.post("/api/e2e/fixture", json={}).status_code == 404

    enabled_config = replace(config(tmp_path / "e2e"), e2e_mode=True, swarm_size=12)
    client = TestClient(create_app(enabled_config, parser_mode="rule"))
    state = client.get("/api/swarm").json()
    member = next(item for item in state["members"] if item["id"] == "IHA-12")
    member.update(
        {
            "battery": 7.5,
            "health_status": "motor_fault",
            "fault_type": "motor_fault",
            "fault_detail": "Test arızası",
            "independence_mode": "permanent_independent",
            "detached_from_group_ids": ["alfa"],
        }
    )
    fixture = client.post(
        "/api/e2e/fixture",
        json={
            "swarm_state": state,
            "groups": [
                {
                    "id": "alfa",
                    "name": "Alfa",
                    "member_ids": ["IHA-01", "IHA-02", "IHA-03"],
                    "leader_id": "IHA-01",
                }
            ],
            "selected_member_ids": ["IHA-12"],
        },
    )
    assert fixture.status_code == 200
    restored = client.get("/api/swarm").json()
    restored_member = next(item for item in restored["members"] if item["id"] == "IHA-12")
    assert restored["size"] == 12
    assert restored_member["battery"] == 7.5
    assert restored_member["health_status"] == "motor_fault"
    assert restored_member["fault_type"] == "motor_fault"
    assert restored_member["independence_mode"] == "permanent_independent"
    assert restored_member["detached_from_group_ids"] == ["alfa"]
    assert client.get("/api/swarm/groups").json()[0]["member_ids"] == ["IHA-01", "IHA-02", "IHA-03"]


def test_web_telemetry_reset_and_command(tmp_path: Path) -> None:
    client = TestClient(create_app(config(tmp_path), parser_mode="rule"))

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["ok"] is True

    telemetry = client.get("/api/telemetry")
    assert telemetry.status_code == 200
    assert telemetry.json()["mode"] == "LANDED"

    command = client.post("/api/command", json={"command": "10 metreye kalk"})
    assert command.status_code == 200
    body = command.json()
    assert body["intent"]["action"] == "takeoff"
    assert body["status"] == "accepted"
    assert body["after"]["x"] == DEFAULT_HOME_X
    assert body["after"]["y"] == DEFAULT_HOME_Y
    assert body["after"]["altitude"] == 10
    assert body["after"]["mode"] == "HOVER"
    assert body["after"]["in_air"] is True
    assert body["confirmation_id"] is None
    assert body["certificate_id"]
    assert body["energy_estimate"]["feasibility"] == "sufficient"
    assert body["synthetic_risk"]["risk_class"] == "synthetic_low"
    assert body["certificate_path"].endswith(".json")

    certificates = client.get("/api/certificates")
    assert certificates.status_code == 200
    certificate_items = certificates.json()
    assert certificate_items

    certificate = client.get(f"/api/certificates/{certificate_items[0]['certificate_id']}")
    assert certificate.status_code == 200
    assert certificate.json()["schema_version"] == "1.1"

    replay = client.post(f"/api/replay/{certificate_items[0]['certificate_id']}")
    assert replay.status_code == 200
    assert replay.json()["match"] is True

    client.post("/api/reset")
    preview = client.post("/api/preview", json={"command": "10 metreye kalk"})
    assert preview.status_code == 200
    preview_body = preview.json()
    assert preview_body["status"] == "accepted"
    assert preview_body["projected_after"]["altitude"] == 10
    assert client.get("/api/telemetry").json()["altitude"] == 0

    contract = client.get("/api/contract")
    assert contract.status_code == 200
    assert contract.json()["limits"]["max_altitude_m"] == 30
    assert contract.json()["version"] == "1.1.0"

    profiles = client.get("/api/contracts/profiles")
    assert profiles.status_code == 200
    assert {item["profile"] for item in profiles.json()} >= {"strict_demo", "relaxed_demo"}

    diff = client.get("/api/contracts/diff?from=strict_demo&to=relaxed_demo")
    assert diff.status_code == 200
    assert any(item["path"] == "limits.max_altitude_m" for item in diff.json()["changes"])

    world = client.get("/api/world")
    assert world.status_code == 200
    world_body = world.json()
    world_text = json.dumps(world_body, ensure_ascii=False)
    assert "Sentetik" not in world_text
    assert "sentetik" not in world_text
    assert world_body["id"] == "synthetic_compact_district"
    assert world_body["source"]["kind"] == "synthetic_compact"
    assert "anonim" in world_body["description"]
    assert world_body["home"]["x"] == DEFAULT_HOME_X
    assert world_body["home"]["y"] == DEFAULT_HOME_Y
    assert world_body["geofence"]["radius"] == DEFAULT_MAX_DISTANCE_FROM_HOME_M
    assert not world_body["no_fly_zones"][0]["label"].startswith("Demo")
    assert "research_layers" in world_body
    assert world_body["bounds"]["max_x"] == 240
    assert world_body["bounds"]["min_x"] == -240
    assert 130 <= world_body["research_layers"]["building_summary"]["count"] <= 150
    assert world_body["research_layers"]["building_summary"]["block_pattern"] == "synthetic_compact_district_parcel_grid"
    assert world_body["research_layers"]["building_summary"]["housing_units"] >= 90
    assert len(world_body["research_layers"]["buildings"]) >= 130
    assert len(world_body["research_layers"]["road_segments"]) >= 12
    assert len(world_body["research_layers"]["landmarks"]) >= 10
    assert len(world_body["research_layers"]["sensitive_zones"]) == 4
    assert any(item["type"] == "hospital" for item in world_body["research_layers"]["landmarks"])
    assert any(item["category"] == "detached_house" for item in world_body["research_layers"]["buildings"])
    assert any(item.get("footprint") and item.get("clearance_m") == 5.0 for item in world_body["research_layers"]["buildings"])
    assert any(abs(item.get("rotation_deg", 0)) > 0 for item in world_body["research_layers"]["buildings"])
    assert any(item.get("class") == "arterial" and item.get("points") for item in world_body["research_layers"]["road_segments"])
    road_segments = world_body["research_layers"]["road_segments"]
    buildings = world_body["research_layers"]["buildings"]
    operation_zone = world_body["research_layers"]["operation_clear_zone"]
    assert operation_zone["center"] == [DEFAULT_HOME_X, DEFAULT_HOME_Y]
    assert operation_zone["radius_m"] == 16.0
    assert all(
        _point_to_polygon_distance(tuple(operation_zone["center"]), _building_polygon(item)) >= operation_zone["radius_m"]
        for item in buildings
    )
    landing_pads = world_body["research_layers"]["landing_pads"]
    assert landing_pads[0]["id"] == "pad-home"
    assert landing_pads[0]["x"] == DEFAULT_HOME_X
    assert landing_pads[0]["y"] == DEFAULT_HOME_Y
    for pad in landing_pads[1:]:
        point = (float(pad["x"]), float(pad["y"]))
        assert _point_to_building_clearance(point, buildings) >= 4.0
        assert _point_to_road_clearance(point, road_segments) >= 4.0
    tree_clusters = world_body["research_layers"]["tree_clusters"]
    terrain_zones = world_body["research_layers"]["terrain_zones"]
    green_summary = world_body["research_layers"]["green_space_summary"]
    assert green_summary["zone_count"] == len(terrain_zones)
    assert green_summary["tree_count"] == sum(cluster["count_actual"] for cluster in tree_clusters)
    assert green_summary["clearance_m"]["building"] == 6.0
    assert green_summary["clearance_m"]["vehicle_road"] == 4.0
    assert {item["type"] for item in terrain_zones} >= {"park", "forest", "grass"}
    for zone in terrain_zones:
        polygon = _terrain_polygon(zone)
        assert polygon
        min_x = min(point[0] for point in polygon)
        max_x = max(point[0] for point in polygon)
        min_y = min(point[1] for point in polygon)
        max_y = max(point[1] for point in polygon)
        assert max_x < -180 or min_x > 180 or max_y < -184 or min_y > 184
        assert _polygon_to_building_clearance(polygon, buildings) >= 6.0
        assert _polygon_to_road_clearance(polygon, road_segments) >= 4.0
        assert _polygon_to_pad_clearance(polygon, landing_pads) >= 8.0
    landmark_points = _landmark_anchor_points(world_body["research_layers"]["landmarks"])
    for cluster in tree_clusters:
        assert cluster["count_actual"] <= cluster["count_requested"]
        assert len(cluster["trees"]) == cluster["count_actual"]
        assert cluster.get("terrain_zone_id")
        assert "rejected_by_building" in cluster["placement_summary"]
        zone_polygon = _terrain_polygon(next(zone for zone in terrain_zones if zone["id"] == cluster["terrain_zone_id"]))
        for tree in cluster["trees"]:
            point = (float(tree["x"]), float(tree["y"]))
            crown_radius = float(tree["crown_radius"])
            assert _point_in_any_terrain_zone(point, terrain_zones)
            assert _point_to_polygon_edge_distance(point, zone_polygon) >= crown_radius + TREE_TERRAIN_EDGE_CLEARANCE_M
            assert _point_to_building_clearance(point, buildings) >= 3.0
            assert _point_to_road_clearance(point, road_segments) >= 2.5
            assert _point_to_pad_clearance(point, landing_pads) >= 4.0
            assert _point_to_nearest(point, landmark_points) >= 3.0
        for first_index, first_tree in enumerate(cluster["trees"]):
            for second_tree in cluster["trees"][first_index + 1 :]:
                first_point = (float(first_tree["x"]), float(first_tree["y"]))
                second_point = (float(second_tree["x"]), float(second_tree["y"]))
                required_spacing = (
                    float(first_tree["crown_radius"]) + float(second_tree["crown_radius"]) + TREE_CROWN_SPACING_M
                )
                assert _distance(first_point, second_point) >= required_spacing
    assert all(item.get("name") and item.get("display_label") and item.get("road_number") for item in road_segments)
    assert len({item["display_label"] for item in road_segments}) == len(road_segments)
    road_names = {item["name"] for item in road_segments}
    assert all(
        item.get("name")
        and item.get("display_label")
        and item.get("address")
        and item.get("parcel_no")
        and item.get("nearest_road_name") in road_names
        and item.get("function_label")
        for item in buildings
    )
    public_world = json.dumps(
        {
            "roads": road_segments,
            "buildings": buildings,
            "landmarks": world_body["research_layers"]["landmarks"],
        },
        ensure_ascii=False,
    )
    forbidden_public_tokens = ("Y=", "X=", "Bina 01", "Konut 04", "İş yeri 04", "Mahalle sokağı", "A101", "Migros", "Şok", "Gölbaşı")
    assert not any(token in public_world for token in forbidden_public_tokens)
    assert _road_component_count(world_body["research_layers"]["road_segments"]) == 1
    assert _road_topology_conflicts(world_body["research_layers"]["road_segments"]) == []
    assert _road_building_conflicts(
        world_body["research_layers"]["road_segments"],
        world_body["research_layers"]["buildings"],
    ) == []
    forbidden_labels = ("Demo", "Gölbaşı", "A101", "Migros", "Şok")
    assert not any(
        token in item.get("label", "")
        for item in world_body["research_layers"]["landmarks"]
        for token in forbidden_labels
    )
    assert world_body["swarm_defaults"]["dynamic_size"] is True
    assert "thermal_scan" in world_body["swarm_defaults"]["payload_tasks"]
    assert "camera" in world_body["swarm_defaults"]["payload_capabilities"]
    assert "distributed_flock" in world_body["swarm_defaults"]["formations"]
    assert "motor_fault" in world_body["swarm_defaults"]["event_types"]
    assert "payload_fault" in world_body["swarm_defaults"]["event_types"]
    assert "boid_flow" in world_body["swarm_defaults"]["event_types"]
    assert world_body["swarm_defaults"]["behavior_models"][0]["id"] == "distributed_boids"

    inspect_3d = client.get("/inspect/3d")
    inspect_2d = client.get("/inspect/2d")
    home_page = client.get("/")
    assert home_page.status_code == 200
    assert "mapNameList" in home_page.text
    assert "Saha Hedefleri" in home_page.text
    assert "Komut seçili İHA" not in home_page.text
    assert "İlçe sahası · rota emniyeti" not in home_page.text
    assert "mapInfoSummary" not in home_page.text
    assert "mapLayerSummary" not in home_page.text
    assert "İHA Telemetri ve Seçim" in home_page.text
    assert "activeMemberTelemetry" not in home_page.text
    assert "swarmTelemetryGrid" in home_page.text
    assert "Görev Kontrol Panelleri" in home_page.text
    assert 'data-ops-tab="crisis"' in home_page.text
    assert 'id="formationType"' in home_page.text
    assert 'id="pendingConfirmations"' in home_page.text
    assert 'id="missionGraph"' in home_page.text
    assert 'id="batteryCrisisList"' in home_page.text
    assert "swarmSummary" not in home_page.text
    assert "swarmDetailGrid" not in home_page.text
    assert "payloadLog" not in home_page.text
    assert "swarmEvents" not in home_page.text
    assert inspect_3d.status_code == 200
    assert inspect_2d.status_code == 200
    assert "inspect.js" in inspect_3d.text
    assert "inspectOrbitPanel" in inspect_3d.text
    assert "20260629-rtl1" in inspect_3d.text
    assert 'data-camera-preset="iso"' in inspect_3d.text
    assert 'data-camera-preset="top"' in inspect_3d.text
    assert 'data-camera-preset="side"' in inspect_3d.text
    assert 'data-camera-preset="drone"' in inspect_3d.text
    assert "Aktif İHA Telemetrisi" in inspect_3d.text
    assert "inspectMemberTitle" in inspect_3d.text
    assert "inspectMap2d" in inspect_2d.text
    assert "inspectNameList" in inspect_2d.text
    assert "Aktif İHA Telemetrisi" in inspect_2d.text
    inspect_js = client.get("/static/inspect.js")
    assert inspect_js.status_code == 200
    assert "Ana İHA bataryası" not in inspect_js.text

    inspect_snapshot = client.get("/api/inspect/3d")
    assert inspect_snapshot.status_code == 200
    inspect_body = inspect_snapshot.json()
    assert inspect_body["view"] == "3d"
    assert inspect_body["world"]["id"] == "synthetic_compact_district"
    assert inspect_body["swarm"]["size"] == 10
    assert inspect_body["telemetry"]["x"] == DEFAULT_HOME_X
    assert inspect_body["name_index"]["terrain"]
    assert inspect_body["name_index"]["roads"]
    assert inspect_body["name_index"]["buildings"]
    assert {item["type"] for item in inspect_body["name_index"]["terrain"]} >= {"park", "forest"}

    route_analysis = client.post("/api/route/analyze", json={"x": 10, "y": 10, "altitude": 10})
    assert route_analysis.status_code == 200
    route_body = route_analysis.json()
    assert route_body["decision"]["decision"] == "accepted"
    assert route_body["decision"]["safe_parameters"]["altitude"] > 10
    assert route_body["decision"]["safe_parameters"]["repaired_by"] == "obstacle.auto_clearance"
    assert route_body["route_summary"]["legs"][0]["repaired_by"] == "obstacle.auto_clearance"

    scenario_pool = client.get("/api/eval/scenario-pool")
    assert scenario_pool.status_code == 200
    assert scenario_pool.json()["total"] == 330
    assert scenario_pool.json()["category_targets"]["stress_obstacle"] == 55

    swarm = client.get("/api/swarm")
    assert swarm.status_code == 200
    assert swarm.json()["size"] == 10
    assert len(swarm.json()["members"]) == 10

    swarm_reset = client.post("/api/swarm/reset", json={"size": 7})
    assert swarm_reset.status_code == 200
    assert swarm_reset.json()["size"] == 7

    leader = client.post("/api/swarm/leader", json={"strategy": "highest_battery"})
    assert leader.status_code == 200
    assert leader.json()["decision"]["accepted"] is True

    event = client.post("/api/swarm/event", json={"event_type": "wind_cell"})
    assert event.status_code == 200
    assert event.json()["decision"]["event"]["type"] == "wind_cell"

    events = client.get("/api/swarm/events")
    assert events.status_code == 200
    assert events.json()[0]["type"] == "wind_cell"


def test_web_replays_legacy_certificate_id_with_action_spaces(tmp_path: Path) -> None:
    client = TestClient(create_app(config(tmp_path), parser_mode="rule"))
    created = client.post("/api/command", json={"command": "Doğu yağmur bahçesine git"})

    assert created.status_code == 200
    certificate_id = created.json()["certificate_id"]
    assert "go_to" in certificate_id

    legacy_id = certificate_id.replace("go_to", "go to")
    certificate_dir = tmp_path / "certificates"
    (certificate_dir / f"{certificate_id}.json").rename(certificate_dir / f"{legacy_id}.json")

    replay = client.post(f"/api/replay/{legacy_id}")

    assert replay.status_code == 200
    assert replay.json()["match"] is True


def test_web_confirmations_and_group_formation_ops_endpoints(tmp_path: Path) -> None:
    client = TestClient(create_app(config(tmp_path), parser_mode="rule"))

    assert client.get("/api/confirmations").json() == []

    pending = client.post("/api/command", json={"command": "10 metreye kalk, hastaneye git."})
    assert pending.status_code == 200
    pending_body = pending.json()
    assert pending_body["status"] == "needs_confirmation"
    assert pending_body["confirmation_id"]

    confirmations = client.get("/api/confirmations")
    assert confirmations.status_code == 200
    confirmation_items = confirmations.json()
    assert confirmation_items[0]["id"] == pending_body["confirmation_id"]
    assert confirmation_items[0]["intent"]["action"] == "mission_plan"

    before = client.get("/api/swarm").json()
    before_members = {member["id"]: member for member in before["members"]}
    group = client.post(
        "/api/swarm/groups",
        json={"name": "Alfa", "member_ids": ["IHA-02", "IHA-03", "IHA-04"], "leader_id": "IHA-02"},
    ).json()

    formation = client.post(
        "/api/swarm/formation",
        json={"group_id": group["id"], "formation": "grid", "spacing_m": 16, "preserve_leader": True},
    )
    assert formation.status_code == 200
    formation_body = formation.json()
    assert formation_body["decision"]["accepted"] is True
    assert formation_body["decision"]["affected_member_ids"] == ["IHA-02", "IHA-03", "IHA-04"]
    assert formation_body["state"]["formation"]["type"] == "grid"

    groups = client.get("/api/swarm/groups").json()
    updated_group = next(item for item in groups if item["id"] == group["id"])
    assert updated_group["formation"] == "grid"
    assert updated_group["spacing_m"] == 16

    after_members = {member["id"]: member for member in formation_body["state"]["members"]}
    assert after_members["IHA-02"]["following_status"] == "group_leader_direct"
    assert after_members["IHA-03"]["following_status"] == "group_task_direct"
    assert after_members["IHA-04"]["following_status"] == "group_task_direct"
    assert after_members["IHA-01"]["x"] == before_members["IHA-01"]["x"]
    assert after_members["IHA-01"]["y"] == before_members["IHA-01"]["y"]


def test_web_explicit_member_command_overrides_selected_group_without_side_effects(tmp_path: Path) -> None:
    client = TestClient(create_app(config(tmp_path), parser_mode="rule"))
    before = client.get("/api/swarm").json()
    before_members = {member["id"]: member for member in before["members"]}
    payload = {
        "command": "İHA-03 sağa 20 metre git",
        "selected_member_ids": ["IHA-01", "IHA-02", "IHA-03", "IHA-04"],
        "selection_leader_id": "IHA-01",
        "map_targets": {},
    }

    preview = client.post("/api/preview", json=payload)
    assert preview.status_code == 200
    preview_body = preview.json()
    assert preview_body["intent"]["action"] == "swarm_move_group"
    assert preview_body["intent"]["target_member_ids"] == ["IHA-03"]
    assert preview_body["swarm_state"]["leader_id"] == before["leader_id"]
    preview_members = {member["id"]: member for member in preview_body["swarm_state"]["members"]}
    assert preview_members["IHA-03"]["x"] == before_members["IHA-03"]["x"] + 20
    assert preview_members["IHA-03"]["y"] == before_members["IHA-03"]["y"]
    persisted_members = {member["id"]: member for member in client.get("/api/swarm").json()["members"]}
    for member_id, old in before_members.items():
        persisted = persisted_members[member_id]
        assert (persisted["x"], persisted["y"], persisted["altitude"], persisted["is_leader"]) == (
            old["x"],
            old["y"],
            old["altitude"],
            old["is_leader"],
        )
        if member_id == "IHA-03":
            continue
        preview_member = preview_members[member_id]
        assert (preview_member["x"], preview_member["y"], preview_member["altitude"], preview_member["is_leader"]) == (
            old["x"],
            old["y"],
            old["altitude"],
            old["is_leader"],
        )

    command = client.post("/api/command", json=payload)
    assert command.status_code == 200
    body = command.json()
    assert body["status"] == "accepted"
    assert body["intent"]["target_member_ids"] == ["IHA-03"]
    assert body["swarm_state"]["leader_id"] == before["leader_id"]
    after_members = {member["id"]: member for member in body["swarm_state"]["members"]}
    assert after_members["IHA-03"]["x"] == before_members["IHA-03"]["x"] + 20
    assert after_members["IHA-03"]["y"] == before_members["IHA-03"]["y"]
    assert after_members["IHA-03"]["following_status"] == "solo_detached"
    for member_id, old in before_members.items():
        if member_id == "IHA-03":
            continue
        after_member = after_members[member_id]
        assert (after_member["x"], after_member["y"], after_member["altitude"], after_member["is_leader"]) == (
            old["x"],
            old["y"],
            old["altitude"],
            old["is_leader"],
        )


def test_web_rejects_named_member_when_it_is_not_selected(tmp_path: Path) -> None:
    client = TestClient(create_app(config(tmp_path), parser_mode="rule"))
    before = client.get("/api/swarm").json()
    before_members = {member["id"]: member for member in before["members"]}
    payload = {
        "command": "İHA-03 sağa 20 metre git",
        "selected_member_ids": ["IHA-01", "IHA-02"],
        "selection_leader_id": "IHA-01",
        "map_targets": {},
    }

    preview = client.post("/api/preview", json=payload)
    assert preview.status_code == 200
    preview_body = preview.json()
    assert preview_body["status"] == "rejected"
    assert preview_body["intent"]["action"] == "reject"
    assert "belirtilen İHA seçilmedi: IHA-03" in preview_body["response"]
    persisted_after_preview = {member["id"]: member for member in client.get("/api/swarm").json()["members"]}
    for member_id, old in before_members.items():
        persisted = persisted_after_preview[member_id]
        assert (persisted["x"], persisted["y"], persisted["altitude"], persisted["is_leader"]) == (
            old["x"],
            old["y"],
            old["altitude"],
            old["is_leader"],
        )

    command = client.post("/api/command", json=payload)
    assert command.status_code == 200
    body = command.json()
    assert body["status"] == "rejected"
    assert body["intent"]["action"] == "reject"
    assert "belirtilen İHA seçilmedi: IHA-03" in body["response"]
    assert body["log_id"] == "not_logged"
    assert body["certificate_path"] is None
    after_members = {member["id"]: member for member in client.get("/api/swarm").json()["members"]}
    for member_id, old in before_members.items():
        after_member = after_members[member_id]
        assert (after_member["x"], after_member["y"], after_member["altitude"], after_member["is_leader"]) == (
            old["x"],
            old["y"],
            old["altitude"],
            old["is_leader"],
        )
    assert not (tmp_path / "command_log.jsonl").exists()
    assert not (tmp_path / "pending_confirmations.json").exists()
    assert not (tmp_path / "swarm_state.json").exists()
    assert not (tmp_path / "certificates").exists()


def test_web_task_groups_bind_actor_scope_and_inspect_context(tmp_path: Path) -> None:
    client = TestClient(create_app(config(tmp_path), parser_mode="rule"))

    created = client.post(
        "/api/swarm/groups",
        json={"name": "Keşif Takımı", "member_ids": ["IHA-03", "IHA-04"], "leader_id": "IHA-04"},
    )
    assert created.status_code == 200
    group = created.json()
    assert group["name"] == "Keşif Takımı"
    assert group["member_ids"] == ["IHA-03", "IHA-04"]
    assert group["leader_id"] == "IHA-04"
    assert group["context_hash"].startswith("sha256:")

    groups = client.get("/api/swarm/groups")
    assert groups.status_code == 200
    assert groups.json()[0]["id"] == group["id"]

    inspect_snapshot = client.get("/api/inspect/2d")
    assert inspect_snapshot.status_code == 200
    assert inspect_snapshot.json()["task_groups"][0]["name"] == "Keşif Takımı"

    preview = client.post(
        "/api/preview",
        json={
            "command": "20 metre sağa git",
            "active_group_id": group["id"],
            "group_context_hash": group["context_hash"],
        },
    )
    assert preview.status_code == 200
    preview_body = preview.json()
    assert preview_body["intent"]["action"] == "swarm_move_group"
    assert preview_body["actor_scope"]["scope_source"] == "active_group"
    assert preview_body["actor_scope"]["group_id"] == group["id"]
    assert preview_body["actor_scope"]["affected_member_ids"] == ["IHA-03", "IHA-04"]

    rejected = client.post(
        "/api/command",
        json={
            "command": "İHA-05 sağa 10 metre git",
            "active_group_id": group["id"],
            "group_context_hash": group["context_hash"],
        },
    )
    assert rejected.status_code == 200
    rejected_body = rejected.json()
    assert rejected_body["status"] == "rejected"
    assert "belirtilen İHA seçilmedi: IHA-05" in rejected_body["response"]
    assert rejected_body["actor_scope"]["group_id"] == group["id"]


def test_web_hierarchical_task_group_exposes_child_teams_in_actor_scope(tmp_path: Path) -> None:
    client = TestClient(create_app(config(tmp_path), parser_mode="rule"))

    scout = client.post(
        "/api/swarm/groups",
        json={"name": "Keşif Takımı", "member_ids": ["IHA-02", "IHA-03"], "leader_id": "IHA-02"},
    ).json()
    relay = client.post(
        "/api/swarm/groups",
        json={"name": "Röle Takımı", "member_ids": ["IHA-04", "IHA-05"], "leader_id": "IHA-04"},
    ).json()
    parent_response = client.post(
        "/api/swarm/groups",
        json={
            "name": "Görev Ekibi",
            "member_ids": [],
            "leader_id": "IHA-02",
            "child_group_ids": [scout["id"], relay["id"]],
        },
    )

    assert parent_response.status_code == 200
    parent = parent_response.json()
    assert parent["name"] == "Görev Ekibi"
    assert parent["child_group_ids"] == [scout["id"], relay["id"]]
    assert parent["coordinator_id"] == "IHA-02"
    assert parent["member_ids"] == ["IHA-02", "IHA-03", "IHA-04", "IHA-05"]

    groups = client.get("/api/swarm/groups").json()
    child_parents = {group["id"]: group.get("parent_group_id") for group in groups}
    assert child_parents[scout["id"]] == parent["id"]
    assert child_parents[relay["id"]] == parent["id"]

    preview = client.post(
        "/api/preview",
        json={
            "command": "30 metre sağa git",
            "active_group_id": parent["id"],
            "group_context_hash": parent["context_hash"],
        },
    )
    assert preview.status_code == 200
    body = preview.json()
    hierarchy = body["actor_scope"]["group_hierarchy"]
    assert body["actor_scope"]["scope_source"] == "active_group"
    assert body["actor_scope"]["affected_member_ids"] == ["IHA-02", "IHA-03", "IHA-04", "IHA-05"]
    assert hierarchy["coordinator_id"] == "IHA-02"
    assert hierarchy["child_group_ids"] == [scout["id"], relay["id"]]
    assert [group["leader_id"] for group in hierarchy["child_groups"]] == ["IHA-02", "IHA-04"]


def test_web_detaches_named_child_team_without_touching_other_upper_team(tmp_path: Path) -> None:
    client = TestClient(create_app(config(tmp_path), parser_mode="rule"))
    client.post("/api/swarm/reset", json={"size": 12})
    alpha = client.post(
        "/api/swarm/groups",
        json={"name": "Alfa", "member_ids": ["IHA-01", "IHA-02", "IHA-03"], "leader_id": "IHA-01"},
    ).json()
    bravo = client.post(
        "/api/swarm/groups",
        json={"name": "Bravo", "member_ids": ["IHA-04", "IHA-05", "IHA-06"], "leader_id": "IHA-04"},
    ).json()
    delta = client.post(
        "/api/swarm/groups",
        json={"name": "Delta", "member_ids": ["IHA-09", "IHA-10"], "leader_id": "IHA-09"},
    ).json()
    echo = client.post(
        "/api/swarm/groups",
        json={"name": "Echo", "member_ids": ["IHA-11", "IHA-12"], "leader_id": "IHA-11"},
    ).json()
    upper = client.post(
        "/api/swarm/groups",
        json={"name": "Saha-Üst", "member_ids": [], "leader_id": "IHA-01", "child_group_ids": [alpha["id"], bravo["id"]]},
    ).json()
    north_upper = client.post(
        "/api/swarm/groups",
        json={"name": "Kuzey Üst Ekip", "member_ids": [], "leader_id": "IHA-11", "child_group_ids": [delta["id"], echo["id"]]},
    ).json()
    before_swarm = client.get("/api/swarm").json()

    response = client.post(
        "/api/command",
        json={"command": "Alfa Saha-Üst'tan ayrılsın; Kuzey Üst Ekip üyeleri ve koordinatörü hiç değişmesin."},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "accepted"
    assert body["intent"]["action"] == "swarm_group_detach"
    groups = {item["id"]: item for item in client.get("/api/swarm/groups").json()}
    assert groups[alpha["id"]]["parent_group_id"] is None
    assert groups[upper["id"]]["child_group_ids"] == [bravo["id"]]
    assert groups[upper["id"]]["coordinator_id"] == "IHA-04"
    assert groups[north_upper["id"]]["child_group_ids"] == [delta["id"], echo["id"]]
    assert groups[north_upper["id"]]["coordinator_id"] == "IHA-11"
    assert client.get("/api/swarm").json()["leader_id"] == before_swarm["leader_id"]


def test_web_payload_batch_rolls_back_when_one_member_fails(tmp_path: Path) -> None:
    client = TestClient(create_app(config(tmp_path), parser_mode="rule"))
    before = client.get("/api/swarm").json()
    before_member = next(member for member in before["members"] if member["id"] == "IHA-01")

    failed = client.post(
        "/api/swarm/payload/batch",
        json={"task": "take_photo", "member_ids": ["IHA-01", "IHA-99"]},
    )

    assert failed.status_code == 200
    body = failed.json()
    assert body["decision"]["accepted"] is False
    assert body["decision"]["affected_member_ids"] == ["IHA-01", "IHA-99"]
    after = client.get("/api/swarm").json()
    after_member = next(member for member in after["members"] if member["id"] == "IHA-01")
    assert after_member["payload"]["camera"]["photo_count"] == before_member["payload"]["camera"]["photo_count"]


def test_web_swarm_reset_24_stages_members_away_from_roads_and_buildings(tmp_path: Path) -> None:
    client = TestClient(create_app(config(tmp_path), parser_mode="rule"))
    world = client.get("/api/world").json()
    buildings = world["research_layers"]["buildings"]
    roads = world["research_layers"]["road_segments"]

    swarm = client.post("/api/swarm/reset", json={"size": 24}).json()

    assert swarm["size"] == 24
    assert len(swarm["members"]) == 24
    for member in swarm["members"]:
        point = (float(member["x"]), float(member["y"]))
        assert float(member["altitude"]) == 0.0
        assert _point_to_building_clearance(point, buildings) >= 4.0
        assert _point_to_road_clearance(point, roads) >= 2.5


def test_frontend_keeps_preview_swarm_separate_from_canonical_swarm_state() -> None:
    app_js = Path("src/iha_pilot_asistani/static/app.js").read_text(encoding="utf-8")

    assert "state.previewSwarm = result.swarm_state ? cloneSwarmState(result.swarm_state) : null;" in app_js
    assert "state.swarm = result.swarm_state" not in app_js


def test_frontend_invalidates_preview_when_swarm_selection_context_changes() -> None:
    app_js = Path("src/iha_pilot_asistani/static/app.js").read_text(encoding="utf-8")

    assert "function clearPreviewForContextChange(" in app_js
    assert "state.previewResult = null;" in app_js
    assert "state.previewSwarm = null;" in app_js
    assert "state.pendingConfirmationId = null;" in app_js
    for function_name in [
        "setSelectionLeader",
        "toggleSwarmMemberSelection",
        "selectAllSwarmMembers",
        "clearSwarmSelection",
    ]:
        start = app_js.index(f"function {function_name}")
        next_function = app_js.find("\nfunction ", start + 1)
        end = next_function if next_function != -1 else len(app_js)
        assert "clearPreviewForContextChange();" in app_js[start:end]


def _terrain_polygon(zone: dict[str, Any]) -> list[tuple[float, float]]:
    points = zone.get("points")
    if points and len(points) >= 3:
        return [(float(point[0]), float(point[1])) for point in points]
    center = zone.get("center")
    radius = zone.get("radius")
    if center and radius:
        steps = 18
        return [
            (
                float(center[0]) + math.cos(index / steps * math.pi * 2) * float(radius),
                float(center[1]) + math.sin(index / steps * math.pi * 2) * float(radius),
            )
            for index in range(steps)
        ]
    return []


def _point_in_any_terrain_zone(point: tuple[float, float], terrain_zones: list[dict[str, Any]]) -> bool:
    return any(_point_in_polygon(point, _terrain_polygon(zone)) for zone in terrain_zones if _terrain_polygon(zone))


def _point_to_polygon_edge_distance(point: tuple[float, float], polygon: list[tuple[float, float]]) -> float:
    edges = list(zip(polygon, polygon[1:] + polygon[:1]))
    return min(_point_to_segment_distance(point, start, end) for start, end in edges)


def _distance(first: tuple[float, float], second: tuple[float, float]) -> float:
    return math.hypot(first[0] - second[0], first[1] - second[1])


def _polygon_to_building_clearance(polygon: list[tuple[float, float]], buildings: list[dict[str, Any]]) -> float:
    return min(_polygon_distance(polygon, _building_polygon(building)) for building in buildings)


def _polygon_to_road_clearance(polygon: list[tuple[float, float]], roads: list[dict[str, Any]]) -> float:
    clearance = math.inf
    for road in roads:
        points = road.get("points") or [road["from"], road["to"]]
        half_width = float(road.get("width_m", 0.0)) / 2
        for start, end in zip(points, points[1:]):
            clearance = min(clearance, _segment_polygon_distance((tuple(start), tuple(end)), polygon) - half_width)
    return clearance


def _polygon_to_pad_clearance(polygon: list[tuple[float, float]], pads: list[dict[str, Any]]) -> float:
    return min(_point_to_polygon_distance((float(pad["x"]), float(pad["y"])), polygon) for pad in pads)


def _polygon_distance(first: list[tuple[float, float]], second: list[tuple[float, float]]) -> float:
    first_edges = list(zip(first, first[1:] + first[:1]))
    second_edges = list(zip(second, second[1:] + second[:1]))
    if any(_segments_touch_or_cross(a, b, c, d) for a, b in first_edges for c, d in second_edges):
        return 0.0
    if any(_point_in_polygon(point, second) for point in first) or any(_point_in_polygon(point, first) for point in second):
        return 0.0
    distances = [_point_to_segment_distance(point, start, end) for point in first for start, end in second_edges]
    distances.extend(_point_to_segment_distance(point, start, end) for point in second for start, end in first_edges)
    return min(distances)


def _road_component_count(roads: list[dict[str, Any]]) -> int:
    segments: list[tuple[int, tuple[float, float], tuple[float, float]]] = []
    for road_index, road in enumerate(roads):
        points = road.get("points") or [road["from"], road["to"]]
        for start, end in zip(points, points[1:]):
            segments.append((road_index, tuple(start), tuple(end)))

    parent = list(range(len(roads)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(first: int, second: int) -> None:
        root_first = find(first)
        root_second = find(second)
        if root_first != root_second:
            parent[root_second] = root_first

    for index, (road_a, start_a, end_a) in enumerate(segments):
        for road_b, start_b, end_b in segments[index + 1 :]:
            if road_a != road_b and _segments_touch_or_cross(start_a, end_a, start_b, end_b):
                union(road_a, road_b)

    return len({find(index) for index in range(len(roads))})


def _segments_touch_or_cross(
    first_start: tuple[float, float],
    first_end: tuple[float, float],
    second_start: tuple[float, float],
    second_end: tuple[float, float],
) -> bool:
    def orientation(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    def on_segment(a: tuple[float, float], b: tuple[float, float], p: tuple[float, float]) -> bool:
        return (
            abs(orientation(a, b, p)) <= 1e-6
            and min(a[0], b[0]) - 1e-6 <= p[0] <= max(a[0], b[0]) + 1e-6
            and min(a[1], b[1]) - 1e-6 <= p[1] <= max(a[1], b[1]) + 1e-6
        )

    first = orientation(first_start, first_end, second_start)
    second = orientation(first_start, first_end, second_end)
    third = orientation(second_start, second_end, first_start)
    fourth = orientation(second_start, second_end, first_end)
    if first * second < 0 and third * fourth < 0:
        return True
    return (
        on_segment(first_start, first_end, second_start)
        or on_segment(first_start, first_end, second_end)
        or on_segment(second_start, second_end, first_start)
        or on_segment(second_start, second_end, first_end)
    )


def _road_topology_conflicts(roads: list[dict[str, Any]]) -> list[str]:
    segments: list[tuple[str, tuple[float, float], tuple[float, float]]] = []
    for road in roads:
        points = road.get("points") or [road["from"], road["to"]]
        for start, end in zip(points, points[1:]):
            segments.append((road["id"], tuple(start), tuple(end)))

    conflicts: list[str] = []
    for index, (road_a, start_a, end_a) in enumerate(segments):
        for road_b, start_b, end_b in segments[index + 1 :]:
            if road_a == road_b or not _segments_touch_or_cross(start_a, end_a, start_b, end_b):
                continue
            shared_endpoints = {start_a, end_a} & {start_b, end_b}
            if not shared_endpoints:
                conflicts.append(f"{road_a}:{start_a}->{end_a} x {road_b}:{start_b}->{end_b}")
    return conflicts


def _road_building_conflicts(roads: list[dict[str, Any]], buildings: list[dict[str, Any]]) -> list[str]:
    building_polygons = [(building, _building_polygon(building)) for building in buildings]
    conflicts: list[str] = []
    for road in roads:
        points = road.get("points") or [road["from"], road["to"]]
        threshold = float(road.get("width_m", 4.0)) / 2 + 1.2
        for start, end in zip(points, points[1:]):
            road_segment = (tuple(start), tuple(end))
            for building, polygon in building_polygons:
                if _segment_polygon_distance(road_segment, polygon) < threshold:
                    conflicts.append(f"{road['id']} too close to {building['id']}")
    return conflicts


def _building_polygon(building: dict[str, Any]) -> list[tuple[float, float]]:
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


def _segment_polygon_distance(
    segment: tuple[tuple[float, float], tuple[float, float]],
    polygon: list[tuple[float, float]],
) -> float:
    start, end = segment
    edges = list(zip(polygon, polygon[1:] + polygon[:1]))
    if _point_in_polygon(start, polygon) or _point_in_polygon(end, polygon):
        return 0.0
    for edge_start, edge_end in edges:
        if _segments_touch_or_cross(start, end, edge_start, edge_end):
            return 0.0
    distances = [_point_to_segment_distance(point, start, end) for point in polygon]
    distances.extend(_point_to_segment_distance(point, edge_start, edge_end) for edge_start, edge_end in edges for point in [start, end])
    return min(distances)


def _point_in_polygon(point: tuple[float, float], polygon: list[tuple[float, float]]) -> bool:
    x, y = point
    inside = False
    previous_x, previous_y = polygon[-1]
    for current_x, current_y in polygon:
        if (current_y > y) != (previous_y > y):
            x_intersection = (previous_x - current_x) * (y - current_y) / (previous_y - current_y) + current_x
            if x < x_intersection:
                inside = not inside
        previous_x, previous_y = current_x, current_y
    return inside


def _point_to_polygon_distance(point: tuple[float, float], polygon: list[tuple[float, float]]) -> float:
    if _point_in_polygon(point, polygon):
        return 0.0
    edges = list(zip(polygon, polygon[1:] + polygon[:1]))
    return min(_point_to_segment_distance(point, start, end) for start, end in edges)


def _point_to_building_clearance(point: tuple[float, float], buildings: list[dict[str, Any]]) -> float:
    return min(_point_to_polygon_distance(point, _building_polygon(building)) for building in buildings)


def _point_to_road_clearance(point: tuple[float, float], roads: list[dict[str, Any]]) -> float:
    clearance = math.inf
    for road in roads:
        points = road.get("points") or [road["from"], road["to"]]
        half_width = float(road.get("width_m", 0)) / 2
        for start, end in zip(points, points[1:]):
            clearance = min(clearance, _point_to_segment_distance(point, tuple(start), tuple(end)) - half_width)
    return clearance


def _point_to_pad_clearance(point: tuple[float, float], pads: list[dict[str, Any]]) -> float:
    return min(math.hypot(point[0] - float(pad["x"]), point[1] - float(pad["y"])) for pad in pads)


def _landmark_anchor_points(landmarks: list[dict[str, Any]]) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []
    for landmark in landmarks:
        anchor = landmark.get("anchor")
        if anchor:
            points.append((float(anchor["x"]), float(anchor["y"])))
        elif landmark.get("type") not in {"park", "square", "operations"}:
            points.append((float(landmark["x"]), float(landmark["y"])))
    return points


def _point_to_nearest(point: tuple[float, float], targets: list[tuple[float, float]]) -> float:
    if not targets:
        return math.inf
    return min(math.hypot(point[0] - target[0], point[1] - target[1]) for target in targets)


def _point_to_segment_distance(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
) -> float:
    px, py = point
    sx, sy = start
    ex, ey = end
    dx = ex - sx
    dy = ey - sy
    if dx == 0 and dy == 0:
        return math.hypot(px - sx, py - sy)
    projection = max(0.0, min(1.0, ((px - sx) * dx + (py - sy) * dy) / (dx * dx + dy * dy)))
    nearest_x = sx + projection * dx
    nearest_y = sy + projection * dy
    return math.hypot(px - nearest_x, py - nearest_y)

    payload = client.post("/api/swarm/payload", json={"task": "take_photo", "member_id": "IHA-01"})
    assert payload.status_code == 200
    assert payload.json()["decision"]["accepted"] is True
    assert payload.json()["decision"]["payload_task"] == "take_photo"

    media = client.get("/api/swarm/media")
    assert media.status_code == 200
    assert media.json()[0]["task"] == "take_photo"

    boids = client.post("/api/command", json={"command": "Sürüyü Reynolds boid modunda çarpışmadan 8 adım hareket ettir"})
    assert boids.status_code == 200
    boid_body = boids.json()
    assert boid_body["intent"]["action"] == "swarm_run_boids"
    assert boid_body["swarm_decision"]["boid_metrics"]["model"] == "reynolds_1987_distributed_boids"

    reset = client.post("/api/reset")
    assert reset.status_code == 200
    assert reset.json()["altitude"] == 0

    logs = client.get("/api/logs")
    assert logs.status_code == 200
    assert isinstance(logs.json(), list)


def test_web_logs_are_bounded_and_tolerate_corrupt_lines(tmp_path: Path) -> None:
    (tmp_path / "command_log.jsonl").write_text(
        '{"id": "old"}\nnot-json\n{"id": "new"}\n',
        encoding="utf-8",
    )
    client = TestClient(create_app(config(tmp_path), parser_mode="rule"))

    response = client.get("/api/logs?limit=500")

    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == ["old", "new"]


def test_web_rejects_invalid_confirmation(tmp_path: Path) -> None:
    client = TestClient(create_app(config(tmp_path), parser_mode="rule"))

    response = client.post("/api/confirm/not-real")

    assert response.status_code == 404


def test_web_homepage_contains_hybrid_simulation_shell(tmp_path: Path) -> None:
    client = TestClient(create_app(config(tmp_path), parser_mode="rule"))

    response = client.get("/")

    assert response.status_code == 200
    html = response.text
    assert "İHA Görev Kontrol Masası" in html
    assert "Komut ve Rota Masası" in html
    assert "Saha rehberi" in html
    assert "Saha Hedefleri" in html
    assert "Komut seçili İHA" not in html
    assert "İlçe sahası · rota emniyeti" not in html
    assert "mapInfoSummary" not in html
    assert "mapLayerSummary" not in html
    assert "Sentetik" not in html
    assert "sentetik" not in html
    assert "Sistem durum şeridi" not in html
    assert 'id="connection"' not in html
    assert 'id="topMode"' not in html
    assert 'id="topBattery"' not in html
    assert 'id="statusLine"' not in html
    assert 'id="swarmGroupName"' in html
    assert 'id="swarmCreateGroup"' in html
    assert 'id="swarmGroupList"' in html
    assert "Grup oluştur" in html
    assert "Görevi analiz et" in html
    assert "Önizle" in html
    assert 'id="scene3d"' in html
    assert 'id="map2d"' in html
    assert "3B Konum" in html
    assert "Seçili İHA Telemetrisi" in html
    assert "ANA İHA BATARYASI" not in html
    assert 'id="vehicleBatteryMetric"' not in html
    assert "SEÇİLİ İHA BATARYASI" not in html
    assert "BATARYA" in html
    assert 'id="memberIdMetric"' in html
    assert "Emniyet Değerlendirmesi" in html
    assert "İHA Telemetri ve Seçim" in html
    assert "Aktif İHA Telemetrisi" not in html
    assert 'id="activeMemberTelemetry"' not in html
    assert 'id="swarmMembers"' in html
    assert "Araçlar ve Görev Atama" not in html
    assert "Faydalı Yük Görevleri" not in html
    assert "Seçim ve Liderlik" in html
    assert "Kamera kaydı" not in html
    assert "Boid akışı" not in html
    assert "Yollar" in html
    assert "Rota kontrolü" in html
    assert "Kanıt" not in html
    assert "Hassas alan" in html
    assert "Rota engeli" in html
    assert "Saha sınırları" not in html
    assert "Senaryo Rafı" not in html
    assert "Hazır görevler" not in html
    assert "Geofence" not in html
    assert "Operasyon Zaman Çizelgesi" not in html
    assert 'id="timeline"' not in html
    assert "Operasyon Kayıtları" in html
    assert "Mobil konsol sekmeleri" in html
    assert 'data-mobile-tab="field"' in html
    assert 'data-mobile-tab="telemetry"' in html
    assert "/static/app.js" in html

    app_js = client.get("/static/app.js")
    assert app_js.status_code == 200
    assert "İHA-0${slot" not in app_js.text
    assert "Nokta ${slot}'ya git" in app_js.text

    vendor = client.get("/static/vendor/three.module.min.js")
    assert vendor.status_code == 200

    favicon = client.get("/favicon.ico", follow_redirects=False)
    assert favicon.status_code in {307, 308}


def test_web_crisis_event_targets_requested_member(tmp_path: Path) -> None:
    client = TestClient(create_app(config(tmp_path), parser_mode="rule"))
    client.post("/api/swarm/reset", json={"size": 12})

    response = client.post(
        "/api/swarm/event",
        json={"event_type": "motor_fault", "member_id": "IHA-11"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["decision"]["affected_member_id"] == "IHA-11"
    affected = next(member for member in body["state"]["members"] if member["id"] == "IHA-11")
    assert affected["fault_type"] == "motor_fault"


def test_web_group_leader_fault_hands_over_within_own_team(tmp_path: Path) -> None:
    client = TestClient(create_app(config(tmp_path), parser_mode="rule"))
    client.post("/api/swarm/reset", json={"size": 12})
    group_response = client.post(
        "/api/swarm/groups",
        json={"name": "Echo", "member_ids": ["IHA-11", "IHA-12"], "leader_id": "IHA-11"},
    )
    assert group_response.status_code == 200

    response = client.post(
        "/api/swarm/event",
        json={"event_type": "motor_fault", "member_id": "IHA-11"},
    )

    assert response.status_code == 200
    body = response.json()
    handoff = body["decision"]["event"]["leadership_handoff"]
    assert handoff["affected_member_id"] == "IHA-11"
    assert handoff["successor_id"] == "IHA-12"
    assert handoff["group_name"] == "Echo"
    assert body["state"]["leader_id"] == "IHA-01"

    groups = client.get("/api/swarm/groups").json()
    echo = next(group for group in groups if group["name"] == "Echo")
    assert echo["leader_id"] == "IHA-12"
    assert echo["coordinator_id"] == "IHA-12"


def test_web_group_without_operational_successor_enters_safe_hold(tmp_path: Path) -> None:
    client = TestClient(create_app(config(tmp_path), parser_mode="rule"))
    client.post("/api/swarm/reset", json={"size": 12})
    group = client.post(
        "/api/swarm/groups",
        json={"name": "Echo", "member_ids": ["IHA-11", "IHA-12"], "leader_id": "IHA-11"},
    ).json()

    client.post("/api/swarm/event", json={"event_type": "motor_fault", "member_id": "IHA-12"})
    response = client.post("/api/swarm/event", json={"event_type": "motor_fault", "member_id": "IHA-11"})

    assert response.status_code == 200
    handoff = response.json()["decision"]["event"]["leadership_handoff"]
    assert handoff["continuity"] == "safe_hold"
    assert handoff["successor_id"] is None
    stored = next(item for item in client.get("/api/swarm/groups").json() if item["id"] == group["id"])
    assert stored["leader_id"] is None
    assert stored["coordinator_id"] is None


def test_web_upper_team_coordinator_fault_uses_current_child_team_leader(tmp_path: Path) -> None:
    client = TestClient(create_app(config(tmp_path), parser_mode="rule"))
    client.post("/api/swarm/reset", json={"size": 12})
    alpha = client.post(
        "/api/swarm/groups",
        json={"name": "Alfa", "member_ids": ["IHA-01", "IHA-02", "IHA-03"], "leader_id": "IHA-01"},
    ).json()
    bravo = client.post(
        "/api/swarm/groups",
        json={"name": "Bravo", "member_ids": ["IHA-04", "IHA-05", "IHA-06"], "leader_id": "IHA-04"},
    ).json()
    upper = client.post(
        "/api/swarm/groups",
        json={
            "name": "Saha-Üst",
            "member_ids": [],
            "leader_id": "IHA-04",
            "child_group_ids": [alpha["id"], bravo["id"]],
        },
    ).json()

    response = client.post("/api/swarm/event", json={"event_type": "motor_fault", "member_id": "IHA-04"})

    assert response.status_code == 200
    handoffs = response.json()["decision"]["event"]["leadership_handoff"]["handoffs"]
    assert any(item["group_name"] == "Bravo" and item["successor_id"] for item in handoffs)
    assert any(item["group_name"] == "Saha-Üst" and item["successor_id"] for item in handoffs)
    groups = {group["id"]: group for group in client.get("/api/swarm/groups").json()}
    assert groups[bravo["id"]]["leader_id"] != "IHA-04"
    assert groups[upper["id"]]["coordinator_id"] in {
        groups[alpha["id"]]["leader_id"],
        groups[bravo["id"]]["leader_id"],
    }
