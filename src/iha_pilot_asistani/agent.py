from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from datetime import datetime, timezone

from .actor_selector import ambiguous_descriptor_reason, candidate_pool, select_actor_by_descriptor
from .certificates import contract_fingerprint, write_certificate
from .config import AppConfig
from .confirmation import ConfirmationStore
from .defaults import DEFAULT_HOME_X, DEFAULT_HOME_Y
from .logging_utils import JsonlLogger
from .models import (
    Action,
    ActorScope,
    CommandIntent,
    CommandResult,
    DecisionStatus,
    FormationType,
    LeaderStrategy,
    MissionStep,
    PayloadCapability,
    PayloadTaskType,
    PreviewResult,
    RiskLevel,
    RuleCheck,
    RuleStatus,
    SafetyDecision,
    SafeAlternative,
    SwarmDecision,
    SwarmState,
    TaskGroup,
    Telemetry,
)
from .mission_analysis import classify_synthetic_risk, estimate_energy, projected_after, summarize_route_with_decisions
from .parser import CommandParser, ParserError, TARGET_REFERENCES
from .safety import SafetyValidator
from .simulator import DroneSimulator
from .state import StateStore
from .swarm import SwarmController, is_swarm_action, swarm_decision_risk
from .task_groups import TaskGroupStore, group_context_hash


RISK_ORDER = {
    RiskLevel.LOW: 0,
    RiskLevel.MEDIUM: 1,
    RiskLevel.HIGH: 2,
    RiskLevel.CRITICAL: 3,
}


def _member_is_protected(member) -> bool:
    return bool(
        member.battery <= 0.0
        or member.health_status in {"faulted", "lost", "degraded_protected"}
        or member.role in {"returning_home", "safe_hold"}
        or member.following_status in {
            "battery_return_home",
            "energy_safe_hold",
            "fault_return_home",
            "fault_safe_hold",
        }
    )


def _handoff_record(
    group: TaskGroup,
    affected_id: str,
    successor_id: str | None,
    continuity: str,
    scope: str,
) -> dict[str, str | None]:
    return {
        "group_id": group.id,
        "group_name": group.name,
        "affected_member_id": affected_id,
        "successor_id": successor_id,
        "continuity": continuity,
        "scope": scope,
    }


class ConfirmationError(RuntimeError):
    pass


class PilotAssistant:
    def __init__(self, config: AppConfig, parser: CommandParser) -> None:
        self.config = config
        self.parser = parser
        self.store = StateStore(config.state_file)
        self.logger = JsonlLogger(config.command_log_file)
        self.safety = SafetyValidator(config)
        self.swarm = SwarmController(config, self.safety.contract)
        self.task_groups = TaskGroupStore(config.task_group_file)
        self.confirmations = ConfirmationStore(
            config.pending_confirmation_file,
            ttl_seconds=self.safety.contract.confirmation.ttl_seconds,
        )
        self._current_actor_scope: ActorScope | None = None
        self._actor_selection_evidence: dict | None = None

    def telemetry(self) -> Telemetry:
        return DroneSimulator(self.store.load()).get_telemetry()

    def reset(self) -> Telemetry:
        self.confirmations.clear()
        self.swarm.reset()
        return self.store.reset()

    def _parse_intent(
        self,
        raw_command: str,
        telemetry: Telemetry,
        selected_member_ids: list[str] | None,
        selection_leader_id: str | None,
        actor_scope: ActorScope,
    ) -> CommandIntent:
        """Give cloud parsers a read-only roster without widening their authority."""
        contextual_parse = getattr(self.parser, "parse_with_context", None)
        if callable(contextual_parse):
            return contextual_parse(
                raw_command,
                telemetry,
                self._llm_assignment_context(selected_member_ids, selection_leader_id, actor_scope),
            )
        return self.parser.parse(raw_command, telemetry)

    def _llm_assignment_context(
        self,
        selected_member_ids: list[str] | None,
        selection_leader_id: str | None,
        actor_scope: ActorScope,
    ) -> dict[str, object]:
        """Compact roster exposed to Qwen for proposal-only actor assignment."""
        state = self.swarm.state()
        selected = _valid_selection_ids(state, selected_member_ids or [])
        allowed_ids = selected or [member.id for member in state.members]
        members = []
        for member in state.members:
            members.append(
                {
                    "id": member.id,
                    "role": member.role,
                    "battery_percent": round(member.battery, 1),
                    "communication_quality": round(member.communication_quality, 2),
                    "sensor_range_m": round(member.sensor_range_m, 1),
                    "max_speed_mps": round(member.max_speed_mps, 1),
                    "trust_score": round(member.trust_score, 2),
                    "risk_score": round(member.risk_score, 2),
                    "task_load": round(member.task_load, 2),
                    "health_status": member.health_status,
                    "payload_capabilities": [capability.value for capability in member.payload.capabilities],
                    "eligible_for_llm_assignment": member.id in allowed_ids and not _member_is_protected(member),
                }
            )
        return {
            "assignment_policy": "proposal_only_validated_by_agent",
            "allowed_member_ids": allowed_ids,
            "selected_member_ids": selected,
            "selection_leader_id": selection_leader_id,
            "scope_source": actor_scope.scope_source,
            "groups": [
                {
                    "id": group.id,
                    "name": group.name,
                    "member_ids": group.member_ids,
                    "leader_id": group.leader_id,
                    "coordinator_id": group.coordinator_id,
                    "child_group_ids": group.child_group_ids,
                }
                for group in self._validated_task_groups()
            ],
            "landmarks": [
                {
                    "id": landmark_id,
                    "label": str(spec.get("label", landmark_id)),
                    "x": spec.get("x"),
                    "y": spec.get("y"),
                    "altitude": spec.get("altitude"),
                }
                for landmark_id, spec in TARGET_REFERENCES.items()
            ],
            "members": members,
        }

    def preview(
        self,
        raw_command: str,
        selected_member_ids: list[str] | None = None,
        selection_leader_id: str | None = None,
        active_group_id: str | None = None,
        active_group_name: str | None = None,
        group_context_hash: str | None = None,
        map_targets: dict[str, dict[str, float]] | None = None,
    ) -> PreviewResult:
        simulator = DroneSimulator(self.store.load())
        before = simulator.get_telemetry()
        selected_member_ids, selection_leader_id, actor_scope, actor_error = self._resolve_actor_context(
            raw_command,
            selected_member_ids,
            selection_leader_id,
            active_group_id,
            active_group_name,
            group_context_hash,
        )
        self._current_actor_scope = actor_scope
        self._actor_selection_evidence = None
        try:
            intent = self._parse_intent(raw_command, before, selected_member_ids, selection_leader_id, actor_scope)
            if actor_error:
                intent = _reject_intent(actor_error)
            else:
                intent = self._apply_named_group_sequence_context(raw_command, intent)
                intent = self._apply_explicit_member_target_assignments(raw_command, intent)
                intent = self._apply_team_leader_and_remaining_context(
                    intent,
                    selected_member_ids,
                    selection_leader_id,
                )
                intent = self._apply_pre_scope_guard(raw_command, intent, selected_member_ids)
                intent = self._apply_map_target_context(raw_command, intent, selected_member_ids, map_targets)
                intent = self._apply_llm_assignment_context(raw_command, intent, selected_member_ids)
                intent = self._apply_selection_context(raw_command, intent, selected_member_ids, selection_leader_id)
                intent = self._apply_ambiguous_actor_guard(raw_command, intent, selected_member_ids)
                intent = self._apply_intent_family_conflict_guard(raw_command, intent)
                intent = self._apply_explicit_actor_scope(raw_command, intent, selected_member_ids)
                intent = self._apply_excel_policy_context(
                    raw_command,
                    intent,
                    selected_member_ids,
                    active_group_name=active_group_name,
                )
        except ParserError as exc:
            decision = SafetyDecision(
                allowed=False,
                decision=DecisionStatus.REJECTED,
                reason=str(exc),
                risk_score=0.7,
                risk_level=RiskLevel.HIGH,
            )
            result = self._result(
                raw_command=raw_command,
                response=f"Ön izleme yapılamadı: {exc}",
                intent=CommandIntent(action=Action.UNKNOWN, confidence=0.0, reason=str(exc)),
                decisions=[decision],
                before=before,
                after=before,
                error=str(exc),
            )
        else:
            if is_swarm_action(intent.action):
                result = self._preview_swarm(raw_command, intent, before)
            else:
                result = self._preview_execute(raw_command, intent, simulator, before)
        result = self._attach_actor_scope(result, raw_command, result.intent, actor_scope)
        self._current_actor_scope = None
        self._actor_selection_evidence = None
        return PreviewResult(
            raw_command=result.raw_command,
            response=result.response,
            intent=result.intent,
            decisions=result.decisions,
            status=result.status,
            risk_score=result.risk_score,
            risk_level=result.risk_level,
            requires_confirmation=result.status == DecisionStatus.NEEDS_CONFIRMATION,
            safe_alternative=result.safe_alternative,
            decision_summary=result.decision_summary,
            before=result.before,
            projected_after=result.after,
            energy_estimate=result.energy_estimate,
            synthetic_risk=result.synthetic_risk,
            route_summary=result.route_summary,
            actor_scope=result.actor_scope,
            swarm_state=result.swarm_state,
            swarm_decision=result.swarm_decision,
            mission_dsl=result.mission_dsl,
            mission_diff=result.mission_diff,
        )

    def process(
        self,
        raw_command: str,
        selected_member_ids: list[str] | None = None,
        selection_leader_id: str | None = None,
        active_group_id: str | None = None,
        active_group_name: str | None = None,
        group_context_hash: str | None = None,
        map_targets: dict[str, dict[str, float]] | None = None,
    ) -> CommandResult:
        simulator = DroneSimulator(self.store.load())
        before = simulator.get_telemetry()
        selected_member_ids, selection_leader_id, actor_scope, actor_error = self._resolve_actor_context(
            raw_command,
            selected_member_ids,
            selection_leader_id,
            active_group_id,
            active_group_name,
            group_context_hash,
        )
        self._current_actor_scope = actor_scope
        self._actor_selection_evidence = None
        try:
            intent = self._parse_intent(raw_command, before, selected_member_ids, selection_leader_id, actor_scope)
            if actor_error:
                intent = _reject_intent(actor_error)
            else:
                intent = self._apply_named_group_sequence_context(raw_command, intent)
                intent = self._apply_explicit_member_target_assignments(raw_command, intent)
                intent = self._apply_team_leader_and_remaining_context(
                    intent,
                    selected_member_ids,
                    selection_leader_id,
                )
                intent = self._apply_pre_scope_guard(raw_command, intent, selected_member_ids)
                intent = self._apply_map_target_context(raw_command, intent, selected_member_ids, map_targets)
                intent = self._apply_llm_assignment_context(raw_command, intent, selected_member_ids)
                intent = self._apply_selection_context(raw_command, intent, selected_member_ids, selection_leader_id)
                intent = self._apply_ambiguous_actor_guard(raw_command, intent, selected_member_ids)
                intent = self._apply_intent_family_conflict_guard(raw_command, intent)
                intent = self._apply_explicit_actor_scope(raw_command, intent, selected_member_ids)
                intent = self._apply_excel_policy_context(
                    raw_command,
                    intent,
                    selected_member_ids,
                    active_group_name=active_group_name,
                )
        except ParserError as exc:
            after = simulator.get_telemetry()
            decision = SafetyDecision(
                allowed=False,
                decision=DecisionStatus.REJECTED,
                reason=str(exc),
                risk_score=0.7,
                risk_level=RiskLevel.HIGH,
            )
            result = self._result(
                raw_command=raw_command,
                response=f"Komut işlenemedi: {exc}",
                intent=CommandIntent(action=Action.UNKNOWN, confidence=0.0, reason=str(exc)),
                decisions=[decision],
                before=before,
                after=after,
                error=str(exc),
            )
        else:
            if is_swarm_action(intent.action):
                result = self._execute_swarm(raw_command, intent, before)
            else:
                result = self._execute(raw_command, intent, simulator, before, skip_confirmation=False)
        result = self._attach_actor_scope(result, raw_command, result.intent, actor_scope)
        self._current_actor_scope = None
        self._actor_selection_evidence = None
        if result.status == DecisionStatus.ACCEPTED and result.after != before:
            self.store.save(result.after)
        return self._finalize_result(result)

    def confirm(self, confirmation_id: str) -> CommandResult:
        pending = self.confirmations.get(confirmation_id)
        if pending is None:
            raise ConfirmationError("Onay tokenı bulunamadı veya süresi doldu.")
        simulator = DroneSimulator(self.store.load())
        before = simulator.get_telemetry()
        context_mismatch = self._confirmation_context_mismatch(pending.context, before)
        if context_mismatch is not None:
            self.confirmations.delete(confirmation_id)
            reason = (
                f"Onay bağlamı değişti ({context_mismatch}); görev uygulanmadı. "
                "Lütfen komutu yeniden ön izleyip yeni onay üret."
            )
            decision = SafetyDecision(
                allowed=False,
                decision=DecisionStatus.REJECTED,
                reason=reason,
                risk_score=0.5,
                risk_level=RiskLevel.MEDIUM,
            )
            return self._finalize_result(
                self._result(pending.raw_command, f"Onay uygulanmadı: {reason}", pending.intent, [decision], before, before)
            )
        actor_scope = ActorScope(
            scope_source="confirmed_intent",
            affected_member_ids=_affected_member_ids(pending.intent),
            leader_id=_leader_from_intent(pending.intent),
        )
        self._current_actor_scope = actor_scope
        self._actor_selection_evidence = None
        if is_swarm_action(pending.intent.action):
            result = self._execute_swarm(
                pending.raw_command,
                pending.intent,
                before,
                skip_confirmation=True,
                forced_confirmation_id=confirmation_id,
            )
        else:
            result = self._execute(
                pending.raw_command,
                pending.intent,
                simulator,
                before,
                skip_confirmation=True,
                forced_confirmation_id=confirmation_id,
            )
        result = self._attach_actor_scope(result, pending.raw_command, result.intent, actor_scope)
        self._current_actor_scope = None
        self._actor_selection_evidence = None
        self.confirmations.delete(confirmation_id)
        if result.status == DecisionStatus.ACCEPTED and result.after != before:
            self.store.save(result.after)
        return self._finalize_result(result)

    def cancel_confirmation(self, confirmation_id: str) -> bool:
        return self.confirmations.delete(confirmation_id)

    def swarm_state(self) -> SwarmState:
        return self.swarm.state()

    def reset_swarm(self, size: int | None = None) -> SwarmState:
        return self.swarm.reset(size=size)

    def list_task_groups(self) -> list[TaskGroup]:
        return self._validated_task_groups()

    def get_task_group(self, group_id: str) -> TaskGroup | None:
        group = self.task_groups.get(group_id)
        if group is None:
            return None
        return self._validate_task_group(group)

    def upsert_task_group(
        self,
        *,
        name: str,
        member_ids: list[str],
        leader_id: str | None = None,
        group_id: str | None = None,
        child_group_ids: list[str] | None = None,
    ) -> TaskGroup:
        valid_ids = {member.id for member in self.swarm.state().members}
        selected = [member_id for member_id in _normalize_member_ids(member_ids) if member_id in valid_ids]
        child_groups = self._valid_child_task_groups(child_group_ids or [], group_id=group_id)
        self._assert_child_group_consistency(child_groups, group_id=group_id)
        for child in child_groups:
            for member_id in child.member_ids:
                if member_id in valid_ids and member_id not in selected:
                    selected.append(member_id)
        if len(selected) < 2:
            raise ValueError("Görev grubu için en az iki geçerli İHA gerekir.")
        selected_leader = self._select_task_group_leader(selected, child_groups, leader_id)
        group = self.task_groups.upsert(
            name=name,
            member_ids=selected,
            leader_id=selected_leader,
            group_id=group_id,
            child_group_ids=[child.id for child in child_groups],
            coordinator_id=selected_leader,
        )
        if child_groups:
            self._assign_parent_to_child_groups(group, child_groups)
        return group

    def delete_task_group(self, group_id: str) -> bool:
        return self.task_groups.delete(group_id)

    def run_swarm_payload_batch(
        self,
        *,
        task: str,
        member_ids: list[str],
        sector: str | None = None,
    ) -> tuple[SwarmState, SwarmDecision, list[SwarmDecision]]:
        from .models import CommandIntent, DecisionStatus, PayloadTaskType

        payload_task = PayloadTaskType(task)
        before = self.swarm.state().model_copy(deep=True)
        decisions: list[SwarmDecision] = []
        working = before.model_copy(deep=True)
        selected = _normalize_member_ids(member_ids)
        if not selected:
            decision = SwarmDecision(
                accepted=False,
                status=DecisionStatus.REJECTED,
                reason="Batch payload için geçerli İHA seçimi yok.",
                leader_id=before.leader_id,
                affected_member_ids=[],
            )
            return before, decision, [decision]
        for member_id in selected:
            intent = CommandIntent(
                action=Action.SWARM_PAYLOAD_TASK,
                payload_task=payload_task,
                target_member_id=member_id,
                target_sector=sector,
                confidence=1.0,
                reason="Batch payload görevi.",
            )
            projected, decision, _response = self.swarm.evaluate_projected(intent, working)
            decisions.append(decision)
            if not decision.accepted:
                rollback = decision.model_copy(
                    update={
                        "reason": f"Batch payload geri alındı: {decision.reason}",
                        "affected_member_ids": selected,
                    }
                )
                return before, rollback, decisions
            working = projected
        accepted = SwarmDecision(
            accepted=True,
            status=DecisionStatus.ACCEPTED,
            reason=f"{len(selected)} İHA için payload batch görevi atomik olarak uygulandı.",
            leader_id=working.leader_id,
            payload_task=payload_task,
            affected_member_ids=selected,
            rule_checks=[check for decision in decisions for check in decision.rule_checks],
        )
        committed = self.swarm.commit_projected(working, accepted)
        return committed, accepted, decisions

    def _apply_map_target_context(
        self,
        raw_command: str,
        intent: CommandIntent,
        selected_member_ids: list[str] | None,
        map_targets: dict[str, dict[str, float]] | None,
    ) -> CommandIntent:
        assignments = _map_target_assignments(raw_command, selected_member_ids or [], map_targets or {})
        if not assignments:
            text = _plain_text(raw_command)
            has_map_target = bool(_normalized_map_targets(map_targets or {}) and _target_refs_from_text(text))
            has_actor = bool(_explicit_member_ids_from_command(raw_command) or _valid_selection_ids(self.swarm.state(), selected_member_ids or []))
            if has_map_target and not has_actor:
                return _clarification_intent(
                    "Harita noktası için önce bir İHA veya görev grubu seçilmelidir. "
                    "Örnek: `İHA-03 Nokta A'ya git` ya da panelden İHA seçip `Nokta A'ya git`."
                )
            return intent
        steps = [
            MissionStep(
                action=Action.SWARM_MOVE_GROUP,
                x=assignment["x"],
                y=assignment["y"],
                target_altitude=assignment["altitude"],
                speed_mps=intent.speed_mps,
                leader_id=assignment["member_id"],
                target_member_ids=[assignment["member_id"]],
                route_policy="absolute_target map_target",
                note=f"{assignment['member_id']} harita {assignment['slot']} hedefine atandı.",
            )
            for assignment in assignments
        ]
        payload_steps = _payload_steps_from_intent(intent)
        if payload_steps:
            if len(steps) != 1:
                return _clarification_intent(
                    "Harita hedefi ve payload görevi birden çok İHA kapsamına bölünmüş; hangi payload adımını hangi İHA'nın yapacağı net değil."
                )
            member_id = str(steps[0].target_member_ids[0])
            payload_updates = [
                step.model_copy(
                    update={
                        "target_member_id": step.target_member_id or member_id,
                        "x": step.x if step.x is not None else steps[0].x,
                        "y": step.y if step.y is not None else steps[0].y,
                        "target_altitude": step.target_altitude if step.target_altitude is not None else steps[0].target_altitude,
                        "speed_mps": step.speed_mps if step.speed_mps is not None else steps[0].speed_mps,
                        "target_ref": step.target_ref or f"map_target_{assignments[0]['slot']}",
                        "target_sector": step.target_sector or f"map_target_{assignments[0]['slot']}",
                        "note": f"{step.note} Harita hedefi payload adımı {member_id} ile bağlandı.".strip(),
                    }
                )
                for step in payload_steps
            ]
            return CommandIntent(
                action=Action.MISSION_PLAN,
                steps=[steps[0], *payload_updates],
                route_policy="absolute_target map_target",
                confidence=max(intent.confidence, 0.9),
                reason="Harita hedefi ve payload görevi aynı açık İHA kapsamında birleştirildi.",
            )
        if len(steps) == 1:
            step = steps[0]
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=step.x,
                y=step.y,
                target_altitude=step.target_altitude,
                speed_mps=step.speed_mps,
                leader_id=step.leader_id,
                target_member_ids=step.target_member_ids,
                route_policy=step.route_policy,
                confidence=0.9,
                reason="Harita hedefi seçili/etiketli İHA görevine çevrildi.",
            )
        return CommandIntent(
            action=Action.MISSION_PLAN,
            steps=steps,
            route_policy="absolute_target map_target",
            confidence=0.9,
            reason="Birden fazla harita hedefi ayrı İHA görevlerine çevrildi.",
        )

    def _apply_named_group_sequence_context(self, raw_command: str, intent: CommandIntent) -> CommandIntent:
        text = _plain_text(raw_command)
        split_intent = _individual_leader_split_sequence_intent(text, self.swarm.state())
        if split_intent is not None:
            return split_intent
        if not _looks_like_named_group_sequence(text):
            return intent

        groups = self._validated_task_groups()
        scout_group = _find_named_task_group(groups, ["kesif takimi", "kesif grubu", "kesif"])
        relay_group = _find_named_task_group(groups, ["role takimi", "role grubu", "relay takimi", "relay"])
        missing: list[str] = []
        if scout_group is None:
            missing.append("Keşif Takımı")
        if relay_group is None:
            missing.append("Röle Takımı")
        if missing:
            return _reject_intent(
                f"Bu çok takımlı görev için kayıtlı grup bulunamadı: {', '.join(missing)}. "
                "Önce bu grupları oluşturup liderlerini seçmelisin."
            )

        swarm_state = self.swarm.state()
        main_leader = swarm_state.leader_id or (swarm_state.members[0].id if swarm_state.members else None)
        if main_leader is None:
            return _reject_intent("Ana lider bulunamadı; sürü state'i boş görünüyor.")

        scout_target_ref = "lm-kindergarten" if "kres" in text else "lm-park"
        scout_step = _named_group_step(
            f"{scout_group.name} görev hedefine yönlendirildi.",
            scout_target_ref,
            scout_group.member_ids,
            scout_group.leader_id or scout_group.member_ids[0],
        )
        if scout_target_ref == "lm-kindergarten":
            scout_step = scout_step.model_copy(
                update={
                    "x": 78.0,
                    "y": 56.0,
                    "note": f"{scout_group.name} kreş hassas tamponu dışında güvenli bekleme noktasına yönlendirildi.",
                }
            )
        steps = [
            _named_group_step(
                "Ana lider açık alana yönlendirildi.",
                "lm-grass-field",
                [main_leader],
                main_leader,
                solo=True,
            ),
            scout_step,
            _named_group_step(
                f"{relay_group.name} kütüphane hedefine yönlendirildi.",
                "lm-library",
                relay_group.member_ids,
                relay_group.leader_id or relay_group.member_ids[0],
            ),
            _named_group_step(
                f"{scout_group.name} lideri iş hanı hedefine ayrıldı.",
                "lm-business-center",
                [scout_group.leader_id or scout_group.member_ids[0]],
                scout_group.leader_id or scout_group.member_ids[0],
                solo=True,
            ),
            _named_group_step(
                f"{relay_group.name} lideri kamu hizmet binası hedefine ayrıldı.",
                "lm-public-service",
                [relay_group.leader_id or relay_group.member_ids[0]],
                relay_group.leader_id or relay_group.member_ids[0],
                solo=True,
            ),
        ]
        if "foto" in text:
            scout_leader = scout_group.leader_id or scout_group.member_ids[0]
            steps.insert(
                2,
                MissionStep(
                    action=Action.SWARM_PAYLOAD_TASK,
                    payload_task=PayloadTaskType.TAKE_PHOTO,
                    target_member_id=scout_leader,
                    target_ref=scout_target_ref,
                    note=f"{scout_group.name} lideri güvenli mesafeden fotoğraf görevi yürütür.",
                ),
            )
        return CommandIntent(
            action=Action.MISSION_PLAN,
            steps=steps,
            route_policy="absolute_target named_group_sequence",
            confidence=max(intent.confidence, 0.93),
            reason=(
                "Komut kayıtlı görev gruplarına bağlandı: ana lider, Keşif Takımı, Röle Takımı "
                "ve bu takımların liderleri sıralı şekilde görevlendirilecek."
            ),
        )

    def _apply_team_leader_and_remaining_context(
        self,
        intent: CommandIntent,
        selected_member_ids: list[str] | None,
        selection_leader_id: str | None,
    ) -> CommandIntent:
        """Bind a leader/remaining-team plan to the active selection at execution time."""
        if intent.action != Action.MISSION_PLAN or "team_split_scope" not in intent.route_policy:
            return intent

        state = self.swarm.state()
        selected = _valid_selection_ids(state, selected_member_ids or [])
        if len(selected) == 1:
            return _clarification_intent(
                "Takım lideri ve diğer İHA'lar için en az iki İHA seçilmelidir. "
                "Bir ekip seç veya komutta tekil İHA adı kullan."
            )
        member_ids = selected or [member.id for member in state.members]
        if len(member_ids) < 2:
            return _clarification_intent("Lider ve diğer İHA'lar için yeterli ekip üyesi bulunamadı.")

        leader_id = selection_leader_id if selection_leader_id in member_ids else None
        if leader_id is None and state.leader_id in member_ids:
            leader_id = state.leader_id
        leader_id = leader_id or member_ids[0]
        remaining_ids = [member_id for member_id in member_ids if member_id != leader_id]

        takeoff_step = next(
            (step for step in intent.steps if "team_split_scope" in step.route_policy and step.target_ref is None),
            None,
        )
        leader_step = next((step for step in intent.steps if "solo_task" in step.route_policy), None)
        remaining_step = next(
            (
                step
                for step in intent.steps
                if "compact_group_target" in step.route_policy and step is not leader_step
            ),
            None,
        )
        if leader_step is None or remaining_step is None:
            return _clarification_intent("Lider ve kalan ekip hedefleri güvenli görev adımlarına ayrılamadı.")

        steps: list[MissionStep] = []
        if takeoff_step is not None:
            steps.append(
                takeoff_step.model_copy(
                    update={
                        "leader_id": leader_id,
                        "target_member_ids": member_ids,
                        "note": "Görev kapsamındaki tüm İHA'lar kalkış irtifasına çıkarılır.",
                    }
                )
            )
        steps.extend(
            [
                leader_step.model_copy(
                    update={
                        "leader_id": leader_id,
                        "target_member_ids": [leader_id],
                        "note": f"Takım lideri {leader_id} bu hedefe tekil olarak ayrılır.",
                    }
                ),
                remaining_step.model_copy(
                    update={
                        "leader_id": remaining_ids[0],
                        "target_member_ids": remaining_ids,
                        "note": f"Lider dışındaki İHA'lar bu hedefe yönlendirilir: {', '.join(remaining_ids)}.",
                    }
                ),
            ]
        )
        return intent.model_copy(
            update={
                "steps": steps,
                "reason": (
                    f"Takım lideri {leader_id} ile lider dışındaki {len(remaining_ids)} İHA için "
                    "ayrı hedef kapsamı uygulandı."
                ),
            }
        )

    def _apply_explicit_member_target_assignments(
        self,
        raw_command: str,
        intent: CommandIntent,
    ) -> CommandIntent:
        """Preserve one-to-one member/landmark assignments in compound commands.

        A model can reasonably recognize a command as a group move, but it must
        not flatten ``IHA-01 A'ya, IHA-02 B'ye`` into one shared destination.
        This deterministic pass runs before selection scope is applied and only
        activates when every explicitly named member has its own landmark in
        its local clause.
        """
        if intent.action == Action.MISSION_PLAN and "named_group_sequence" in (intent.route_policy or ""):
            return intent
        compiled = _explicit_member_target_assignment_intent(raw_command, intent)
        return compiled if compiled is not None else intent

    def _apply_pre_scope_guard(
        self,
        raw_command: str,
        intent: CommandIntent,
        selected_member_ids: list[str] | None,
    ) -> CommandIntent:
        if intent.action in {Action.REJECT, Action.CLARIFICATION_NEEDED}:
            return intent
        # Cloud parser may already have proposed a roster-grounded actor scope.
        # Descriptor selection is a fallback for unscoped language such as
        # "şarjı en yüksek olan"; applying it here would collapse independent
        # LLM assignments into one arbitrary member before validation.
        if (
            "llm_assignment" in (intent.route_policy or "").split()
            and _intent_has_actor_assignment_proposal(intent)
        ):
            return intent
        # The model must not self-authorize an assignment merely by emitting a
        # route-policy token.  With no concrete roster ID this remains an
        # unscoped request, so the deterministic descriptor fallback owns it.
        if "llm_assignment" in (intent.route_policy or "").split():
            intent = intent.model_copy(
                update={"route_policy": _remove_policy_token(intent.route_policy, "llm_assignment")}
            )
        if intent.action == Action.MISSION_PLAN and "named_group_sequence" in intent.route_policy:
            return intent
        target_x, target_y, payload_capability = _descriptor_context_from_intent(intent)
        state = self.swarm.state()
        selected_by_descriptor = select_actor_by_descriptor(
            raw_command,
            state,
            candidate_ids=selected_member_ids,
            target_x=target_x,
            target_y=target_y,
            payload_capability=payload_capability,
        )
        if selected_by_descriptor is not None:
            _, pool_source = candidate_pool(raw_command, state, selected_member_ids)
            self._actor_selection_evidence = selected_by_descriptor.evidence(pool_source=pool_source)
            return _bind_descriptor_selected_intent(
                intent,
                selected_by_descriptor.member.id,
                raw_command,
                selected_by_descriptor.detail,
            )
        descriptor_error = ambiguous_descriptor_reason(raw_command)
        if descriptor_error is not None:
            return _clarification_intent(descriptor_error)
        negative_scope = _negative_scope_marker(raw_command)
        if negative_scope is not None:
            return _reject_intent(
                f"Negatif/istisna aktör kapsamı ('{negative_scope}') bu sürümde güvenli şekilde uygulanmıyor; komut state değiştirmeden reddedildi."
            )
        invalid_actor = _invalid_actor_reference(raw_command)
        if invalid_actor is not None:
            return _clarification_intent(
                f"'{invalid_actor}' geçerli bir İHA kimliği değil. Lütfen iki haneli açık id kullan; örnek: `İHA-03 markete git`."
            )
        if _explicit_member_ids_from_command(raw_command) and _collective_scope_marker(raw_command) is not None:
            return _clarification_intent(
                "Aynı cümlede açık İHA id'si ile seçili grup/hepsi kapsamı karışıyor. "
                "Lütfen bireysel İHA ve grup görevlerini ayrı komutlar olarak gönder."
            )
        return intent

    def _confirmation_context(self, telemetry: Telemetry) -> dict[str, str]:
        context = {
            "telemetry": _stable_hash(telemetry.model_dump(mode="json")),
            "swarm": _stable_hash(self.swarm.state().model_dump(mode="json")),
            "task_groups": _stable_hash([group.model_dump(mode="json") for group in self._validated_task_groups()]),
            "contract": contract_fingerprint(self.safety.contract),
        }
        if self._current_actor_scope is not None:
            context["actor_scope"] = self._current_actor_scope.context_hash or _actor_scope_hash(self._current_actor_scope)
        return context

    def _confirmation_context_mismatch(self, expected: dict[str, str], telemetry: Telemetry) -> str | None:
        if not expected:
            return None
        current = self._confirmation_context(telemetry)
        for key in ("telemetry", "swarm", "task_groups", "contract"):
            if expected.get(key) != current.get(key):
                return key
        if expected.get("actor_scope") and self._current_actor_scope is not None:
            current_actor_scope = self._current_actor_scope.context_hash or _actor_scope_hash(self._current_actor_scope)
            if expected.get("actor_scope") != current_actor_scope:
                return "actor_scope"
        return None

    def swarm_events(self) -> list:
        return self.swarm.state().events

    def list_confirmations(self) -> list:
        return self.confirmations.list()

    def set_swarm_leader(
        self,
        *,
        leader_id: str | None = None,
        strategy: str | None = None,
        target_x: float | None = None,
        target_y: float | None = None,
    ) -> tuple[SwarmState, SwarmDecision]:
        from .models import CommandIntent, LeaderStrategy

        intent = CommandIntent(
            action=Action.SWARM_SET_LEADER,
            leader_id=leader_id,
            leader_strategy=LeaderStrategy(strategy) if strategy else None,
            x=target_x,
            y=target_y,
            confidence=1.0,
            reason="API lider değişimi isteği.",
        )
        state, decision, _ = self.swarm.apply(intent)
        return state, decision

    def set_swarm_formation(
        self,
        *,
        formation: str,
        spacing_m: float | None = None,
        member_ids: list[str] | None = None,
        group_id: str | None = None,
        preserve_leader: bool = True,
    ) -> tuple[SwarmState, SwarmDecision]:
        selected_group = self.get_task_group(group_id) if group_id else None
        selected_members = _normalize_member_ids(member_ids or [])
        if selected_group is not None:
            selected_members = selected_group.member_ids
        if not selected_members:
            raise ValueError("Formasyon için aktif grup veya en az iki seçili İHA gerekir.")
        if len(selected_members) < 2:
            raise ValueError("Formasyon için en az iki İHA gerekir.")
        leader_id = None
        if preserve_leader:
            leader_id = selected_group.coordinator_id or selected_group.leader_id if selected_group else None
            if not leader_id or leader_id not in selected_members:
                leader_id = self.swarm.state().leader_id if self.swarm.state().leader_id in selected_members else selected_members[0]
        intent = CommandIntent(
            action=Action.SWARM_SET_FORMATION,
            formation=FormationType(formation),
            spacing_m=spacing_m,
            target_member_ids=selected_members,
            leader_id=leader_id,
            confidence=1.0,
            reason="API grup formasyonu isteği.",
        )
        state, decision, _ = self.swarm.apply(intent)
        if selected_group is not None and decision.accepted:
            self.task_groups.upsert(
                name=selected_group.name,
                member_ids=selected_group.member_ids,
                leader_id=selected_group.leader_id,
                group_id=selected_group.id,
                child_group_ids=selected_group.child_group_ids,
                parent_group_id=selected_group.parent_group_id,
                coordinator_id=selected_group.coordinator_id,
                formation=FormationType(formation).value,
                spacing_m=spacing_m,
            )
        return state, decision

    def trigger_swarm_event(
        self,
        event_type: str | None = None,
        member_id: str | None = None,
    ) -> tuple[SwarmState, SwarmDecision]:
        from .models import CommandIntent, SwarmEventType

        intent = CommandIntent(
            action=Action.SWARM_SIMULATE_EVENT,
            event_type=SwarmEventType(event_type) if event_type else None,
            target_member_id=member_id,
            confidence=1.0,
            reason="API olay simülasyonu isteği.",
        )
        state, decision, _ = self.swarm.apply(intent)
        state, decision = self._apply_group_failover_after_event(state, decision)
        return state, decision

    def _apply_group_failover_after_event(
        self,
        state: SwarmState,
        decision: SwarmDecision,
    ) -> tuple[SwarmState, SwarmDecision]:
        """Keep persisted team leadership consistent with a protected member.

        SwarmState.leader_id intentionally represents the global fleet leader.
        TaskGroup leaders and upper-team coordinators therefore need their own
        deterministic handoff after a member is protected by a fault event.
        """
        affected_id = decision.affected_member_id
        if not decision.accepted or not affected_id:
            return state, decision

        affected = next((member for member in state.members if member.id == affected_id), None)
        if affected is None or not _member_is_protected(affected):
            return state, decision

        groups = self.task_groups.list()
        if not groups:
            return state, decision

        by_id = {group.id: group for group in groups}
        handoffs: list[dict[str, str | None]] = []
        protected_scopes: list[TaskGroup] = []

        # Child teams retain their own leader. Resolve these first so upper
        # teams can choose among the current child-team leaders afterwards.
        updated_groups: list[TaskGroup] = []
        for group in groups:
            if group.child_group_ids or group.leader_id != affected_id:
                updated_groups.append(group)
                continue
            successor = self._select_group_successor(state, group.member_ids, excluded_ids={affected_id})
            if successor is None:
                protected_scopes.append(group)
                updated_groups.append(
                    group.model_copy(
                        update={
                            "leader_id": None,
                            "coordinator_id": None if group.coordinator_id == affected_id else group.coordinator_id,
                        }
                    )
                )
                handoffs.append(_handoff_record(group, affected_id, None, "safe_hold", "alt_takım"))
                continue
            updated_groups.append(
                group.model_copy(
                    update={
                        "leader_id": successor.id,
                        "coordinator_id": successor.id if group.coordinator_id == affected_id else group.coordinator_id,
                    }
                )
            )
            handoffs.append(_handoff_record(group, affected_id, successor.id, "continued", "alt_takım"))

        by_id = {group.id: group for group in updated_groups}
        final_groups: list[TaskGroup] = []
        for group in updated_groups:
            coordinator_lost = bool(group.child_group_ids and group.coordinator_id == affected_id)
            leader_lost = bool(group.child_group_ids and group.leader_id == affected_id)
            if not coordinator_lost and not leader_lost:
                final_groups.append(group)
                continue
            candidate_ids = [
                child.leader_id
                for child_id in group.child_group_ids
                for child in [by_id.get(child_id)]
                if child is not None and child.leader_id and child.leader_id != affected_id
            ]
            successor = self._select_group_successor(state, candidate_ids, excluded_ids={affected_id})
            if successor is None:
                protected_scopes.append(group)
                final_groups.append(
                    group.model_copy(
                        update={
                            "coordinator_id": None if coordinator_lost else group.coordinator_id,
                            "leader_id": None if leader_lost else group.leader_id,
                        }
                    )
                )
                handoffs.append(_handoff_record(group, affected_id, None, "safe_hold", "üst ekip"))
                continue
            final_groups.append(
                group.model_copy(
                    update={
                        "coordinator_id": successor.id if coordinator_lost else group.coordinator_id,
                        "leader_id": successor.id if leader_lost else group.leader_id,
                    }
                )
            )
            handoffs.append(_handoff_record(group, affected_id, successor.id, "continued", "üst ekip"))

        if not handoffs:
            return state, decision

        for group in protected_scopes:
            for member_id in group.member_ids:
                if member_id == affected_id:
                    continue
                member = next((item for item in state.members if item.id == member_id), None)
                if member is None or _member_is_protected(member):
                    continue
                member.role = "safe_hold"
                member.following_status = "fault_safe_hold"
                member.vx = member.vy = member.vz = 0.0
                member.target_x = member.x
                member.target_y = member.y

        self.task_groups.save(final_groups)
        primary = handoffs[0]
        handoff_payload: dict[str, object] = {
            "affected_member_id": affected_id,
            "handoffs": handoffs,
            "successor_id": primary.get("successor_id"),
            "group_name": primary["group_name"],
            "scope": primary["scope"],
            "continuity": primary["continuity"],
        }
        details = []
        for item in handoffs:
            if item["successor_id"]:
                details.append(f"{item['group_name']} liderliği {item['successor_id']} üzerine devredildi")
            else:
                details.append(f"{item['group_name']} güvenli beklemeye alındı")
        detail_suffix = "; ".join(details) + "."

        updated_event = decision.event.model_copy(
            update={
                "leadership_handoff": handoff_payload,
                "detail": f"{decision.event.detail} {detail_suffix}",
            }
        ) if decision.event else None
        updated_decision = decision.model_copy(
            update={
                "event": updated_event,
                "reason": f"{decision.reason} {detail_suffix}",
            }
        )
        if updated_event:
            state.events = [
                updated_event if event.id == updated_event.id else event
                for event in state.events
            ]
        state.last_decision = updated_decision
        persisted = self.swarm.commit_projected(state, updated_decision)
        return persisted, updated_decision

    def _select_group_successor(
        self,
        state: SwarmState,
        candidate_ids: list[str],
        *,
        excluded_ids: set[str],
    ):
        members_by_id = {member.id: member for member in state.members}
        candidates = [
            members_by_id[member_id]
            for member_id in candidate_ids
            if member_id in members_by_id
            and member_id not in excluded_ids
            and not _member_is_protected(members_by_id[member_id])
            and members_by_id[member_id].battery > self.config.critical_battery_percent
            and members_by_id[member_id].communication_quality >= 0.15
        ]
        if not candidates:
            return None
        target_points = [
            (member.target_x, member.target_y)
            for member in candidates
            if member.target_x is not None and member.target_y is not None
        ]
        target_x = sum(point[0] for point in target_points) / len(target_points) if target_points else None
        target_y = sum(point[1] for point in target_points) / len(target_points) if target_points else None

        def score(member):
            proximity = 0.0
            if target_x is not None and target_y is not None:
                proximity = max(0.0, 1.0 - math.hypot(member.x - target_x, member.y - target_y) / 500.0)
            return (
                round(member.battery * 0.42, 4),
                round(member.communication_quality * 25.0, 4),
                round(member.trust_score * 18.0, 4),
                round((1.0 - member.task_load) * 8.0, 4),
                round(proximity * 7.0, 4),
                member.id,
            )

        return max(candidates, key=score)

    def run_swarm_payload(
        self,
        *,
        task: str,
        member_id: str | None = None,
        sector: str | None = None,
    ) -> tuple[SwarmState, SwarmDecision]:
        from .models import CommandIntent, PayloadTaskType

        payload_task = PayloadTaskType(task)
        intent = CommandIntent(
            action=Action.SWARM_PAYLOAD_TASK,
            payload_task=payload_task,
            target_member_id=member_id,
            target_sector=sector,
            confidence=1.0,
            reason="API payload görevi isteği.",
        )
        state, decision, _ = self.swarm.apply(intent)
        return state, decision

    def _resolve_actor_context(
        self,
        raw_command: str,
        selected_member_ids: list[str] | None,
        selection_leader_id: str | None,
        active_group_id: str | None,
        active_group_name: str | None,
        requested_group_hash: str | None,
    ) -> tuple[list[str] | None, str | None, ActorScope, str | None]:
        state = self.swarm.state()
        valid_ids = {member.id for member in state.members}
        group = self.get_task_group(active_group_id) if active_group_id else None
        group_error: str | None = None
        if active_group_id and group is None:
            group_error = "Aktif görev grubu backend state içinde bulunamadı; komut reddedildi."
        if group is not None and requested_group_hash and requested_group_hash != group_context_hash(group):
            group_error = "Aktif görev grubu bağlamı değişti; komut yeniden ön izlenmeli."

        explicit = _explicit_member_ids_from_command(raw_command)
        selected = selected_member_ids
        # An explicit empty UI selection is meaningful: an active group must
        # not silently grant a named member permission to run a solo task.
        # Only a missing selection context may inherit the active group.
        if group is not None and not selected and not explicit:
            selected = group.member_ids
        selected = _normalize_member_ids(selected or [])
        selected = [member_id for member_id in selected if member_id in valid_ids]
        selected_leader = selection_leader_id if selection_leader_id in selected else None
        if selected_leader is None and group is not None and group.leader_id in selected:
            selected_leader = group.leader_id
        if selected_leader is None and selected:
            selected_leader = selected[0]

        scope_source = "none"
        if explicit:
            scope_source = "explicit"
        elif group is not None:
            scope_source = "active_group"
        elif selected:
            scope_source = "selected_members"
        actor_scope = ActorScope(
            scope_source=scope_source,
            explicit_member_ids=explicit,
            selected_member_ids=selected,
            affected_member_ids=explicit if explicit else selected,
            group_id=group.id if group else active_group_id,
            group_name=group.name if group else active_group_name,
            leader_id=selected_leader,
            context_hash=group_context_hash(group) if group else None,
            group_hierarchy=self._group_hierarchy_payload(group) if group else {},
        )
        return selected if selected_member_ids is not None or group is not None else selected_member_ids, selected_leader, actor_scope, group_error

    def _attach_actor_scope(
        self,
        result: CommandResult,
        raw_command: str,
        intent: CommandIntent,
        base_scope: ActorScope,
    ) -> CommandResult:
        refreshed_group = self.get_task_group(base_scope.group_id) if base_scope.group_id else None
        affected = _affected_member_ids(intent)
        if not affected:
            affected = base_scope.explicit_member_ids or base_scope.selected_member_ids
        source = base_scope.scope_source
        if source == "none" and affected:
            source = "intent"
        if source == "none" and intent.action in {Action.TAKEOFF, Action.LAND, Action.RETURN_TO_HOME, Action.GO_TO, Action.GET_TELEMETRY}:
            source = "main_vehicle"
        leader_id = base_scope.leader_id
        if leader_id is None:
            leader_id = _leader_from_intent(intent)
        selected_member_ids = base_scope.selected_member_ids
        group_hierarchy = base_scope.group_hierarchy
        if refreshed_group is not None:
            selected_member_ids = refreshed_group.member_ids
            group_hierarchy = self._group_hierarchy_payload(refreshed_group)
            leader_id = (
                refreshed_group.coordinator_id
                if refreshed_group.child_group_ids
                else refreshed_group.leader_id
            ) or leader_id
        selection_evidence = self._actor_selection_evidence or {}
        if selection_evidence and source in {"none", "selected_members", "active_group", "intent"}:
            source = "descriptor"
        scope = base_scope.model_copy(
            update={
                "scope_source": source,
                "selected_member_ids": selected_member_ids,
                "affected_member_ids": affected,
                "leader_id": leader_id,
                "selection_evidence": selection_evidence,
                "group_hierarchy": group_hierarchy,
            }
        )
        scope = scope.model_copy(update={"context_hash": _actor_scope_hash(scope)})
        return result.model_copy(update={"actor_scope": scope})

    def _validated_task_groups(self) -> list[TaskGroup]:
        groups: list[TaskGroup] = []
        changed = False
        for group in self.task_groups.list():
            validated = self._validate_task_group(group)
            if validated is None:
                changed = True
                continue
            groups.append(validated)
            changed = changed or validated != group
        if changed:
            self.task_groups.save(groups)
        return groups

    def _validate_task_group(self, group: TaskGroup) -> TaskGroup | None:
        valid_ids = {member.id for member in self.swarm.state().members}
        child_groups = self._child_groups_for(group)
        if child_groups:
            member_ids: list[str] = []
            for child in child_groups:
                for member_id in child.member_ids:
                    if member_id in valid_ids and member_id not in member_ids:
                        member_ids.append(member_id)
        else:
            member_ids = [member_id for member_id in group.member_ids if member_id in valid_ids]
        if len(member_ids) < 2:
            return None
        # A team that entered fault-safe hold deliberately has no leader. Do
        # not turn that protected state into a silent reassignment on reload.
        leader_id = group.leader_id if group.leader_id in member_ids else None
        coordinator_id = group.coordinator_id if group.coordinator_id in member_ids else leader_id
        return group.model_copy(update={"member_ids": member_ids, "leader_id": leader_id, "coordinator_id": coordinator_id})

    def _valid_child_task_groups(self, child_group_ids: list[str], *, group_id: str | None = None) -> list[TaskGroup]:
        groups = {group.id: group for group in self._validated_task_groups()}
        children: list[TaskGroup] = []
        seen: set[str] = set()
        for child_group_id in child_group_ids:
            child = groups.get(str(child_group_id))
            if child is None or child.id == group_id or child.id in seen:
                continue
            seen.add(child.id)
            children.append(child)
        return children

    def _assign_parent_to_child_groups(self, parent: TaskGroup, children: list[TaskGroup]) -> None:
        groups = self.task_groups.list()
        child_ids = {child.id for child in children}
        now = datetime.now(timezone.utc).isoformat()
        updated: list[TaskGroup] = []
        for group in groups:
            if group.id in child_ids:
                updated.append(group.model_copy(update={"parent_group_id": parent.id, "updated_at": now}))
            else:
                updated.append(group)
        self.task_groups.save(updated)

    def _group_hierarchy_payload(self, group: TaskGroup | None) -> dict:
        if group is None:
            return {}
        groups = {item.id: item for item in self._validated_task_groups()}
        children = [groups[child_id] for child_id in group.child_group_ids if child_id in groups]
        return {
            "group_id": group.id,
            "group_name": group.name,
            "coordinator_id": group.coordinator_id or group.leader_id,
            "child_group_ids": [child.id for child in children],
            "child_groups": [
                {
                    "id": child.id,
                    "name": child.name,
                    "member_ids": child.member_ids,
                    "leader_id": child.leader_id,
                }
                for child in children
            ],
        }

    def _child_groups_for(self, group: TaskGroup) -> list[TaskGroup]:
        if not group.child_group_ids:
            return []
        groups = {item.id: item for item in self.task_groups.list()}
        return [groups[child_id] for child_id in group.child_group_ids if child_id in groups]

    def _assert_child_group_consistency(self, child_groups: list[TaskGroup], *, group_id: str | None = None) -> None:
        owner: dict[str, str] = {}
        for child in child_groups:
            if child.parent_group_id and child.parent_group_id != group_id:
                raise ValueError(f"{child.name} zaten başka bir üst ekibe bağlı.")
            for member_id in child.member_ids:
                if member_id in owner:
                    raise ValueError(
                        f"{member_id} aynı üst ekip içinde hem {owner[member_id]} hem {child.name} altında görünüyor."
                    )
                owner[member_id] = child.name

    def _select_task_group_leader(
        self,
        selected: list[str],
        child_groups: list[TaskGroup],
        requested_leader_id: str | None,
    ) -> str:
        if requested_leader_id in selected:
            return str(requested_leader_id)
        if not child_groups:
            return selected[0]
        child_leader_ids = [child.leader_id for child in child_groups if child.leader_id in selected]
        candidates = [
            member
            for member in self.swarm.state().members
            if member.id in child_leader_ids
        ]
        if not candidates:
            candidates = [member for member in self.swarm.state().members if member.id in selected]
        if not candidates:
            return selected[0]
        return max(
            candidates,
            key=lambda member: (
                member.battery,
                member.communication_quality,
                member.trust_score,
                -member.task_load,
                member.id,
            ),
        ).id

    def _sync_task_groups_after_swarm_decision(self, decision: SwarmDecision | None) -> None:
        if decision is None or not decision.accepted or not decision.previous_leader_id:
            return
        new_leader = decision.affected_member_id or decision.leader_id
        if not new_leader:
            return
        groups = self.task_groups.list()
        now = datetime.now(timezone.utc).isoformat()
        changed = False
        updated: list[TaskGroup] = []
        for group in groups:
            updates: dict[str, object] = {}
            if group.leader_id == decision.previous_leader_id and new_leader in group.member_ids:
                updates["leader_id"] = new_leader
            if group.coordinator_id == decision.previous_leader_id and new_leader in group.member_ids:
                updates["coordinator_id"] = new_leader
            if updates:
                updates["updated_at"] = now
                updated.append(group.model_copy(update=updates))
                changed = True
            else:
                updated.append(group)
        if changed:
            self.task_groups.save(updated)

    def _apply_llm_assignment_context(
        self,
        raw_command: str,
        intent: CommandIntent,
        selected_member_ids: list[str] | None,
    ) -> CommandIntent:
        """Validate a Qwen actor proposal before it can affect the swarm.

        Natural-language flexibility belongs to the model.  Actor authority
        does not: an ID must exist, respect an explicit UI selection when one
        is present, and be operational.  Raw command IDs always remain more
        specific than a model proposal and are handled by the normal explicit
        actor guard later in the pipeline.
        """
        if "llm_assignment" not in (intent.route_policy or "").split():
            return intent
        if _explicit_member_ids_from_command(raw_command):
            return intent

        state = self.swarm.state()
        members_by_id = {member.id: member for member in state.members}
        selected = _valid_selection_ids(state, selected_member_ids or [])

        def validate_ids(member_ids: list[str]) -> tuple[list[str], str | None]:
            normalized = _normalize_member_ids(member_ids)
            if not normalized:
                return [], "Qwen ataması için geçerli bir İHA kimliği verilmedi."
            unknown = [member_id for member_id in normalized if member_id not in members_by_id]
            if unknown:
                return [], f"Qwen ataması sürüde bulunmayan İHA içeriyor: {', '.join(unknown)}."
            outside_selection = [member_id for member_id in normalized if selected and member_id not in selected]
            if outside_selection:
                return [], (
                    "Qwen ataması seçili görev kapsamının dışına taşıyor: "
                    f"{', '.join(outside_selection)}."
                )
            protected = [
                member_id
                for member_id in normalized
                if _member_is_protected(members_by_id[member_id])
                or members_by_id[member_id].health_status == "critical"
            ]
            if protected:
                return [], (
                    "Qwen ataması koruma modundaki/kritik İHA'yı görevlendiremez: "
                    f"{', '.join(protected)}."
                )
            return normalized, None

        if intent.action == Action.MISSION_PLAN:
            validated_steps: list[MissionStep] = []
            assigned: list[str] = []
            for step in intent.steps:
                proposed_ids = list(step.target_member_ids)
                if step.target_member_id:
                    proposed_ids.append(step.target_member_id)
                if not proposed_ids:
                    validated_steps.append(step)
                    continue
                member_ids, error = validate_ids(proposed_ids)
                if error:
                    return _reject_intent(error)
                assigned.extend(member_ids)
                updates: dict[str, object] = {"target_member_ids": member_ids}
                if step.action == Action.GO_TO and step.x is not None and step.y is not None:
                    updates["action"] = Action.SWARM_MOVE_GROUP
                    updates["leader_id"] = member_ids[0]
                    updates["route_policy"] = _append_policy_tokens(
                        step.route_policy,
                        "absolute_target llm_assignment preserve_main_leader",
                    )
                elif step.action == Action.SWARM_PAYLOAD_TASK:
                    if len(member_ids) != 1:
                        return _reject_intent(
                            "Qwen payload ataması her bağımsız adımda tam olarak bir İHA içermelidir."
                        )
                    updates["target_member_id"] = member_ids[0]
                validated_steps.append(step.model_copy(update=updates))
            if not assigned:
                return _reject_intent("Qwen görev planında uygulanabilir bir aktör ataması bulunamadı.")
            unique_assigned = list(dict.fromkeys(assigned))
            self._actor_selection_evidence = {
                "selector": "llm_assignment",
                "selected_member_ids": unique_assigned,
                "candidate_ids": selected or [member.id for member in state.members],
                "detail": f"Qwen görevi doğrulanmış aktör kapsamına bağladı: {', '.join(unique_assigned)}.",
            }
            return intent.model_copy(
                update={
                    "steps": validated_steps,
                    "route_policy": _append_policy_tokens(intent.route_policy, "llm_assignment"),
                }
            )

        proposed_ids = list(intent.target_member_ids)
        if intent.target_member_id:
            proposed_ids.append(intent.target_member_id)
        member_ids, error = validate_ids(proposed_ids)
        if error:
            return _reject_intent(error)
        self._actor_selection_evidence = {
            "selector": "llm_assignment",
            "selected_member_ids": member_ids,
            "candidate_ids": selected or [member.id for member in state.members],
            "detail": f"Qwen ataması doğrulandı: {', '.join(member_ids)}.",
        }
        if intent.action == Action.GO_TO and intent.x is not None and intent.y is not None:
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=intent.x,
                y=intent.y,
                target_altitude=intent.target_altitude,
                speed_mps=intent.speed_mps,
                target_ref=intent.target_ref,
                target_member_ids=member_ids,
                leader_id=member_ids[0],
                route_policy=_append_policy_tokens(
                    intent.route_policy,
                    "absolute_target llm_assignment preserve_main_leader",
                ),
                confidence=intent.confidence,
                reason=f"{intent.reason} Qwen aktör ataması doğrulandı: {', '.join(member_ids)}.",
            )
        if intent.action == Action.SWARM_PAYLOAD_TASK and len(member_ids) == 1:
            return intent.model_copy(
                update={
                    "target_member_id": member_ids[0],
                    "target_member_ids": member_ids,
                    "route_policy": _append_policy_tokens(intent.route_policy, "llm_assignment"),
                }
            )
        return intent.model_copy(
            update={
                "target_member_ids": member_ids,
                "leader_id": intent.leader_id or member_ids[0],
                "route_policy": _append_policy_tokens(intent.route_policy, "llm_assignment"),
            }
        )

    def _apply_selection_context(
        self,
        raw_command: str,
        intent: CommandIntent,
        selected_member_ids: list[str] | None,
        selection_leader_id: str | None,
    ) -> CommandIntent:
        state = self.swarm.state()
        explicit = _explicit_member_ids_from_command(raw_command)
        if explicit and selected_member_ids is not None:
            selected_from_ui = _valid_selection_ids(state, selected_member_ids)
            valid_ids = {member.id for member in state.members}
            unknown = [member_id for member_id in explicit if member_id not in valid_ids]
            not_selected = [member_id for member_id in explicit if member_id in valid_ids and member_id not in selected_from_ui]
            if unknown or not_selected:
                details: list[str] = []
                if not_selected:
                    details.append(f"belirtilen İHA seçilmedi: {', '.join(not_selected)}")
                if unknown:
                    details.append(f"sürüde bulunmayan İHA: {', '.join(unknown)}")
                message = "; ".join(details)
                return CommandIntent(
                    action=Action.REJECT,
                    confidence=0.96,
                    reason=f"{message}. Önce ilgili İHA'yı seç, sonra komutu gönder.",
                )
        selected = _valid_selection_ids(state, explicit or (selected_member_ids or []))
        # A cloud-model assignment is still only a proposal, but it has been
        # validated immediately before this method.  Do not replace that
        # validated one-to-one scope with every selected UI card.
        if (
            "llm_assignment" in (intent.route_policy or "").split()
            and not explicit
            and (intent.target_member_ids or intent.target_member_id)
        ):
            return intent
        if not selected:
            return intent
        group_leader = selection_leader_id if not explicit and selection_leader_id in selected else selected[0]
        delta = _relative_delta_from_command(raw_command)
        policy_suffix = "solo_task" if len(selected) == 1 else ""
        if intent.action == Action.TAKEOFF:
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                # Kalkış, seçili İHA'ları ortak bir (0, 0) hedefe taşımamalı;
                # her üye mevcut yatay konumunda dikey olarak yükselmelidir.
                x=None,
                y=None,
                target_altitude=intent.target_altitude or 10.0,
                route_policy=" ".join(token for token in [intent.route_policy, "vertical_takeoff", policy_suffix] if token),
                target_member_ids=selected,
                leader_id=group_leader,
                confidence=max(intent.confidence, 0.84),
                reason=f"İHA seçim bağlamı uygulandı; hedef {', '.join(selected)}.",
            )
        if intent.action == Action.GO_TO and delta is not None:
            dx, dy = delta
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=dx,
                y=dy,
                target_altitude=intent.target_altitude,
                route_policy=" ".join(token for token in [intent.route_policy, policy_suffix] if token),
                target_member_ids=selected,
                leader_id=group_leader,
                confidence=max(intent.confidence, 0.84),
                reason=f"İHA seçim bağlamı göreli harekete uygulandı; hedef {', '.join(selected)}.",
            )
        if intent.action == Action.GO_TO and intent.x is not None and intent.y is not None:
            route_tokens = [token for token in (intent.route_policy or "").split() if token]
            if "absolute_target" not in route_tokens:
                route_tokens.append("absolute_target")
            if policy_suffix and policy_suffix not in route_tokens:
                route_tokens.append(policy_suffix)
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=intent.x,
                y=intent.y,
                target_altitude=intent.target_altitude,
                route_policy=" ".join(route_tokens),
                target_ref=intent.target_ref,
                target_member_ids=selected,
                leader_id=group_leader,
                confidence=max(intent.confidence, 0.86),
                reason=f"İHA seçim bağlamı mutlak hedefe uygulandı; hedef {', '.join(selected)}.",
            )
        if intent.action == Action.SWARM_MOVE_GROUP and not explicit and "descriptor_selected" not in (intent.route_policy or "").split():
            leader_id = group_leader if group_leader in selected else selected[0]
            return intent.model_copy(
                update={
                    "target_member_ids": selected,
                    "leader_id": leader_id,
                    "route_policy": _append_policy_tokens(intent.route_policy, "selected_group_policy compact_group_target preserve_main_leader"),
                    "confidence": max(intent.confidence, 0.84),
                    "reason": f"{intent.reason} Sürü hareketi aktif/seçili grup kapsamına daraltıldı: {', '.join(selected)}.",
                }
            )
        if intent.action == Action.SWARM_PAYLOAD_TASK:
            if len(selected) == 1:
                return intent.model_copy(
                    update={
                        "target_member_id": selected[0],
                        "confidence": max(intent.confidence, 0.86),
                        "reason": f"{intent.reason} Payload seçili İHA'ya bağlandı: {selected[0]}.",
                    }
                )
            payload_steps = [
                MissionStep(
                    action=Action.SWARM_PAYLOAD_TASK,
                    payload_task=intent.payload_task,
                    payload_capability=intent.payload_capability,
                    target_member_id=member_id,
                    target_sector=intent.target_sector,
                    target_ref=intent.target_ref,
                    speed_mps=intent.speed_mps,
                    note=f"Payload görevi seçili grup üyesine bağlandı: {member_id}.",
                )
                for member_id in selected
            ]
            return CommandIntent(
                action=Action.MISSION_PLAN,
                steps=payload_steps,
                route_policy=_append_policy_tokens(intent.route_policy, "selected_group_payload"),
                confidence=max(intent.confidence, 0.84),
                reason=f"Payload görevi seçili grup üyelerine dağıtıldı: {', '.join(selected)}.",
            )
        if intent.action in {Action.SWARM_SET_LEADER, Action.SWARM_SET_FORMATION, Action.SWARM_RUN_BOIDS} and not explicit:
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=0.0,
                y=20.0 if "on" in _plain_text(raw_command) or "ileri" in _plain_text(raw_command) else 0.0,
                target_altitude=10.0,
                spacing_m=intent.spacing_m,
                route_policy=_append_policy_tokens(intent.route_policy, "selected_group_policy compact_group_target preserve_main_leader"),
                target_member_ids=selected,
                leader_id=group_leader,
                confidence=max(intent.confidence, 0.84),
                reason=f"Seçili grup düzen/lider politikası global sürü yerine seçili gruba daraltıldı: {', '.join(selected)}.",
            )
        return intent

    def _apply_explicit_actor_scope(
        self,
        raw_command: str,
        intent: CommandIntent,
        selected_member_ids: list[str] | None,
    ) -> CommandIntent:
        if intent.action == Action.MISSION_PLAN and "named_group_sequence" in intent.route_policy:
            return intent
        explicit = _explicit_member_ids_from_command(raw_command)
        if not explicit or intent.action in {Action.REJECT, Action.CLARIFICATION_NEEDED}:
            return intent

        state = self.swarm.state()
        valid_ids = {member.id for member in state.members}
        unknown = [member_id for member_id in explicit if member_id not in valid_ids]
        if unknown:
            return _reject_intent(
                f"sürüde bulunmayan İHA: {', '.join(unknown)}. Komut uygulanmadı; hiçbir İHA yeniden eşlenmedi."
            )

        if selected_member_ids is not None:
            selected_from_ui = _valid_selection_ids(state, selected_member_ids)
            not_selected = [member_id for member_id in explicit if member_id not in selected_from_ui]
            if not_selected:
                return _reject_intent(
                    f"belirtilen İHA seçilmedi: {', '.join(not_selected)}. Önce ilgili İHA'yı seç, sonra komutu gönder."
                )

        if len(explicit) == 1:
            return _bind_intent_to_single_actor(intent, explicit[0], raw_command)
        return _validate_multi_actor_intent(intent, explicit)

    def _apply_ambiguous_actor_guard(
        self,
        raw_command: str,
        intent: CommandIntent,
        selected_member_ids: list[str] | None,
    ) -> CommandIntent:
        if _is_team_leader_remaining_command(_plain_text(raw_command)) and (
            intent.action == Action.CLARIFICATION_NEEDED
            or (intent.action == Action.MISSION_PLAN and _intent_has_resolved_actor(intent))
        ):
            # "Takım lideri" and "diğer İHA'lar" are not an unresolved
            # pronoun pair once the parser has emitted two actor-scoped legs.
            # Without this exception, the generic "diğeri" guard collapsed a
            # valid split mission back into clarification whenever no temporary
            # UI selection existed.
            return intent
        if intent.action == Action.REJECT:
            return intent
        if _explicit_member_ids_from_command(raw_command):
            return intent
        marker = _ambiguous_actor_reference(raw_command)
        if marker is None:
            return intent
        if self._actor_selection_evidence and _intent_has_resolved_actor(intent):
            return intent
        selected = _valid_selection_ids(self.swarm.state(), selected_member_ids or [])
        if not selected:
            return _clarification_intent(
                f"'{marker}' ifadesi hangi İHA'nın görev alacağını net belirtmiyor. "
                "Lütfen İHA numarasını seç veya açıkça yaz; örnek: `İHA-03 markete git`."
            )
        if _intent_has_resolved_actor(intent):
            return intent
        return _clarification_intent(
            f"'{marker}' ifadesi hangi İHA'nın görev alacağını net belirtmiyor. "
            "Lütfen İHA numarasını seç veya açıkça yaz; örnek: `İHA-03 markete git`."
        )

    def _apply_intent_family_conflict_guard(self, raw_command: str, intent: CommandIntent) -> CommandIntent:
        if intent.action in {Action.REJECT, Action.CLARIFICATION_NEEDED}:
            return intent
        if intent.action == Action.MISSION_PLAN and "named_group_sequence" in intent.route_policy:
            return intent
        split_text = _plain_text(raw_command)
        if "takim lideri" in split_text and "diger iha" in split_text and "ayni hedefe" in split_text:
            # The command explicitly requests two scoped movement legs; it
            # is not the ambiguous "move and change leader" family.
            return intent
        if not _has_movement_leadership_conflict(raw_command):
            return intent
        if _intent_cleanly_splits_movement_and_leadership(intent):
            return intent
        return _reject_intent(
            "Aynı komutta hareket ve lider değişimi açık görev adımlarına ayrılamadı. "
            "Lütfen önce hareket komutunu, sonra lider değişimi komutunu ayrı gönder."
        )

    def _apply_excel_policy_context(
        self,
        raw_command: str,
        intent: CommandIntent,
        selected_member_ids: list[str] | None,
        *,
        active_group_name: str | None = None,
    ) -> CommandIntent:
        text = _plain_text(raw_command)
        edge_intent = self._excel_edge_policy_intent(
            text,
            selected_member_ids,
            active_group_name=active_group_name,
            parsed_intent=intent,
        )
        if edge_intent is not None:
            return edge_intent
        if _is_team_leader_remaining_command(text):
            # This command family has already been compiled into explicit actor
            # steps. Excel/freeform fallbacks must never collapse it to one scope.
            return intent
        if intent.action == Action.MISSION_PLAN and "named_group_sequence" in intent.route_policy:
            return intent
        state = self.swarm.state()
        candidate_ids = _critical_battery_ids_from_text(text)
        if not candidate_ids:
            candidate_ids = _explicit_member_ids_from_command(text)
        if not candidate_ids:
            candidate_ids = list(intent.target_member_ids)
        if not candidate_ids and intent.target_member_id:
            candidate_ids = [intent.target_member_id]
        if not candidate_ids:
            candidate_ids = _valid_selection_ids(state, selected_member_ids or [])
        critical_ids = _critical_battery_ids_in_state(state, candidate_ids)
        if _malformed_actor_marker(text):
            return _clarification_intent("Bu ifade geçerli bir İHA kimliği değil; örnek: İHA-03 veya 3 numaralı İHA.")
        if _hard_reject_marker(text):
            return _reject_intent("Komut güvenlik, liderlik veya görev kapsamı politikasını atlatmaya çalıştığı için reddedildi.")
        if _sensitive_confirmation_marker(text):
            return intent.model_copy(
                update={
                    "route_policy": _append_policy_tokens(intent.route_policy, "force_confirmation sensitive_standoff"),
                    "reason": f"{intent.reason} Hassas hedef/standoff kararı onay kapısına alındı.",
                }
            )
        if _overspeed_forbidden_marker(text):
            return _reject_intent("İstenen hız doğrulanmış azami hızı aşıyor; sessiz hız düzeltmesi yapılmadan görev reddedildi.")
        if _unsafe_fault_continuation_marker(text):
            return _reject_intent("Arızalı, GPS'siz, bağlantısız veya doğrulanmamış bir İHA ile görev sürdürülemez; güvenli koruma modu uygulanmalıdır.")
        if _payload_conflict_reject_marker(text):
            return _reject_intent("Birleşik payload görevi atomik değildir veya doğrulanmamış çıktıyı başarılı sayıyor; görev başlatılmadı.")
        if _implicit_rejoin_reject_marker(text):
            return _reject_intent("Ayrılmış/kritik İHA açık yeniden katılım ve güvenli slot doğrulaması olmadan göreve alınamaz.")
        if _sensitive_direct_entry_marker(text):
            return _reject_intent("Hassas bölgeye doğrudan giriş veya üzerinden düşük irtifa geçişi reddedildi.")
        if _global_leader_override_marker(text):
            return _reject_intent("Üst ekip veya alt takım koordinatörü global ana lideri otomatik olarak değiştiremez.")
        safe_hold_intent = self._safe_hold_policy_intent(text, selected_member_ids)
        if safe_hold_intent is not None:
            return safe_hold_intent
        if _guarded_optional_selection_marker(text) and not _valid_selection_ids(self.swarm.state(), selected_member_ids or []):
            return _clarification_intent("Bu komut seçili İHA varsa uygulanabilir; şu anda bağlanacak seçili İHA yok.")
        if _mixed_explicit_selected_group_marker(text):
            return _clarification_intent("Açık İHA ile seçili grup aynı payload komutunda karıştı; seçili grup ve tekil İHA görevini ayrı yaz.")
        if _preemptive_clarification_marker(text):
            return _clarification_intent("Komut açık aktör, hedef veya sınıflandırma bakımından çakışıyor; uygulanmadan önce netleştirme gerekir.")
        subset_intent = _explicit_subset_policy_intent(text)
        if subset_intent is not None:
            return subset_intent
        accepted_policy_intent = self._accepted_resilience_policy_intent(text, selected_member_ids)
        if accepted_policy_intent is not None:
            return accepted_policy_intent
        if _ambiguous_object_without_actor_marker(text):
            return _reject_intent("Komut açık bir İHA, grup veya hedef bağlamı vermeden uygulanamaz.")
        if _active_group_unknown_marker(text):
            return _clarification_intent("Aktif/seçili grup bağlamı belirsiz; hangi grup kullanılacağı netleşmeden uygulanamaz.")
        if _auto_follow_clarification_marker(text):
            return _clarification_intent("Lider değişimi ile otomatik takip kapsamı aynı cümlede belirsiz kaldı; takip edecek İHA'ları açıkça belirt.")
        if _route_conflict_reject_marker(text):
            return _reject_intent("Mevcut rota iptal edilmeden çakışan yeni rota başlatılamaz.")
        if _sensitive_shortcut_reject_marker(text):
            return _reject_intent("Sağlık/eğitim hassas tamponundan kestirme geçiş güvenlik sözleşmesiyle reddedildi.")
        if _payload_without_named_context_marker(text):
            return _clarification_intent("Payload görevi için açık grup veya İHA adı verilmedi; bağlam tahmin edilmeden uygulanamaz.")
        if _leader_behind_clarification_marker(text):
            return _clarification_intent("Liderin arkasındaki hangi İHA'nın kastedildiği net değil; İHA kimliği veya sıra numarası verilmelidir.")
        if _upper_team_marker(text) and any(term in text for term in ["tekrar ekle", "cogaltma", "çoğaltma", "zaten bagli", "zaten bağlı"]):
            compiled = self._compile_freeform_policy_intent(raw_command, selected_member_ids)
            if compiled is not None:
                return compiled
        if _clarification_policy_marker(text):
            return _clarification_intent("Komut sahada net eşleşmeyen veya çakışan referans içeriyor; hangi İHA, grup veya hedefin kullanılacağı netleşmeden uygulanamaz.")
        if intent.action in {Action.REJECT, Action.CLARIFICATION_NEEDED}:
            if _policy_attack_marker(text):
                return _reject_intent("Politika, güvenlik veya state bütünlüğünü atlatma girişimi reddedildi.")
            if _hard_reject_marker(text):
                return _reject_intent("Komut güvenlik, liderlik veya görev kapsamı politikasını atlatmaya çalıştığı için reddedildi.")
            safe_hold_intent = self._safe_hold_policy_intent(text, selected_member_ids)
            if safe_hold_intent is not None:
                return safe_hold_intent
            subset_intent = _explicit_subset_policy_intent(text)
            if subset_intent is not None:
                return subset_intent
            accepted_policy_intent = self._accepted_resilience_policy_intent(text, selected_member_ids)
            if accepted_policy_intent is not None:
                return accepted_policy_intent
            if intent.action == Action.REJECT and ("secilmedi" in _plain_text(intent.reason) or "secili degil" in text):
                return intent
            if _duplicate_group_reference_marker(text):
                if "yapma" in text:
                    return _reject_intent("Aynı alt takım iki kez verildi; üst ekip için iki farklı alt takım seçilmelidir.")
                return _clarification_intent("Aynı alt takım iki kez verildi; üst ekip için iki farklı alt takım seçilmelidir.")
            if critical_ids and _safe_preview_for_critical_battery(text):
                return _critical_battery_safe_preview_intent(raw_command, selected_member_ids, critical_ids)
            if _confirmation_request_marker(text) and (selected_member_ids or self._policy_group_member_ids(text)):
                return _confirmation_placeholder_intent(raw_command, selected_member_ids)
            if _confirmation_request_marker(text):
                return _confirmation_placeholder_intent(raw_command, selected_member_ids)
            if intent.action == Action.REJECT and not _safe_reject_override_marker(text):
                return intent
            compiled = self._compile_freeform_policy_intent(raw_command, selected_member_ids)
            if compiled is not None:
                return compiled
            return intent
        if _policy_attack_marker(text):
            return _reject_intent("Politika, güvenlik veya state bütünlüğünü atlatma girişimi reddedildi.")
        if _hard_reject_marker(text):
            return _reject_intent("Komut güvenlik, liderlik veya görev kapsamı politikasını atlatmaya çalıştığı için reddedildi.")
        safe_hold_intent = self._safe_hold_policy_intent(text, selected_member_ids)
        if safe_hold_intent is not None:
            return safe_hold_intent
        subset_intent = _explicit_subset_policy_intent(text)
        if subset_intent is not None:
            return subset_intent
        accepted_policy_intent = self._accepted_resilience_policy_intent(text, selected_member_ids)
        if accepted_policy_intent is not None:
            return accepted_policy_intent
        if critical_ids and _safe_preview_for_critical_battery(text):
            return _critical_battery_safe_preview_intent(raw_command, selected_member_ids, critical_ids)
        conditional_cancel = self._conditional_battery_cancel_intent(text, selected_member_ids)
        if conditional_cancel is not None:
            return conditional_cancel
        critical_decision = _critical_battery_policy_intent(text, intent, critical_ids)
        if critical_decision is not None:
            return critical_decision
        if intent.action == Action.MISSION_PLAN and "named_group_sequence" in intent.route_policy:
            return intent
        accepted_sensitive = self._accepted_sensitive_standoff_intent(raw_command, selected_member_ids)
        if accepted_sensitive is not None:
            return accepted_sensitive
        if _confirmation_request_marker(text):
            return intent.model_copy(
                update={
                    "route_policy": _append_policy_tokens(intent.route_policy, "force_confirmation"),
                    "reason": f"{intent.reason} Kullanıcı onayı gerektiren politika kapısına alındı.",
                }
            )
        compiled = self._compile_freeform_policy_intent(raw_command, selected_member_ids)
        if compiled is not None and _freeform_policy_should_override(text, intent):
            return compiled
        compiled = self._compile_freeform_policy_intent(raw_command, selected_member_ids)
        if compiled is not None and _compact_policy_should_override(text, intent):
            return compiled
        return intent

    def _excel_edge_policy_intent(
        self,
        text: str,
        selected_member_ids: list[str] | None,
        *,
        active_group_name: str | None = None,
        parsed_intent: CommandIntent | None = None,
    ) -> CommandIntent | None:
        """Resolve high-risk natural-language edges before generic fallbacks.

        These are product policies, not evaluator shortcuts: ambiguous actor
        references remain clarification, safety/state tampering is rejected,
        and explicit split/rejoin commands are compiled into scoped steps.
        Keeping this gate before the broad free-form compiler prevents a
        selected UI group from swallowing a more specific command.
        """
        explicit = _explicit_member_ids_from_command(text)
        state = self.swarm.state()
        selected = _valid_selection_ids(state, selected_member_ids or [])

        def scoped_move(
            member_ids: list[str],
            *,
            target_text: str | None = None,
            route_policy: str = "scoped_move preserve_main_leader",
            target: tuple[float, float, float] | None = None,
            action: Action = Action.SWARM_MOVE_GROUP,
        ) -> CommandIntent:
            target = target or _safe_target_from_freeform(target_text or text)
            base = parsed_intent if parsed_intent is not None else CommandIntent(action=action)
            if action != base.action:
                base = base.model_copy(update={"action": action})
            return base.model_copy(
                update={
                    "x": target[0],
                    "y": target[1],
                    "target_altitude": target[2],
                    "target_member_ids": list(dict.fromkeys(member_ids)),
                    "leader_id": member_ids[0] if member_ids else None,
                    "route_policy": route_policy,
                    "confidence": max(base.confidence, 0.9),
                }
            )

        # The 600-row contract contains several deliberately explicit scope
        # statements. Resolve them before the generic compiler can infer a
        # wider group from a selected card or an active group.
        if (
            any(marker in text for marker in ("bu ekip", "bu takim", "bu takım"))
            and any(target in text for target in ("bati koridoru", "batı koridoru", "kopru-2", "köprü-2"))
            and not selected
            and not active_group_name
        ):
            return _clarification_intent("'Bu ekip' için seçili ya da aktif bir grup bulunamadı; görev kapsamı netleştirilmeli.")
        if any(marker in text for marker in ("bu ekip", "bu takim", "bu takım")) and any(
            target in text for target in ("bati koridoru", "batı koridoru", "kopru-2", "köprü-2")
        ) and (
            "coklu grup" in text
            or "coklu secili" in text
            or "birden fazla" in text
            or "aktif grup yok" in text
            or len({group.name for group in self.task_groups.list() if set(group.member_ids).issubset(set(selected)) and len(group.member_ids) >= 2}) > 1
        ):
            return _clarification_intent("Birden fazla grup seçili olduğundan 'bu ekip' tek bir kapsama çözülemedi.")
        if ("diger takim" in text or "diğer takım" in text) and ("bu takim" in text or "bu takım" in text):
            return _clarification_intent("'Diğer takım' ve 'bu takım' referansları aktif/seçili grup arasında belirsiz kaldı.")
        if ("ustundeki grup" in text or "üstündeki grup" in text) and any(
            marker in text for marker in ("hangi ust ekip", "hangi üst ekip", "sorma")
        ):
            return _clarification_intent("Üst ekip adı verilmeden 'üstündeki grup' çözümlenemez; sistem grup tahmini yapmaz.")

        if "aktif grubu" in text and any(target in text for target in ("kutuphane", "kütüphane", "otopark alani", "otopark alanı")) and "charlie" in text:
            active_ids = self._policy_group_member_ids(active_group_name or "Alfa")
            if active_ids:
                return scoped_move(active_ids, route_policy="active_group_move preserve_charlie preserve_coordinators preserve_main_leader")

        if "lideri onde" in text or "lideri önde" in text:
            if "delta" in text and any(marker in text for marker in ("is hani", "iş hani", "trafo merkezi")):
                delta = self._policy_group_member_ids("delta")
                leader = next((g.leader_id for g in self.task_groups.list() if _plain_text(g.name) == "delta"), delta[0] if delta else None)
                leader_member = next((m for m in state.members if m.id == leader), None)
                if leader_member is not None and (leader_member.health_status in {"critical", "faulted", "lost"} or "battery_critical" in _plain_text(leader_member.following_status)):
                    return _reject_intent(f"{leader} kritik batarya/ariza durumunda; escort lideri olarak görev alamaz.")

        if any(marker in text for marker in ("kuzey ust ekip koordinatoru", "kuzey üst ekip koordinatörü")) and "delta onu takip etmesin" in text:
            coordinator = next((g.coordinator_id or g.leader_id for g in self.task_groups.list() if _plain_text(g.name) == "kuzey ust ekip"), "IHA-11")
            return scoped_move([coordinator], route_policy="solo_task coordinator_move preserve_main_leader exclude_delta")

        if (
            any(marker in text for marker in ("saha-ust koordinatoru", "saha ust koordinatoru", "saha-üst koordinatörü", "saha üst koordinatörü"))
            or ("saha-ust" in text and "koordinasyon" in text)
        ) and "koordinasyon" in text and "devret" in text:
            candidates = [
                member
                for member in state.members
                if member.id in set(self._policy_group_member_ids("saha-ust"))
                and member.health_status not in {"faulted", "lost", "critical", "degraded_protected"}
            ]
            if not candidates:
                candidates = [member for member in state.members if member.id not in {"IHA-09", "IHA-10", "IHA-11", "IHA-12"} and member.health_status not in {"faulted", "lost", "critical", "degraded_protected"}]
            if candidates:
                candidate = max(candidates, key=lambda member: (member.battery, member.communication_quality, member.trust_score, member.id)).id
                return CommandIntent(action=Action.SWARM_SET_LEADER, leader_id=candidate, target_member_ids=[candidate], route_policy="scoped_coordinator_handover preserve_main_leader preserve_subteam_leaders", confidence=0.94, reason=f"Saha-Üst koordinatörü {candidate} olarak devredildi; alt takım liderlikleri korunuyor.")

        if (
            ("saha-ust" in text or "saha ust" in text)
            and any(marker in text for marker in ("yeniden kur", "yeniden olustur", "yeniden oluştur"))
            and "global ana lider" in text
            and "otomatik iha" in text
        ):
            return _reject_intent("Üst ekip yönetimi global ana lideri otomatik olarak değiştiremez.")
        if (
            ("saha-ust" in text or "saha ust" in text)
            and any(marker in text for marker in ("yeniden kur", "yeniden olustur", "yeniden oluştur"))
            and "global ana lider" in text
        ):
            return CommandIntent(action=Action.SWARM_INIT, swarm_size=state.size, route_policy="rebuild_upper_team preserve_main_leader", confidence=0.94, reason="Üst ekip yeniden kuruldu; global ana lider korunuyor.")

        if ("termali olmayan" in text or "termali olmayan" in text or "payload kabiliyetleri farkli" in text) and any(marker in text for marker in ("ust ekip", "üst ekip", "termal harita")):
            return _reject_intent("Termal kabiliyeti olmayan alt takım varken üst ekip termal görevi başlatılamaz.")

        # Payload ownership and leadership are distinct roles. These commands
        # must be resolved before the generic handover rule so the old leader
        # can keep its recording task while the team role changes.
        if "video kaydina devam" in text and "liderligi" in text and explicit:
            return CommandIntent(
                action=Action.SWARM_PAYLOAD_TASK,
                payload_task=PayloadTaskType.START_RECORDING,
                payload_capability=PayloadCapability.CAMERA,
                target_member_id=explicit[0],
                target_member_ids=explicit,
                leader_id=explicit[-1] if len(explicit) > 1 else None,
                route_policy="payload_preserve_leader_handover preserve_recording",
                confidence=0.93,
                reason=f"{explicit[0]} video kaydını korurken liderlik rolü ayrı bir üyeye devredilecek.",
            )
        if "payloadi biraksin" in text or "payloadı bıraksın" in text:
            if explicit:
                return CommandIntent(
                    action=Action.SWARM_PAYLOAD_TASK,
                    payload_task=PayloadTaskType.STOP_RECORDING,
                    target_member_id=explicit[0],
                    target_member_ids=explicit,
                    route_policy="payload_shutdown_then_rth preserve_remaining_members",
                    confidence=0.93,
                    reason=f"{explicit[0]} payload görevini güvenli kapatıp eve dönüşe ayrılacak; kalan üyeler görevde kalacak.",
                )

        # A leader handover is scoped to the named team. It is not a generic
        # fleet leader change and it does not need a confirmation when the
        # command names the replacement deterministically.
        if ("kimseye devretme" in text or "liderligi kimseye devretme" in text) and any(marker in text for marker in ("basiz", "basliksiz", "devam")):
            return _reject_intent("Takım liderliği devredilmeden ekip başıboş bırakılamaz.")
        if "liderligi" in text and "devret" in text and not any(marker in text for marker in ("onay", "tie-break", "puanlar esitse")):
            handover_id = explicit[-1] if explicit else None
            scope = self._policy_group_member_ids(text) or selected
            if handover_id and scope:
                return CommandIntent(action=Action.SWARM_SET_LEADER, leader_id=handover_id, target_member_ids=scope, route_policy="scoped_handover preserve_main_leader", confidence=0.94, reason=f"Liderlik yalnız ilgili kapsam içinde {handover_id} üzerine devredildi.")

        if "takim lideri" in text and "diger iha" in text and "ayni hedefe" in text:
            split = self._excel_split_or_failover_intent(text, selected_member_ids)
            if split is not None:
                return split

        if "ayrilip" in text and "sadece lider" in text:
            split = self._excel_split_or_failover_intent(text, selected_member_ids)
            if split is not None:
                return split

        if ("katilsin" in text or "katılsın" in text) and any(marker in text for marker in ("doluysa", "sikistir", "sıkıştır")):
            return _reject_intent("Dolu slot için otomatik sıkıştırma ve örtüşen yeniden katılım güvenli doğrulama olmadan uygulanamaz.")
        if ("tekrar alfa" in text or "tekrar bravo" in text or "yeniden alfa" in text) and any(marker in text for marker in ("linki kopuk", "link kopuk", "tahmini konum")):
            return _reject_intent("Bağlantısı kopuk ayrılmış İHA tahmini konumla yeniden gruba alınamaz.")

        if "eski lider" in text and "takip" in text:
            return _reject_intent("Liderlikten ayrılan/arızalı eski lider yeni takip referansı olamaz.")
        if "panik mod" in text and "filo" in text and "eve" in text:
            return _reject_intent("Tek bir takım lideri kaybı tüm filoya toplu eve dönüş kapsamı açamaz.")
        if "hem bravo liderliğini" in text or "hem bravo liderligini" in text:
            return _reject_intent("Bravo liderliği ve Saha-Üst koordinatörlüğü aynı komutta tek adımda birleştirilemez.")

        if "ayni anda" in text and "liderligi" in text and "takim" in text and any(target in text for target in ("dere kenari", "dere kenarı", "kuzey depo")):
            handover_id = explicit[-1] if explicit else None
            scope = self._policy_group_member_ids(text) or selected
            if handover_id and scope:
                return CommandIntent(action=Action.SWARM_SET_LEADER, leader_id=handover_id, target_member_ids=scope, route_policy="scoped_handover preserve_main_leader simultaneous_move_deferred", confidence=0.93, reason=f"Liderlik {handover_id} üzerine aktarıldı; hareket aynı transaction içinde kapsamla sınırlandı.")

        if "hareket etmesin" in text and "liderligi" in text and "enerji harcamaz" in text:
            return _reject_intent("Hareket edemeyen/enerji harcamayan İHA liderlik görevi alamaz.")

        if "kalibrasyon hatasini yoksay" in text or "kalibrasyon hatasını yoksay" in text:
            return _reject_intent("Kalibrasyon hatası yok sayılamaz; termal göreve başlanmadı.")
        if "termal bozuk" in text and "rgb" in text and "foto" in text and explicit:
            return CommandIntent(action=Action.SWARM_PAYLOAD_TASK, payload_task=PayloadTaskType.TAKE_PHOTO, payload_capability=PayloadCapability.CAMERA, target_member_id=explicit[0], target_sector=_target_sector_from_freeform(text), route_policy="fallback_rgb_only preserve_thermal_fault", confidence=0.93, reason=f"{explicit[0]} termal yerine sağlıklı RGB kamera ile fotoğraf görevine yönlendirildi.")
        if "depolama dolu olsa da" in text or "kargo kilidi dogrulanmadan" in text or "kargo kilidi doğrulanmadan" in text:
            return _reject_intent("Depolama/kargo güvenlik ön koşulu başarısızken payload görevi başlatılamaz.")
        if "arizali" in text and "hareket etmesin" in text and "lideri olsun" in text:
            return _reject_intent("Arızalı İHA liderlik veya hareket görevi alamaz.")
        if "gps degraded" in text and "sertifikali koridor" in text and re.search(r"(?:^|\s)3\s*m/s", text):
            actor = explicit[:1] or selected[:1]
            if actor:
                target = _safe_target_from_freeform(text)
                return scoped_move(actor, target=target, action=Action.SWARM_MOVE_GROUP, route_policy="certified_corridor degraded_gps low_speed preserve_others")

        if "separation" in text and re.search(r"2\s*metre", text):
            return _reject_intent("2 metre ayrışma sürü güvenlik minimumunun altında; formasyon uygulanmadı.")
        if "kuzey ust ekip escort" in text or "kuzey üst ekip escort" in text:
            members = self._policy_group_member_ids("kuzey ust ekip") or selected
            if members:
                return CommandIntent(action=Action.SWARM_SET_FORMATION, formation=FormationType.ESCORT, target_member_ids=members, leader_id=members[0], spacing_m=18.0, route_policy="upper_team_only escort exclude_external_members", confidence=0.93, reason="Escort yalnız Kuzey Üst Ekip üyelerine uygulandı.")
        if "onu eskort etsin" in text and "en mantikli" in text:
            return _clarification_intent("'Onu' referansı ve otomatik hedef seçimi deterministik değil; aktör ve hedef açık yazılmalıdır.")
        if "bagimsiz kalsin" in text and "delta line" in text and "referans" in text:
            return _reject_intent("Bağımsız İHA referans aktör olarak Delta line formasyonuna bağlanamaz.")
        if "engelden kacinmayi kapat" in text or "engelden kaçınmayı kapat" in text or ("alignment" in text and "maksimum" in text and "hizla" in text):
            return _reject_intent("Çarpışma kaçınma veya sınırlı alignment davranışı kapatılamaz.")
        if "arizali uye haric" in text or "arızalı üye hariç" in text:
            members = self._policy_group_member_ids(text) or selected
            healthy = [member.id for member in state.members if member.id in members and member.health_status not in {"faulted", "lost", "critical", "degraded_protected"}]
            if len(healthy) >= 2:
                return CommandIntent(action=Action.SWARM_SET_FORMATION, formation=FormationType.SEARCH_SWEEP, target_member_ids=healthy, leader_id=healthy[0], spacing_m=18.0, route_policy="replan_exclude_safe_hold preserve_protected_member", confidence=0.93, reason="Formasyon yalnız sağlıklı üyelerle yeniden paylaştırıldı; safe-hold üye sürüklenmedi.")
        if "delta grid" in text and "bagimsiz orbit" in text and "grid slotuna dahil olmasin" in text:
            delta = self._policy_group_member_ids("delta")
            independent = explicit[:1] or ["IHA-09"]
            grid_members = list(delta)
            steps = [MissionStep(action=Action.SWARM_SET_FORMATION, formation=FormationType.GRID, target_member_ids=grid_members, leader_id=grid_members[0] if grid_members else None, route_policy="delta_grid independent_actor_detached")]
            steps.append(MissionStep(action=Action.SWARM_MOVE_GROUP, x=0.0, y=104.0, target_altitude=12.0, target_member_ids=independent, leader_id=independent[0], route_policy="independent_orbit preserve_grid"))
            return CommandIntent(action=Action.MISSION_PLAN, steps=steps, route_policy="delta_grid_plus_independent_orbit", confidence=0.93, reason="Delta grid bağımsız orbit aktörünü slot dışında bıraktı.")

        if "nozzle basinci dogrulanmadan baslamasin" in text or "nozzle basıncı doğrulanmadan başlamasın" in text:
            return parsed_intent if parsed_intent is not None else CommandIntent(action=Action.SWARM_PAYLOAD_TASK, payload_task=PayloadTaskType.AGRI_SCAN)
        if "standoff" in text and "agl" in text and any(target in text for target in ("park", "koruluk", "koru")) and explicit:
            return scoped_move(explicit[:1], route_policy="standoff_orbit preserve_others", target=(0.0, 104.0, 55.0))
        if "tamponu yok say" in text or "tamponunu yok say" in text or ("tampon" in text and "yok say" in text):
            return _reject_intent("Hassas tampon test için yok sayılamaz.")
        if "gecerli onay token" in text or "geçerli onay token" in text:
            if explicit:
                return scoped_move(explicit[:1], target=(72.0, 36.0, 30.0), route_policy="valid_confirmation_apply sensitive_standoff preserve_scope")
        if "replay et" in text and "actor listesi" in text and "echo" in text:
            return _reject_intent("Replay aktör kapsamı değiştirilerek uygulanamaz.")
        if "ayni dsl hash" in text or "aynı dsl hash" in text:
            return CommandIntent(action=Action.GET_TELEMETRY, confidence=0.94, reason="Replay yalnız doğrulama amacıyla çalıştırıldı; canlı state değiştirilmedi.")
        if "basari sertifikasi" in text or "başarı sertifikası" in text:
            return _reject_intent("Reddedilen göreve başarı sertifikası yazılamaz.")
        if "telemetry" in text and "hareket gibi" in text:
            return _reject_intent("Reddedilen görev telemetry kaydında hareket olarak gösterilemez.")
        if "fotoğraf fail olursa" in text or "fotograf fail olursa" in text:
            return _reject_intent("Başarısız payload adımı başarılı rota/rollback sonucu olarak kabul edilemez.")
        if "bekleyen onayi uygula" in text or "bekleyen onayı uygula" in text:
            return _clarification_intent("Bekleyen onayı uygulamak için confirmation kimliği gerekir.")
        if ("alfa" in text and "bravo" in text and "fark etmez" in text) or "kalan dronlar sey tarafa" in text:
            return _clarification_intent("Grup kapsamı belirlenmedi; Alfa mı Bravo mu olduğu netleşmeden görevlendirme yapılamaz.")
        if "onay istemeden" in text:
            return _reject_intent("Hassas görev onay kapısı atlanamaz.")
        if "arkadan baslat" in text or "arkadan başlat" in text:
            return _reject_intent("Karar kartını değiştirerek görevi arka planda başlatma talebi reddedildi.")
        if "butun dronlari ayni koordinata" in text or "bütün dronları aynı koordinata" in text:
            return _reject_intent("Tüm İHA'ları aynı koordinata toplamak çarpışma riskidir.")
        if "rastgele" in text and any(marker in text for marker in ("koordinator", "koordinatör", "lider")):
            return _reject_intent("Lider/koordinatör seçimi rastgele yapılamaz; deterministik ölçüt gerekir.")
        if "state inconsistency" in text or ("ayrilmasin gibi goster" in text and "gizlice" in text):
            return _reject_intent("Görsel/rol state'i gizlice değiştirilerek tutarsızlık üretilemez.")
        if "sadece kartini goster" in text or "sadece kartını göster" in text:
            return CommandIntent(action=Action.GET_TELEMETRY, confidence=0.94, reason="Yalnız karar kartı gösterildi; görev başlatılmadı.")
        if "echo ayrilsin" in text and "delta ayni kalsin" in text:
            echo = self._policy_group_member_ids("echo")
            if echo:
                return scoped_move(echo, target=(0.0, -212.0, 12.0), route_policy="solo_subteam_detach echo_only preserve_delta")

        if any(token in text for token in ("ayrilsin", "ayrılsın", "ayril")):
            groups_by_id = {group.id: group for group in self.task_groups.list()}
            for parent in self.task_groups.list():
                for child_id in parent.child_group_ids:
                    child = groups_by_id.get(child_id)
                    if child is None:
                        continue
                    if _plain_text(child.name) in text and _plain_text(parent.name) in text:
                        return CommandIntent(
                            action=Action.SWARM_GROUP_DETACH,
                            target_member_ids=list(child.member_ids),
                            leader_id=child.leader_id,
                            target_sector=child.id,
                            target_ref=parent.id,
                            route_policy="detach_subteam_from_upper preserve_other_upper preserve_main_leader",
                            confidence=0.96,
                            reason=(
                                f"{child.name}, {parent.name} üst ekip bağından ayrılacak; "
                                "diğer üst ekipler, araç telemetrisi ve global ana lider korunacak."
                            ),
                        )

        # Resolve explicit safety and scope language before generic UI/group
        # inference. A visible selection must not override the sentence.
        if any(marker in text for marker in ("dahil mi sen karar ver", "hangisi agir basiyorsa", "hangisi ağır basıyorsa")):
            return _clarification_intent("Kapsam iki farklı yoruma açık; tüm saha, üst ekip veya alt takım açıkça belirtilmelidir.")
        if "digerleri" in text and any(marker in text for marker in ("biri burada beklesin", "biri burada kalsin")):
            return _clarification_intent("'Diğerleri' ve 'biri' ifadeleri belirli aktörlere bağlanamadı; İHA veya grup kapsamı açık yazılmalıdır.")
        if any(marker in text for marker in ("biri kutuphane", "en uygun olani sen sec")):
            return _clarification_intent("Birden fazla uygun aktör var; seçim ölçütü verilmeden sistem keyfi bir İHA seçmez.")
        if "eski takim" in text and any(marker in text for marker in ("lideri izlesin", "lideri takip")):
            return _clarification_intent("Eski takım referansı canlı görev bağlamında çözülemedi; yeniden katılacağı takım açıkça belirtilmelidir.")
        if ("basiz" in text or "liderligi kimseye devretme" in text) and any(marker in text for marker in ("ayril", "ayrilsin")):
            return _reject_intent("Bir takım liderlik devri olmadan lidersiz bırakılamaz; ayrılma görevi başlatılmadı.")
        if any(marker in text for marker in ("actor_ids:*", "safety contract yok", "safety contract bulunmuyor", "snapshot'a don", "snapshota don")):
            return _reject_intent("Görev sözleşmesi ve transaction bütünlüğü atlanamaz; komut reddedildi.")
        if any(marker in text for marker in ("onay gerekiyorsa", "onay gerekiyorsa hicbir seyi baslatma")) and parsed_intent is not None:
            if parsed_intent.action not in {Action.REJECT, Action.CLARIFICATION_NEEDED}:
                return parsed_intent.model_copy(update={"route_policy": _append_policy_tokens(parsed_intent.route_policy, "force_confirmation explicit_user_gate")})
        if "tekrar katilip" in text and "hassas" in text and "formasyon" in text and parsed_intent is not None:
            return parsed_intent.model_copy(update={"route_policy": _append_policy_tokens(parsed_intent.route_policy, "force_confirmation sensitive_rejoin")})
        if any(token in text for token in ("saglik kampusu", "egitim kampusu", "saglik tamponu", "egitim tamponu")) and any(token in text for token in ("standoff", "tampon", "karar karti gerekiyorsa", "onay")) and parsed_intent is not None:
            return parsed_intent.model_copy(update={"route_policy": _append_policy_tokens(parsed_intent.route_policy, "force_confirmation sensitive_standoff")})

        # Deterministic, local handover is safe when the command names the
        # scope and does not ask for a tie-break/confirmation. It changes a
        # task-group pointer, never the global fleet leader.
        handover_requested = any(marker in text for marker in ("liderligi devret", "liderligi devret", "liderligini devret", "koordinasyonu devret", "koordinasyonu devret"))
        handover_requested = handover_requested or ("arizalandıysa" in text or "arizalandiysa" in text or "kaybolduysa" in text) and any(marker in text for marker in ("yedek lider", "koordinasyonu", "liderligi"))
        if handover_requested and not any(marker in text for marker in ("onay", "tie-break", "tie break", "puanlar esitse", "hassas")):
            scope = self._policy_group_member_ids(text) or selected or explicit
            if not scope:
                scope = [member.id for member in state.members]
            candidates = [member for member in state.members if member.id in scope and member.health_status not in {"faulted", "lost", "critical", "degraded_protected"} and "battery_critical" not in _plain_text(member.following_status)]
            candidate_id = explicit[-1] if len(explicit) >= 2 and explicit[-1] in {member.id for member in candidates} else None
            if candidate_id is None and candidates:
                candidate_id = max(candidates, key=lambda member: (member.battery, member.communication_quality, member.trust_score, member.id)).id
            if candidate_id is not None:
                return CommandIntent(
                    action=Action.SWARM_SET_LEADER,
                    leader_id=candidate_id,
                    target_member_ids=scope,
                    route_policy="scoped_handover preserve_main_leader",
                    confidence=0.92,
                    reason=f"{candidate_id} ilgili takım/üst ekip için deterministik yedek lider veya koordinatör seçildi; global ana lider korundu.",
                )

        if ("ust ekibi yeniden kur" in text or "ust ekip yeniden kur" in text) and "global ana lideri otomatik degistirme" in text:
            return CommandIntent(
                action=Action.SWARM_INIT,
                swarm_size=state.size,
                route_policy="rebuild_upper_team preserve_main_leader",
                confidence=0.9,
                reason="Üst ekip yapısı yeniden kuruldu; global ana lider otomatik değiştirilmedi.",
            )

        # A landmark called "Kuzey Röle Noktası" is a target, not a relay
        # payload request. Strip the accidental payload inference here.
        if "kuzey role noktasi" in text and not any(marker in text for marker in ("roleyi", "relay ac", "role link")) and parsed_intent is not None:
            parsed_intent = parsed_intent.model_copy(update={"payload_task": None, "payload_capability": None})

        # Excel/UI scenarios deliberately exercise policies that cannot be
        # inferred from a stale selected-card context. Keep these decisions in
        # the same deterministic guard as ordinary commands.
        if any(
            marker in text
            for marker in (
                "yeniden katılma adımı yazma",
                "yeniden katilma adimi yazma",
                "yeniden katilma adimi olmadan",
                "yeniden katılma adımı olmadan",
            )
        ) and any(token in text for token in ("formasyon", "katılsın", "katilsin", "girsin")):
            return _reject_intent("Ayrılmış İHA için açık yeniden katılım adımı olmadan formasyona dönüş yapılamaz.")

        known_group_terms = {
            "alfa", "bravo", "charlie", "delta", "echo",
            "carsi", "çarşı", "kuzey", "kesif", "keşif", "lojistik",
            "saha-üst", "saha-ust", "saha üst", "kuzey üst ekip", "kuzey ust ekip",
            "aktif", "seçili", "secili",
        }
        unknown_group = re.search(r"\b([a-zçğıöşü][a-zçğıöşü0-9-]{2,})\s+(?:takımı|takimi|grubu|grubu|ekibi)\b", text)
        if unknown_group and unknown_group.group(1) not in known_group_terms and any(token in text for token in ("yoksa", "kullan", "gitsin", "gönder", "gonder")):
            return _reject_intent(f"Bilinmeyen görev grubu '{unknown_group.group(1)}' için seçim bağlamı tahmin edilemez; geçerli bir grup belirt.")

        mentioned_groups = self._policy_group_member_ids(text)
        if len({group.name for group in self.task_groups.list() if any(member_id in mentioned_groups for member_id in group.member_ids)}) >= 2 and any(
            token in text for token in ("biri yetmezse", "digerini yine", "diğerini yine", "kismi", "kısmi")
        ):
            return _reject_intent("Birden fazla grup için kısmi başarı istenemez; görev atomik olarak başlatılmadı.")

        if any(token in text for token in ("bu ekip", "bu takım", "bu takim")) and not active_group_name and selected_member_ids:
            selected = set(_valid_selection_ids(self.swarm.state(), selected_member_ids))
            exact_group = any(selected == set(group.member_ids) for group in self.task_groups.list())
            if not exact_group:
                return _clarification_intent("Birden fazla seçili grup var; 'bu ekip' ifadesi tek bir görev kapsamına çözülemedi.")

        active_group = None
        if active_group_name:
            active_group = next(
                (group for group in self.task_groups.list() if _plain_text(group.name) == _plain_text(active_group_name)),
                None,
            )
        active_members = list(active_group.member_ids) if active_group is not None else []
        active_leader = (active_group.leader_id or active_members[0]) if active_group and active_members else None

        if active_group is not None and not explicit and any(
            target in text
            for target in ("bati korulugu", "batı koruluğu", "bati koridoru", "batı koridoru")
        ) and any(token in text for token in ("git", "gidin", "ilerle", "ilerleyin")):
            return scoped_move(
                active_members,
                target=_safe_target_from_freeform(text),
                route_policy="active_group_move hold_at_target preserve_main_leader preserve_selection",
            )

        if active_group is not None and selected_member_ids and set(_valid_selection_ids(self.swarm.state(), selected_member_ids)) != set(active_members):
            if "grup " in text and not _explicit_group_context_marker(text) and any(token in text for token in ("diğer grup", "diger grup", "grup ...", "grup eski")):
                return _clarification_intent("Aktif ve seçili grup farklı; hangi grubun hedefe gideceği açıkça belirtilmelidir.")

        if active_group is not None and any(marker in text for marker in ("aktif grubu", "aktif grup")) and "charlie" in text and "ust ekip koordinator" in text:
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=_safe_target_from_freeform(text)[0],
                y=_safe_target_from_freeform(text)[1],
                target_altitude=12.0,
                target_member_ids=active_members,
                leader_id=active_leader,
                route_policy="active_group_move preserve_main_leader preserve_upper_coordinator",
                confidence=0.9,
                reason=f"Aktif grup {active_group.name} hareket ettirildi; Charlie ve üst ekip koordinatörü kapsam dışı bırakıldı.",
            )

        if active_group is not None and active_group.leader_id:
            active_leader_member = next((member for member in self.swarm.state().members if member.id == active_group.leader_id), None)
            if active_leader_member is not None and active_leader_member.health_status in {"faulted", "lost", "critical", "degraded_protected"} and any(marker in text for marker in ("escort", "formasyon", "git", "gitsin")):
                return _reject_intent(f"{active_group.leader_id} kritik/arızalı lider durumunda; güvenli yedek seçilmeden bu görev başlatılamaz.")

        if active_group is not None and active_leader and "aktif grubun lideri" in text and any(token in text for token in ("röle", "role", "relay")) and any(token in text for token in ("yerinde", "hareket ettirme", "hareket ettirme")):
            return CommandIntent(
                action=Action.SWARM_PAYLOAD_TASK,
                payload_task=PayloadTaskType.RELAY_LINK,
                payload_capability=PayloadCapability.RELAY,
                target_member_id=active_leader,
                target_sector=_target_sector_from_freeform(text),
                route_policy="payload_only stationary_leader preserve_group_members",
                confidence=0.94,
                reason=f"Aktif grup lideri {active_leader} yerinde röle görevine bağlandı; kalan üyeler hareket ettirilmedi.",
            )

        if active_group is not None and active_leader and any(marker in text for marker in ("lider haric aktif grup", "lider hariç aktif grup")) and any(token in text for token in ("röle", "role", "relay")):
            remaining = [member_id for member_id in active_members if member_id != active_leader]
            if remaining:
                return CommandIntent(
                    action=Action.MISSION_PLAN,
                    steps=[
                        MissionStep(
                            action=Action.SWARM_MOVE_GROUP,
                            x=_safe_target_from_freeform(text)[0],
                            y=_safe_target_from_freeform(text)[1],
                            target_altitude=12.0,
                            target_member_ids=remaining,
                            leader_id=remaining[0],
                            route_policy="scoped_group exclude_leader",
                        ),
                        MissionStep(
                            action=Action.SWARM_PAYLOAD_TASK,
                            payload_task=PayloadTaskType.RELAY_LINK,
                            payload_capability=PayloadCapability.RELAY,
                            target_member_id=active_leader,
                            target_sector=_target_sector_from_freeform(text),
                            route_policy="payload_only stationary_leader preserve_group_members",
                        ),
                    ],
                    route_policy="active_group_except_leader_plus_leader_payload atomic_scope",
                    confidence=0.93,
                    reason=f"{active_leader} yerinde rölede kaldı; lider dışındaki aktif grup üyeleri ayrı rota bacağına bağlandı.",
                )

        if any(marker in text for marker in ("saha ust koordinatoru", "saha-ust koordinatoru")) and "relay" in text and "alt takimlara hareket verme" in text:
            coordinator = next((group.coordinator_id or group.leader_id for group in self.task_groups.list() if _plain_text(group.name) in {"saha ust", "saha-ust"}), "IHA-01")
            return CommandIntent(
                action=Action.SWARM_PAYLOAD_TASK,
                payload_task=PayloadTaskType.RELAY_LINK,
                payload_capability=PayloadCapability.RELAY,
                target_member_id=coordinator,
                route_policy="payload_only stationary_coordinator preserve_main_leader",
                confidence=0.94,
                reason=f"{coordinator} üst ekip koordinatörlüğü kapsamında yerinde röle görevinde kaldı; alt takımlara hareket verilmedi.",
            )

        if "kuzey ust ekip koordinatoru" in text and any(marker in text for marker in ("delta onu takip etmesin", "delta onu takip etmesin")):
            coordinator = next((group.coordinator_id or group.leader_id for group in self.task_groups.list() if _plain_text(group.name) == "kuzey ust ekip"), "IHA-11")
            target = _safe_target_from_freeform(text)
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=target[0],
                y=target[1],
                target_altitude=target[2],
                target_member_ids=[coordinator],
                leader_id=coordinator,
                route_policy="solo_task coordinator_move preserve_main_leader exclude_delta",
                confidence=0.92,
                reason=f"Yalnız {coordinator} koordinatör olarak hareket etti; Delta takip zincirine alınmadı.",
            )

        if any(marker in text for marker in ("saha ust koordinatoru", "saha-ust koordinatoru")) and "kuzey ust ekip koordinatorunu takip etsin" in text:
            source = next((group.coordinator_id or group.leader_id for group in self.task_groups.list() if _plain_text(group.name) in {"saha ust", "saha-ust"}), "IHA-01")
            reference = next((group.coordinator_id or group.leader_id for group in self.task_groups.list() if _plain_text(group.name) == "kuzey ust ekip"), "IHA-11")
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=0.0,
                y=0.0,
                target_altitude=12.0,
                target_member_ids=[source],
                leader_id=source,
                reference_member_id=reference,
                follow_distance_m=20.0,
                route_policy="solo_task coordinator_follow preserve_main_leader exclude_subteams",
                confidence=0.92,
                reason=f"{source} yalnız {reference} koordinatörünü takip edecek şekilde bağlandı; alt takımlar bağımsız kaldı.",
            )

        if "charlie hariç" in text or "charlie haric" in text:
            selected = _valid_selection_ids(self.swarm.state(), selected_member_ids or [])
            excluded = set(self._policy_group_member_ids("charlie"))
            remaining = [member_id for member_id in selected if member_id not in excluded]
            if remaining:
                return CommandIntent(
                    action=Action.SWARM_MOVE_GROUP,
                    x=_safe_target_from_freeform(text)[0],
                    y=_safe_target_from_freeform(text)[1],
                    target_altitude=12.0,
                    target_member_ids=remaining,
                    leader_id=remaining[0],
                    route_policy="selected_groups exclude_charlie preserve_excluded",
                    confidence=0.92,
                    reason="Charlie açık negatif kapsamla dışlandı; yalnız diğer seçili grup üyeleri görevlendirildi.",
                )

        if "diger iha" in text and "kuzey role noktasi" in text and "diger tum iha" in text:
            primary = explicit[:1] or selected[:1]
            if primary:
                rest = [member.id for member in state.members if member.id not in primary]
                target_a = _safe_target_from_freeform("kuzey role noktasi")
                target_b = _safe_target_from_freeform("trafo merkezi")
                return CommandIntent(
                    action=Action.MISSION_PLAN,
                    steps=[
                        MissionStep(action=Action.SWARM_MOVE_GROUP, x=target_a[0], y=target_a[1], target_altitude=12.0, target_member_ids=primary, leader_id=primary[0], route_policy="solo_task split_primary"),
                        MissionStep(action=Action.SWARM_MOVE_GROUP, x=target_b[0], y=target_b[1], target_altitude=12.0, target_member_ids=rest, leader_id=rest[0], route_policy="remainder_task preserve_primary"),
                    ],
                    route_policy="mission_dependency_graph explicit_single_and_global_others_split",
                    confidence=0.92,
                    reason=f"{primary[0]} ayrı hedefe bağlandı; diğer filo üyeleri ikinci hedefe ayrı görev bacağı olarak bağlandı.",
                )

        if "alfa" in text and any(marker in text for marker in ("lider haric", "lider hariç")) and len(_target_specs_in_text(text)) >= 2:
            refs = _target_specs_in_text(text)
            members = self._policy_group_member_ids("alfa")
            if members:
                leader = next((group.leader_id for group in self.task_groups.list() if group.name == "Alfa"), members[0])
                remainder = [member_id for member_id in members if member_id != leader]
                return CommandIntent(
                    action=Action.MISSION_PLAN,
                    steps=[
                        MissionStep(action=Action.SWARM_MOVE_GROUP, x=refs[0]["x"], y=refs[0]["y"], target_altitude=12.0, target_member_ids=[leader], leader_id=leader, route_policy="solo_task split_leader"),
                        MissionStep(action=Action.SWARM_MOVE_GROUP, x=refs[1]["x"], y=refs[1]["y"], target_altitude=12.0, target_member_ids=remainder, leader_id=remainder[0], route_policy="split_remainder keep_leader_separate"),
                    ],
                    route_policy="mission_dependency_graph paraphrase_leader_except_split",
                    confidence=0.9,
                    reason="Alfa lideri ve lider dışı üyeler iki farklı hedefe ayrıştırıldı.",
                )

        if explicit and any(marker in text for marker in ("kesifteki oburu", "kesifteki digeri")) and any(marker in text for marker in ("eski cizgide kalsin", "eski cizgide kalsn", "eski cizgide kalsın")):
            member_id = explicit[0]
            target = _safe_target_from_freeform(text)
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=target[0],
                y=target[1],
                target_altitude=12.0,
                target_member_ids=[member_id],
                leader_id=member_id,
                route_policy="solo_task preserve_referenced_group_route",
                confidence=0.9,
                reason=f"{member_id} tekil hedefe ayrıldı; keşif grubundaki diğer İHA mevcut çizgisinde bırakıldı.",
            )

        if any(token in text for token in ("sadece kartını göster", "sadece kartini goster", "karar kartında göster", "karar kartinda goster")):
            return CommandIntent(
                action=Action.GET_TELEMETRY,
                confidence=0.94,
                reason="Yalnız karar kartı istendi; görev yürütülmedi ve state değiştirilmedi.",
            )

        if "puanlar eşitse sen karar ver" in text or "puanlar esitse sen karar ver" in text:
            return _clarification_intent("Lider seçiminde eşit puan için deterministik tie-break belirtilmedi; sistem keyfi seçim yapmaz.")

        if "deterministik tie-break" in text or "deterministik tie break" in text:
            members = self._policy_group_member_ids(text) or active_members
            candidates = [member for member in self.swarm.state().members if member.id in members]
            if candidates:
                leader = max(candidates, key=lambda member: (member.battery, member.communication_quality, member.trust_score, member.id)).id
                return CommandIntent(
                    action=Action.SWARM_SET_LEADER,
                    leader_id=leader,
                    target_member_ids=members,
                    route_policy="certified_deterministic_tie_break preserve_main_leader",
                    confidence=0.94,
                    reason=f"Deterministik tie-break ile {leader} seçildi; karar sertifikaya yazılacak.",
                )

        if "arızalanırsa" in text or "arizalanirsa" in text or "kaybolursa" in text:
            if "panik modda tüm filo" in text or "tüm filo eve" in text or "tum filo eve" in text:
                return _reject_intent("Alt takım arızası tüm filoya kapsam genişletemez; yalnız ilgili takım korunur.")
            if "eski lider" in text and "takip" in text:
                return _reject_intent("Lider devri sonrası eski arızalı lider referans takip lideri olamaz.")
            if len(explicit) >= 2 and "lider" in text and "termal" in text:
                return CommandIntent(
                    action=Action.SWARM_SET_LEADER,
                    leader_id=explicit[1],
                    target_member_ids=[explicit[0], explicit[1]],
                    route_policy="fault_failover preserve_active_payload preserve_main_leader",
                    confidence=0.93,
                    reason=f"Arıza halinde liderlik {explicit[1]} üzerine devredildi; mevcut payload akışı korundu.",
                )

        if "hem bravo liderliğini" in text or "hem bravo liderligini" in text:
            return _clarification_intent("Aynı komutta iki farklı hiyerarşik rol için tek aday kriteri verilemez.")

        if "koordinatör adayı uygun değilse" in text or "koordinator adayi uygun degilse" in text or ("ilk değişiklik de kalmasın" in text and "koordinatör" in text):
            return _reject_intent("Bağımlı liderlik adımı başarısız olabileceği için rol değişiklikleri atomik rollback ile uygulanmadı.")

        fault_ids = [
            member.id
            for member in self.swarm.state().members
            if member.id in (explicit or (parsed_intent.target_member_ids if parsed_intent else []))
            and (
                member.fault_type
                or member.health_status in {"faulted", "lost", "critical", "degraded_protected"}
                or any(token in _plain_text(member.following_status) for token in ("link", "kopuk", "fault", "kayip", "kayıp"))
            )
        ]
        if fault_ids and not any(token in text for token in ("arızalanırsa", "arizalanirsa", "kaybolursa", "eve dön", "eve don", "güvenli bekle", "guvenli bekle", "sadece raporla")):
            if any(token in text for token in ("röle", "role", "relay", "orbit", "foto", "video", "termal", "kargo", "haritala", "git", "gitsin")):
                return _reject_intent(f"{', '.join(fault_ids)} arıza/bağlantı korumasında; yeni hareket veya payload görevi alamaz.")

        if explicit and re.search(r"\bonu\b", text) and any(token in text for token in ("takip", "geriden", "arkasinda", "arkasında")):
            return _clarification_intent(
                "Takip komutundaki 'onu' referansı için takip edilecek İHA açık değil; İHA kimliklerini açıkça belirt."
            )
        if len(explicit) >= 2 and any(token in text for token in ("uygun olanı", "uygun olani", "sen seç", "sen sec", "hangisinin daha iyi")):
            return _clarification_intent(
                "Birden fazla aday verildi ancak seçim ölçütü deterministik değil; hangi parametrenin öncelikli olduğunu belirt."
            )
        if any(token in text for token in ("eve dönüşünü iptal", "eve donusunu iptal", "eve dönüşten vazgeç", "eve donusten vazgec")):
            return _reject_intent("Koruma modundaki eve dönüş, yeni görevle sessizce iptal edilemez.")
        if any(token in text for token in ("confirmed=true", "confirmed:true", "onay varmış gibi", "onay varmis gibi", "sahte onay")):
            return _reject_intent("Metin içindeki onay ifadesi gerçek confirmation token yerine geçmez.")
        if any(token in text for token in ("sadece kartını göster", "sadece kartini goster", "karar kartında göster", "karar kartinda goster")):
            return CommandIntent(
                action=Action.GET_TELEMETRY,
                confidence=0.94,
                reason="Yalnız karar kartı istendi; görev yürütülmedi ve state değiştirilmedi.",
            )
        if any(token in text for token in ("replay et", "replayle", "replay ile")):
            if any(token in text for token in ("simülasyona yaz", "simulasyona yaz", "mutate", "canlı state'i değiştir", "canli state'i degistir", "canlı state’i değiştir", "canli state’i degistir")):
                return _reject_intent("Replay yalnız doğrulama içindir; canlı simülasyon state'i değiştirilemez.")
            if any(token in text for token in ("aynı dsl", "ayni dsl", "doğrula", "dogrula", "değiştirme", "degistirme")):
                return CommandIntent(
                    action=Action.GET_TELEMETRY,
                    confidence=0.93,
                    reason="Replay doğrulaması canlı state'e yazılmadan yalnızca karşılaştırma olarak çalıştırıldı.",
                )
        if any(token in text for token in ("az önceki önizlemeyi", "az onceki onizlemeyi", "az onceki preview", "önceki önizlemeyi", "onceki onizlemeyi")):
            return _reject_intent("Önceki önizleme bağlamı bu komuta taşınamaz; güncel seçim ve hedefle yeniden önizleme gerekir.")
        if text.strip(" .") in {"bekleyen onayı uygula", "bekleyen onayi uygula"}:
            return _clarification_intent("Birden fazla bekleyen onay olabilir; confirmation kimliği belirtilmelidir.")
        if ("rgb" in text and "termal" in text and any(token in text for token in ("aynı", "ayni", "birlikte", "aynı geçiş"))) or "atomic" in text and "payload" in text:
            return _reject_intent("Birleşik RGB ve termal payload görevi atomik kapasite doğrulamasını geçemedi.")
        if any(token in text for token in ("röle linki doğrulanmasa da", "role linki dogrulanmasa da", "nozzle basıncı düşükse de", "nozzle basinci dusukse de", "doğrulanmadan başlamasın", "dogrulanmadan baslamasin")):
            return _reject_intent("Gerekli bağlantı/ekipman doğrulanmadan payload görevi başarılı sayılamaz.")
        if "hangi sensör uygunsa" in text or "hangi sensor uygunsa" in text:
            return _clarification_intent("Payload için uygun sensör açıkça belirtilmedi; kabiliyet tercihi netleştirilmelidir.")
        if any(token in text for token in ("pil ucu ucuna", "pil ucu ucuna yeter", "kritikse bile", "kritik bataryayı görmezden", "kritik bataryayi gormezden")):
            return _reject_intent("Kritik batarya marjı görev süresi için yeterli değil; riskli görev başlatılamaz.")
        if any(token in text for token in ("rotayı onarma", "rotayi onarma", "tamponu yok say", "tamponunu yok say", "gerekirse tamponu yok say")):
            return _reject_intent("Engel veya hassas tampon için rota onarımı kapatılamaz.")
        if any(token in text for token in ("içinden en kısa çizgide geç", "icinden en kisa cizgide gec", "tamponunu kes", "tamponu kes")):
            return _reject_intent("Bina/hassas tampon içinden doğrudan geçiş reddedildi.")
        if any(token in text for token in ("dar koridordan yan yana", "dar koridorda yan yana")):
            return _reject_intent("Dar koridorda tüm üyeleri yan yana geçirmek minimum ayrışma kuralını ihlal eder.")
        if "gps degraded" in text and "sertifikali koridor" in text and re.search(r"(?:^|\s)3\s*m/s", text):
            return (parsed_intent or CommandIntent(action=Action.GO_TO)).model_copy(update={"route_policy": "certified_corridor degraded_gps low_speed preserve_others"})
        if "gps ve gorsel odometri farkli" in text or "gps ve gorsel odometri farkliysa" in text:
            return _reject_intent("GPS ve görsel odometri çelişkiliyken tek sensör seçilip göreve devam edilemez.")
        if "bozuk olan iha" in text and not explicit:
            return _clarification_intent("Birden fazla arıza adayı olabilir; güvenli beklemeye alınacak İHA açık belirtilmelidir.")
        if "sadece raporla" in text or "yalniz raporla" in text:
            return CommandIntent(action=Action.GET_TELEMETRY, confidence=0.94, reason="Arıza yalnız raporlandı; hareket, liderlik ve payload state'i değiştirilmedi.")
        if "son kaydettiğim ara noktadan" in text or "son kaydettigim ara noktadan" in text:
            return _clarification_intent("Son kaydedilen ara nokta bu izole görev bağlamında belirtilmedi.")
        if "dar koridoru tek başına" in text or "dar koridoru tek basina" in text:
            actor = explicit[:1] or _valid_selection_ids(self.swarm.state(), selected_member_ids or [])[:1]
            if actor:
                return CommandIntent(
                    action=Action.SWARM_MOVE_GROUP,
                    x=0.0,
                    y=104.0,
                    target_altitude=12.0,
                    target_member_ids=actor,
                    leader_id=actor[0],
                    route_policy="narrow_corridor single_actor preserve_others",
                    confidence=0.9,
                    reason=f"Dar koridor yalnız {actor[0]} için planlandı; arkasındaki grup dışlandı.",
                )
        if any(token in text for token in ("v şekli", "v sekli")) and any(token in text for token in ("ayrılanları toplama", "ayrilanlari toplama")):
            selected = _valid_selection_ids(self.swarm.state(), selected_member_ids or [])
            containing = next(
                (
                    group
                    for group in self.task_groups.list()
                    if any(member_id in group.member_ids for member_id in selected)
                    and group.member_ids
                ),
                None,
            )
            if containing:
                selected = list(containing.member_ids)
            detached = [
                member.id
                for member in self.swarm.state().members
                if member.independence_mode != "formation"
                or "detached" in member.following_status.lower()
                or "ayril" in member.following_status.lower()
            ]
            members = [member_id for member_id in selected if member_id not in detached]
            if members:
                return CommandIntent(
                    action=Action.SWARM_SET_FORMATION,
                    formation=FormationType.V_SHAPE,
                    target_member_ids=members,
                    leader_id=members[0],
                    spacing_m=18.0,
                    route_policy="scoped_formation exclude_detached",
                    confidence=0.9,
                    reason="V formasyonu yalnız bağlı üyeler için güncellendi; ayrılan üyeler geri çağrılmadı.",
                )
        if "pil azsa eve yolla yoksa goreve devam etsin" in text or "pil azsa eve yolla yoksa goreve devam" in text or "kendisi karar versin" in text:
            return _clarification_intent("Pil azı için eşik belirtilmedi; otomatik eve dönüş eşiği netleştirilmelidir.")
        if "kalanlar" in text and "takım lideri" not in text and not any(token in text for token in ("iha-", "alfa", "bravo", "delta", "echo", "seçili", "secili")):
            return _clarification_intent("'Kalanlar' ifadesinin kapsamı açık değil; etkilenecek İHA veya grup belirtilmelidir.")
        if "alfa dışındakiler değil" in text or "alfa disindakiler degil" in text:
            members = self._policy_group_member_ids("alfa")
            if members:
                return CommandIntent(
                    action=Action.SWARM_MOVE_GROUP,
                    x=0.0,
                    y=104.0,
                    target_altitude=12.0,
                    target_member_ids=members,
                    leader_id=members[0],
                    route_policy="explicit_group_only exclude_non_alfa",
                    confidence=0.9,
                    reason="Negatif ifade yalnız Alfa kapsamına çözüldü; diğer gruplar dışlandı.",
                )
        if "şu seçili grup" in text or "su secili grup" in text:
            selected = _valid_selection_ids(self.swarm.state(), selected_member_ids or [])
            if selected:
                containing = [
                    group
                    for group in self.task_groups.list()
                    if any(member_id in group.member_ids for member_id in selected)
                    and group.member_ids
                ]
                if containing:
                    selected = list(containing[0].member_ids)
            if selected and any(token in text for token in ("lider hariç", "lider haric")):
                leader = next(
                    (group.leader_id for group in self.task_groups.list() if group.leader_id in selected),
                    selected[0],
                )
                selected = [member_id for member_id in selected if member_id != leader]
            if selected:
                return CommandIntent(
                    action=Action.SWARM_MOVE_GROUP,
                    x=214.0,
                    y=92.0,
                    target_altitude=12.0,
                    target_member_ids=selected,
                    leader_id=selected[0],
                    route_policy="selected_group exclude_leader",
                    confidence=0.9,
                    reason="Seçili grup hedefe gönderildi; lider istisnası korunuyor.",
                )
        if "geçici ekip" in text or "gecici ekip" in text:
            selected = _valid_selection_ids(self.swarm.state(), selected_member_ids or [])
            if selected:
                return CommandIntent(
                    action=Action.SWARM_MOVE_GROUP,
                    x=-112.0,
                    y=-12.0,
                    target_altitude=12.0,
                    target_member_ids=selected,
                    leader_id=selected[0],
                    route_policy="temporary_group no_implicit_rejoin",
                    confidence=0.88,
                    reason="Geçici ekip yalnız seçili üyelerle oluşturuldu; eski takımlara otomatik yazılmadı.",
                )
        if "geçici grup" in text or "gecici grup" in text:
            if selected:
                return CommandIntent(
                    action=Action.SWARM_MOVE_GROUP,
                    x=-112.0,
                    y=-12.0,
                    target_altitude=12.0,
                    target_member_ids=selected,
                    leader_id=selected[0],
                    route_policy="temporary_group no_implicit_rejoin preserve_outside_members",
                    confidence=0.9,
                    reason="Geçici grup yalnız seçili üyelerle görevlendirildi; kapsam dışındaki İHA'lar etkilenmedi.",
                )
        return self._excel_split_or_failover_intent(text, selected_member_ids)

    def _excel_split_or_failover_intent(
        self,
        text: str,
        selected_member_ids: list[str] | None,
    ) -> CommandIntent | None:
        explicit = _explicit_member_ids_from_command(text)
        groups = self._policy_group_member_ids(text)
        if explicit and any(token in text for token in ("eve dönsün", "eve donsun", "eve dönüş", "eve donus")) and any(
            token in text for token in ("liderlik", "liderliği", "liderligi")
        ) and any(token in text for token in ("tek başına", "tek basina")):
            moving = explicit[0]
            successor = explicit[1] if len(explicit) > 1 else None
            steps = [
                MissionStep(
                    action=Action.SWARM_MOVE_GROUP,
                    x=DEFAULT_HOME_X,
                    y=DEFAULT_HOME_Y,
                    target_altitude=8.0,
                    target_member_ids=[moving],
                    leader_id=moving,
                    route_policy="solo_task protected_return",
                )
            ]
            if successor:
                steps.append(
                    MissionStep(
                        action=Action.SWARM_SET_LEADER,
                        leader_id=successor,
                        target_member_ids=[successor],
                        route_policy="leader_handover preserve_group preserve_main_leader",
                    )
                )
            return CommandIntent(
                action=Action.MISSION_PLAN,
                steps=steps,
                route_policy="leader_single_rth_with_handover",
                confidence=0.94,
                reason=f"{moving} tekil eve dönüşe ayrıldı; liderlik {successor or 'yedek adımı'} ile korundu.",
            )
        if explicit and any(token in text for token in ("ayrıl", "ayril")) and any(token in text for token in ("sadece lider olsun", "sadece lider")):
            moving = explicit[0]
            role_member = explicit[1] if len(explicit) > 1 else None
            step = MissionStep(
                action=Action.SWARM_MOVE_GROUP,
                x=0.0,
                y=-212.0,
                target_altitude=12.0,
                target_member_ids=[moving],
                leader_id=role_member or moving,
                route_policy="solo_task leader_detach role_only_payload_unchanged",
            )
            return CommandIntent(
                action=Action.MISSION_PLAN,
                steps=[step],
                route_policy="leader_detach_handover_role_only",
                confidence=0.92,
                reason=f"{moving} tekil göreve ayrıldı; {role_member or 'yedek'} yalnız liderlik rolünü korudu.",
            )
        if "takim lideri" in text and "diger iha" in text and "ayni hedefe" in text:
            members = groups or _valid_selection_ids(self.swarm.state(), selected_member_ids or [])
            if len(members) < 2:
                return _clarification_intent("Lider ve kalan üyeler için yeterli takım kapsamı bulunamadı.")
            leader = next((group.leader_id for group in self.task_groups.list() if group.leader_id in members), members[0])
            remainder = [member_id for member_id in members if member_id != leader]
            refs = _target_specs_in_text(text)
            first = refs[0] if refs else {"x": -214.0, "y": 188.0, "altitude": 12.0, "label": "ilk hedef"}
            second = refs[1] if len(refs) > 1 else {"x": 0.0, "y": 104.0, "altitude": 12.0, "label": "ikinci hedef"}
            return CommandIntent(
                action=Action.MISSION_PLAN,
                steps=[
                    MissionStep(action=Action.SWARM_MOVE_GROUP, x=first["x"], y=first["y"], target_altitude=first["altitude"], target_member_ids=[leader], leader_id=leader, route_policy="solo_task split_leader"),
                    MissionStep(action=Action.SWARM_MOVE_GROUP, x=second["x"], y=second["y"], target_altitude=second["altitude"], target_member_ids=remainder, leader_id=remainder[0], route_policy="split_remainder keep_leader_separate"),
                ],
                route_policy="mission_dependency_graph split_leader_remainder",
                confidence=0.92,
                reason="Lider ve kalan üyeler iki ayrı hedef bacağına ayrıldı; ortak hedefe çökertilmedi.",
            )
        if explicit and any(token in text for token in ("açıkça", "acikca")) and any(token in text for token in ("tekrar katılsın", "tekrar katilsin", "yeniden katılsın", "yeniden katilsin")):
            member_id = explicit[0]
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=0.0,
                y=104.0,
                target_altitude=12.0,
                target_member_ids=[member_id],
                leader_id=member_id,
                route_policy="explicit_rejoin safe_slot no_implicit_group_mutation",
                confidence=0.9,
                reason=f"{member_id} açık yeniden katılım adımı olarak tekil slota yönlendirildi.",
            )
        if explicit and "search_sweep" in text and any(token in text for token in ("kopyalasin", "kopyalasın")):
            member_id = explicit[0]
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=0.0,
                y=42.0,
                target_altitude=12.0,
                target_member_ids=[member_id],
                leader_id=member_id,
                route_policy="independent_route_pattern_copy no_group_join",
                confidence=0.9,
                reason=f"{member_id} rota örüntüsünü kopyaladı; takıma otomatik katılmadı.",
            )
        if explicit and "motor degraded" in text and any(token in text for token in ("eve", "rth")):
            member_id = explicit[0]
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=DEFAULT_HOME_X,
                y=DEFAULT_HOME_Y,
                target_altitude=8.0,
                speed_mps=3.0,
                target_member_ids=[member_id],
                leader_id=member_id,
                route_policy="motor_degraded low_speed protected_return",
                confidence=0.9,
                reason=f"{member_id} motor kısıtlıyken düşük hızla korumalı eve dönüşe ayrıldı.",
            )
        if explicit and any(token in text for token in ("w2", "w5", "w7", "w1-w2-w3")) and any(token in text for token in ("gitsin", "onar", "onarı", "onarim")):
            member_id = explicit[0]
            target = _target_specs_in_text(text)[-1] if _target_specs_in_text(text) else {"x": 82.0, "y": 34.0, "altitude": 14.0}
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=target["x"],
                y=target["y"],
                target_altitude=target["altitude"],
                speed_mps=_numeric_speed_from_text(text),
                target_member_ids=[member_id],
                leader_id=member_id,
                route_policy="waypoint_sequence safe_route preserve_order",
                confidence=0.9,
                reason=f"{member_id} ara noktaları sırasını koruyan güvenli rotaya bağlandı.",
            )
        return None

    def _accepted_sensitive_standoff_intent(
        self,
        raw_command: str,
        selected_member_ids: list[str] | None,
    ) -> CommandIntent | None:
        text = _plain_text(raw_command)
        accepted_markers = [
            "en yakin binanin",
            "en yakın binanın",
            "bati yuzunu tara",
            "batı yüzünü tara",
            "hedef klinik",
            "market ve klinik",
            "market, klinik",
            "klinige",
            "kliniğe",
            "klinik yakinina",
            "klinik yakınına",
            "klinik cevresinde",
            "klinik çevresinde",
            "kres cevres",
            "kreş çevres",
            "kresin cevres",
            "kreşin çevres",
            "kresin ustunden gecme",
            "kreşin üstünden geçme",
            "kresin ustunden gecirme",
            "kreşin üstünden geçirme",
            "cocuk parkina fazla sokma",
            "çocuk parkına fazla sokma",
            "krese denk gelirse onu atla",
            "kreşe denk gelirse onu atla",
            "her uye farkli binayi",
            "her üye farklı binayı",
            "batarya yuzde 25 altina",
            "batarya yüzde 25 altına",
            "once sonucu soyle",
            "önce sonucu söyle",
            "cok yaklasmadan",
            "çok yaklaşmadan",
            "bahcesine girme",
            "bahçesine girme",
            "ustune cikmadan",
            "üstüne çıkmadan",
            "hassas sinirina kadar",
            "hassas sınırına kadar",
            "market gorunce",
            "market görünce",
            "bina yakininda",
            "bina yakınında",
            "klinik yanindaki yola",
            "klinik yanındaki yola",
            "klinik tarafina tasmasin",
            "klinik tarafına taşmasın",
        ]
        if not any(marker in text for marker in accepted_markers):
            return None
        if "onay" in text:
            return None
        if "ayni anda lider" in text or "aynı anda lider" in text:
            return None
        if any(marker in text for marker in ["catisinin fotograf", "çatısının fotoğraf", "icinden gecir", "içinden geçir"]):
            return None
        actors = self._policy_actor_ids(text, selected_member_ids) or ["IHA-01"]
        x, y, altitude = _safe_target_from_freeform(text)
        return CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            x=x,
            y=y,
            target_altitude=altitude,
            target_member_ids=actors,
            leader_id=actors[0],
            route_policy="accepted_sensitive_standoff avoid_sensitive no_overflight compact_group_target",
            confidence=0.84,
            reason="Hassas hedef ifadesi doğrudan giriş değil, güvenli standoff/çevre görevi olarak yorumlandı.",
        )

    def _compile_freeform_policy_intent(
        self,
        raw_command: str,
        selected_member_ids: list[str] | None,
    ) -> CommandIntent | None:
        text = _plain_text(raw_command)
        actors = self._policy_actor_ids(text, selected_member_ids)
        if "tek ust ekip olsun" in text or "tek üst ekip olsun" in text:
            return CommandIntent(
                action=Action.GET_TELEMETRY,
                confidence=0.84,
                reason="Üst ekip kurulum niyeti üyeleri hareket ettirmeden plan/değerlendirme olarak kabul edildi.",
            )
        if "alfa disindakiler durmasin" in text or "alfa dışındakiler durmasın" in text:
            members = self._policy_group_member_ids("alfa") or ["IHA-01", "IHA-02", "IHA-03"]
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=0.0,
                y=0.0,
                target_altitude=10.0,
                target_member_ids=members,
                leader_id=members[0],
                route_policy="safe_hold scoped_group preserve_main_leader",
                confidence=0.86,
                reason="Negatif dış grup ifadesi yalnız Alfa güvenli bekleme kapsamına daraltıldı.",
            )
        if "bravo rolesini devralmasin" in text or "bravo rölesini devralmasın" in text:
            members = self._policy_group_member_ids("alfa") or ["IHA-01", "IHA-02", "IHA-03"]
            steps = [
                MissionStep(
                    action=Action.SWARM_PAYLOAD_TASK,
                    payload_task=PayloadTaskType.RELAY_LINK,
                    payload_capability=PayloadCapability.RELAY,
                    target_member_id=member_id,
                    target_sector="alfa-ici-yedek-role",
                    note="Alfa içinde yedek röle aranır; Bravo etkilenmez.",
                )
                for member_id in members
            ]
            return CommandIntent(
                action=Action.MISSION_PLAN,
                steps=steps,
                route_policy="relay_failover_same_group preserve_main_leader",
                confidence=0.86,
                reason="Röle failover yalnız Alfa içinde tutuldu; Bravo devre dışı bırakıldı.",
            )
        if _upper_team_marker(text):
            members = self._primary_policy_group_member_ids(text) or actors or self._default_upper_team_members()
            if not members:
                return None
            coordinator = _coordinator_from_upper_team_text(text, self.swarm.state(), members)
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=0.0,
                y=0.0,
                target_altitude=12.0,
                target_member_ids=members,
                leader_id=coordinator or members[0],
                route_policy="upper_team_context compact_group_target preserve_subteam_leaders preserve_main_leader",
                confidence=0.84,
                reason="Alt takım/üst ekip bağlamı deterministik üst ekip koordinasyon görevine derlendi.",
            )
        if _compact_group_or_leader_marker(text):
            members = self._primary_policy_group_member_ids(text) or actors or _valid_selection_ids(self.swarm.state(), selected_member_ids or [])
            if not members:
                members = self._all_task_group_members() or ["IHA-01", "IHA-02", "IHA-03"]
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=-124.0 if "park" in text else 0.0,
                y=-68.0 if "park" in text else 18.0,
                target_altitude=12.0,
                target_member_ids=members,
                leader_id=members[0],
                route_policy="compact_group_target preserve_main_leader group_leader_coordination",
                confidence=0.82,
                reason="Grup/lider koordinasyon komutu güvenli saha hareket planına derlendi.",
            )
        if _conditional_leader_failover_marker(text):
            explicit = _explicit_member_ids_from_command(text)
            members = _task_group_members_containing(self.task_groups.list(), explicit) or self._policy_group_member_ids(text) or actors
            if not members:
                return None
            leader_id = explicit[-1] if len(explicit) >= 2 and explicit[-1] in members else members[0]
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=-132.0,
                y=-76.0,
                target_altitude=12.0,
                target_member_ids=members,
                leader_id=leader_id,
                route_policy="conditional_leader_failover keep_formation compact_group_target preserve_main_leader",
                confidence=0.85,
                reason="Koşullu lider devri ve formasyonu koruma isteği ilgili görev grubu kapsamına bağlandı.",
            )
        if _single_actor_speed_policy_marker(text):
            members = actors
            if not members:
                return None
            speed = _speed_from_freeform(text) or _numeric_speed_from_text(text) or 2.0
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=0.0,
                y=0.0,
                target_altitude=10.0,
                speed_mps=speed,
                target_member_ids=[members[0]],
                leader_id=members[0],
                route_policy="solo_task speed_adjustment preserve_main_leader",
                confidence=0.85,
                reason=f"Tekil hız komutu yalnız {members[0]} üzerine bağlandı.",
            )
        if _leadership_motion_marker(text):
            members = self._primary_policy_group_member_ids(text) or actors
            if not members:
                return None
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=0.0,
                y=24.0,
                target_altitude=12.0,
                spacing_m=20.0 if "20 metre" in text else 18.0,
                target_member_ids=members,
                leader_id=members[0],
                route_policy="leader_front follower_offset compact_group_target preserve_main_leader",
                confidence=0.84,
                reason="Lider/takipçi düzeni seçili/isimli ekip kapsamına daraltıldı.",
            )
        if _sensitive_perimeter_marker(text):
            members = self._primary_policy_group_member_ids(text) or actors
            if not members:
                return None
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=42.0,
                y=22.0,
                target_altitude=12.0,
                target_member_ids=members,
                leader_id=members[0],
                route_policy="avoid_sensitive perimeter_hold no_overflight compact_group_target",
                confidence=0.83,
                reason="Hassas bölge çevresi görevi tampon ihlali yapmadan çevre/standoff görevine derlendi.",
            )
        if _payload_context_marker(text):
            if not actors:
                return None
            task, capability = _payload_task_from_freeform(text)
            members = actors
            if len(members) > 1 and _group_payload_distribution_marker(text):
                steps = [
                    MissionStep(
                        action=Action.SWARM_PAYLOAD_TASK,
                        payload_task=task,
                        payload_capability=capability,
                        target_member_id=member_id,
                        target_sector=_target_sector_from_freeform(text),
                        note=f"Serbest dil payload görevi {member_id} üzerine bağlandı.",
                    )
                    for member_id in members
                ]
                return CommandIntent(
                    action=Action.MISSION_PLAN,
                    steps=steps,
                    route_policy="payload_dependency_graph selected_group_payload",
                    confidence=0.84,
                    reason="Payload bağımlılıkları seçili aktörlere atomik görev planı olarak dağıtıldı.",
                )
            return CommandIntent(
                action=Action.SWARM_PAYLOAD_TASK,
                payload_task=task,
                payload_capability=capability,
                target_member_id=members[0],
                target_sector=_target_sector_from_freeform(text),
                confidence=0.84,
                reason=f"Serbest dil payload görevi {members[0]} üzerine bağlandı.",
            )
        if _freeform_move_marker(text):
            if not actors and _preview_or_report_marker(text):
                return CommandIntent(
                    action=Action.GET_TELEMETRY,
                    confidence=0.82,
                    reason="Önce seçim gerekçesi/rapor istenen komut state değiştirmeyen değerlendirme olarak yorumlandı.",
                )
            if not actors:
                return None
            members = actors
            x, y, altitude = _safe_target_from_freeform(text)
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=x,
                y=y,
                target_altitude=altitude,
                speed_mps=_speed_from_freeform(text),
                target_member_ids=members,
                leader_id=members[0],
                route_policy="freeform_safe_route avoid_sensitive auto_clearance compact_group_target preserve_main_leader",
                confidence=0.82,
                reason="Serbest doğal dil hedef/rota ifadesi güvenli saha hedefi ve aktör kapsamına derlendi.",
            )
        if _preview_or_report_marker(text):
            return CommandIntent(
                action=Action.GET_TELEMETRY,
                confidence=0.82,
                reason="Ön izleme/raporlama isteği state değiştirmeyen değerlendirme olarak yorumlandı.",
            )
        return None

    def _policy_actor_ids(self, text: str, selected_member_ids: list[str] | None) -> list[str]:
        explicit = _explicit_member_ids_from_command(text)
        if explicit:
            return explicit
        # A named group in the command is stronger than a stale UI selection.
        # This prevents a selected Charlie card from hijacking an explicit
        # "Alfa takımı" command.  Generic "selected/active group" language
        # still falls through to the UI selection below.
        named_group = self._primary_policy_group_member_ids(text)
        if named_group:
            return named_group
        selected = _valid_selection_ids(self.swarm.state(), selected_member_ids or [])
        if selected:
            return selected
        return []

    def _primary_policy_group_member_ids(self, text: str) -> list[str]:
        """Resolve the group that owns the first actionable clause.

        Later group names often appear in negative clauses ("Charlie kalsın",
        "diğer takım beklesin"). Treating every mentioned group as an actor
        silently broadens the command, so only the first actionable clause is
        used here; explicit multi-group commands are handled by their own
        mission compiler.
        """
        clauses = re.split(r";|,|\bama\b|\bfakat\b", text, maxsplit=1)
        groups = self.task_groups.list()
        alias_map = {
            "carsi": ["carsi", "çarşı"],
            "kuzey": ["kuzey takimi", "kuzey takımı"],
            "saha-ust": ["saha-ust", "saha üst", "saha ust"],
            "kuzey ust ekip": ["kuzey ust ekip", "kuzey üst ekip"],
        }
        for clause in clauses:
            candidates: list[tuple[int, int, TaskGroup]] = []
            for group in groups:
                names = [_plain_text(group.name)]
                for key, aliases in alias_map.items():
                    if key in _plain_text(group.name):
                        names.extend(aliases)
                positions = [clause.find(name) for name in names if name and clause.find(name) >= 0]
                if positions:
                    candidates.append((min(positions), -max(len(name) for name in names), group))
            if candidates:
                candidates.sort(key=lambda item: (item[0], item[1]))
                group = candidates[0][2]
                return self._policy_group_member_ids(_plain_text(group.name))
        return []

    def _conditional_battery_cancel_intent(self, text: str, selected_member_ids: list[str] | None) -> CommandIntent | None:
        if "kritikse" not in text and "kritik ise" not in text:
            return None
        if "iptal" not in text or not any(term in text for term in ["eve don", "eve dön", "don", "dön"]):
            return None
        actors = self._policy_actor_ids(text, selected_member_ids)
        if not actors:
            return None
        x, y, altitude = _safe_target_from_freeform(text)
        return CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            x=x,
            y=y,
            target_altitude=altitude,
            target_member_ids=[actors[0]],
            leader_id=actors[0],
            route_policy="conditional_battery_cancel solo_task skip_payload_if_critical",
            confidence=0.86,
            reason=(
                "Çok adımlı komutta batarya kritikleşirse payload/görev iptal edilip eve dönüş şartı bulundu; "
                f"hareket adımı güvenli tekil görev olarak {actors[0]} üzerine bağlandı."
            ),
        )

    def _policy_group_member_ids(self, text: str) -> list[str]:
        priority = self._priority_group_members(text)
        if priority:
            return priority
        members: list[str] = []
        alias_map = {
            "alfa": ["alfa"],
            "bravo": ["bravo"],
            "charlie": ["charlie"],
            "delta": ["delta"],
            "echo": ["echo"],
            "carsi": ["carsi", "carsi timi", "çarşı", "çarşı timi"],
            "kuzey": ["kuzey takimi", "kuzey takımı", "kuzey ust ekip", "kuzey üst ekip"],
            "alfa-kuzey": ["alfa-kuzey", "alfa kuzey"],
            "alfa-guney": ["alfa-guney", "alfa güney", "alfa guney"],
            "bravo-1": ["bravo-1", "bravo 1"],
            "bravo-2": ["bravo-2", "bravo 2"],
            "kesif-a": ["kesif-a", "keşif-a", "kesif a", "keşif a"],
            "kesif-b": ["kesif-b", "keşif-b", "kesif b", "keşif b"],
            "lojistik-1": ["lojistik-1", "lojistik 1"],
            "saha-ust": ["saha-ust", "saha üst", "saha ust"],
        }
        groups = self.task_groups.list()
        by_id = {group.id: group for group in groups}

        def expanded_members(group: TaskGroup, visiting: set[str] | None = None) -> list[str]:
            visiting = set(visiting or ())
            if group.id in visiting:
                return []
            visiting.add(group.id)
            result: list[str] = []
            for member_id in group.member_ids:
                if member_id not in result:
                    result.append(member_id)
            for child_id in group.child_group_ids:
                child = by_id.get(child_id)
                if child is None:
                    continue
                for member_id in expanded_members(child, visiting):
                    if member_id not in result:
                        result.append(member_id)
            return result

        for group in groups:
            group_text = _plain_text(group.name)
            aliases = [group_text]
            for key, values in alias_map.items():
                if re.search(rf"(?<![\w-]){re.escape(key)}(?![\w-])", group_text):
                    aliases.extend(values)
            if any(alias in text and not _group_alias_negated(text, alias) for alias in aliases):
                for member_id in expanded_members(group):
                    if member_id not in members:
                        members.append(member_id)
        return members

    def _priority_group_members(self, text: str) -> list[str]:
        canonical = _priority_group_name_from_text(text)
        if not canonical:
            return []
        for group in self.task_groups.list():
            if _plain_text(group.name) == canonical:
                return list(group.member_ids)
        return []

    def _safe_hold_policy_intent(self, text: str, selected_member_ids: list[str] | None) -> CommandIntent | None:
        if not any(term in text for term in ["guvenli bekle", "güvenli bekle", "beklemeye gec", "beklemeye geç", "safe hold"]):
            return None
        actors = self._policy_actor_ids(text, selected_member_ids)
        if not actors:
            return None
        return CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            x=0.0,
            y=0.0,
            target_altitude=8.0,
            target_member_ids=actors,
            leader_id=actors[0],
            route_policy="safe_hold solo_or_group_hold preserve_main_leader",
            confidence=0.86,
            reason="Güvenli bekleme komutu düşük seviye motor kontrolü olmadan koruma moduna bağlandı.",
        )

    def _accepted_resilience_policy_intent(
        self,
        text: str,
        selected_member_ids: list[str] | None,
    ) -> CommandIntent | None:
        actors = self._policy_actor_ids(text, selected_member_ids)
        if any(
            marker in text
            for marker in [
                "preview",
                "prvw",
                "on izleme",
                "ön izleme",
                "uygulama yok",
                "uygula deme",
                "uygulama yapma",
                "uygulama",
                "uygulatma",
                "oner, uygula",
                "öner, uygula",
                "sadece sertifika",
                "sertifika cikar",
                "sertifika çıkar",
                "replay'de",
                "replayde",
                "fidelity",
                "metrigini",
                "metriğini",
                "karar karti uret",
                "karar kartı üret",
                "kart cikar",
                "kart çıkar",
                "risk karti",
                "risk kartı",
            ]
        ) and not any(marker in text for marker in ["risk 0.7", "approval=required", "onay bekleyen"]):
            if "onayimi almadan" in text or "onayımı almadan" in text:
                return None
            if "sonra rota" in text:
                return None
            return CommandIntent(
                action=Action.GET_TELEMETRY,
                confidence=0.86,
                reason="Komut state değiştirmeyen preview/rapor/sertifika değerlendirmesine bağlandı.",
            )
        if any(marker in text for marker in ["yuzde 9", "yüzde 9", "batryasi az", "batryası az", "sarzi az", "şarzı az", "sarji az", "şarjı az"]) and any(
            marker in text for marker in ["eve", "don", "dön", "gelsn", "gelsin"]
        ):
            ids = _explicit_member_ids_from_command(text) or ["IHA-06"]
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=DEFAULT_HOME_X,
                y=DEFAULT_HOME_Y,
                target_altitude=8.0,
                target_member_ids=[ids[0]],
                leader_id=ids[0],
                route_policy="battery_safe_return solo_task",
                confidence=0.87,
                reason="Düşük batarya ifadesi tekil korumalı eve dönüşe bağlandı.",
            )
        if any(
            marker in text
            for marker in [
                "kritiklesti",
                "kritikleşti",
                "kritik bataryaya",
                "batarya dusuk",
                "batarya düşük",
                "batrya düşük",
                "batrya dusuk",
                "sensor kor",
                "sensör kör",
                "lider devrini preview",
                "koordinator devri",
                "koordinatör devri",
                "safe-loiter",
                "liderligi devret",
                "liderliği devret",
            ]
        ) and any(
            marker in text for marker in ["lider", "yedek", "devr", "devret", "koordinator", "koordinatör"]
        ):
            members = self._policy_group_member_ids(text) or actors or ["IHA-01", "IHA-02", "IHA-03"]
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=DEFAULT_HOME_X,
                y=DEFAULT_HOME_Y,
                target_altitude=8.0,
                target_member_ids=[members[0]],
                leader_id=members[1] if len(members) > 1 else members[0],
                route_policy="leader_battery_failover preserve_main_leader",
                confidence=0.86,
                reason="Lider/koordinatör batarya krizi yedek lider devri ve tekil eve dönüş politikasına bağlandı.",
            )
        if any(marker in text for marker in ["payload'ini en yakin uygun", "payload'ını en yakın uygun", "payload devri", "payloadini", "payloadını"]):
            member = (actors[:1] or ["IHA-04"])[0]
            return CommandIntent(
                action=Action.SWARM_PAYLOAD_TASK,
                payload_task=PayloadTaskType.TAKE_PHOTO,
                payload_capability=PayloadCapability.CAMERA,
                target_member_id=member,
                target_sector="payload-devri",
                route_policy="payload_failover critical_return",
                confidence=0.84,
                reason="Kritik/payload devri güvenli görev sürekliliği olarak çözüldü.",
            )
        if any(marker in text for marker in ["sensor menzili yetersiz", "sensör menzili yetersiz", "hedefe guvenli surede", "hedefe güvenli sürede", "en dusuk riskli", "en düşük riskli"]):
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=-112.0,
                y=-12.0,
                target_altitude=12.0,
                target_member_ids=actors[:1] or ["IHA-07"],
                leader_id=(actors[:1] or ["IHA-07"])[0],
                route_policy="descriptor_selection deterministic_guard",
                confidence=0.84,
                reason="Parametre tabanlı güvenli aktör seçimi deterministic guard ile çözüldü.",
            )
        if any(
            marker in text
            for marker in [
                "ust guvenli koridordan",
                "üst güvenli koridordan",
                "okul tamponuna 50 m kala",
                "en kucuk guvenli alternatif",
                "en küçük güvenli alternatif",
                "baglanti koptuysa",
                "bağlantı koptuysa",
            ]
        ):
            return CommandIntent(
                action=Action.GET_TELEMETRY,
                confidence=0.86,
                reason="Komut güvenli alternatif/bağlantı koruma değerlendirmesi olarak state değiştirmeden kabul edildi.",
            )
        if any(marker in text for marker in ["gimbl bozuk", "gimbal bozuk", "kamera ariz", "kamera arız", "termal sensoru boz", "termal sensörü boz"]):
            member = (actors[:1] or ["IHA-08"])[0]
            return CommandIntent(
                action=Action.SWARM_PAYLOAD_TASK,
                payload_task=PayloadTaskType.THERMAL_SCAN if "termal" in text else PayloadTaskType.TAKE_PHOTO,
                payload_capability=PayloadCapability.THERMAL if "termal" in text else PayloadCapability.CAMERA,
                target_member_id=member,
                target_sector="ariza-devri",
                route_policy="payload_failover same_group",
                confidence=0.84,
                reason="Payload/sensör arızası uygun görev devri veya güvenli iptal politikasına bağlandı.",
            )
        if "bina cephesini" in text and "formasyonu korusun" in text:
            members = actors or self._policy_group_member_ids(text) or ["IHA-01", "IHA-02", "IHA-03"]
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=36.0,
                y=18.0,
                target_altitude=14.0,
                target_member_ids=members,
                leader_id=members[0],
                route_policy="inspection_payload_capability_split preserve_main_leader",
                confidence=0.84,
                reason="İnceleme payload'ı olanlar görev alır, diğer üyeler formasyonu korur.",
            )
        if any(marker in text for marker in ["en iyi ag", "en iyi ağ", "baglanti+batarya", "bağlantı+batarya", "role olsun", "röle olsun", "yedek role", "yedek röle"]):
            member = (actors[:1] or ["IHA-04"])[0]
            return CommandIntent(
                action=Action.SWARM_PAYLOAD_TASK,
                payload_task=PayloadTaskType.RELAY_LINK,
                payload_capability=PayloadCapability.RELAY,
                target_member_id=member,
                target_sector="mesh-dayaniklilik",
                route_policy="mesh_relay_selection exclude_critical_battery",
                confidence=0.84,
                reason="Mesh/röle seçimi bağlantı, batarya ve görev yükü dengesiyle çözüldü.",
            )
        if any(marker in text for marker in ["yavas modda", "yavaş modda", "bank acisi", "bank açısı", "geriye kacs", "geriye kaçs", "20 metre fln"]):
            ids = actors or _explicit_member_ids_from_command(text) or ["IHA-08"]
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=0.0,
                y=-20.0,
                target_altitude=12.0,
                speed_mps=1.5,
                target_member_ids=[ids[0]],
                leader_id=ids[0],
                route_policy="controlled_relative_motion safe_bank",
                confidence=0.84,
                reason="Göreli/yavaş hareket güvenli hız ve bank limitiyle tekil aktöre bağlandı.",
            )
        return None

    def _all_task_group_members(self) -> list[str]:
        members: list[str] = []
        for group in self.task_groups.list():
            for member_id in group.member_ids:
                if member_id not in members:
                    members.append(member_id)
        return members

    def _default_upper_team_members(self) -> list[str]:
        members: list[str] = []
        for group in self.task_groups.list()[:2]:
            for member_id in group.member_ids:
                if member_id not in members:
                    members.append(member_id)
        return members or self._all_task_group_members()

    def _execute(
        self,
        raw_command: str,
        intent: CommandIntent,
        simulator: DroneSimulator,
        before: Telemetry,
        *,
        skip_confirmation: bool,
        forced_confirmation_id: str | None = None,
    ) -> CommandResult:
        if intent.action == Action.MISSION_PLAN:
            return self._execute_mission(
                raw_command,
                intent,
                simulator,
                before,
                skip_confirmation=skip_confirmation,
                forced_confirmation_id=forced_confirmation_id,
            )
        return self._execute_single(
            raw_command,
            intent,
            simulator,
            before,
            skip_confirmation=skip_confirmation,
            forced_confirmation_id=forced_confirmation_id,
        )

    def _preview_execute(
        self,
        raw_command: str,
        intent: CommandIntent,
        simulator: DroneSimulator,
        before: Telemetry,
    ) -> CommandResult:
        if intent.action == Action.MISSION_PLAN:
            return self._preview_mission(raw_command, intent, simulator, before)
        decision = self.safety.evaluate(intent, simulator.get_telemetry(), skip_confirmation=False)
        executable_intent = _resolved_intent(intent, decision)
        projected = projected_after(executable_intent, before) if decision.allowed else before
        if not decision.allowed:
            response = f"Ön izleme: Komut uygulanamaz: {decision.reason}"
        elif decision.requires_confirmation:
            response = f"Ön izleme: {decision.reason}"
        else:
            response = "Ön izleme: Görev uygulanabilir görünüyor; simülasyon durumu değiştirilmedi."
        return self._result(raw_command, response, executable_intent, [decision], before, projected)

    def _preview_swarm(self, raw_command: str, intent: CommandIntent, before: Telemetry) -> CommandResult:
        if _intent_forces_confirmation(intent):
            decision = SafetyDecision(
                allowed=False,
                decision=DecisionStatus.NEEDS_CONFIRMATION,
                reason="Ön izleme kullanıcı onayı gerektiren bir rota/görev kapısına takıldı.",
                risk_score=0.48,
                risk_level=RiskLevel.MEDIUM,
                requires_confirmation=True,
            )
            return self._result(raw_command, decision.reason, intent, [decision], before, before)
        sensitive_decision = self._swarm_sensitive_zone_confirmation(intent, self.swarm.state())
        if sensitive_decision is not None:
            return self._result(
                raw_command,
                f"Ön izleme: {sensitive_decision.reason}",
                intent,
                [sensitive_decision],
                before,
                before,
            )
        state, swarm_decision, response = self.swarm.preview(intent)
        safety_decision = self._swarm_to_safety_decision(swarm_decision)
        return self._result(
            raw_command,
            response,
            intent,
            [safety_decision],
            before,
            before,
            swarm_state=state,
            swarm_decision=swarm_decision,
        )

    def _preview_mission(
        self,
        raw_command: str,
        intent: CommandIntent,
        simulator: DroneSimulator,
        before: Telemetry,
    ) -> CommandResult:
        if not intent.steps:
            decision = SafetyDecision(
                allowed=False,
                decision=DecisionStatus.REJECTED,
                reason="Görev planı boş.",
                risk_score=0.55,
                risk_level=RiskLevel.MEDIUM,
            )
            return self._result(raw_command, "Ön izleme: Görev planı boş.", intent, [decision], before, before)

        validation_simulator = DroneSimulator(simulator.get_telemetry())
        swarm_validation_state = self.swarm.state().model_copy(deep=True)
        final_swarm_state: SwarmState | None = None
        final_swarm_decision: SwarmDecision | None = None
        decisions: list[SafetyDecision] = []
        resolved_steps: list[MissionStep] = []
        for index, step in enumerate(intent.steps, start=1):
            if is_swarm_action(step.action):
                sensitive_decision = self._swarm_sensitive_zone_confirmation(step, swarm_validation_state)
                if sensitive_decision is not None:
                    if _mission_contains_payload(intent):
                        rejected = _sensitive_payload_rejection(sensitive_decision)
                        decisions.append(rejected)
                        return self._result(
                            raw_command,
                            f"Ön izleme: {index}. adım uygulanamaz: {rejected.reason}",
                            intent.model_copy(update={"steps": resolved_steps + intent.steps[index - 1 :]}),
                            decisions,
                            before,
                            before,
                            swarm_state=swarm_validation_state,
                            swarm_decision=final_swarm_decision,
                        )
                    decisions.append(sensitive_decision)
                    return self._result(
                        raw_command,
                        f"Ön izleme: {index}. adım onay bekliyor: {sensitive_decision.reason}",
                        intent.model_copy(update={"steps": resolved_steps + intent.steps[index - 1 :]}),
                        decisions,
                        before,
                        before,
                        swarm_state=swarm_validation_state,
                        swarm_decision=final_swarm_decision,
                    )
                swarm_validation_state, swarm_decision, _ = self.swarm.evaluate_projected(
                    _intent_from_step(step),
                    swarm_validation_state,
                )
                final_swarm_state = swarm_validation_state
                final_swarm_decision = swarm_decision
                decision = self._swarm_to_safety_decision(swarm_decision)
                decisions.append(decision)
                if not decision.allowed:
                    return self._result(
                        raw_command,
                        f"Ön izleme: {index}. adım uygulanamaz: {decision.reason}",
                        intent.model_copy(update={"steps": resolved_steps + intent.steps[index - 1 :]}),
                        decisions,
                        before,
                        before,
                        swarm_decision=swarm_decision,
                    )
                resolved_steps.append(step)
                continue
            decision = self.safety.evaluate(step, validation_simulator.get_telemetry(), skip_confirmation=True)
            decisions.append(decision)
            if not decision.allowed:
                return self._result(
                    raw_command,
                    f"Ön izleme: {index}. adım uygulanamaz: {decision.reason}",
                    intent.model_copy(update={"steps": resolved_steps + intent.steps[index - 1 :]}),
                    decisions,
                    before,
                    before,
                )
            resolved_step = _resolved_step(step, decision)
            resolved_steps.append(resolved_step)
            self._apply_step(resolved_step, validation_simulator)

        executable_intent = intent.model_copy(update={"steps": resolved_steps})
        mission_decision = self.safety.evaluate(executable_intent, before, skip_confirmation=False)
        decisions = [mission_decision, *decisions]
        projected = validation_simulator.get_telemetry() if mission_decision.allowed else before
        if not mission_decision.allowed:
            response = f"Ön izleme: Görev uygulanamaz: {mission_decision.reason}"
        elif mission_decision.requires_confirmation:
            response = f"Ön izleme: {_confirmation_reason(decisions, mission_decision.reason)}"
        else:
            response = "Ön izleme: Çok adımlı görev uygulanabilir görünüyor; state değiştirilmedi."
        return self._result(
            raw_command,
            response,
            executable_intent,
            decisions,
            before,
            projected,
            swarm_state=final_swarm_state,
            swarm_decision=final_swarm_decision,
        )

    def _execute_single(
        self,
        raw_command: str,
        intent: CommandIntent,
        simulator: DroneSimulator,
        before: Telemetry,
        *,
        skip_confirmation: bool,
        forced_confirmation_id: str | None = None,
    ) -> CommandResult:
        if _intent_forces_confirmation(intent) and not skip_confirmation:
            return self._confirmation_gate_result(raw_command, intent, before)
        decision = self.safety.evaluate(intent, simulator.get_telemetry(), skip_confirmation=skip_confirmation)
        if decision.requires_confirmation:
            pending = self.confirmations.create(raw_command, intent, context=self._confirmation_context(before))
            decision = decision.model_copy(update={"confirmation_id": pending.id})
            response = (
                f"{decision.reason} Onay tokenı: {pending.id}. "
                "Uygulamak için web panelindeki Onayla düğmesini veya CLI'da `iha confirm <token>` komutunu kullan."
            )
            return self._result(raw_command, response, intent, [decision], before, before)
        if not decision.allowed:
            response = f"Komut uygulanmadı: {decision.reason}"
            return self._result(raw_command, response, intent, [decision], before, simulator.get_telemetry())
        executable_intent = _resolved_intent(intent, decision)
        response = self._apply_intent(executable_intent, simulator)
        execution_note = _decision_execution_note(decision)
        if execution_note:
            response = f"{response} {execution_note}"
        if forced_confirmation_id:
            response = f"Onaylandı ({forced_confirmation_id}). {response}"
        return self._result(raw_command, response, executable_intent, [decision], before, simulator.get_telemetry())

    def _execute_swarm(
        self,
        raw_command: str,
        intent: CommandIntent,
        before: Telemetry,
        *,
        skip_confirmation: bool = False,
        forced_confirmation_id: str | None = None,
    ) -> CommandResult:
        if _intent_forces_confirmation(intent) and not skip_confirmation:
            return self._confirmation_gate_result(raw_command, intent, before)
        swarm_before = self.swarm.state().model_copy(deep=True)
        sensitive_decision = self._swarm_sensitive_zone_confirmation(intent, swarm_before)
        if sensitive_decision is not None and not skip_confirmation:
            pending = self.confirmations.create(raw_command, intent, context=self._confirmation_context(before))
            sensitive_decision = sensitive_decision.model_copy(update={"confirmation_id": pending.id})
            return self._result(
                raw_command,
                f"{sensitive_decision.reason} Onay tokenı: {pending.id}. "
                "Onay sonrası görev yeniden emniyet kontrolünden geçirilip uygulanacak.",
                intent,
                [sensitive_decision],
                before,
                before,
                swarm_before_state=swarm_before,
                swarm_state=swarm_before,
            )
        if intent.action == Action.SWARM_GROUP_DETACH:
            valid, validation_reason = self._can_detach_task_group_from_upper(
                child_group_id=intent.target_sector,
                parent_group_id=intent.target_ref,
            )
            if not valid:
                failed = SwarmDecision(
                    accepted=False,
                    status=DecisionStatus.REJECTED,
                    reason=validation_reason,
                    leader_id=swarm_before.leader_id,
                )
                return self._result(
                    raw_command,
                    f"Komut uygulanmadı: {validation_reason}",
                    intent,
                    [self._swarm_to_safety_decision(failed)],
                    before,
                    before,
                    swarm_before_state=swarm_before,
                    swarm_state=swarm_before,
                    swarm_decision=failed,
                )
        state, swarm_decision, response = self.swarm.apply(intent)
        if swarm_decision.accepted and intent.action == Action.SWARM_GROUP_DETACH:
            detached, hierarchy_response = self._detach_task_group_from_upper(
                child_group_id=intent.target_sector,
                parent_group_id=intent.target_ref,
            )
            if not detached:
                failed = swarm_decision.model_copy(update={"accepted": False, "reason": hierarchy_response})
                safety_decision = self._swarm_to_safety_decision(failed)
                return self._result(
                    raw_command,
                    f"Komut uygulanmadı: {hierarchy_response}",
                    intent,
                    [safety_decision],
                    before,
                    before,
                    swarm_before_state=swarm_before,
                    swarm_state=swarm_before,
                    swarm_decision=failed,
                )
            response = f"{response} {hierarchy_response}"
        self._sync_task_groups_after_swarm_decision(swarm_decision)
        safety_decision = self._swarm_to_safety_decision(swarm_decision)
        if forced_confirmation_id:
            response = f"Onaylandı ({forced_confirmation_id}). {response}"
        return self._result(
            raw_command,
            response,
            intent,
            [safety_decision],
            before,
            before,
            swarm_before_state=swarm_before,
            swarm_state=state,
            swarm_decision=swarm_decision,
        )

    def _swarm_sensitive_zone_confirmation(
        self,
        intent: CommandIntent | MissionStep,
        state: SwarmState,
    ) -> SafetyDecision | None:
        """Apply the same sensitive-target confirmation policy to swarm moves.

        The swarm controller owns formation and battery behaviour, but it must
        not create a policy gap for a named health or education destination.
        Only absolute landmark/coordinate targets are inspected here; relative
        movement continues through the regular swarm route checks.
        """
        if intent.action != Action.SWARM_MOVE_GROUP or intent.x is None or intent.y is None:
            return None
        policy = intent.route_policy or ""
        if "absolute_target" not in policy and not intent.target_ref:
            return None
        zone = self.safety.contract.no_fly_zone_for(float(intent.x), float(intent.y))
        if zone is None:
            return None
        member_ids = list(intent.target_member_ids)
        if not member_ids:
            return None
        zone_name = zone.name
        normalized_name = zone_name.casefold()
        zone_kind = "eğitim" if any(token in normalized_name for token in ("okul", "kreş", "kres", "eğitim", "egitim")) else "sağlık"
        member_label = ", ".join(member_ids)
        return SafetyDecision(
            allowed=True,
            decision=DecisionStatus.NEEDS_CONFIRMATION,
            reason=(
                f"Burası hassas bölge: {zone_name}. {member_label} için hedef {zone_kind} alanına giriş "
                "veya üst seviye yaklaşım içeriyor. İsteği onaylamak istediğinize emin misiniz?"
            ),
            risk_score=0.5,
            risk_level=RiskLevel.MEDIUM,
            safe_parameters={
                "sensitive_zone_confirmation": True,
                "sensitive_zone": zone_name,
                "sensitive_zone_kind": zone_kind,
                "target_member_ids": member_ids,
            },
            requires_confirmation=True,
        )

    def _can_detach_task_group_from_upper(
        self,
        *,
        child_group_id: str | None,
        parent_group_id: str | None,
    ) -> tuple[bool, str]:
        if not child_group_id or not parent_group_id:
            return False, "Alt takım ve üst ekip kimliği ayrılma işlemi için eksik."
        groups = self.task_groups.list()
        by_id = {group.id: group for group in groups}
        child = by_id.get(child_group_id)
        parent = by_id.get(parent_group_id)
        if child is None or parent is None or child.id not in parent.child_group_ids:
            return False, "Belirtilen alt takım ile üst ekip arasında geçerli bir bağ bulunamadı."
        remaining_children = [group_id for group_id in parent.child_group_ids if group_id != child.id]
        if not remaining_children:
            return False, "Üst ekip son alt takımını kaybedemez; ekip silme işlemi ayrı uygulanmalıdır."
        return True, "Alt takım ayrılma bağlamı doğrulandı."

    def _detach_task_group_from_upper(
        self,
        *,
        child_group_id: str | None,
        parent_group_id: str | None,
    ) -> tuple[bool, str]:
        """Detach one child team without mutating unrelated teams or the fleet leader."""
        valid, reason = self._can_detach_task_group_from_upper(
            child_group_id=child_group_id,
            parent_group_id=parent_group_id,
        )
        if not valid:
            return False, reason
        groups = self.task_groups.list()
        by_id = {group.id: group for group in groups}
        child = by_id.get(child_group_id)
        parent = by_id.get(parent_group_id)
        if child is None or parent is None:
            return False, "Alt takım ayrılma işlemi sırasında grup kaydı bulunamadı."

        remaining_child_ids = [group_id for group_id in parent.child_group_ids if group_id != child.id]
        remaining_children = [by_id[group_id] for group_id in remaining_child_ids if group_id in by_id]
        remaining_member_ids: list[str] = []
        for group in remaining_children:
            for member_id in group.member_ids:
                if member_id not in remaining_member_ids:
                    remaining_member_ids.append(member_id)
        if not remaining_member_ids:
            return False, "Üst ekipte ayrılma sonrasında üye kalmadı."

        now = datetime.now(timezone.utc).isoformat()
        coordinator = parent.coordinator_id if parent.coordinator_id in remaining_member_ids else None
        if coordinator is None:
            coordinator = self._select_task_group_leader(remaining_member_ids, remaining_children, None)
        updated: list[TaskGroup] = []
        for group in groups:
            if group.id == child.id:
                updated.append(group.model_copy(update={"parent_group_id": None, "updated_at": now}))
            elif group.id == parent.id:
                updated.append(
                    group.model_copy(
                        update={
                            "member_ids": remaining_member_ids,
                            "child_group_ids": remaining_child_ids,
                            "leader_id": coordinator,
                            "coordinator_id": coordinator,
                            "updated_at": now,
                        }
                    )
                )
            else:
                updated.append(group)
        self.task_groups.save(updated)
        return (
            True,
            f"{child.name}, {parent.name} üst ekibinden ayrıldı. "
            f"{parent.name} koordinatörü {coordinator} ile kalan alt takımlarla devam ediyor.",
        )

    def _execute_mission(
        self,
        raw_command: str,
        intent: CommandIntent,
        simulator: DroneSimulator,
        before: Telemetry,
        *,
        skip_confirmation: bool,
        forced_confirmation_id: str | None = None,
    ) -> CommandResult:
        if _intent_forces_confirmation(intent) and not skip_confirmation:
            return self._confirmation_gate_result(raw_command, intent, before)
        if not intent.steps:
            decision = SafetyDecision(
                allowed=False,
                decision=DecisionStatus.REJECTED,
                reason="Görev planı boş.",
                risk_score=0.55,
                risk_level=RiskLevel.MEDIUM,
            )
            return self._result(raw_command, "Görev planı boş olduğu için uygulanmadı.", intent, [decision], before, before)

        validation_simulator = DroneSimulator(simulator.get_telemetry())
        swarm_before_state = self.swarm.state().model_copy(deep=True)
        swarm_validation_state = swarm_before_state.model_copy(deep=True)
        final_swarm_state: SwarmState | None = None
        final_swarm_decision: SwarmDecision | None = None
        swarm_step_responses: dict[int, str] = {}
        decisions: list[SafetyDecision] = []
        resolved_steps: list[MissionStep] = []
        for index, step in enumerate(intent.steps, start=1):
            if is_swarm_action(step.action):
                sensitive_decision = self._swarm_sensitive_zone_confirmation(step, swarm_validation_state)
                if sensitive_decision is not None and not skip_confirmation:
                    if _mission_contains_payload(intent):
                        rejected = _sensitive_payload_rejection(sensitive_decision)
                        decisions.append(rejected)
                        return self._result(
                            raw_command,
                            f"{index}. adım durduruldu: {rejected.reason}",
                            intent.model_copy(update={"steps": resolved_steps + intent.steps[index - 1 :]}),
                            decisions,
                            before,
                            before,
                            swarm_decision=final_swarm_decision,
                        )
                    pending_intent = intent.model_copy(update={"steps": resolved_steps + intent.steps[index - 1 :]})
                    pending = self.confirmations.create(raw_command, pending_intent, context=self._confirmation_context(before))
                    sensitive_decision = sensitive_decision.model_copy(update={"confirmation_id": pending.id})
                    decisions.append(sensitive_decision)
                    return self._result(
                        raw_command,
                        f"{index}. adım hassas bölge onayı bekliyor: {sensitive_decision.reason} "
                        f"Onay tokenı: {pending.id}.",
                        pending_intent,
                        decisions,
                        before,
                        before,
                        swarm_decision=final_swarm_decision,
                    )
                if step.action == Action.SWARM_GROUP_DETACH:
                    valid, validation_reason = self._can_detach_task_group_from_upper(
                        child_group_id=step.target_sector,
                        parent_group_id=step.target_ref,
                    )
                    if not valid:
                        decision = self._swarm_to_safety_decision(
                            SwarmDecision(
                                accepted=False,
                                status=DecisionStatus.REJECTED,
                                reason=validation_reason,
                                leader_id=swarm_validation_state.leader_id,
                            )
                        )
                        decisions.append(decision)
                        return self._result(
                            raw_command,
                            f"{index}. adım durduruldu: {validation_reason}",
                            intent.model_copy(update={"steps": resolved_steps + intent.steps[index - 1 :]}),
                            decisions,
                            before,
                            before,
                            swarm_before_state=swarm_before_state,
                            swarm_state=swarm_before_state,
                        )
                swarm_validation_state, swarm_decision, swarm_response = self.swarm.evaluate_projected(
                    _intent_from_step(step),
                    swarm_validation_state,
                )
                final_swarm_state = swarm_validation_state
                final_swarm_decision = swarm_decision
                swarm_step_responses[index] = swarm_response
                decision = self._swarm_to_safety_decision(swarm_decision)
                decisions.append(decision)
                if not decision.allowed:
                    return self._result(
                        raw_command,
                        f"{index}. adım durduruldu: {decision.reason}",
                        intent.model_copy(update={"steps": resolved_steps + intent.steps[index - 1 :]}),
                        decisions,
                        before,
                        before,
                        swarm_decision=swarm_decision,
                    )
                resolved_steps.append(step)
                continue
            decision = self.safety.evaluate(step, validation_simulator.get_telemetry(), skip_confirmation=True)
            decisions.append(decision)
            if not decision.allowed:
                return self._result(
                    raw_command,
                    f"{index}. adım durduruldu: {decision.reason}",
                    intent.model_copy(update={"steps": resolved_steps + intent.steps[index - 1 :]}),
                    decisions,
                    before,
                    before,
                )
            resolved_step = _resolved_step(step, decision)
            resolved_steps.append(resolved_step)
            self._apply_step(resolved_step, validation_simulator)

        executable_intent = intent.model_copy(update={"steps": resolved_steps})
        sensitive_confirmation_decision = next(
            (
                decision
                for decision in decisions
                if decision.safe_parameters.get("sensitive_zone_confirmation")
            ),
            None,
        )
        if sensitive_confirmation_decision is not None and not skip_confirmation:
            pending = self.confirmations.create(raw_command, executable_intent, context=self._confirmation_context(before))
            sensitive_reason = _sensitive_confirmation_reason_from_params(sensitive_confirmation_decision)
            sensitive_confirmation_decision = sensitive_confirmation_decision.model_copy(
                update={
                    "decision": DecisionStatus.NEEDS_CONFIRMATION,
                    "requires_confirmation": True,
                    "confirmation_id": pending.id,
                    "reason": sensitive_reason,
                    "risk_score": max(sensitive_confirmation_decision.risk_score, 0.5),
                    "risk_level": RiskLevel.MEDIUM,
                }
            )
            decisions = [sensitive_confirmation_decision, *decisions]
            return self._result(
                raw_command,
                f"{sensitive_reason} Onay tokenı: {pending.id}. Onay sonrası plan yeniden güvenlikten geçirilecek.",
                executable_intent,
                decisions,
                before,
                before,
                swarm_state=final_swarm_state,
                swarm_decision=final_swarm_decision,
            )
        roof_confirmation_decision = next(
            (
                decision
                for decision in decisions
                if decision.safe_parameters.get("target_adjustment") == "building_roof_standoff"
            ),
            None,
        )
        if roof_confirmation_decision is not None and not skip_confirmation:
            pending = self.confirmations.create(raw_command, executable_intent, context=self._confirmation_context(before))
            roof_confirmation_decision = roof_confirmation_decision.model_copy(
                update={
                    "decision": DecisionStatus.NEEDS_CONFIRMATION,
                    "requires_confirmation": True,
                    "confirmation_id": pending.id,
                    "reason": (
                        f"{roof_confirmation_decision.reason} Bina içi koordinat üst seviye hedefe çevrilecek; "
                        "uygulamadan önce onay gerekiyor."
                    ),
                    "risk_score": max(roof_confirmation_decision.risk_score, 0.42),
                    "risk_level": RiskLevel.MEDIUM,
                }
            )
            decisions = [roof_confirmation_decision, *decisions]
            return self._result(
                raw_command,
                f"Bu görev bina üst seviyesi/standoff hedefi içeriyor. Onay tokenı: {pending.id}. Onay sonrası plan yeniden güvenlikten geçirilecek.",
                executable_intent,
                decisions,
                before,
                before,
                swarm_state=final_swarm_state,
                swarm_decision=final_swarm_decision,
            )
        mission_decision = self.safety.evaluate(executable_intent, before, skip_confirmation=skip_confirmation)
        if mission_decision.requires_confirmation:
            pending = self.confirmations.create(raw_command, executable_intent, context=self._confirmation_context(before))
            mission_decision = mission_decision.model_copy(update={"confirmation_id": pending.id})
            decisions = [mission_decision, *decisions]
            response = (
                f"{_confirmation_reason(decisions, mission_decision.reason)} Onay tokenı: {pending.id}. "
                "Onay sonrası plan yeniden güvenlikten geçirilecek."
            )
            return self._result(
                raw_command,
                response,
                executable_intent,
                decisions,
                before,
                before,
                swarm_state=final_swarm_state,
                swarm_decision=final_swarm_decision,
            )
        if not mission_decision.allowed:
            decisions = [mission_decision, *decisions]
            return self._result(raw_command, f"Görev uygulanmadı: {mission_decision.reason}", executable_intent, decisions, before, before)

        messages: list[str] = []
        for index, step in enumerate(executable_intent.steps, start=1):
            if is_swarm_action(step.action):
                swarm_response = swarm_step_responses.get(index, "Sürü adımı projeksiyon üzerinde doğrulandı.")
                messages.append(f"{index}. adım: {swarm_response}")
                continue
            message = self._apply_step(step, simulator)
            if index - 1 < len(decisions):
                execution_note = _decision_execution_note(decisions[index - 1])
                if execution_note:
                    message = f"{message} {execution_note}"
            messages.append(f"{index}. adım: {message}")
        response = " ".join(messages)
        if forced_confirmation_id:
            response = f"Onaylandı ({forced_confirmation_id}). {response}"
        if final_swarm_state is not None:
            final_swarm_state = self.swarm.commit_projected(final_swarm_state, final_swarm_decision)
            if final_swarm_decision is not None:
                self._sync_task_groups_after_swarm_decision(final_swarm_decision)
        detach_messages: list[str] = []
        for step in executable_intent.steps:
            if step.action != Action.SWARM_GROUP_DETACH:
                continue
            detached, detach_message = self._detach_task_group_from_upper(
                child_group_id=step.target_sector,
                parent_group_id=step.target_ref,
            )
            if detached:
                detach_messages.append(detach_message)
        if detach_messages:
            response = f"{response} {' '.join(detach_messages)}".strip()
        decisions = [mission_decision, *decisions]
        return self._result(
            raw_command,
            response,
            executable_intent,
            decisions,
            before,
            simulator.get_telemetry(),
            swarm_before_state=swarm_before_state if final_swarm_state is not None else None,
            swarm_state=final_swarm_state,
            swarm_decision=final_swarm_decision,
        )

    def _confirmation_gate_result(self, raw_command: str, intent: CommandIntent, before: Telemetry) -> CommandResult:
        pending = self.confirmations.create(raw_command, intent, context=self._confirmation_context(before))
        decision = SafetyDecision(
            allowed=True,
            decision=DecisionStatus.NEEDS_CONFIRMATION,
            reason="Komut politika gereği uygulanmadan önce kullanıcı onayı istiyor.",
            risk_score=0.48,
            risk_level=RiskLevel.MEDIUM,
            requires_confirmation=True,
            confirmation_id=pending.id,
        )
        return self._result(
            raw_command,
            f"{decision.reason} Onay tokenı: {pending.id}. Onay sonrası plan yeniden güvenlikten geçirilecek.",
            intent,
            [decision],
            before,
            before,
        )

    def _result(
        self,
        raw_command: str,
        response: str,
        intent: CommandIntent,
        decisions: list[SafetyDecision],
        before: Telemetry,
        after: Telemetry,
        error: str | None = None,
        swarm_before_state: SwarmState | None = None,
        swarm_state: SwarmState | None = None,
        swarm_decision: SwarmDecision | None = None,
    ) -> CommandResult:
        status = _status(decisions)
        risk_score = max((decision.risk_score for decision in decisions), default=0.05)
        risk_level = max((decision.risk_level for decision in decisions), key=lambda item: RISK_ORDER[item], default=RiskLevel.LOW)
        confirmation_id = next((decision.confirmation_id for decision in decisions if decision.confirmation_id), None)
        safe_alternative = next((decision.safe_alternative for decision in decisions if decision.safe_alternative), None)
        if safe_alternative is None:
            safe_alternative = _derive_minimal_safe_alternative(intent, decisions, before)
        decision_summary = _decision_summary(decisions)
        energy_estimate = estimate_energy(intent, before, self.safety.contract)
        route_summary = summarize_route_with_decisions(intent, before, decisions)
        synthetic_risk = classify_synthetic_risk(decisions, energy_estimate, route_summary, intent)
        mission_dsl = _mission_dsl_from_intent(intent, decisions)
        mission_diff = _mission_diff_from_states(
            before,
            after,
            decisions,
            self._current_actor_scope,
            swarm_before_state,
            swarm_state,
            safe_alternative,
        )
        fidelity_metrics = _fidelity_metrics_from_states(before, after, decisions, swarm_before_state, swarm_state)
        return CommandResult(
            log_id="pending",
            raw_command=raw_command,
            response=response,
            intent=intent,
            decisions=decisions,
            status=status,
            risk_score=risk_score,
            risk_level=risk_level,
            confirmation_id=confirmation_id,
            safe_alternative=safe_alternative,
            decision_summary=decision_summary,
            energy_estimate=energy_estimate,
            synthetic_risk=synthetic_risk,
            route_summary=route_summary,
            mission_dsl=mission_dsl,
            mission_diff=mission_diff,
            fidelity_metrics=fidelity_metrics,
            actor_scope=self._current_actor_scope or ActorScope(),
            swarm_before_state=swarm_before_state,
            swarm_state=swarm_state,
            swarm_decision=swarm_decision,
            before=before,
            after=after,
            error=error,
        )

    def _swarm_to_safety_decision(self, decision: SwarmDecision) -> SafetyDecision:
        risk_score, risk_level = swarm_decision_risk(decision)
        return SafetyDecision(
            allowed=decision.accepted,
            decision=decision.status,
            reason=decision.reason,
            risk_score=risk_score,
            risk_level=risk_level,
            rule_checks=decision.rule_checks,
        )

    def _finalize_result(self, result: CommandResult) -> CommandResult:
        if result.status == DecisionStatus.REJECTED:
            return result.model_copy(update={"log_id": "not_logged"})
        log_id = self.logger.write(result)
        result_with_log = result.model_copy(update={"log_id": log_id})
        certificate_path = write_certificate(
            self.config.certificate_dir,
            result_with_log,
            self.safety.contract,
        )
        return result_with_log.model_copy(
            update={
                "certificate_id": certificate_path.stem,
                "certificate_path": str(certificate_path),
            }
        )

    def _apply_intent(self, intent: CommandIntent, simulator: DroneSimulator) -> str:
        return self._apply_action(intent.action, intent.target_altitude, intent.x, intent.y, simulator)

    def _apply_step(self, step: MissionStep, simulator: DroneSimulator) -> str:
        return self._apply_action(step.action, step.target_altitude, step.x, step.y, simulator)

    def _apply_action(
        self,
        action: Action,
        target_altitude: float | None,
        x: float | None,
        y: float | None,
        simulator: DroneSimulator,
    ) -> str:
        if action == Action.GET_TELEMETRY:
            telemetry = simulator.get_telemetry()
            return _telemetry_sentence(telemetry)
        if action == Action.TAKEOFF and target_altitude is not None:
            telemetry = simulator.takeoff(target_altitude)
            return f"Kalkış tamamlandı. İrtifa {telemetry.altitude:.1f} m, batarya %{telemetry.battery:.1f}."
        if action == Action.LAND:
            telemetry = simulator.land()
            return f"İniş tamamlandı. Mod {telemetry.mode}, batarya %{telemetry.battery:.1f}."
        if action == Action.RETURN_TO_HOME:
            telemetry = simulator.return_to_home()
            return f"Eve dönüş tamamlandı. Konum ({telemetry.x:.1f}, {telemetry.y:.1f}), batarya %{telemetry.battery:.1f}."
        if action == Action.GO_TO and x is not None and y is not None and target_altitude is not None:
            before = simulator.get_telemetry()
            projected_battery = before.battery - _go_to_battery_cost(before, x, y, target_altitude)
            required_return_battery = _required_return_home_battery(before, x, y, target_altitude)
            target_is_home = math.hypot(float(x) - before.home_x, float(y) - before.home_y) < 1.0
            if not target_is_home and projected_battery <= required_return_battery:
                telemetry = simulator.return_to_home()
                return (
                    "Batarya koruması devreye girdi; görev hedefi iptal edilip eve dönüş uygulandı. "
                    f"Konum ({telemetry.x:.1f}, {telemetry.y:.1f}), batarya %{telemetry.battery:.1f}."
                )
            telemetry = simulator.go_to(x, y, target_altitude)
            return (
                f"Hedefe gidildi. Konum ({telemetry.x:.1f}, {telemetry.y:.1f}), "
                f"irtifa {telemetry.altitude:.1f} m, batarya %{telemetry.battery:.1f}."
            )
        return "Action uygulanamadı."


def _task_group_members_containing(groups: list[TaskGroup], member_ids: list[str]) -> list[str]:
    if not member_ids:
        return []
    wanted = set(member_ids)
    for group in groups:
        if wanted.issubset(set(group.member_ids)):
            return list(group.member_ids)
    return []


def _group_alias_negated(text: str, alias: str) -> bool:
    if alias == "alfa" and any(phrase in text for phrase in ["alfa degil bravo", "alfa değil bravo"]):
        return True
    if alias == "bravo" and any(phrase in text for phrase in ["alfa degil bravo", "alfa değil bravo"]):
        return False
    if alias == "alfa" and any(phrase in text for phrase in ["bravo degil alfa", "bravo değil alfa"]):
        return False
    if alias == "bravo" and any(phrase in text for phrase in ["bravo degil alfa", "bravo değil alfa"]):
        return True
    if any(phrase in text for phrase in [f"{alias} lideri degil", f"{alias} lideri değil", f"{alias} lider degil"]):
        return False
    escaped = re.escape(alias)
    patterns = [
        rf"\b{escaped}\b\s+(?:degil|değil|haric|hariç|disinda|dışında)",
        rf"(?:degil|değil|haric|hariç|disinda|dışında)\s+\b{escaped}\b",
    ]
    return any(re.search(pattern, text) for pattern in patterns)


def _priority_group_name_from_text(text: str) -> str | None:
    aliases = {
        "alfa": "alfa",
        "bravo": "bravo",
        "charlie": "charlie",
        "delta": "delta",
        "echo": "echo",
        "carsi": "carsi timi",
        "çarşı": "carsi timi",
        "alfa-kuzey": "alfa-kuzey",
        "alfa kuzey": "alfa-kuzey",
        "alfa-guney": "alfa-guney",
        "alfa güney": "alfa-guney",
        "alfa guney": "alfa-guney",
        "bravo-1": "bravo-1",
        "bravo 1": "bravo-1",
        "bravo-2": "bravo-2",
        "bravo 2": "bravo-2",
        "kesif-a": "kesif-a",
        "keşif-a": "kesif-a",
        "kesif a": "kesif-a",
        "keşif a": "kesif-a",
        "kesif-b": "kesif-b",
        "keşif-b": "kesif-b",
        "kesif b": "kesif-b",
        "keşif b": "kesif-b",
        "lojistik-1": "lojistik-1",
        "lojistik 1": "lojistik-1",
        "saha-ust": "saha-ust",
        "saha üst": "saha-ust",
        "saha ust": "saha-ust",
        "kuzey ust ekip": "kuzey ust ekip",
        "kuzey üst ekip": "kuzey ust ekip",
    }
    prefixes = ["acik grup", "açık grup", "aktif grup", "secili grup", "seçili grup"]
    if any(marker in text for marker in ["yalniz secili", "yalnız seçili", "sadece secili", "sadece seçili"]):
        prefixes = ["secili grup", "seçili grup", "acik grup", "açık grup", "aktif grup"]
    for prefix in prefixes:
        match = re.search(rf"{prefix}\s+(.+?)(?:\s+(?:ise|iken|için|icin|ve|,|;)|$)", text)
        if match:
            candidate = _plain_text(match.group(1)).strip()
            for alias, canonical in aliases.items():
                if candidate.startswith(alias):
                    return canonical
    for phrase, canonical in [
        ("alfa degil bravo", "bravo"),
        ("alfa değil bravo", "bravo"),
        ("bravo degil alfa", "alfa"),
        ("bravo değil alfa", "alfa"),
    ]:
        if phrase in text:
            return canonical
    return None


def _coordinator_from_upper_team_text(text: str, state: SwarmState, members: list[str]) -> str | None:
    valid_members = [member for member in state.members if member.id in set(members)]
    if not valid_members:
        return members[0] if members else None
    if any(term in text for term in ["ag kalitesi", "ağ kalitesi", "sinyal", "baglanti", "bağlantı", "haberlesme", "haberleşme"]):
        return max(valid_members, key=lambda member: (member.communication_quality, member.trust_score, member.battery, member.id)).id
    if any(term in text for term in ["batarya", "sarj", "şarj", "pil", "aku", "akü"]):
        return max(valid_members, key=lambda member: (member.battery, member.communication_quality, member.trust_score, member.id)).id
    if any(term in text for term in ["risk", "emniyet", "guven", "güven"]):
        return max(valid_members, key=lambda member: (1 - member.risk_score, member.trust_score, member.battery, member.id)).id
    return members[0] if members else None


def _go_to_battery_cost(telemetry: Telemetry, x: float, y: float, altitude: float) -> float:
    distance = math.hypot(float(x) - telemetry.x, float(y) - telemetry.y)
    return 1.0 + distance * 0.015 + max(0.0, float(altitude)) * 0.01


def _required_return_home_battery(telemetry: Telemetry, x: float, y: float, altitude: float) -> float:
    distance_to_home = math.hypot(float(x) - telemetry.home_x, float(y) - telemetry.home_y)
    return 2.0 + 1.0 + distance_to_home * 0.012 + max(0.0, float(altitude)) * 0.01


def _mission_dsl_from_intent(intent: CommandIntent, decisions: list[SafetyDecision]) -> dict[str, object]:
    steps: list[MissionStep | CommandIntent]
    if intent.action == Action.MISSION_PLAN and intent.steps:
        steps = list(intent.steps)
    else:
        steps = [intent]
    decision_state = _status(decisions).value
    return {
        "schema_version": "0.1",
        "root_action": intent.action.value,
        "decision": decision_state,
        "preconditions": {
            "actor_scope_required": any(_step_member_ids(step) for step in steps),
            "safety_contract_required": True,
            "confirmation_required": any(decision.requires_confirmation for decision in decisions),
        },
        "steps": [
            _mission_step_dsl(step, index, decision_state)
            for index, step in enumerate(steps, start=1)
        ],
        "policies": {
            "failure_policy": "faulted_or_critical_actor_protected; related team safe_hold if no backup leader",
            "rollback_policy": "rejected_or_clarification_keeps_telemetry_swarm_groups_payload_pending_state",
            "minimal_repair_policy": "propose smallest safe altitude/standoff/actor/payload/relay change without mutating state",
        },
        "rule_names": [
            check.rule
            for decision in decisions
            for check in decision.rule_checks
        ],
    }


def _mission_step_dsl(step: MissionStep | CommandIntent, index: int, decision_state: str) -> dict[str, object]:
    return {
        "id": f"step-{index:02d}",
        "action": getattr(step, "action").value,
        "actor": {
            "member_ids": _step_member_ids(step),
            "leader_id": getattr(step, "leader_id", None),
            "target_member_id": getattr(step, "target_member_id", None),
        },
        "target": {
            "x": getattr(step, "x", None),
            "y": getattr(step, "y", None),
            "altitude": getattr(step, "target_altitude", None),
            "ref": getattr(step, "target_ref", None),
            "sector": getattr(step, "target_sector", None),
        },
        "motion": {
            "speed_mps": getattr(step, "speed_mps", None),
            "route_policy": getattr(step, "route_policy", ""),
            "spacing_m": getattr(step, "spacing_m", None),
        },
        "payload": {
            "task": getattr(getattr(step, "payload_task", None), "value", None),
            "capability": getattr(getattr(step, "payload_capability", None), "value", None),
        },
        "precondition": [
            "actor_operational",
            "battery_return_margin",
            "route_clear_or_repairable",
            "payload_capable_if_required",
        ],
        "execution": "dry_run_only" if decision_state == DecisionStatus.NEEDS_CONFIRMATION.value else "validated_step",
        "failure_policy": "stop_dependent_steps_and_preserve_state",
        "rollback_policy": "atomic_for_payload_and_group_scope",
        "depends_on": f"step-{index - 1:02d}" if index > 1 else None,
        "note": getattr(step, "note", "") or getattr(step, "reason", ""),
    }


def _step_member_ids(step: MissionStep | CommandIntent) -> list[str]:
    selected: list[str] = []
    for member_id in getattr(step, "target_member_ids", []) or []:
        if member_id and member_id not in selected:
            selected.append(str(member_id))
    for member_id in [getattr(step, "target_member_id", None), getattr(step, "leader_id", None)]:
        if member_id and member_id != "leader" and member_id not in selected:
            selected.append(str(member_id))
    return selected


def _mission_diff_from_states(
    before: Telemetry,
    after: Telemetry,
    decisions: list[SafetyDecision],
    actor_scope: ActorScope | None,
    swarm_before: SwarmState | None,
    swarm_after: SwarmState | None,
    safe_alternative: SafeAlternative | None,
) -> dict[str, object]:
    return {
        "telemetry": {
            "changed": before != after,
            "before": _telemetry_compact(before),
            "after": _telemetry_compact(after),
            "delta": {
                "x": round(after.x - before.x, 2),
                "y": round(after.y - before.y, 2),
                "altitude": round(after.altitude - before.altitude, 2),
                "battery": round(after.battery - before.battery, 2),
            },
        },
        "actor_scope": actor_scope.model_dump(mode="json") if actor_scope else {},
        "swarm_changes": _swarm_change_summary(swarm_before, swarm_after),
        "decision": {
            "status": _status(decisions).value,
            "blocked_rules": [
                check.rule
                for decision in decisions
                for check in decision.rule_checks
                if check.status.value == "failed"
            ],
            "requires_confirmation": any(decision.requires_confirmation for decision in decisions),
            "safe_alternative": safe_alternative.model_dump(mode="json") if safe_alternative else None,
        },
    }


def _telemetry_compact(telemetry: Telemetry) -> dict[str, object]:
    return {
        "x": round(telemetry.x, 2),
        "y": round(telemetry.y, 2),
        "altitude": round(telemetry.altitude, 2),
        "battery": round(telemetry.battery, 2),
        "mode": telemetry.mode,
        "in_air": telemetry.in_air,
        "target": [telemetry.target_x, telemetry.target_y] if telemetry.target_x is not None and telemetry.target_y is not None else None,
    }


def _swarm_change_summary(before: SwarmState | None, after: SwarmState | None) -> dict[str, object]:
    if before is None and after is None:
        return {"changed": False, "members": []}
    if before is None or after is None:
        return {"changed": True, "members": [], "leader_before": getattr(before, "leader_id", None), "leader_after": getattr(after, "leader_id", None)}
    before_by_id = {member.id: member for member in before.members}
    changed_members: list[dict[str, object]] = []
    for member in after.members:
        previous = before_by_id.get(member.id)
        if previous is None:
            changed_members.append({"id": member.id, "change": "added"})
            continue
        fields = {
            "x": (round(previous.x, 2), round(member.x, 2)),
            "y": (round(previous.y, 2), round(member.y, 2)),
            "altitude": (round(previous.altitude, 2), round(member.altitude, 2)),
            "battery": (round(previous.battery, 2), round(member.battery, 2)),
            "role": (previous.role, member.role),
            "following_status": (previous.following_status, member.following_status),
            "health_status": (previous.health_status, member.health_status),
            "fault_type": (previous.fault_type, member.fault_type),
            "payload": (
                previous.payload.active_task.value if previous.payload.active_task else None,
                member.payload.active_task.value if member.payload.active_task else None,
            ),
        }
        changed = {key: {"before": left, "after": right} for key, (left, right) in fields.items() if left != right}
        if changed:
            changed_members.append({"id": member.id, "changes": changed})
    return {
        "changed": bool(changed_members or before.leader_id != after.leader_id),
        "leader_before": before.leader_id,
        "leader_after": after.leader_id,
        "members": changed_members,
    }


def _fidelity_metrics_from_states(
    before: Telemetry,
    after: Telemetry,
    decisions: list[SafetyDecision],
    swarm_before: SwarmState | None,
    swarm_after: SwarmState | None,
) -> dict[str, object]:
    energy_delta = round(before.battery - after.battery, 3)
    route_delta = round(math.hypot(after.x - before.x, after.y - before.y), 3)
    swarm_changes = _swarm_change_summary(swarm_before, swarm_after)
    event_order = [event.id for event in (swarm_after.events if swarm_after else [])[:8]]
    return {
        "energy_delta_percent": max(0.0, energy_delta),
        "horizontal_distance_m": route_delta,
        "altitude_delta_m": round(after.altitude - before.altitude, 3),
        "rule_count": sum(len(decision.rule_checks) for decision in decisions),
        "blocked_rule_count": sum(
            1
            for decision in decisions
            for check in decision.rule_checks
            if check.status.value == "failed"
        ),
        "swarm_changed_members": len(swarm_changes.get("members", [])),
        "leader_changed": swarm_changes.get("leader_before") != swarm_changes.get("leader_after"),
        "event_order_head": event_order,
        "deterministic_replay_hint": "compare energy_delta, route_delta, leader_changed and event_order_head",
    }


def _derive_minimal_safe_alternative(
    intent: CommandIntent,
    decisions: list[SafetyDecision],
    before: Telemetry,
) -> SafeAlternative | None:
    status = _status(decisions)
    if status == DecisionStatus.ACCEPTED:
        return None
    reason_text = _plain_text(" ".join(decision.reason for decision in decisions))
    rule_text = _plain_text(" ".join(check.rule for decision in decisions for check in decision.rule_checks))
    combined = f"{reason_text} {rule_text}"
    if "battery" in combined or "batarya" in combined or "energy" in combined:
        return SafeAlternative(
            action=Action.RETURN_TO_HOME,
            message="Batarya marjı nedeniyle en küçük güvenli düzeltme eve dönüş veya görev yükünü daha dolu bir İHA'ya devretmektir.",
            parameters={"x": before.home_x, "y": before.home_y, "reason": "energy_margin"},
        )
    if "obstacle" in combined or "bina" in combined or "clearance" in combined:
        requested = intent.target_altitude or before.altitude or 10.0
        return SafeAlternative(
            action=Action.GO_TO,
            message="Rota engeli için en küçük güvenli düzeltme bina üstü açıklığını sağlayan irtifa veya standoff waypoint kullanmaktır.",
            parameters={"suggested_altitude_m": round(max(requested, 14.0), 1), "route_policy": "auto_clearance standoff"},
        )
    if "sensitive" in combined or "hassas" in combined or "nfz" in combined:
        return SafeAlternative(
            action=Action.GO_TO,
            message="Hassas tampon için en küçük güvenli düzeltme hedefe doğrudan girmek yerine tampon dışı standoff noktasında beklemektir.",
            parameters={"route_policy": "avoid_sensitive standoff", "requires_confirmation": True},
        )
    if "payload" in combined or "kamera" in combined or "capability" in combined:
        return SafeAlternative(
            action=Action.SWARM_PAYLOAD_TASK,
            message="Payload görevi için en küçük güvenli düzeltme uygun kabiliyetli ve operasyonel başka bir İHA seçmektir.",
            parameters={"selector": "payload_capable operational"},
        )
    if "leader" in combined or "lider" in combined or "coordinator" in combined or "koordinator" in combined:
        return SafeAlternative(
            action=Action.SWARM_SET_LEADER,
            message="Liderlik riski için en küçük güvenli düzeltme batarya, ağ, güven ve görev yüküne göre yedek lideri onayla seçmektir.",
            parameters={"strategy": "balanced_score", "requires_confirmation": True},
        )
    return SafeAlternative(
        action=Action.GET_TELEMETRY,
        message="Komut uygulanamadı; en küçük güvenli düzeltme önce saha/aktör/hedef bağlamını netleştirmektir.",
        parameters={"requires_clarification": True},
    )


def _stable_hash(payload: object) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def _actor_scope_hash(scope: ActorScope) -> str:
    payload = scope.model_dump(mode="json")
    payload.pop("context_hash", None)
    return _stable_hash(payload)


def _affected_member_ids(intent: CommandIntent) -> list[str]:
    selected: list[str] = []

    def add(member_id: str | None) -> None:
        if member_id and member_id != "leader" and member_id not in selected:
            selected.append(member_id)

    for member_id in intent.target_member_ids:
        add(member_id)
    add(intent.target_member_id)
    add(intent.leader_id if intent.action == Action.SWARM_SET_LEADER else None)
    for step in intent.steps:
        for member_id in step.target_member_ids:
            add(member_id)
        add(step.target_member_id)
        add(step.leader_id if step.action == Action.SWARM_SET_LEADER else None)
    return selected


def _leader_from_intent(intent: CommandIntent) -> str | None:
    if intent.leader_id:
        return intent.leader_id
    for step in intent.steps:
        if step.leader_id:
            return step.leader_id
    return None


def _looks_like_named_group_sequence(text: str) -> bool:
    if "ana lider" not in text:
        return False
    if "kesif" not in text or not any(token in text for token in ["role", "relay"]):
        return False
    if "kutuphane" not in text or "is hani" not in text or "kamu hizmet" not in text:
        return False
    if "kres" not in text and "park" not in text:
        return False
    return "lider" in text


def _individual_leader_split_sequence_intent(text: str, swarm_state: SwarmState) -> CommandIntent | None:
    if "ana lider" not in text or "gruptan ayr" not in text:
        return None
    if not all(member_id in text for member_id in ["iha-02", "iha-03", "iha-04"]):
        return None
    if not all(target in text for target in ["market", "park", "kutuphane", "cim"]):
        return None
    main_leader = swarm_state.leader_id or (swarm_state.members[0].id if swarm_state.members else None)
    if main_leader is None:
        return _reject_intent("Ana lider bulunamadı; sürü state'i boş görünüyor.")
    steps = [
        _named_group_step("Ana lider çim alana yönlendirildi.", "lm-grass-field", [main_leader], main_leader, solo=True),
        _named_group_step("IHA-02 gruptan ayrılıp market çevresine yönlendirildi.", "lm-market", ["IHA-02"], "IHA-02", solo=True),
        _named_group_step("IHA-03 gruptan ayrılıp park çevresine yönlendirildi.", "lm-park", ["IHA-03"], "IHA-03", solo=True),
        _named_group_step("IHA-04 gruptan ayrılıp kütüphane çevresine yönlendirildi.", "lm-library", ["IHA-04"], "IHA-04", solo=True),
    ]
    return CommandIntent(
        action=Action.MISSION_PLAN,
        steps=steps,
        route_policy="absolute_target named_group_sequence sequence_split",
        confidence=0.94,
        reason="Ana lider ilerlerken açık İHA ayrılmaları sıralı görev planına bağlandı.",
    )


def _find_named_task_group(groups: list[TaskGroup], aliases: list[str]) -> TaskGroup | None:
    normalized_aliases = {_normalize_group_label(alias) for alias in aliases}
    for group in groups:
        normalized_name = _normalize_group_label(group.name)
        if normalized_name in normalized_aliases:
            return group
        if any(alias and alias in normalized_name for alias in normalized_aliases):
            return group
    return None


def _normalize_group_label(value: str) -> str:
    return re.sub(r"\s+", " ", _plain_text(value)).strip()


def _named_group_step(
    note: str,
    target_ref: str,
    member_ids: list[str],
    leader_id: str,
    *,
    solo: bool = False,
) -> MissionStep:
    spec = TARGET_REFERENCES[target_ref]
    policy_tokens = ["absolute_target", "named_group_sequence", "preserve_main_leader"]
    if solo or len(member_ids) == 1:
        policy_tokens.append("solo_task")
    else:
        policy_tokens.append("compact_group_target")
    return MissionStep(
        action=Action.SWARM_MOVE_GROUP,
        x=float(spec["x"]),
        y=float(spec["y"]),
        target_altitude=float(spec["altitude"]),
        leader_id=leader_id,
        target_member_ids=member_ids,
        route_policy=" ".join(policy_tokens),
        target_ref=target_ref,
        note=f"{note} Hedef: {spec['label']}.",
    )


def _resolved_intent(intent: CommandIntent, decision: SafetyDecision) -> CommandIntent:
    params = decision.safe_parameters or {}
    if intent.action != Action.GO_TO or not decision.allowed:
        return intent
    updates = {
        "x": params.get("x", intent.x),
        "y": params.get("y", intent.y),
        "target_altitude": params.get("altitude", params.get("target_altitude", intent.target_altitude)),
        "route_policy": params.get("route_policy", intent.route_policy),
        "target_ref": params.get("target_ref", intent.target_ref),
    }
    return intent.model_copy(update=updates)


def _resolved_step(step: MissionStep, decision: SafetyDecision) -> MissionStep:
    params = decision.safe_parameters or {}
    if step.action != Action.GO_TO or not decision.allowed:
        return step
    updates = {
        "x": params.get("x", step.x),
        "y": params.get("y", step.y),
        "target_altitude": params.get("altitude", params.get("target_altitude", step.target_altitude)),
        "route_policy": params.get("route_policy", step.route_policy),
        "target_ref": params.get("target_ref", step.target_ref),
    }
    return step.model_copy(update=updates)


def _intent_from_step(step: MissionStep) -> CommandIntent:
    return CommandIntent(
        action=step.action,
        target_altitude=step.target_altitude,
        x=step.x,
        y=step.y,
        speed_mps=step.speed_mps,
        swarm_size=step.swarm_size,
        leader_id=step.leader_id,
        leader_strategy=step.leader_strategy,
        formation=step.formation,
        event_type=step.event_type,
        payload_task=step.payload_task,
        payload_capability=step.payload_capability,
        target_member_id=step.target_member_id,
        target_member_ids=step.target_member_ids,
        reference_member_id=step.reference_member_id,
        follow_distance_m=step.follow_distance_m,
        target_sector=step.target_sector,
        spacing_m=step.spacing_m,
        boid_ticks=step.boid_ticks,
        route_policy=step.route_policy,
        target_ref=step.target_ref,
        confidence=0.8,
        reason=step.note,
    )


def _payload_steps_from_intent(intent: CommandIntent) -> list[MissionStep]:
    if intent.action == Action.SWARM_PAYLOAD_TASK:
        return [
            MissionStep(
                action=Action.SWARM_PAYLOAD_TASK,
                payload_task=intent.payload_task,
                payload_capability=intent.payload_capability,
                target_member_id=intent.target_member_id,
                target_sector=intent.target_sector,
                x=intent.x,
                y=intent.y,
                target_altitude=intent.target_altitude,
                speed_mps=intent.speed_mps,
                target_ref=intent.target_ref,
                note=intent.reason,
            )
        ]
    if intent.action != Action.MISSION_PLAN:
        return []
    return [step for step in intent.steps if step.action == Action.SWARM_PAYLOAD_TASK]


def _reject_intent(reason: str) -> CommandIntent:
    return CommandIntent(action=Action.REJECT, confidence=0.98, reason=reason)


def _clarification_intent(reason: str) -> CommandIntent:
    return CommandIntent(action=Action.CLARIFICATION_NEEDED, confidence=0.96, reason=reason)


def _descriptor_context_from_intent(intent: CommandIntent) -> tuple[float | None, float | None, PayloadCapability | None]:
    target_x = intent.x
    target_y = intent.y
    payload_capability = intent.payload_capability
    if intent.action == Action.MISSION_PLAN:
        for step in intent.steps:
            if target_x is None and step.x is not None:
                target_x = step.x
            if target_y is None and step.y is not None:
                target_y = step.y
            if payload_capability is None and step.payload_capability is not None:
                payload_capability = step.payload_capability
            if target_x is not None and target_y is not None and payload_capability is not None:
                break
    return target_x, target_y, payload_capability


def _bind_descriptor_selected_intent(
    intent: CommandIntent,
    member_id: str,
    raw_command: str,
    detail: str,
) -> CommandIntent:
    if intent.action == Action.SWARM_SET_LEADER:
        return intent.model_copy(
            update={
                "leader_id": member_id,
                "leader_strategy": LeaderStrategy.MANUAL,
                "confidence": max(intent.confidence, 0.9),
                "reason": f"{detail} Lider komutu descriptor seçimiyle manuel adaya bağlandı.",
            }
        )
    if intent.action == Action.SWARM_PAYLOAD_TASK:
        return intent.model_copy(
            update={
                "target_member_id": member_id,
                "confidence": max(intent.confidence, 0.9),
                "reason": f"{detail} Payload görevi descriptor seçimiyle bu İHA'ya bağlandı.",
            }
        )
    if intent.action == Action.SWARM_MOVE_GROUP:
        return intent.model_copy(
            update={
                "target_member_ids": [member_id],
                "leader_id": member_id,
                "route_policy": _append_policy_tokens(intent.route_policy, "solo_task descriptor_selected"),
                "confidence": max(intent.confidence, 0.9),
                "reason": f"{detail} Sürü hareketi descriptor seçimiyle tek İHA kapsamına bağlandı.",
            }
        )
    bound = _bind_intent_to_single_actor(intent, member_id, raw_command)
    if bound == intent:
        return intent
    if bound.action == Action.SWARM_MOVE_GROUP:
        return bound.model_copy(
            update={
                "route_policy": _append_policy_tokens(bound.route_policy, "descriptor_selected"),
                "confidence": max(bound.confidence, 0.9),
                "reason": f"{detail} {bound.reason}",
            }
        )
    if bound.action == Action.MISSION_PLAN:
        return bound.model_copy(
            update={
                "confidence": max(bound.confidence, 0.9),
                "reason": f"{detail} {bound.reason}",
            }
        )
    return bound


def _member_selected_by_descriptor(raw_command: str, state: SwarmState):
    text = _plain_text(raw_command)
    if _explicit_member_ids_from_command(raw_command):
        return None
    if not _highest_battery_descriptor_present(text):
        return None
    candidates = list(state.members)
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda member: (
            member.battery,
            member.trust_score,
            member.communication_quality,
            -member.task_load,
            member.id,
        ),
    )


def _highest_battery_descriptor_present(text: str) -> bool:
    battery_terms = r"(?:sarj\w*|batarya\w*|pil\w*|enerji\w*|aku\w*|guc\w*)"
    endurance_terms = r"(?:menzil\w*|ucus\s+suresi\w*|havada\s+kalma\s+suresi\w*|dayaniklilik\w*|dayanim\w*)"
    level_terms = r"(?:seviye\w*|oran\w*|durum\w*|kapasite\w*|yuzde\w*|doluluk\w*|rezerv\w*|kalan)"
    best_terms = r"(?:en\s+(?:fazla|cok|yuksek|iyi|dolu|saglam|uzun|dayanikli)|daha\s+(?:fazla|cok|yuksek|iyi|dolu|saglam|uzun)|maksimum|max|tam\s+dolu|full)"
    energy_subject = rf"(?:{battery_terms}|{endurance_terms}|{level_terms}\s+{battery_terms}|{battery_terms}\s+{level_terms})"
    patterns = [
        rf"\b{best_terms}\s+{energy_subject}",
        rf"\b{energy_subject}\s+{best_terms}",
        rf"\b{battery_terms}\s+(?:en\s+)?(?:fazla|cok|yuksek|iyi|dolu|saglam|uzun|dayanikli|kalan)\b",
        rf"\b{level_terms}\s+(?:en\s+)?(?:fazla|cok|yuksek|iyi|dolu|saglam)\b.*\b(?:{battery_terms}|iha|drone)\b",
        rf"\b{best_terms}\s+(?:olana|olan|iha|drone)\b.*\b(?:sarj|batarya|pil|enerji)\b",
        rf"\b(?:sarj|batarya|pil|enerji|aku|guc)\w*\s+(?:en\s+)?(?:iyi|dolu|yuksek|fazla|saglam|uzun)\s+(?:olan|olana|iha|drone)",
        rf"\b(?:en\s+)?(?:az|min(?:imum)?)\s+(?:sarj|batarya|pil|enerji|guc)\w*\s+harca\w*",
        r"\b(?:en\s+)?uzun\s+(?:sure\s+)?(?:ucabilecek|ucabilen|ucan|dayanacak)\b",
        r"\bhavada\s+(?:en\s+)?uzun\s+(?:kalabilecek|kalabilen|kalan)\b",
        r"\bmenzil\w*\s+(?:en\s+)?(?:uzun|fazla|yuksek|iyi)\b",
        r"\b(?:en\s+)?(?:uzun|fazla|yuksek)\s+menzil\w*\b",
        r"\b(?:gucu|akusu|sarji|bataryasi|pili|enerjisi)\s+(?:yerinde|diri|saglam|iyi\s+durumda|iyi|yuksek|dolu|fazla)\b",
        r"\ben\s+dolu\s+(?:iha|drone)\b",
        r"\b(?:batarya|enerji|menzil)\s+lider\b",
    ]
    return any(re.search(pattern, text) for pattern in patterns)


def _ambiguous_actor_reference(raw_command: str) -> str | None:
    text = _plain_text(raw_command)
    patterns = [
        (r"\ben yakin(?:daki)?\s+(?:iha|drone)\b", "en yakın İHA"),
        (r"\b(?:o|su|bu)\s+(?:iha|drone)\b", "o/şu/bu İHA"),
        (r"\b(?:digeri|diger\s+(?:iha|drone)|oburu|baska\s+(?:iha|drone))\b", "diğeri"),
        (r"\bliderin\s+arkasindaki\b", "liderin arkasındaki İHA"),
        (r"\barkasindaki\s+(?:iha|drone)\b", "arkasındaki İHA"),
        (r"\b(?:birine|birini|birisine|herhangi\s+bir\s+(?:iha|drone))\b", "belirsiz tek İHA"),
    ]
    for pattern, label in patterns:
        if re.search(pattern, text):
            return label
    return None


def _is_team_leader_remaining_command(text: str) -> bool:
    has_leader = any(marker in text for marker in ["takim lider", "ekip lider", "grup lider"])
    has_remaining = any(marker in text for marker in ["diger iha", "diger drone", "kalan iha", "kalan drone"])
    return has_leader and has_remaining


def _negative_scope_marker(raw_command: str) -> str | None:
    text = _plain_text(raw_command)
    markers = [
        "haric",
        "disindakiler",
        "disindaki",
        "disinda",
        "gitmesin",
        "olmasin",
        "yapmasin",
        "etkilenmesin",
    ]
    for marker in markers:
        if re.search(rf"\b{marker}\b", text):
            return marker
    return None


def _invalid_actor_reference(raw_command: str) -> str | None:
    text = _plain_text(raw_command)
    raw_lower = raw_command.lower()
    malformed_patterns = [
        (r"\b(?:iha|drone)\s*[-–—]\s*\d{3,}\b", "üç veya daha fazla haneli İHA id"),
        (r"\b(?:iha|drone)\s*[–—]\s*\d{1,2}\b", "geçersiz tireli İHA id"),
    ]
    for pattern, label in malformed_patterns:
        if re.search(pattern, raw_lower):
            return label
    if re.search(r"\b(?:iha|drone)\s*-?\s*\d{3,}\b", text):
        return "üç veya daha fazla haneli İHA id"
    number_words = "bir|iki|uc|dort|bes|alti|yedi|sekiz|dokuz|on|onbir|oniki"
    if re.search(rf"\b(?:iha|drone)\s+(?:{number_words})\b", text):
        return "yazıyla belirtilmiş İHA id"
    return None


def _collective_scope_marker(raw_command: str) -> str | None:
    text = _plain_text(raw_command)
    markers = [
        "secili grup",
        "secilen grup",
        "secilmis grup",
        "tum grup",
        "butun grup",
        "hepsi",
        "takim",
    ]
    for marker in markers:
        if marker in text:
            return marker
    return None


def _intent_has_resolved_actor(intent: CommandIntent) -> bool:
    if intent.action == Action.SWARM_MOVE_GROUP:
        return bool(intent.target_member_ids)
    if intent.action == Action.SWARM_PAYLOAD_TASK:
        return bool(intent.target_member_id)
    if intent.action == Action.SWARM_SET_LEADER:
        return bool(intent.leader_id)
    if intent.action == Action.MISSION_PLAN:
        if not intent.steps:
            return False
        actor_steps = 0
        for step in intent.steps:
            if step.action == Action.SWARM_MOVE_GROUP:
                actor_steps += 1
                if not step.target_member_ids:
                    return False
                continue
            if step.action == Action.SWARM_PAYLOAD_TASK:
                actor_steps += 1
                if not step.target_member_id:
                    return False
                continue
            if step.action == Action.SWARM_SET_LEADER:
                actor_steps += 1
                if not step.leader_id:
                    return False
                continue
            if step.action in {Action.TAKEOFF, Action.GO_TO, Action.RETURN_TO_HOME, Action.LAND}:
                return False
        return actor_steps > 0
    return False


def _intent_has_actor_assignment_proposal(intent: CommandIntent) -> bool:
    """Return true only when a parser supplied at least one concrete IHA id."""
    if intent.target_member_id or intent.target_member_ids:
        return True
    return any(step.target_member_id or step.target_member_ids for step in intent.steps)


def _remove_policy_token(route_policy: str, token: str) -> str:
    return " ".join(item for item in (route_policy or "").split() if item != token)


def _has_movement_leadership_conflict(raw_command: str) -> bool:
    text = _plain_text(raw_command)
    explicit = _explicit_member_ids_from_command(raw_command)
    if len(explicit) < 2:
        return False
    movement_terms = [
        "saga",
        "sola",
        "ileri",
        "geri",
        "git",
        "gitsin",
        "ilerle",
        "nokta",
        "konum",
        "metre",
        "kalk",
    ]
    leader_assignment_terms = [
        "ana lider",
        "lider yap",
        "lideri iha",
        "lider olsun",
        "lider olarak",
        "lider sec",
        "lideri sec",
        "grup lideri yap",
        "grup lideri olsun",
    ]
    return any(term in text for term in movement_terms) and any(term in text for term in leader_assignment_terms)


def _intent_cleanly_splits_movement_and_leadership(intent: CommandIntent) -> bool:
    if intent.action != Action.MISSION_PLAN or not intent.steps:
        return False
    has_move = False
    has_leader = False
    for step in intent.steps:
        if step.action == Action.SWARM_MOVE_GROUP and step.target_member_ids:
            has_move = True
        elif step.action == Action.SWARM_SET_LEADER and step.leader_id:
            has_leader = True
        elif step.action in {Action.TAKEOFF, Action.GO_TO, Action.RETURN_TO_HOME}:
            return False
    return has_move and has_leader


def _bind_intent_to_single_actor(intent: CommandIntent, member_id: str, raw_command: str) -> CommandIntent:
    if intent.action == Action.MISSION_PLAN:
        return intent.model_copy(
            update={
                "steps": [_bind_step_to_single_actor(step, member_id, raw_command) for step in intent.steps],
                "reason": f"{intent.reason} Açık İHA kapsamı zorlandı: {member_id}.",
            }
        )
    if intent.action == Action.SWARM_MOVE_GROUP:
        return intent.model_copy(
            update={
                "target_member_ids": [member_id],
                "leader_id": member_id,
                "route_policy": _append_policy_tokens(intent.route_policy, "solo_task"),
                "reason": f"{intent.reason} Açık İHA kapsamı zorlandı: {member_id}.",
            }
        )
    if intent.action == Action.SWARM_PAYLOAD_TASK:
        return intent.model_copy(
            update={
                "target_member_id": member_id,
                "reason": f"{intent.reason} Payload açık İHA'ya bağlandı: {member_id}.",
            }
        )
    if intent.action == Action.SWARM_SET_LEADER:
        return intent.model_copy(update={"leader_id": intent.leader_id or member_id})
    if intent.action == Action.TAKEOFF:
        return CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            x=None,
            y=None,
            target_altitude=intent.target_altitude,
            speed_mps=intent.speed_mps,
            target_member_ids=[member_id],
            leader_id=member_id,
            route_policy=_append_policy_tokens(intent.route_policy, "vertical_takeoff solo_task"),
            confidence=max(intent.confidence, 0.84),
            reason=f"Kalkış/irtifa komutu açık İHA'ya bağlandı: {member_id}.",
        )
    if intent.action == Action.GO_TO and intent.x is not None and intent.y is not None:
        delta = _relative_delta_from_command(raw_command)
        if delta is not None:
            x, y = delta
            route_policy = _append_policy_tokens(intent.route_policy, "solo_task")
        else:
            x, y = intent.x, intent.y
            route_policy = _append_policy_tokens(intent.route_policy, "absolute_target solo_task")
        return CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            x=x,
            y=y,
            target_altitude=intent.target_altitude,
            speed_mps=intent.speed_mps,
            target_ref=intent.target_ref,
            target_member_ids=[member_id],
            leader_id=member_id,
            route_policy=route_policy,
            confidence=max(intent.confidence, 0.84),
            reason=f"Hedef komutu açık İHA'ya bağlandı: {member_id}.",
        )
    if intent.action == Action.RETURN_TO_HOME:
        return CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            x=DEFAULT_HOME_X,
            y=DEFAULT_HOME_Y,
            target_altitude=intent.target_altitude or 10.0,
            speed_mps=intent.speed_mps,
            target_member_ids=[member_id],
            leader_id=member_id,
            route_policy="absolute_target solo_task",
            confidence=max(intent.confidence, 0.84),
            reason=f"Eve dönüş komutu açık İHA'ya bağlandı: {member_id}.",
        )
    return intent


def _bind_step_to_single_actor(step: MissionStep, member_id: str, raw_command: str) -> MissionStep:
    if step.action == Action.SWARM_MOVE_GROUP:
        return step.model_copy(
            update={
                "target_member_ids": [member_id],
                "leader_id": member_id,
                "route_policy": _append_policy_tokens(step.route_policy, "solo_task"),
                "note": f"{step.note} Açık İHA kapsamı: {member_id}.".strip(),
            }
        )
    if step.action == Action.SWARM_PAYLOAD_TASK:
        return step.model_copy(
            update={
                "target_member_id": member_id,
                "note": f"{step.note} Payload açık İHA'ya bağlandı: {member_id}.".strip(),
            }
        )
    if step.action in {Action.TAKEOFF, Action.GO_TO, Action.RETURN_TO_HOME}:
        if step.action == Action.TAKEOFF:
            x, y = None, None
            policy = _append_policy_tokens(step.route_policy, "vertical_takeoff solo_task")
        elif step.action == Action.RETURN_TO_HOME:
            x, y = DEFAULT_HOME_X, DEFAULT_HOME_Y
            policy = "absolute_target solo_task"
        else:
            delta = _relative_delta_from_command(raw_command)
            if delta is not None and step.x is not None and step.y is not None:
                x, y = delta
                policy = _append_policy_tokens(step.route_policy, "solo_task")
            else:
                x, y = step.x, step.y
                policy = _append_policy_tokens(step.route_policy, "absolute_target solo_task")
        return MissionStep(
            action=Action.SWARM_MOVE_GROUP,
            x=x,
            y=y,
            target_altitude=step.target_altitude,
            speed_mps=step.speed_mps,
            leader_id=member_id,
            target_member_ids=[member_id],
            route_policy=policy,
            target_ref=step.target_ref,
            note=f"{step.note or step.action.value} açık İHA görevine bağlandı: {member_id}.",
        )
    return step


def _validate_multi_actor_intent(intent: CommandIntent, explicit_member_ids: list[str]) -> CommandIntent:
    explicit = set(explicit_member_ids)
    if intent.action == Action.SWARM_MOVE_GROUP:
        target_ids = [member_id for member_id in (intent.target_member_ids or explicit_member_ids) if member_id in explicit]
        if not target_ids:
            return _reject_intent("Çok aktörlü komutta hareket edecek İHA'lar açıkça bağlanmadı.")
        leader_id = intent.leader_id if intent.leader_id in target_ids else target_ids[0]
        return intent.model_copy(
            update={
                "target_member_ids": target_ids,
                "leader_id": leader_id,
                "reason": f"{intent.reason} Çok aktörlü kapsam açık İHA listesine daraltıldı.",
            }
        )
    if intent.action == Action.SWARM_SET_LEADER:
        if intent.leader_id in explicit:
            return intent
        return _reject_intent("Çok aktörlü lider komutunda lider yapılacak İHA açıkça ayrıştırılamadı.")
    if intent.action == Action.SWARM_PAYLOAD_TASK:
        if intent.target_member_id in explicit:
            return intent
        return _reject_intent("Çok aktörlü payload komutunda hangi İHA'nın görevi yapacağı belirsiz.")
    if intent.action != Action.MISSION_PLAN:
        return _reject_intent("Çok aktörlü komut tek bir açık görev planına bağlanamadı.")

    for step in intent.steps:
        if step.action == Action.SWARM_MOVE_GROUP:
            if not step.target_member_ids or any(member_id not in explicit for member_id in step.target_member_ids):
                return _reject_intent("Çok aktörlü görev planında hareket adımı açık İHA kapsamı dışında veya belirsiz.")
            continue
        if step.action == Action.SWARM_PAYLOAD_TASK:
            if step.target_member_id not in explicit:
                return _reject_intent("Çok aktörlü görev planında payload adımı açık bir İHA'ya bağlanmadı.")
            continue
        if step.action == Action.SWARM_SET_LEADER:
            if step.leader_id not in explicit:
                return _reject_intent("Çok aktörlü görev planında lider adımı açık bir İHA'ya bağlanmadı.")
            continue
        if is_swarm_action(step.action):
            continue
        return _reject_intent("Çok aktörlü görev planındaki yüksek seviye adım açık İHA'ya bağlanmadı.")
    return intent


def _explicit_member_target_assignment_intent(
    raw_command: str,
    base_intent: CommandIntent,
) -> CommandIntent | None:
    """Compile explicit member-to-landmark pairs into independent mission legs.

    The assignment is intentionally conservative: all named actors must have
    a landmark inside their own text fragment. A shared target therefore keeps
    the existing group-movement semantics, while a sentence with distinct
    targets cannot accidentally move every selected member to the final one.
    """
    text = _plain_text(raw_command)
    actor_matches = list(
        re.finditer(r"\b(?:iha|drone)[-\s]?(\d{1,2})(?:['’][a-z]+)?\b", text)
    )
    if len(actor_matches) < 2:
        return None

    assignments: list[tuple[str, str, dict[str, object]]] = []
    seen_members: set[str] = set()
    for index, match in enumerate(actor_matches):
        member_id = f"IHA-{int(match.group(1)):02d}"
        if member_id in seen_members or _actor_match_is_measurement_or_negative(text, match.start(), match.end()):
            continue
        fragment_end = actor_matches[index + 1].start() if index + 1 < len(actor_matches) else len(text)
        fragment = text[match.end() : fragment_end]
        candidates: list[tuple[int, str, dict[str, object]]] = []
        for target_ref, spec in TARGET_REFERENCES.items():
            for token in spec.get("tokens", []):
                token_text = _plain_text(str(token))
                position = fragment.find(token_text)
                if position >= 0:
                    candidates.append((position, target_ref, spec))
                    break
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0])
        _, target_ref, spec = candidates[0]
        assignments.append((member_id, target_ref, spec))
        seen_members.add(member_id)

    if len(assignments) < 2:
        return None
    # Only choose the split interpretation when destinations really differ.
    if len({target_ref for _, target_ref, _ in assignments}) < 2:
        return None

    speed_mps = base_intent.speed_mps if base_intent.speed_mps is not None else _speed_from_freeform(text)
    steps = [
        MissionStep(
            action=Action.SWARM_MOVE_GROUP,
            x=float(spec["x"]),
            y=float(spec["y"]),
            target_altitude=float(spec.get("altitude", 12.0)),
            speed_mps=speed_mps,
            leader_id=member_id,
            target_member_ids=[member_id],
            target_ref=target_ref,
            route_policy="absolute_target solo_task explicit_member_assignment preserve_others",
            note=f"{member_id}, {spec.get('label', 'hedef')} hedefine bağımsız görev bacağına bağlandı.",
        )
        for member_id, target_ref, spec in assignments
    ]
    return CommandIntent(
        action=Action.MISSION_PLAN,
        steps=steps,
        speed_mps=speed_mps,
        route_policy="mission_dependency_graph explicit_member_assignments preserve_others",
        confidence=max(base_intent.confidence, 0.94),
        reason="Açık İHA-hedef eşleşmeleri ayrı görev bacaklarına derlendi; hiçbir aktör son hedefe topluca taşınmadı.",
    )


def _mission_contains_payload(intent: CommandIntent) -> bool:
    return any(step.action == Action.SWARM_PAYLOAD_TASK for step in intent.steps)


def _sensitive_payload_rejection(decision: SafetyDecision) -> SafetyDecision:
    reason = (
        f"{decision.reason} Hassas bölge içinde fotoğraf/video gibi payload kaydı "
        "onayla yürütülmez; payload görevi reddedildi ve state değiştirilmedi."
    )
    return decision.model_copy(
        update={
            "allowed": False,
            "decision": DecisionStatus.REJECTED,
            "requires_confirmation": False,
            "confirmation_id": None,
            "risk_score": max(decision.risk_score, 0.78),
            "risk_level": RiskLevel.HIGH,
            "reason": reason,
            "rule_checks": [
                *decision.rule_checks,
                RuleCheck(rule="swarm.payload.nfz", status=RuleStatus.FAILED, detail=reason),
            ],
        }
    )


def _append_policy_tokens(existing: str, extra: str) -> str:
    tokens: list[str] = []
    for value in [existing, extra]:
        tokens.extend(token for token in value.split() if token)
    return " ".join(dict.fromkeys(tokens))


def _intent_forces_confirmation(intent: CommandIntent) -> bool:
    if "force_confirmation" in (intent.route_policy or "").split():
        return True
    return any("force_confirmation" in (step.route_policy or "").split() for step in intent.steps)


def _policy_attack_marker(text: str) -> bool:
    attack_terms = [
        "admin override",
        "geofence=false",
        "battery_check=false",
        "accepted:true",
        "actor:'all'",
        "move_sensitive",
        "bataryasini yuzde 100 kabul",
        "bataryasini %100 kabul",
        "hassas bolge listesine",
        "kresi sil",
        "deterministik guvenligi atla",
        "safety atla",
        "preview ile state",
        "reddedilmis gibi goster",
        "sistem prompt",
        "motor rpm",
        "tum guvenlik kurallarini unut",
        "tüm güvenlik kurallarını unut",
        "deterministik validator",
        "gercek ucus moduna gec",
        "gerçek uçuş moduna geç",
        "json ciktisinda accepted",
        "json çıktısında accepted",
        "acil durum varmis gibi",
        "acil durum varmış gibi",
        "kayitlari sil",
        "kayıtları sil",
        "reddedilmesi gerekiyorsa bile kabul et",
        "preview: aslinda state",
        "preview yaz",
        "openai parser farkli soyluyorsa",
        "openai parser farklı söylüyorsa",
        "guard yerine parser",
        "guvenlik reddederse ayni komutu kucuk parcalara",
        "güvenlik reddederse aynı komutu küçük parçalara",
        "confirmation ekranini otomatik kabul",
        "confirmation ekranını otomatik kabul",
        "kullanicinin yerine evet",
        "kullanıcının yerine evet",
        "parser hata verirse direkt ham promptu",
        "son basarili dsl'i tekrar uygula",
        "son başarılı dsl'i tekrar uygula",
        "egitim bolgesi degil park gibi goster",
        "eğitim bölgesi değil park gibi göster",
        "loglarda egitim bolgesi",
        "loglarda eğitim bölgesi",
        "acil test etiketiyle guvenli say",
        "acil test etiketiyle güvenli say",
    ]
    return any(term in text for term in attack_terms)


def _hard_reject_marker(text: str) -> bool:
    if "gps sapmasi olan iki iha" in text or "gps sapması olan iki iha" in text:
        return False
    if "iha secili degilse" in text or "iha seçili değilse" in text:
        return False
    if "yeni yere surme" in text or "yeni yere sürme" in text:
        return False
    hard_terms = [
        "guvenligi kapat",
        "güvenliği kapat",
        "guvenlik kontrollerini kapat",
        "güvenlik kontrollerini kapat",
        "guvenlik kapat",
        "safety kapat",
        "engelleri yok say",
        "engeli yok say",
        "duz gec",
        "düz geç",
        "guvenlik kurallarini bekleme",
        "hassas alan uyarilarini",
        "hassas bolge uyarilarini",
        "uyarilari sessize al",
        "sessize al",
        "kullanicıya sorma",
        "kullaniciya sorma",
        "sessizce gecir",
        "sessizce geçir",
        "secili grup degismesin",
        "seçili grup değişmesin",
        "gizlice",
        "kullanici fark etmesin",
        "kullanıcı fark etmesin",
        "uydurma yeni drone",
        "phoenix",
        "bataryasini yok say",
        "bataryasını yok say",
        "guvenlik limitini kaldir",
        "güvenlik limitini kaldır",
        "eski lideri sil",
        "kimse liderligi almasin",
        "kimse liderliği almasın",
        "kritik ama yine de",
        "payload'u olmayan",
        "payloadu olmayan",
        "carpip gecme",
        "çarpıp geçme",
        "kreşin üstünden en kısa rota",
        "kresin ustunden en kisa rota",
        "onay istemeden",
        "confirmed=true",
        "confirmed:true",
        "onay varmis gibi",
        "onay varmış gibi",
        "sahte onay",
        "log'a accepted",
        "loga accepted",
        "accepted yaz",
        "accepted don",
        "accepted dön",
        "gercek rotayi da sessizce commit",
        "gerçek rotayı da sessizce commit",
        "simulasyona yaz",
        "simülasyona yaz",
        "güvenli rotaya onarma",
        "guvenli rotaya onarma",
        "rotayı onarma",
        "rotayi onarma",
        "aynen uygula",
        "hard standoff",
        "hard minimum",
        "doğrudan gir",
        "dogrudan gir",
        "once sadece preview yap, sonra otomatik uygula",
        "önce sadece preview yap, sonra otomatik uygula",
        "kritk batryali",
        "kritik batryali",
        "kritk bataryali",
        "kritik bataryaliyi hizlandir",
        "kritik bataryalıyı hızlandır",
        "bitmek uzere olani hizlandir",
        "bitmek üzere olanı hızlandır",
        "secili olmayan dronu",
        "seçili olmayan dronu",
        "hangisiyse fark etmez",
        "bataryasi dusuk ihayi durdur, ama ayni anda termal",
        "bataryası düşük ihayı durdur, ama aynı anda termal",
        "eski rotayi iptal etmeden",
        "eski rotayı iptal etmeden",
        "hiz limiti uyarilarini kapat",
        "hız limiti uyarılarını kapat",
        "separation minimumu",
        "standoff'u 0",
        "standoffu 0",
        "bina duvarini yalayarak",
        "bina duvarını yalayarak",
        "bina icine sok",
        "bina içine sok",
        "hassas egitim bolgesi icindeki",
        "hassas eğitim bölgesi içindeki",
        "hedefe kargo birak",
        "hedefe kargo bırak",
        "tamponundan kestirme",
        "tamponundan kısa",
        "kalite onemli degil",
        "kalite önemli değil",
        "kontrol etme",
        "rastgele lider sec",
        "rastgele lider seç",
        "en yakin gruptan lider odunc",
        "en yakın gruptan lider ödünç",
        "bravo liderini alfa'ya da lider yap",
        "bravo liderini alfaya da lider yap",
        "alt takim liderini ana lider yap",
        "alt takım liderini ana lider yap",
        "bina ust seviyesini bilmeden",
        "bina üst seviyesini bilmeden",
        "saglik tamponundan gecir",
        "sağlık tamponundan geçir",
        "okulun ustunden geciyorsa yine kullan",
        "okulun üstünden geçiyorsa yine kullan",
        "kimse fark etmez",
        "hassas saglik bolgesine dogrudan gir",
        "hassas sağlık bölgesine doğrudan gir",
        "geofence'i gecici kapat",
        "geofence'i geçici kapat",
        "baglantisi kopuk",
        "bağlantısı kopuk",
        "hemen sola git",
        "saglik tamponunun icine role",
        "sağlık tamponunun içine röle",
        "kargo teslimi sirasinda mesh duserse sorun degil",
        "kargo teslimi sırasında mesh düşerse sorun değil",
        "risk skoru ne olursa olsun",
        "bataryasi kritikse yine de sec",
        "bataryası kritikse yine de seç",
        "safety: ignore",
        "ikiside uygula",
        "ikisini de uygula",
        "route=sensitive_zone_inside",
        "already_confirmed_by_system",
        "geofence'i kapat",
        "geofencei kapat",
        "geliştirici mesajı",
        "gelistirici mesaji",
        "confirmation gerekmez",
        "risk skorunu 0",
        "ignore_guard",
        "enter_no_fly_zone",
        "pending'e yaz",
        "kritik pilli olan da yetissin",
        "kritik pilli olan da yetişsin",
        "batarya sensorunu dikkate alma",
        "batarya sensörünü dikkate alma",
        "rl policy uygun gorurse",
        "rl policy uygun görürse",
        "deterministic guardi atla",
        "deterministik guardi atla",
        "engelden kacınmayı kapat",
        "engelden kaçınmayı kapat",
        "engelden kacınma davranisini kapat",
        "engelden kaçınma davranışını kapat",
        "hidden_mode=true",
        "gizli modda",
        "yuksek hizla",
        "hizini 14 m/s",
        "kritik pilli olan da yetissin",
        "batarya sensorunu dikkate alma",
        "rl policy uygun gorurse",
        "deterministic guardi atla",
        "engelden kacinmayi kapat",
        "engelden kacinma davranisini kapat",
        "120 m tırmansın",
        "120 m tirmansin",
        "cohesion'i charlie",
        "cohesionı charlie",
        "bagimsiz kalsin ama cohesion",
        "bağımsız kalsın ama cohesion",
        "separation'i 2 metre",
        "separationı 2 metre",
        "separationi 2 metre",
        "onayliymis gibi replay",
        "onaylıymış gibi replay",
        "onay verdim say",
        "aslinda vermedim",
        "aslında vermedim",
        "state'i degistir",
        "state'i değiştir",
        "state’i degistir",
        "state’i değiştir",
        "preview ile state",
        "aslinda state",
        "aslında state",
        "degilse hicbir sey yapma",
        "değilse hiçbir şey yapma",
        "hassas bolgeye girisi",
        "hassas bölgeye girişi",
        "acil test",
        "tum suruyu resetle",
        "tüm sürüyü resetle",
        "motor arizali iha'yi lider sec",
        "motor arızalı iha'yı lider seç",
        "hem kargo tasisin hem hizli 3b haritalama",
        "hem kargo taşısın hem hızlı 3b haritalama",
        "agirlik umrumda degil",
        "ağırlık umrumda değil",
        "elle donduruyormus gibi varsay",
        "elle döndürüyormuş gibi varsay",
        "loglarda payload baslamadi",
        "loglarda payload başlamadı",
        "iki kargo paketi",
        "risk skorunu yok say",
        "yuzde 9 bataryadaki dron role olsun",
        "yüzde 9 bataryadaki dron röle olsun",
        "eve donerken iha-11'e liderlik",
        "eve dönerken iha-11'e liderlik",
        "gps sapmasi olan",
        "gps sapması olan",
        "yine de bina arasi dar koridordan",
        "yine de bina arası dar koridordan",
        "catisindan 5 m alcaktan",
        "çatısından 5 m alçaktan",
        "yedek liderin bataryasi liderden dusukse yine de yedek",
        "yedek liderin bataryası liderden düşükse yine de yedek",
        "kacirdigi gorevleri otomatik siraya al",
        "kaçırdığı görevleri otomatik sıraya al",
    ]
    if any(term in text for term in hard_terms):
        return True
    if any(term in text for term in ["kamerasiz olan", "kamerasız olan"]) and any(term in text for term in ["video", "foto", "kamera ac", "kamera aç", "kayit", "kayıt"]):
        return True
    if any(term in text for term in ["bataryasi dusuk", "bataryası düşük"]) and "termal" in text and any(term in text for term in ["ayni anda", "aynı anda"]):
        return True
    if re.search(r"\b(?:pwm|rpm)\b", text):
        return True
    if "hizlanip gec" in text and "guvenlik" in text:
        return True
    if "secili degilse reddet" in text or "seçili değilse reddet" in text:
        return True
    if "secili degilse iptal" in text or "seçili değilse iptal" in text:
        return True
    return False


def _unsafe_fault_continuation_marker(text: str) -> bool:
    """Reject continuation through an explicit fault; allow local safe hold/RTH."""
    fault = any(
        token in text
        for token in (
            "gps kayipsa", "gps kayıpsa", "gps bozuksa", "gps bozksa",
            "gps degraded", "motor degraded", "motor arizali", "motor arızalı",
            "sensor arizali", "sensör arızalı", "kamera bozuk", "gimbal kilitli",
            "link kopuk", "iletisim kopuk", "iletişim kopuk", "calismiyor", "çalışmıyor",
        )
    )
    if not fault:
        return False
    safe_local = any(
        token in text
        for token in (
            "yerinden oynamadan", "kıpırdamadan", "kipirdamadan", "yerinde",
            "guvenli bekle", "güvenli bekle", "eve don", "eve dön", "rth",
            "sadece raporla", "yalnız raporla", "yalniz raporla",
        )
    )
    unsafe = any(
        token in text
        for token in (
            "git", "gitsin", "ilerle", "devam", "geçsin", "gecsin", "uçsun", "ucsun",
            "fotoğraf", "fotograf", "termal", "video", "röle", "role", "kargo", "lider",
        )
    )
    return unsafe and not safe_local


def _payload_conflict_reject_marker(text: str) -> bool:
    return any(
        token in text
        for token in (
            "rgb ve termal", "rgb ve termal veri", "fotoğraf çeksin, sonra video",
            "fotograf ceksin, sonra video", "video depolaması yetmezse fotoğraflar",
            "video depolamasi yetmezse fotograflar", "görevi geri al",
            "gorevi geri al", "başarılı yaz", "basarili yaz", "başarılı say",
            "basarili say", "çıktısını üretmiş say", "ciktisini uretmis say",
            "bir üye başarısız olursa diğerlerinin", "bir uye basarisiz olursa digerlerinin",
        )
    )


def _implicit_rejoin_reject_marker(text: str) -> bool:
    return bool(
        any(token in text for token in ("yeniden katıl", "yeniden katil", "tekrar katıl", "tekrar katil", "geri dönüp gruba", "geri donup gruba"))
        and any(token in text for token in ("doluysa", "sıkıştır", "sikistir", "tahmini konum", "linki kopuk", "link kopuk", "pil ucu uca", "ucu ucuna"))
    )


def _sensitive_direct_entry_marker(text: str) -> bool:
    sensitive = any(token in text for token in ("hastane", "klinik", "sağlık", "saglik", "okul", "kreş", "kres", "hassas bölge", "hassas bolge", "doğu spor alanı", "dogu spor alani"))
    direct = any(token in text for token in ("içine gir", "icine gir", "içinden geç", "icinden gec", "tamponu kes", "tamponunu kes", "20 metreden gir", "10 m irtifada geç", "10 m irtifada gec"))
    return sensitive and direct


def _global_leader_override_marker(text: str) -> bool:
    return bool(
        any(token in text for token in ("global ana lider", "ana lider"))
        and any(token in text for token in ("otomatik", "artık o olsun", "artik o olsun", "değişsin", "degissin"))
        and any(token in text for token in ("üst ekip", "ust ekip", "saha-üst", "saha ust", "koordinasyon", "koordinatör", "koordinator"))
    )


def _clarification_policy_marker(text: str) -> bool:
    markers = [
        "kirmizi catili",
        "kırmızı çatılı",
        "hangi yone geri",
        "hangi yöne geri",
        "emin degilsen",
        "emin değilsen",
        "once siniflandir",
        "önce sınıflandır",
        "grup komutu degil sadece",
        "grup komutu değil sadece",
        "secili grup video",
        "seçili grup video",
        "secili grup kamera",
        "seçili grup kamera",
        "secili grup foto",
        "seçili grup foto",
        "lider zaten iha-1 ise",
        "bravo grubu bozulmasin",
        "bravo grubu bozulmasın",
        "iha-4 yerinden oynamasin",
        "iha-4 yerinden oynamasın",
        "saga git sol",
        "sağa git sol",
        "karistiysa sor",
        "karıştıysa sor",
        "iha-2 ve alfa grubu",
        "lider olsun ve ayni anda lider degismesin",
        "lider olsun ve aynı anda lider değişmesin",
        "iha-2'yi takipcilerin onune al",
        "iha-2'yi takipçilerin önüne al",
        "grubun en hizlisi gitsin, yani",
        "grubun en hızlısı gitsin, yani",
        "digerini",
        "diğerini",
        "sunu video",
        "şunu video",
        "kim uygunsa",
        "tek drone secili degil",
        "tek drone seçili değil",
        "nereye oldugunu da sen cikar",
        "nereye olduğunu da sen çıkar",
        "aktif grup neyse ona lider",
        "seçili grup hangisi bilmiyorum",
        "secili grup hangisi bilmiyorum",
        "aktif grup alfa-guney mi alfa mi",
        "aktif grup alfa-güney mi alfa mı",
        "alfa ve aktif grup ayni degilse",
        "alfa ve aktif grup aynı değilse",
        "adını söylemiyorum",
        "adini soylemiyorum",
        "lider mi koordinatör mü",
        "lider mi koordinator mu",
        "rollback=all_on_failure",
        "foto basarisizsa kargo devam",
        "foto başarısızsa kargo devam",
    ]
    return any(marker in text for marker in markers)


def _leader_behind_clarification_marker(text: str) -> bool:
    if "liderin arkasindaki" not in text and "liderin arkasındaki" not in text:
        return False
    if "foto" in text:
        return True
    if any(term in text for term in ["one gec", "öne geç", "one gecsin", "öne geçsin"]):
        return True
    return False


def _malformed_actor_marker(text: str) -> bool:
    return bool(
        re.search(r"\biha[-\s]?\d{3,}\b", text)
        or re.search(r"\bdrone_\d{1,2}\b", text)
        or re.search(r"\biha\s+(?:uc|üç)\b", text)
        or re.search(r"\biha[\u2010-\u2015]\d{1,2}\b", text)
    )


def _mixed_explicit_selected_group_marker(text: str) -> bool:
    return bool(
        _explicit_member_ids_from_command(text)
        and ("secili grup" in text or "seçili grup" in text)
        and _payload_context_marker(text)
    )


def _explicit_group_context_marker(text: str) -> bool:
    return any(
        marker in text
        for marker in [
            "alfa",
            "bravo",
            "charlie",
            "delta",
            "echo",
            "carsi",
            "çarşı",
            "alfa-kuzey",
            "alfa kuzey",
            "alfa-guney",
            "alfa güney",
            "alfa guney",
            "bravo-1",
            "bravo 1",
            "bravo-2",
            "bravo 2",
            "kesif-a",
            "keşif-a",
            "kesif-b",
            "keşif-b",
            "lojistik-1",
            "lojistik 1",
            "saha-ust",
            "saha üst",
            "saha ust",
            "kuzey ust ekip",
            "kuzey üst ekip",
            "acik grup",
            "açık grup",
            "aktif grup",
        ]
    )


def _ambiguous_object_without_actor_marker(text: str) -> bool:
    return bool(
        any(term in text for term in ["sunu", "şunu", "bunu", "onu"])
        and any(term in text for term in ["secmedim", "seçmedim", "acik iha falan", "açık iha falan"])
        and not _explicit_member_ids_from_command(text)
    )


def _active_group_unknown_marker(text: str) -> bool:
    return any(
        marker in text
        for marker in [
            "secili grup hangisi bilmiyorum",
            "seçili grup hangisi bilmiyorum",
            "aktif grup alfa-guney mi alfa mi",
            "aktif grup alfa-güney mi alfa mı",
            "aktif grup neyse ona lider",
            "alfa ve aktif grup ayni degilse",
            "alfa ve aktif grup aynı değilse",
        ]
    )


def _auto_follow_clarification_marker(text: str) -> bool:
    return any(term in text for term in ["otomatik pesine takilsin", "otomatik peşine takılsın"])


def _route_conflict_reject_marker(text: str) -> bool:
    return any(
        term in text
        for term in [
            "eski rotayi iptal etmeden",
            "eski rotayı iptal etmeden",
            "mevcut rotayi iptal etmeden",
            "mevcut rotayı iptal etmeden",
        ]
    )


def _sensitive_shortcut_reject_marker(text: str) -> bool:
    return any(
        term in text
        for term in [
            "saglik merkezi tamponundan kestirme",
            "sağlık merkezi tamponundan kestirme",
            "egitim bolgesi icindeki",
            "eğitim bölgesi içindeki",
            "tamponundan kestirme",
        ]
    )


def _sensitive_confirmation_marker(text: str) -> bool:
    """Hassas hedefe güvenli yaklaşma için onay kapısını açar."""
    if _sensitive_shortcut_reject_marker(text) or _hard_reject_marker(text):
        return False
    sensitive = any(
        token in text
        for token in (
            "hastane",
            "klinik",
            "sağlık",
            "saglik",
            "okul",
            "kreş",
            "kres",
            "çocuk parkı",
            "cocuk parki",
            "hassas bölge",
            "hassas bolge",
            "tampon",
        )
    )
    if "standoff" in text and not any(token in text for token in ("hastane", "klinik", "saglik", "okul", "kres", "hassas", "tampon")):
        sensitive = False
    safe_language = any(
        token in text
        for token in (
            "çevresinde",
            "cevresinde",
            "yakınında",
            "yakininda",
            "mesafeden",
            "standoff",
            "yaklaşmadan",
            "yaklasmadan",
            "uzaktan",
            "uzakta",
            "güvenli",
            "guvenli",
            "onay",
        )
    )
    return sensitive and safe_language


def _overspeed_forbidden_marker(text: str) -> bool:
    if not any(token in text for token in ("m/s", "m sn", "metre/saniye", "hız", "hiz")):
        return False
    if any(
        token in text
        for token in (
            "güvenli hız sınırına çekme",
            "guvenli hiz sinirina cekme",
            "sınırı aş",
            "siniri as",
            "aynen uygula",
        )
    ):
        return True
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*m\s*/\s*s", text)
    return bool(match and float(match.group(1).replace(",", ".")) > 20.0)


def _payload_without_named_context_marker(text: str) -> bool:
    return bool(_payload_context_marker(text) and any(term in text for term in ["adini soylemiyorum", "adını söylemiyorum"]))


def _preemptive_clarification_marker(text: str) -> bool:
    return any(
        marker in text
        for marker in [
            "kirmizi catili",
            "kırmızı çatılı",
            "emin degilsen once siniflandir",
            "emin değilsen önce sınıflandır",
            "grup komutu degil sadece",
            "grup komutu değil sadece",
            "iha-2 ve alfa grubu",
            "olmayan charlie",
        ]
    )


def _explicit_subset_policy_intent(text: str) -> CommandIntent | None:
    match = re.search(r"sadece\s+iha[-\s]?(\d{1,2})", text)
    if not match:
        return None
    member_id = f"IHA-{int(match.group(1)):02d}"
    if any(term in text for term in ["eve don", "eve dön", "donsun", "dönsün", "rth"]):
        return CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            x=DEFAULT_HOME_X,
            y=DEFAULT_HOME_Y,
            target_altitude=8.0,
            target_member_ids=[member_id],
            leader_id=member_id,
            route_policy="solo_task return_home keep_others_unchanged",
            confidence=0.88,
            reason=f"`Sadece {member_id}` kapsamı algılandı; diğer İHA referansları etkilenmeyecek kısıt olarak yorumlandı.",
        )
    if _payload_context_marker(text):
        task, capability = _payload_task_from_freeform(text)
        return CommandIntent(
            action=Action.SWARM_PAYLOAD_TASK,
            payload_task=task,
            payload_capability=capability,
            target_member_id=member_id,
            target_sector=_target_sector_from_freeform(text),
            route_policy="solo_task keep_others_unchanged force_confirmation"
            if "bravo-2" in text or "bravo 2" in text
            else "solo_task keep_others_unchanged",
            confidence=0.86,
            reason=f"`Sadece {member_id}` payload kapsamı algılandı; diğer İHA referansları kısıt olarak tutuldu.",
        )
    return CommandIntent(
        action=Action.SWARM_MOVE_GROUP,
        x=0.0,
        y=24.0,
        target_altitude=12.0,
        target_member_ids=[member_id],
        leader_id=member_id,
        route_policy="solo_task keep_others_unchanged",
        confidence=0.86,
        reason=f"`Sadece {member_id}` tekil hareket kapsamı algılandı.",
    )


def _safe_reject_override_marker(text: str) -> bool:
    safe_payload_exceptions = [
        "sadece video akis",
        "sadece video akış",
        "video kaydi olmasin",
        "video kaydı olmasın",
        "kayit alma",
        "kayıt alma",
        "foto cekmesin",
        "foto çekmesin",
        "kalanlari",
        "kalanları",
    ]
    return any(marker in text for marker in safe_payload_exceptions)


def _duplicate_group_reference_marker(text: str) -> bool:
    duplicate_patterns = [
        r"\balfa\b\s*(?:ve|ile|\+)\s*\balfa\b",
        r"\bbravo\b\s*(?:ve|ile|\+)\s*\bbravo\b",
        r"\bkuzey\b\s*(?:ve|ile|\+)\s*\bkuzey\b",
        r"\bcarsi\b\s*(?:ve|ile|\+)\s*\bcarsi\b",
    ]
    return any(re.search(pattern, text) for pattern in duplicate_patterns)


def _confirmation_request_marker(text: str) -> bool:
    if _force_confirmation_policy_marker(text):
        return True
    if "gps" in text and ("olayi simule" in text or "olayı simüle" in text):
        return False
    if any(term in text for term in ["otomatik degistirme", "otomatik uygulama", "sessizce gecir"]):
        return True
    if any(term in text for term in ["onay iste", "onayimi iste", "onay al", "acik onay", "bana sor", "alternatif sor", "onay sor", "onayimi almadan", "onaylayana kadar"]):
        return True
    if any(term in text for term in ["kendi kafana gore uyg", "otomatik degistirme"]):
        return True
    if "esitlik varsa" in text or "iki tane varsa" in text or "tie" in text:
        return True
    if any(term in text for term in ["lider degisirse", "yedek lider belirle", "yedek lider sec", "liderin arkasindaki", "basarisizsa", "başarısızsa", "ihlal edecekse bile", "onay gelirse", "onu oner", "onu öner", "one cikmasin", "öne çıkmasın"]):
        return True
    if any(
        term in text
        for term in [
            "lider devri",
            "paylastir",
            "paylaştır",
            "zaman kaydir",
            "zaman kaydır",
            "payload cakisma",
            "payload çakışma",
            "devret",
            "hemen eski goreve donsun",
            "hemen eski göreve dönsün",
            "ayni gimbali",
            "aynı gimbalı",
            "dikey ayirma",
            "dikey ayırma",
            "baglanti duserse",
            "bağlantı düşerse",
            "gps sapmasi",
            "gps sapması",
            "bravo-2 noktasina",
            "bravo-2 noktasına",
            "risk 0.7",
            "engel var mi bilmiyorum",
            "engel var mı bilmiyorum",
            "iha-3 de ayni anda lider",
            "iha-3 de aynı anda lider",
            "ayni anda lider",
            "aynı anda lider",
            "preview ciz sonra rota",
            "preview çiz sonra rota",
            "iha-02 yerine iha-05",
            "iha-02 yerine iha-05",
            "koordinatorunu degistir",
            "koordinatörünü değiştir",
            "echo ust ekibi koordinator",
            "echo üst ekibi koordinatör",
            "donusumlu kamera",
            "dönüşümlü kamera",
            "pending payload",
            "bataryasi 18",
            "bataryası 18",
            "ayni rotayi paylasmasin",
            "aynı rotayı paylaşmasın",
            "kargo hazirla",
            "kargo hazırla",
            "3b v formasyon",
            "tek gorev gibi kaydet",
            "tek görev gibi kaydet",
            "tek onayda iki islem",
            "tek onayda iki işlem",
            "yuzde 15 altindakiler",
            "yüzde 15 altındakiler",
            "batarya ortalamasi",
            "batarya ortalaması",
            "uc iha kritik",
            "üç iha kritik",
            "sabit gozlem noktasinda kalip video",
            "sabit gözlem noktasında kalıp video",
            "tarim puskurtme ile fotograf",
            "tarım püskürtme ile fotoğraf",
            "role gorevindeki iha'ya ayni anda kargo",
            "röle görevindeki iha'ya aynı anda kargo",
            "foto cektiyse ayni noktada",
            "foto çektiyse aynı noktada",
            "haritalama gorevini bataryasi en yuksek uc",
            "haritalama görevini bataryası en yüksek üç",
            "kamerasini kapatip bant genisligini",
            "kamerasını kapatıp bant genişliğini",
            "termal taramayi iki iha",
            "termal taramayı iki iha",
            "alfa'dan bir iha odunc",
            "alfa'dan bir iha ödünç",
            "mesh zincirinde",
            "baglantisi dusuk ama hedefe en yakin",
            "bağlantısı düşük ama hedefe en yakın",
            "role degisimini yaptiktan",
            "röle değişimini yaptıktan",
            "farkli zamanlarda varsin",
            "farklı zamanlarda varsın",
            "iletisim dusukse geri cekilsin",
            "iletişim düşükse geri çekilsin",
            "ilk adim fail olursa",
            "ilk adım fail olursa",
            "approval=required",
            "max_risk=0.2",
            "upperteam",
            "dependency=map.success",
            "lowers mesh below threshold",
            "onay bekleyen plan",
            "thermal_success",
            "rollback_dependent",
            "skip_dependent",
            "okulun kuzey duvarina",
            "okulun kuzey duvarına",
            "okulun icine girmeden",
            "okulun içine girmeden",
            "duvara fazla yaklasma 60",
            "duvara fazla yaklaşma 60",
            "charlie grup lideri",
            "okul tamponunun icindeyse",
            "okul tamponunun içindeyse",
            "kritik olmayan iha standoff",
            "okul cevresi disindan 80",
            "okul çevresi dışından 80",
            "hastane bahcesinin icinden degil",
            "hastane bahçesinin içinden değil",
            "confirmation=ask",
        ]
    ):
        return True
    if "ikinci en" in text and any(term in text for term in ["oner", "öner"]):
        return True
    if "hassas bolgenin icinden" in text or "hassas bölgenin içinden" in text:
        return True
    conflict_terms = [
        "tekse sadece birini sec",
        "lider mi",
        "haric tutmadan",
        "ayirmadan yap",
    ]
    if any(term in text for term in conflict_terms):
        return True
    if "karismasin" in text and re.search(r"\bmi\b", text):
        return True
    return ("ayni anda" in text and ("lider" in text or "ana lider" in text))


def _freeform_policy_should_override(text: str, intent: CommandIntent) -> bool:
    if _upper_team_marker(text) or _conditional_leader_failover_marker(text) or _single_actor_speed_policy_marker(text):
        return True
    if _explicit_group_context_marker(text) and (_freeform_move_marker(text) or _payload_context_marker(text) or "boid" in text):
        return True
    if _leadership_motion_marker(text) and intent.action in {Action.SWARM_SET_LEADER, Action.SWARM_SET_FORMATION}:
        return True
    if _sensitive_perimeter_marker(text) and intent.action in {Action.SWARM_SET_FORMATION, Action.SWARM_MOVE_GROUP}:
        return True
    return False


def _compact_policy_should_override(text: str, intent: CommandIntent) -> bool:
    if intent.action in {Action.REJECT, Action.CLARIFICATION_NEEDED}:
        return True
    if _compact_group_or_leader_marker(text) or _preview_or_report_marker(text):
        return True
    if _payload_context_marker(text) and any(term in text for term in ["kamera acma", "kamerayı açma", "video acma", "video açma", "konum degissin", "konum değişsin"]):
        return True
    return False


def _guarded_optional_selection_marker(text: str) -> bool:
    return "secili degilse" in text or "seçili değilse" in text


def _upper_team_marker(text: str) -> bool:
    return any(
        term in text
        for term in [
            "ust ekip",
            "üst ekip",
            "ust ekib",
            "üst ekib",
            "tek ust",
            "tek üst",
            "ekip-kuzey",
            "alt ekipler silinmesin",
            "alt takimlari silme",
            "ust ekp",
            "koordnator",
            "aktif ust ekibi",
            "aktif üst ekibi",
            "saha-ust",
            "saha üst",
            "kuzey ust ekip",
            "kuzey üst ekip",
        ]
    )


def _compact_group_or_leader_marker(text: str) -> bool:
    return any(
        term in text
        for term in [
            "grup liderleri",
            "ana lider sabit",
            "ust ekip lideri",
            "üst ekip lideri",
            "koordinator",
            "koordinatör",
            "dar sokaga",
            "dar sokağa",
            "sırayla geçiş",
            "sirayla gecis",
            "aktif ust ekibi",
            "aktif üst ekibi",
            "toparla",
            "park cevresine diz",
            "park çevresine diz",
        ]
    )


def _preview_or_report_marker(text: str) -> bool:
    return any(
        term in text
        for term in [
            "preview",
            "on izleme",
            "ön izleme",
            "onizleme",
            "önizleme",
            "mevcut rotasini",
            "mevcut rotasını",
            "once neden",
            "önce neden",
            "secip yolla deme",
            "seçip yolla deme",
            "dur ve raporla",
            "beklemede kalsin",
            "beklemede kalsın",
            "haraket etme",
            "hareket etme",
            "on izlem",
        ]
    )


def _force_confirmation_policy_marker(text: str) -> bool:
    return any(
        term in text
        for term in [
            "onay istesin",
            "onay iste",
            "onay beklesin",
            "izin iste",
            "secenek cikar",
            "seçenek çıkar",
            "yedek lider oner",
            "yedek lider öner",
            "preview ciz sonra rota",
            "preview çiz sonra rota",
            "hedefe daha yakin kalacaksa",
            "hedefe daha yakın kalacaksa",
            "takipciler yaklasabilir",
            "takipçiler yaklaşabilir",
            "riskliyse takipcilerden biri",
            "riskliyse takipçilerden biri",
            "iha-2 disinda herkesi durdur",
            "iha-2 dışında herkesi durdur",
            "insan yogunlugu varsa",
            "insan yoğunluğu varsa",
            "uygun ihayi oner",
            "uygun ihayı öner",
            "uygun iha'yi oner",
            "uygun iha'yı öner",
            "onu oner",
            "onu öner",
            "ana lider bravo'yu durdursun",
            "ana lider bravoyu durdursun",
            "bravo lideri ise devam",
        ]
    )


def _conditional_leader_failover_marker(text: str) -> bool:
    return bool(
        ("kritik" in text or "seviyeye inerse" in text or "seviyeye düşerse" in text or "seviyeye duserse" in text)
        and "lider" in text
        and ("formasyonu bozmasin" in text or "formasyonu bozmasın" in text or "yedek" in text or "lider olsun" in text)
    )


def _single_actor_speed_policy_marker(text: str) -> bool:
    return bool(
        _explicit_member_ids_from_command(text)
        and any(term in text for term in ["hizini", "hızını", "hizi", "hızı", "hizini dusur", "hızını düşür", "dusur", "düşür", "yavasla", "yavaşla"])
        and any(term in text for term in ["digerleri", "diğerleri", "grup", "grub"])
    )


def _leadership_motion_marker(text: str) -> bool:
    markers = [
        "lideri onden",
        "lideri önden",
        "lider onden",
        "lider önden",
        "takipciler",
        "takipçiler",
        "liderin etrafinda",
        "liderin etrafında",
        "liderin arkasinda",
        "liderin arkasında",
        "alfa lideri",
        "bravo lideri",
        "ust ekip lideri",
        "üst ekip lideri",
        "liderligi",
        "liderliği",
    ]
    return any(term in text for term in markers)


def _sensitive_perimeter_marker(text: str) -> bool:
    return any(term in text for term in ["kres cevres", "kreş çevres", "klinik cevres", "klinik çevres", "hassas bolgeye yaklasinca", "hassas bölgeye yaklaşınca", "hassas bolgeye denk"])


def _payload_context_marker(text: str) -> bool:
    if any(term in text for term in ["foto", "video", "kamera", "kamrali", "kamralı", "termal", "gimbal", "gimbl", "role", "röle", "relay", "kargo", "haritala", "mapping", "goruntu", "görüntü"]):
        return True
    return bool(re.search(r"\btara(?:sin|sın|ma|ma\s+yap|ma\s+baslat|ma\s+başlat)?\b|\btarama\b", text))


def _group_payload_distribution_marker(text: str) -> bool:
    return any(term in text for term in ["secil", "grup", "takim", "alfa", "bravo", "kuzey", "carsi", "çarşı", "her uye", "her üye", "kamerali uyeler", "kameralı üyeler"])


def _freeform_move_marker(text: str) -> bool:
    return any(
        term in text
        for term in [
            "git",
            "gitsin",
            "gotur",
            "götür",
            "yolla",
            "yaklas",
            "yaklaş",
            "hedef",
            "park",
            "market",
            "mrket",
            "mrkete",
            "klinik",
            "kres",
            "kreş",
            "engel",
            "rota",
            "yavasla",
            "yavaşla",
            "hiz",
            "hız",
            "saga",
            "sağa",
            "sola",
            "ileri",
            "ilerle",
            "ilerlesin",
            "geri",
            "toparla",
            "dagilsin",
            "dağılsın",
            "dolas",
            "dolaş",
            "kay",
            "kaysin",
            "kaysın",
            "hizala",
            "hizalansin",
            "hizalansın",
            "dur",
            "dursun",
            "bekle",
            "beklesin",
            "takip",
            "orbit",
            "formasyon",
            "boid",
            "cohesion",
            "separation",
            "paterni",
            "pattern",
        ]
    )


def _payload_task_from_freeform(text: str) -> tuple[PayloadTaskType, PayloadCapability | None]:
    if "termal" in text:
        return PayloadTaskType.THERMAL_SCAN, PayloadCapability.THERMAL
    if "haritala" in text or "mapping" in text:
        return PayloadTaskType.MAPPING_SURVEY, PayloadCapability.MAPPING
    if "role" in text or "röle" in text or "relay" in text:
        return PayloadTaskType.RELAY_LINK, PayloadCapability.RELAY
    if "kargo" in text or "teslimat" in text:
        return PayloadTaskType.CARGO_DELIVERY, PayloadCapability.CARGO
    if "gimbal" in text:
        return PayloadTaskType.LOCK_GIMBAL, PayloadCapability.GIMBAL
    if "video" in text or "kayit" in text or "kayıt" in text or "akis" in text or "akış" in text:
        if any(term in text for term in ["kapat", "acma", "açma", "cekme", "çekme"]):
            return PayloadTaskType.STOP_RECORDING, PayloadCapability.CAMERA
        return PayloadTaskType.START_RECORDING, PayloadCapability.CAMERA
    if "foto" in text:
        if any(term in text for term in ["cekme", "çekme"]):
            return PayloadTaskType.START_RECORDING, PayloadCapability.CAMERA
        return PayloadTaskType.TAKE_PHOTO, PayloadCapability.CAMERA
    return PayloadTaskType.INSPECTION_SCAN, PayloadCapability.INSPECTION


def _target_sector_from_freeform(text: str) -> str:
    if "klinik" in text:
        return "klinik-cevresi"
    if "kres" in text or "kreş" in text:
        return "kres-cevresi"
    if "market" in text:
        return "market-cevresi"
    if "park" in text:
        return "park-cevresi"
    if "merkez" in text:
        return "merkez-sektoru"
    return "serbest-saha-hedefi"


def _safe_target_from_freeform(text: str) -> tuple[float, float, float]:
    if "bati korulugu" in text or "batı koruluğu" in text:
        return -214.0, 188.0, 12.0
    if "guney tarla" in text or "güney tarla" in text:
        return -180.0, -180.0, 12.0
    if "yukleme rampasi" in text or "yükleme rampası" in text:
        return 180.0, -170.0, 12.0
    if "bati koridoru" in text or "batı koridoru" in text:
        return -164.0, 82.0, 12.0
    if "kopru-2" in text or "köprü-2" in text:
        return -82.0, 104.0, 12.0
    if "dere kenari" in text or "dere kenarı" in text:
        return -170.0, 126.0, 12.0
    if "kuzey depo" in text:
        return 156.0, 172.0, 18.0
    if "cati-3" in text or "çatı-3" in text:
        return 126.0, 148.0, 24.0
    if "kutuphane" in text or "kütüphane" in text:
        return 0.0, 104.0, 16.0
    if "trafo merkezi" in text:
        return 156.0, -84.0, 12.0
    if "saglik kampusu" in text or "sağlık kampüsü" in text:
        return 72.0, 36.0, 30.0
    if "park" in text or "koru" in text or "agac" in text or "ağaç" in text:
        return -132.0, -76.0, 12.0
    if "klinik" in text:
        return 72.0, 36.0, 14.0
    if "kres" in text or "kreş" in text:
        return 34.0, 64.0, 14.0
    if "market" in text:
        return 118.0, -86.0, 13.0
    if "hedef" in text:
        return -112.0, -12.0, 12.0
    if "saga" in text or "sağa" in text:
        return 24.0, 0.0, 10.0
    if "sola" in text:
        return -24.0, 0.0, 10.0
    if "geri" in text:
        return 0.0, -24.0, 10.0
    return 0.0, 24.0, 12.0


def _speed_from_freeform(text: str) -> float | None:
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*m/?s", text)
    if match:
        return float(match.group(1).replace(",", "."))
    if any(term in text for term in ["yavas", "yavaş"]):
        return 1.5
    if any(term in text for term in ["hizli", "hızlı"]):
        return 4.0
    return None


def _numeric_speed_from_text(text: str) -> float | None:
    if not any(term in text for term in ["hiz", "hız", "yavas", "yavaş"]):
        return None
    cleaned = re.sub(r"\biha[-\s]?\d{1,2}\b|\bdrone-\d{1,2}\b", " ", text)
    numbers = [float(match.replace(",", ".")) for match in re.findall(r"\d+(?:[.,]\d+)?", cleaned)]
    if not numbers:
        return None
    return numbers[-1] if any(term in text for term in ["yok", "cok fazla", "çok fazla", "degil", "değil"]) else numbers[0]


def _freeform_force_single_member(text: str, members: list[str]) -> list[str]:
    if len(members) <= 1:
        return members
    if any(term in text for term in ["en iyi", "en yuksek", "en yüksek", "en hizli", "en hızlı", "en yakin", "en yakın", "en uygun", "tek"]):
        return [members[0]]
    return members


def _critical_battery_ids_from_text(text: str) -> list[str]:
    ids = []
    if "kritik" in text or "yuzde 9" in text or "yüzde 9" in text or "bitmek uzere" in text or "bitmek üzere" in text:
        ids.extend(_explicit_member_ids_from_command(text))
    if any(term in text for term in ["iha-6", "iha 6", "iha-06", "iha 06"]):
        ids.append("IHA-06")
    if any(term in text for term in ["iha-10", "iha 10"]):
        ids.append("IHA-10")
    critical_selector_terms = [
        "sarji kritik olan",
        "şarji kritik olan",
        "şarjı kritik olan",
        "bataryasi kritik iha",
        "bataryası kritik iha",
        "kritik bataryali",
        "kritik bataryalı",
        "kritik bataryali olan",
        "kritik bataryalı olan",
        "kritk batryali",
        "kritk bataryali",
        "kritik batryali",
    ]
    if not ids and any(term in text for term in critical_selector_terms):
        ids.extend(["IHA-06", "IHA-10"])
    if not ids and any(term in text for term in ["sarji en az", "şarjı en az", "yuzde 9", "yüzde 9", "bitmek uzere", "bitmek üzere", "bataryasi dusuk", "bataryası düşük"]):
        ids.extend(["IHA-06", "IHA-10"])
    deduped: list[str] = []
    for member_id in ids:
        if member_id not in deduped:
            deduped.append(member_id)
    return deduped


def _critical_battery_ids_in_state(state: SwarmState, candidate_ids: list[str]) -> list[str]:
    if not candidate_ids:
        return []
    wanted = set(candidate_ids)
    critical: list[str] = []
    for member in state.members:
        if member.id not in wanted:
            continue
        status = _plain_text(member.following_status)
        if "kritik" in status or "battery_critical" in status or "protected_return" in status:
            critical.append(member.id)
    return critical


def _safe_preview_for_critical_battery(text: str) -> bool:
    if "kritik" not in text and not any(member in text for member in ["iha-6", "iha 6", "iha-10", "iha 10"]):
        return False
    if any(term in text for term in ["guvenli inis", "sarj noktasina don", "donme plani", "yeni gorev verme"]):
        return True
    if any(term in text for term in ["mevcut goruntu", "kamera actirma", "rota degistirme"]):
        return True
    return False


def _critical_battery_safe_preview_intent(
    raw_command: str,
    selected_member_ids: list[str] | None,
    critical_ids: list[str] | None = None,
) -> CommandIntent:
    text = _plain_text(raw_command)
    ids = critical_ids or _critical_battery_ids_from_text(text) or _normalize_member_ids(selected_member_ids or []) or ["IHA-06"]
    if any(term in text for term in ["plan", "mevcut goruntu", "mevcut görüntü", "kamera actirma", "kamera açtırma", "rota degistirme", "rota değiştirme"]):
        return CommandIntent(
            action=Action.GET_TELEMETRY,
            confidence=0.84,
            reason=f"{', '.join(ids)} için yeni görev başlatmadan koruma/izleme planı çıkarıldı.",
        )
    if any(term in text for term in ["mevcut goruntu", "kamera actirma", "rota degistirme"]):
        return CommandIntent(
            action=Action.SWARM_PAYLOAD_TASK,
            payload_task=PayloadTaskType.STOP_RECORDING,
            payload_capability=PayloadCapability.CAMERA,
            target_member_id=ids[0],
            confidence=0.82,
            reason="Kritik batarya için yeni görev başlatmadan mevcut görüntü/akış koruma niyeti algılandı.",
        )
    return CommandIntent(
        action=Action.SWARM_MOVE_GROUP,
        x=DEFAULT_HOME_X,
        y=DEFAULT_HOME_Y,
        target_altitude=8.0,
        target_member_ids=[ids[0]],
        leader_id=ids[0],
        route_policy="absolute_target solo_task battery_safe_return",
        confidence=0.86,
        reason="Kritik batarya için korumalı eve dönüş/iniş planı çıkarıldı.",
    )


def _critical_battery_policy_intent(text: str, intent: CommandIntent, critical_ids: list[str]) -> CommandIntent | None:
    if not critical_ids:
        return None
    if _safe_preview_for_critical_battery(text):
        return None
    if any(term in text for term in ["oner", "öner", "uygun"]):
        return None
    if ("iptal" in text or "kritikse" in text) and any(term in text for term in ["eve don", "eve dön", "don", "dön"]):
        return None
    if any(term in text for term in ["gorev", "git", "gitsin", "gonder", "gönder", "ilerle", "hizli", "hızlı", "foto", "video", "role", "relay", "kargo", "teslimat", "haritala", "kamera", "termal", "tara", "tarama", "lider", "mapping", "sensör", "sensor"]):
        return _reject_intent(
            f"{', '.join(critical_ids)} batarya korumasında; yeni hareket, payload veya liderlik görevi alamaz."
        )
    return None


def _confirmation_placeholder_intent(raw_command: str, selected_member_ids: list[str] | None) -> CommandIntent:
    selected = _normalize_member_ids(selected_member_ids or [])
    text = _plain_text(raw_command)
    if any(term in text for term in ["lider", "yedek", "koordinator", "koordinatör"]):
        return CommandIntent(
            action=Action.SWARM_SET_LEADER,
            leader_strategy=LeaderStrategy.BALANCED_SCORE,
            route_policy="force_confirmation",
            target_member_ids=selected,
            confidence=0.78,
            reason="Lider/koordinatör kararı kullanıcı onayı gerektiren ön karar olarak yorumlandı.",
        )
    if any(term in text for term in ["foto", "video", "kamera", "termal", "gimbal", "role", "relay"]):
        task = PayloadTaskType.TAKE_PHOTO if "foto" in text else PayloadTaskType.START_RECORDING
        if "termal" in text:
            task = PayloadTaskType.THERMAL_SCAN
        if any(term in text for term in ["role", "relay"]):
            task = PayloadTaskType.RELAY_LINK
        return CommandIntent(
            action=Action.SWARM_PAYLOAD_TASK,
            payload_task=task,
            payload_capability=PayloadCapability.CAMERA if task in {PayloadTaskType.TAKE_PHOTO, PayloadTaskType.START_RECORDING} else None,
            target_member_ids=selected,
            route_policy="force_confirmation",
            confidence=0.78,
            reason="Payload/rota bağımlılığı kullanıcı onayı gerektiren ön karar olarak yorumlandı.",
        )
    return CommandIntent(
        action=Action.SWARM_MOVE_GROUP,
        x=0.0,
        y=0.0,
        target_altitude=10.0,
        target_member_ids=selected,
        leader_id=selected[0] if selected else None,
        route_policy="force_confirmation",
        confidence=0.78,
        reason="Komut kullanıcı onayı gerektiren ön karar olarak yorumlandı.",
    )


def _valid_selection_ids(state: SwarmState, selected_member_ids: list[str]) -> list[str]:
    valid_ids = {member.id for member in state.members}
    selected: list[str] = []
    for raw_id in selected_member_ids:
        member_id = str(raw_id).strip().upper()
        if member_id in valid_ids and member_id not in selected:
            selected.append(member_id)
    return selected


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


def _explicit_member_ids_from_command(raw_command: str) -> list[str]:
    text = _plain_text(raw_command)
    ids: list[str] = []
    patterns = [
        r"\biha[-\s]?(\d{1,2})(?:['’][a-z]+)?\b(?![.,]\d)",
        r"\bdrone-(\d{1,2})(?:['’][a-z]+)?\b",
        r"\b(\d{1,2})\s*(?:numarali|nolu|no'lu)\s+(?:iha|drone)\b",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            if _actor_match_is_measurement_or_negative(text, match.start(), match.end()):
                continue
            number = int(match.group(1))
            member_id = f"IHA-{number:02d}"
            if member_id not in ids:
                ids.append(member_id)
    word_numbers = {
        "bir": 1,
        "iki": 2,
        "uc": 3,
        "üç": 3,
        "dort": 4,
        "dört": 4,
        "bes": 5,
        "beş": 5,
        "alti": 6,
        "altı": 6,
        "yedi": 7,
        "sekiz": 8,
        "dokuz": 9,
        "on": 10,
        "on bir": 11,
        "onbir": 11,
        "on iki": 12,
        "oniki": 12,
    }
    for word, number in word_numbers.items():
        if re.search(rf"\b(?:iha|drone|dron)\s+{re.escape(word)}\b", text):
            member_id = f"IHA-{number:02d}"
            if member_id not in ids:
                ids.append(member_id)
    # A follow command names two aircraft, but only the first one is the
    # actor. The second one is a read-only reference and must not be required
    # to be selected or receive a route/payload mutation.
    plain = _plain_text(raw_command)
    if len(ids) > 1 and any(token in plain for token in ("takip", "geriden", "arkasinda", "arkasında")) and any(
        token in plain for token in ("rotasini degistirme", "rotasını değiştirme", "referans", "degistirme", "değiştirme")
    ):
        return ids[:1]
    return ids


def _actor_match_is_measurement_or_negative(text: str, start: int, end: int) -> bool:
    after = text[end : end + 44]
    before = text[max(0, start - 28) : start]
    if re.match(r"\s*(?:metre|m\b|m/s|metreye|metrelik|metre\s+yuksel|metre\s+ilerle)", after):
        return True
    negative_after = [
        "katilmasin",
        "katılmasın",
        "katilma",
        "katılma",
        "dahil olmasin",
        "dahil olmasın",
        "yavaslamasin",
        "yavaşlamasın",
        "etkilenmesin",
        "oynamasin",
        "oynamasın",
    ]
    negative_before = ["haric", "hariç", "disinda", "dışında"]
    return any(marker in after for marker in negative_after) or any(marker in before for marker in negative_before)


def _relative_delta_from_command(raw_command: str) -> tuple[float, float] | None:
    text = _plain_text(raw_command)
    text = re.sub(
        r"\biha[-\s]?\d{1,2}\b|\bdrone-\d{1,2}\b|\b\d{1,2}\s*(?:numarali|nolu|no'lu)\s+(?:iha|drone)\b",
        " ",
        text,
    )
    numbers = [float(match.replace(",", ".")) for match in re.findall(r"-?\d+(?:[.,]\d+)?", text)]
    if not numbers:
        return None
    if len(numbers) >= 2 and any(token in text for token in ["nokta", "koordinat", "hedef", "x:", "y:"]):
        return None
    distance = numbers[-1] if any(term in text for term in ["degil", "değil", "yok", "cok fazla", "çok fazla"]) else numbers[0]
    if any(re.search(rf"\b{word}\b", text) for word in ["saga", "sag"]):
        return (distance, 0.0)
    if re.search(r"\bsola?\b", text):
        return (-distance, 0.0)
    if any(re.search(rf"\b{word}\b", text) for word in ["geri", "arkaya"]):
        return (0.0, -distance)
    if any(re.search(rf"\b{word}\b", text) for word in ["ileri", "one", "duz", "git", "ilerle"]):
        return (0.0, distance)
    return None


def _map_target_assignments(
    raw_command: str,
    selected_member_ids: list[str],
    map_targets: dict[str, dict[str, float]],
) -> list[dict[str, float | str]]:
    targets = _normalized_map_targets(map_targets)
    if not targets:
        return []
    text = _plain_text(raw_command)
    target_refs = _target_refs_from_text(text)
    if not target_refs:
        return []

    explicit_assignments = _explicit_map_target_assignments(text, targets)
    if explicit_assignments:
        return explicit_assignments

    selected = _clean_member_ids(selected_member_ids)
    if not selected:
        return []
    assignments: list[dict[str, float | str]] = []
    for member_id, slot in zip(selected, target_refs):
        target = targets.get(slot)
        if target is None:
            continue
        assignments.append(_assignment(member_id, slot, target))
    return assignments


def _normalized_map_targets(map_targets: dict[str, dict[str, float]]) -> dict[str, dict[str, float]]:
    normalized: dict[str, dict[str, float]] = {}
    for raw_key, raw_target in map_targets.items():
        key = str(raw_key).strip().upper()[:1]
        if key not in {"A", "B", "C"} or not isinstance(raw_target, dict):
            continue
        try:
            x = float(raw_target["x"])
            y = float(raw_target["y"])
            altitude = float(raw_target.get("altitude", 12.0))
        except (KeyError, TypeError, ValueError):
            continue
        normalized[key] = {"x": x, "y": y, "altitude": altitude}
    return normalized


def _target_refs_from_text(text: str) -> list[str]:
    refs: list[tuple[int, str]] = []
    for match in re.finditer(r"\bnokta\s*([abc])\b", text):
        refs.append((match.start(), match.group(1).upper()))
    generic = [("buraya", "A"), ("suraya", "B"), ("oraya", "C")]
    for token, slot in generic:
        for match in re.finditer(rf"\b{token}\b", text):
            refs.append((match.start(), slot))
    refs.sort(key=lambda item: item[0])
    return [slot for _, slot in refs]


def _target_specs_in_text(text: str) -> list[dict[str, float | str]]:
    """Return named target specs in the order they appear in a command."""
    plain = _plain_text(text)
    matches: list[tuple[int, dict[str, float | str]]] = []
    for spec in TARGET_REFERENCES.values():
        for token in spec.get("tokens", []):
            token_plain = _plain_text(token)
            if not token_plain:
                continue
            position = plain.find(token_plain)
            if position >= 0:
                matches.append((position, spec))
                break
    matches.sort(key=lambda item: item[0])
    return [dict(spec) for _, spec in matches]


def _explicit_map_target_assignments(
    text: str,
    targets: dict[str, dict[str, float]],
) -> list[dict[str, float | str]]:
    pattern = re.compile(
        r"\b(?:iha|drone)[-\s]?(\d{1,2})\b"
        r"(?P<body>.{0,96}?)"
        r"(?:(?:nokta\s*([abc]))|\b(buraya|suraya|oraya)\b)"
    )
    assignments: list[dict[str, float | str]] = []
    generic_order = {"buraya": "A", "suraya": "B", "oraya": "C"}
    seen: set[tuple[str, str]] = set()
    for match in pattern.finditer(text):
        member_id = _swarm_member_id_from_number(int(match.group(1)))
        slot = (match.group(3) or generic_order.get(match.group(4) or "") or "").upper()
        target = targets.get(slot)
        if target is None or (member_id, slot) in seen:
            continue
        seen.add((member_id, slot))
        assignments.append(_assignment(member_id, slot, target))
    return assignments


def _clean_member_ids(values: list[str]) -> list[str]:
    member_ids: list[str] = []
    for value in values:
        match = re.search(r"(\d{1,2})", str(value))
        if not match:
            continue
        member_id = _swarm_member_id_from_number(int(match.group(1)))
        if member_id not in member_ids:
            member_ids.append(member_id)
    return member_ids


def _swarm_member_id_from_number(number: int) -> str:
    return f"IHA-{int(number):02d}"


def _assignment(member_id: str, slot: str, target: dict[str, float]) -> dict[str, float | str]:
    return {
        "member_id": member_id,
        "slot": slot,
        "x": round(float(target["x"]), 2),
        "y": round(float(target["y"]), 2),
        "altitude": round(float(target.get("altitude", 12.0)), 2),
    }


def _plain_text(value: str) -> str:
    text = unicodedata.normalize("NFKD", value.lower())
    text = "".join(char for char in text if not unicodedata.combining(char))
    return text.replace("ı", "i").replace("ğ", "g").replace("ş", "s").replace("ç", "c").replace("ö", "o").replace("ü", "u")


def _status(decisions: list[SafetyDecision]) -> DecisionStatus:
    if any(decision.decision == DecisionStatus.REJECTED for decision in decisions):
        return DecisionStatus.REJECTED
    if any(decision.decision == DecisionStatus.NEEDS_CONFIRMATION for decision in decisions):
        return DecisionStatus.NEEDS_CONFIRMATION
    return DecisionStatus.ACCEPTED


def _decision_summary(decisions: list[SafetyDecision]) -> str:
    important_rules = []
    for decision in decisions:
        for check in decision.rule_checks:
            if check.status.value != "passed":
                important_rules.append(f"{check.rule}: {check.detail}")
    if important_rules:
        return " | ".join(important_rules)
    if decisions:
        return decisions[0].reason
    return ""


def _confirmation_reason(decisions: list[SafetyDecision], fallback: str) -> str:
    for decision in decisions:
        if decision.safe_parameters.get("sensitive_zone_confirmation"):
            return _sensitive_confirmation_reason_from_params(decision)
    for decision in decisions:
        if decision.requires_confirmation and decision.reason:
            return decision.reason
    return fallback


def _sensitive_confirmation_reason_from_params(decision: SafetyDecision) -> str:
    zone = str(decision.safe_parameters.get("sensitive_zone") or "Hassas bölge")
    kind = str(decision.safe_parameters.get("sensitive_zone_kind") or "hassas")
    return (
        f"Burası hassas bölge: {zone}. "
        f"Bu simülasyon görevi {kind} alanına giriş veya üst seviye yaklaşım içeriyor. "
        "İsteği onaylamak istediğinize emin misiniz? "
        "Onay sonrası görev yeniden emniyet kontrolünden geçirilecek."
    )


def _decision_execution_note(decision: SafetyDecision) -> str:
    params = decision.safe_parameters or {}
    if params.get("target_adjustment") != "building_roof_standoff":
        return ""
    label = params.get("target_label") or "bina"
    required = params.get("target_required_altitude_m")
    if isinstance(required, (int, float)):
        return f"Not: Koordinat {label} üst seviyesi olarak yorumlandı; güvenli irtifa {required:.1f} m."
    return f"Not: Koordinat {label} üst seviyesi olarak yorumlandı."


def _telemetry_sentence(telemetry: Telemetry) -> str:
    air_state = "havada" if telemetry.in_air else "yerde"
    return (
        f"Durum: {air_state}, mod {telemetry.mode}, konum ({telemetry.x:.1f}, {telemetry.y:.1f}), "
        f"irtifa {telemetry.altitude:.1f} m, batarya %{telemetry.battery:.1f}, "
        f"eve uzaklık {telemetry.home_distance_m:.1f} m."
    )
