from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from .defaults import DEFAULT_HOME_ALTITUDE, DEFAULT_HOME_X, DEFAULT_HOME_Y


class Action(str, Enum):
    GET_TELEMETRY = "get_telemetry"
    TAKEOFF = "takeoff"
    LAND = "land"
    RETURN_TO_HOME = "return_to_home"
    GO_TO = "go_to"
    MISSION_PLAN = "mission_plan"
    SWARM_STATUS = "swarm_status"
    SWARM_INIT = "swarm_init"
    SWARM_SET_LEADER = "swarm_set_leader"
    SWARM_SET_FORMATION = "swarm_set_formation"
    SWARM_SIMULATE_EVENT = "swarm_simulate_event"
    SWARM_PAYLOAD_TASK = "swarm_payload_task"
    SWARM_RUN_BOIDS = "swarm_run_boids"
    SWARM_MOVE_GROUP = "swarm_move_group"
    SWARM_SEQUENCE_SPLIT = "swarm_sequence_split"
    SWARM_GROUP_DETACH = "swarm_group_detach"
    CLARIFICATION_NEEDED = "clarification_needed"
    REJECT = "reject"
    UNKNOWN = "unknown"


class LeaderProfile(str, Enum):
    BALANCED = "balanced"
    SCOUT = "scout"
    ENERGY_SAVER = "energy_saver"
    COMMS_ANCHOR = "comms_anchor"
    FAST_RESPONDER = "fast_responder"
    SAFETY_GUARD = "safety_guard"


class LeaderStrategy(str, Enum):
    MANUAL = "manual"
    HIGHEST_BATTERY = "highest_battery"
    BEST_COMMUNICATION = "best_communication"
    WIDEST_SENSOR = "widest_sensor"
    CLOSEST_TO_TARGET = "closest_to_target"
    LOWEST_RISK = "lowest_risk"
    BALANCED_SCORE = "balanced_score"


class FormationType(str, Enum):
    LINE = "line"
    V_SHAPE = "v_shape"
    GRID = "grid"
    ORBIT = "orbit"
    SEARCH_SWEEP = "search_sweep"
    ESCORT = "escort"
    RETURN_COLUMN = "return_column"
    DISTRIBUTED_FLOCK = "distributed_flock"


class SwarmEventType(str, Enum):
    COMMUNICATION_LOSS = "communication_loss"
    LEADER_BATTERY_DROP = "leader_battery_drop"
    GPS_DRIFT = "gps_drift"
    WIND_CELL = "wind_cell"
    FOLLOWER_LAG = "follower_lag"
    OBSTACLE_DETECTED = "obstacle_detected"
    NFZ_APPROACH = "nfz_approach"
    SENSOR_FAULT = "sensor_fault"
    MOTOR_FAULT = "motor_fault"
    PAYLOAD_FAULT = "payload_fault"
    PAYLOAD_TASK = "payload_task"
    PRIORITY_SHIFT = "priority_shift"
    LEADER_LOSS = "leader_loss"
    BOID_FLOW = "boid_flow"


class PayloadCapability(str, Enum):
    CAMERA = "camera"
    THERMAL = "thermal"
    GIMBAL = "gimbal"
    MAPPING = "mapping"
    SPOTLIGHT = "spotlight"
    SPEAKER = "speaker"
    CARGO = "cargo"
    RELAY = "relay"
    AGRICULTURE = "agriculture"
    INSPECTION = "inspection"


class PayloadTaskType(str, Enum):
    START_RECORDING = "start_recording"
    STOP_RECORDING = "stop_recording"
    TAKE_PHOTO = "take_photo"
    THERMAL_SCAN = "thermal_scan"
    LOCK_GIMBAL = "lock_gimbal"
    MAPPING_SURVEY = "mapping_survey"
    SPOTLIGHT_TARGET = "spotlight_target"
    RELAY_LINK = "relay_link"
    CARGO_DELIVERY = "cargo_delivery"
    AGRI_SCAN = "agri_scan"
    INSPECTION_SCAN = "inspection_scan"


class DecisionStatus(str, Enum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    NEEDS_CONFIRMATION = "needs_confirmation"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class EnergyFeasibility(str, Enum):
    SUFFICIENT = "sufficient"
    MARGINAL = "marginal"
    INSUFFICIENT = "insufficient"
    CRITICAL = "critical"


class SyntheticRiskClass(str, Enum):
    LOW = "synthetic_low"
    MEDIUM = "synthetic_medium"
    HIGH = "synthetic_high"
    BLOCKED = "synthetic_blocked"


class RuleStatus(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    WARNING = "warning"


class Telemetry(BaseModel):
    x: float = DEFAULT_HOME_X
    y: float = DEFAULT_HOME_Y
    altitude: float = DEFAULT_HOME_ALTITUDE
    mode: str = "LANDED"
    battery: float = 100.0
    in_air: bool = False
    home_x: float = DEFAULT_HOME_X
    home_y: float = DEFAULT_HOME_Y
    target_x: float | None = None
    target_y: float | None = None
    home_distance_m: float = 0.0


class MissionStep(BaseModel):
    action: Action = Field(description="Güvenli araç fonksiyonu.")
    target_altitude: float | None = Field(default=None, description="Metre cinsinden hedef irtifa.")
    x: float | None = Field(default=None, description="Metre cinsinden hedef x koordinati.")
    y: float | None = Field(default=None, description="Metre cinsinden hedef y koordinati.")
    speed_mps: float | None = Field(default=None, description="Metre/saniye cinsinden istenen görev hızı.")
    swarm_size: int | None = Field(default=None, description="Sürü komutları için hedef İHA sayısı.")
    leader_id: str | None = Field(default=None, description="Sürü lideri için araç id değeri.")
    leader_strategy: LeaderStrategy | None = Field(default=None, description="Lider seçim stratejisi.")
    formation: FormationType | None = Field(default=None, description="Sürü formasyon tipi.")
    event_type: SwarmEventType | None = Field(default=None, description="Simüle edilecek sürü olayı.")
    payload_task: PayloadTaskType | None = Field(default=None, description="Sürü payload görev tipi.")
    payload_capability: PayloadCapability | None = Field(default=None, description="Gereken payload kabiliyeti.")
    target_member_id: str | None = Field(default=None, description="Payload/sürü görevi için hedef İHA id değeri.")
    target_member_ids: list[str] = Field(default_factory=list, description="Seçili sürü görevi için hedef İHA id listesi.")
    reference_member_id: str | None = Field(default=None, description="Takip görevinde salt-okunur referans İHA.")
    follow_distance_m: float | None = Field(default=None, description="Referans İHA arkasında korunacak mesafe.")
    target_sector: str | None = Field(default=None, description="Payload/saha görevi için hedef sektör id değeri.")
    spacing_m: float | None = Field(default=None, description="Metre cinsinden formasyon aralığı.")
    boid_ticks: int | None = Field(default=None, description="Dağıtık boid sürü simülasyonu için adım sayısı.")
    route_policy: str = Field(default="", description="Rota onarımı/kaçınma politikası.")
    target_ref: str | None = Field(default=None, description="Landmark/bina hedef referansı.")
    note: str = Field(default="", description="Bu adım için kısa açıklama.")


class CommandIntent(BaseModel):
    action: Action = Field(description="Kullanıcı komutundan çıkarılan ana action.")
    target_altitude: float | None = Field(default=None, description="Metre cinsinden hedef irtifa.")
    x: float | None = Field(default=None, description="Metre cinsinden hedef x koordinati.")
    y: float | None = Field(default=None, description="Metre cinsinden hedef y koordinati.")
    speed_mps: float | None = Field(default=None, description="Metre/saniye cinsinden istenen görev hızı.")
    steps: list[MissionStep] = Field(default_factory=list, description="Çok adımlı görev planındaki adımlar.")
    swarm_size: int | None = Field(default=None, description="Sürü kurulumunda kullanılacak İHA sayısı.")
    leader_id: str | None = Field(default=None, description="Manuel lider değişimi için İHA id değeri.")
    leader_strategy: LeaderStrategy | None = Field(default=None, description="Lider seçimi için kullanılacak strateji.")
    formation: FormationType | None = Field(default=None, description="Sürü formasyonu.")
    event_type: SwarmEventType | None = Field(default=None, description="Simüle edilecek sürü olayı.")
    payload_task: PayloadTaskType | None = Field(default=None, description="Sürü payload görev tipi.")
    payload_capability: PayloadCapability | None = Field(default=None, description="Gereken payload kabiliyeti.")
    target_member_id: str | None = Field(default=None, description="Payload/sürü görevi için hedef İHA id değeri.")
    target_member_ids: list[str] = Field(default_factory=list, description="Seçili sürü görevi için hedef İHA id listesi.")
    reference_member_id: str | None = Field(default=None, description="Takip görevinde salt-okunur referans İHA.")
    follow_distance_m: float | None = Field(default=None, description="Referans İHA arkasında korunacak mesafe.")
    target_sector: str | None = Field(default=None, description="Payload/saha görevi için hedef sektör id değeri.")
    spacing_m: float | None = Field(default=None, description="Metre cinsinden formasyon aralığı.")
    boid_ticks: int | None = Field(default=None, description="Dağıtık boid sürü simülasyonu için adım sayısı.")
    route_policy: str = Field(default="", description="Rota onarımı/kaçınma politikası.")
    target_ref: str | None = Field(default=None, description="Landmark/bina hedef referansı.")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="0-1 arası yorum güveni.")
    reason: str = Field(default="", description="Yorumlama gerekcesi veya belirsizlik notu.")


class RuleCheck(BaseModel):
    rule: str
    status: RuleStatus
    detail: str


class SafeAlternative(BaseModel):
    action: Action
    message: str
    parameters: dict[str, Any] = Field(default_factory=dict)


class EnergyEstimate(BaseModel):
    estimated_battery_cost: float = 0.0
    projected_battery: float = 100.0
    battery_margin: float = 100.0
    feasibility: EnergyFeasibility = EnergyFeasibility.SUFFICIENT
    detail: str = ""


class SyntheticRisk(BaseModel):
    risk_class: SyntheticRiskClass = SyntheticRiskClass.LOW
    score: float = Field(default=0.05, ge=0.0, le=1.0)
    reasons: list[str] = Field(default_factory=list)


class RouteSummary(BaseModel):
    type: str = "none"
    distance_m: float = 0.0
    legs: list[dict[str, Any]] = Field(default_factory=list)


class ObstacleEvidence(BaseModel):
    rule: str
    obstacle_id: str
    label: str
    address: str | None = None
    category: str = ""
    x: float | None = None
    y: float | None = None
    height_m: float = 0.0
    clearance_m: float = 5.0
    requested_altitude_m: float | None = None
    required_altitude_m: float = 0.0
    first_collision_point: list[float] | None = None
    recommendation: str = ""


class CameraState(BaseModel):
    recording: bool = False
    photo_count: int = 0
    storage_used_percent: float = Field(default=0.0, ge=0.0, le=100.0)
    zoom_level: float = Field(default=1.0, ge=1.0, le=12.0)
    focus_mode: str = "auto"
    mode: str = "visible"


class GimbalState(BaseModel):
    yaw: float = 0.0
    pitch: float = -35.0
    target_lock: bool = False
    tracking_target_id: str | None = None


class SensorCoverage(BaseModel):
    mode: str = "idle"
    coverage_percent: float = Field(default=0.0, ge=0.0, le=100.0)
    last_sector: str | None = None
    thermal_hotspots: int = 0
    mapped_area_m2: float = 0.0


class PayloadProfile(BaseModel):
    capabilities: list[PayloadCapability] = Field(default_factory=list)
    active_task: PayloadTaskType | None = None
    camera: CameraState = Field(default_factory=CameraState)
    gimbal: GimbalState = Field(default_factory=GimbalState)
    coverage: SensorCoverage = Field(default_factory=SensorCoverage)
    spotlight_on: bool = False
    speaker_on: bool = False
    cargo_mass_kg: float = Field(default=0.0, ge=0.0)
    relay_active: bool = False
    media_log: list[dict[str, Any]] = Field(default_factory=list)


class SwarmMember(BaseModel):
    id: str
    x: float = 0.0
    y: float = 0.0
    altitude: float = 0.0
    vx: float = 0.0
    vy: float = 0.0
    vz: float = 0.0
    heading_deg: float = 0.0
    bank_angle_deg: float = 0.0
    battery: float = 100.0
    role: str = "follower"
    profile: LeaderProfile = LeaderProfile.BALANCED
    sensor_range_m: float = 40.0
    max_speed_mps: float = 8.0
    communication_quality: float = Field(default=0.9, ge=0.0, le=1.0)
    task_load: float = Field(default=0.2, ge=0.0, le=1.0)
    trust_score: float = Field(default=0.8, ge=0.0, le=1.0)
    following_status: str = "nominal"
    health_status: str = "nominal"
    fault_type: str | None = None
    fault_detail: str = ""
    independence_mode: str = "formation"
    detached_from_group_ids: list[str] = Field(default_factory=list)
    rejoin_required: bool = False
    is_leader: bool = False
    target_x: float | None = None
    target_y: float | None = None
    risk_score: float = Field(default=0.1, ge=0.0, le=1.0)
    payload: PayloadProfile = Field(default_factory=PayloadProfile)


class BoidParameters(BaseModel):
    enabled: bool = False
    perception_radius_m: float = 42.0
    separation_weight: float = 1.65
    alignment_weight: float = 0.82
    cohesion_weight: float = 0.58
    obstacle_weight: float = 2.35
    steering_weight: float = 1.28
    goal_weight: float = 0.46
    vertical_weight: float = 0.34
    max_acceleration_mps2: float = 3.2
    priority_separation_ratio: float = Field(default=0.58, ge=0.1, le=0.95)
    lookahead_m: float = 24.0
    bank_angle_limit_deg: float = 28.0
    dt_s: float = 1.0


class FormationState(BaseModel):
    type: FormationType = FormationType.V_SHAPE
    behavior_mode: str = "leader_follow"
    spacing_m: float = 18.0
    follow_delay_s: float = 1.2
    leader_deviation_tolerance_m: float = 8.0
    min_separation_m: float = 6.0
    compression_limit: float = Field(default=0.45, ge=0.0, le=1.0)
    boid: BoidParameters = Field(default_factory=BoidParameters)


class SwarmEvent(BaseModel):
    id: str
    type: SwarmEventType
    label: str
    severity: RiskLevel = RiskLevel.MEDIUM
    x: float | None = None
    y: float | None = None
    radius_m: float | None = None
    affected_member_id: str | None = None
    leadership_handoff: dict[str, Any] = Field(default_factory=dict)
    detail: str = ""
    tick: int = 0


class SwarmDecision(BaseModel):
    accepted: bool
    status: DecisionStatus = DecisionStatus.ACCEPTED
    reason: str
    previous_leader_id: str | None = None
    leader_id: str | None = None
    strategy: LeaderStrategy | None = None
    score_breakdown: dict[str, float] = Field(default_factory=dict)
    rule_checks: list[RuleCheck] = Field(default_factory=list)
    event: SwarmEvent | None = None
    payload_task: PayloadTaskType | None = None
    payload_capability: PayloadCapability | None = None
    affected_member_id: str | None = None
    affected_member_ids: list[str] = Field(default_factory=list)
    target_sector: str | None = None
    boid_metrics: dict[str, Any] = Field(default_factory=dict)


class SwarmState(BaseModel):
    profile: str = "research_demo"
    seed: int = 20260626
    size: int = 10
    tick: int = 0
    leader_id: str = "IHA-01"
    members: list[SwarmMember] = Field(default_factory=list)
    formation: FormationState = Field(default_factory=FormationState)
    events: list[SwarmEvent] = Field(default_factory=list)
    boid_metrics: dict[str, Any] = Field(default_factory=dict)
    last_decision: SwarmDecision | None = None


class TaskGroup(BaseModel):
    id: str
    name: str
    member_ids: list[str] = Field(default_factory=list)
    leader_id: str | None = None
    child_group_ids: list[str] = Field(default_factory=list)
    parent_group_id: str | None = None
    coordinator_id: str | None = None
    formation: FormationType | None = None
    spacing_m: float | None = None
    created_at: str
    updated_at: str


class ActorScope(BaseModel):
    scope_source: str = "none"
    explicit_member_ids: list[str] = Field(default_factory=list)
    selected_member_ids: list[str] = Field(default_factory=list)
    affected_member_ids: list[str] = Field(default_factory=list)
    group_id: str | None = None
    group_name: str | None = None
    leader_id: str | None = None
    selection_evidence: dict[str, Any] = Field(default_factory=dict)
    context_hash: str | None = None
    group_hierarchy: dict[str, Any] = Field(default_factory=dict)


class SafetyDecision(BaseModel):
    allowed: bool
    reason: str
    decision: DecisionStatus = DecisionStatus.ACCEPTED
    risk_score: float = Field(default=0.05, ge=0.0, le=1.0)
    risk_level: RiskLevel = RiskLevel.LOW
    rule_checks: list[RuleCheck] = Field(default_factory=list)
    safe_alternative: SafeAlternative | None = None
    requires_confirmation: bool = False
    confirmation_id: str | None = None
    safe_parameters: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    obstacle_evidence: list[ObstacleEvidence] = Field(default_factory=list)


class CommandResult(BaseModel):
    log_id: str
    certificate_id: str | None = None
    certificate_path: str | None = None
    raw_command: str
    response: str
    intent: CommandIntent
    decisions: list[SafetyDecision]
    status: DecisionStatus = DecisionStatus.ACCEPTED
    risk_score: float = Field(default=0.05, ge=0.0, le=1.0)
    risk_level: RiskLevel = RiskLevel.LOW
    confirmation_id: str | None = None
    safe_alternative: SafeAlternative | None = None
    decision_summary: str = ""
    energy_estimate: EnergyEstimate | None = None
    synthetic_risk: SyntheticRisk | None = None
    route_summary: RouteSummary | None = None
    mission_dsl: dict[str, Any] = Field(default_factory=dict)
    mission_diff: dict[str, Any] = Field(default_factory=dict)
    fidelity_metrics: dict[str, Any] = Field(default_factory=dict)
    actor_scope: ActorScope = Field(default_factory=ActorScope)
    swarm_before_state: SwarmState | None = None
    swarm_state: SwarmState | None = None
    swarm_decision: SwarmDecision | None = None
    before: Telemetry
    after: Telemetry
    error: str | None = None


class CommandRequest(BaseModel):
    command: str
    selected_member_ids: list[str] = Field(default_factory=list)
    selection_leader_id: str | None = None
    active_group_id: str | None = None
    active_group_name: str | None = None
    group_context_hash: str | None = None
    map_targets: dict[str, dict[str, float]] = Field(default_factory=dict)


class RouteAnalyzeRequest(BaseModel):
    x: float
    y: float
    altitude: float
    from_x: float | None = None
    from_y: float | None = None
    route_policy: str = ""
    target_ref: str | None = None


class PreviewResult(BaseModel):
    raw_command: str
    response: str
    intent: CommandIntent
    decisions: list[SafetyDecision]
    status: DecisionStatus
    risk_score: float = Field(default=0.05, ge=0.0, le=1.0)
    risk_level: RiskLevel = RiskLevel.LOW
    requires_confirmation: bool = False
    safe_alternative: SafeAlternative | None = None
    decision_summary: str = ""
    before: Telemetry
    projected_after: Telemetry
    energy_estimate: EnergyEstimate
    synthetic_risk: SyntheticRisk
    route_summary: RouteSummary
    mission_dsl: dict[str, Any] = Field(default_factory=dict)
    mission_diff: dict[str, Any] = Field(default_factory=dict)
    actor_scope: ActorScope = Field(default_factory=ActorScope)
    swarm_state: SwarmState | None = None
    swarm_decision: SwarmDecision | None = None


class ReplayResult(BaseModel):
    certificate_id: str
    match: bool
    historical_match: bool | None = None
    current_contract_match: bool | None = None
    rule_match: bool
    telemetry_match: bool
    differences: list[str] = Field(default_factory=list)
    current_contract_differences: list[str] = Field(default_factory=list)
    original: dict[str, Any] = Field(default_factory=dict)
    replayed: dict[str, Any] = Field(default_factory=dict)
    fidelity_metrics: dict[str, Any] = Field(default_factory=dict)


class ScenarioResult(BaseModel):
    category: str = "general"
    command: str
    variant_of: str | None = None
    metamorphic: bool = False
    expected_action: Action
    expected_status: DecisionStatus
    actual_action: Action
    actual_status: DecisionStatus
    passed: bool
    response: str
    risk_level: RiskLevel = RiskLevel.LOW
    expected_rule: str | None = None
    matched_rule: str | None = None
    covered_rules: list[str] = Field(default_factory=list)
    latency_ms: float = 0.0
