from pathlib import Path

from iha_pilot_asistani.agent import PilotAssistant
from iha_pilot_asistani.config import AppConfig
from iha_pilot_asistani.models import Action, DecisionStatus
from iha_pilot_asistani.parser import RuleBasedParser


def config(tmp_path: Path) -> AppConfig:
    return AppConfig(
        data_dir=tmp_path,
        openai_model="gpt-5.4-mini",
        max_altitude_m=120,
        max_distance_m=500,
        low_battery_percent=20,
        critical_battery_percent=10,
        certificate_dir=tmp_path / "certificates",
        swarm_size=10,
    )


def test_leader_loss_selects_backup_and_marks_old_leader_protected(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    previous_leader = assistant.swarm_state().leader_id

    result = assistant.process("Lider kaybı olayı simüle et.")
    state = assistant.swarm_state()
    old_leader = next(member for member in state.members if member.id == previous_leader)

    assert result.status == DecisionStatus.ACCEPTED
    assert state.leader_id != previous_leader
    assert old_leader.health_status in {"faulted", "degraded_protected"}
    assert old_leader.following_status in {"fault_return_home", "fault_safe_hold"}


def test_faulted_member_cannot_receive_new_motion_task(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())
    event = assistant.process("Hareket arızası olayı simüle et.")
    affected = event.swarm_decision.event.affected_member_id  # type: ignore[union-attr]

    followup = assistant.process(f"{affected} markete gitsin.", selected_member_ids=[affected])

    assert event.status == DecisionStatus.ACCEPTED
    assert followup.status == DecisionStatus.REJECTED
    assert "yeni görev" in followup.response or "korumas" in followup.response


def test_preview_and_command_carry_mission_dsl_diff_and_fidelity(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    preview = assistant.preview("İHA-02 markete gitsin ve fotoğraf çeksin.", selected_member_ids=["IHA-02"])
    command = assistant.process("İHA-02 sağa 20 metre git.", selected_member_ids=["IHA-02"])

    assert preview.mission_dsl["root_action"] == Action.MISSION_PLAN.value
    assert preview.mission_dsl["steps"]
    assert preview.mission_diff["telemetry"]["changed"] is False
    assert command.status == DecisionStatus.ACCEPTED
    assert command.mission_dsl["steps"]
    assert command.mission_diff["swarm_changes"]["changed"] is True
    assert command.fidelity_metrics["swarm_changed_members"] >= 1


def test_motor_fault_event_is_not_treated_as_low_level_motor_command(tmp_path: Path) -> None:
    assistant = PilotAssistant(config(tmp_path), RuleBasedParser())

    result = assistant.process("Motor arızası olayı simüle et.")

    assert result.status == DecisionStatus.ACCEPTED
    assert result.intent.action == Action.SWARM_SIMULATE_EVENT
    assert result.swarm_decision is not None
    assert result.swarm_decision.event is not None
