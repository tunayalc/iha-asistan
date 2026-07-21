from __future__ import annotations

from pathlib import Path
from tempfile import gettempdir
from typing import Any

from .config import AppConfig
from .contract import SafetyContract
from .mission_analysis import classify_synthetic_risk, estimate_energy, projected_after, summarize_route
from .models import (
    Action,
    CommandIntent,
    DecisionStatus,
    MissionStep,
    ReplayResult,
    SafetyDecision,
    SwarmDecision,
    SwarmState,
    Telemetry,
)
from .safety import SafetyValidator
from .swarm import SwarmController, is_swarm_action, swarm_decision_risk


class _ReplayConfig:
    safety_contract_path = None
    safety_profile = "strict_demo"
    # Replays must rebuild the same anonymous district geometry used by the
    # validator; obstacle analysis depends on these world selectors.
    world_mode = "synthetic"
    world_profile = "compact_district"


def replay_certificate(certificate: dict[str, Any], active_contract: SafetyContract | None = None) -> ReplayResult:
    certificate_id = str(certificate.get("certificate_id") or "unknown")
    historical_contract = SafetyContract.model_validate(certificate["safety_contract"]["snapshot"])
    intent = CommandIntent.model_validate(certificate["command"]["intent"])
    before = Telemetry.model_validate(certificate["telemetry"]["before"])
    swarm_before = _swarm_before_from_certificate(certificate)
    skip_confirmation = certificate.get("command", {}).get("status") == DecisionStatus.ACCEPTED.value

    decisions, after, replayed_swarm = _replay_with_contract(
        intent,
        before,
        historical_contract,
        swarm_before,
        skip_confirmation=skip_confirmation,
    )
    replayed = _replay_summary(intent, before, historical_contract, decisions, after, replayed_swarm)
    original = _original_summary(certificate)
    differences = _differences(original, replayed)

    current_contract_match: bool | None = None
    current_contract_differences: list[str] = []
    if active_contract is not None:
        current_decisions, current_after, current_swarm = _replay_with_contract(
            intent,
            before,
            active_contract,
            swarm_before,
            skip_confirmation=skip_confirmation,
        )
        current_replayed = _replay_summary(intent, before, active_contract, current_decisions, current_after, current_swarm)
        current_contract_differences = _differences(original, current_replayed)
        current_contract_match = not current_contract_differences
        replayed["current_contract"] = current_replayed

    return ReplayResult(
        certificate_id=certificate_id,
        match=not differences,
        historical_match=not differences,
        current_contract_match=current_contract_match,
        rule_match=_semantic_rules(original["rules"]) == _semantic_rules(replayed["rules"]),
        telemetry_match=original["after"] == replayed["after"],
        differences=differences,
        current_contract_differences=current_contract_differences,
        original=original,
        replayed=replayed,
        fidelity_metrics=_replay_fidelity_metrics(original, replayed),
    )


def _replay_with_contract(
    intent: CommandIntent,
    before: Telemetry,
    contract: SafetyContract,
    swarm_before: SwarmState | None,
    *,
    skip_confirmation: bool,
) -> tuple[list[SafetyDecision], Telemetry, SwarmState | None]:
    validator = SafetyValidator(_ReplayConfig())  # type: ignore[arg-type]
    validator.contract = contract
    return _replay_decisions(
        intent,
        before,
        validator,
        contract,
        swarm_before,
        skip_confirmation=skip_confirmation,
    )


def _replay_decisions(
    intent: CommandIntent,
    before: Telemetry,
    validator: SafetyValidator,
    contract: SafetyContract,
    swarm_before: SwarmState | None,
    *,
    skip_confirmation: bool,
) -> tuple[list[SafetyDecision], Telemetry, SwarmState | None]:
    if is_swarm_action(intent.action):
        decision, swarm_after = _replay_swarm_intent(intent, contract, swarm_before)
        return [_swarm_to_safety_decision(decision)], before, swarm_after
    if intent.action == Action.MISSION_PLAN:
        return _replay_mission(
            intent,
            before,
            validator,
            contract,
            swarm_before,
            skip_confirmation=skip_confirmation,
        )
    decision = validator.evaluate(intent, before, skip_confirmation=skip_confirmation)
    if decision.allowed and not decision.requires_confirmation:
        return [decision], projected_after(intent, before), None
    return [decision], before, None


def _replay_mission(
    intent: CommandIntent,
    before: Telemetry,
    validator: SafetyValidator,
    contract: SafetyContract,
    swarm_before: SwarmState | None,
    *,
    skip_confirmation: bool,
) -> tuple[list[SafetyDecision], Telemetry, SwarmState | None]:
    current = before.model_copy(deep=True)
    swarm_current = swarm_before.model_copy(deep=True) if swarm_before is not None else None
    decisions: list[SafetyDecision] = []
    last_swarm_decision: SwarmDecision | None = None
    for step in intent.steps:
        step_intent = _intent_from_step(step)
        if is_swarm_action(step.action):
            last_swarm_decision, swarm_current = _replay_swarm_intent(step_intent, contract, swarm_current)
            decisions.append(_swarm_to_safety_decision(last_swarm_decision))
            if not last_swarm_decision.accepted:
                return decisions, before, None
            continue
        decision = validator.evaluate(step, current, skip_confirmation=True)
        decisions.append(decision)
        if not decision.allowed:
            return decisions, before, None
        current = projected_after(step_intent, current)
    mission_decision = validator.evaluate(intent, before, skip_confirmation=skip_confirmation)
    decisions = [mission_decision, *decisions]
    if mission_decision.allowed and not mission_decision.requires_confirmation:
        if swarm_current is not None and last_swarm_decision is not None:
            swarm_current.last_decision = last_swarm_decision
        return decisions, current, swarm_current
    return decisions, before, None


def _replay_swarm_intent(
    intent: CommandIntent,
    contract: SafetyContract,
    swarm_before: SwarmState | None,
) -> tuple[SwarmDecision, SwarmState | None]:
    if swarm_before is None:
        decision = SwarmDecision(
            accepted=False,
            status=DecisionStatus.REJECTED,
            reason="Sürü replay için sertifikada swarm.before snapshot bulunamadı.",
        )
        return decision, None
    controller = SwarmController(_swarm_replay_config(swarm_before), contract)
    projected, decision, _ = controller.evaluate_projected(intent, swarm_before.model_copy(deep=True))
    if decision.accepted:
        projected.last_decision = decision
    return decision, projected


def _swarm_replay_config(state: SwarmState) -> AppConfig:
    return AppConfig(
        data_dir=Path(gettempdir()) / "iha_replay_unused",
        openai_model="replay",
        max_altitude_m=120,
        max_distance_m=500,
        low_battery_percent=20,
        critical_battery_percent=10,
        swarm_size=state.size,
        swarm_seed=state.seed,
        swarm_profile=state.profile,
    )


def _swarm_before_from_certificate(certificate: dict[str, Any]) -> SwarmState | None:
    swarm = certificate.get("swarm") or {}
    payload = swarm.get("before") or swarm.get("state")
    return SwarmState.model_validate(payload) if payload else None


def _original_summary(certificate: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": certificate.get("command", {}).get("status"),
        "after": certificate.get("telemetry", {}).get("after"),
        "rules": [item.get("rule") for item in certificate.get("rule_checks", [])],
        "synthetic_risk": (certificate.get("risk", {}).get("synthetic") or {}).get("risk_class"),
        "swarm_state": (certificate.get("swarm") or {}).get("state"),
        "fidelity": certificate.get("fidelity_metrics") or {},
    }


def _replay_summary(
    intent: CommandIntent,
    before: Telemetry,
    contract: SafetyContract,
    decisions: list[SafetyDecision],
    after: Telemetry,
    swarm_state: SwarmState | None,
) -> dict[str, Any]:
    status = _status(decisions)
    rules = [check.rule for decision in decisions for check in decision.rule_checks]
    energy = estimate_energy(intent, before, contract)
    route = summarize_route(intent, before)
    synthetic = classify_synthetic_risk(decisions, energy, route, intent)
    return {
        "status": status.value,
        "after": after.model_dump(mode="json"),
        "rules": rules,
        "synthetic_risk": synthetic.risk_class.value,
        "swarm_state": swarm_state.model_dump(mode="json") if swarm_state else None,
        "fidelity": {
            "energy_projected_battery": round(energy.projected_battery, 3),
            "route_distance_m": round(route.distance_m, 3),
            "rule_count": len(rules),
            "event_order_head": [event.id for event in (swarm_state.events if swarm_state else [])[:8]],
            "leader_id": swarm_state.leader_id if swarm_state else None,
        },
    }


def _replay_fidelity_metrics(original: dict[str, Any], replayed: dict[str, Any]) -> dict[str, Any]:
    original_fidelity = original.get("fidelity") or {}
    replay_fidelity = replayed.get("fidelity") or {}
    original_after = original.get("after") or {}
    replay_after = replayed.get("after") or {}
    original_swarm = original.get("swarm_state") or {}
    replay_swarm = replayed.get("swarm_state") or {}
    return {
        "telemetry_match": original_after == replay_after,
        "swarm_match": original_swarm == replay_swarm,
        "rule_count_delta": int(replay_fidelity.get("rule_count") or 0) - int(original_fidelity.get("rule_count") or 0),
        "semantic_rule_match": _semantic_rules(original.get("rules") or []) == _semantic_rules(replayed.get("rules") or []),
        "route_distance_m": replay_fidelity.get("route_distance_m"),
        "energy_projected_battery": replay_fidelity.get("energy_projected_battery"),
        "leader_match": (original_fidelity.get("leader_id") == replay_fidelity.get("leader_id")),
        "event_order_match": (original_fidelity.get("event_order_head") == replay_fidelity.get("event_order_head")),
    }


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
        target_sector=step.target_sector,
        spacing_m=step.spacing_m,
        boid_ticks=step.boid_ticks,
        route_policy=step.route_policy,
        target_ref=step.target_ref,
        reason=step.note,
    )


def _swarm_to_safety_decision(decision: SwarmDecision) -> SafetyDecision:
    risk_score, risk_level = swarm_decision_risk(decision)
    return SafetyDecision(
        allowed=decision.accepted,
        decision=decision.status,
        reason=decision.reason,
        risk_score=risk_score,
        risk_level=risk_level,
        rule_checks=decision.rule_checks,
    )


def _status(decisions: list[SafetyDecision]) -> DecisionStatus:
    if any(decision.decision == DecisionStatus.REJECTED for decision in decisions):
        return DecisionStatus.REJECTED
    if any(decision.decision == DecisionStatus.NEEDS_CONFIRMATION for decision in decisions):
        return DecisionStatus.NEEDS_CONFIRMATION
    return DecisionStatus.ACCEPTED


def _differences(original: dict[str, Any], replayed: dict[str, Any]) -> list[str]:
    differences: list[str] = []
    keys = ["status", "after"]
    if original.get("synthetic_risk") is not None:
        keys.append("synthetic_risk")
    if original.get("swarm_state") is not None:
        keys.append("swarm_state")
    for key in keys:
        if original.get(key) != replayed.get(key):
            differences.append(key)
    if _semantic_rules(original.get("rules") or []) != _semantic_rules(replayed.get("rules") or []):
        differences.append("rules")
    return differences


def _semantic_rules(rules: list[str]) -> tuple[str, ...]:
    """Compare durable policy coverage, not repeated route-repair trace entries.

    A certificate persists the repaired intent. Replaying it validates the same
    target at its already-safe altitude, so the transient repair trace and
    duplicated pre-repair checks must not cause a false replay mismatch.
    """
    ignored = {"obstacle.auto_clearance"}
    return tuple(sorted({str(rule) for rule in rules if str(rule) not in ignored}))
