from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .contract import SafetyContract
from .models import Action, CommandIntent, CommandResult, MissionStep, Telemetry


SCHEMA_VERSION = "1.1"


def contract_fingerprint(contract: SafetyContract) -> str:
    payload = json.dumps(contract.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
    return f"sha256:{hashlib.sha256(payload.encode('utf-8')).hexdigest()}"


def build_certificate(result: CommandResult, contract: SafetyContract) -> dict[str, Any]:
    rule_checks = [
        {
            "rule": check.rule,
            "status": check.status.value,
            "detail": check.detail,
        }
        for decision in result.decisions
        for check in decision.rule_checks
    ]
    decisions = [
        {
            "decision": decision.decision.value,
            "allowed": decision.allowed,
            "reason": decision.reason,
            "risk_score": decision.risk_score,
            "risk_level": decision.risk_level.value,
            "requires_confirmation": decision.requires_confirmation,
            "confirmation_id": decision.confirmation_id,
            "safe_alternative": decision.safe_alternative.model_dump(mode="json")
            if decision.safe_alternative
            else None,
        }
        for decision in result.decisions
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "certificate_id": _certificate_id(result),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "log_id": result.log_id,
        "command": {
            "raw": result.raw_command,
            "intent": result.intent.model_dump(mode="json"),
            "status": result.status.value,
            "response": result.response,
        },
        "safety_contract": {
            "profile": contract.profile,
            "hash": contract_fingerprint(contract),
            "snapshot": contract.model_dump(mode="json"),
        },
        "risk": {
            "score": result.risk_score,
            "level": result.risk_level.value,
            "summary": result.decision_summary,
            "synthetic": result.synthetic_risk.model_dump(mode="json") if result.synthetic_risk else None,
        },
        "energy_estimate": result.energy_estimate.model_dump(mode="json") if result.energy_estimate else None,
        "telemetry": {
            "before": result.before.model_dump(mode="json"),
            "after": result.after.model_dump(mode="json"),
        },
        "actor_scope": result.actor_scope.model_dump(mode="json"),
        "confirmation": {
            "required": result.status.value == "needs_confirmation",
            "confirmation_id": result.confirmation_id,
        },
        "rule_checks": rule_checks,
        "decisions": decisions,
        "route_summary": result.route_summary.model_dump(mode="json") if result.route_summary else None,
        "route_evidence": _route_evidence(result),
        "mission_dsl": result.mission_dsl,
        "mission_diff": result.mission_diff,
        "fidelity_metrics": result.fidelity_metrics,
        "swarm": {
            "before": result.swarm_before_state.model_dump(mode="json") if result.swarm_before_state else None,
            "state": result.swarm_state.model_dump(mode="json") if result.swarm_state else None,
            "decision": result.swarm_decision.model_dump(mode="json") if result.swarm_decision else None,
        },
    }


def write_certificate(directory: Path, result: CommandResult, contract: SafetyContract) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    certificate = build_certificate(result, contract)
    path = directory / f"{certificate['certificate_id']}.json"
    path.write_text(json.dumps(certificate, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _certificate_id(result: CommandResult) -> str:
    action = _slug(result.intent.action.value if result.intent else "unknown") or "unknown"
    status = result.status.value
    short_log = _slug(result.log_id)[:16] or "pending"
    return f"gorev-guvenlik-sertifikasi-{status}-{action}-{short_log}"


def _slug(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "-", value).strip("-").lower()


def _route_evidence(result: CommandResult) -> dict[str, Any]:
    intent = result.intent
    if intent.action == Action.GO_TO:
        return {
            "type": "single_leg",
            "legs": [_leg_from_intent(result.before, intent)],
        }
    if intent.action == Action.MISSION_PLAN:
        return {
            "type": "mission_plan",
            "legs": _mission_legs(result.before, intent.steps),
        }
    return {"type": "none", "legs": []}


def _mission_legs(start: Telemetry, steps: list[MissionStep]) -> list[dict[str, Any]]:
    current = start
    legs: list[dict[str, Any]] = []
    for index, step in enumerate(steps, start=1):
        if step.action == Action.GO_TO:
            leg = _leg_from_step(current, step)
            leg["step_index"] = index
            legs.append(leg)
            current = current.model_copy(
                update={
                    "x": step.x if step.x is not None else current.x,
                    "y": step.y if step.y is not None else current.y,
                    "altitude": step.target_altitude
                    if step.target_altitude is not None
                    else current.altitude,
                }
            )
        elif step.action == Action.RETURN_TO_HOME:
            legs.append(
                {
                    "step_index": index,
                    "action": step.action.value,
                    "from": {"x": current.x, "y": current.y, "altitude": current.altitude},
                    "to": {"x": current.home_x, "y": current.home_y, "altitude": current.altitude},
                    "samples": _samples(current.x, current.y, current.home_x, current.home_y),
                }
            )
            current = current.model_copy(update={"x": current.home_x, "y": current.home_y})
    return legs


def _leg_from_intent(start: Telemetry, intent: CommandIntent) -> dict[str, Any]:
    return {
        "action": intent.action.value,
        "from": {"x": start.x, "y": start.y, "altitude": start.altitude},
        "to": {"x": intent.x, "y": intent.y, "altitude": intent.target_altitude},
        "speed_mps": intent.speed_mps,
        "samples": _samples(start.x, start.y, intent.x, intent.y),
    }


def _leg_from_step(start: Telemetry, step: MissionStep) -> dict[str, Any]:
    return {
        "action": step.action.value,
        "from": {"x": start.x, "y": start.y, "altitude": start.altitude},
        "to": {"x": step.x, "y": step.y, "altitude": step.target_altitude},
        "speed_mps": step.speed_mps,
        "samples": _samples(start.x, start.y, step.x, step.y),
    }


def _samples(
    start_x: float,
    start_y: float,
    target_x: float | None,
    target_y: float | None,
) -> list[dict[str, float]]:
    if target_x is None or target_y is None:
        return []
    return [
        {"x": round(start_x, 3), "y": round(start_y, 3)},
        {"x": round((start_x + target_x) / 2, 3), "y": round((start_y + target_y) / 2, 3)},
        {"x": round(target_x, 3), "y": round(target_y, 3)},
    ]
