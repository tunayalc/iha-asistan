from pathlib import Path
from dataclasses import replace

import pytest

from iha_pilot_asistani.config import AppConfig
from iha_pilot_asistani.contract import load_contract
from iha_pilot_asistani.defaults import DEFAULT_HOME_X, DEFAULT_HOME_Y
from iha_pilot_asistani.models import Action, CommandIntent, DecisionStatus, FormationType, LeaderStrategy, PayloadCapability, PayloadTaskType, SwarmEventType
from iha_pilot_asistani.swarm import SwarmController, build_default_swarm


def config(tmp_path: Path) -> AppConfig:
    return AppConfig(
        data_dir=tmp_path,
        openai_model="gpt-5.4-mini",
        max_altitude_m=120,
        max_distance_m=500,
        low_battery_percent=20,
        critical_battery_percent=10,
        certificate_dir=tmp_path / "certificates",
        swarm_size=7,
        swarm_seed=1234,
        swarm_profile="research_demo",
    )


def test_default_swarm_is_dynamic_and_has_one_leader() -> None:
    state = build_default_swarm(size=7, seed=1234, profile="research_demo")

    assert state.size == 7
    assert len(state.members) == 7
    assert sum(1 for member in state.members if member.is_leader) == 1
    assert state.leader_id == "IHA-01"
    assert state.formation.type == FormationType.V_SHAPE
    assert state.formation.behavior_mode == "ground_staging"
    assert state.members[0].x == DEFAULT_HOME_X
    assert state.members[0].y == DEFAULT_HOME_Y
    assert all(member.altitude == 0 for member in state.members)


def test_leader_strategy_selects_highest_battery(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    before = controller.reset(size=7)
    expected = max(before.members, key=lambda member: member.battery).id

    state, decision, _ = controller.apply(
        CommandIntent(action=Action.SWARM_SET_LEADER, leader_strategy=LeaderStrategy.HIGHEST_BATTERY)
    )

    assert decision.accepted is True
    assert state.leader_id == expected
    assert decision.strategy == LeaderStrategy.HIGHEST_BATTERY


def test_default_nine_leader_change_keeps_formation_safe(tmp_path: Path) -> None:
    cfg = replace(config(tmp_path), swarm_size=9, swarm_seed=20260626)
    controller = SwarmController(cfg, load_contract())
    before = controller.reset(size=9)
    expected = max(before.members, key=lambda member: member.battery).id

    state, decision, _ = controller.apply(
        CommandIntent(action=Action.SWARM_SET_LEADER, leader_strategy=LeaderStrategy.HIGHEST_BATTERY)
    )

    assert decision.accepted is True
    assert state.leader_id == expected
    assert state.formation.spacing_m <= before.formation.spacing_m
    assert not any(check.status.value == "failed" for check in decision.rule_checks)


def test_formation_spacing_rejects_unsafe_compression(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    controller.reset(size=7)

    _, decision, _ = controller.apply(
        CommandIntent(action=Action.SWARM_SET_FORMATION, formation=FormationType.GRID, spacing_m=2)
    )

    assert decision.accepted is False
    assert decision.status.value == "rejected"
    assert any(check.rule == "swarm.formation.spacing" for check in decision.rule_checks)


def test_distributed_boid_flow_keeps_separation_and_moves_independently(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    before = controller.reset(size=9)

    state, decision, response = controller.apply(CommandIntent(action=Action.SWARM_RUN_BOIDS, boid_ticks=12))

    moved = [
        abs(member.x - old.x) + abs(member.y - old.y) + abs(member.altitude - old.altitude)
        for member, old in zip(state.members, before.members)
    ]
    assert decision.accepted is True
    assert state.formation.type == FormationType.DISTRIBUTED_FLOCK
    assert state.formation.behavior_mode == "distributed_boids"
    assert state.boid_metrics["model"] == "reynolds_1987_distributed_boids"
    assert state.boid_metrics["min_separation_m"] >= state.formation.min_separation_m
    assert state.boid_metrics["complexity"] == "O(N^2), N=9"
    assert max(moved) > 1
    assert any(abs(member.bank_angle_deg) > 0 for member in state.members)
    assert "boid akışı" in response.lower()


def test_single_member_move_uses_current_position_without_changing_main_leader(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    before = controller.reset(size=7)
    before_snapshot = {member.id: (member.x, member.y, member.altitude, member.is_leader, member.battery) for member in before.members}
    start = next(member for member in before.members if member.id == "IHA-02")

    state1, decision1, _ = controller.apply(
        CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            target_member_ids=["IHA-02"],
            leader_id="IHA-02",
            x=0,
            y=20,
            target_altitude=10,
        )
    )
    moved1 = next(member for member in state1.members if member.id == "IHA-02")
    state2, decision2, _ = controller.apply(
        CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            target_member_ids=["IHA-02"],
            leader_id="IHA-02",
            x=0,
            y=30,
            target_altitude=10,
        )
    )
    moved2 = next(member for member in state2.members if member.id == "IHA-02")

    assert decision1.accepted is True
    assert decision2.accepted is True
    assert state1.leader_id == "IHA-01"
    assert state2.leader_id == "IHA-01"
    assert round(moved1.y - start.y, 1) == 20.0
    assert round(moved2.y - moved1.y, 1) == 30.0
    assert moved1.battery < start.battery
    assert moved2.battery < moved1.battery
    assert moved2.following_status == "solo_detached"
    assert moved2.role == "solo_actor"
    for member in state2.members:
        if member.id == "IHA-02":
            continue
        assert (member.x, member.y, member.altitude, member.is_leader, member.battery) == before_snapshot[member.id]


def test_group_move_rejects_projected_min_separation_violation(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    state = controller.reset(size=7)
    first = next(member for member in state.members if member.id == "IHA-01")
    second = next(member for member in state.members if member.id == "IHA-02")
    first.x = 10.0
    first.y = 10.0
    second.x = 10.5
    second.y = 10.0
    controller.store.save(state)
    before_snapshot = {member.id: (member.x, member.y, member.altitude) for member in state.members}

    after, decision, _ = controller.apply(
        CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            target_member_ids=["IHA-01", "IHA-02"],
            leader_id="IHA-01",
            x=5,
            y=0,
            target_altitude=10,
        )
    )

    assert decision.accepted is False
    assert decision.status.value == "rejected"
    assert any(
        check.rule == "swarm.selection.separation" and check.status.value == "failed"
        for check in decision.rule_checks
    )
    assert {member.id: (member.x, member.y, member.altitude) for member in after.members} == before_snapshot
    persisted = controller.state()
    assert {member.id: (member.x, member.y, member.altitude) for member in persisted.members} == before_snapshot


def test_selected_group_move_supports_absolute_member_target(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    controller.reset(size=7)
    target_x = DEFAULT_HOME_X + 18
    target_y = DEFAULT_HOME_Y + 12

    state, decision, response = controller.apply(
        CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            target_member_ids=["IHA-02"],
            leader_id="IHA-02",
            x=target_x,
            y=target_y,
            target_altitude=12,
            route_policy="absolute_target",
        )
    )
    moved = next(member for member in state.members if member.id == "IHA-02")

    assert decision.accepted is True
    assert state.leader_id == "IHA-01"
    assert moved.x == target_x
    assert moved.y == target_y
    assert moved.altitude == 12
    assert moved.following_status == "solo_detached"
    assert "mutlak hedef" in response.lower()


def test_selected_member_move_applies_commanded_speed_vector(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    before = controller.reset(size=7)
    start = next(member for member in before.members if member.id == "IHA-02")
    target_x = start.x + 24
    target_y = start.y

    state, decision, response = controller.apply(
        CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            target_member_ids=["IHA-02"],
            leader_id="IHA-02",
            x=target_x,
            y=target_y,
            target_altitude=12,
            speed_mps=2.0,
            route_policy="absolute_target",
        )
    )
    moved = next(member for member in state.members if member.id == "IHA-02")

    assert decision.accepted is True
    assert moved.x == target_x
    assert moved.y == target_y
    assert moved.battery < start.battery
    assert (moved.vx**2 + moved.vy**2) ** 0.5 == pytest.approx(2.0, abs=0.05)
    assert any(check.rule == "swarm.selection.speed" for check in decision.rule_checks)
    assert "2.0 m/sn" in response


def test_moving_member_auto_returns_home_when_battery_margin_would_be_lost(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    before = controller.reset(size=7)
    for member in before.members:
        if member.id == "IHA-02":
            member.battery = 8.0
    controller.store.save(before)
    start = next(member for member in before.members if member.id == "IHA-02")
    before_snapshot = {member.id: (member.x, member.y, member.altitude, member.battery) for member in before.members}

    state, decision, response = controller.apply(
        CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            target_member_ids=["IHA-02"],
            leader_id="IHA-02",
            x=start.x + 220,
            y=start.y,
            target_altitude=12,
            route_policy="absolute_target",
        )
    )
    moved = next(member for member in state.members if member.id == "IHA-02")

    assert decision.accepted is True
    assert moved.x == start.x
    assert moved.y == start.y
    assert moved.target_x == start.x
    assert moved.target_y == start.y
    assert moved.battery < start.battery
    assert moved.following_status == "battery_return_home"
    assert moved.role == "returning_home"
    assert "batarya koruması" in response.lower()
    assert any(check.rule == "swarm.battery.auto_return_home" for check in decision.rule_checks)
    for member in state.members:
        if member.id == "IHA-02":
            continue
        assert (member.x, member.y, member.altitude, member.battery) == before_snapshot[member.id]


def test_group_leader_auto_return_hands_off_to_backup_leader(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    before = controller.reset(size=7)
    for member in before.members:
        if member.id == "IHA-02":
            member.battery = 8.0
        if member.id == "IHA-03":
            member.battery = 84.0
            member.communication_quality = 0.96
            member.trust_score = 0.93
            member.task_load = 0.05
    controller.store.save(before)
    start_leader = next(member for member in before.members if member.id == "IHA-02")
    before_snapshot = {member.id: (member.x, member.y, member.altitude, member.battery) for member in before.members}

    state, decision, response = controller.apply(
        CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            target_member_ids=["IHA-02", "IHA-03", "IHA-04"],
            leader_id="IHA-02",
            x=start_leader.x + 220,
            y=start_leader.y,
            target_altitude=12,
            route_policy="absolute_target",
        )
    )

    returned = next(member for member in state.members if member.id == "IHA-02")
    backup = next(member for member in state.members if member.id == "IHA-03")
    teammate = next(member for member in state.members if member.id == "IHA-04")

    assert decision.accepted is True
    assert decision.previous_leader_id == "IHA-02"
    assert decision.leader_id == "IHA-03"
    assert state.leader_id == "IHA-03"
    assert returned.following_status == "battery_return_home"
    assert returned.role == "returning_home"
    assert returned.x == start_leader.x
    assert returned.y == start_leader.y
    assert backup.role == "leader"
    assert teammate.role == "task_member"
    assert (backup.x, backup.y, backup.altitude) != before_snapshot["IHA-03"][:3]
    assert (teammate.x, teammate.y, teammate.altitude) != before_snapshot["IHA-04"][:3]
    assert "yedek lider" in response.lower() or any(check.rule == "swarm.battery.leader_handoff" for check in decision.rule_checks)
    assert any(check.rule == "swarm.battery.leader_handoff.applied" for check in decision.rule_checks)


def test_depleted_member_cannot_receive_solo_move(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    before = controller.reset(size=7)
    for member in before.members:
        if member.id == "IHA-02":
            member.battery = 0.0
    controller.store.save(before)
    before_snapshot = {member.id: (member.x, member.y, member.altitude, member.battery) for member in before.members}

    state, decision, _ = controller.apply(
        CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            target_member_ids=["IHA-02"],
            leader_id="IHA-02",
            x=20,
            y=0,
            target_altitude=10,
        )
    )

    assert decision.accepted is False
    assert decision.status == DecisionStatus.REJECTED
    assert any(check.rule == "swarm.battery.energy_lock" for check in decision.rule_checks)
    assert {member.id: (member.x, member.y, member.altitude, member.battery) for member in state.members} == before_snapshot


def test_returning_member_is_excluded_while_team_continues(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    before = controller.reset(size=7)
    for member in before.members:
        if member.id == "IHA-02":
            member.role = "returning_home"
            member.following_status = "battery_return_home"
        if member.id == "IHA-03":
            member.battery = 90.0
    controller.store.save(before)
    before_snapshot = {member.id: (member.x, member.y, member.altitude, member.battery) for member in before.members}

    state, decision, _ = controller.apply(
        CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            target_member_ids=["IHA-02", "IHA-03", "IHA-04"],
            leader_id="IHA-02",
            x=30,
            y=0,
            target_altitude=10,
        )
    )
    members = {member.id: member for member in state.members}

    assert decision.accepted is True
    assert any(check.rule == "swarm.battery.energy_lock.excluded" for check in decision.rule_checks)
    assert (members["IHA-02"].x, members["IHA-02"].y, members["IHA-02"].altitude, members["IHA-02"].battery) == before_snapshot["IHA-02"]
    assert (members["IHA-03"].x, members["IHA-03"].y, members["IHA-03"].altitude) != before_snapshot["IHA-03"][:3]
    assert (members["IHA-04"].x, members["IHA-04"].y, members["IHA-04"].altitude) != before_snapshot["IHA-04"][:3]


def test_active_payload_is_stopped_when_member_auto_returns_home(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    before = controller.reset(size=7)
    for member in before.members:
        if member.id == "IHA-02":
            member.battery = 8.0
            member.payload.active_task = PayloadTaskType.START_RECORDING
            member.payload.camera.recording = True
            member.payload.capabilities = [PayloadCapability.CAMERA]
    controller.store.save(before)
    start = next(member for member in before.members if member.id == "IHA-02")

    state, decision, _ = controller.apply(
        CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            target_member_ids=["IHA-02"],
            leader_id="IHA-02",
            x=start.x + 220,
            y=start.y,
            target_altitude=12,
            route_policy="absolute_target",
        )
    )
    moved = next(member for member in state.members if member.id == "IHA-02")

    assert decision.accepted is True
    assert moved.role == "returning_home"
    assert moved.payload.active_task is None
    assert moved.payload.camera.recording is False
    assert moved.payload.media_log[0]["task"] == "energy_return_shutdown"


def test_returning_member_rejects_new_payload_task(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    before = controller.reset(size=7)
    for member in before.members:
        if member.id == "IHA-02":
            member.role = "returning_home"
            member.following_status = "battery_return_home"
            member.payload.capabilities = [PayloadCapability.CAMERA]
    controller.store.save(before)
    start_photo_count = next(member for member in before.members if member.id == "IHA-02").payload.camera.photo_count

    state, decision, _ = controller.apply(
        CommandIntent(
            action=Action.SWARM_PAYLOAD_TASK,
            payload_task=PayloadTaskType.TAKE_PHOTO,
            target_member_id="IHA-02",
        )
    )
    member = next(item for item in state.members if item.id == "IHA-02")

    assert decision.accepted is False
    assert any(check.rule == "swarm.payload.energy_lock" for check in decision.rule_checks)
    assert member.payload.camera.photo_count == start_photo_count


def test_selected_member_speed_is_capped_by_member_limit(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    before = controller.reset(size=7)
    start = next(member for member in before.members if member.id == "IHA-02")

    state, decision, _ = controller.apply(
        CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            target_member_ids=["IHA-02"],
            leader_id="IHA-02",
            x=start.x + 24,
            y=start.y,
            target_altitude=12,
            speed_mps=start.max_speed_mps + 10,
            route_policy="absolute_target",
        )
    )
    moved = next(member for member in state.members if member.id == "IHA-02")

    assert decision.accepted is True
    assert (moved.vx**2 + moved.vy**2) ** 0.5 == pytest.approx(start.max_speed_mps, abs=0.05)
    assert any(check.rule == "swarm.selection.speed" and check.status.value == "warning" for check in decision.rule_checks)


def test_selected_group_move_free_simulation_allows_high_altitude(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    controller.reset(size=7)

    state, decision, _ = controller.apply(
        CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            target_member_ids=["IHA-02"],
            leader_id="IHA-02",
            x=DEFAULT_HOME_X + 20,
            y=DEFAULT_HOME_Y + 10,
            target_altitude=45,
            route_policy="absolute_target",
        )
    )
    moved = next(member for member in state.members if member.id == "IHA-02")

    assert decision.accepted is True
    assert moved.altitude == 45
    assert not any(check.status.value == "failed" for check in decision.rule_checks)


def test_origin_area_mission_does_not_reset_swarm_size(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    controller.reset(size=10)

    state, decision, _ = controller.apply(
        CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            target_member_ids=["IHA-04"],
            leader_id="IHA-04",
            x=20,
            y=20,
            target_altitude=20,
            route_policy="absolute_target",
        )
    )
    loaded = controller.state()

    assert decision.accepted is True
    assert state.size == 10
    assert len(state.members) == 10
    assert loaded.size == 10
    assert len(loaded.members) == 10
    assert loaded.leader_id == "IHA-01"


def test_sequence_split_detaches_every_member(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    before = controller.reset(size=7)

    state, decision, response = controller.apply(CommandIntent(action=Action.SWARM_SEQUENCE_SPLIT, spacing_m=10))

    assert decision.accepted is True
    assert state.formation.behavior_mode == "solo_sequence"
    assert {member.following_status for member in state.members} == {"solo_detached"}
    assert all(member.y > old.y for member, old in zip(state.members, before.members))
    assert "yalnız" in response


def test_event_generation_is_deterministic_for_same_seed(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    controller.reset(size=7)
    first_state, first_decision, _ = controller.apply(
        CommandIntent(action=Action.SWARM_SIMULATE_EVENT, event_type=SwarmEventType.WIND_CELL)
    )

    controller.reset(size=7)
    second_state, second_decision, _ = controller.apply(
        CommandIntent(action=Action.SWARM_SIMULATE_EVENT, event_type=SwarmEventType.WIND_CELL)
    )

    assert first_decision.event is not None
    assert second_decision.event is not None
    assert first_decision.event.x == second_decision.event.x
    assert first_decision.event.y == second_decision.event.y
    assert first_state.events[0].id == second_state.events[0].id


def test_payload_recording_updates_leader_camera(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    controller.reset(size=7)

    state, decision, response = controller.apply(
        CommandIntent(action=Action.SWARM_PAYLOAD_TASK, payload_task=PayloadTaskType.START_RECORDING)
    )
    leader = next(member for member in state.members if member.id == state.leader_id)

    assert decision.accepted is True
    assert decision.affected_member_id == state.leader_id
    assert leader.payload.camera.recording is True
    assert leader.payload.active_task == PayloadTaskType.START_RECORDING
    assert leader.payload.media_log[0]["task"] == "start_recording"
    assert "payload" in response.lower()


def test_payload_mapping_selects_mapping_capable_member(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    controller.reset(size=7)

    state, decision, _ = controller.apply(
        CommandIntent(
            action=Action.SWARM_PAYLOAD_TASK,
            payload_task=PayloadTaskType.MAPPING_SURVEY,
            target_sector="sector-bravo",
        )
    )
    member = next(item for item in state.members if item.id == decision.affected_member_id)

    assert decision.accepted is True
    assert member.payload.coverage.mode == "mapping"
    assert member.payload.coverage.last_sector == "sector-bravo"
    assert member.payload.coverage.coverage_percent > 0


def test_payload_allows_any_member_to_receive_supported_task(tmp_path: Path) -> None:
    controller = SwarmController(config(tmp_path), load_contract())
    controller.reset(size=7)

    state, decision, _ = controller.apply(
        CommandIntent(
            action=Action.SWARM_PAYLOAD_TASK,
            payload_task=PayloadTaskType.CARGO_DELIVERY,
            target_member_id="IHA-02",
        )
    )
    member = next(item for item in state.members if item.id == "IHA-02")

    assert decision.accepted is True
    assert decision.affected_member_id == "IHA-02"
    assert member.payload.cargo_mass_kg > 0
