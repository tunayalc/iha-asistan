from pathlib import Path

from iha_pilot_asistani.config import AppConfig
from iha_pilot_asistani.contract import available_contract_profiles, diff_contract_profiles, load_contract
from iha_pilot_asistani.defaults import DEFAULT_HOME_X, DEFAULT_HOME_Y, DEFAULT_MAX_DISTANCE_FROM_HOME_M
from iha_pilot_asistani.models import Action, CommandIntent, DecisionStatus, Telemetry
from iha_pilot_asistani.safety import SafetyValidator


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


def test_rejects_unsafe_altitude(tmp_path: Path) -> None:
    validator = SafetyValidator(config(tmp_path))
    decision = validator.evaluate(CommandIntent(action=Action.TAKEOFF, target_altitude=100), Telemetry())

    assert decision.allowed is False
    assert "limit" in decision.reason
    assert decision.safe_alternative is not None
    assert any(check.rule == "altitude.max_altitude_m" for check in decision.rule_checks)


def test_rejects_low_battery_risky_task(tmp_path: Path) -> None:
    validator = SafetyValidator(config(tmp_path))
    telemetry = Telemetry(battery=22)
    decision = validator.evaluate(CommandIntent(action=Action.TAKEOFF, target_altitude=20), telemetry)

    assert decision.allowed is False
    assert "Batarya düşük" in decision.reason
    assert decision.safe_alternative is not None


def test_allows_return_home_on_critical_battery_if_airborne(tmp_path: Path) -> None:
    validator = SafetyValidator(config(tmp_path))
    telemetry = Telemetry(x=30, y=40, altitude=10, in_air=True, battery=5, home_distance_m=50)
    decision = validator.evaluate(CommandIntent(action=Action.RETURN_TO_HOME), telemetry)

    assert decision.allowed is True
    assert decision.decision == DecisionStatus.ACCEPTED
    assert decision.warnings


def test_return_home_is_safe_noop_when_already_home(tmp_path: Path) -> None:
    validator = SafetyValidator(config(tmp_path))
    decision = validator.evaluate(CommandIntent(action=Action.RETURN_TO_HOME), Telemetry())

    assert decision.allowed is True
    assert decision.decision == DecisionStatus.ACCEPTED
    assert "zaten ev" in decision.reason


def test_rejects_unknown_command(tmp_path: Path) -> None:
    validator = SafetyValidator(config(tmp_path))
    decision = validator.evaluate(CommandIntent(action=Action.UNKNOWN, reason="Belirsiz"), Telemetry())

    assert decision.allowed is False
    assert "Belirsiz" in decision.reason


def test_contract_defaults_are_strict_demo() -> None:
    contract = load_contract()

    assert contract.limits.max_altitude_m == 30
    assert contract.limits.max_distance_from_home_m == DEFAULT_MAX_DISTANCE_FROM_HOME_M
    assert contract.geofence.center == (DEFAULT_HOME_X, DEFAULT_HOME_Y)
    assert contract.no_fly_zone_for(-96, 8) is not None
    assert contract.no_fly_zone_for(-48, 56) is not None


def test_contract_profiles_and_diff_are_available() -> None:
    profiles = available_contract_profiles()
    names = {item["profile"] for item in profiles}
    assert {"strict_demo", "relaxed_demo", "competition_demo"} <= names

    diff = diff_contract_profiles("strict_demo", "relaxed_demo")

    assert diff["from_profile"] == "strict_demo"
    assert diff["to_profile"] == "relaxed_demo"
    assert any(item["path"] == "limits.max_altitude_m" for item in diff["changes"])
    assert load_contract(profile="relaxed_demo").limits.max_altitude_m == 45


def test_sensitive_zone_target_requires_explicit_confirmation(tmp_path: Path) -> None:
    validator = SafetyValidator(config(tmp_path))
    decision = validator.evaluate(CommandIntent(action=Action.GO_TO, x=-96, y=8, target_altitude=10), Telemetry())

    assert decision.allowed is True
    assert decision.decision == DecisionStatus.NEEDS_CONFIRMATION
    assert decision.requires_confirmation is True
    assert "Burası hassas bölge" in decision.reason
    assert "İsteği onaylamak istediğinize emin misiniz" in decision.reason
    assert decision.safe_parameters["sensitive_zone_confirmation"] is True
    assert any(
        check.rule == "no_fly_zone.target_inside" and check.status.value == "passed"
        for check in decision.rule_checks
    )
    assert any(check.rule == "sensitive_zone.confirmation_required" for check in decision.rule_checks)

    confirmed = validator.evaluate(
        CommandIntent(action=Action.GO_TO, x=-96, y=8, target_altitude=10),
        Telemetry(),
        skip_confirmation=True,
    )
    assert confirmed.decision == DecisionStatus.ACCEPTED


def test_allows_route_through_health_zone_in_free_simulation_mode(tmp_path: Path) -> None:
    validator = SafetyValidator(config(tmp_path))
    decision = validator.evaluate(CommandIntent(action=Action.GO_TO, x=-70, y=70, target_altitude=10), Telemetry())

    assert decision.allowed is True
    assert any(
        check.rule == "no_fly_zone.route_intersection" and check.status.value == "passed"
        for check in decision.rule_checks
    )


def test_allows_route_through_kindergarten_zone_in_free_simulation_mode(tmp_path: Path) -> None:
    validator = SafetyValidator(config(tmp_path))
    decision = validator.evaluate(CommandIntent(action=Action.GO_TO, x=70, y=70, target_altitude=10), Telemetry())

    assert decision.allowed is True
    assert any(
        check.rule == "no_fly_zone.route_intersection" and check.status.value == "passed"
        for check in decision.rule_checks
    )


def test_allows_safe_route_around_no_fly_zones(tmp_path: Path) -> None:
    validator = SafetyValidator(config(tmp_path))
    decision = validator.evaluate(CommandIntent(action=Action.GO_TO, x=10, y=10, target_altitude=10), Telemetry())

    assert decision.allowed is True
    assert any(check.rule == "no_fly_zone.route_intersection" for check in decision.rule_checks)


def test_defaults_missing_go_to_altitude_instead_of_rejecting(tmp_path: Path) -> None:
    validator = SafetyValidator(config(tmp_path))
    decision = validator.evaluate(CommandIntent(action=Action.GO_TO, x=-120, y=-100), Telemetry())

    assert decision.allowed is True
    assert decision.safe_parameters["altitude"] >= 10
    assert any(check.rule == "go_to.target_altitude.defaulted" for check in decision.rule_checks)


def test_building_coordinate_is_resolved_to_roof_standoff(tmp_path: Path) -> None:
    validator = SafetyValidator(config(tmp_path))
    decision = validator.evaluate(CommandIntent(action=Action.GO_TO, x=107, y=46, target_altitude=10), Telemetry())

    assert decision.allowed is True
    assert decision.decision == DecisionStatus.NEEDS_CONFIRMATION
    assert decision.requires_confirmation is True
    assert "gideyim mi" in decision.reason
    assert decision.safe_parameters["altitude"] > 10
    assert decision.safe_parameters["target_adjustment"] == "building_roof_standoff"
    assert decision.safe_parameters["target_label"]
    assert any(check.rule == "obstacle.roof_target" and check.status.value == "warning" for check in decision.rule_checks)
    assert decision.obstacle_evidence

    confirmed = validator.evaluate(
        CommandIntent(action=Action.GO_TO, x=107, y=46, target_altitude=10),
        Telemetry(),
        skip_confirmation=True,
    )
    assert confirmed.decision == DecisionStatus.ACCEPTED
    assert confirmed.safe_parameters["target_adjustment"] == "building_roof_standoff"


def test_repairs_low_altitude_route_through_building(tmp_path: Path) -> None:
    validator = SafetyValidator(config(tmp_path))
    decision = validator.evaluate(CommandIntent(action=Action.GO_TO, x=10, y=10, target_altitude=10), Telemetry())

    assert decision.allowed is True
    assert decision.safe_parameters["altitude"] > 10
    assert decision.safe_parameters["repaired_by"] == "obstacle.auto_clearance"
    assert any(check.rule == "obstacle.route_intersection" and check.status.value == "warning" for check in decision.rule_checks)
    assert any(check.rule == "obstacle.altitude_clearance" and check.status.value == "warning" for check in decision.rule_checks)


def test_allows_building_overflight_with_clearance(tmp_path: Path) -> None:
    validator = SafetyValidator(config(tmp_path))
    decision = validator.evaluate(CommandIntent(action=Action.GO_TO, x=10, y=10, target_altitude=20), Telemetry())

    assert decision.allowed is True
    assert any(check.rule == "obstacle.altitude_clearance" for check in decision.rule_checks)


def test_safe_takeoff_is_accepted_without_confirmation(tmp_path: Path) -> None:
    validator = SafetyValidator(config(tmp_path))
    decision = validator.evaluate(CommandIntent(action=Action.TAKEOFF, target_altitude=10), Telemetry())

    assert decision.allowed is True
    assert decision.decision == DecisionStatus.ACCEPTED
    assert decision.requires_confirmation is False


def test_airborne_takeoff_is_safe_altitude_update_not_false_reject(tmp_path: Path) -> None:
    validator = SafetyValidator(config(tmp_path))
    telemetry = Telemetry(altitude=8, in_air=True, mode="CRUISE")
    decision = validator.evaluate(CommandIntent(action=Action.TAKEOFF, target_altitude=10), telemetry)

    assert decision.allowed is True
    assert decision.safe_parameters["target_altitude"] == 10
    assert any(check.rule == "takeoff.vehicle_state" and check.status.value == "warning" for check in decision.rule_checks)


def test_grid_audit_has_no_unexpected_false_rejects(tmp_path: Path) -> None:
    validator = SafetyValidator(config(tmp_path))
    allowed_block_rules = {
        "no_fly_zone.target_inside",
        "no_fly_zone.route_intersection",
        "geofence.max_distance_from_home",
        "geofence.route_outside",
        "obstacle.target_inside_building",
        "obstacle.roof_clearance",
        "altitude.max_altitude_m",
        "altitude.non_negative",
        "battery.critical_land",
        "battery.rtl_threshold",
        "battery.min_takeoff_battery",
    }
    unexpected: list[tuple[int, int, list[str], str]] = []

    for x in range(-170, 171, 20):
        for y in range(-170, 171, 20):
            decision = validator.evaluate(CommandIntent(action=Action.GO_TO, x=float(x), y=float(y)), Telemetry())
            failed = [check.rule for check in decision.rule_checks if check.status.value == "failed"]
            if decision.allowed:
                continue
            if not failed or any(rule not in allowed_block_rules for rule in failed):
                unexpected.append((x, y, failed, decision.reason))

    assert unexpected == []
