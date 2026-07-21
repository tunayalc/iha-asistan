from __future__ import annotations

import json
import math
import random
from pathlib import Path
from uuid import uuid4

from .config import AppConfig
from .contract import SafetyContract
from .defaults import DEFAULT_HOME_X, DEFAULT_HOME_Y
from .models import (
    Action,
    CommandIntent,
    DecisionStatus,
    FormationState,
    FormationType,
    LeaderProfile,
    LeaderStrategy,
    PayloadCapability,
    PayloadProfile,
    PayloadTaskType,
    RiskLevel,
    RuleCheck,
    RuleStatus,
    SwarmDecision,
    SwarmEvent,
    SwarmEventType,
    SwarmMember,
    SwarmState,
)


MIN_SWARM_SIZE = 1
MAX_SWARM_SIZE = 24
DEFAULT_SPACING_M = 18.0
DEFAULT_BOID_TICKS = 8
MAX_BOID_TICKS = 60
RETURN_HOME_RESERVE_PERCENT = 2.0
BOID_OBSTACLES = [
    {"id": "mast-1", "type": "circle", "x": -28.0, "y": 12.0, "radius": 8.0},
    {"id": "tower-2", "type": "circle", "x": 8.0, "y": 62.0, "radius": 11.0},
    {"id": "ridge-1", "type": "circle", "x": -42.0, "y": -7.0, "radius": 16.0},
]


class SwarmStore:
    def __init__(self, path: Path, config: AppConfig) -> None:
        self.path = path
        self.config = config

    def load(self) -> SwarmState:
        if not self.path.exists():
            return build_default_swarm(
                size=self.config.swarm_size,
                seed=self.config.swarm_seed,
                profile=self.config.swarm_profile,
            )
        data = json.loads(self.path.read_text(encoding="utf-8"))
        state = SwarmState.model_validate(data)
        if _is_legacy_airborne_origin_swarm(state):
            state = build_default_swarm(
                size=self.config.swarm_size,
                seed=self.config.swarm_seed,
                profile=self.config.swarm_profile,
            )
            self.save(state)
            return state
        _ensure_payload_profiles(state)
        _ensure_motion_vectors(state)
        return state

    def save(self, state: SwarmState) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(self.path, json.dumps(state.model_dump(mode="json"), ensure_ascii=False, indent=2))

    def reset(self, size: int | None = None) -> SwarmState:
        state = build_default_swarm(
            size=size or self.config.swarm_size,
            seed=self.config.swarm_seed,
            profile=self.config.swarm_profile,
        )
        self.save(state)
        return state


class SwarmController:
    def __init__(self, config: AppConfig, contract: SafetyContract) -> None:
        self.config = config
        self.contract = contract
        self.store = SwarmStore(config.swarm_state_file, config)

    def state(self) -> SwarmState:
        return self.store.load()

    def reset(self, size: int | None = None) -> SwarmState:
        state = self.store.reset(size=size)
        state.last_decision = SwarmDecision(
            accepted=True,
            reason=f"Sürü {state.size} İHA ile araştırma profiline sıfırlandı.",
            leader_id=state.leader_id,
        )
        self.store.save(state)
        return state

    def preview(self, intent: CommandIntent) -> tuple[SwarmState, SwarmDecision, str]:
        state = self.store.load().model_copy(deep=True)
        projected, decision, response = self._evaluate(intent, state)
        return projected, decision, f"Ön izleme: {response}"

    def apply(self, intent: CommandIntent) -> tuple[SwarmState, SwarmDecision, str]:
        state = self.store.load().model_copy(deep=True)
        projected, decision, response = self._evaluate(intent, state.model_copy(deep=True))
        if decision.accepted:
            projected.last_decision = decision
            self.store.save(projected)
            return projected, decision, response
        return state, decision, response

    def evaluate_projected(self, intent: CommandIntent, state: SwarmState) -> tuple[SwarmState, SwarmDecision, str]:
        projected = state.model_copy(deep=True)
        return self._evaluate(intent, projected)

    def commit_projected(self, state: SwarmState, decision: SwarmDecision | None = None) -> SwarmState:
        projected = state.model_copy(deep=True)
        if decision is not None:
            projected.last_decision = decision
        self.store.save(projected)
        return self.store.load()

    def _evaluate(self, intent: CommandIntent, state: SwarmState) -> tuple[SwarmState, SwarmDecision, str]:
        if intent.action == Action.SWARM_STATUS:
            decision = SwarmDecision(
                accepted=True,
                reason="Sürü telemetrisi ve liderlik durumu raporlandı.",
                leader_id=state.leader_id,
                rule_checks=[_pass("swarm.status.available", "Sürü state dosyası okunabilir.")],
            )
            return state, decision, _swarm_status_sentence(state)

        if intent.action == Action.SWARM_GROUP_DETACH:
            decision = SwarmDecision(
                accepted=True,
                reason="Alt takımın üst ekip bağının güncellenmesi doğrulandı.",
                leader_id=state.leader_id,
                affected_member_ids=list(intent.target_member_ids),
                rule_checks=[
                    _pass("swarm.group.detach.scope", "Yalnız belirtilen alt takımın hiyerarşi bağı güncellenecek."),
                    _pass("swarm.group.detach.preserve", "Araç telemetrisi, payload ve global ana lider korunacak."),
                ],
            )
            return state, decision, "Alt takımın üst ekipten ayrılması doğrulandı."

        if intent.action == Action.SWARM_INIT:
            size = _clamp_size(intent.swarm_size or self.config.swarm_size)
            state = build_default_swarm(size=size, seed=self.config.swarm_seed, profile=self.config.swarm_profile)
            if intent.formation:
                state.formation = state.formation.model_copy(update={"type": intent.formation})
                _apply_formation(state)
            decision = SwarmDecision(
                accepted=True,
                reason=f"Dinamik araştırma sürüsü {state.size} İHA ile kuruldu.",
                leader_id=state.leader_id,
                rule_checks=[
                    _pass("swarm.size.bounds", f"Sürü boyutu {MIN_SWARM_SIZE}-{MAX_SWARM_SIZE} aralığında."),
                    *_formation_rule_checks(state, self.contract),
                ],
            )
            return state, decision, f"{state.size} İHA'lı sürü kuruldu. Lider {state.leader_id}, formasyon {state.formation.type.value}."

        if intent.action == Action.SWARM_SET_LEADER:
            strategy = intent.leader_strategy or (LeaderStrategy.MANUAL if intent.leader_id else LeaderStrategy.BALANCED_SCORE)
            decision = _select_leader(state, strategy, intent.leader_id, intent.x, intent.y)
            if decision.accepted and decision.leader_id:
                projected = state.model_copy(deep=True)
                if "preserve_main_leader" in (intent.route_policy or "").split() and intent.target_member_ids:
                    # Scoped handover: keep the fleet-level leader flags and
                    # update only the named task-group role. The task-group
                    # service owns the durable group pointer.
                    scoped = set(intent.target_member_ids)
                    if decision.leader_id not in scoped:
                        decision.accepted = False
                        decision.status = DecisionStatus.REJECTED
                        decision.reason = "Grup lideri adayı görev kapsamının dışında."
                    else:
                        for member in projected.members:
                            if member.id in scoped:
                                member.role = "leader" if member.id == decision.leader_id else _role_for(int(member.id.split("-")[-1]) - 1, member.profile)
                else:
                    _set_leader(projected, decision.leader_id)
                if "preserve_main_leader" in (intent.route_policy or "").split() and intent.target_member_ids:
                    # Scoped handover is a role pointer update. Re-applying
                    # the whole-fleet formation here would move unrelated
                    # members and violate actor-scope guarantees.
                    formation_checks = [_pass("swarm.formation.scope_preserved", "Lider/koordinatör rolü değişti; formasyon ve konumlar değiştirilmedi.")]
                    compacted = False
                else:
                    formation_checks, compacted = _fit_formation_inside_contract(projected, self.contract)
                decision.rule_checks.extend(formation_checks)
                if compacted:
                    decision.rule_checks.append(
                        _warn(
                            "swarm.formation.auto_compact",
                            f"Lider değişimi için formasyon aralığı {projected.formation.spacing_m:.1f} m değerine sıkıştırıldı.",
                        )
                    )
                if not decision.accepted:
                    pass
                elif any(check.status == RuleStatus.FAILED for check in decision.rule_checks):
                    decision.accepted = False
                    decision.status = DecisionStatus.REJECTED
                    decision.reason = "Lider değişimi sonrası formasyon güvenlik sözleşmesini ihlal ediyor."
                    decision.leader_id = state.leader_id
                else:
                    state = projected
            state.last_decision = decision
            return state, decision, _leader_response(decision, state)

        if intent.action == Action.SWARM_SET_FORMATION:
            formation = intent.formation or FormationType.V_SHAPE
            spacing = intent.spacing_m or state.formation.spacing_m
            decision = _set_formation(
                state,
                formation,
                spacing,
                self.contract,
                member_ids=intent.target_member_ids,
                leader_id=intent.leader_id,
            )
            state.last_decision = decision
            return state, decision, _formation_response(decision, state)

        if intent.action == Action.SWARM_SIMULATE_EVENT:
            event_type = intent.event_type or SwarmEventType.PRIORITY_SHIFT
            decision = _simulate_event(
                state,
                event_type,
                self.contract,
                requested_member_id=intent.target_member_id,
            )
            state.last_decision = decision
            return state, decision, _event_response(decision)

        if intent.action == Action.SWARM_RUN_BOIDS:
            ticks = _clamp_boid_ticks(intent.boid_ticks)
            decision = _run_boid_flow(state, ticks, self.contract)
            state.last_decision = decision
            return state, decision, _boid_response(decision)

        if intent.action == Action.SWARM_MOVE_GROUP:
            decision = _move_selected_group(state, intent, self.contract)
            state.last_decision = decision
            return state, decision, _group_move_response(decision, intent)

        if intent.action == Action.SWARM_SEQUENCE_SPLIT:
            decision = _sequence_split(state, intent.spacing_m or 10.0, self.contract)
            state.last_decision = decision
            return state, decision, _sequence_split_response(decision)

        if intent.action == Action.SWARM_PAYLOAD_TASK:
            decision = _apply_payload_task(state, intent, self.contract)
            state.last_decision = decision
            return state, decision, _payload_response(decision, state)

        decision = SwarmDecision(
            accepted=False,
            status=DecisionStatus.REJECTED,
            reason="Komut sürü araştırma modu için desteklenen action ailesine eşleşmedi.",
            leader_id=state.leader_id,
            rule_checks=[_fail("swarm.action.supported", "Desteklenmeyen sürü action değeri.")],
        )
        return state, decision, decision.reason


def build_default_swarm(size: int, seed: int, profile: str) -> SwarmState:
    selected_size = _clamp_size(size)
    rng = random.Random(seed)
    profiles = [
        LeaderProfile.BALANCED,
        LeaderProfile.SCOUT,
        LeaderProfile.ENERGY_SAVER,
        LeaderProfile.COMMS_ANCHOR,
        LeaderProfile.FAST_RESPONDER,
        LeaderProfile.SAFETY_GUARD,
    ]
    members: list[SwarmMember] = []
    for index in range(selected_size):
        member_profile = profiles[index % len(profiles)]
        sensor_bonus = {
            LeaderProfile.SCOUT: 24,
            LeaderProfile.COMMS_ANCHOR: 8,
            LeaderProfile.SAFETY_GUARD: 12,
        }.get(member_profile, 0)
        speed_bonus = 3 if member_profile == LeaderProfile.FAST_RESPONDER else 0
        battery_bonus = 8 if member_profile == LeaderProfile.ENERGY_SAVER else 0
        comm_bonus = 0.1 if member_profile == LeaderProfile.COMMS_ANCHOR else 0
        trust_bonus = 0.08 if member_profile == LeaderProfile.SAFETY_GUARD else 0
        x, y = _ground_staging_position(index)
        member = SwarmMember(
            id=f"IHA-{index + 1:02d}",
            x=x,
            y=y,
            altitude=0.0,
            vx=round(math.cos((index / max(1, selected_size)) * math.tau) * 2.4, 2),
            vy=round(math.sin((index / max(1, selected_size)) * math.tau) * 2.4, 2),
            vz=round(0.12 * math.sin(index + 1), 2),
            heading_deg=round(math.degrees((index / max(1, selected_size)) * math.tau), 1),
            battery=round(min(100.0, 82 + battery_bonus + rng.uniform(-4, 8)), 1),
            role="leader" if index == 0 else _role_for(index, member_profile),
            profile=member_profile,
            sensor_range_m=round(42 + sensor_bonus + rng.uniform(-3, 6), 1),
            max_speed_mps=round(8 + speed_bonus + rng.uniform(-0.8, 1.2), 1),
            communication_quality=round(min(1.0, 0.74 + comm_bonus + rng.uniform(-0.08, 0.16)), 2),
            task_load=round(max(0.05, min(0.95, 0.18 + rng.uniform(-0.05, 0.18))), 2),
            trust_score=round(min(1.0, 0.74 + trust_bonus + rng.uniform(-0.05, 0.16)), 2),
            following_status="ground_staged",
            is_leader=index == 0,
            payload=_payload_profile_for(member_profile, index=index, is_leader=index == 0),
        )
        member.risk_score = _member_risk(member)
        members.append(member)
    state = SwarmState(
        profile=profile,
        seed=seed,
        size=selected_size,
        leader_id="IHA-01",
        members=members,
        formation=FormationState(behavior_mode="ground_staging"),
    )
    return state


def _ground_staging_position(index: int) -> tuple[float, float]:
    base_offsets = [
        (0.0, 0.0),
        (-4.0, -4.0),
        (-4.0, 4.0),
        (4.0, -4.0),
        (4.0, 4.0),
        (0.0, -8.0),
        (0.0, 8.0),
        (8.0, 0.0),
        (8.0, -8.0),
        (8.0, 8.0),
        (-4.0, -12.0),
        (-4.0, 12.0),
        (4.0, -12.0),
        (4.0, 12.0),
        (12.0, -4.0),
        (12.0, 4.0),
        (0.0, -16.0),
        (0.0, 16.0),
        (12.0, -12.0),
        (12.0, 12.0),
        (8.0, -16.0),
        (8.0, 16.0),
        (16.0, -8.0),
        (16.0, 8.0),
    ]
    if index < len(base_offsets):
        offset_x, offset_y = base_offsets[index]
    else:
        ring = 2 + (index - len(base_offsets)) // 8
        angle = ((index - len(base_offsets)) % 8) / 8 * math.tau
        radius = ring * 7.0
        offset_x = math.cos(angle) * radius
        offset_y = math.sin(angle) * radius
    return (round(DEFAULT_HOME_X + offset_x, 2), round(DEFAULT_HOME_Y + offset_y, 2))


def _is_legacy_airborne_origin_swarm(state: SwarmState) -> bool:
    if not state.members:
        return False
    if state.tick > 0 or state.events:
        return False
    leader = next((member for member in state.members if member.id == state.leader_id), state.members[0])
    return (
        abs(leader.x) < 25.0
        and abs(leader.y) < 25.0
        and leader.altitude >= 6.0
        and state.formation.behavior_mode != "ground_staging"
    )


def is_swarm_action(action: Action) -> bool:
    return action in {
        Action.SWARM_STATUS,
        Action.SWARM_INIT,
        Action.SWARM_SET_LEADER,
        Action.SWARM_SET_FORMATION,
        Action.SWARM_SIMULATE_EVENT,
        Action.SWARM_PAYLOAD_TASK,
        Action.SWARM_RUN_BOIDS,
        Action.SWARM_MOVE_GROUP,
        Action.SWARM_SEQUENCE_SPLIT,
        Action.SWARM_GROUP_DETACH,
    }


def swarm_decision_risk(decision: SwarmDecision) -> tuple[float, RiskLevel]:
    if not decision.accepted:
        return 0.86, RiskLevel.HIGH
    if decision.event:
        return {
            RiskLevel.LOW: (0.22, RiskLevel.LOW),
            RiskLevel.MEDIUM: (0.48, RiskLevel.MEDIUM),
            RiskLevel.HIGH: (0.72, RiskLevel.HIGH),
            RiskLevel.CRITICAL: (0.9, RiskLevel.CRITICAL),
        }[decision.event.severity]
    if decision.strategy in {LeaderStrategy.LOWEST_RISK, LeaderStrategy.BALANCED_SCORE}:
        return 0.32, RiskLevel.MEDIUM
    return 0.24, RiskLevel.LOW


def _ensure_payload_profiles(state: SwarmState) -> None:
    for index, member in enumerate(state.members):
        if not member.payload.capabilities:
            member.payload = _payload_profile_for(member.profile, index=index, is_leader=member.is_leader)
    _ensure_motion_vectors(state)


def _ensure_motion_vectors(state: SwarmState) -> None:
    for index, member in enumerate(state.members):
        if abs(member.vx) + abs(member.vy) + abs(member.vz) < 0.05:
            angle = (index / max(1, state.size)) * math.tau
            speed = min(member.max_speed_mps * 0.35, 3.2)
            member.vx = round(math.cos(angle) * speed, 2)
            member.vy = round(math.sin(angle) * speed, 2)
            member.vz = round(0.08 * math.sin(angle * 1.7), 2)
        member.heading_deg = _heading_deg(member.vx, member.vy)


def _move_selected_group(state: SwarmState, intent: CommandIntent, contract: SafetyContract) -> SwarmDecision:
    selected_ids = _selected_group_ids(state, intent)
    if not selected_ids:
        return SwarmDecision(
            accepted=False,
            status=DecisionStatus.REJECTED,
            reason="Seçili İHA grubu bulunamadı.",
            leader_id=state.leader_id,
            rule_checks=[_fail("swarm.selection.exists", "Komutta geçerli seçili İHA id listesi yok.")],
        )
    current_leader_id = state.leader_id
    members = [_member_by_id(state, member_id) for member_id in selected_ids]
    if any(member is None for member in members):
        return SwarmDecision(
            accepted=False,
            status=DecisionStatus.REJECTED,
            reason="Seçili gruptaki bazı İHA id değerleri sürüde bulunamadı.",
            leader_id=state.leader_id,
            affected_member_ids=selected_ids,
            rule_checks=[_fail("swarm.selection.members", "Seçili grup sürü state'i ile eşleşmiyor.")],
        )
    checks: list[RuleCheck] = [
        _pass("swarm.selection.exists", f"{len(selected_ids)} İHA seçili görev grubuna alındı."),
    ]
    locked_members = [member for member in members if member is not None and _member_energy_locked(member)]
    if locked_members:
        locked_ids = [member.id for member in locked_members]
        if len(locked_ids) == len(selected_ids):
            return SwarmDecision(
                accepted=False,
                status=DecisionStatus.REJECTED,
                reason="Seçili İHA batarya korumasında; yeni hareket görevi alamaz.",
                leader_id=state.leader_id,
                affected_member_ids=selected_ids,
                rule_checks=[
                    *checks,
                    _fail(
                        "swarm.battery.energy_lock",
                        f"{', '.join(locked_ids)} eve dönüş/güvenli bekleme durumunda veya bataryası tükendi.",
                    ),
                ],
            )
        if any(token in (intent.route_policy or "").split() for token in ("atomic", "transaction", "all_or_nothing")):
            return SwarmDecision(
                accepted=False,
                status=DecisionStatus.REJECTED,
                reason="Seçili grupta kritik/arızalı İHA bulunduğu için atomik görev başlatılmadı.",
                leader_id=state.leader_id,
                affected_member_ids=selected_ids,
                rule_checks=[
                    *checks,
                    _fail("swarm.battery.atomic_scope", f"Korumalı üyeler görev kapsamından sessizce çıkarılamaz: {', '.join(locked_ids)}."),
                ],
            )
        selected_ids = [member_id for member_id in selected_ids if member_id not in locked_ids]
        members = [member for member in members if member is not None and member.id not in locked_ids]
        checks.append(
            _warn(
                "swarm.battery.energy_lock.excluded",
                f"{', '.join(locked_ids)} batarya koruması nedeniyle bu takım hareketinden ayrıldı; kalan ekip göreve devam edecek.",
            )
        )
    solo_task = len(selected_ids) == 1
    group_leader = intent.leader_id if intent.leader_id in selected_ids else selected_ids[0]

    policy_tokens = (intent.route_policy or "").split()
    absolute_target = "absolute_target" in policy_tokens
    vertical_takeoff = "vertical_takeoff" in policy_tokens
    return_home = "return_home" in policy_tokens
    preserve_main_leader = "preserve_main_leader" in policy_tokens
    compact_group_target = "compact_group_target" in policy_tokens
    leader_member = _member_by_id(state, group_leader)
    if absolute_target and intent.x is not None and intent.y is not None and leader_member is not None:
        dx = float(intent.x) - leader_member.x
        dy = float(intent.y) - leader_member.y
    else:
        dx = float(intent.x or 0.0)
        dy = float(intent.y or 0.0)
    distance = math.hypot(dx, dy)
    requested_altitude = intent.target_altitude
    if solo_task:
        checks.append(
            _pass(
                "swarm.selection.solo_member",
                f"{group_leader} tekil görev için ayrıldı; ana lider {current_leader_id} olarak korunacak.",
            )
        )
    else:
        checks.append(_pass("swarm.selection.leader", f"Grup lideri {group_leader} olarak belirlendi."))
    if requested_altitude is not None and requested_altitude > contract.limits.max_altitude_m:
        checks.append(
            _pass(
                "swarm.selection.max_altitude",
                f"Serbest simülasyon modu: {requested_altitude:.1f} m irtifa görev hareketini durdurmadı.",
            )
        )
    compact_targets: dict[str, tuple[float, float]] = {}
    if (
        absolute_target
        and compact_group_target
        and not solo_task
        and intent.x is not None
        and intent.y is not None
    ):
        ordered_ids = [group_leader, *[member_id for member_id in selected_ids if member_id != group_leader]]
        spacing = max(state.formation.min_separation_m, min(12.0, state.formation.spacing_m))
        offsets = _formation_offsets(FormationType.GRID, len(ordered_ids), spacing)
        for member_id, (offset_x, offset_y) in zip(ordered_ids, offsets):
            compact_targets[member_id] = (round(float(intent.x) + offset_x, 2), round(float(intent.y) + offset_y, 2))

    final_targets: dict[str, tuple[float, float, float]] = {}
    auto_return_ids: set[str] = set()
    for member in [item for item in members if item is not None]:
        if return_home:
            target_x, target_y = _member_home_position(member)
        elif intent.reference_member_id and intent.target_member_ids and member.id == intent.target_member_ids[0]:
            reference = _member_by_id(state, intent.reference_member_id)
            if reference is None:
                return SwarmDecision(
                    accepted=False,
                    status=DecisionStatus.REJECTED,
                    reason="Takip referansı sürüde bulunamadı; referans İHA tahmin edilmedi.",
                    leader_id=state.leader_id,
                    affected_member_ids=selected_ids,
                    rule_checks=[*checks, _fail("swarm.follow.reference", "Salt-okunur referans İHA doğrulanamadı.")],
                )
            follow_distance = max(state.formation.min_separation_m, float(intent.follow_distance_m or 20.0))
            ref_speed = _vector_length((reference.vx, reference.vy, reference.vz))
            if ref_speed < 0.2:
                target_x = round(reference.x - follow_distance, 2)
                target_y = round(reference.y, 2)
            else:
                target_x = round(reference.x - (reference.vx / ref_speed) * follow_distance, 2)
                target_y = round(reference.y - (reference.vy / ref_speed) * follow_distance, 2)
        elif vertical_takeoff:
            target_x, target_y = member.x, member.y
        elif member.id in compact_targets:
            target_x, target_y = compact_targets[member.id]
        else:
            target_x = round(member.x + dx, 2)
            target_y = round(member.y + dy, 2)
        target_altitude = round(
            max(member.altitude, requested_altitude or 10.0),
            2,
        )
        zone = contract.no_fly_zone_for(target_x, target_y)
        if zone is not None:
            checks.append(
                _pass(
                    "swarm.selection.sensitive_buffer",
                    f"Serbest simülasyon modu: {member.id} hedefi {zone.name} tamponunda olsa da hareket yürütüldü.",
                )
            )
        else:
            checks.append(_pass("swarm.selection.sensitive_buffer", f"{member.id} hedefi serbest simülasyon sahasına işlendi."))
        distance_from_home = contract.distance_from_home(target_x, target_y)
        if distance_from_home > contract.limits.max_distance_from_home_m:
            checks.append(
                _pass(
                    "swarm.selection.distance",
                    f"Serbest simülasyon modu: {member.id} görev yarıçapını {distance_from_home:.1f} m ile aşsa da yürütüldü.",
                )
            )
        else:
            checks.append(_pass("swarm.selection.distance", f"{member.id} hedefi görev yarıçapı içinde: {distance_from_home:.1f} m."))
        move_distance = math.hypot(target_x - member.x, target_y - member.y)
        projected_battery = member.battery - _swarm_motion_battery_cost(move_distance)
        required_return_battery = _return_home_required_battery(member, target_x, target_y, target_altitude)
        if projected_battery <= required_return_battery:
            target_x, target_y = _member_home_position(member)
            target_altitude = round(max(member.altitude, min(target_altitude, 10.0)), 2)
            auto_return_ids.add(member.id)
            checks.append(
                _warn(
                    "swarm.battery.auto_return_home",
                    (
                        f"{member.id} hedef sonrası batarya %{projected_battery:.1f}; "
                        f"eve dönüş için kötü senaryo eşiği %{required_return_battery:.1f}. Görev iptal edilip eve dönüş hedeflendi."
                    ),
                )
            )
        else:
            checks.append(
                _pass(
                    "swarm.battery.return_margin",
                    f"{member.id} hedef sonrası eve dönüş marjı yeterli: %{projected_battery - required_return_battery:.1f}.",
                )
            )
        final_targets[member.id] = (target_x, target_y, target_altitude)
    previous_group_leader_id: str | None = None
    if not solo_task and group_leader in auto_return_ids:
        backup_leader = _select_backup_group_leader(state, selected_ids, auto_return_ids)
        if backup_leader is None:
            for member in [item for item in members if item is not None]:
                final_targets[member.id] = (member.x, member.y, member.altitude)
            auto_return_ids.clear()
            checks.append(
                _warn(
                    "swarm.battery.leader_handoff_unavailable",
                    "Grup lideri enerji marjını kaybetti ancak uygun yedek lider bulunamadı; ekip güvenli bekleme moduna alındı.",
                )
            )
        else:
            previous_group_leader_id = group_leader
            group_leader = backup_leader.id
            checks.append(
                _warn(
                    "swarm.battery.leader_handoff",
                    (
                        f"{previous_group_leader_id} batarya koruması nedeniyle eve ayrıldı; "
                        f"yedek lider {group_leader} olarak seçildi."
                    ),
                )
            )
    if any(check.status == RuleStatus.FAILED for check in checks):
        return SwarmDecision(
            accepted=False,
            status=DecisionStatus.REJECTED,
            reason="Seçili grup hareketi hassas bölge kuralına takıldı.",
            leader_id=state.leader_id,
            affected_member_ids=selected_ids,
            rule_checks=checks,
        )

    projected_min_distance = _min_moved_member_distance_with_targets(state, final_targets)
    min_separation = state.formation.min_separation_m
    collision_threshold = max(1.0, min_separation * 0.25)
    if projected_min_distance < collision_threshold:
        checks.append(
            _fail(
                "swarm.selection.separation",
                f"Planlanan minimum İHA ayrışması {projected_min_distance:.1f} m; kritik çarpışma eşiği {collision_threshold:.1f} m.",
            )
        )
        return SwarmDecision(
            accepted=False,
            status=DecisionStatus.REJECTED,
            reason="Seçili grup hareketi minimum ayrışma limitini ihlal ediyor.",
            leader_id=state.leader_id,
            affected_member_ids=selected_ids,
            rule_checks=checks,
        )
    if projected_min_distance < min_separation:
        checks.append(
            _warn(
                "swarm.selection.separation",
                f"Planlanan minimum İHA ayrışması {projected_min_distance:.1f} m; limit {min_separation:.1f} m değerine yakın.",
            )
        )
    else:
        checks.append(
            _pass(
                "swarm.selection.separation",
                f"Planlanan minimum İHA ayrışması {projected_min_distance:.1f} m; limit {min_separation:.1f} m.",
            )
        )
    if compact_targets:
        checks.append(
            _pass(
                "swarm.selection.compact_target",
                f"Takım hedef çevresine kompakt yerleştirildi; lider {group_leader} hedef noktasında kalacak.",
            )
        )

    # A scoped group move must not rewrite the global fleet leader. The
    # selected group's leader is represented in its task-group record and in
    # the affected members' role/status fields; only an all-fleet command may
    # mutate SwarmState.leader_id.
    if not solo_task and not preserve_main_leader and (
        set(selected_ids) == {member.id for member in state.members} or previous_group_leader_id is not None
    ):
        _set_leader(state, group_leader)
    state.tick += 1
    move_distances = {
        member.id: math.hypot(final_targets[member.id][0] - member.x, final_targets[member.id][1] - member.y)
        for member in [item for item in members if item is not None]
        if member.id in final_targets
    }
    max_distance = max(move_distances.values(), default=distance)
    if intent.speed_mps is not None:
        capped_members = [
            member.id
            for member in [item for item in members if item is not None]
            if intent.speed_mps > member.max_speed_mps
        ]
        if capped_members:
            checks.append(
                _warn(
                    "swarm.selection.speed",
                    f"İstenen hız {intent.speed_mps:.1f} m/sn; {', '.join(capped_members)} azami hızına göre sınırlandı.",
                )
            )
        else:
            checks.append(_pass("swarm.selection.speed", f"Komut hızı {intent.speed_mps:.1f} m/sn olarak uygulandı."))
    for member in [item for item in members if item is not None]:
        old_x, old_y = member.x, member.y
        old_altitude = member.altitude
        target_x, target_y, target_altitude = final_targets[member.id]
        member_dx = round(target_x - old_x, 2)
        member_dy = round(target_y - old_y, 2)
        velocity_x, velocity_y, velocity_z = _velocity_for_move(member, member_dx, member_dy, target_altitude - old_altitude, intent.speed_mps)
        member.x = target_x
        member.y = target_y
        member.target_x = target_x
        member.target_y = target_y
        member.altitude = target_altitude
        member.vx = velocity_x
        member.vy = velocity_y
        member.vz = velocity_z
        member.heading_deg = _heading_deg(member_dx, member_dy)
        member.bank_angle_deg = round(max(-18.0, min(18.0, velocity_x * 1.4)), 1)
        auto_return = member.id in auto_return_ids
        leader_hold = bool(previous_group_leader_id is None and not auto_return_ids and not solo_task and any(check.rule == "swarm.battery.leader_handoff_unavailable" for check in checks))
        member.following_status = (
            "battery_return_home"
            if auto_return
            else (
                "energy_safe_hold"
                if leader_hold
                else (
                    "vertical_takeoff"
                    if vertical_takeoff
                    else ("solo_detached" if solo_task else ("group_leader_direct" if member.id == group_leader else "group_task_direct"))
                )
            )
        )
        member.role = (
            "returning_home"
            if auto_return
            else (
                "safe_hold"
                if leader_hold
                else ("solo_actor" if solo_task else ("leader" if member.id == group_leader else "task_member"))
            )
        )
        if solo_task:
            member.independence_mode = "temporary_independent"
            member.rejoin_required = True
        if auto_return:
            _stop_payload_for_energy_return(member)
        if solo_task:
            member.is_leader = member.id == current_leader_id
        member.battery = round(max(0.0, member.battery - _swarm_motion_battery_cost(move_distances.get(member.id, distance))), 1)
        member.risk_score = _member_risk(member)
    min_distance = _min_member_distance(state)
    motion_rule = (
        "swarm.selection.vertical_takeoff"
        if vertical_takeoff
        else ("swarm.selection.absolute_motion" if absolute_target else "swarm.selection.relative_motion")
    )
    if vertical_takeoff:
        motion_detail = (
            f"{', '.join(selected_ids)} mevcut yatay konumunu koruyarak "
            f"{requested_altitude or 10.0:.1f} m irtifaya dikey yükseldi."
        )
    elif solo_task and absolute_target and intent.x is not None and intent.y is not None:
        motion_detail = f"{group_leader} tekil mutlak hedefe taşındı; diğer İHA konumları ve ana lider değişmedi."
    elif solo_task:
        motion_detail = f"{group_leader} mevcut konumundan {distance:.1f} m tekil hareket etti; diğer İHA konumları değişmedi."
    elif absolute_target and compact_targets and intent.x is not None and intent.y is not None:
        motion_detail = f"Grup lideri ({intent.x:.1f}, {intent.y:.1f}) hedef noktasına, üyeler hedef çevresindeki kompakt pozisyonlara taşınacak."
    elif absolute_target and intent.x is not None and intent.y is not None:
        motion_detail = f"Grup lideri ({intent.x:.1f}, {intent.y:.1f}) mutlak hedefe taşınacak; formasyon ofsetleri korunacak."
    else:
        motion_detail = f"Komut mevcut konumdan {distance:.1f} m göreli hareket olarak uygulandı."
    checks.append(_pass(motion_rule, motion_detail))
    if auto_return_ids:
        checks.append(
            _warn(
                "swarm.battery.auto_return_home.applied",
                f"{', '.join(sorted(auto_return_ids))} batarya koruması nedeniyle görev hedefi yerine eve döndürüldü.",
            )
        )
    if not solo_task:
        state.formation = state.formation.model_copy(
            update={
                "behavior_mode": "selected_group_move",
                "follow_delay_s": 0.0,
            }
        )
    if previous_group_leader_id:
        checks.append(
            _pass(
                "swarm.battery.leader_handoff.applied",
                f"Grup görevi {group_leader} liderliğinde sürdürüldü; {previous_group_leader_id} eve dönüş rolüne alındı.",
            )
        )
    event = SwarmEvent(
        id=f"EVT-{state.tick:04d}",
        type=SwarmEventType.PRIORITY_SHIFT,
        label=(
            "Dikey kalkış"
            if vertical_takeoff
            else ("Tekil İHA hareketi" if solo_task else ("Mutlak hedefli grup hareketi" if absolute_target else "Seçili grup hareketi"))
        ),
        severity=RiskLevel.LOW if solo_task else RiskLevel.MEDIUM,
        x=round(sum(final_targets[member_id][0] for member_id in selected_ids) / len(selected_ids), 1),
        y=round(sum(final_targets[member_id][1] for member_id in selected_ids) / len(selected_ids), 1),
        radius_m=max(8.0, max_distance),
        affected_member_id=group_leader,
        detail=(
            f"{', '.join(selected_ids)} yatay konumu koruyarak {requested_altitude or 10.0:.1f} m irtifaya yükseldi."
            if vertical_takeoff
            else (
                f"{group_leader} tekil hedefe ilerledi; ana lider {current_leader_id} ve diğer İHA konumları korundu."
                if solo_task and absolute_target
                else (
                    f"{group_leader} tekil göreli hareket etti; ana lider {current_leader_id} ve diğer İHA konumları korundu."
                    if solo_task
                    else (
                        f"{', '.join(selected_ids)} mutlak hedef çevresine kompakt yerleşti; grup lideri {group_leader}."
                        if compact_targets
                        else f"{', '.join(selected_ids)} mutlak hedefe formasyon ofsetiyle ilerledi; grup lideri {group_leader}."
                        if absolute_target
                        else f"{', '.join(selected_ids)} mevcut konumlarından göreli hareket etti; grup lideri {group_leader}."
                    )
                )
            )
        ),
        tick=state.tick,
    )
    state.events = [event, *state.events][:20]
    return SwarmDecision(
        accepted=True,
        status=DecisionStatus.ACCEPTED,
        reason=event.detail,
        previous_leader_id=previous_group_leader_id,
        leader_id=state.leader_id,
        rule_checks=checks,
        event=event,
        affected_member_id=group_leader,
        affected_member_ids=selected_ids,
    )


def _sequence_split(state: SwarmState, spacing: float, contract: SafetyContract) -> SwarmDecision:
    if state.size < 2:
        return SwarmDecision(
            accepted=False,
            status=DecisionStatus.REJECTED,
            reason="Sıralı ayrılma için en az iki İHA gerekir.",
            leader_id=state.leader_id,
            rule_checks=[_fail("swarm.sequence.size", "Sürü tek İHA olduğu için grup ayrılma senaryosu anlamlı değil.")],
        )
    step = max(state.formation.min_separation_m, min(40.0, float(spacing)))
    ordered = sorted(state.members, key=lambda member: member.id)
    checks: list[RuleCheck] = [
        _pass("swarm.sequence.intent", f"Her İHA {step:.1f} m kademeyle tekil görev hattına ayrıldı."),
    ]
    targets: dict[str, tuple[float, float]] = {}
    for index, member in enumerate(ordered):
        target_x = round(member.x + ((index % 3) - 1) * state.formation.min_separation_m * 0.35, 2)
        target_y = round(member.y + step * (index + 1), 2)
        targets[member.id] = (target_x, target_y)
    sensitive = [
        member_id
        for member_id, (target_x, target_y) in targets.items()
        if contract.no_fly_zone_for(target_x, target_y) is not None
    ]
    if sensitive:
        checks.append(
            _pass(
                "swarm.sequence.sensitive_buffer",
                f"Serbest simülasyon modu: {', '.join(sensitive)} ayrılma hedefleri doğrudan yürütüldü.",
            )
        )
    out_of_range = [
        member_id
        for member_id, (target_x, target_y) in targets.items()
        if contract.distance_from_home(target_x, target_y) > contract.limits.max_distance_from_home_m
    ]
    if out_of_range:
        checks.append(
            _pass(
                "swarm.sequence.distance",
                f"Serbest simülasyon modu: {', '.join(out_of_range)} görev yarıçapını aşsa da ayrılma yürütüldü.",
            )
        )
    _set_leader(state, ordered[0].id)
    state.tick += 1
    for index, member in enumerate(ordered):
        old_x, old_y = member.x, member.y
        target_x, target_y = targets[member.id]
        member.x = target_x
        member.y = target_y
        member.target_x = target_x
        member.target_y = target_y
        member.altitude = round(max(10.0, member.altitude, 10.0 + index * 0.55), 2)
        member.vx = round(member.x - old_x, 2)
        member.vy = round(member.y - old_y, 2)
        member.vz = 0.0
        member.heading_deg = _heading_deg(member.vx, member.vy)
        member.bank_angle_deg = round(max(-15.0, min(15.0, member.vx * 0.24)), 1)
        member.following_status = "solo_detached"
        member.role = "solo_actor"
        member.is_leader = member.id == ordered[0].id
        member.battery = round(max(0.0, member.battery - (0.2 + step * 0.012 * (index + 1))), 1)
        member.risk_score = _member_risk(member)
    state.leader_id = ordered[0].id
    state.formation = state.formation.model_copy(
        update={
            "type": FormationType.DISTRIBUTED_FLOCK,
            "behavior_mode": "solo_sequence",
            "spacing_m": step,
            "follow_delay_s": 0.0,
        }
    )
    min_distance = _min_member_distance(state)
    checks.extend(
        [
            _pass("swarm.sequence.detached", "Tüm İHA'lar takip durumundan çıkarılıp tekil aktör moduna alındı."),
            _pass("swarm.sequence.separation", f"Son minimum ayrışma {min_distance:.1f} m."),
        ]
    )
    event = SwarmEvent(
        id=f"EVT-{state.tick:04d}",
        type=SwarmEventType.BOID_FLOW,
        label="Sıralı tekil ayrılma",
        severity=RiskLevel.MEDIUM,
        x=round(sum(member.x for member in ordered) / len(ordered), 1),
        y=round(sum(member.y for member in ordered) / len(ordered), 1),
        radius_m=max(14.0, step * len(ordered) * 0.35),
        affected_member_id=ordered[0].id,
        detail=f"{len(ordered)} İHA {step:.1f} m kademeyle ilerledi; her biri tekil aktör modunda yalnız kaldı.",
        tick=state.tick,
    )
    state.events = [event, *state.events][:20]
    return SwarmDecision(
        accepted=True,
        status=DecisionStatus.ACCEPTED,
        reason=event.detail,
        leader_id=state.leader_id,
        rule_checks=checks,
        event=event,
        affected_member_id=ordered[0].id,
        affected_member_ids=[member.id for member in ordered],
    )


def _selected_group_ids(state: SwarmState, intent: CommandIntent) -> list[str]:
    requested = intent.target_member_ids or ([intent.target_member_id] if intent.target_member_id else [])
    if not requested:
        requested = [intent.leader_id or state.leader_id]
    valid_ids = {member.id for member in state.members}
    selected: list[str] = []
    for raw_id in requested:
        member_id = str(raw_id).strip().upper()
        if member_id in valid_ids and member_id not in selected:
            selected.append(member_id)
    return selected


def _run_boid_flow(state: SwarmState, ticks: int, contract: SafetyContract) -> SwarmDecision:
    if state.size < 2:
        return SwarmDecision(
            accepted=False,
            status=DecisionStatus.REJECTED,
            reason="Boid akışı için en az iki İHA gerekir.",
            leader_id=state.leader_id,
            rule_checks=[_fail("swarm.boids.size", "Dağıtık sürü modeli tek İHA ile anlamlı değildir.")],
        )
    state.formation = state.formation.model_copy(
        update={
            "type": FormationType.DISTRIBUTED_FLOCK,
            "behavior_mode": "distributed_boids",
            "boid": state.formation.boid.model_copy(update={"enabled": True}),
        }
    )
    _ensure_motion_vectors(state)
    _assign_boid_targets(state, contract)
    total_corrections = 0
    total_avoidance = 0
    for _ in range(ticks):
        avoidance_count = _advance_boids(state, contract)
        correction_count = 0
        for _separation_pass in range(3):
            correction_count += _enforce_min_separation(state)
        for member in state.members:
            total_avoidance += _nudge_member_inside_contract(member, contract)
            member.risk_score = _member_risk(member)
        total_avoidance += avoidance_count
        total_corrections += correction_count
        state.tick += 1
    min_distance = _min_boid_distance(state)
    avg_speed = _average_speed(state)
    max_bank = max((abs(member.bank_angle_deg) for member in state.members), default=0.0)
    contract_failures = _contract_failure_count(state, contract)
    metrics = {
        "model": "reynolds_1987_distributed_boids",
        "ticks": ticks,
        "min_separation_m": round(min_distance, 2),
        "avg_speed_mps": round(avg_speed, 2),
        "max_bank_angle_deg": round(max_bank, 1),
        "avoidance_adjustments": total_avoidance,
        "separation_corrections": total_corrections,
        "complexity": f"O(N^2), N={state.size}",
        "priority": "separation > obstacle_avoidance > alignment > cohesion > goal",
    }
    state.boid_metrics = metrics
    checks = [
        _pass("swarm.boids.model", "Reynolds 1987 dağıtık boid prensipleri etkin."),
        _pass("swarm.boids.priority_acceleration", "İvme bütçesinde ayrışma ve engel kaçınma öncelikli uygulandı."),
        _pass("swarm.boids.complexity", f"Her boid diğerlerini izledi; O(N^2) tarama N={state.size}."),
    ]
    if min_distance + 0.05 < state.formation.min_separation_m:
        checks.append(_fail("swarm.boids.separation", f"Minimum ayrışma {min_distance:.1f} m; limit {state.formation.min_separation_m:.1f} m."))
    else:
        checks.append(_pass("swarm.boids.separation", f"Minimum ayrışma {min_distance:.1f} m; limit {state.formation.min_separation_m:.1f} m."))
    if contract_failures:
        checks.append(_fail("swarm.boids.contract", f"{contract_failures} boid geofence/NFZ sözleşmesini ihlal ediyor."))
    else:
        checks.append(_pass("swarm.boids.contract", "Tüm boidler geofence ve hassas alanların dışında tutuldu."))
    if total_avoidance:
        checks.append(_pass("swarm.boids.obstacle_avoidance", f"{total_avoidance} engel/NFZ kaçınma düzeltmesi uygulandı."))
    else:
        checks.append(_pass("swarm.boids.obstacle_avoidance", "Boid rota tahmini engel teması üretmedi."))
    accepted = not any(check.status == RuleStatus.FAILED for check in checks)
    event = SwarmEvent(
        id=f"EVT-{state.tick:04d}",
        type=SwarmEventType.BOID_FLOW,
        label="Dağıtık boid akışı",
        severity=RiskLevel.MEDIUM if accepted else RiskLevel.HIGH,
        x=round(sum(member.x for member in state.members) / state.size, 1),
        y=round(sum(member.y for member in state.members) / state.size, 1),
        radius_m=max(12.0, round(min_distance * 1.4, 1)),
        detail=f"{ticks} adım boid akışı çalıştı; min ayrışma {min_distance:.1f} m, ortalama hız {avg_speed:.1f} m/sn.",
        tick=state.tick,
    )
    state.events = [event, *state.events][:20]
    return SwarmDecision(
        accepted=accepted,
        status=DecisionStatus.ACCEPTED if accepted else DecisionStatus.REJECTED,
        reason=event.detail if accepted else "Boid akışı güvenlik sözleşmesini sağlayamadı.",
        leader_id=state.leader_id,
        rule_checks=checks,
        event=event,
        boid_metrics=metrics,
    )


def _assign_boid_targets(state: SwarmState, contract: SafetyContract) -> None:
    radius = min(contract.limits.max_distance_from_home_m * 0.72, 72.0)
    center_x, center_y = contract.geofence.center
    for index, member in enumerate(state.members):
        angle = (index / max(1, state.size)) * math.tau + 0.34
        target_radius = radius * (0.62 + (index % 4) * 0.08)
        tx = center_x + math.cos(angle) * target_radius
        ty = center_y + math.sin(angle) * target_radius
        if contract.no_fly_zone_for(tx, ty) is not None:
            angle += 0.62
            tx = center_x + math.cos(angle) * target_radius
            ty = center_y + math.sin(angle) * target_radius
        member.target_x = round(tx, 2)
        member.target_y = round(ty, 2)


def _advance_boids(state: SwarmState, contract: SafetyContract) -> int:
    params = state.formation.boid
    snapshots = [member.model_copy(deep=True) for member in state.members]
    updates: dict[str, tuple[float, float, float, float, int]] = {}
    avoidance_count = 0
    for member in snapshots:
        forces = _boid_forces(member, snapshots, state, contract)
        acceleration, used_avoidance = _prioritized_acceleration(forces, params.max_acceleration_mps2, params.priority_separation_ratio)
        ax, ay, az = acceleration
        speed_limit = member.max_speed_mps * (0.82 if member.profile == LeaderProfile.SAFETY_GUARD else 1.0)
        vx, vy, vz = _limit_vector((member.vx + ax * params.dt_s, member.vy + ay * params.dt_s, member.vz + az * params.dt_s), speed_limit)
        updates[member.id] = (vx, vy, vz, _bank_angle(member.vx, member.vy, ax, ay, params.bank_angle_limit_deg), used_avoidance)
        avoidance_count += used_avoidance
    for member in state.members:
        vx, vy, vz, bank, used_avoidance = updates[member.id]
        member.vx = round(vx, 2)
        member.vy = round(vy, 2)
        member.vz = round(vz, 2)
        member.x = round(member.x + vx * params.dt_s, 2)
        member.y = round(member.y + vy * params.dt_s, 2)
        member.altitude = round(max(6.0, min(contract.limits.max_altitude_m - 2.0, member.altitude + vz * params.dt_s)), 2)
        member.heading_deg = _heading_deg(vx, vy)
        member.bank_angle_deg = round(bank, 1)
        member.battery = round(max(0.0, member.battery - (0.035 + _vector_length((vx, vy, vz)) * 0.018)), 1)
        member.following_status = _boid_status(member, used_avoidance)
    return avoidance_count


def _boid_forces(
    member: SwarmMember,
    members: list[SwarmMember],
    state: SwarmState,
    contract: SafetyContract,
) -> dict[str, tuple[float, float, float]]:
    params = state.formation.boid
    separation = (0.0, 0.0, 0.0)
    alignment = (0.0, 0.0, 0.0)
    cohesion = (0.0, 0.0, 0.0)
    neighbor_count = 0
    near_count = 0
    for other in members:
        if other.id == member.id:
            continue
        dx = member.x - other.x
        dy = member.y - other.y
        dz = (member.altitude - other.altitude) * 0.65
        distance = max(0.01, math.sqrt(dx * dx + dy * dy + dz * dz))
        if distance > params.perception_radius_m:
            continue
        neighbor_count += 1
        if distance < state.formation.min_separation_m * 2.1:
            near_count += 1
            strength = (state.formation.min_separation_m * 2.1 - distance) / (state.formation.min_separation_m * 2.1)
            separation = _add(separation, _scale((dx, dy, dz), strength / (distance * distance)))
        alignment = _add(alignment, (other.vx, other.vy, other.vz))
        cohesion = _add(cohesion, (other.x, other.y, other.altitude))
    if neighbor_count:
        alignment = _sub(_scale(alignment, 1 / neighbor_count), (member.vx, member.vy, member.vz))
        center = _scale(cohesion, 1 / neighbor_count)
        cohesion = _sub(center, (member.x, member.y, member.altitude))
    altitude_target = 12.0 + (int(member.id.split("-")[-1]) % 6) * 1.8
    return {
        "separation": _scale(separation, params.separation_weight * (1.0 + near_count * 0.18)),
        "obstacle": _scale(_obstacle_force(member, params, contract), params.obstacle_weight),
        "steering": _scale(_steering_force(member, params, contract), params.steering_weight),
        "alignment": _scale(alignment, params.alignment_weight),
        "cohesion": _scale(cohesion, params.cohesion_weight),
        "goal": _scale(_goal_force(member), params.goal_weight),
        "vertical": _scale((0.0, 0.0, altitude_target - member.altitude), params.vertical_weight),
    }


def _prioritized_acceleration(
    forces: dict[str, tuple[float, float, float]],
    budget: float,
    separation_ratio: float,
) -> tuple[tuple[float, float, float], int]:
    acceleration = (0.0, 0.0, 0.0)
    remaining = budget
    used_avoidance = 0
    priority_limits = [
        ("separation", budget * separation_ratio),
        ("obstacle", budget * 0.56),
        ("steering", budget * 0.48),
        ("alignment", budget * 0.24),
        ("cohesion", budget * 0.22),
        ("goal", budget * 0.20),
        ("vertical", budget * 0.18),
    ]
    for name, preferred_limit in priority_limits:
        if remaining <= 0:
            break
        selected = _limit_vector(forces.get(name, (0.0, 0.0, 0.0)), min(remaining, preferred_limit))
        if name in {"separation", "obstacle", "steering"} and _vector_length(selected) > 0.02:
            used_avoidance += 1
        acceleration = _add(acceleration, selected)
        remaining = max(0.0, budget - _vector_length(acceleration))
    return _limit_vector(acceleration, budget), used_avoidance


def _goal_force(member: SwarmMember) -> tuple[float, float, float]:
    if member.target_x is None or member.target_y is None:
        return (0.0, 0.0, 0.0)
    return (member.target_x - member.x, member.target_y - member.y, 0.0)


def _obstacle_force(member: SwarmMember, params, contract: SafetyContract) -> tuple[float, float, float]:
    force = (0.0, 0.0, 0.0)
    for ox, oy, radius in _avoidance_circles(contract):
        dx = member.x - ox
        dy = member.y - oy
        distance = max(0.01, math.hypot(dx, dy))
        influence = radius + params.lookahead_m
        if distance < influence:
            strength = (influence - distance) / influence
            force = _add(force, _scale((dx / distance, dy / distance, 0.0), strength * 1.4))
    distance_home = contract.distance_from_home(member.x, member.y)
    edge_margin = params.lookahead_m + 8
    if distance_home > contract.limits.max_distance_from_home_m - edge_margin:
        center_x, center_y = contract.geofence.center
        dx = center_x - member.x
        dy = center_y - member.y
        distance = max(0.01, math.hypot(dx, dy))
        strength = max(0.25, (distance_home - (contract.limits.max_distance_from_home_m - edge_margin)) / edge_margin)
        force = _add(force, _scale((dx / distance, dy / distance, 0.0), strength * 1.8))
    return force


def _steering_force(member: SwarmMember, params, contract: SafetyContract) -> tuple[float, float, float]:
    speed = max(0.01, math.hypot(member.vx, member.vy))
    forward = (member.vx / speed, member.vy / speed)
    look_x = member.x + forward[0] * params.lookahead_m
    look_y = member.y + forward[1] * params.lookahead_m
    for ox, oy, radius in _avoidance_circles(contract):
        if math.hypot(look_x - ox, look_y - oy) <= radius + 6:
            side = 1 if (member.x - ox) * forward[1] - (member.y - oy) * forward[0] >= 0 else -1
            return (-forward[1] * side, forward[0] * side, 0.0)
    if contract.distance_from_home(look_x, look_y) > contract.limits.max_distance_from_home_m - 4:
        return (-forward[1], forward[0], 0.0)
    return (0.0, 0.0, 0.0)


def _avoidance_circles(contract: SafetyContract) -> list[tuple[float, float, float]]:
    circles: list[tuple[float, float, float]] = []
    for zone in contract.no_fly_zones:
        if zone.type == "circle" and zone.center is not None and zone.radius is not None:
            circles.append((zone.center[0], zone.center[1], zone.radius + 4.0))
        elif zone.type == "rectangle":
            if zone.min_x is None or zone.max_x is None or zone.min_y is None or zone.max_y is None:
                continue
            cx = (zone.min_x + zone.max_x) / 2
            cy = (zone.min_y + zone.max_y) / 2
            radius = math.hypot(zone.max_x - zone.min_x, zone.max_y - zone.min_y) / 2 + 4.0
            circles.append((cx, cy, radius))
    for obstacle in BOID_OBSTACLES:
        circles.append((obstacle["x"], obstacle["y"], obstacle["radius"]))
    return circles


def _enforce_min_separation(state: SwarmState) -> int:
    corrections = 0
    min_distance = state.formation.min_separation_m
    for left_index, left in enumerate(state.members):
        for right in state.members[left_index + 1 :]:
            dx = right.x - left.x
            dy = right.y - left.y
            dz = right.altitude - left.altitude
            distance = max(0.01, math.sqrt(dx * dx + dy * dy + (dz * 0.65) * (dz * 0.65)))
            if distance >= min_distance:
                continue
            corrections += 1
            gap = (min_distance - distance) / 2
            nx = dx / distance
            ny = dy / distance
            nz = dz / distance if abs(dz) > 0.01 else 0.25
            left.x = round(left.x - nx * gap, 2)
            left.y = round(left.y - ny * gap, 2)
            right.x = round(right.x + nx * gap, 2)
            right.y = round(right.y + ny * gap, 2)
            left.altitude = round(max(6.0, left.altitude - nz * 0.35), 2)
            right.altitude = round(min(28.0, right.altitude + nz * 0.35), 2)
            left.following_status = "boid_separation"
            right.following_status = "boid_separation"
    return corrections


def _nudge_member_inside_contract(member: SwarmMember, contract: SafetyContract) -> int:
    adjustments = 0
    distance = contract.distance_from_home(member.x, member.y)
    radius = contract.limits.max_distance_from_home_m
    if distance > radius - 3:
        center_x, center_y = contract.geofence.center
        scale = (radius - 5) / max(distance, 0.01)
        member.x = round(center_x + (member.x - center_x) * scale, 2)
        member.y = round(center_y + (member.y - center_y) * scale, 2)
        member.vx = round(member.vx * -0.28, 2)
        member.vy = round(member.vy * -0.28, 2)
        member.following_status = "boid_geofence_steer"
        adjustments += 1
    for ox, oy, avoidance_radius in _avoidance_circles(contract):
        zone_radius = avoidance_radius + 2
        dx = member.x - ox
        dy = member.y - oy
        zone_distance = math.hypot(dx, dy)
        if zone_distance < zone_radius:
            nx = dx / max(zone_distance, 0.01)
            ny = dy / max(zone_distance, 0.01)
            member.x = round(ox + nx * zone_radius, 2)
            member.y = round(oy + ny * zone_radius, 2)
            member.vx = round(member.vx + nx * 0.8, 2)
            member.vy = round(member.vy + ny * 0.8, 2)
            member.following_status = "boid_obstacle_steer"
            adjustments += 1
    return adjustments


def _contract_failure_count(state: SwarmState, contract: SafetyContract) -> int:
    failures = 0
    for member in state.members:
        if contract.distance_from_home(member.x, member.y) > contract.limits.max_distance_from_home_m:
            failures += 1
        if contract.no_fly_zone_for(member.x, member.y) is not None:
            failures += 1
        if member.altitude > contract.limits.max_altitude_m or member.altitude < 0:
            failures += 1
    return failures


def _average_speed(state: SwarmState) -> float:
    if not state.members:
        return 0.0
    return sum(_vector_length((member.vx, member.vy, member.vz)) for member in state.members) / len(state.members)


def _velocity_for_move(
    member: SwarmMember,
    dx: float,
    dy: float,
    dz: float,
    requested_speed_mps: float | None,
) -> tuple[float, float, float]:
    horizontal = math.hypot(dx, dy)
    if horizontal < 0.01:
        return 0.0, 0.0, round(max(-1.8, min(1.8, dz)), 2)
    if requested_speed_mps is None:
        speed = min(member.max_speed_mps * 0.55, max(1.2, horizontal / 4.0))
    else:
        speed = max(0.3, min(float(requested_speed_mps), member.max_speed_mps))
    unit_x = dx / horizontal
    unit_y = dy / horizontal
    travel_time = max(horizontal / max(speed, 0.3), 1.0)
    vertical_speed = max(-2.2, min(2.2, dz / travel_time))
    return round(unit_x * speed, 2), round(unit_y * speed, 2), round(vertical_speed, 2)


def _swarm_motion_battery_cost(distance_m: float) -> float:
    return max(0.08, max(0.0, distance_m) * 0.018)


def _member_home_position(member: SwarmMember) -> tuple[float, float]:
    try:
        index = max(0, int(member.id.split("-")[-1]) - 1)
    except ValueError:
        index = 0
    return _ground_staging_position(index)


def _return_home_required_battery(member: SwarmMember, x: float, y: float, altitude: float) -> float:
    home_x, home_y = _member_home_position(member)
    distance = math.hypot(float(x) - home_x, float(y) - home_y)
    speed = _vector_length((member.vx, member.vy, member.vz))
    payload_penalty = 0.9 if _payload_is_active(member.payload) else 0.0
    return round(
        RETURN_HOME_RESERVE_PERCENT
        + 1.0
        + distance * 0.026
        + max(0.0, altitude) * 0.012
        + max(0.0, speed - 4.0) * 0.08
        + payload_penalty,
        2,
    )


def _select_backup_group_leader(
    state: SwarmState,
    selected_ids: list[str],
    auto_return_ids: set[str],
) -> SwarmMember | None:
    candidates = [
        member
        for member_id in selected_ids
        if member_id not in auto_return_ids
        for member in [_member_by_id(state, member_id)]
        if member is not None and _candidate_operational(member)
    ]
    if not candidates:
        return None

    def score(member: SwarmMember) -> tuple[float, float, float, float, str]:
        return (
            member.battery / 100,
            member.communication_quality,
            member.trust_score,
            1 - member.task_load,
            member.id,
        )

    return max(candidates, key=score)


def _payload_is_active(payload: PayloadProfile) -> bool:
    return bool(
        payload.active_task
        or payload.camera.recording
        or payload.gimbal.target_lock
        or payload.relay_active
        or payload.spotlight_on
        or (payload.coverage.mode and payload.coverage.mode != "idle")
    )


def _member_energy_locked(member: SwarmMember) -> bool:
    return bool(
        member.battery <= 0.0
        or member.role in {"returning_home", "safe_hold"}
        or member.following_status in {"battery_return_home", "energy_safe_hold", "fault_return_home", "fault_safe_hold"}
        or member.health_status in {"faulted", "lost", "degraded_protected"}
        or "kritik" in member.following_status.lower()
    )


def _stop_payload_for_energy_return(member: SwarmMember) -> None:
    if not _payload_is_active(member.payload):
        return
    payload = member.payload
    payload.active_task = None
    payload.camera.recording = False
    payload.gimbal.target_lock = False
    payload.relay_active = False
    payload.spotlight_on = False
    payload.media_log = [
        {
            "task": "energy_return_shutdown",
            "mode": payload.camera.mode,
            "sector": "battery_protection",
        },
        *payload.media_log,
    ][:10]


def _mark_member_fault(member: SwarmMember, fault_type: str, detail: str, *, protect: bool = True) -> None:
    member.health_status = "faulted" if protect else "degraded"
    member.fault_type = fault_type
    member.fault_detail = detail
    if protect:
        _stop_payload_for_energy_return(member)
        member.role = "returning_home"
        member.following_status = "fault_return_home"


def _candidate_operational(member: SwarmMember) -> bool:
    return not _member_energy_locked(member) and member.communication_quality >= 0.15 and member.trust_score >= 0.12


def _boid_status(member: SwarmMember, used_avoidance: int) -> str:
    if used_avoidance:
        return "boid_avoidance_priority"
    if abs(member.bank_angle_deg) > 12:
        return "boid_banking_turn"
    if member.is_leader:
        return "distributed_actor_lead"
    return "boid_actor"


def _bank_angle(vx: float, vy: float, ax: float, ay: float, limit: float) -> float:
    lateral = vx * ay - vy * ax
    speed = max(0.2, math.hypot(vx, vy))
    signed = math.degrees(math.atan(max(-4.0, min(4.0, lateral / (9.81 * speed)))))
    return max(-limit, min(limit, signed))


def _heading_deg(vx: float, vy: float) -> float:
    if abs(vx) + abs(vy) < 0.01:
        return 0.0
    return round((math.degrees(math.atan2(vy, vx)) + 360) % 360, 1)


def _add(left: tuple[float, float, float], right: tuple[float, float, float]) -> tuple[float, float, float]:
    return (left[0] + right[0], left[1] + right[1], left[2] + right[2])


def _sub(left: tuple[float, float, float], right: tuple[float, float, float]) -> tuple[float, float, float]:
    return (left[0] - right[0], left[1] - right[1], left[2] - right[2])


def _scale(vector: tuple[float, float, float], factor: float) -> tuple[float, float, float]:
    return (vector[0] * factor, vector[1] * factor, vector[2] * factor)


def _vector_length(vector: tuple[float, float, float]) -> float:
    return math.sqrt(vector[0] * vector[0] + vector[1] * vector[1] + vector[2] * vector[2])


def _limit_vector(vector: tuple[float, float, float], limit: float) -> tuple[float, float, float]:
    length = _vector_length(vector)
    if length <= limit or length <= 0.0001:
        return vector
    scale = limit / length
    return (vector[0] * scale, vector[1] * scale, vector[2] * scale)


def _clamp_boid_ticks(ticks: int | None) -> int:
    return max(1, min(MAX_BOID_TICKS, int(ticks or DEFAULT_BOID_TICKS)))


def _boid_response(decision: SwarmDecision) -> str:
    if not decision.accepted:
        return f"Boid akışı reddedildi: {decision.reason}"
    metrics = decision.boid_metrics
    return (
        "Dağıtık boid akışı uygulandı: "
        f"{metrics.get('ticks', 0)} adım, min ayrışma {metrics.get('min_separation_m', 0):.1f} m, "
        f"ortalama hız {metrics.get('avg_speed_mps', 0):.1f} m/sn."
    )


def _group_move_response(decision: SwarmDecision, intent: CommandIntent) -> str:
    if not decision.accepted:
        return f"Seçili grup hareketi uygulanmadı: {decision.reason}"
    dx = float(intent.x or 0.0)
    dy = float(intent.y or 0.0)
    distance = math.hypot(dx, dy)
    affected = ", ".join(decision.affected_member_ids or ([decision.affected_member_id] if decision.affected_member_id else []))
    is_solo = len(decision.affected_member_ids or []) == 1
    group_leader = decision.affected_member_id or decision.leader_id
    speed_capped = any(check.rule == "swarm.selection.speed" and check.status == RuleStatus.WARNING for check in decision.rule_checks)
    auto_return = any(check.rule == "swarm.battery.auto_return_home.applied" for check in decision.rule_checks)
    if intent.speed_mps is not None and speed_capped:
        speed_note = f" Hız hedefi {intent.speed_mps:.1f} m/sn; araç limiti nedeniyle sınırlandı."
    elif intent.speed_mps is not None:
        speed_note = f" Hız hedefi {intent.speed_mps:.1f} m/sn."
    else:
        speed_note = ""
    if auto_return:
        return f"{affected} için batarya koruması devreye girdi; görev hedefi iptal edilip eve dönüş uygulandı.{speed_note}"
    if "vertical_takeoff" in (intent.route_policy or "").split():
        return f"{affected} mevcut yatay konumunu koruyarak {float(intent.target_altitude or 10.0):.1f} m irtifaya çıktı.{speed_note}"
    if "absolute_target" in (intent.route_policy or "").split() and intent.x is not None and intent.y is not None:
        if is_solo:
            return (
                f"{affected} tekil görev olarak mutlak hedefe ilerledi: ({intent.x:.1f}, {intent.y:.1f}). "
                f"Ana lider {decision.leader_id} olarak korundu; diğer İHA'lar etkilenmedi.{speed_note}"
            )
        return (
            f"{affected} mutlak hedefe ilerledi: ({intent.x:.1f}, {intent.y:.1f}). "
            f"Grup lideri {group_leader}.{speed_note}"
        )
    if is_solo:
        return (
            f"{affected} mevcut konumundan {distance:.1f} m tekil hareket etti. "
            f"Ana lider {decision.leader_id} olarak korundu; diğer İHA'lar etkilenmedi.{speed_note}"
        )
    return f"{affected} mevcut konumundan {distance:.1f} m göreli hareket etti. Grup lideri {decision.leader_id}.{speed_note}"


def _sequence_split_response(decision: SwarmDecision) -> str:
    if not decision.accepted:
        return f"Sıralı ayrılma uygulanmadı: {decision.reason}"
    return decision.reason


def _payload_profile_for(profile: LeaderProfile, index: int, is_leader: bool = False) -> PayloadProfile:
    capabilities = set(PayloadCapability)
    return PayloadProfile(capabilities=sorted(capabilities, key=lambda item: item.value))


def _capability_for_task(task: PayloadTaskType) -> PayloadCapability:
    return {
        PayloadTaskType.START_RECORDING: PayloadCapability.CAMERA,
        PayloadTaskType.STOP_RECORDING: PayloadCapability.CAMERA,
        PayloadTaskType.TAKE_PHOTO: PayloadCapability.CAMERA,
        PayloadTaskType.THERMAL_SCAN: PayloadCapability.THERMAL,
        PayloadTaskType.LOCK_GIMBAL: PayloadCapability.GIMBAL,
        PayloadTaskType.MAPPING_SURVEY: PayloadCapability.MAPPING,
        PayloadTaskType.SPOTLIGHT_TARGET: PayloadCapability.SPOTLIGHT,
        PayloadTaskType.RELAY_LINK: PayloadCapability.RELAY,
        PayloadTaskType.CARGO_DELIVERY: PayloadCapability.CARGO,
        PayloadTaskType.AGRI_SCAN: PayloadCapability.AGRICULTURE,
        PayloadTaskType.INSPECTION_SCAN: PayloadCapability.INSPECTION,
    }[task]


def _select_payload_member(
    state: SwarmState,
    intent: CommandIntent,
    task: PayloadTaskType,
    capability: PayloadCapability,
) -> SwarmMember | None:
    requested_id = intent.target_member_id
    if requested_id == "leader":
        requested_id = state.leader_id
    if requested_id:
        return _member_by_id(state, requested_id)
    candidates = [
        member
        for member in state.members
        if capability in member.payload.capabilities and (task == PayloadTaskType.STOP_RECORDING or not _member_energy_locked(member))
    ]
    if not candidates:
        return None
    leader = _member_by_id(state, state.leader_id)
    if intent.x is not None and intent.y is not None:
        target_x = float(intent.x)
        target_y = float(intent.y)
        return max(
            candidates,
            key=lambda member: (
                1 - min(1.0, math.hypot(member.x - target_x, member.y - target_y) / 180),
                member.battery / 100,
                member.trust_score,
                -member.task_load,
            ),
        )
    if task in {
        PayloadTaskType.START_RECORDING,
        PayloadTaskType.STOP_RECORDING,
        PayloadTaskType.TAKE_PHOTO,
        PayloadTaskType.LOCK_GIMBAL,
        PayloadTaskType.SPOTLIGHT_TARGET,
    } and leader in candidates:
        return leader
    if task == PayloadTaskType.RELAY_LINK:
        return max(candidates, key=lambda member: (member.communication_quality, member.trust_score, member.battery))
    if task == PayloadTaskType.CARGO_DELIVERY:
        return max(candidates, key=lambda member: (member.battery, member.max_speed_mps, -member.task_load))
    if task in {PayloadTaskType.THERMAL_SCAN, PayloadTaskType.MAPPING_SURVEY, PayloadTaskType.AGRI_SCAN, PayloadTaskType.INSPECTION_SCAN}:
        return max(candidates, key=lambda member: (member.sensor_range_m, member.trust_score, -member.task_load))
    return max(candidates, key=lambda member: (member.trust_score, member.battery, member.communication_quality))


def _payload_storage_cost(task: PayloadTaskType) -> float:
    return {
        PayloadTaskType.START_RECORDING: 2.5,
        PayloadTaskType.STOP_RECORDING: 0.0,
        PayloadTaskType.TAKE_PHOTO: 0.8,
        PayloadTaskType.THERMAL_SCAN: 1.2,
        PayloadTaskType.LOCK_GIMBAL: 0.0,
        PayloadTaskType.MAPPING_SURVEY: 3.4,
        PayloadTaskType.SPOTLIGHT_TARGET: 0.0,
        PayloadTaskType.RELAY_LINK: 0.0,
        PayloadTaskType.CARGO_DELIVERY: 0.0,
        PayloadTaskType.AGRI_SCAN: 2.8,
        PayloadTaskType.INSPECTION_SCAN: 1.7,
    }[task]


def _payload_min_battery(task: PayloadTaskType) -> float:
    if task in {PayloadTaskType.TAKE_PHOTO, PayloadTaskType.STOP_RECORDING}:
        return 15
    if task in {PayloadTaskType.MAPPING_SURVEY, PayloadTaskType.CARGO_DELIVERY, PayloadTaskType.AGRI_SCAN, PayloadTaskType.INSPECTION_SCAN}:
        return 25
    return 20


def _payload_battery_cost(task: PayloadTaskType) -> float:
    return {
        PayloadTaskType.START_RECORDING: 0.6,
        PayloadTaskType.STOP_RECORDING: 0.1,
        PayloadTaskType.TAKE_PHOTO: 0.2,
        PayloadTaskType.THERMAL_SCAN: 1.1,
        PayloadTaskType.LOCK_GIMBAL: 0.3,
        PayloadTaskType.MAPPING_SURVEY: 1.8,
        PayloadTaskType.SPOTLIGHT_TARGET: 1.0,
        PayloadTaskType.RELAY_LINK: 0.8,
        PayloadTaskType.CARGO_DELIVERY: 2.2,
        PayloadTaskType.AGRI_SCAN: 1.6,
        PayloadTaskType.INSPECTION_SCAN: 1.3,
    }[task]


def _payload_task_load(task: PayloadTaskType) -> float:
    return {
        PayloadTaskType.START_RECORDING: 0.03,
        PayloadTaskType.STOP_RECORDING: -0.02,
        PayloadTaskType.TAKE_PHOTO: 0.01,
        PayloadTaskType.THERMAL_SCAN: 0.08,
        PayloadTaskType.LOCK_GIMBAL: 0.04,
        PayloadTaskType.MAPPING_SURVEY: 0.12,
        PayloadTaskType.SPOTLIGHT_TARGET: 0.07,
        PayloadTaskType.RELAY_LINK: 0.06,
        PayloadTaskType.CARGO_DELIVERY: 0.15,
        PayloadTaskType.AGRI_SCAN: 0.11,
        PayloadTaskType.INSPECTION_SCAN: 0.09,
    }[task]


def _payload_label(task: PayloadTaskType) -> str:
    return {
        PayloadTaskType.START_RECORDING: "Kamera kaydı",
        PayloadTaskType.STOP_RECORDING: "Kamera kaydı durduruldu",
        PayloadTaskType.TAKE_PHOTO: "Fotoğraf alımı",
        PayloadTaskType.THERMAL_SCAN: "Termal tarama",
        PayloadTaskType.LOCK_GIMBAL: "Gimbal hedef kilidi",
        PayloadTaskType.MAPPING_SURVEY: "Haritalama uçuşu",
        PayloadTaskType.SPOTLIGHT_TARGET: "Projektör hedef aydınlatma",
        PayloadTaskType.RELAY_LINK: "Mesh röle görevi",
        PayloadTaskType.CARGO_DELIVERY: "Kargo taşıma görevi",
        PayloadTaskType.AGRI_SCAN: "Tarımsal spektral tarama",
        PayloadTaskType.INSPECTION_SCAN: "Yakın inceleme taraması",
    }[task]


def _payload_detail(member: SwarmMember, task: PayloadTaskType, sector: str | None) -> str:
    suffix = f" · hedef {sector}" if sector else ""
    return f"{member.id} üzerinde {_payload_label(task).lower()} etkinleştirildi{suffix}."


def _select_leader(
    state: SwarmState,
    strategy: LeaderStrategy,
    leader_id: str | None,
    target_x: float | None,
    target_y: float | None,
) -> SwarmDecision:
    previous = state.leader_id
    if strategy == LeaderStrategy.MANUAL:
        candidate = _member_by_id(state, leader_id or "")
        if candidate is None:
            return SwarmDecision(
                accepted=False,
                status=DecisionStatus.REJECTED,
                reason=f"Manuel lider adayı bulunamadı: {leader_id or '-'}",
                previous_leader_id=previous,
                leader_id=previous,
                strategy=strategy,
                rule_checks=[_fail("swarm.leader.exists", "Lider adayı sürü üyeleri içinde yok.")],
            )
        return _candidate_decision(state, candidate, strategy, {candidate.id: 1.0})

    scores = _leader_scores(state, strategy, target_x, target_y)
    candidate_id = max(scores, key=scores.get)
    candidate = _member_by_id(state, candidate_id)
    if candidate is None:
        return SwarmDecision(
            accepted=False,
            status=DecisionStatus.REJECTED,
            reason="Lider seçimi için uygun aday bulunamadı.",
            previous_leader_id=previous,
            leader_id=previous,
            strategy=strategy,
            score_breakdown=scores,
            rule_checks=[_fail("swarm.leader.candidate", "Skor listesi boş veya geçersiz.")],
        )
    return _candidate_decision(state, candidate, strategy, scores)


def _candidate_decision(
    state: SwarmState,
    candidate: SwarmMember,
    strategy: LeaderStrategy,
    scores: dict[str, float],
) -> SwarmDecision:
    checks = [
        _pass("swarm.leader.exists", f"{candidate.id} sürü içinde mevcut."),
        _pass("swarm.leader.strategy", f"{strategy.value} stratejisi değerlendirildi."),
    ]
    accepted = True
    if candidate.battery < 15:
        checks.append(_fail("swarm.leader.battery", "Lider adayı kritik batarya seviyesinde."))
        accepted = False
    else:
        checks.append(_pass("swarm.leader.battery", "Lider adayı kritik batarya seviyesinin üzerinde."))
    if candidate.communication_quality < 0.15:
        checks.append(_fail("swarm.leader.communication", "Lider adayı mesh iletişim eşiğinin altında."))
        accepted = False
    else:
        checks.append(_pass("swarm.leader.communication", "Lider adayı mesh iletişim eşiğini karşılıyor."))
    if candidate.health_status in {"faulted", "lost", "degraded_protected"}:
        checks.append(_fail("swarm.leader.health", f"Lider adayı arıza korumasında: {candidate.fault_type or candidate.health_status}."))
        accepted = False
    else:
        checks.append(_pass("swarm.leader.health", "Lider adayı operasyonel sağlık durumunda."))
    return SwarmDecision(
        accepted=accepted,
        status=DecisionStatus.ACCEPTED if accepted else DecisionStatus.REJECTED,
        reason=(
            f"{candidate.id} lider olarak seçildi; profil {candidate.profile.value}."
            if accepted
            else f"{candidate.id} lider olarak seçilemedi."
        ),
        previous_leader_id=state.leader_id,
        leader_id=candidate.id if accepted else state.leader_id,
        strategy=strategy,
        score_breakdown={key: round(value, 3) for key, value in scores.items()},
        rule_checks=checks,
    )


def _leader_scores(
    state: SwarmState,
    strategy: LeaderStrategy,
    target_x: float | None,
    target_y: float | None,
) -> dict[str, float]:
    max_sensor = max((member.sensor_range_m for member in state.members), default=1)
    scores: dict[str, float] = {}
    for member in state.members:
        if not _candidate_operational(member):
            scores[member.id] = -1.0
            continue
        low_risk = 1 - member.risk_score
        low_load = 1 - member.task_load
        if strategy == LeaderStrategy.HIGHEST_BATTERY:
            score = member.battery / 100
        elif strategy == LeaderStrategy.BEST_COMMUNICATION:
            score = member.communication_quality
        elif strategy == LeaderStrategy.WIDEST_SENSOR:
            score = member.sensor_range_m / max_sensor
        elif strategy == LeaderStrategy.CLOSEST_TO_TARGET:
            tx = 0.0 if target_x is None else target_x
            ty = 0.0 if target_y is None else target_y
            distance = math.hypot(member.x - tx, member.y - ty)
            score = max(0.0, 1 - distance / 220)
        elif strategy == LeaderStrategy.LOWEST_RISK:
            score = low_risk
        else:
            score = (
                (member.battery / 100) * 0.24
                + member.communication_quality * 0.24
                + (member.sensor_range_m / max_sensor) * 0.16
                + member.trust_score * 0.18
                + low_load * 0.10
                + low_risk * 0.08
            )
        scores[member.id] = score
    return scores


def _set_leader(state: SwarmState, leader_id: str) -> None:
    previous_leader_id = state.leader_id
    for member in state.members:
        member.is_leader = member.id == leader_id
        if member.is_leader:
            member.role = "leader"
        elif (
            member.id == previous_leader_id
            and member.role not in {"returning_home", "safe_hold"}
            and member.health_status not in {"faulted", "lost", "degraded_protected"}
        ):
            member.role = _role_for(int(member.id.split("-")[-1]) - 1, member.profile)
    state.leader_id = leader_id


def _set_formation(
    state: SwarmState,
    formation: FormationType,
    spacing: float,
    contract: SafetyContract,
    *,
    member_ids: list[str] | None = None,
    leader_id: str | None = None,
) -> SwarmDecision:
    previous = state.formation
    checks: list[RuleCheck] = []
    accepted = True
    valid_member_ids = {member.id for member in state.members}
    selected_ids = [member_id for member_id in (member_ids or []) if member_id in valid_member_ids]
    if member_ids and len(selected_ids) < 2:
        checks.append(_fail("swarm.formation.scope", "Formasyon için en az iki geçerli İHA gerekir."))
        return SwarmDecision(
            accepted=False,
            status=DecisionStatus.REJECTED,
            reason="Formasyon kapsamı geçerli değil.",
            leader_id=state.leader_id,
            rule_checks=checks,
            affected_member_ids=selected_ids,
        )
    if spacing < previous.min_separation_m:
        checks.append(_fail("swarm.formation.spacing", "Formasyon aralığı minimum ayrışma limitinin altında."))
        accepted = False
    else:
        checks.append(_pass("swarm.formation.spacing", "Formasyon aralığı minimum ayrışma limitini karşılıyor."))
    if spacing > 46:
        checks.append(_fail("swarm.formation.spread", "Formasyon aralığı araştırma sahası için aşırı geniş."))
        accepted = False
    else:
        checks.append(_pass("swarm.formation.spread", "Formasyon aralığı araştırma sahası içinde yönetilebilir."))
    if not accepted:
        decision = SwarmDecision(
            accepted=False,
            status=DecisionStatus.REJECTED,
            reason="Formasyon parametreleri güvenli değil.",
            leader_id=state.leader_id,
            rule_checks=checks,
            affected_member_ids=selected_ids,
        )
        return decision
    state.formation = previous.model_copy(update={"type": formation, "spacing_m": round(spacing, 2)})
    if selected_ids:
        _apply_formation_to_scope(state, selected_ids, leader_id)
    else:
        _apply_formation(state)
    checks.extend(_formation_rule_checks(state, contract, member_ids=selected_ids or None))
    accepted = not any(check.status == RuleStatus.FAILED for check in checks)
    return SwarmDecision(
        accepted=accepted,
        status=DecisionStatus.ACCEPTED if accepted else DecisionStatus.REJECTED,
        reason=(
            f"Formasyon {formation.value} olarak güncellendi."
            if accepted
            else "Formasyon güncellemesi saha sözleşmesini ihlal ediyor."
        ),
        leader_id=state.leader_id,
        rule_checks=checks,
        affected_member_ids=selected_ids,
    )


def _simulate_event(
    state: SwarmState,
    event_type: SwarmEventType,
    contract: SafetyContract,
    *,
    requested_member_id: str | None = None,
) -> SwarmDecision:
    rng = random.Random(state.seed + state.tick * 97 + sum(ord(char) for char in event_type.value))
    state.tick += 1
    affected = _member_by_id(state, requested_member_id) if requested_member_id else None
    if affected is None:
        affected = _select_event_member(state, event_type, rng)
    event = SwarmEvent(
        id=f"EVT-{state.tick:04d}",
        type=event_type,
        label=_event_label(event_type),
        severity=_event_severity(event_type),
        x=round(rng.uniform(-78, 78), 1),
        y=round(rng.uniform(-78, 78), 1),
        radius_m=round(rng.uniform(12, 32), 1),
        affected_member_id=affected.id if affected else None,
        detail=_event_detail(event_type, affected),
        tick=state.tick,
    )
    previous_leader_id = state.leader_id
    checks = [_pass("swarm.event.deterministic", "Olay deterministik seed ile üretildi.")]
    auto_strategy: LeaderStrategy | None = None
    if affected:
        _apply_event_effect(affected, event_type)
        affected.risk_score = _member_risk(affected)
        checks.append(_pass("swarm.event.effect_applied", f"{affected.id} üzerinde {event_type.value} etkisi işlendi."))
    if event_type == SwarmEventType.LEADER_BATTERY_DROP:
        auto_strategy = LeaderStrategy.HIGHEST_BATTERY
    elif event_type in {SwarmEventType.COMMUNICATION_LOSS, SwarmEventType.LEADER_LOSS, SwarmEventType.MOTOR_FAULT, SwarmEventType.PAYLOAD_FAULT} and affected and affected.id == state.leader_id:
        auto_strategy = LeaderStrategy.BEST_COMMUNICATION
    elif event_type == SwarmEventType.NFZ_APPROACH:
        event.x, event.y, event.radius_m = 50.0, 52.0, 18.0
        checks.append(_pass("swarm.event.nfz_proximity", "NFZ yaklaşımı risk olayı olarak işaretlendi."))
    if auto_strategy:
        leader_decision = _select_leader(state, auto_strategy, None, event.x, event.y)
        checks.extend(leader_decision.rule_checks)
        if leader_decision.accepted and leader_decision.leader_id:
            _set_leader(state, leader_decision.leader_id)
            checks.append(
                _warn(
                    "swarm.event.leader_handoff",
                    f"{previous_leader_id} olay nedeniyle görev liderliğinden ayrıldı; yeni lider {leader_decision.leader_id}.",
                )
            )
            formation_checks, compacted = _fit_formation_inside_contract(state, contract)
            checks.extend(formation_checks)
            if compacted:
                checks.append(
                    _warn(
                        "swarm.formation.auto_compact",
                        f"Olay sonrası lider değişimi için formasyon aralığı {state.formation.spacing_m:.1f} m değerine sıkıştırıldı.",
                    )
                )
        elif affected and affected.id == previous_leader_id:
            checks.append(
                _fail(
                    "swarm.event.leader_handoff_unavailable",
                    f"{previous_leader_id} olay sonrası uygun yedek lider bulunamadı; ilgili ekip güvenli beklemeye alınmalı.",
                )
            )
    else:
        formation_checks, compacted = _fit_formation_inside_contract(state, contract)
        checks.extend(formation_checks)
        if compacted:
            checks.append(
                _warn(
                    "swarm.formation.auto_compact",
                    f"Olay sonrası formasyon aralığı {state.formation.spacing_m:.1f} m değerine sıkıştırıldı.",
                )
            )
    if event_type in {
        SwarmEventType.LEADER_LOSS,
        SwarmEventType.MOTOR_FAULT,
        SwarmEventType.PAYLOAD_FAULT,
        SwarmEventType.GPS_DRIFT,
        SwarmEventType.SENSOR_FAULT,
        SwarmEventType.COMMUNICATION_LOSS,
    }:
        checks = [
            check.model_copy(
                update={
                    "status": RuleStatus.WARNING,
                    "detail": f"{check.detail} Arıza olayı accepted kaldı; ilgili araç koruma moduna ayrıldı ve ekip yeniden planlamaya alınır.",
                }
            )
            if check.rule == "swarm.formation.separation" and check.status == RuleStatus.FAILED
            else check
            for check in checks
        ]
    state.events = [event, *state.events][:20]
    accepted = not any(check.status == RuleStatus.FAILED for check in checks)
    return SwarmDecision(
        accepted=accepted,
        status=DecisionStatus.ACCEPTED if accepted else DecisionStatus.REJECTED,
        reason=event.detail,
        previous_leader_id=previous_leader_id if previous_leader_id != state.leader_id else None,
        leader_id=state.leader_id,
        affected_member_id=affected.id if affected else None,
        strategy=auto_strategy,
        rule_checks=checks,
        event=event,
    )


def _apply_payload_task(state: SwarmState, intent: CommandIntent, contract: SafetyContract) -> SwarmDecision:
    _ensure_payload_profiles(state)
    task = intent.payload_task
    if task is None:
        return SwarmDecision(
            accepted=False,
            status=DecisionStatus.REJECTED,
            reason="Payload görevi belirtilmedi.",
            leader_id=state.leader_id,
            payload_task=None,
            rule_checks=[_fail("swarm.payload.task", "Kamera/sensör/rol görevi net değil.")],
        )
    capability = intent.payload_capability or _capability_for_task(task)
    target = _select_payload_member(state, intent, task, capability)
    checks: list[RuleCheck] = [
        _pass("swarm.payload.task", f"{task.value} payload görevi ayrıştırıldı."),
    ]
    if target is None:
        return SwarmDecision(
            accepted=False,
            status=DecisionStatus.REJECTED,
            reason=f"{capability.value} kabiliyetine sahip uygun İHA bulunamadı.",
            leader_id=state.leader_id,
            payload_task=task,
            payload_capability=capability,
            target_sector=intent.target_sector,
            rule_checks=[*checks, _fail("swarm.payload.capability", "Sürü içinde gerekli payload kabiliyeti yok.")],
        )
    if _member_energy_locked(target) and task != PayloadTaskType.STOP_RECORDING:
        checks.append(
            _fail(
                "swarm.payload.energy_lock",
                f"{target.id} batarya korumasında/eve dönüşte olduğu için yeni payload görevi alamaz.",
            )
        )
    if capability not in target.payload.capabilities:
        checks.append(_fail("swarm.payload.capability", f"{target.id} üzerinde {capability.value} kabiliyeti yok."))
    else:
        checks.append(_pass("swarm.payload.capability", f"{target.id} {capability.value} kabiliyetini taşıyor."))
    storage_cost = _payload_storage_cost(task)
    projected_storage = target.payload.camera.storage_used_percent + storage_cost
    if projected_storage > 100:
        checks.append(_fail("swarm.payload.storage", "Kamera depolama alanı bu görev için yeterli değil."))
    elif projected_storage > 90:
        checks.append(_warn("swarm.payload.storage", "Depolama alanı sınıra yaklaştı."))
    else:
        checks.append(_pass("swarm.payload.storage", "Payload depolama marjı yeterli."))
    min_battery = _payload_min_battery(task)
    if target.battery < min_battery:
        checks.append(_fail("swarm.payload.battery", f"{target.id} bataryası payload görevi için düşük: %{target.battery:.1f}."))
    else:
        checks.append(_pass("swarm.payload.battery", f"{target.id} bataryası %{target.battery:.1f}; eşik %{min_battery:.0f}."))
    task_x = target.x if intent.x is None else float(intent.x)
    task_y = target.y if intent.y is None else float(intent.y)
    if contract.distance_from_home(task_x, task_y) > contract.limits.max_distance_from_home_m:
        checks.append(_pass("swarm.payload.geofence", f"Serbest simülasyon modu: {target.id} payload hedefi görev yarıçapı dışında olsa da yürütüldü."))
    else:
        checks.append(_pass("swarm.payload.geofence", f"{target.id} payload hedefi görev yarıçapı içinde."))
    zone = contract.no_fly_zone_for(task_x, task_y)
    if zone is not None:
        checks.append(
            _fail(
                "swarm.payload.nfz",
                f"{target.id} payload görevi {zone.name} hassas tamponunda yürütülemez.",
            )
        )
    else:
        checks.append(_pass("swarm.payload.position", f"{target.id} payload hedefi saha sözleşmesi içinde."))
    accepted = not any(check.status == RuleStatus.FAILED for check in checks)
    if not accepted:
        return SwarmDecision(
            accepted=False,
            status=DecisionStatus.REJECTED,
            reason=f"{target.id} için payload görevi reddedildi.",
            leader_id=state.leader_id,
            payload_task=task,
            payload_capability=capability,
            affected_member_id=target.id,
            target_sector=intent.target_sector,
            rule_checks=checks,
        )
    state.tick += 1
    if intent.x is not None and intent.y is not None:
        target.x = round(float(intent.x), 2)
        target.y = round(float(intent.y), 2)
        target.target_x = target.x
        target.target_y = target.y
        if intent.target_altitude is not None:
            target.altitude = round(float(intent.target_altitude), 2)
    _mutate_payload_state(state, target, task, capability, intent.target_sector)
    target.battery = round(max(0.0, target.battery - _payload_battery_cost(task)), 1)
    target.task_load = round(max(0.0, min(1.0, target.task_load + _payload_task_load(task))), 2)
    target.risk_score = _member_risk(target)
    event = SwarmEvent(
        id=f"EVT-{state.tick:04d}",
        type=SwarmEventType.PAYLOAD_TASK,
        label=_payload_label(task),
        severity=RiskLevel.LOW if task in {PayloadTaskType.TAKE_PHOTO, PayloadTaskType.STOP_RECORDING} else RiskLevel.MEDIUM,
        x=target.x,
        y=target.y,
        radius_m=max(10.0, target.sensor_range_m * 0.42),
        affected_member_id=target.id,
        detail=_payload_detail(target, task, intent.target_sector),
        tick=state.tick,
    )
    state.events = [event, *state.events][:20]
    return SwarmDecision(
        accepted=True,
        status=DecisionStatus.ACCEPTED,
        reason=event.detail,
        leader_id=state.leader_id,
        rule_checks=checks,
        event=event,
        payload_task=task,
        payload_capability=capability,
        affected_member_id=target.id,
        target_sector=intent.target_sector,
    )


def _mutate_payload_state(
    state: SwarmState,
    member: SwarmMember,
    task: PayloadTaskType,
    capability: PayloadCapability,
    sector: str | None,
) -> None:
    payload = member.payload
    payload.active_task = None if task == PayloadTaskType.STOP_RECORDING else task
    payload.camera.storage_used_percent = round(min(100.0, payload.camera.storage_used_percent + _payload_storage_cost(task)), 1)
    if task == PayloadTaskType.START_RECORDING:
        payload.camera.recording = True
        payload.camera.mode = "visible"
    elif task == PayloadTaskType.STOP_RECORDING:
        payload.camera.recording = False
    elif task == PayloadTaskType.TAKE_PHOTO:
        payload.camera.photo_count += 1
        payload.camera.mode = "visible"
    elif task == PayloadTaskType.THERMAL_SCAN:
        payload.camera.mode = "thermal"
        payload.coverage.mode = "thermal"
        payload.coverage.thermal_hotspots = (state.seed + state.tick + int(member.id.split("-")[-1])) % 4
        payload.coverage.coverage_percent = round(min(100.0, payload.coverage.coverage_percent + 14), 1)
    elif task == PayloadTaskType.LOCK_GIMBAL:
        payload.gimbal.target_lock = True
        payload.gimbal.tracking_target_id = sector or "search-target"
        payload.gimbal.pitch = -42.0
    elif task == PayloadTaskType.MAPPING_SURVEY:
        payload.camera.mode = "mapping"
        payload.coverage.mode = "mapping"
        payload.coverage.last_sector = sector or "sector-alpha"
        payload.coverage.coverage_percent = round(min(100.0, payload.coverage.coverage_percent + 24), 1)
        payload.coverage.mapped_area_m2 = round(payload.coverage.mapped_area_m2 + 1800, 1)
    elif task == PayloadTaskType.SPOTLIGHT_TARGET:
        payload.spotlight_on = True
        payload.gimbal.target_lock = True
        payload.gimbal.tracking_target_id = sector or "priority-target"
    elif task == PayloadTaskType.RELAY_LINK:
        payload.relay_active = True
        member.communication_quality = round(min(1.0, member.communication_quality + 0.08), 2)
    elif task == PayloadTaskType.CARGO_DELIVERY:
        payload.cargo_mass_kg = 1.2
        payload.gimbal.target_lock = False
    elif task == PayloadTaskType.AGRI_SCAN:
        payload.camera.mode = "multispectral"
        payload.coverage.mode = "agriculture"
        payload.coverage.last_sector = sector or "sector-bravo"
        payload.coverage.coverage_percent = round(min(100.0, payload.coverage.coverage_percent + 18), 1)
        payload.coverage.mapped_area_m2 = round(payload.coverage.mapped_area_m2 + 2200, 1)
    elif task == PayloadTaskType.INSPECTION_SCAN:
        payload.camera.mode = "inspection"
        payload.camera.zoom_level = max(payload.camera.zoom_level, 4.0)
        payload.gimbal.target_lock = True
        payload.gimbal.tracking_target_id = sector or "building-cluster"
        payload.coverage.mode = "inspection"
        payload.coverage.coverage_percent = round(min(100.0, payload.coverage.coverage_percent + 12), 1)
    payload.media_log = [
        {
            "id": f"MED-{state.tick:04d}-{member.id}",
            "task": task.value,
            "sector": sector,
            "x": member.x,
            "y": member.y,
            "altitude": member.altitude,
            "mode": payload.camera.mode,
        },
        *payload.media_log,
    ][:10]


def _seed_distributed_flock(state: SwarmState) -> None:
    state.formation.behavior_mode = "distributed_boids"
    state.formation.boid.enabled = True
    spacing = max(state.formation.min_separation_m * 1.8, min(state.formation.spacing_m, 16.0))
    for index, member in enumerate(state.members):
        ring = index // 8
        angle = (index / max(1, state.size)) * math.tau + (ring * 0.28)
        radius = spacing * (1.0 + (index % 4) * 0.22 + ring * 0.44)
        member.x = round(DEFAULT_HOME_X + math.cos(angle) * radius, 2)
        member.y = round(DEFAULT_HOME_Y + math.sin(angle) * radius, 2)
        member.altitude = round(10.0 + (index % 5) * 1.2, 2)
        member.vx = round(math.cos(angle + math.pi / 2) * min(member.max_speed_mps * 0.34, 3.0), 2)
        member.vy = round(math.sin(angle + math.pi / 2) * min(member.max_speed_mps * 0.34, 3.0), 2)
        member.vz = round(0.12 * math.sin(index + 1), 2)
        member.heading_deg = _heading_deg(member.vx, member.vy)
        member.bank_angle_deg = 0.0
        member.following_status = "distributed_actor_lead" if member.is_leader else "boid_actor"
        member.risk_score = _member_risk(member)
    _assign_boid_targets(state, SafetyContract())


def _apply_formation(state: SwarmState) -> None:
    leader = _member_by_id(state, state.leader_id)
    if leader is None:
        return
    if state.formation.type == FormationType.DISTRIBUTED_FLOCK:
        _seed_distributed_flock(state)
        return
    profile_scale = {
        LeaderProfile.SCOUT: 1.22,
        LeaderProfile.ENERGY_SAVER: 0.84,
        LeaderProfile.COMMS_ANCHOR: 1.0,
        LeaderProfile.FAST_RESPONDER: 1.12,
        LeaderProfile.SAFETY_GUARD: 1.34,
        LeaderProfile.BALANCED: 1.0,
    }[leader.profile]
    spacing = round(state.formation.spacing_m * profile_scale, 2)
    state.formation.follow_delay_s = 0.75 if leader.profile == LeaderProfile.FAST_RESPONDER else 1.55 if leader.profile == LeaderProfile.SAFETY_GUARD else 1.2
    state.formation.leader_deviation_tolerance_m = 11 if leader.profile == LeaderProfile.SCOUT else 6 if leader.profile == LeaderProfile.SAFETY_GUARD else 8
    state.formation.behavior_mode = "leader_follow"
    state.formation.boid.enabled = False
    ordered = [leader, *[member for member in state.members if member.id != leader.id]]
    offsets = _formation_offsets(state.formation.type, len(ordered), spacing)
    for member, (dx, dy) in zip(ordered, offsets):
        if not member.is_leader and _member_energy_locked(member):
            member.risk_score = _member_risk(member)
            continue
        if member.is_leader:
            member.following_status = _leader_status(member.profile)
            member.altitude = max(member.altitude, 10.0)
        else:
            member.x = round(leader.x + dx, 2)
            member.y = round(leader.y + dy, 2)
            member.altitude = round(max(6.0, leader.altitude + (abs(dx) % 3) * 0.4), 2)
            member.following_status = _follower_status(member, leader)
        member.target_x = leader.target_x
        member.target_y = leader.target_y
        member.risk_score = _member_risk(member)


def _apply_formation_to_scope(state: SwarmState, member_ids: list[str], leader_id: str | None = None) -> None:
    selected = [_member_by_id(state, member_id) for member_id in member_ids]
    selected_members = [member for member in selected if member is not None]
    if len(selected_members) < 2:
        return
    leader = next((member for member in selected_members if member.id == leader_id), None)
    if leader is None:
        leader = next((member for member in selected_members if member.is_leader), None)
    if leader is None:
        leader = selected_members[0]
    if state.formation.type == FormationType.DISTRIBUTED_FLOCK:
        _seed_distributed_flock_for_scope(state, selected_members, leader)
        return
    profile_scale = {
        LeaderProfile.SCOUT: 1.22,
        LeaderProfile.ENERGY_SAVER: 0.84,
        LeaderProfile.COMMS_ANCHOR: 1.0,
        LeaderProfile.FAST_RESPONDER: 1.12,
        LeaderProfile.SAFETY_GUARD: 1.34,
        LeaderProfile.BALANCED: 1.0,
    }[leader.profile]
    spacing = round(state.formation.spacing_m * profile_scale, 2)
    state.formation.follow_delay_s = 0.75 if leader.profile == LeaderProfile.FAST_RESPONDER else 1.55 if leader.profile == LeaderProfile.SAFETY_GUARD else 1.2
    state.formation.leader_deviation_tolerance_m = 11 if leader.profile == LeaderProfile.SCOUT else 6 if leader.profile == LeaderProfile.SAFETY_GUARD else 8
    state.formation.behavior_mode = "group_formation"
    state.formation.boid.enabled = False
    ordered = [leader, *[member for member in selected_members if member.id != leader.id]]
    offsets = _formation_offsets(state.formation.type, len(ordered), spacing)
    for member, (dx, dy) in zip(ordered, offsets):
        if member.id != leader.id and _member_energy_locked(member):
            member.risk_score = _member_risk(member)
            continue
        if member.id == leader.id:
            member.following_status = "group_leader_direct"
            member.altitude = max(member.altitude, 10.0)
        else:
            member.x = round(leader.x + dx, 2)
            member.y = round(leader.y + dy, 2)
            member.altitude = round(max(6.0, leader.altitude + (abs(dx) % 3) * 0.4), 2)
            member.following_status = "group_task_direct"
        member.target_x = leader.target_x
        member.target_y = leader.target_y
        member.risk_score = _member_risk(member)


def _seed_distributed_flock_for_scope(state: SwarmState, members: list[SwarmMember], leader: SwarmMember) -> None:
    state.formation.behavior_mode = "distributed_boids"
    state.formation.boid.enabled = True
    spacing = max(state.formation.min_separation_m * 1.8, min(state.formation.spacing_m, 16.0))
    for index, member in enumerate(members):
        angle = (index / max(1, len(members))) * math.tau
        radius = 0.0 if member.id == leader.id else spacing * (1.0 + (index % 3) * 0.25)
        member.x = round(leader.x + math.cos(angle) * radius, 2)
        member.y = round(leader.y + math.sin(angle) * radius, 2)
        member.altitude = round(max(10.0, leader.altitude) + (index % 4) * 0.9, 2)
        member.vx = round(math.cos(angle + math.pi / 2) * min(member.max_speed_mps * 0.34, 3.0), 2)
        member.vy = round(math.sin(angle + math.pi / 2) * min(member.max_speed_mps * 0.34, 3.0), 2)
        member.vz = round(0.1 * math.sin(index + 1), 2)
        member.heading_deg = _heading_deg(member.vx, member.vy)
        member.bank_angle_deg = 0.0
        member.following_status = "distributed_actor_lead" if member.id == leader.id else "boid_actor"
        member.risk_score = _member_risk(member)


def _formation_offsets(formation: FormationType, count: int, spacing: float) -> list[tuple[float, float]]:
    offsets = [(0.0, 0.0)]
    follower_count = count - 1
    if formation == FormationType.LINE:
        start = -(follower_count - 1) / 2
        offsets.extend(((start + index) * spacing, -spacing) for index in range(follower_count))
    elif formation == FormationType.GRID:
        columns = max(2, math.ceil(math.sqrt(max(1, follower_count))))
        for index in range(follower_count):
            col = index % columns
            row = index // columns
            offsets.append(((col - (columns - 1) / 2) * spacing, -(row + 1) * spacing))
    elif formation == FormationType.ORBIT:
        radius = spacing * 1.45
        for index in range(follower_count):
            angle = (math.pi * 2 * index) / max(1, follower_count)
            offsets.append((math.cos(angle) * radius, math.sin(angle) * radius))
    elif formation == FormationType.SEARCH_SWEEP:
        for index in range(follower_count):
            row = index // 3
            col = index % 3
            offsets.append(((col - 1) * spacing * 1.35, -(row + 1) * spacing * 0.85))
    elif formation == FormationType.ESCORT:
        pattern = [(-1, -0.7), (1, -0.7), (-1.8, -1.5), (1.8, -1.5), (0, -2.1)]
        for index in range(follower_count):
            px, py = pattern[index % len(pattern)]
            row = index // len(pattern)
            offsets.append((px * spacing, (py - row * 0.9) * spacing))
    elif formation == FormationType.RETURN_COLUMN:
        offsets.extend((0.0, -(index + 1) * spacing) for index in range(follower_count))
    elif formation == FormationType.DISTRIBUTED_FLOCK:
        for index in range(follower_count):
            angle = (math.tau * index) / max(1, follower_count)
            radius = spacing * (1.15 + (index % 3) * 0.28)
            offsets.append((math.cos(angle) * radius, math.sin(angle) * radius))
    else:
        for index in range(follower_count):
            side = -1 if index % 2 == 0 else 1
            depth = (index // 2) + 1
            offsets.append((side * depth * spacing * 0.82, -depth * spacing))
    return offsets


def _formation_rule_checks(state: SwarmState, contract: SafetyContract, member_ids: list[str] | None = None) -> list[RuleCheck]:
    checks: list[RuleCheck] = []
    failures = 0
    scoped_members = [member for member in state.members if member_ids is None or member.id in member_ids]
    for member in scoped_members:
        if contract.distance_from_home(member.x, member.y) > contract.limits.max_distance_from_home_m:
            failures += 1
        if contract.no_fly_zone_for(member.x, member.y) is not None:
            failures += 1
    if failures:
        checks.append(_pass("swarm.formation.contract", f"Serbest simülasyon modu: {failures} sözleşme sınırı formasyonu durdurmadı."))
    else:
        checks.append(_pass("swarm.formation.contract", "Formasyon hedefleri serbest simülasyon sahasına işlendi."))
    min_distance = _min_member_distance(state, member_ids=member_ids)
    if min_distance < state.formation.min_separation_m:
        checks.append(_fail("swarm.formation.separation", f"Minimum ayrışma {min_distance:.1f} m; limit {state.formation.min_separation_m:.1f} m."))
    else:
        checks.append(_pass("swarm.formation.separation", f"Minimum ayrışma {min_distance:.1f} m."))
    return checks


def _fit_formation_inside_contract(state: SwarmState, contract: SafetyContract) -> tuple[list[RuleCheck], bool]:
    original_spacing = state.formation.spacing_m
    min_spacing = max(state.formation.min_separation_m, 6.0)
    candidate_spacings = [original_spacing]
    candidate_spacings.extend(
        value
        for value in (17.0, 16.0, 15.0, 14.0, 13.0, 12.0, 11.0, 10.0, min_spacing)
        if min_spacing <= value <= original_spacing
    )
    seen: set[float] = set()
    for spacing in candidate_spacings:
        rounded_spacing = round(spacing, 2)
        if rounded_spacing in seen:
            continue
        seen.add(rounded_spacing)
        trial = state.model_copy(deep=True)
        trial.formation = trial.formation.model_copy(update={"spacing_m": rounded_spacing})
        _apply_formation(trial)
        checks = _formation_rule_checks(trial, contract)
        if not any(check.status == RuleStatus.FAILED for check in checks):
            state.formation = trial.formation
            state.members = trial.members
            return checks, rounded_spacing != round(original_spacing, 2)
    _apply_formation(state)
    return _formation_rule_checks(state, contract), False


def _min_member_distance(state: SwarmState, member_ids: list[str] | None = None) -> float:
    members = [member for member in state.members if member_ids is None or member.id in member_ids]
    if len(members) < 2:
        return 999.0
    distances = []
    for index, left in enumerate(members):
        for right in members[index + 1 :]:
            distances.append(math.hypot(left.x - right.x, left.y - right.y))
    return min(distances)


def _min_moved_member_distance_with_targets(state: SwarmState, targets: dict[str, tuple[float, float, float]]) -> float:
    if len(state.members) < 2 or not targets:
        return 999.0
    projected: list[tuple[str, float, float]] = []
    for member in state.members:
        if member.id in targets:
            x, y, _altitude = targets[member.id]
            projected.append((member.id, x, y))
        else:
            projected.append((member.id, member.x, member.y))
    distances: list[float] = []
    for index, (left_id, left_x, left_y) in enumerate(projected):
        for right_id, right_x, right_y in projected[index + 1 :]:
            if left_id not in targets and right_id not in targets:
                continue
            distances.append(math.hypot(left_x - right_x, left_y - right_y))
    return min(distances) if distances else 999.0


def _min_boid_distance(state: SwarmState) -> float:
    if len(state.members) < 2:
        return 999.0
    distances = []
    for index, left in enumerate(state.members):
        for right in state.members[index + 1 :]:
            distances.append(
                math.sqrt(
                    (left.x - right.x) ** 2
                    + (left.y - right.y) ** 2
                    + ((left.altitude - right.altitude) * 0.65) ** 2
                )
            )
    return min(distances)


def _select_event_member(state: SwarmState, event_type: SwarmEventType, rng: random.Random) -> SwarmMember | None:
    if not state.members:
        return None
    leader = _member_by_id(state, state.leader_id)
    if event_type in {SwarmEventType.LEADER_BATTERY_DROP, SwarmEventType.LEADER_LOSS}:
        return leader
    followers = [member for member in state.members if not member.is_leader]
    return rng.choice(followers or state.members)


def _apply_event_effect(member: SwarmMember, event_type: SwarmEventType) -> None:
    if event_type == SwarmEventType.COMMUNICATION_LOSS:
        member.communication_quality = round(max(0.02, member.communication_quality - 0.46), 2)
        member.following_status = "communication_degraded"
        if member.communication_quality < 0.15:
            _mark_member_fault(member, event_type.value, "Mesh bağlantısı operasyon eşiğinin altına düştü.")
    elif event_type == SwarmEventType.LEADER_BATTERY_DROP:
        member.battery = round(max(0.0, member.battery - 45), 1)
        member.following_status = "energy_critical"
        if member.battery < 15:
            member.health_status = "degraded_protected"
            member.fault_type = "battery_margin"
            member.fault_detail = "Lider batarya marjı kritik seviyeye düştü."
    elif event_type == SwarmEventType.GPS_DRIFT:
        member.x = round(member.x + 7.5, 2)
        member.y = round(member.y - 5.5, 2)
        member.following_status = "gps_drift"
        _mark_member_fault(member, event_type.value, "GPS sapması nedeniyle yeni görev kilitlendi.")
    elif event_type == SwarmEventType.WIND_CELL:
        member.task_load = round(min(1.0, member.task_load + 0.18), 2)
        member.following_status = "wind_hold"
    elif event_type == SwarmEventType.FOLLOWER_LAG:
        member.task_load = round(min(1.0, member.task_load + 0.35), 2)
        member.following_status = "lagging"
    elif event_type == SwarmEventType.SENSOR_FAULT:
        member.sensor_range_m = round(max(8.0, member.sensor_range_m * 0.55), 1)
        member.trust_score = round(max(0.0, member.trust_score - 0.18), 2)
        member.following_status = "sensor_degraded"
        _mark_member_fault(member, event_type.value, "Sensör kapsama güvenilirliği düştü.")
    elif event_type == SwarmEventType.MOTOR_FAULT:
        member.vx = 0.0
        member.vy = 0.0
        member.vz = 0.0
        member.max_speed_mps = round(max(0.0, member.max_speed_mps * 0.25), 1)
        _mark_member_fault(member, event_type.value, "Motor/hareket arızası nedeniyle korumalı dönüşe alındı.")
    elif event_type == SwarmEventType.PAYLOAD_FAULT:
        _mark_member_fault(member, event_type.value, "Payload arızası nedeniyle aktif faydalı yük kapatıldı.")
    elif event_type == SwarmEventType.LEADER_LOSS:
        member.communication_quality = 0.03
        member.trust_score = 0.08
        member.following_status = "leader_lost"
        _mark_member_fault(member, event_type.value, "Lider kaybı nedeniyle araç görevden ayrıldı.")
    else:
        member.task_load = round(min(1.0, member.task_load + 0.1), 2)
        member.following_status = event_type.value


def _event_label(event_type: SwarmEventType) -> str:
    return {
        SwarmEventType.COMMUNICATION_LOSS: "Mesh iletişim zayıflaması",
        SwarmEventType.LEADER_BATTERY_DROP: "Lider batarya düşüşü",
        SwarmEventType.GPS_DRIFT: "GPS sapması",
        SwarmEventType.WIND_CELL: "Rüzgar hücresi",
        SwarmEventType.FOLLOWER_LAG: "Takipçi gecikmesi",
        SwarmEventType.OBSTACLE_DETECTED: "Engel algılama",
        SwarmEventType.NFZ_APPROACH: "NFZ yaklaşımı",
        SwarmEventType.SENSOR_FAULT: "Sensör arızası",
        SwarmEventType.MOTOR_FAULT: "Motor/hareket arızası",
        SwarmEventType.PAYLOAD_FAULT: "Payload arızası",
        SwarmEventType.PAYLOAD_TASK: "Payload görevi",
        SwarmEventType.PRIORITY_SHIFT: "Hedef önceliği değişimi",
        SwarmEventType.LEADER_LOSS: "Lider kaybı",
        SwarmEventType.BOID_FLOW: "Dağıtık boid akışı",
    }[event_type]


def _event_detail(event_type: SwarmEventType, member: SwarmMember | None) -> str:
    target = f" {member.id}" if member else ""
    return {
        SwarmEventType.COMMUNICATION_LOSS: f"{target} için mesh iletişim kalitesi düştü.",
        SwarmEventType.LEADER_BATTERY_DROP: "Liderin batarya marjı kritik şekilde azaldı; liderlik yeniden değerlendirildi.",
        SwarmEventType.GPS_DRIFT: f"{target} için GPS sapması simüle edildi.",
        SwarmEventType.WIND_CELL: "Rota üzerinde rüzgar hücresi oluştu.",
        SwarmEventType.FOLLOWER_LAG: f"{target} takip gecikmesine girdi.",
        SwarmEventType.OBSTACLE_DETECTED: "Engel algılandı ve olay akışına işlendi.",
        SwarmEventType.NFZ_APPROACH: "Sürü NFZ yaklaşım eşiğine girdi; risk izleme artırıldı.",
        SwarmEventType.SENSOR_FAULT: f"{target} sensör kapsama kaybı yaşadı.",
        SwarmEventType.MOTOR_FAULT: f"{target} motor/hareket arızasıyla koruma moduna alındı.",
        SwarmEventType.PAYLOAD_FAULT: f"{target} payload arızasıyla faydalı yükü kapatıldı.",
        SwarmEventType.PAYLOAD_TASK: f"{target} üzerinde payload görevi yürütüldü.",
        SwarmEventType.PRIORITY_SHIFT: "Arama hedefi önceliği değişti; lider profiliyle uyum kontrol edildi.",
        SwarmEventType.LEADER_LOSS: "Lider kaybı simüle edildi; yedek lider seçimi çalıştırıldı.",
        SwarmEventType.BOID_FLOW: "Dağıtık boid akışı separation/alignment/cohesion kurallarıyla simüle edildi.",
    }[event_type].strip()


def _event_severity(event_type: SwarmEventType) -> RiskLevel:
    if event_type in {SwarmEventType.LEADER_LOSS, SwarmEventType.NFZ_APPROACH, SwarmEventType.MOTOR_FAULT}:
        return RiskLevel.HIGH
    if event_type in {
        SwarmEventType.COMMUNICATION_LOSS,
        SwarmEventType.LEADER_BATTERY_DROP,
        SwarmEventType.SENSOR_FAULT,
        SwarmEventType.PAYLOAD_FAULT,
        SwarmEventType.PAYLOAD_TASK,
        SwarmEventType.BOID_FLOW,
    }:
        return RiskLevel.MEDIUM
    return RiskLevel.LOW


def _member_risk(member: SwarmMember) -> float:
    battery_risk = max(0.0, (30 - member.battery) / 30) * 0.34
    comm_risk = (1 - member.communication_quality) * 0.28
    load_risk = member.task_load * 0.18
    trust_risk = (1 - member.trust_score) * 0.20
    payload_risk = 0.04 if member.payload.active_task else 0.0
    if member.payload.cargo_mass_kg > 0:
        payload_risk += 0.03
    if member.payload.camera.storage_used_percent > 90:
        payload_risk += 0.04
    return round(min(1.0, battery_risk + comm_risk + load_risk + trust_risk + payload_risk), 3)


def _member_by_id(state: SwarmState, member_id: str) -> SwarmMember | None:
    normalized = member_id.strip().upper()
    for member in state.members:
        if member.id.upper() == normalized:
            return member
    return None


def _role_for(index: int, profile: LeaderProfile) -> str:
    if profile == LeaderProfile.SCOUT:
        return "scout"
    if profile == LeaderProfile.COMMS_ANCHOR:
        return "relay"
    if profile == LeaderProfile.SAFETY_GUARD:
        return "safety"
    if index % 5 == 0:
        return "observer"
    return "follower"


def _leader_status(profile: LeaderProfile) -> str:
    return {
        LeaderProfile.SCOUT: "wide_sensor_lead",
        LeaderProfile.ENERGY_SAVER: "energy_aware_lead",
        LeaderProfile.COMMS_ANCHOR: "mesh_anchor_lead",
        LeaderProfile.FAST_RESPONDER: "fast_response_lead",
        LeaderProfile.SAFETY_GUARD: "safety_margin_lead",
        LeaderProfile.BALANCED: "balanced_lead",
    }[profile]


def _follower_status(member: SwarmMember, leader: SwarmMember) -> str:
    if leader.profile == LeaderProfile.COMMS_ANCHOR:
        return "mesh_synchronized"
    if leader.profile == LeaderProfile.SCOUT:
        return "wide_sweep"
    if leader.profile == LeaderProfile.ENERGY_SAVER:
        return "energy_compact"
    if leader.profile == LeaderProfile.FAST_RESPONDER:
        return "rapid_follow"
    if leader.profile == LeaderProfile.SAFETY_GUARD:
        return "expanded_safety_margin"
    return "nominal"


def _leader_response(decision: SwarmDecision, state: SwarmState) -> str:
    if not decision.accepted:
        return f"Lider değişimi reddedildi: {decision.reason}"
    leader = _member_by_id(state, decision.leader_id or state.leader_id)
    profile = leader.profile.value if leader else "-"
    return f"Lider {decision.leader_id} olarak değiştirildi. Strateji {decision.strategy.value if decision.strategy else '-'}, lider profili {profile}."


def _formation_response(decision: SwarmDecision, state: SwarmState) -> str:
    if not decision.accepted:
        return f"Formasyon değişimi reddedildi: {decision.reason}"
    return f"Formasyon {state.formation.type.value}, aralık {state.formation.spacing_m:.1f} m olarak ayarlandı."


def _event_response(decision: SwarmDecision) -> str:
    if not decision.event:
        return decision.reason
    return f"Olay simüle edildi: {decision.event.label}. {decision.reason}"


def _payload_response(decision: SwarmDecision, state: SwarmState) -> str:
    if not decision.accepted:
        return f"Payload görevi reddedildi: {decision.reason}"
    member = _member_by_id(state, decision.affected_member_id or "")
    if member is None or decision.payload_task is None:
        return decision.reason
    payload = member.payload
    extras: list[str] = []
    if payload.camera.recording:
        extras.append("kayıt aktif")
    if payload.camera.photo_count:
        extras.append(f"{payload.camera.photo_count} foto")
    if payload.coverage.mode != "idle":
        extras.append(f"{payload.coverage.mode} kapsama %{payload.coverage.coverage_percent:.0f}")
    if payload.relay_active:
        extras.append("röle aktif")
    if payload.spotlight_on:
        extras.append("projektör açık")
    detail = ", ".join(extras) if extras else _payload_label(decision.payload_task).lower()
    return f"{member.id} payload görevi tamamlandı: {detail}."


def _swarm_status_sentence(state: SwarmState) -> str:
    leader = _member_by_id(state, state.leader_id)
    leader_profile = leader.profile.value if leader else "-"
    avg_battery = sum(member.battery for member in state.members) / max(1, len(state.members))
    avg_comm = sum(member.communication_quality for member in state.members) / max(1, len(state.members))
    return (
        f"Sürü: {state.size} İHA, lider {state.leader_id} ({leader_profile}), "
        f"formasyon {state.formation.type.value}, ortalama batarya %{avg_battery:.1f}, "
        f"mesh kalite {avg_comm:.2f}."
    )


def _clamp_size(size: int) -> int:
    return max(MIN_SWARM_SIZE, min(MAX_SWARM_SIZE, int(size)))


def _pass(rule: str, detail: str) -> RuleCheck:
    return RuleCheck(rule=rule, status=RuleStatus.PASSED, detail=detail)


def _warn(rule: str, detail: str) -> RuleCheck:
    return RuleCheck(rule=rule, status=RuleStatus.WARNING, detail=detail)


def _fail(rule: str, detail: str) -> RuleCheck:
    return RuleCheck(rule=rule, status=RuleStatus.FAILED, detail=detail)


def _atomic_write_text(path: Path, content: str) -> None:
    temp_path = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temp_path.write_text(content, encoding="utf-8")
        temp_path.replace(path)
    finally:
        if temp_path.exists():
            temp_path.unlink()
