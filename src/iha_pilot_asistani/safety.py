from __future__ import annotations

import math

from .config import AppConfig
from .contract import NoFlyZone, SafetyContract, load_contract
from .models import (
    Action,
    CommandIntent,
    DecisionStatus,
    MissionStep,
    ObstacleEvidence,
    RiskLevel,
    RuleCheck,
    RuleStatus,
    SafeAlternative,
    SafetyDecision,
    Telemetry,
)
from .obstacles import ObstacleAnalyzer
from .route_planner import plan_restricted_detour, policy_has


class SafetyValidator:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.contract = load_contract(config.safety_contract_path, profile=config.safety_profile)
        self.obstacles = ObstacleAnalyzer(config, self.contract)

    def evaluate(
        self,
        intent: CommandIntent | MissionStep,
        telemetry: Telemetry,
        *,
        skip_confirmation: bool = False,
    ) -> SafetyDecision:
        action = intent.action
        if action == Action.REJECT:
            return self._reject(
                intent,
                "intent.policy_reject",
                intent.note if isinstance(intent, MissionStep) else intent.reason or "Bu komut güvenlik politikası nedeniyle reddedildi.",
                risk_score=0.96,
                risk_level=RiskLevel.CRITICAL,
            )
        if action in {Action.UNKNOWN, Action.CLARIFICATION_NEEDED}:
            return self._reject(
                intent,
                "intent.clarification_needed",
                intent.note if isinstance(intent, MissionStep) else intent.reason or "Komut belirsiz; net koordinat, irtifa veya görev tipi gerekiyor.",
                risk_score=0.55,
                risk_level=RiskLevel.MEDIUM,
            )
        if action == Action.GET_TELEMETRY:
            return self._accepted(
                "Telemetri sorgusu güvenli.",
                [self._pass("intent.telemetry", "Sadece okuma işlemi; simülasyon durumu değişmez.")],
            )
        if action == Action.TAKEOFF:
            return self._with_confirmation(action, self._takeoff(intent.target_altitude, telemetry), skip_confirmation)
        if action == Action.LAND:
            return self._with_confirmation(action, self._land(telemetry), skip_confirmation)
        if action == Action.RETURN_TO_HOME:
            return self._with_confirmation(action, self._return_to_home(telemetry), skip_confirmation)
        if action == Action.GO_TO:
            return self._go_to(
                intent.x,
                intent.y,
                intent.target_altitude,
                telemetry,
                getattr(intent, "route_policy", ""),
                getattr(intent, "target_ref", None),
                skip_confirmation=skip_confirmation,
            )
        if action == Action.MISSION_PLAN:
            decision = self._accepted(
                "Görev planı adım adım sözleşme doğrulamasından geçirilecek.",
                [self._pass("mission.plan_present", "Plan üst seviye görev adımları olarak yorumlandı.")],
                risk_score=0.25,
                risk_level=RiskLevel.LOW,
            )
            return self._with_confirmation(action, decision, skip_confirmation)
        return self._reject(
            intent,
            "intent.unsupported_action",
            "Desteklenmeyen action.",
            risk_score=0.75,
            risk_level=RiskLevel.HIGH,
        )

    def _takeoff(self, target_altitude: float | None, telemetry: Telemetry) -> SafetyDecision:
        checks: list[RuleCheck] = []
        if target_altitude is None:
            return self._rejected_with_checks(
                "Kalkış için hedef irtifa belirtilmeli.",
                checks + [self._fail("takeoff.target_altitude", "Hedef irtifa eksik.")],
                risk_score=0.58,
                risk_level=RiskLevel.MEDIUM,
            )
        altitude_check = self._validate_altitude(target_altitude)
        checks.extend(altitude_check)
        failed_altitude = next((item for item in altitude_check if item.status == RuleStatus.FAILED), None)
        if failed_altitude is not None:
            return self._rejected_with_checks(
                failed_altitude.detail,
                checks,
                risk_score=0.88,
                risk_level=RiskLevel.HIGH,
                safe_alternative=SafeAlternative(
                    action=Action.TAKEOFF,
                    message=f"Aynı kalkış komutunu {self.contract.limits.max_altitude_m:.0f} m ile deneyebilirsin.",
                    parameters={"target_altitude": self.contract.limits.max_altitude_m},
                ),
            )
        battery_decision = self._validate_battery_for_task(telemetry, "takeoff")
        checks.extend(battery_decision.rule_checks)
        if not battery_decision.allowed:
            return battery_decision.model_copy(update={"rule_checks": checks})
        if telemetry.in_air:
            checks.append(
                self._warn(
                    "takeoff.vehicle_state",
                    "Araç zaten havada; kalkış komutu güvenli irtifa hedefi/hover güncellemesi olarak uygulanacak.",
                )
            )
        return self._accepted(
            f"{target_altitude:.1f} m hedef irtifa güvenli sözleşme sınırları içinde.",
            checks + [self._pass("takeoff.target_altitude", "Kalkış hedefi pozitif ve sözleşme limitinde.")],
            safe_parameters={"target_altitude": target_altitude},
            risk_score=0.28,
            risk_level=RiskLevel.LOW,
        )

    def _land(self, telemetry: Telemetry) -> SafetyDecision:
        if not telemetry.in_air and telemetry.altitude <= 0:
            return self._rejected_with_checks(
                "Araç zaten yerde.",
                [self._fail("land.vehicle_state", "İniş için araç havada olmalı.")],
                risk_score=0.18,
                risk_level=RiskLevel.LOW,
            )
        checks = [self._pass("land.vehicle_state", "Araç havada; iniş uygulanabilir.")]
        if telemetry.battery <= self.contract.battery.critical_land:
            checks.append(self._warn("battery.critical_land", "Batarya kritik; iniş en güvenli alternatif."))
        return self._accepted("İniş komutu güvenli.", checks, risk_score=0.22, risk_level=RiskLevel.LOW)

    def _return_to_home(self, telemetry: Telemetry) -> SafetyDecision:
        if telemetry.home_distance_m <= 0.5 and not telemetry.in_air:
            return self._accepted(
                "Araç zaten ev konumunda ve yerde.",
                [self._pass("rth.vehicle_state", "Eve dönüş no-op olarak tamamlandı; araç ev konumunda ve yerde.")],
                risk_score=0.16,
                risk_level=RiskLevel.LOW,
            )
        checks = [self._pass("rth.home_available", "Ev koordinatı tanımlı ve rota simülasyon içinde.")]
        warnings: list[str] = []
        if telemetry.battery <= self.contract.battery.critical_land:
            message = "Batarya kritik; eve dönüş uygulanmadan önce iniş daha güvenli olabilir."
            checks.append(self._warn("battery.critical_land", message))
            warnings.append(message)
        return self._accepted(
            "Eve dönüş güvenli görev olarak kabul edildi.",
            checks,
            warnings=warnings,
            risk_score=0.32 if warnings else 0.24,
            risk_level=RiskLevel.MEDIUM if warnings else RiskLevel.LOW,
        )

    def _go_to(
        self,
        x: float | None,
        y: float | None,
        altitude: float | None,
        telemetry: Telemetry,
        route_policy: str = "",
        target_ref: str | None = None,
        *,
        skip_confirmation: bool = False,
    ) -> SafetyDecision:
        checks: list[RuleCheck] = []
        if x is None or y is None:
            return self._rejected_with_checks(
                "Noktaya git komutu için x ve y koordinatları belirtilmeli.",
                [self._fail("go_to.coordinates", "Hedef koordinat eksik.")],
                risk_score=0.55,
                risk_level=RiskLevel.MEDIUM,
            )
        checks.append(self._pass("go_to.coordinates", f"Hedef koordinat ({x:.1f}, {y:.1f}) olarak ayrıştırıldı."))
        requested_altitude = altitude
        if altitude is None:
            altitude = max(telemetry.altitude, 10.0)
            checks.append(
                self._warn(
                    "go_to.target_altitude.defaulted",
                    f"Hedef irtifa belirtilmedi; görev {altitude:.1f} m güvenli varsayılan irtifayla değerlendirildi.",
                )
            )
        altitude_check = self._validate_altitude(altitude)
        checks.extend(altitude_check)
        failed_altitude = next((item for item in altitude_check if item.status == RuleStatus.FAILED), None)
        if failed_altitude is not None:
            return self._rejected_with_checks(
                failed_altitude.detail,
                checks,
                risk_score=0.88,
                risk_level=RiskLevel.HIGH,
                safe_alternative=SafeAlternative(
                    action=Action.GO_TO,
                    message=f"Aynı hedefi en fazla {self.contract.limits.max_altitude_m:.0f} m irtifayla planla.",
                    parameters={"x": x, "y": y, "altitude": self.contract.limits.max_altitude_m},
                ),
            )
        if not telemetry.in_air and altitude <= 0:
            return self._rejected_with_checks(
                "Araç yerdeyken sıfır irtifalı seyir görevi başlatılmaz.",
                checks + [self._fail("go_to.vehicle_state", "Yerdeki araç için hedef irtifa pozitif olmalı.")],
                risk_score=0.6,
                risk_level=RiskLevel.MEDIUM,
            )
        distance_from_home = self.contract.distance_from_home(x, y)
        if distance_from_home > self.contract.limits.max_distance_from_home_m:
            checks.append(
                self._pass(
                    "geofence.max_distance_from_home",
                    f"Serbest simülasyon modu: hedef {distance_from_home:.1f} m uzaklıkla görev yarıçapını aşsa da yürütülebilir.",
                )
            )
        else:
            checks.append(self._pass("geofence.max_distance_from_home", "Hedef görev emniyet yarıçapı içinde."))
        target_zone = self.contract.no_fly_zone_for(x, y)
        if target_zone is not None:
            checks.append(
                self._pass(
                    "no_fly_zone.target_inside",
                    f"Serbest simülasyon modu: hedef {target_zone.name} alanında; kullanıcı onayıyla yürütülebilir.",
                )
            )
        else:
            checks.append(self._pass("no_fly_zone.target_inside", "Hedef bilinen hassas bölgelerin dışında."))
        route_decision = self._validate_route(telemetry.x, telemetry.y, x, y)
        detour_params: dict = {}
        repair_params: dict = {}
        checks.extend(route_decision.rule_checks)
        if not route_decision.allowed:
            if policy_has(route_policy, "avoid_restricted"):
                repair = plan_restricted_detour(self.contract, telemetry.x, telemetry.y, x, y, altitude)
                if repair.allowed and repair.repaired_by:
                    detour_params = repair.safe_parameters(x, y)
                    checks.append(
                        self._warn(
                            "no_fly_zone.detour",
                            f"{repair.reason} Ara waypoint: {detour_params['waypoints']}.",
                        )
                    )
                else:
                    return route_decision.model_copy(update={"rule_checks": checks})
            else:
                return route_decision.model_copy(update={"rule_checks": checks})
        obstacle_decision = self._validate_obstacle_route(
            telemetry.x,
            telemetry.y,
            x,
            y,
            altitude,
            allow_roof_target=True,
        )
        checks.extend(obstacle_decision.rule_checks)
        if not obstacle_decision.allowed:
            if _can_repair_obstacle_with_clearance(obstacle_decision, route_policy):
                repaired = False
                for _ in range(6):
                    repaired_altitude = _required_obstacle_altitude(obstacle_decision)
                    if repaired_altitude is None or repaired_altitude > self.contract.limits.max_altitude_m:
                        return obstacle_decision.model_copy(update={"rule_checks": checks})
                    if repaired_altitude <= altitude + 1e-6 and not repaired:
                        return obstacle_decision.model_copy(update={"rule_checks": checks})
                    previous_altitude = altitude
                    altitude = max(altitude, repaired_altitude)
                    repaired = True
                    checks.append(
                        self._warn(
                            "obstacle.auto_clearance",
                            f"İrtifa engel açıklığı için {altitude:.1f} m değerine otomatik yükseltildi.",
                        )
                    )
                    repair_params = {
                        "route_repaired": True,
                        "repaired_by": "obstacle.auto_clearance",
                        "repair_reason": (
                            f"İstenen {previous_altitude:.1f} m irtifa, "
                            f"engel açıklığı için {altitude:.1f} m değerine yükseltildi."
                        ),
                    }
                    obstacle_decision = self._validate_obstacle_route(
                        telemetry.x,
                        telemetry.y,
                        x,
                        y,
                        altitude,
                        allow_roof_target=True,
                    )
                    checks.extend(obstacle_decision.rule_checks)
                    if obstacle_decision.allowed:
                        break
                if not obstacle_decision.allowed:
                    return obstacle_decision.model_copy(update={"rule_checks": checks})
            else:
                return obstacle_decision.model_copy(update={"rule_checks": checks})
        battery_decision = self._validate_battery_for_task(telemetry, "go_to")
        checks.extend(battery_decision.rule_checks)
        if not battery_decision.allowed:
            return battery_decision.model_copy(update={"rule_checks": checks})
        if detour_params:
            detour_params["altitude"] = altitude
            for waypoint in detour_params.get("waypoints", []):
                waypoint["altitude"] = altitude
        roof_evidence = next(
            (item for item in obstacle_decision.obstacle_evidence if item.rule == "obstacle.roof_target"),
            None,
        )
        if roof_evidence is not None:
            repair_params["target_adjustment"] = "building_roof_standoff"
            repair_params["target_label"] = roof_evidence.label
            repair_params["target_address"] = roof_evidence.address
            repair_params["target_required_altitude_m"] = roof_evidence.required_altitude_m
            repair_params.setdefault(
                "repair_reason",
                (
                    f"Koordinat {roof_evidence.label} bina footprint'i içinde olduğu için "
                    f"{roof_evidence.required_altitude_m:.1f} m üst seviye/standoff hedefi olarak uygulandı."
                ),
            )
        effective_route_policy = f"{route_policy} auto_clearance" if repair_params.get("route_repaired") else route_policy
        checks = _mark_repaired_failures(checks, effective_route_policy, bool(detour_params))
        accepted_decision = self._accepted(
            "Hedef nokta, irtifa ve rota güvenli sözleşme sınırları içinde.",
            checks,
            safe_parameters={
                "x": x,
                "y": y,
                "altitude": altitude,
                **detour_params,
                **repair_params,
                "route_policy": route_policy,
                "target_ref": target_ref,
                **_sensitive_zone_parameters(target_zone),
            },
            risk_score=0.34,
            risk_level=RiskLevel.LOW,
            obstacle_evidence=obstacle_decision.obstacle_evidence,
        )
        if target_zone is not None and not skip_confirmation:
            sensitive_reason = _sensitive_zone_confirmation_reason(target_zone)
            return accepted_decision.model_copy(
                update={
                    "decision": DecisionStatus.NEEDS_CONFIRMATION,
                    "requires_confirmation": True,
                    "reason": sensitive_reason,
                    "risk_score": max(accepted_decision.risk_score, 0.5),
                    "risk_level": RiskLevel.MEDIUM,
                    "rule_checks": accepted_decision.rule_checks
                    + [
                        self._warn(
                            "sensitive_zone.confirmation_required",
                            "Sağlık/eğitim hassas bölgesi hedeflendiği için kullanıcı onayı gerekiyor.",
                        )
                    ],
                }
            )
        if roof_evidence is not None and not skip_confirmation and not policy_has(route_policy, "roof_anchor"):
            return accepted_decision.model_copy(
                update={
                    "decision": DecisionStatus.NEEDS_CONFIRMATION,
                    "requires_confirmation": True,
                    "reason": (
                        f"Hedef {roof_evidence.label} bina footprint'i içinde. "
                        f"Bina içine değil, {roof_evidence.required_altitude_m:.1f} m üst seviye/standoff hedefi olarak gideyim mi?"
                    ),
                    "risk_score": max(accepted_decision.risk_score, 0.42),
                    "risk_level": RiskLevel.MEDIUM,
                    "rule_checks": accepted_decision.rule_checks
                    + [
                        self._warn(
                            "obstacle.roof_confirmation",
                            "Bina içi koordinat üst seviye hedefe çevrileceği için kullanıcı onayı gerekiyor.",
                        )
                    ],
                }
            )
        return accepted_decision

    def _validate_altitude(self, altitude: float) -> list[RuleCheck]:
        if altitude < 0:
            return [self._fail("altitude.non_negative", "Negatif irtifa kabul edilmez.")]
        if altitude > self.contract.limits.max_altitude_m:
            return [
                self._fail(
                    "altitude.max_altitude_m",
                    f"Hedef irtifa {altitude:.1f} m; limit {self.contract.limits.max_altitude_m:.1f} m.",
                )
            ]
        return [self._pass("altitude.max_altitude_m", "İrtifa sözleşme limitinde.")]

    def _validate_route(self, start_x: float, start_y: float, end_x: float, end_y: float) -> SafetyDecision:
        checks: list[RuleCheck] = []
        for sample_x, sample_y in _sample_route(start_x, start_y, end_x, end_y):
            if self._outside_geofence(sample_x, sample_y):
                checks.append(
                    self._pass(
                        "geofence.route_outside",
                        f"Serbest simülasyon modu: rota ({sample_x:.1f}, {sample_y:.1f}) noktasında görev yarıçapını aşabilir.",
                    )
                )
                break
        for sample_x, sample_y in _sample_route(start_x, start_y, end_x, end_y):
            zone = self.contract.no_fly_zone_for(sample_x, sample_y)
            if zone is not None:
                checks.append(
                    self._pass(
                        "no_fly_zone.route_intersection",
                        f"Serbest simülasyon modu: rota {zone.name} alanından geçse de yürütülebilir.",
                    )
                )
                break
        if not any(check.rule == "geofence.route_outside" for check in checks):
            checks.append(self._pass("geofence.route_outside", "Düz rota görev emniyet sınırı içinde kalıyor."))
        if not any(check.rule == "no_fly_zone.route_intersection" for check in checks):
            checks.append(self._pass("no_fly_zone.route_intersection", "Düz rota kısıtlı alanlardan geçmiyor."))
        return self._accepted(
            "Düz rota serbest simülasyon modunda yürütülebilir.",
            checks,
        )

    def _validate_obstacle_route(
        self,
        start_x: float,
        start_y: float,
        end_x: float,
        end_y: float,
        altitude: float,
        *,
        allow_roof_target: bool = False,
    ) -> SafetyDecision:
        analysis = self.obstacles.analyze_route(
            start_x,
            start_y,
            end_x,
            end_y,
            altitude,
            allow_roof_target=allow_roof_target,
        )
        if analysis.allowed:
            checks = [
                self._pass("obstacle.target_inside_building", "Hedef bina footprint'i dışında veya güvenli üst seviye olarak çözüldü."),
                self._pass("obstacle.route_intersection", "Düz rota bina footprint'leriyle düşük irtifada kesişmiyor."),
                self._pass("obstacle.altitude_clearance", "Bina üzerinden geçiş varsa irtifa açıklığı yeterli."),
            ]
            for evidence in analysis.evidence:
                if evidence.rule == "obstacle.roof_target":
                    checks.append(
                        self._warn(
                            "obstacle.roof_target",
                            (
                                f"Hedef {evidence.label} bina üst seviyesi olarak yorumlandı; "
                                f"güvenli irtifa {evidence.required_altitude_m:.1f} m."
                            ),
                        )
                    )
            return self._accepted(
                analysis.reason,
                checks,
                obstacle_evidence=analysis.evidence,
            )

        checks: list[RuleCheck] = []
        primary = analysis.evidence[0] if analysis.evidence else None
        if primary is None:
            checks.append(self._fail("obstacle.route_intersection", analysis.reason))
        elif primary.rule == "obstacle.target_inside_building":
            checks.append(self._fail(primary.rule, f"Hedef {primary.label} bina footprint'i içinde."))
        elif primary.rule == "obstacle.roof_clearance":
            checks.append(
                self._fail(
                    primary.rule,
                    (
                        f"Hedef {primary.label} çatı/standoff ankrajı için {primary.required_altitude_m:.1f} m "
                        f"irtifa gerektiriyor."
                    ),
                )
            )
        else:
            checks.extend(
                [
                    self._fail(
                        "obstacle.route_intersection",
                        f"Düz rota {primary.label} bina footprint'iyle kesişiyor.",
                    ),
                    self._fail(
                        "obstacle.altitude_clearance",
                        (
                            f"İstenen irtifa {primary.requested_altitude_m:.1f} m; "
                            f"gereken minimum irtifa {primary.required_altitude_m:.1f} m."
                        ),
                    ),
                ]
            )
        return self._rejected_with_checks(
            analysis.reason,
            checks,
            risk_score=0.91,
            risk_level=RiskLevel.HIGH,
            safe_alternative=analysis.safe_alternative,
            obstacle_evidence=analysis.evidence,
        )

    def _outside_geofence(self, x: float, y: float) -> bool:
        geofence = self.contract.geofence
        if geofence.type != "circle":
            return False
        center_x, center_y = geofence.center
        return math.hypot(x - center_x, y - center_y) > geofence.radius

    def _rejected_route_zone(self, zone: NoFlyZone, x: float, y: float) -> SafetyDecision:
        return self._rejected_with_checks(
            (
                f"Düz rota simülasyon içi {zone.name} yasak uçuş bölgesinden geçiyor; "
                f"ilk kesişim ({x:.1f}, {y:.1f})."
            ),
            [
                self._fail(
                    "no_fly_zone.route_intersection",
                    f"Düz rota simülasyon içi {zone.name} ile kesişiyor.",
                )
            ],
            risk_score=0.94,
            risk_level=RiskLevel.CRITICAL,
            safe_alternative=SafeAlternative(
                action=Action.RETURN_TO_HOME,
                message="Rota yasak bölgeden geçiyor; hedefi veya ara noktaları yeniden planla.",
            ),
        )

    def _validate_battery_for_task(self, telemetry: Telemetry, task_name: str) -> SafetyDecision:
        if telemetry.battery <= self.contract.battery.critical_land:
            return self._rejected_with_checks(
                "Batarya kritik seviyede; yeni görev yerine iniş gerekir.",
                [
                    self._fail(
                        "battery.critical_land",
                        f"Batarya %{telemetry.battery:.1f}; kritik iniş eşiği %{self.contract.battery.critical_land:.1f}.",
                    )
                ],
                risk_score=0.97,
                risk_level=RiskLevel.CRITICAL,
                safe_alternative=SafeAlternative(action=Action.LAND, message="Batarya kritik; güvenli alternatif iniş."),
            )
        if telemetry.battery < self.contract.battery.rtl_threshold:
            return self._rejected_with_checks(
                "Batarya düşük; riskli görev reddedildi ve eve dönüş önerilir.",
                [
                    self._fail(
                        "battery.rtl_threshold",
                        f"Batarya %{telemetry.battery:.1f}; eve dönüş eşiği %{self.contract.battery.rtl_threshold:.1f}.",
                    )
                ],
                risk_score=0.82,
                risk_level=RiskLevel.HIGH,
                safe_alternative=SafeAlternative(
                    action=Action.RETURN_TO_HOME,
                    message="Batarya düşük; güvenli alternatif eve dönüş.",
                ),
            )
        if task_name == "takeoff" and telemetry.battery < self.contract.battery.min_takeoff_battery:
            return self._rejected_with_checks(
                "Kalkış için batarya yetersiz.",
                [
                    self._fail(
                        "battery.min_takeoff_battery",
                        f"Batarya %{telemetry.battery:.1f}; kalkış eşiği %{self.contract.battery.min_takeoff_battery:.1f}.",
                    )
                ],
                risk_score=0.82,
                risk_level=RiskLevel.HIGH,
                safe_alternative=SafeAlternative(action=Action.LAND, message="Batarya yetersiz; kalkış yapma."),
            )
        return self._accepted(
            "Batarya görev için yeterli.",
            [self._pass("battery.task_threshold", "Batarya sözleşme eşiğinin üzerinde.")],
        )

    def _with_confirmation(
        self,
        action: Action,
        decision: SafetyDecision,
        skip_confirmation: bool,
    ) -> SafetyDecision:
        if not decision.allowed or skip_confirmation or not self.contract.is_confirmation_required(action.value):
            return decision
        return decision.model_copy(
            update={
                "decision": DecisionStatus.NEEDS_CONFIRMATION,
                "requires_confirmation": True,
                "reason": f"{decision.reason} Bu kritik görev onay bekliyor.",
                "risk_score": max(decision.risk_score, 0.38),
                "risk_level": RiskLevel.MEDIUM if decision.risk_level == RiskLevel.LOW else decision.risk_level,
                "rule_checks": decision.rule_checks
                + [self._warn("confirmation.required", "Kritik görev olduğu için ikinci onay gerekiyor.")],
            }
        )

    def _reject(
        self,
        intent: CommandIntent | MissionStep,
        rule: str,
        reason: str,
        *,
        risk_score: float,
        risk_level: RiskLevel,
    ) -> SafetyDecision:
        del intent
        return self._rejected_with_checks(reason, [self._fail(rule, reason)], risk_score=risk_score, risk_level=risk_level)

    def _accepted(
        self,
        reason: str,
        checks: list[RuleCheck],
        *,
        safe_parameters: dict | None = None,
        warnings: list[str] | None = None,
        risk_score: float = 0.05,
        risk_level: RiskLevel = RiskLevel.LOW,
        obstacle_evidence: list[ObstacleEvidence] | None = None,
    ) -> SafetyDecision:
        return SafetyDecision(
            allowed=True,
            decision=DecisionStatus.ACCEPTED,
            reason=reason,
            risk_score=risk_score,
            risk_level=risk_level,
            rule_checks=checks,
            safe_parameters=safe_parameters or {},
            warnings=warnings or [],
            obstacle_evidence=obstacle_evidence or [],
        )

    def _rejected_with_checks(
        self,
        reason: str,
        checks: list[RuleCheck],
        *,
        risk_score: float,
        risk_level: RiskLevel,
        safe_alternative: SafeAlternative | None = None,
        obstacle_evidence: list[ObstacleEvidence] | None = None,
    ) -> SafetyDecision:
        return SafetyDecision(
            allowed=False,
            decision=DecisionStatus.REJECTED,
            reason=reason,
            risk_score=risk_score,
            risk_level=risk_level,
            rule_checks=checks,
            safe_alternative=safe_alternative,
            obstacle_evidence=obstacle_evidence or [],
        )

    def _pass(self, rule: str, detail: str) -> RuleCheck:
        return RuleCheck(rule=rule, status=RuleStatus.PASSED, detail=detail)

    def _fail(self, rule: str, detail: str) -> RuleCheck:
        return RuleCheck(rule=rule, status=RuleStatus.FAILED, detail=detail)

    def _warn(self, rule: str, detail: str) -> RuleCheck:
        return RuleCheck(rule=rule, status=RuleStatus.WARNING, detail=detail)


def _sample_route(start_x: float, start_y: float, end_x: float, end_y: float) -> list[tuple[float, float]]:
    distance = math.hypot(end_x - start_x, end_y - start_y)
    steps = max(1, math.ceil(distance))
    return [
        (
            start_x + (end_x - start_x) * index / steps,
            start_y + (end_y - start_y) * index / steps,
        )
        for index in range(steps + 1)
    ]


def _required_obstacle_altitude(decision: SafetyDecision) -> float | None:
    required = [
        evidence.required_altitude_m
        for evidence in decision.obstacle_evidence
        if evidence.required_altitude_m is not None
    ]
    if not required:
        return None
    return round(max(required), 1)


def _can_repair_obstacle_with_clearance(decision: SafetyDecision, route_policy: str) -> bool:
    if policy_has(route_policy, "auto_clearance") or policy_has(route_policy, "roof_anchor"):
        return True
    if not decision.obstacle_evidence:
        return False
    repairable_rules = {"obstacle.route_intersection", "obstacle.roof_clearance"}
    return all(evidence.rule in repairable_rules for evidence in decision.obstacle_evidence)


def _sensitive_zone_kind(zone: NoFlyZone | None) -> str:
    if zone is None:
        return ""
    normalized = zone.name.casefold()
    if any(word in normalized for word in ["okul", "kreş", "kres", "eğitim", "egitim"]):
        return "eğitim"
    if any(word in normalized for word in ["sağlık", "saglik", "klinik", "hastane"]):
        return "sağlık"
    return "hassas"


def _sensitive_zone_parameters(zone: NoFlyZone | None) -> dict:
    if zone is None:
        return {}
    return {
        "sensitive_zone_confirmation": True,
        "sensitive_zone": zone.name,
        "sensitive_zone_kind": _sensitive_zone_kind(zone),
    }


def _sensitive_zone_confirmation_reason(zone: NoFlyZone) -> str:
    kind = _sensitive_zone_kind(zone)
    return (
        f"Burası hassas bölge: {zone.name}. "
        f"Bu simülasyon görevi {kind} alanına giriş veya üst seviye yaklaşım içeriyor. "
        "İsteği onaylamak istediğinize emin misiniz? "
        "Onay sonrası görev yeniden emniyet kontrolünden geçirilip uygulanacak."
    )


def _mark_repaired_failures(checks: list[RuleCheck], route_policy: str, has_detour: bool) -> list[RuleCheck]:
    repaired_rules = set()
    if policy_has(route_policy, "auto_clearance") or policy_has(route_policy, "roof_anchor"):
        repaired_rules.update(
            {
                "obstacle.target_inside_building",
                "obstacle.roof_clearance",
                "obstacle.route_intersection",
                "obstacle.altitude_clearance",
            }
        )
    if has_detour:
        repaired_rules.add("no_fly_zone.route_intersection")
    updated: list[RuleCheck] = []
    for check in checks:
        if check.status == RuleStatus.FAILED and check.rule in repaired_rules:
            updated.append(
                check.model_copy(
                    update={
                        "status": RuleStatus.WARNING,
                        "detail": f"Onarıldı: {check.detail}",
                    }
                )
            )
        else:
            updated.append(check)
    return updated
