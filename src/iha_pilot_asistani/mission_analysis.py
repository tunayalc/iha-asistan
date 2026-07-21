from __future__ import annotations

import math

from .contract import SafetyContract
from .models import (
    Action,
    CommandIntent,
    DecisionStatus,
    EnergyEstimate,
    EnergyFeasibility,
    MissionStep,
    RouteSummary,
    RuleStatus,
    SafetyDecision,
    SyntheticRisk,
    SyntheticRiskClass,
    Telemetry,
)


def estimate_energy(
    intent: CommandIntent,
    telemetry: Telemetry,
    contract: SafetyContract,
) -> EnergyEstimate:
    cost = round(_intent_cost(intent, telemetry), 2)
    projected = round(max(0.0, telemetry.battery - cost), 2)
    margin = round(projected - contract.battery.rtl_threshold, 2)
    if projected <= contract.battery.critical_land:
        feasibility = EnergyFeasibility.CRITICAL
        detail = "Projeksiyon kritik iniş eşiğinin altında."
    elif projected < contract.battery.rtl_threshold:
        feasibility = EnergyFeasibility.INSUFFICIENT
        detail = "Projeksiyon eve dönüş eşiğinin altında."
    elif margin < 10:
        feasibility = EnergyFeasibility.MARGINAL
        detail = "Enerji marjı dar; operatör dikkatli olmalı."
    else:
        feasibility = EnergyFeasibility.SUFFICIENT
        detail = "Enerji marjı görev için yeterli."
    return EnergyEstimate(
        estimated_battery_cost=cost,
        projected_battery=projected,
        battery_margin=margin,
        feasibility=feasibility,
        detail=detail,
    )


def summarize_route(intent: CommandIntent, telemetry: Telemetry) -> RouteSummary:
    return summarize_route_with_decisions(intent, telemetry, None)


def summarize_route_with_decisions(
    intent: CommandIntent,
    telemetry: Telemetry,
    decisions: list[SafetyDecision] | None,
) -> RouteSummary:
    obstacle_evidence = [
        evidence
        for decision in decisions or []
        for evidence in decision.obstacle_evidence
    ]
    if intent.action == Action.GO_TO:
        legs = _go_to_legs_from_decision(telemetry, intent.x, intent.y, intent.target_altitude, _decision_for_go_to(decisions))
        if legs:
            _attach_obstacle_to_leg(legs[0], obstacle_evidence)
        return RouteSummary(type="single_leg", distance_m=round(sum(float(leg["distance_m"]) for leg in legs), 2), legs=legs)
    if intent.action == Action.MISSION_PLAN:
        current = telemetry.model_copy(deep=True)
        legs: list[dict] = []
        evidence_index = 0
        for index, step in enumerate(intent.steps, start=1):
            if step.action == Action.GO_TO:
                step_decision = _decision_for_step(decisions, step, index)
                step_legs = _go_to_legs_from_decision(current, step.x, step.y, step.target_altitude, step_decision)
                if evidence_index < len(obstacle_evidence):
                    _attach_obstacle_to_leg(step_legs[0], [obstacle_evidence[evidence_index]])
                    evidence_index += 1
                for leg in step_legs:
                    leg["step_index"] = index
                legs.extend(step_legs)
                _apply_step_projection(current, step)
            elif step.action == Action.RETURN_TO_HOME:
                leg = _return_home_leg(current)
                leg["step_index"] = index
                legs.append(leg)
                _apply_step_projection(current, step)
            else:
                _apply_step_projection(current, step)
        return RouteSummary(
            type="mission_plan" if legs else "none",
            distance_m=round(sum(float(leg["distance_m"]) for leg in legs), 2),
            legs=legs,
        )
    if intent.action == Action.RETURN_TO_HOME:
        leg = _return_home_leg(telemetry)
        return RouteSummary(type="return_to_home", distance_m=leg["distance_m"], legs=[leg])
    return RouteSummary()


def classify_synthetic_risk(
    decisions: list[SafetyDecision],
    energy: EnergyEstimate,
    route: RouteSummary,
    intent: CommandIntent,
) -> SyntheticRisk:
    reasons: list[str] = []
    score = max((decision.risk_score for decision in decisions), default=0.05)
    status = _status(decisions)
    if status == DecisionStatus.REJECTED:
        reasons.append("Sözleşme kararı görevi engelledi.")
        return SyntheticRisk(risk_class=SyntheticRiskClass.BLOCKED, score=max(score, 0.9), reasons=reasons)
    if status == DecisionStatus.NEEDS_CONFIRMATION:
        reasons.append("Kritik görev insan onayı gerektiriyor.")
        score = max(score, 0.48)
    if energy.feasibility == EnergyFeasibility.CRITICAL:
        reasons.append("Enerji projeksiyonu kritik seviyede.")
        score = max(score, 0.88)
    elif energy.feasibility == EnergyFeasibility.INSUFFICIENT:
        reasons.append("Enerji projeksiyonu yetersiz.")
        score = max(score, 0.78)
    elif energy.feasibility == EnergyFeasibility.MARGINAL:
        reasons.append("Enerji marjı dar.")
        score = max(score, 0.55)
    if route.distance_m >= 80:
        reasons.append("Görev mesafesi saha için uzun.")
        score = max(score, 0.58)
    if intent.action == Action.MISSION_PLAN:
        reasons.append("Çok adımlı görev planı.")
        score = max(score, 0.5)
    if any(
        check.status != RuleStatus.PASSED and "no_fly_zone" in check.rule
        for decision in decisions
        for check in decision.rule_checks
    ):
        reasons.append("Yasak bölge kuralı görev riskini yükseltti.")
        score = max(score, 0.82)
    if score >= 0.85:
        risk_class = SyntheticRiskClass.HIGH
    elif score >= 0.45:
        risk_class = SyntheticRiskClass.MEDIUM
    else:
        risk_class = SyntheticRiskClass.LOW
    if not reasons:
        reasons.append("Saha limitleri içinde düşük riskli görev.")
    return SyntheticRisk(risk_class=risk_class, score=round(score, 2), reasons=reasons)


def projected_after(intent: CommandIntent, telemetry: Telemetry) -> Telemetry:
    projected = telemetry.model_copy(deep=True)
    if intent.action == Action.MISSION_PLAN:
        for step in intent.steps:
            _apply_step_projection(projected, step)
    else:
        _apply_action_projection(projected, intent.action, intent.target_altitude, intent.x, intent.y)
    _refresh_home_distance(projected)
    return projected


def _intent_cost(intent: CommandIntent, telemetry: Telemetry) -> float:
    current = telemetry.model_copy(deep=True)
    if intent.action == Action.MISSION_PLAN:
        total = 0.0
        for step in intent.steps:
            total += _action_cost(current, step.action, step.target_altitude, step.x, step.y)
            _apply_step_projection(current, step)
        return total
    return _action_cost(current, intent.action, intent.target_altitude, intent.x, intent.y)


def _action_cost(
    telemetry: Telemetry,
    action: Action,
    target_altitude: float | None,
    x: float | None,
    y: float | None,
) -> float:
    if action == Action.TAKEOFF and target_altitude is not None:
        return 1.5 + target_altitude * 0.02
    if action == Action.LAND:
        return 1.0
    if action == Action.RETURN_TO_HOME:
        return 1.0 + _distance(telemetry.x, telemetry.y, telemetry.home_x, telemetry.home_y) * 0.01
    if action == Action.GO_TO and x is not None and y is not None and target_altitude is not None:
        return 1.0 + _distance(telemetry.x, telemetry.y, x, y) * 0.015 + target_altitude * 0.01
    return 0.0


def _apply_step_projection(telemetry: Telemetry, step: MissionStep) -> None:
    _apply_action_projection(telemetry, step.action, step.target_altitude, step.x, step.y)


def _apply_action_projection(
    telemetry: Telemetry,
    action: Action,
    target_altitude: float | None,
    x: float | None,
    y: float | None,
) -> None:
    cost = _action_cost(telemetry, action, target_altitude, x, y)
    if action == Action.TAKEOFF and target_altitude is not None:
        telemetry.altitude = round(target_altitude, 2)
        telemetry.in_air = True
        telemetry.mode = "HOVER"
    elif action == Action.LAND:
        telemetry.altitude = 0.0
        telemetry.in_air = False
        telemetry.mode = "LANDED"
        telemetry.target_x = None
        telemetry.target_y = None
    elif action == Action.RETURN_TO_HOME:
        telemetry.x = telemetry.home_x
        telemetry.y = telemetry.home_y
        telemetry.target_x = telemetry.home_x
        telemetry.target_y = telemetry.home_y
        telemetry.mode = "RTH" if telemetry.in_air else "LANDED"
    elif action == Action.GO_TO and x is not None and y is not None and target_altitude is not None:
        telemetry.x = round(x, 2)
        telemetry.y = round(y, 2)
        telemetry.altitude = round(target_altitude, 2)
        telemetry.in_air = target_altitude > 0
        telemetry.mode = "CRUISE" if telemetry.in_air else "LANDED"
        telemetry.target_x = round(x, 2)
        telemetry.target_y = round(y, 2)
    telemetry.battery = round(max(0.0, telemetry.battery - cost), 2)
    _refresh_home_distance(telemetry)


def _go_to_leg(
    telemetry: Telemetry,
    x: float | None,
    y: float | None,
    altitude: float | None,
) -> dict:
    if x is None or y is None:
        return {
            "action": Action.GO_TO.value,
            "from": {"x": telemetry.x, "y": telemetry.y, "altitude": telemetry.altitude},
            "to": {"x": x, "y": y, "altitude": altitude},
            "distance_m": 0.0,
        }
    return {
        "action": Action.GO_TO.value,
        "from": {"x": telemetry.x, "y": telemetry.y, "altitude": telemetry.altitude},
        "to": {"x": x, "y": y, "altitude": altitude},
        "distance_m": round(_distance(telemetry.x, telemetry.y, x, y), 2),
    }


def _go_to_legs_from_decision(
    telemetry: Telemetry,
    x: float | None,
    y: float | None,
    altitude: float | None,
    decision: SafetyDecision | None,
) -> list[dict]:
    if x is None or y is None:
        return [_go_to_leg(telemetry, x, y, altitude)]
    params = decision.safe_parameters if decision else {}
    if isinstance(params, dict) and params.get("altitude") is not None:
        altitude = params.get("altitude")
    waypoints = params.get("waypoints") if isinstance(params, dict) else None
    if not waypoints:
        leg = _go_to_leg(telemetry, x, y, altitude)
        _attach_repair_metadata(leg, params)
        return [leg]
    current = telemetry.model_copy(deep=True)
    legs: list[dict] = []
    for waypoint in waypoints:
        wp_x = waypoint.get("x")
        wp_y = waypoint.get("y")
        wp_altitude = waypoint.get("altitude", altitude)
        leg = _go_to_leg(current, wp_x, wp_y, wp_altitude)
        leg["waypoint"] = True
        leg["reason"] = waypoint.get("reason")
        _attach_repair_metadata(leg, params)
        legs.append(leg)
        if wp_x is not None and wp_y is not None:
            current.x = float(wp_x)
            current.y = float(wp_y)
            current.altitude = float(wp_altitude or current.altitude)
    final_leg = _go_to_leg(current, x, y, altitude)
    final_leg["waypoint"] = False
    _attach_repair_metadata(final_leg, params)
    legs.append(final_leg)
    return legs


def _attach_repair_metadata(leg: dict, params: dict | None) -> None:
    if not isinstance(params, dict):
        return
    if params.get("route_repaired"):
        leg["repaired_by"] = params.get("repaired_by")
        leg["repair_reason"] = params.get("repair_reason")


def _decision_for_go_to(decisions: list[SafetyDecision] | None) -> SafetyDecision | None:
    for decision in decisions or []:
        params = decision.safe_parameters or {}
        if "x" in params and "y" in params:
            return decision
    return (decisions or [None])[-1]


def _decision_for_step(
    decisions: list[SafetyDecision] | None,
    step: MissionStep,
    step_index: int,
) -> SafetyDecision | None:
    del step
    step_decisions = [decision for decision in decisions or [] if decision.safe_parameters]
    if step_index - 1 < len(step_decisions):
        return step_decisions[step_index - 1]
    return _decision_for_go_to(decisions)


def _return_home_leg(telemetry: Telemetry) -> dict:
    return {
        "action": Action.RETURN_TO_HOME.value,
        "from": {"x": telemetry.x, "y": telemetry.y, "altitude": telemetry.altitude},
        "to": {"x": telemetry.home_x, "y": telemetry.home_y, "altitude": telemetry.altitude},
        "distance_m": round(_distance(telemetry.x, telemetry.y, telemetry.home_x, telemetry.home_y), 2),
    }


def _attach_obstacle_to_leg(leg: dict, evidence_items: list) -> None:
    evidence = next((item for item in evidence_items if item.rule.startswith("obstacle.")), None)
    if evidence is None:
        leg.setdefault("blocked_by", None)
        leg.setdefault("clearance_required_m", None)
        leg.setdefault("first_collision_point", None)
        return
    leg["blocked_by"] = {
        "id": evidence.obstacle_id,
        "label": evidence.label,
        "rule": evidence.rule,
        "height_m": evidence.height_m,
    }
    leg["clearance_required_m"] = evidence.required_altitude_m
    leg["first_collision_point"] = evidence.first_collision_point


def _status(decisions: list[SafetyDecision]) -> DecisionStatus:
    if any(decision.decision == DecisionStatus.REJECTED for decision in decisions):
        return DecisionStatus.REJECTED
    if any(decision.decision == DecisionStatus.NEEDS_CONFIRMATION for decision in decisions):
        return DecisionStatus.NEEDS_CONFIRMATION
    return DecisionStatus.ACCEPTED


def _refresh_home_distance(telemetry: Telemetry) -> None:
    telemetry.home_distance_m = round(_distance(telemetry.x, telemetry.y, telemetry.home_x, telemetry.home_y), 2)


def _distance(start_x: float, start_y: float, end_x: float, end_y: float) -> float:
    return math.hypot(end_x - start_x, end_y - start_y)
