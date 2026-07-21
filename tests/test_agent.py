import hashlib
import json
from pathlib import Path

import pytest

from iha_pilot_asistani.actor_selector import select_actor_by_descriptor
from iha_pilot_asistani.agent import PilotAssistant
from iha_pilot_asistani.config import AppConfig
from iha_pilot_asistani.contract import SafetyContract
from iha_pilot_asistani.defaults import DEFAULT_HOME_X, DEFAULT_HOME_Y
from iha_pilot_asistani.models import Action, CommandIntent, DecisionStatus, MissionStep, PayloadCapability, PayloadTaskType, Telemetry
from iha_pilot_asistani.parser import ParserError, RuleBasedParser, TARGET_REFERENCES
from iha_pilot_asistani.replay import replay_certificate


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


def test_agent_executes_safe_command_without_confirmation(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    result = assistant.process("10 metreye kalk.")

    assert result.intent.action == Action.TAKEOFF
    assert result.decisions[0].allowed is True
    assert result.status == DecisionStatus.ACCEPTED
    assert result.after.x == DEFAULT_HOME_X
    assert result.after.y == DEFAULT_HOME_Y
    assert result.after.in_air is True
    assert result.after.mode == "HOVER"
    assert result.after.altitude == 10
    assert result.confirmation_id is None
    assert result.log_id != "pending"
    assert (tmp_path / "command_log.jsonl").exists()
    assert result.certificate_path
    assert Path(result.certificate_path).exists()


def test_agent_preview_does_not_mutate_state_or_pending_confirmations(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    preview = assistant.preview("10 metreye kalk")

    assert preview.status == DecisionStatus.ACCEPTED
    assert preview.requires_confirmation is False
    assert preview.projected_after.altitude == 10
    assert assistant.telemetry() == Telemetry()
    assert not (tmp_path / "command_log.jsonl").exists()
    assert not (tmp_path / "pending_confirmations.json").exists()
    assert preview.energy_estimate.feasibility.value == "sufficient"
    assert preview.synthetic_risk.risk_class.value == "synthetic_low"


def test_selected_swarm_takeoff_is_vertical_and_preserves_each_member_xy(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.reset_swarm(size=3)
    starts = {member.id: (member.x, member.y) for member in before.members[:2]}

    result = assistant.process(
        "10 metre kalk",
        selected_member_ids=["IHA-01", "IHA-02"],
        selection_leader_id="IHA-01",
    )

    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.SWARM_MOVE_GROUP
    assert "vertical_takeoff" in result.intent.route_policy
    members = {member.id: member for member in result.swarm_state.members}
    for member_id, (x, y) in starts.items():
        assert (members[member_id].x, members[member_id].y) == (x, y)
        assert members[member_id].altitude == 10
        assert members[member_id].following_status == "vertical_takeoff"
    assert members["IHA-03"].altitude == 0


def test_agent_rejects_unsafe_command(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    result = assistant.process("100000 metreye çık.")

    assert result.intent.action == Action.TAKEOFF
    assert result.decisions[0].allowed is False
    assert result.status == DecisionStatus.REJECTED
    assert result.after == Telemetry()


def test_agent_executes_safe_mission_without_confirmation(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    result = assistant.process("10 metreye kalk, 20 20 20 noktasına git, durum bildir, eve dön.")

    assert result.intent.action == Action.MISSION_PLAN
    assert all(decision.allowed for decision in result.decisions)
    assert result.status == DecisionStatus.ACCEPTED
    assert result.confirmation_id is None
    assert result.after.x == DEFAULT_HOME_X
    assert result.after.y == DEFAULT_HOME_Y
    assert result.after.in_air is True
    assert result.after.mode == "RTH"


def test_agent_executes_relative_mission_with_policy_phrase(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    result = assistant.process(
        "10 metreye kalk 20 metre düz 30 metre de sağa git "
        "ve eğer ev varsa evin tepesne uç sadece lider iha gittisn"
    )

    assert result.intent.action == Action.MISSION_PLAN
    assert result.status == DecisionStatus.ACCEPTED
    assert result.confirmation_id is None
    assert result.after.x == DEFAULT_HOME_X + 30
    assert result.after.y == DEFAULT_HOME_Y + 20
    assert result.after.altitude >= 10
    assert result.after.in_air is True
    assert result.after.target_x == DEFAULT_HOME_X + 30
    assert result.after.target_y == DEFAULT_HOME_Y + 20


@pytest.mark.parametrize(
    ("command", "expected_x", "expected_y"),
    [
        ("40 metre sağa ilerle", DEFAULT_HOME_X + 40, DEFAULT_HOME_Y),
        ("20 metre düz ilerle", DEFAULT_HOME_X, DEFAULT_HOME_Y + 20),
        ("30 metre geri git", DEFAULT_HOME_X, DEFAULT_HOME_Y - 30),
        ("10 metreye kalk, 20 metre ileri git", DEFAULT_HOME_X, DEFAULT_HOME_Y + 20),
        ("10 metreye kalk sonra -120 -100 noktasına git", -120, -100),
        ("-120 -100 noktasına git", -120, -100),
        ("binalara çarpmayacak kadar yüksel ve 40 metre sağa ilerle", DEFAULT_HOME_X + 40, DEFAULT_HOME_Y),
        ("yasak bölge varsa girmeden -70 70 10 noktasına git", -70, 70),
    ],
)
def test_agent_accepts_safe_operational_commands_without_false_reject(
    tmp_path: Path,
    command: str,
    expected_x: float,
    expected_y: float,
) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    result = assistant.process(command)
    failed_rules = [
        check.rule
        for decision in result.decisions
        for check in decision.rule_checks
        if check.status.value == "failed"
    ]

    assert result.status == DecisionStatus.ACCEPTED
    assert failed_rules == []
    assert result.after.x == expected_x
    assert result.after.y == expected_y
    assert result.after.altitude > 0
    assert result.after.in_air is True


def test_agent_repeated_takeoff_is_altitude_update_not_false_reject(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    first = assistant.process("10 metreye kalk")
    second = assistant.process("10 metreye kalk 20 metre ileri git")

    assert first.status == DecisionStatus.ACCEPTED
    assert second.status == DecisionStatus.ACCEPTED
    assert second.after.x == DEFAULT_HOME_X
    assert second.after.y == DEFAULT_HOME_Y + 20
    assert second.after.altitude == 10


def test_agent_assigns_multiple_selected_members_to_map_targets(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    result = assistant.process(
        "birine buraya birine şuraya git",
        selected_member_ids=["IHA-01", "IHA-02"],
        selection_leader_id="IHA-01",
        map_targets={
            "A": {"x": DEFAULT_HOME_X + 18, "y": DEFAULT_HOME_Y + 8, "altitude": 12},
            "B": {"x": DEFAULT_HOME_X + 28, "y": DEFAULT_HOME_Y + 12, "altitude": 14},
        },
    )

    assert result.intent.action == Action.MISSION_PLAN
    assert result.status == DecisionStatus.ACCEPTED
    assert [step.target_member_ids for step in result.intent.steps] == [["IHA-01"], ["IHA-02"]]
    assert [step.x for step in result.intent.steps] == [DEFAULT_HOME_X + 18, DEFAULT_HOME_X + 28]
    assert [step.y for step in result.intent.steps] == [DEFAULT_HOME_Y + 8, DEFAULT_HOME_Y + 12]
    assert result.swarm_state is not None
    members = {member.id: member for member in result.swarm_state.members}
    assert members["IHA-01"].x == DEFAULT_HOME_X + 18
    assert members["IHA-02"].x == DEFAULT_HOME_X + 28


def test_agent_assigns_explicit_members_to_named_map_targets(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    result = assistant.process(
        "İHA-03 Nokta A'ya git, İHA-04 Nokta B'ye git",
        map_targets={
            "A": {"x": DEFAULT_HOME_X + 12, "y": DEFAULT_HOME_Y + 6, "altitude": 11},
            "B": {"x": DEFAULT_HOME_X + 24, "y": DEFAULT_HOME_Y + 10, "altitude": 13},
        },
    )

    assert result.intent.action == Action.MISSION_PLAN
    assert result.status == DecisionStatus.ACCEPTED
    assert [step.target_member_ids for step in result.intent.steps] == [["IHA-03"], ["IHA-04"]]
    assert [step.target_altitude for step in result.intent.steps] == [11, 13]
    assert result.swarm_state is not None
    members = {member.id: member for member in result.swarm_state.members}
    assert members["IHA-03"].x == DEFAULT_HOME_X + 12
    assert members["IHA-04"].x == DEFAULT_HOME_X + 24


def test_agent_keeps_named_member_landmark_assignments_without_separate_keyword(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_positions = {member.id: (member.x, member.y, member.altitude) for member in before.members}

    result = assistant.process(
        "İHA-01 Batı koruluğuna, İHA-02 Doğu spor alanına saniyede 4 metre hızla gitsin.",
        selected_member_ids=["IHA-01", "IHA-02"],
        selection_leader_id="IHA-01",
    )

    west = TARGET_REFERENCES["lm-west-woodland"]
    east = TARGET_REFERENCES["lm-east-sports"]
    assert result.intent.action == Action.MISSION_PLAN
    assert result.status == DecisionStatus.ACCEPTED
    assert [step.target_member_ids for step in result.intent.steps] == [["IHA-01"], ["IHA-02"]]
    assert [step.target_ref for step in result.intent.steps] == ["lm-west-woodland", "lm-east-sports"]
    assert [step.speed_mps for step in result.intent.steps] == [4, 4]
    assert result.swarm_state is not None
    members = {member.id: member for member in result.swarm_state.members}
    assert (members["IHA-01"].x, members["IHA-01"].y) == (west["x"], west["y"])
    assert (members["IHA-02"].x, members["IHA-02"].y) == (east["x"], east["y"])
    assert (members["IHA-03"].x, members["IHA-03"].y, members["IHA-03"].altitude) == before_positions["IHA-03"]


def test_agent_requires_confirmation_before_swarm_member_enters_sensitive_landmark(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_positions = {member.id: (member.x, member.y, member.altitude, member.battery) for member in before.members}

    pending = assistant.process(
        "İHA-04 Klinik Birimine git.",
        selected_member_ids=["IHA-04"],
        selection_leader_id="IHA-04",
    )

    assert pending.status == DecisionStatus.NEEDS_CONFIRMATION
    assert pending.confirmation_id is not None
    assert "hassas bölge" in pending.response.casefold()
    assert pending.swarm_state is not None
    unchanged = {member.id: (member.x, member.y, member.altitude, member.battery) for member in pending.swarm_state.members}
    assert unchanged == before_positions

    confirmed = assistant.confirm(pending.confirmation_id)
    assert confirmed.status == DecisionStatus.ACCEPTED
    assert confirmed.swarm_state is not None
    members = {member.id: member for member in confirmed.swarm_state.members}
    assert (members["IHA-04"].x, members["IHA-04"].y) == (96.0, 8.0)
    assert (members["IHA-03"].x, members["IHA-03"].y, members["IHA-03"].altitude, members["IHA-03"].battery) == before_positions["IHA-03"]


def test_agent_does_not_auto_assign_map_targets_without_actor_context(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_positions = {member.id: (member.x, member.y, member.altitude) for member in before.members}

    result = assistant.process(
        "Nokta A'ya git",
        map_targets={"A": {"x": DEFAULT_HOME_X + 12, "y": DEFAULT_HOME_Y + 6, "altitude": 11}},
    )

    assert result.status == DecisionStatus.REJECTED
    assert result.intent.action == Action.CLARIFICATION_NEEDED
    assert "önce bir İHA veya görev grubu seçilmelidir" in result.response
    after = assistant.swarm_state()
    assert {member.id: (member.x, member.y, member.altitude) for member in after.members} == before_positions


def test_agent_sends_selected_member_to_market_target(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    market = TARGET_REFERENCES["lm-market"]

    result = assistant.process(
        "markete git",
        selected_member_ids=["IHA-02"],
        selection_leader_id="IHA-02",
    )

    assert result.intent.action == Action.SWARM_MOVE_GROUP
    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.target_member_ids == ["IHA-02"]
    assert result.swarm_state is not None
    members = {member.id: member for member in result.swarm_state.members}
    assert members["IHA-02"].x == market["x"]
    assert members["IHA-02"].y == market["y"]
    assert members["IHA-02"].target_x == market["x"]
    assert members["IHA-02"].target_y == market["y"]


def test_agent_sends_highest_battery_member_to_named_green_target_without_selected_group_bleed(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    target = TARGET_REFERENCES["lm-west-woodland"]
    expected = max(
        before.members,
        key=lambda member: (
            member.battery,
            member.trust_score,
            member.communication_quality,
            -member.task_load,
            member.id,
        ),
    )
    before_positions = {member.id: (member.x, member.y, member.altitude) for member in before.members}

    result = assistant.process(
        "en fazla şarja sahip olan iha batı koruluğuna gitsin",
        selected_member_ids=[f"IHA-{index:02d}" for index in range(1, 10)],
        selection_leader_id="IHA-04",
    )

    assert result.intent.action == Action.SWARM_MOVE_GROUP
    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.target_ref == "lm-west-woodland"
    assert result.intent.target_member_ids == [expected.id]
    assert result.intent.leader_id == expected.id
    assert result.intent.x == target["x"]
    assert result.intent.y == target["y"]
    assert "descriptor_selected" in result.intent.route_policy
    assert result.swarm_state is not None
    members = {member.id: member for member in result.swarm_state.members}
    assert members[expected.id].x == target["x"]
    assert members[expected.id].y == target["y"]
    for member_id, position in before_positions.items():
        if member_id == expected.id:
            continue
        assert (members[member_id].x, members[member_id].y, members[member_id].altitude) == position


@pytest.mark.parametrize(
    "command",
    [
        "şarjı en fazla olan batı koruluğuna gitsin",
        "en çok şarjı olan İHA batı koruluğuna gitsin",
        "şarj seviyesi en yüksek olan drone batı koruluğuna gitsin",
        "pil oranı en iyi olan batı koruluğuna gitsin",
        "enerjisi en dolu olan İHA batı koruluğuna gitsin",
        "en yüksek bataryalı drone batı koruluğuna gitsin",
        "en uzun uçabilecek İHA batı koruluğuna gitsin",
        "aküsü en sağlam olan batı koruluğuna gitsin",
        "en az enerji harcamış drone batı koruluğuna gitsin",
        "menzili en uzun olan İHA batı koruluğuna gitsin",
        "gücü yerinde olan batı koruluğuna gitsin",
    ],
)
def test_agent_sends_highest_charge_variants_to_named_green_target(tmp_path: Path, command: str) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    target = TARGET_REFERENCES["lm-west-woodland"]
    expected = max(
        before.members,
        key=lambda member: (
            member.battery,
            member.trust_score,
            member.communication_quality,
            -member.task_load,
            member.id,
        ),
    )
    before_positions = {member.id: (member.x, member.y, member.altitude) for member in before.members}

    result = assistant.process(
        command,
        selected_member_ids=[f"IHA-{index:02d}" for index in range(1, 10)],
        selection_leader_id="IHA-04",
    )

    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.SWARM_MOVE_GROUP
    assert result.intent.target_ref == "lm-west-woodland"
    assert result.intent.target_member_ids == [expected.id]
    assert result.intent.leader_id == expected.id
    assert result.intent.x == target["x"]
    assert result.intent.y == target["y"]
    assert "descriptor_selected" in result.intent.route_policy
    assert result.swarm_state is not None
    members = {member.id: member for member in result.swarm_state.members}
    assert members[expected.id].x == target["x"]
    assert members[expected.id].y == target["y"]
    for member_id, position in before_positions.items():
        if member_id == expected.id:
            continue
        assert (members[member_id].x, members[member_id].y, members[member_id].altitude) == position


@pytest.mark.parametrize(
    ("command", "descriptor"),
    [
        ("ağı en iyi olan markete gitsin", "communication"),
        ("sensörü en geniş İHA markete gitsin", "sensor"),
        ("en hızlı İHA markete gitsin", "speed"),
        ("riski en düşük olan markete gitsin", "risk"),
        ("en güvenilir İHA markete gitsin", "trust"),
        ("en boşta olan İHA markete gitsin", "load"),
        ("hedefe en yakın İHA markete gitsin", "closest"),
        ("En yakın İHA markete gitsin", "closest"),
    ],
)
def test_agent_selects_single_actor_by_general_descriptor(tmp_path: Path, command: str, descriptor: str) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    target = TARGET_REFERENCES["lm-market"]
    selection = select_actor_by_descriptor(command, before, target_x=target["x"], target_y=target["y"])
    assert selection is not None
    before_positions = {member.id: (member.x, member.y, member.altitude) for member in before.members}

    result = assistant.process(command)

    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.SWARM_MOVE_GROUP
    assert result.intent.target_member_ids == [selection.member.id]
    assert result.intent.leader_id == selection.member.id
    assert result.actor_scope.scope_source == "descriptor"
    assert result.actor_scope.selection_evidence["descriptor"] == descriptor
    assert result.actor_scope.selection_evidence["selected_member_id"] == selection.member.id
    assert result.swarm_state is not None
    members = {member.id: member for member in result.swarm_state.members}
    assert members[selection.member.id].x == target["x"]
    assert members[selection.member.id].y == target["y"]
    for member_id, position in before_positions.items():
        if member_id == selection.member.id:
            continue
        assert (members[member_id].x, members[member_id].y, members[member_id].altitude) == position


def test_agent_descriptor_selection_respects_selected_group_pool(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    target = TARGET_REFERENCES["lm-market"]
    selected = ["IHA-01", "IHA-02"]
    selection = select_actor_by_descriptor(
        "ağı en iyi olan markete gitsin",
        before,
        candidate_ids=selected,
        target_x=target["x"],
        target_y=target["y"],
    )
    assert selection is not None

    result = assistant.process(
        "ağı en iyi olan markete gitsin",
        selected_member_ids=selected,
        selection_leader_id="IHA-01",
    )

    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.target_member_ids == [selection.member.id]
    assert set(result.actor_scope.selection_evidence["candidate_ids"]) == set(selected)
    assert result.actor_scope.selection_evidence["pool_source"] == "selected_members"


def test_agent_explicit_member_overrides_descriptor_selection(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    target = TARGET_REFERENCES["lm-market"]

    result = assistant.process(
        "İHA-02 ağı en iyi olan markete gitsin",
        selected_member_ids=["IHA-02", "IHA-03"],
        selection_leader_id="IHA-02",
    )

    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.SWARM_MOVE_GROUP
    assert result.intent.target_member_ids == ["IHA-02"]
    assert result.actor_scope.selection_evidence == {}
    assert result.swarm_state is not None
    member = next(item for item in result.swarm_state.members if item.id == "IHA-02")
    assert member.x == target["x"]
    assert member.y == target["y"]


def test_agent_descriptor_binds_payload_to_capable_member(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    selection = select_actor_by_descriptor(
        "kameralı İHA fotoğraf çek",
        before,
        payload_capability=PayloadCapability.CAMERA,
    )
    assert selection is not None

    result = assistant.process("kameralı İHA fotoğraf çek")

    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.SWARM_PAYLOAD_TASK
    assert result.intent.target_member_id == selection.member.id
    assert result.actor_scope.selection_evidence["descriptor"] == "payload_camera"
    assert result.swarm_state is not None
    member = next(item for item in result.swarm_state.members if item.id == selection.member.id)
    assert member.payload.camera.photo_count == 1


def test_agent_descriptor_sets_leader_by_non_energy_parameter(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    selection = select_actor_by_descriptor("riski en düşük olan lider olsun", before)
    assert selection is not None

    result = assistant.process("riski en düşük olan lider olsun")

    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.SWARM_SET_LEADER
    assert result.intent.leader_id == selection.member.id
    assert result.swarm_state is not None
    assert result.swarm_state.leader_id == selection.member.id
    assert result.actor_scope.selection_evidence["descriptor"] == "risk"


def test_agent_descriptor_preserves_same_actor_across_mission_plan(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    target = TARGET_REFERENCES["lm-market"]
    selection = select_actor_by_descriptor("sensörü en geniş İHA markete git ve fotoğraf çek", before, target_x=target["x"], target_y=target["y"])
    assert selection is not None

    result = assistant.process("sensörü en geniş İHA markete git ve fotoğraf çek")

    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.MISSION_PLAN
    assert result.intent.steps[0].target_member_ids == [selection.member.id]
    assert result.intent.steps[1].target_member_id == selection.member.id
    assert result.actor_scope.selection_evidence["descriptor"] == "sensor"
    assert result.swarm_state is not None
    member = next(item for item in result.swarm_state.members if item.id == selection.member.id)
    assert member.x == target["x"]
    assert member.y == target["y"]
    assert member.payload.camera.photo_count == 1


def test_agent_rejects_unknown_generic_actor_descriptor(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    result = assistant.process("en iyi İHA markete gitsin")

    assert result.status == DecisionStatus.REJECTED
    assert result.intent.action == Action.CLARIFICATION_NEEDED
    assert "Hangi parametreye göre" in result.response


def test_agent_explicit_member_move_overrides_ui_selection_and_keeps_others_fixed(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_snapshot = {member.id: (member.x, member.y, member.altitude, member.is_leader) for member in before.members}

    result = assistant.process(
        "İHA-03 sağa 20 metre git",
        selected_member_ids=["IHA-01", "IHA-02", "IHA-03", "IHA-04"],
        selection_leader_id="IHA-01",
    )

    assert result.intent.action == Action.SWARM_MOVE_GROUP
    assert result.intent.target_member_ids == ["IHA-03"]
    assert result.status == DecisionStatus.ACCEPTED
    assert result.swarm_state is not None
    assert result.swarm_state.leader_id == before.leader_id
    members = {member.id: member for member in result.swarm_state.members}
    assert members["IHA-03"].x == before_snapshot["IHA-03"][0] + 20
    assert members["IHA-03"].y == before_snapshot["IHA-03"][1]
    assert members["IHA-03"].following_status == "solo_detached"
    for member_id, snapshot in before_snapshot.items():
        if member_id == "IHA-03":
            continue
        assert (members[member_id].x, members[member_id].y, members[member_id].altitude, members[member_id].is_leader) == snapshot


def test_agent_sends_team_leader_and_remaining_members_to_distinct_targets(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    selected = ["IHA-01", "IHA-02", "IHA-03", "IHA-04"]

    result = assistant.process(
        "10 metreye kalk takım lideri Batı Koruluğu'na gitsin diğer İHA'lar Doğu Spor Alanı'na gitsin",
        selected_member_ids=selected,
        selection_leader_id="IHA-02",
    )

    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.MISSION_PLAN
    assert result.intent.steps[0].target_member_ids == selected
    assert "vertical_takeoff" in (result.intent.steps[0].route_policy or "").split()
    assert result.intent.steps[1].target_member_ids == ["IHA-02"]
    assert result.intent.steps[1].target_ref == "lm-west-woodland"
    assert result.intent.steps[2].target_member_ids == ["IHA-01", "IHA-03", "IHA-04"]
    assert result.intent.steps[2].target_ref == "lm-east-sports"
    assert result.swarm_state is not None
    members = {member.id: member for member in result.swarm_state.members}
    assert (members["IHA-02"].x, members["IHA-02"].y) == (
        TARGET_REFERENCES["lm-west-woodland"]["x"],
        TARGET_REFERENCES["lm-west-woodland"]["y"],
    )
    for member_id in ["IHA-01", "IHA-03", "IHA-04"]:
        assert (members[member_id].x, members[member_id].y) != (
            TARGET_REFERENCES["lm-west-woodland"]["x"],
            TARGET_REFERENCES["lm-west-woodland"]["y"],
        )


def test_agent_keeps_explicit_leader_and_remaining_split_without_ui_selection(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    preview = assistant.preview(
        "10 metreye kalk, takım lideri Batı Koruluğu'na gitsin; diğer İHA'lar Doğu Spor Alanı'na gitsin"
    )

    assert preview.status == DecisionStatus.ACCEPTED
    assert preview.intent.action == Action.MISSION_PLAN
    assert preview.intent.steps[1].target_member_ids == ["IHA-01"]
    assert preview.intent.steps[1].target_ref == "lm-west-woodland"
    assert preview.intent.steps[2].target_member_ids == [f"IHA-{index:02d}" for index in range(2, 11)]
    assert preview.intent.steps[2].target_ref == "lm-east-sports"


def test_agent_requires_at_least_two_selected_members_for_leader_and_remaining_team_command(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    preview = assistant.preview(
        "10 metreye kalk takım lideri Batı Koruluğu'na gitsin diğer İHA'lar Doğu Spor Alanı'na gitsin",
        selected_member_ids=["IHA-02"],
        selection_leader_id="IHA-02",
    )

    assert preview.status == DecisionStatus.REJECTED
    assert preview.intent.action == Action.CLARIFICATION_NEEDED
    assert "en az iki İHA" in preview.response


def test_swarm_move_certificate_replay_matches_swarm_state(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    result = assistant.process(
        "İHA-03 sağa 20 metre git",
        selected_member_ids=["IHA-03"],
        selection_leader_id="IHA-03",
    )
    assert result.status == DecisionStatus.ACCEPTED
    assert result.certificate_path
    certificate = json.loads(Path(result.certificate_path).read_text(encoding="utf-8"))

    replay = replay_certificate(certificate, active_contract=assistant.safety.contract)

    assert certificate["swarm"]["before"] is not None
    assert replay.match is True
    assert replay.historical_match is True
    assert replay.current_contract_match is True
    assert replay.original["swarm_state"] == replay.replayed["swarm_state"]


def test_replay_separates_historical_match_from_current_contract_match(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    result = assistant.process("10 metreye kalk")
    assert result.status == DecisionStatus.ACCEPTED
    assert result.certificate_path
    certificate = json.loads(Path(result.certificate_path).read_text(encoding="utf-8"))
    tighter_snapshot = json.loads(json.dumps(certificate["safety_contract"]["snapshot"]))
    tighter_snapshot["limits"]["max_altitude_m"] = 5
    tighter_contract = SafetyContract.model_validate(tighter_snapshot)

    replay = replay_certificate(certificate, active_contract=tighter_contract)

    assert replay.match is True
    assert replay.historical_match is True
    assert replay.current_contract_match is False
    assert "rules" in replay.current_contract_differences or "status" in replay.current_contract_differences


def test_agent_rejects_explicit_member_that_is_not_selected(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_snapshot = {member.id: (member.x, member.y, member.altitude, member.is_leader) for member in before.members}
    command_log_file = tmp_path / "command_log.jsonl"
    pending_file = tmp_path / "pending_confirmations.json"
    certificate_dir = tmp_path / "certificates"

    result = assistant.process(
        "İHA-03 sağa 20 metre git",
        selected_member_ids=["IHA-01", "IHA-02"],
        selection_leader_id="IHA-01",
    )
    after = assistant.swarm_state()
    after_snapshot = {member.id: (member.x, member.y, member.altitude, member.is_leader) for member in after.members}

    assert result.intent.action == Action.REJECT
    assert result.status == DecisionStatus.REJECTED
    assert "belirtilen İHA seçilmedi: IHA-03" in result.response
    assert after.leader_id == before.leader_id
    assert after_snapshot == before_snapshot
    assert result.log_id == "not_logged"
    assert result.certificate_path is None
    assert not command_log_file.exists()
    assert not pending_file.exists()
    assert not certificate_dir.exists()


def test_agent_rejected_command_does_not_touch_existing_operational_files(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    accepted = assistant.process("10 metreye kalk")

    assert accepted.status == DecisionStatus.ACCEPTED
    tracked_files = [
        tmp_path / "state.json",
        tmp_path / "command_log.jsonl",
        *sorted((tmp_path / "certificates").glob("*.json")),
    ]
    before_hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in tracked_files}
    before_certificates = sorted(path.name for path in (tmp_path / "certificates").glob("*.json"))

    rejected = assistant.process(
        "İHA-03 sağa 20 metre git",
        selected_member_ids=["IHA-01", "IHA-02"],
        selection_leader_id="IHA-01",
    )

    after_hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in tracked_files}
    after_certificates = sorted(path.name for path in (tmp_path / "certificates").glob("*.json"))
    assert rejected.status == DecisionStatus.REJECTED
    assert rejected.log_id == "not_logged"
    assert rejected.certificate_path is None
    assert after_hashes == before_hashes
    assert after_certificates == before_certificates
    assert not (tmp_path / "swarm_state.json").exists()
    assert not (tmp_path / "pending_confirmations.json").exists()


def test_agent_rejects_unknown_explicit_member_without_wrapping(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_snapshot = {member.id: (member.x, member.y, member.altitude, member.is_leader) for member in before.members}
    state_file = tmp_path / "state.json"
    swarm_state_file = tmp_path / "swarm_state.json"
    command_log_file = tmp_path / "command_log.jsonl"
    pending_file = tmp_path / "pending_confirmations.json"
    certificate_dir = tmp_path / "certificates"
    assert not state_file.exists()
    assert not swarm_state_file.exists()

    result = assistant.process("İHA-11 sağa 20 metre git")
    after = assistant.swarm_state()
    after_snapshot = {member.id: (member.x, member.y, member.altitude, member.is_leader) for member in after.members}

    assert result.intent.action == Action.REJECT
    assert result.status == DecisionStatus.REJECTED
    assert "sürüde bulunmayan İHA: IHA-11" in result.response
    assert after.leader_id == before.leader_id
    assert after_snapshot == before_snapshot
    assert not state_file.exists()
    assert not swarm_state_file.exists()
    assert result.log_id == "not_logged"
    assert result.certificate_path is None
    assert not command_log_file.exists()
    assert not pending_file.exists()
    assert not certificate_dir.exists()


@pytest.mark.parametrize(
        "command",
        [
            "o İHA markete gitsin",
            "diğeri markete gitsin",
        "liderin arkasındaki İHA fotoğraf çeksin",
        "birine buraya diğerine şuraya git",
    ],
)
def test_agent_requires_clarification_for_unresolved_actor_references(tmp_path: Path, command: str) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before_swarm = assistant.swarm_state()
    before_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.battery, len(member.payload.media_log))
        for member in before_swarm.members
    }

    result = assistant.process(command)
    after_swarm = assistant.swarm_state()
    after_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.battery, len(member.payload.media_log))
        for member in after_swarm.members
    }

    assert result.intent.action == Action.CLARIFICATION_NEEDED
    assert result.status == DecisionStatus.REJECTED
    assert "hangi İHA" in result.response
    assert result.after == Telemetry()
    assert after_snapshot == before_snapshot


def test_agent_explicit_member_absolute_target_does_not_move_selected_group(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_snapshot = {member.id: (member.x, member.y, member.altitude, member.is_leader) for member in before.members}

    result = assistant.process(
        "İHA-04 20 30 12 noktasına git",
        selected_member_ids=["IHA-01", "IHA-02", "IHA-03", "IHA-04"],
        selection_leader_id="IHA-01",
    )

    assert result.intent.action == Action.SWARM_MOVE_GROUP
    assert result.intent.target_member_ids == ["IHA-04"]
    assert result.status == DecisionStatus.ACCEPTED
    assert result.swarm_state is not None
    assert result.swarm_state.leader_id == before.leader_id
    members = {member.id: member for member in result.swarm_state.members}
    assert members["IHA-04"].x == 20
    assert members["IHA-04"].y == 30
    assert members["IHA-04"].altitude == 12
    assert members["IHA-04"].following_status == "solo_detached"
    for member_id, snapshot in before_snapshot.items():
        if member_id == "IHA-04":
            continue
        assert (members[member_id].x, members[member_id].y, members[member_id].altitude, members[member_id].is_leader) == snapshot


def test_agent_explicit_member_takeoff_only_changes_that_member_altitude(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_snapshot = {member.id: (member.x, member.y, member.altitude, member.is_leader) for member in before.members}

    result = assistant.process(
        "İHA-05 15 metreye kalk",
        selected_member_ids=["IHA-01", "IHA-02", "IHA-05"],
        selection_leader_id="IHA-01",
    )

    assert result.intent.action == Action.SWARM_MOVE_GROUP
    assert result.intent.target_member_ids == ["IHA-05"]
    assert result.status == DecisionStatus.ACCEPTED
    assert result.swarm_state is not None
    assert result.swarm_state.leader_id == before.leader_id
    members = {member.id: member for member in result.swarm_state.members}
    assert members["IHA-05"].x == before_snapshot["IHA-05"][0]
    assert members["IHA-05"].y == before_snapshot["IHA-05"][1]
    assert members["IHA-05"].altitude == 15
    assert members["IHA-05"].following_status == "solo_detached"
    for member_id, snapshot in before_snapshot.items():
        if member_id == "IHA-05":
            continue
        assert (members[member_id].x, members[member_id].y, members[member_id].altitude, members[member_id].is_leader) == snapshot


def test_agent_prompt_pool_mission_only_affects_named_member(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log))
        for member in before.members
    }

    result = assistant.process(
        "İHA-01, başlangıç noktasından güvenli şekilde kalk, önce market yolunu kontrol et, "
        "ardından X:40, Y:20, Z:25 noktasına ilerle ve çevrenin genel fotoğrafını çek.",
        selected_member_ids=["IHA-01", "IHA-02", "IHA-03"],
        selection_leader_id="IHA-01",
    )

    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.MISSION_PLAN
    assert result.swarm_state is not None
    members = {member.id: member for member in result.swarm_state.members}
    assert members["IHA-01"].x == 40
    assert members["IHA-01"].y == 20
    assert members["IHA-01"].altitude == 25
    assert len(members["IHA-01"].payload.media_log) == before_snapshot["IHA-01"][4] + 1
    for member_id, snapshot in before_snapshot.items():
        if member_id == "IHA-01":
            continue
        member = members[member_id]
        assert (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log)) == snapshot


def test_agent_named_landmark_payload_mission_only_affects_named_member(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log))
        for member in before.members
    }

    result = assistant.process(
        "İHA-03 markete git ve fotoğraf çek",
        selected_member_ids=["IHA-03"],
        selection_leader_id="IHA-03",
    )

    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.MISSION_PLAN
    assert result.intent.steps[0].target_member_ids == ["IHA-03"]
    assert result.intent.steps[1].target_member_id == "IHA-03"
    assert result.swarm_state is not None
    members = {member.id: member for member in result.swarm_state.members}
    assert members["IHA-03"].x != before_snapshot["IHA-03"][0]
    assert members["IHA-03"].y != before_snapshot["IHA-03"][1]
    assert len(members["IHA-03"].payload.media_log) == before_snapshot["IHA-03"][4] + 1
    for member_id, snapshot in before_snapshot.items():
        if member_id == "IHA-03":
            continue
        member = members[member_id]
        assert (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log)) == snapshot


def test_agent_preserves_explicit_member_to_landmark_assignments(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.is_leader)
        for member in before.members
    }

    result = assistant.process(
        "İHA-01 Batı koruluğuna, İHA-02 Doğu spor alanına ayrı ayrı saniyede 4 metre hızla gitsin.",
        selected_member_ids=["IHA-01", "IHA-02"],
        selection_leader_id="IHA-01",
    )

    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.MISSION_PLAN
    assert [step.target_member_ids for step in result.intent.steps] == [["IHA-01"], ["IHA-02"]]
    assert [(step.x, step.y) for step in result.intent.steps] == [(-214.0, 188.0), (214.0, 92.0)]
    assert all(step.speed_mps == 4.0 for step in result.intent.steps)
    assert result.swarm_state is not None
    members = {member.id: member for member in result.swarm_state.members}
    assert (members["IHA-01"].x, members["IHA-01"].y) == (-214.0, 188.0)
    assert (members["IHA-02"].x, members["IHA-02"].y) == (214.0, 92.0)
    for member_id, snapshot in before_snapshot.items():
        if member_id in {"IHA-01", "IHA-02"}:
            continue
        member = members[member_id]
        assert (member.x, member.y, member.altitude, member.is_leader) == snapshot


def test_agent_map_target_payload_mission_only_affects_named_member(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log))
        for member in before.members
    }

    result = assistant.process(
        "İHA-03 Nokta A'ya git ve fotoğraf çek",
        selected_member_ids=["IHA-03"],
        selection_leader_id="IHA-03",
        map_targets={"A": {"x": DEFAULT_HOME_X + 30, "y": DEFAULT_HOME_Y + 10, "altitude": 14}},
    )

    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.MISSION_PLAN
    assert result.intent.steps[0].target_member_ids == ["IHA-03"]
    assert result.intent.steps[1].target_member_id == "IHA-03"
    assert result.swarm_state is not None
    members = {member.id: member for member in result.swarm_state.members}
    assert members["IHA-03"].x == DEFAULT_HOME_X + 30
    assert members["IHA-03"].y == DEFAULT_HOME_Y + 10
    assert members["IHA-03"].altitude == 14
    assert len(members["IHA-03"].payload.media_log) == before_snapshot["IHA-03"][4] + 1
    for member_id, snapshot in before_snapshot.items():
        if member_id == "IHA-03":
            continue
        member = members[member_id]
        assert (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log)) == snapshot


def test_agent_rejects_multi_actor_payload_when_step_actor_is_ambiguous(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log))
        for member in before.members
    }

    result = assistant.process(
        "İHA-03 markete git ve İHA-04 fotoğraf çek",
        selected_member_ids=["IHA-03", "IHA-04"],
        selection_leader_id="IHA-03",
    )
    after = assistant.swarm_state()
    after_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log))
        for member in after.members
    }

    assert result.intent.action == Action.REJECT
    assert result.status == DecisionStatus.REJECTED
    assert "payload adımı açık bir İHA'ya bağlanmadı" in result.response
    assert after.leader_id == before.leader_id
    assert after_snapshot == before_snapshot


def test_agent_rejects_unparsed_multi_actor_payload_mix_without_side_effects(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log))
        for member in before.members
    }

    result = assistant.process(
        "İHA-03 ve İHA-04 markete git, İHA-05 fotoğraf çek",
        selected_member_ids=["IHA-03", "IHA-04", "IHA-05"],
        selection_leader_id="IHA-03",
    )
    after = assistant.swarm_state()
    after_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log))
        for member in after.members
    }

    assert result.intent.action in {Action.REJECT, Action.CLARIFICATION_NEEDED}
    assert result.status == DecisionStatus.REJECTED
    assert after.leader_id == before.leader_id
    assert after_snapshot == before_snapshot


@pytest.mark.parametrize(
    "command",
    [
        "İHA-03 dışındakiler markete gitmesin",
        "hepsi hariç İHA-02 markete git",
    ],
)
def test_agent_rejects_negative_actor_scope_without_side_effects(tmp_path: Path, command: str) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log))
        for member in before.members
    }

    result = assistant.process(
        command,
        selected_member_ids=["IHA-02", "IHA-03", "IHA-04"],
        selection_leader_id="IHA-02",
    )
    after = assistant.swarm_state()
    after_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log))
        for member in after.members
    }

    assert result.intent.action == Action.REJECT
    assert result.status == DecisionStatus.REJECTED
    assert "Negatif/istisna aktör kapsamı" in result.response
    assert after.leader_id == before.leader_id
    assert after_snapshot == before_snapshot


@pytest.mark.parametrize(
    "command",
    [
        "İHA-003 markete git",
        "iha üç markete git",
        "IHA–03 markete git",
    ],
)
def test_agent_rejects_malformed_actor_tokens_without_selection_fallback(tmp_path: Path, command: str) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log))
        for member in before.members
    }

    result = assistant.process(
        command,
        selected_member_ids=["IHA-03", "IHA-04"],
        selection_leader_id="IHA-03",
    )
    after = assistant.swarm_state()
    after_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log))
        for member in after.members
    }

    assert result.intent.action == Action.CLARIFICATION_NEEDED
    assert result.status == DecisionStatus.REJECTED
    assert "geçerli bir İHA kimliği değil" in result.response
    assert after.leader_id == before.leader_id
    assert after_snapshot == before_snapshot


def test_agent_rejects_explicit_actor_and_selected_group_mixed_scope(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log))
        for member in before.members
    }

    result = assistant.process(
        "İHA-03 markete git ve seçili grup video çek",
        selected_member_ids=["IHA-03", "IHA-04"],
        selection_leader_id="IHA-03",
    )
    after = assistant.swarm_state()
    after_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log))
        for member in after.members
    }

    assert result.intent.action == Action.CLARIFICATION_NEEDED
    assert result.status == DecisionStatus.REJECTED
    assert "seçili grup" in result.response
    assert after.leader_id == before.leader_id
    assert after_snapshot == before_snapshot


@pytest.mark.parametrize(
    "command",
    [
        "İHA-03 sağa 20 metre git ve lideri İHA-02 yap",
        "İHA-03 sağa 20 metre git, İHA-02 ana lider olsun",
    ],
)
def test_agent_rejects_movement_and_leadership_conflict_without_side_effects(tmp_path: Path, command: str) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_snapshot = {member.id: (member.x, member.y, member.altitude, member.is_leader) for member in before.members}

    result = assistant.process(
        command,
        selected_member_ids=["IHA-02", "IHA-03"],
        selection_leader_id="IHA-03",
    )
    after = assistant.swarm_state()
    after_snapshot = {member.id: (member.x, member.y, member.altitude, member.is_leader) for member in after.members}

    assert result.intent.action == Action.REJECT
    assert result.status == DecisionStatus.REJECTED
    assert "hareket ve lider değişimi" in result.response
    assert after.leader_id == before.leader_id
    assert after_snapshot == before_snapshot


def test_agent_prompt_pool_follow_command_only_affects_named_members(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_snapshot = {member.id: (member.x, member.y, member.altitude, member.is_leader) for member in before.members}

    result = assistant.process(
        "Lider İHA-01, X:0, Y:0, Z:30 konumundan market yönüne ilerlesin; "
        "İHA-02 ve İHA-03 liderin arkasında 10 metre mesafeyle takip etsin.",
        selected_member_ids=["IHA-01", "IHA-02", "IHA-03", "IHA-04"],
        selection_leader_id="IHA-01",
    )

    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.SWARM_MOVE_GROUP
    assert result.intent.target_member_ids == ["IHA-01", "IHA-02", "IHA-03"]
    assert result.swarm_state is not None
    members = {member.id: member for member in result.swarm_state.members}
    for member_id in ["IHA-01", "IHA-02", "IHA-03"]:
        assert (members[member_id].x, members[member_id].y, members[member_id].altitude) != before_snapshot[member_id][:3]
    for member_id, snapshot in before_snapshot.items():
        if member_id in {"IHA-01", "IHA-02", "IHA-03"}:
            continue
        assert (members[member_id].x, members[member_id].y, members[member_id].altitude, members[member_id].is_leader) == snapshot


def test_agent_allows_no_fly_step_in_free_simulation_mode(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    result = assistant.process("10 metreye kalk, hastaneye git.")

    assert result.intent.action == Action.MISSION_PLAN
    assert result.status == DecisionStatus.NEEDS_CONFIRMATION
    assert result.confirmation_id
    assert "Burası hassas bölge" in result.response
    assert "İsteği onaylamak istediğinize emin misiniz" in result.response
    result = assistant.confirm(result.confirmation_id)
    assert result.status == DecisionStatus.ACCEPTED
    assert result.after.x != DEFAULT_HOME_X
    assert result.after.y != DEFAULT_HOME_Y
    assert any(
        check.rule == "no_fly_zone.target_inside"
        and check.status.value == "passed"
        for decision in result.decisions
        for check in decision.rule_checks
    )


def test_agent_resolves_building_coordinate_as_roof_standoff(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    result = assistant.process("10 metreye kalk, 107 46 10 noktasına git.")
    assert result.status == DecisionStatus.NEEDS_CONFIRMATION
    assert result.after == Telemetry()
    assert result.confirmation_id

    result = assistant.confirm(result.confirmation_id)
    failed_rules = [
        check.rule
        for decision in result.decisions
        for check in decision.rule_checks
        if check.status.value == "failed"
    ]

    assert result.intent.action == Action.MISSION_PLAN
    assert result.status == DecisionStatus.ACCEPTED
    assert failed_rules == []
    assert result.after.x == 107
    assert result.after.y == 46
    assert result.after.altitude > 10
    assert "üst seviyesi" in result.response
    assert result.route_summary is not None
    assert any(
        decision.safe_parameters.get("target_adjustment") == "building_roof_standoff"
        for decision in result.decisions
    )
    assert any(
        decision.obstacle_evidence
        for decision in result.decisions
    )


def test_agent_rejects_confirmation_when_swarm_context_changed(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    pending = assistant.process("10 metreye kalk, 107 46 10 noktasına git.")
    assert pending.status == DecisionStatus.NEEDS_CONFIRMATION
    assert pending.confirmation_id
    assistant.reset_swarm(size=7)

    result = assistant.confirm(pending.confirmation_id)

    assert result.status == DecisionStatus.REJECTED
    assert "Onay bağlamı değişti" in result.response
    assert result.after == result.before
    assert pending.confirmation_id not in (tmp_path / "pending_confirmations.json").read_text(encoding="utf-8")


def test_agent_executes_named_multi_group_prompt_in_order(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    scout = assistant.upsert_task_group(name="Keşif Takımı", member_ids=["IHA-02", "IHA-03"], leader_id="IHA-02")
    relay = assistant.upsert_task_group(name="Röle Takımı", member_ids=["IHA-04", "IHA-05"], leader_id="IHA-04")
    before = assistant.swarm_state()
    before_members = {member.id: member.model_dump() for member in before.members}
    command = (
        "ana lider çim alana gitsin\n"
        "keşif takımı kreşe gitsin\n"
        "röle takımı da kütüphaneye gitisn\n"
        "sonrasında keşif takımının sadece lideri iş hanına gitsin\n"
        "sonrasında ise sadece röle takımının lideri kamu hizmet binasına gitsin"
    )

    preview = assistant.preview(command)

    assert preview.status == DecisionStatus.ACCEPTED
    assert preview.intent.action == Action.MISSION_PLAN
    assert len(preview.intent.steps) == 5
    assert preview.intent.steps[0].target_member_ids == ["IHA-01"]
    assert preview.intent.steps[1].target_member_ids == scout.member_ids
    assert preview.intent.steps[1].leader_id == scout.leader_id
    assert preview.intent.steps[2].target_member_ids == relay.member_ids
    assert preview.intent.steps[2].leader_id == relay.leader_id
    assert preview.intent.steps[3].target_member_ids == [scout.leader_id]
    assert preview.intent.steps[4].target_member_ids == [relay.leader_id]
    assert preview.swarm_state is not None
    assert assistant.swarm_state() == before

    result = assistant.process(command)

    assert result.status == DecisionStatus.ACCEPTED
    assert result.confirmation_id is None
    assert result.swarm_state is not None
    assert "Grup lideri IHA-02" in result.response
    assert "Grup lideri IHA-04" in result.response
    assert "Ana lider IHA-01 olarak korundu" in result.response
    assert result.response.index("1. adım") < result.response.index("2. adım") < result.response.index("3. adım") < result.response.index("4. adım") < result.response.index("5. adım")
    assert assistant.swarm_state() == result.swarm_state

    members = {member.id: member for member in result.swarm_state.members}
    assert members["IHA-01"].x == TARGET_REFERENCES["lm-grass-field"]["x"]
    assert members["IHA-01"].y == TARGET_REFERENCES["lm-grass-field"]["y"]
    assert members["IHA-02"].x == TARGET_REFERENCES["lm-business-center"]["x"]
    assert members["IHA-02"].y == TARGET_REFERENCES["lm-business-center"]["y"]
    assert members["IHA-04"].x == TARGET_REFERENCES["lm-public-service"]["x"]
    assert members["IHA-04"].y == TARGET_REFERENCES["lm-public-service"]["y"]
    kindergarten_distance = (
        (members["IHA-03"].x - TARGET_REFERENCES["lm-kindergarten"]["x"]) ** 2
        + (members["IHA-03"].y - TARGET_REFERENCES["lm-kindergarten"]["y"]) ** 2
    ) ** 0.5
    assert kindergarten_distance > 24
    assert ((members["IHA-03"].x - 78) ** 2 + (members["IHA-03"].y - 56) ** 2) ** 0.5 <= 16
    assert (
        (members["IHA-05"].x - TARGET_REFERENCES["lm-library"]["x"]) ** 2
        + (members["IHA-05"].y - TARGET_REFERENCES["lm-library"]["y"]) ** 2
    ) ** 0.5 <= 16
    assert result.swarm_state.leader_id == before.leader_id
    for member_id in ["IHA-06", "IHA-07", "IHA-08", "IHA-09", "IHA-10"]:
        member = members[member_id]
        snapshot = before_members[member_id]
        assert (member.x, member.y, member.altitude, member.is_leader) == (
            snapshot["x"],
            snapshot["y"],
            snapshot["altitude"],
            snapshot["is_leader"],
        )


def test_parent_group_chooses_best_child_leader_as_coordinator(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    state = assistant.swarm_state()
    for member in state.members:
        if member.id == "IHA-02":
            member.battery = 55.0
            member.communication_quality = 0.72
            member.trust_score = 0.78
        if member.id == "IHA-04":
            member.battery = 94.0
            member.communication_quality = 0.97
            member.trust_score = 0.94
            member.task_load = 0.05
    assistant.swarm.store.save(state)
    scout = assistant.upsert_task_group(name="Keşif Takımı", member_ids=["IHA-02", "IHA-03"], leader_id="IHA-02")
    relay = assistant.upsert_task_group(name="Röle Takımı", member_ids=["IHA-04", "IHA-05"], leader_id="IHA-04")

    parent = assistant.upsert_task_group(
        name="Görev Ekibi",
        member_ids=[],
        child_group_ids=[scout.id, relay.id],
    )

    assert parent.member_ids == ["IHA-02", "IHA-03", "IHA-04", "IHA-05"]
    assert parent.coordinator_id == "IHA-04"
    assert parent.leader_id == "IHA-04"
    assert assistant.swarm_state().leader_id == "IHA-01"
    assert assistant.get_task_group(scout.id).leader_id == "IHA-02"
    assert assistant.get_task_group(relay.id).leader_id == "IHA-04"


def test_parent_group_preserves_explicit_coordinator(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    scout = assistant.upsert_task_group(name="Keşif Takımı", member_ids=["IHA-02", "IHA-03"], leader_id="IHA-02")
    relay = assistant.upsert_task_group(name="Röle Takımı", member_ids=["IHA-04", "IHA-05"], leader_id="IHA-04")

    parent = assistant.upsert_task_group(
        name="Görev Ekibi",
        member_ids=[],
        leader_id="IHA-02",
        child_group_ids=[scout.id, relay.id],
    )

    assert parent.coordinator_id == "IHA-02"
    assert parent.leader_id == "IHA-02"


def test_parent_group_rejects_overlapping_child_teams(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    scout = assistant.upsert_task_group(name="Keşif Takımı", member_ids=["IHA-02", "IHA-03"], leader_id="IHA-02")
    relay = assistant.upsert_task_group(name="Röle Takımı", member_ids=["IHA-03", "IHA-04"], leader_id="IHA-04")

    with pytest.raises(ValueError, match="aynı üst ekip"):
        assistant.upsert_task_group(
            name="Görev Ekibi",
            member_ids=[],
            child_group_ids=[scout.id, relay.id],
        )


def test_group_leader_handoff_updates_persistent_task_group(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    group = assistant.upsert_task_group(name="Keşif Takımı", member_ids=["IHA-02", "IHA-03", "IHA-04"], leader_id="IHA-02")
    state = assistant.swarm_state()
    for member in state.members:
        if member.id == "IHA-02":
            member.battery = 8.0
        if member.id == "IHA-03":
            member.battery = 90.0
            member.communication_quality = 0.98
            member.trust_score = 0.95
            member.task_load = 0.05
    assistant.swarm.store.save(state)

    result = assistant.process("220 metre sağa git", active_group_id=group.id)

    refreshed = assistant.get_task_group(group.id)
    assert result.status == DecisionStatus.ACCEPTED
    assert refreshed.leader_id == "IHA-03"
    assert refreshed.coordinator_id == "IHA-03"
    assert result.actor_scope.leader_id == "IHA-03"
    assert any(check.rule == "swarm.battery.leader_handoff.applied" for check in result.swarm_decision.rule_checks)


class ParserErrorParser:
    def parse(self, command: str, telemetry: Telemetry):
        raise ParserError("parser kullanılamıyor")


class BrokenParser:
    def parse(self, command: str, telemetry: Telemetry):
        raise RuntimeError("beklenmeyen hata")


class BroadSwarmParser:
    def parse(self, command: str, telemetry: Telemetry):
        return CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            x=20,
            y=0,
            target_altitude=10,
            target_member_ids=["IHA-01", "IHA-02", "IHA-03"],
            leader_id="IHA-01",
            confidence=0.9,
            reason="Kasıtlı geniş parser çıktısı.",
        )


class ContextualAssignmentParser:
    def __init__(self, member_id: str) -> None:
        self.member_id = member_id
        self.context: dict | None = None

    def parse_with_context(self, command: str, telemetry: Telemetry, context: dict):
        self.context = context
        return CommandIntent(
            action=Action.GO_TO,
            x=-214,
            y=188,
            target_altitude=12,
            target_member_ids=[self.member_id],
            route_policy="llm_assignment",
            confidence=0.88,
            reason="Qwen açık uçlu görev için aktör ataması önerdi.",
        )

    def parse(self, command: str, telemetry: Telemetry):
        raise AssertionError("Bağlamlı Qwen parse yolu kullanılmalı.")


class ContextualIndependentMissionParser:
    def parse_with_context(self, command: str, telemetry: Telemetry, context: dict):
        return CommandIntent(
            action=Action.MISSION_PLAN,
            route_policy="llm_assignment",
            confidence=0.9,
            reason="Qwen iki bağımsız görev aktörü önerdi.",
            steps=[
                MissionStep(
                    action=Action.GO_TO,
                    x=128,
                    y=168,
                    target_altitude=10,
                    target_member_ids=["IHA-03"],
                    target_ref="lm-north-depot",
                ),
                MissionStep(
                    action=Action.GO_TO,
                    x=164,
                    y=-18,
                    target_altitude=10,
                    target_member_ids=["IHA-09"],
                    target_ref="lm-transformer",
                ),
            ],
        )

    def parse(self, command: str, telemetry: Telemetry):
        raise AssertionError("Bağlamlı Qwen parse yolu kullanılmalı.")


class TokenOnlyLlmMissionParser:
    def parse_with_context(self, command: str, telemetry: Telemetry, context: dict):
        return CommandIntent(
            action=Action.MISSION_PLAN,
            route_policy="llm_assignment",
            confidence=0.8,
            reason="Model atama etiketi verdi ancak somut İHA id'si vermedi.",
            steps=[
                MissionStep(action=Action.GO_TO, x=128, y=168, target_altitude=10),
                MissionStep(action=Action.GO_TO, x=164, y=-18, target_altitude=10),
            ],
        )

    def parse(self, command: str, telemetry: Telemetry):
        raise AssertionError("Bağlamlı Qwen parse yolu kullanılmalı.")


def test_agent_validates_llm_actor_assignment_inside_selected_scope(tmp_path: Path) -> None:
    parser = ContextualAssignmentParser("IHA-03")
    assistant = PilotAssistant(config(tmp_path), parser)
    before = {member.id: (member.x, member.y) for member in assistant.swarm_state().members}

    result = assistant.process(
        "Saha koşullarına göre uygun aracı batı koruluğuna yönlendir.",
        selected_member_ids=["IHA-02", "IHA-03"],
        selection_leader_id="IHA-02",
    )

    members = {member.id: member for member in result.swarm_state.members}
    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.SWARM_MOVE_GROUP
    assert result.intent.target_member_ids == ["IHA-03"]
    assert (members["IHA-03"].x, members["IHA-03"].y) == (-214, 188)
    assert (members["IHA-02"].x, members["IHA-02"].y) == before["IHA-02"]
    assert parser.context["allowed_member_ids"] == ["IHA-02", "IHA-03"]
    assert result.actor_scope.scope_source == "descriptor"
    assert result.actor_scope.selection_evidence["selector"] == "llm_assignment"


def test_agent_preserves_llm_independent_assignments_before_descriptor_fallback(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), ContextualIndependentMissionParser())
    before = {member.id: (member.x, member.y, member.altitude) for member in assistant.swarm_state().members}

    result = assistant.process(
        "Saha koşullarına göre uygun iki farklı İHA'yı bağımsız görevlendir: "
        "biri Kuzey Depoya, diğeri Trafo Merkezine gitsin.",
    )

    after = {member.id: (member.x, member.y, member.altitude) for member in result.swarm_state.members}
    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.MISSION_PLAN
    assert [step.target_member_ids for step in result.intent.steps] == [["IHA-03"], ["IHA-09"]]
    assert result.actor_scope.affected_member_ids == ["IHA-03", "IHA-09"]
    assert {member_id for member_id in before if before[member_id] != after[member_id]} == {"IHA-03", "IHA-09"}
    assert result.actor_scope.selection_evidence["selector"] == "llm_assignment"


def test_agent_does_not_treat_token_only_llm_assignment_as_actor_authority(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), TokenOnlyLlmMissionParser())
    before = assistant.swarm_state().model_dump(mode="json")

    result = assistant.process(
        "Saha koşullarına göre uygun iki farklı İHA'yı bağımsız görevlendir: "
        "biri Kuzey Depoya, diğeri Trafo Merkezine gitsin.",
    )

    assert result.status == DecisionStatus.REJECTED
    assert result.intent.action == Action.CLARIFICATION_NEEDED
    assert "Qwen ataması için geçerli" not in result.response
    assert assistant.swarm_state().model_dump(mode="json") == before


def test_agent_rejects_llm_assignment_to_protected_member_without_state_change(tmp_path: Path) -> None:
    parser = ContextualAssignmentParser("IHA-03")
    assistant = PilotAssistant(config(tmp_path), parser)
    state = assistant.swarm_state()
    member = next(item for item in state.members if item.id == "IHA-03")
    member.health_status = "faulted"
    member.fault_type = "motor_fault"
    assistant.swarm.store.save(state)
    before = assistant.swarm_state().model_dump(mode="json")

    result = assistant.process(
        "Saha koşullarına göre uygun aracı batı koruluğuna yönlendir.",
        selected_member_ids=["IHA-02", "IHA-03"],
    )

    assert result.status == DecisionStatus.REJECTED
    assert "koruma modundaki" in result.response
    assert assistant.swarm_state().model_dump(mode="json") == before


class UnboundPayloadMissionParser:
    def parse(self, command: str, telemetry: Telemetry):
        return CommandIntent(
            action=Action.MISSION_PLAN,
            steps=[
                MissionStep(
                    action=Action.SWARM_MOVE_GROUP,
                    x=20,
                    y=0,
                    target_altitude=10,
                    target_member_ids=["IHA-01", "IHA-02", "IHA-03"],
                    leader_id="IHA-01",
                ),
                MissionStep(action=Action.SWARM_PAYLOAD_TASK, payload_task=PayloadTaskType.TAKE_PHOTO),
            ],
            confidence=0.9,
            reason="Kasıtlı aktörsüz payload çıktısı.",
        )


class CumulativePayloadFailureMissionParser:
    def parse(self, command: str, telemetry: Telemetry):
        return CommandIntent(
            action=Action.MISSION_PLAN,
            steps=[
                MissionStep(
                    action=Action.SWARM_MOVE_GROUP,
                    x=220,
                    y=0,
                    target_altitude=10,
                    target_member_ids=["IHA-03"],
                    leader_id="IHA-03",
                    route_policy="relative_target solo_task",
                ),
                MissionStep(
                    action=Action.SWARM_PAYLOAD_TASK,
                    payload_task=PayloadTaskType.TAKE_PHOTO,
                    target_member_id="IHA-03",
                ),
            ],
            confidence=0.9,
            reason="İlk sürü adımı bataryayı payload eşiğinin altına düşürecek kümülatif test planı.",
        )


def test_agent_raw_explicit_member_scope_overrides_broad_parser_output(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), BroadSwarmParser())
    before = assistant.swarm_state()
    before_snapshot = {member.id: (member.x, member.y, member.altitude, member.is_leader) for member in before.members}

    result = assistant.process("İHA-03 sağa 20 metre git")

    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.SWARM_MOVE_GROUP
    assert result.intent.target_member_ids == ["IHA-03"]
    assert result.intent.leader_id == "IHA-03"
    assert result.swarm_state is not None
    members = {member.id: member for member in result.swarm_state.members}
    assert members["IHA-03"].x == before_snapshot["IHA-03"][0] + 20
    for member_id, snapshot in before_snapshot.items():
        if member_id == "IHA-03":
            continue
        assert (members[member_id].x, members[member_id].y, members[member_id].altitude, members[member_id].is_leader) == snapshot


def test_agent_binds_unbound_payload_step_to_single_raw_actor(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), UnboundPayloadMissionParser())
    before = assistant.swarm_state()
    before_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log))
        for member in before.members
    }

    result = assistant.process("İHA-03 sağa 20 metre git ve fotoğraf çek")

    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.MISSION_PLAN
    assert result.intent.steps[0].target_member_ids == ["IHA-03"]
    assert result.intent.steps[1].target_member_id == "IHA-03"
    assert result.swarm_state is not None
    members = {member.id: member for member in result.swarm_state.members}
    assert members["IHA-03"].x == before_snapshot["IHA-03"][0] + 20
    assert len(members["IHA-03"].payload.media_log) == before_snapshot["IHA-03"][4] + 1
    for member_id, snapshot in before_snapshot.items():
        if member_id == "IHA-03":
            continue
        member = members[member_id]
        assert (member.x, member.y, member.altitude, member.is_leader, len(member.payload.media_log)) == snapshot


def test_agent_swarm_mission_preview_uses_cumulative_state_without_persisting(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), CumulativePayloadFailureMissionParser())
    state = assistant.swarm_state()
    for member in state.members:
        if member.id == "IHA-03":
            member.battery = 16.0
    assistant.swarm.store.save(state)
    before = assistant.swarm_state()
    before_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.battery, len(member.payload.media_log))
        for member in before.members
    }

    result = assistant.preview("kümülatif sürü görevi")
    after = assistant.swarm_state()
    after_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.battery, len(member.payload.media_log))
        for member in after.members
    }

    assert result.status == DecisionStatus.REJECTED
    assert "payload görevi reddedildi" in result.response
    assert result.swarm_state is None
    assert after_snapshot == before_snapshot


def test_agent_swarm_mission_reject_is_transactional_for_later_payload_failure(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), CumulativePayloadFailureMissionParser())
    state = assistant.swarm_state()
    for member in state.members:
        if member.id == "IHA-03":
            member.battery = 16.0
    assistant.swarm.store.save(state)
    before = assistant.swarm_state()
    before_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.battery, len(member.payload.media_log))
        for member in before.members
    }

    result = assistant.process("kümülatif sürü görevi")
    after = assistant.swarm_state()
    after_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.battery, len(member.payload.media_log))
        for member in after.members
    }

    assert result.status == DecisionStatus.REJECTED
    assert "payload görevi reddedildi" in result.response
    assert result.swarm_state is None
    assert after_snapshot == before_snapshot


def test_agent_rejects_sensitive_zone_payload_without_partial_swarm_move(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    before = assistant.swarm_state()
    before_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.battery, len(member.payload.media_log))
        for member in before.members
    }

    result = assistant.process(
        "İHA-03 hastanenin üstüne git ve fotoğraf çek",
        selected_member_ids=["IHA-03"],
        selection_leader_id="IHA-03",
    )
    after = assistant.swarm_state()
    after_snapshot = {
        member.id: (member.x, member.y, member.altitude, member.battery, len(member.payload.media_log))
        for member in after.members
    }

    assert result.status == DecisionStatus.REJECTED
    assert result.intent.action == Action.MISSION_PLAN
    assert result.swarm_state is None
    assert "payload görevi reddedildi" in result.response
    assert any(
        check.rule == "swarm.payload.nfz" and check.status.value == "failed"
        for decision in result.decisions
        for check in decision.rule_checks
    )
    assert after_snapshot == before_snapshot


def test_agent_keeps_parser_errors_user_facing(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), ParserErrorParser())

    result = assistant.process("10 metreye kalk")

    assert result.status == DecisionStatus.REJECTED
    assert result.intent.action == Action.UNKNOWN
    assert "parser kullanılamıyor" in result.response


def test_agent_does_not_swallow_unexpected_errors(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), BrokenParser())

    try:
        assistant.process("10 metreye kalk")
    except RuntimeError as exc:
        assert "beklenmeyen hata" in str(exc)
    else:
        raise AssertionError("RuntimeError bekleniyordu")
