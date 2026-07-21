import * as THREE from "./vendor/three.module.min.js";

const WORLD_SCENE_SIZE = 390;
// The browser-backed Excel suite exercises the same controls and renderers as
// the application. It does not need an idle 60fps loop between assertions,
// however. Keeping the scene static while no transition is active makes the
// 600-scenario UI proof deterministic and avoids starving the next fixture.
const uiSuiteMode = new URLSearchParams(window.location.search).has("ui_suite");

const els = {
  command: document.getElementById("command"),
  send: document.getElementById("send"),
  preview: document.getElementById("preview"),
  reset: document.getElementById("reset"),
  mapNameList: document.getElementById("mapNameList"),
  mapTargetList: document.getElementById("mapTargetList"),
  clearMapTargets: document.getElementById("clearMapTargets"),
  confirmActions: document.getElementById("confirmActions"),
  confirmBtn: document.getElementById("confirmBtn"),
  cancelBtn: document.getElementById("cancelBtn"),
  mobileTabs: document.querySelectorAll("[data-mobile-tab]"),
  scene3d: document.getElementById("scene3d"),
  map2d: document.getElementById("map2d"),
  position: document.getElementById("position"),
  target: document.getElementById("target"),
  hudRisk: document.getElementById("hudRisk"),
  primaryTelemetryTitle: document.getElementById("primaryTelemetryTitle"),
  memberIdMetric: document.getElementById("memberIdMetric"),
  memberRoleMetric: document.getElementById("memberRoleMetric"),
  memberPositionMetric: document.getElementById("memberPositionMetric"),
  memberBatteryMetric: document.getElementById("memberBatteryMetric"),
  memberNetworkMetric: document.getElementById("memberNetworkMetric"),
  memberMotionMetric: document.getElementById("memberMotionMetric"),
  memberTargetMetric: document.getElementById("memberTargetMetric"),
  memberPayloadMetric: document.getElementById("memberPayloadMetric"),
  opsTabs: document.querySelectorAll("[data-ops-tab]"),
  opsPanes: document.querySelectorAll("[data-ops-panel]"),
  opsDecisionSummary: document.getElementById("opsDecisionSummary"),
  crisisButtons: document.getElementById("crisisButtons"),
  crisisEventList: document.getElementById("crisisEventList"),
  formationType: document.getElementById("formationType"),
  formationSpacing: document.getElementById("formationSpacing"),
  formationSpacingValue: document.getElementById("formationSpacingValue"),
  applyFormation: document.getElementById("applyFormation"),
  formationScopeHint: document.getElementById("formationScopeHint"),
  upperGroupName: document.getElementById("upperGroupName"),
  createUpperGroup: document.getElementById("createUpperGroup"),
  upperGroupChoices: document.getElementById("upperGroupChoices"),
  teamHierarchy: document.getElementById("teamHierarchy"),
  pendingConfirmations: document.getElementById("pendingConfirmations"),
  certificateList: document.getElementById("certificateList"),
  replayResult: document.getElementById("replayResult"),
  missionGraph: document.getElementById("missionGraph"),
  batteryCrisisList: document.getElementById("batteryCrisisList"),
  swarmGroupName: document.getElementById("swarmGroupName"),
  swarmCreateGroup: document.getElementById("swarmCreateGroup"),
  swarmGroupList: document.getElementById("swarmGroupList"),
  swarmSelectAll: document.getElementById("swarmSelectAll"),
  swarmClearSelection: document.getElementById("swarmClearSelection"),
  swarmMakeLeader: document.getElementById("swarmMakeLeader"),
  swarmRecordSelected: document.getElementById("swarmRecordSelected"),
  swarmPhotoSelected: document.getElementById("swarmPhotoSelected"),
  swarmMembers: document.getElementById("swarmMembers"),
  decision: document.getElementById("decision"),
  logs: document.getElementById("logs"),
};

const state = {
  world: null,
  swarm: null,
  contract: null,
  telemetry: null,
  renderedTelemetry: null,
  lastResult: null,
  previewResult: null,
  previewSwarm: null,
  pendingConfirmationId: null,
  pendingConfirmations: [],
  certificates: [],
  replayResults: {},
  activeReplayId: null,
  selectedChildGroupIds: new Set(),
  activeOpsTab: "decision",
  selectedSwarmMembers: new Set(),
  selectionLeaderId: null,
  activeTelemetryMemberId: null,
  swarmGroups: [],
  activeSwarmGroupId: null,
  selectionContextRestored: false,
  mapTargets: { A: null, B: null, C: null },
  nextMapTargetSlot: "A",
  sessionEvents: [],
  trail: [],
  animation: null,
  swarmAnimation: null,
  busy: false,
  reduceMotion: uiSuiteMode || window.matchMedia("(prefers-reduced-motion: reduce)").matches,
  drag: { active: false, x: 0, y: 0, theta: 0.78, height: 88 },
};

let animationFrameId = null;

const sceneState = {
  scene: null,
  camera: null,
  renderer: null,
  drone: null,
  droneRotors: [],
  homePad: null,
  target: null,
  altitudeLine: null,
  routeLine: null,
  previewLine: null,
  trailLine: null,
  noFlyMeshes: [],
  obstacleHighlights: [],
  swarmGroup: null,
  swarmSignature: "",
  previewSwarmGroup: null,
  previewSwarmSignature: "",
};

const mapCtx = els.map2d.getContext("2d");
let mapLabelBoxes = [];
const majorMapLabelTypes = new Set(["hospital", "school", "university", "operations"]);
const facadeTextureCache = new Map();
const SELECTION_STORAGE_KEY = "iha.swarmSelection";
const GROUPS_STORAGE_KEY = "iha.swarmGroups";

function escapeHtml(value) {
  return String(value ?? "").replace(/_/g, " ").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#039;",
  }[char]));
}

// Visible labels may replace technical separators, but API-facing attribute
// values must preserve the exact identifier they send back to the backend.
function escapeAttribute(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#039;",
  }[char]));
}

function statusLabel(status) {
  return {
    accepted: "Onaylandı",
    rejected: "Reddedildi",
    needs_confirmation: "Onay bekliyor",
    clarification_needed: "Netleştirme gerekiyor",
    unknown: "Tanınmayan komut",
    log: "Kayıt",
    ready: "Hazır",
  }[status] || status;
}

function outcomeForResult(result) {
  if (result?.intent?.action === "clarification_needed") return "clarification_needed";
  return result?.status || "ready";
}

function actionLabel(action) {
  return {
    get_telemetry: "Durum sorgusu",
    takeoff: "Kalkış",
    land: "Güvenli iniş",
    return_to_home: "Eve dönüş",
    go_to: "Hedefe git",
    mission_plan: "Görev planı",
    swarm_status: "Sürü durumu",
    swarm_init: "Sürü kurulumu",
    swarm_set_leader: "Lider değişimi",
    swarm_set_formation: "Formasyon değişimi",
    swarm_simulate_event: "Sürü olayı",
    swarm_payload_task: "Faydalı yük görevi",
    swarm_run_boids: "Boid sürü akışı",
    swarm_move_group: "Seçili grup hareketi",
    swarm_sequence_split: "Sıralı ayrılma",
    clarification_needed: "Netleştirme",
    reject: "Reddedilen intent",
    unknown: "Bilinmeyen intent",
  }[action] || action || "-";
}

function actionLabelForResult(result, action) {
  const affected = result?.actor_scope?.affected_member_ids || [];
  if (action === "swarm_move_group" && (result?.intent?.route_policy || "").split(" ").includes("vertical_takeoff")) {
    return "Dikey kalkış";
  }
  if (action === "swarm_move_group" && affected.length === 1) {
    return "Tekil İHA hareketi";
  }
  return actionLabel(action);
}

function riskLabel(level) {
  return {
    low: "Düşük",
    medium: "Orta",
    high: "Yüksek",
    critical: "Kritik",
  }[level] || level || "-";
}

function feasibilityLabel(value) {
  return {
    sufficient: "Yeterli",
    marginal: "Sınırda",
    insufficient: "Yetersiz",
    critical: "Kritik",
  }[value] || value || "-";
}

function syntheticRiskLabel(value) {
  return {
    synthetic_low: "Düşük",
    synthetic_medium: "Orta",
    synthetic_high: "Yüksek",
    synthetic_blocked: "Engelli",
  }[value] || value || "-";
}

function flightModeLabel(value) {
  return {
    LANDED: "Yerde",
    HOVER: "Askıda",
    MISSION: "Görevde",
    RTH: "Eve dönüş",
  }[value] || humanizeToken(value);
}

function formationLabel(value) {
  return {
    line: "Çizgi",
    v_shape: "V düzeni",
    grid: "Grid",
    orbit: "Orbit",
    search_sweep: "Arama taraması",
    escort: "Refakat",
    return_column: "Dönüş kolonu",
    distributed_flock: "Dağıtık boid akışı",
  }[value] || value || "-";
}

function leaderStrategyLabel(value) {
  return {
    manual: "Manuel",
    highest_battery: "En yüksek batarya",
    best_communication: "En iyi ağ",
    widest_sensor: "En geniş sensör",
    closest_to_target: "Hedefe en yakın",
    lowest_risk: "En düşük risk",
    balanced_score: "Karma skor",
  }[value] || value || "-";
}

function eventLabel(value) {
  return {
    communication_loss: "İletişim kaybı",
    leader_battery_drop: "Lider batarya düşüşü",
    gps_drift: "GPS sapması",
    wind_cell: "Rüzgar hücresi",
    follower_lag: "Takipçi gecikmesi",
    obstacle_detected: "Engel algılandı",
    nfz_approach: "Saha yaklaşım olayı",
    sensor_fault: "Sensör arızası",
    motor_fault: "Motor arızası",
    payload_fault: "Payload arızası",
    payload_task: "Faydalı yük görevi",
    priority_shift: "Öncelik değişimi",
    leader_loss: "Lider kaybı",
    boid_flow: "Dağıtık boid akışı",
  }[value] || value || "-";
}

function payloadTaskLabel(value) {
  return {
    start_recording: "Kayıt",
    stop_recording: "Kayıt durdu",
    take_photo: "Foto",
    thermal_scan: "Termal",
    lock_gimbal: "Gimbal",
    mapping_survey: "Haritalama",
    spotlight_target: "Projektör",
    relay_link: "Röle",
    cargo_delivery: "Kargo",
    agri_scan: "Tarım",
    inspection_scan: "İnceleme",
  }[value] || value || "-";
}

function payloadModeLabel(value) {
  return {
    idle: "beklemede",
    visible: "görsel",
    thermal: "termal",
    mapping: "haritalama",
    agriculture: "tarım",
    inspection: "inceleme",
    multispectral: "multispektral",
  }[value] || value || "-";
}

function actorPoolLabel(value) {
  return {
    swarm: "Tüm filo",
    selected_members: "Seçili grup",
    active_group: "Aktif grup",
    intent: "Komut bağlamı",
  }[value] || humanizeToken(value || "Filo");
}

function payloadIsActive(payload) {
  if (!payload) return false;
  return Boolean(
    payload.active_task ||
    payload.camera?.recording ||
    payload.gimbal?.target_lock ||
    payload.spotlight_on ||
    payload.relay_active ||
    (payload.coverage?.mode && payload.coverage.mode !== "idle")
  );
}

function shortHash(value) {
  if (!value) return "-";
  return String(value).replace("sha256:", "").slice(0, 12);
}

function format3dPosition(data) {
  if (!data) return "0.0, 0.0, 0.0 m";
  return `${Number(data.x || 0).toFixed(1)}, ${Number(data.y || 0).toFixed(1)}, ${Number(data.altitude || 0).toFixed(1)} m`;
}

function formatTelemetryTarget(data) {
  if (!data) return "Yok";
  const hasHorizontalTarget = data.target_x !== null && data.target_x !== undefined && data.target_y !== null && data.target_y !== undefined;
  if (hasHorizontalTarget) {
    return `${Number(data.target_x).toFixed(1)}, ${Number(data.target_y).toFixed(1)} · ${Number(data.altitude || 0).toFixed(1)} m`;
  }
  if (data.in_air && Number(data.altitude || 0) > 0) {
    return `İrtifa ${Number(data.altitude).toFixed(1)} m`;
  }
  return "Yok";
}

function isAcceptedTakeoffResult(result) {
  return result?.status === "accepted" && result?.intent?.action === "takeoff" && result?.after;
}

function decisionMessageForResult(result) {
  if (isAcceptedTakeoffResult(result)) {
    return `İrtifa ${Number(result.after.altitude || 0).toFixed(1)} m’ye çıktı; yatay konum sabit kaldı.`;
  }
  return result?.response || "Güvenlik sözleşmesi değerlendirildi.";
}

function logCommandForResult(result) {
  if (isAcceptedTakeoffResult(result)) {
    return `Kalkış onaylandı → ${result.after.mode || "HOVER"} ${Number(result.after.altitude || 0).toFixed(1)} m`;
  }
  if (result?.status === "needs_confirmation" && result?.intent?.action === "takeoff") {
    return `Kalkış onayı bekliyor → hedef ${Number(result.intent.target_altitude || 0).toFixed(1)} m`;
  }
  return result?.raw_command || result?.response || "Görev kaydı";
}

function ruleStatusLabel(status) {
  return {
    passed: "Geçti",
    failed: "Engel",
    warning: "Uyarı",
  }[status] || status;
}

function setConnection() {}

function setBusy(isBusy, label = null) {
  state.busy = isBusy;
  [
    els.send,
    els.preview,
    els.reset,
    els.confirmBtn,
    els.cancelBtn,
    els.swarmMakeLeader,
    els.swarmRecordSelected,
    els.swarmPhotoSelected,
    els.swarmCreateGroup,
    els.applyFormation,
    els.createUpperGroup,
  ].filter(Boolean).forEach((button) => {
    button.disabled = isBusy;
  });
  els.crisisButtons?.querySelectorAll("button").forEach((button) => {
    button.disabled = isBusy;
  });
  if (!isBusy) updateSwarmSelectionTools();
}

function compactReason(value, maxLength = 92) {
  const text = String(value || "").replace(/\s+/g, " ").trim();
  if (!text) return "";
  return text.length > maxLength ? `${text.slice(0, maxLength - 1)}…` : text;
}

function renderPlainDecision(message, status = "", meta = {}) {
  els.decision.className = status ? `decisionCard plain ${status}` : "decisionCard plain";
  els.decision.dataset.outcome = status || meta.status || "ready";
  const label = statusLabel(status || meta.status || "ready");
  const title = meta.title || message || "İşlem sonucu";
  const detail = meta.detail || (meta.title ? message : "");
  const chips = (meta.chips || []).filter(Boolean).slice(0, 6);
  els.decision.innerHTML = `
    <div class="plainDecisionTop">
      <span class="decisionStateChip">${escapeHtml(label)}</span>
      <strong>${escapeHtml(title)}</strong>
    </div>
    ${detail ? `<p>${escapeHtml(compactReason(detail, 140))}</p>` : ""}
    ${chips.length ? `<div class="plainDecisionChips">${chips.map((chip) => `<span>${escapeHtml(chip)}</span>`).join("")}</div>` : ""}
  `;
}

function clearPreviewForContextChange(message = "Takım seçimi değiştiği için mevcut ön izleme iptal edildi.") {
  const hadPreviewContext = Boolean(state.previewResult || state.previewSwarm || state.pendingConfirmationId);
  state.previewResult = null;
  state.previewSwarm = null;
  state.pendingConfirmationId = null;
  sceneState.previewSwarmSignature = "";
  updatePreviewSwarmScene();
  els.confirmActions?.classList.remove("visible");
  if (hadPreviewContext) {
    renderPlainDecision(message, "ready", {
      title: "Ön izleme iptal edildi",
      chips: ["Bağlam değişti"],
    });
  }
}

async function requestJson(url, options = {}) {
  let response;
  try {
    response = await fetch(url, options);
  } catch (error) {
    setConnection(false);
    throw new Error("Sunucuya ulaşılamadı.");
  }
  setConnection(true);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(payload.detail || "İstek tamamlanamadı.");
  }
  return payload;
}

function shortZoneLabel(zone) {
  const label = zone.label || "";
  if (label.includes("Okul") || label.includes("Kreş")) return "EĞİTİM";
  if (label.includes("Klinik") || label.includes("Sağlık")) return "SAĞLIK";
  return "TAMPON";
}

function displayProfile(profile) {
  return {
    strict_demo: "Sıkı ilçe",
    relaxed_demo: "Geniş ilçe",
    competition_demo: "Yarışma",
    research_demo: "Araştırma modu",
  }[profile] || humanizeToken(profile) || "-";
}

function profileLabel(value) {
  return {
    balanced: "Dengeli",
    scout: "Keşif",
    energy_saver: "Enerji koruyucu",
    comms_anchor: "İletişim düğümü",
    fast_responder: "Hızlı müdahale",
    safety_guard: "Emniyet gözcüsü",
  }[value] || humanizeToken(value);
}

function memberRoleLabel(value) {
  return {
    leader: "Lider",
    follower: "Takipçi",
    scout: "Keşif",
    relay: "Röle",
    safety: "Emniyet",
    observer: "Gözlemci",
    task_member: "Görev üyesi",
    solo_actor: "Tekil aktör",
  }[value] || humanizeToken(value);
}

function followingStatusLabel(value) {
  return {
    ground_staged: "Yerde hazır",
    wide_sensor_lead: "Geniş sensör liderliği",
    energy_aware_lead: "Enerji odaklı liderlik",
    mesh_anchor_lead: "Mesh merkez liderliği",
    fast_response_lead: "Hızlı müdahale liderliği",
    safety_margin_lead: "Güvenlik marjı liderliği",
    balanced_lead: "Dengeli liderlik",
    mesh_synchronized: "Mesh senkron",
    wide_sweep: "Geniş tarama",
    energy_compact: "Enerji kompakt",
    rapid_follow: "Hızlı takip",
    expanded_safety_margin: "Geniş güvenlik marjı",
    nominal: "Nominal",
    boid_separation: "Ayrışma düzeltmesi",
    boid_geofence_steer: "Sınırdan kaçınma",
    boid_obstacle_steer: "Engelden kaçınma",
    boid_avoidance_priority: "Kaçınma öncelikli",
    boid_banking_turn: "Yatışlı dönüş",
    distributed_actor_lead: "Dağıtık aktör lideri",
    boid_actor: "Dağıtık aktör",
    communication_degraded: "İletişim zayıf",
    energy_critical: "Enerji kritik",
    gps_drift: "GPS sapması",
    wind_hold: "Rüzgar beklemesi",
    lagging: "Gecikmeli takip",
    sensor_degraded: "Sensör zayıf",
    leader_lost: "Lider kaybı",
    solo_direct: "Tekil görev",
    group_leader_direct: "Grup lideri",
    group_task_direct: "Grup görevi",
    vertical_takeoff: "Dikey kalkış",
    solo_detached: "Yalnız görev",
    battery_return_home: "Eve dönüyor",
    energy_safe_hold: "Güvenli bekleme",
    returning_home: "Eve dönüş",
    safe_hold: "Güvenli bekleme",
    task_member: "Takım üyesi",
    solo_actor: "Tekil İHA",
  }[value] || humanizeToken(value);
}

function behaviorModeLabel(value) {
  return {
    ground_staging: "Yerde hazırlık",
    leader_follow: "Lider takip",
    distributed_boids: "Dağıtık boid",
    selected_group_move: "Seçili grup hareketi",
    solo_direct: "Tekil hareket",
    solo_sequence: "Sıralı ayrılma",
  }[value] || humanizeToken(value);
}

function capabilityLabel(value) {
  return {
    camera: "kamera",
    thermal: "termal",
    gimbal: "gimbal",
    mapping: "haritalama",
    spotlight: "projektör",
    speaker: "hoparlör",
    cargo: "kargo",
    relay: "röle",
    agriculture: "tarım",
    inspection: "inceleme",
  }[value] || humanizeToken(value);
}

function capabilityListLabel(values = []) {
  const labels = values.slice(0, 3).map((value) => capabilityLabel(value)).filter(Boolean);
  return labels.length ? labels.join(" / ") : "kamera";
}

function humanizeToken(value) {
  if (!value) return "-";
  return String(value)
    .replace(/[_.-]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .replace(/\b\w/g, (char) => char.toLocaleUpperCase("tr-TR"));
}

function ruleLabel(value) {
  return humanizeToken(value);
}

function safeCommandFromAlternative(alternative) {
  if (!alternative) return "";
  const params = alternative.parameters || {};
  if (alternative.action === "takeoff") {
    const altitude = params.target_altitude ?? params.altitude;
    return altitude === undefined ? "" : `${altitude} metreye kalk`;
  }
  if (alternative.action === "go_to") {
    const altitude = params.altitude ?? params.target_altitude;
    if (params.x === undefined || params.y === undefined || altitude === undefined) return "";
    return `${params.x} ${params.y} ${altitude} noktasına git`;
  }
  if (alternative.action === "land") return "İniş yap";
  if (alternative.action === "return_to_home") return "Eve dön";
  return "";
}

function setMobileTab(tabName) {
  document.body.dataset.mobileTab = tabName;
  els.mobileTabs.forEach((button) => {
    button.classList.toggle("active", button.dataset.mobileTab === tabName);
  });
}

function simVector(data) {
  return new THREE.Vector3(data.x || 0, data.altitude || 0, -(data.y || 0));
}

function makeMaterial(color, options = {}) {
  return new THREE.MeshStandardMaterial({
    color,
    roughness: 0.72,
    metalness: 0.08,
    ...options,
  });
}

function createLabel(text, color = "#25302b", options = {}) {
  const labelText = compactSceneLabel(text, options.maxChars || 24);
  const canvas = document.createElement("canvas");
  canvas.width = 512;
  canvas.height = 128;
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  const fontSize = Number(options.fontSize || (labelText.length > 18 ? 28 : 32));
  ctx.font = `700 ${fontSize}px Inter, system-ui, sans-serif`;
  const textWidth = ctx.measureText(labelText).width;
  const boxWidth = Math.min(492, Math.max(140, textWidth + 44));
  const boxX = (canvas.width - boxWidth) / 2;
  ctx.fillStyle = "rgba(255, 252, 245, 0.90)";
  ctx.strokeStyle = "rgba(74, 91, 83, 0.26)";
  ctx.lineWidth = 3;
  roundRect(ctx, boxX, 24, boxWidth, 72, 10);
  ctx.fill();
  ctx.stroke();
  ctx.fillStyle = color;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(labelText, 256, 61);
  const texture = new THREE.CanvasTexture(canvas);
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: texture, transparent: true }));
  const spriteWidth = Number(options.width || Math.min(34, Math.max(16, boxWidth / 15)));
  const spriteHeight = Number(options.height || 6.2);
  sprite.scale.set(spriteWidth, spriteHeight, 1);
  sprite.userData.label = { fullText: String(text || ""), displayText: labelText };
  return sprite;
}

function compactSceneLabel(text, maxChars = 24) {
  const value = String(text || "").replace(/\s+/g, " ").trim();
  if (value.length <= maxChars) return value;
  return `${value.slice(0, Math.max(4, maxChars - 1)).trimEnd()}…`;
}

function roundRect(ctx, x, y, width, height, radius) {
  ctx.beginPath();
  ctx.moveTo(x + radius, y);
  ctx.arcTo(x + width, y, x + width, y + height, radius);
  ctx.arcTo(x + width, y + height, x, y + height, radius);
  ctx.arcTo(x, y + height, x, y, radius);
  ctx.arcTo(x, y, x + width, y, radius);
  ctx.closePath();
}

function initScene() {
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0xe8eadf);
  scene.fog = new THREE.Fog(0xe8eadf, 300, 900);

  const camera = new THREE.PerspectiveCamera(48, 1, 0.1, 1200);
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(uiSuiteMode ? 1 : Math.min(window.devicePixelRatio || 1, 2));
  renderer.shadowMap.enabled = !uiSuiteMode;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  els.scene3d.appendChild(renderer.domElement);

  const hemi = new THREE.HemisphereLight(0xfffbf0, 0xb9c7b7, 1.55);
  scene.add(hemi);
  const sun = new THREE.DirectionalLight(0xfff7e2, 1.95);
  sun.position.set(-70, 120, 90);
  sun.castShadow = !uiSuiteMode;
  if (!uiSuiteMode) sun.shadow.mapSize.set(2048, 2048);
  scene.add(sun);

  const ground = new THREE.Mesh(
    new THREE.PlaneGeometry(WORLD_SCENE_SIZE, WORLD_SCENE_SIZE),
    new THREE.MeshStandardMaterial({ color: 0xded8c6, roughness: 0.96, metalness: 0.01 })
  );
  ground.rotation.x = -Math.PI / 2;
  ground.receiveShadow = true;
  scene.add(ground);
  const grid = new THREE.GridHelper(WORLD_SCENE_SIZE, 70, 0x9aa59b, 0xc8c1ae);
  grid.position.y = 0.03;
  scene.add(grid);

  sceneState.homePad = createHomePad();
  scene.add(sceneState.homePad);
  sceneState.drone = createDrone();
  scene.add(sceneState.drone);
  sceneState.target = createTargetMarker();
  scene.add(sceneState.target);
  sceneState.swarmGroup = new THREE.Group();
  scene.add(sceneState.swarmGroup);
  sceneState.previewSwarmGroup = new THREE.Group();
  scene.add(sceneState.previewSwarmGroup);
  sceneState.altitudeLine = createLine(0x25302b, 0.46);
  scene.add(sceneState.altitudeLine);
  sceneState.routeLine = createLine(0x24708f, 0.9);
  scene.add(sceneState.routeLine);
  sceneState.previewLine = createLine(0x69539b, 0.62);
  scene.add(sceneState.previewLine);
  sceneState.trailLine = createLine(0x4a5b53, 0.42);
  scene.add(sceneState.trailLine);

  sceneState.scene = scene;
  sceneState.camera = camera;
  sceneState.renderer = renderer;
  updateCamera();
  bindSceneDrag();
}

function createTrainingCorridor() {
  const group = new THREE.Group();
  const mat = new THREE.MeshStandardMaterial({ color: 0x24708f, transparent: true, opacity: 0.06, roughness: 0.9 });
  for (let x = -80; x <= 80; x += 40) {
    const strip = new THREE.Mesh(new THREE.BoxGeometry(2, 0.08, 180), mat);
    strip.position.set(x, 0.08, 0);
    group.add(strip);
  }
  return group;
}

function createHomePad() {
  const group = new THREE.Group();
  const pad = new THREE.Mesh(new THREE.CylinderGeometry(10, 10, 0.7, 64), makeMaterial(0xb8741b));
  pad.position.y = 0.35;
  pad.receiveShadow = true;
  group.add(pad);
  const ring = new THREE.Mesh(
    new THREE.TorusGeometry(10.6, 0.35, 12, 64),
    new THREE.MeshBasicMaterial({ color: 0xf0c66c })
  );
  ring.rotation.x = Math.PI / 2;
  ring.position.y = 0.78;
  group.add(ring);
  const label = createLabel("HOME", "#68430e", { maxChars: 8, width: 15, height: 4.6, fontSize: 28 });
  label.position.set(0, 9, 15);
  group.add(label);
  return group;
}

function worldHome() {
  return state.world?.home || { x: 0, y: 0, altitude: 0, label: "HOME" };
}

function updateHomePadPosition() {
  if (!sceneState.homePad) return;
  const home = worldHome();
  sceneState.homePad.position.set(Number(home.x || 0), 0, -Number(home.y || 0));
}

function createDrone() {
  const group = new THREE.Group();
  const body = new THREE.Mesh(new THREE.BoxGeometry(6, 1.6, 3.2), makeMaterial(0x24708f));
  body.castShadow = true;
  group.add(body);
  const nose = new THREE.Mesh(new THREE.ConeGeometry(1.5, 3, 24), makeMaterial(0xf7f2e7));
  nose.rotation.z = -Math.PI / 2;
  nose.position.x = 4.1;
  nose.castShadow = true;
  group.add(nose);
  const armMat = makeMaterial(0xe6dcc9);
  const armA = new THREE.Mesh(new THREE.BoxGeometry(18, 0.45, 0.45), armMat);
  const armB = new THREE.Mesh(new THREE.BoxGeometry(0.45, 0.45, 18), armMat);
  armA.castShadow = true;
  armB.castShadow = true;
  group.add(armA, armB);
  const rotorMat = new THREE.MeshBasicMaterial({ color: 0x25302b, transparent: true, opacity: 0.72 });
  for (const [x, z] of [[-9, -9], [9, -9], [-9, 9], [9, 9]]) {
    const mast = new THREE.Mesh(new THREE.CylinderGeometry(0.45, 0.45, 1.2, 16), armMat);
    mast.position.set(x, 0.5, z);
    const rotor = new THREE.Mesh(new THREE.BoxGeometry(8, 0.08, 0.65), rotorMat);
    rotor.position.set(x, 1.15, z);
    rotor.castShadow = true;
    sceneState.droneRotors.push(rotor);
    group.add(mast, rotor);
  }
  group.position.set(0, 0, 0);
  return group;
}

function createTargetMarker() {
  const group = new THREE.Group();
  const cone = new THREE.Mesh(new THREE.ConeGeometry(4, 10, 28), makeMaterial(0x69539b));
  cone.position.y = 5;
  cone.castShadow = true;
  group.add(cone);
  const ring = new THREE.Mesh(new THREE.TorusGeometry(7, 0.35, 10, 48), new THREE.MeshBasicMaterial({ color: 0x9b8ac5 }));
  ring.rotation.x = Math.PI / 2;
  ring.position.y = 0.2;
  group.add(ring);
  group.visible = false;
  return group;
}

function createLine(color, opacity) {
  return new THREE.Line(
    new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(), new THREE.Vector3()]),
    new THREE.LineBasicMaterial({ color, transparent: true, opacity })
  );
}

function buildWorldObjects() {
  if (!sceneState.scene || !state.world) return;
  sceneState.noFlyMeshes.forEach((mesh) => sceneState.scene.remove(mesh));
  sceneState.noFlyMeshes = [];
  clearObstacleHighlights();
  updateHomePadPosition();

  const maxAlt = state.world.bounds.max_altitude;

  buildResearchObjects(maxAlt);
}

function buildResearchObjects(maxAlt) {
  const layers = state.world?.research_layers;
  if (!layers || !sceneState.scene) return;
  if (layers.operation_clear_zone?.center && layers.operation_clear_zone?.radius_m) {
    const zone = layers.operation_clear_zone;
    const disc = new THREE.Mesh(
      new THREE.CircleGeometry(zone.radius_m, 64),
      new THREE.MeshBasicMaterial({ color: 0x2f7d55, transparent: true, opacity: 0.10, side: THREE.DoubleSide })
    );
    disc.rotation.x = -Math.PI / 2;
    disc.position.set(zone.center[0], 0.18, -zone.center[1]);
    const ring = new THREE.Mesh(
      new THREE.TorusGeometry(zone.radius_m, 0.22, 8, 96),
      new THREE.MeshBasicMaterial({ color: 0x78a889, transparent: true, opacity: 0.42 })
    );
    ring.rotation.x = Math.PI / 2;
    ring.position.set(zone.center[0], 0.42, -zone.center[1]);
    sceneState.scene.add(disc, ring);
    sceneState.noFlyMeshes.push(disc, ring);
  }
  for (const zone of layers.terrain_zones || []) {
    const patch = createTerrainPatch(zone);
    if (patch) {
      sceneState.scene.add(patch);
      sceneState.noFlyMeshes.push(patch);
    }
  }
  for (const cluster of layers.tree_clusters || []) {
    const trees = createTreeCluster(cluster);
    if (trees) {
      sceneState.scene.add(trees);
      sceneState.noFlyMeshes.push(trees);
    }
  }
  for (const road of layers.road_segments || []) {
    const strip = createRoadStrip(road);
    sceneState.scene.add(strip);
    sceneState.noFlyMeshes.push(strip);
  }
  addBuildingLayer(layers.buildings || []);
  for (const tower of layers.communication_towers || []) {
    const mast = new THREE.Mesh(
      new THREE.CylinderGeometry(1.4, 1.4, Math.min(maxAlt, 30), 16),
      new THREE.MeshBasicMaterial({ color: 0x69539b, transparent: true, opacity: 0.72 })
    );
    mast.position.set(tower.x, Math.min(maxAlt, 30) / 2, -tower.y);
    const coverage = new THREE.Mesh(
      new THREE.CylinderGeometry(tower.radius_m, tower.radius_m, 1, 64, 1, true),
      new THREE.MeshBasicMaterial({ color: 0x69539b, transparent: true, opacity: 0.035, side: THREE.DoubleSide })
    );
    coverage.position.set(tower.x, 1, -tower.y);
    sceneState.scene.add(mast, coverage);
    sceneState.noFlyMeshes.push(mast, coverage);
  }
  const landmarkLabelCounts = {};
  for (const [index, landmark] of (layers.landmarks || []).entries()) {
    if (!shouldRender3dLandmark(landmark, index)) continue;
    const pos = landmarkWorldPosition(landmark);
    const marker = createLandmarkMarker(landmark);
    marker.position.set(pos.x, pos.z ? Math.max(0.25, pos.z - 0.6) : 0.25, -pos.y);
    sceneState.scene.add(marker);
    sceneState.noFlyMeshes.push(marker);
    if (shouldLabel3dLandmark(landmark, landmarkLabelCounts)) {
      const label = createLabel(landmark.label, landmarkColorCss(landmark.type), {
        maxChars: 18,
        width: 22,
        height: 5.6,
        fontSize: 27,
      });
      label.position.set(pos.x, Math.max(18, (pos.z || 0) + 8), -pos.y);
      sceneState.scene.add(label);
      sceneState.noFlyMeshes.push(label);
    }
  }
  for (const cell of layers.weather_cells || []) {
    const mesh = new THREE.Mesh(
      new THREE.CylinderGeometry(cell.radius, cell.radius, maxAlt * 0.55, 48, 1, true),
      new THREE.MeshBasicMaterial({ color: 0xb8741b, transparent: true, opacity: 0.07, side: THREE.DoubleSide })
    );
    mesh.position.set(cell.center[0], maxAlt * 0.28, -cell.center[1]);
    sceneState.scene.add(mesh);
    sceneState.noFlyMeshes.push(mesh);
  }
  for (const zone of layers.gps_degraded_zones || []) {
    const mesh = new THREE.Mesh(
      new THREE.CylinderGeometry(zone.radius, zone.radius, maxAlt * 0.45, 40, 1, true),
      new THREE.MeshBasicMaterial({ color: 0xba4b42, transparent: true, opacity: 0.055, side: THREE.DoubleSide })
    );
    mesh.position.set(zone.center[0], maxAlt * 0.22, -zone.center[1]);
    sceneState.scene.add(mesh);
    sceneState.noFlyMeshes.push(mesh);
  }
  for (const obstacle of layers.obstacles || []) {
    if (obstacle.type === "box") {
      const mesh = new THREE.Mesh(
        new THREE.BoxGeometry(obstacle.width, obstacle.height, obstacle.depth),
        new THREE.MeshBasicMaterial({ color: 0xba4b42, transparent: true, opacity: 0.22 })
      );
      mesh.position.set(obstacle.x, obstacle.height / 2, -obstacle.y);
      sceneState.scene.add(mesh);
      sceneState.noFlyMeshes.push(mesh);
    }
    if (obstacle.type === "cylinder") {
      const mesh = new THREE.Mesh(
        new THREE.CylinderGeometry(obstacle.radius, obstacle.radius, obstacle.height, 24),
        new THREE.MeshBasicMaterial({ color: 0xba4b42, transparent: true, opacity: 0.24 })
      );
      mesh.position.set(obstacle.x, obstacle.height / 2, -obstacle.y);
      sceneState.scene.add(mesh);
      sceneState.noFlyMeshes.push(mesh);
    }
  }
  for (const target of layers.search_targets || []) {
    const marker = new THREE.Mesh(
      new THREE.OctahedronGeometry(3.8),
      new THREE.MeshBasicMaterial({ color: 0x69539b, transparent: true, opacity: 0.82 })
    );
    marker.position.set(target.x, 4.5, -target.y);
    sceneState.scene.add(marker);
    sceneState.noFlyMeshes.push(marker);
  }
}

function shouldRender3dLandmark(landmark, index) {
  const prominent = ["hospital", "school", "university", "civic", "market", "transit", "operations", "industrial", "logistics"];
  if (prominent.includes(landmark.type)) return true;
  return index < 42;
}

function shouldLabel3dLandmark(landmark, counts) {
  const limits = {
    hospital: 4,
    school: 6,
    university: 4,
    civic: 3,
    market: 3,
    transit: 2,
    operations: 2,
    industrial: 2,
    logistics: 2,
  };
  const limit = limits[landmark.type] || 0;
  if (!limit) return false;
  counts[landmark.type] = counts[landmark.type] || 0;
  if (counts[landmark.type] >= limit) return false;
  counts[landmark.type] += 1;
  return true;
}

function addBuildingLayer(buildings) {
  if (!sceneState.scene || !buildings.length) return;
  const instancedGroups = new Map();
  for (const building of buildings) {
    if (!shouldInstanceBuilding(building)) {
      const group = createBuildingGroup(building);
      group.position.set(building.x, 0, -building.y);
      group.rotation.y = -THREE.MathUtils.degToRad(building.rotation_deg || 0);
      sceneState.scene.add(group);
      sceneState.noFlyMeshes.push(group);
      continue;
    }
    const key = `${building.category}:${building.district}:${buildingColor(building.district, building.category)}`;
    if (!instancedGroups.has(key)) instancedGroups.set(key, []);
    instancedGroups.get(key).push(building);
  }
  const matrix = new THREE.Matrix4();
  const quaternion = new THREE.Quaternion();
  const scale = new THREE.Vector3();
  for (const items of instancedGroups.values()) {
    const sample = items[0];
    const mesh = new THREE.InstancedMesh(
      new THREE.BoxGeometry(1, 1, 1),
      makeMaterial(buildingColor(sample.district, sample.category), { roughness: 0.92, metalness: 0.015 }),
      items.length
    );
    mesh.receiveShadow = true;
    mesh.castShadow = false;
    items.forEach((building, index) => {
      quaternion.setFromEuler(new THREE.Euler(0, -THREE.MathUtils.degToRad(building.rotation_deg || 0), 0));
      scale.set(building.width, building.height, building.depth);
      matrix.compose(new THREE.Vector3(building.x, building.height / 2, -building.y), quaternion, scale);
      mesh.setMatrixAt(index, matrix);
    });
    mesh.instanceMatrix.needsUpdate = true;
    sceneState.scene.add(mesh);
    sceneState.noFlyMeshes.push(mesh);
  }
}

function shouldInstanceBuilding(building) {
  return ["detached_house", "garden_house", "row_house", "apartment"].includes(building.category) && building.height < 24;
}

function createBuildingGroup(building) {
  const group = new THREE.Group();
  const material = makeMaterial(buildingColor(building.district, building.category), { roughness: 0.9, metalness: 0.02 });
  const mesh = new THREE.Mesh(
    new THREE.BoxGeometry(building.width, building.height, building.depth),
    material
  );
  mesh.position.y = building.height / 2;
  mesh.castShadow = building.height > 18;
  mesh.receiveShadow = true;
  group.add(mesh);
  const facade = createFacadeDetails(building);
  if (facade) group.add(facade);
  if (building.height > 12) {
    const edges = new THREE.LineSegments(
      new THREE.EdgesGeometry(mesh.geometry),
      new THREE.LineBasicMaterial({ color: 0xd7e1ea, transparent: true, opacity: building.height > 35 ? 0.18 : 0.10 })
    );
    edges.position.copy(mesh.position);
    group.add(edges);
  }
  const roofMarker = createRoofMarker(building);
  if (roofMarker) {
    roofMarker.position.y = building.height + 0.35;
    group.add(roofMarker);
  }
  const isResidential = isResidentialCategory(building.category);
  const lotExtra = building.category === "garden_house" ? 10 : isResidential ? 7 : 2.2;
  const footprint = new THREE.Mesh(
    new THREE.BoxGeometry(building.width + lotExtra, 0.05, building.depth + lotExtra),
    new THREE.MeshBasicMaterial({
      color: isResidential ? 0xcfc6b4 : 0xc5bdad,
      transparent: true,
      opacity: isResidential ? 0.24 : 0.30,
    })
  );
  footprint.position.y = 0.03;
  group.add(footprint);
  return group;
}

function createFacadeDetails(building) {
  if (building.height < 7 || building.width < 5 || building.depth < 5) return null;
  const texture = facadeTexture(building.category || building.district || "default");
  const opacity = building.height > 28 ? 0.42 : 0.30;
  const material = new THREE.MeshBasicMaterial({
    map: texture,
    transparent: true,
    opacity,
    depthWrite: false,
    side: THREE.DoubleSide,
  });
  const group = new THREE.Group();
  const verticalInset = Math.max(1.1, building.height * 0.08);
  const facadeHeight = Math.max(3.2, building.height - verticalInset * 1.6);
  const y = verticalInset + facadeHeight / 2;
  const front = new THREE.Mesh(new THREE.PlaneGeometry(Math.max(3.2, building.width * 0.78), facadeHeight), material);
  front.position.set(0, y, building.depth / 2 + 0.055);
  group.add(front);
  const side = new THREE.Mesh(new THREE.PlaneGeometry(Math.max(3.2, building.depth * 0.72), facadeHeight), material);
  side.position.set(building.width / 2 + 0.055, y, 0);
  side.rotation.y = Math.PI / 2;
  group.add(side);
  if (building.height > 24) {
    const back = new THREE.Mesh(new THREE.PlaneGeometry(Math.max(3.2, building.width * 0.66), facadeHeight * 0.88), material);
    back.position.set(0, y, -building.depth / 2 - 0.055);
    back.rotation.y = Math.PI;
    group.add(back);
  }
  return group;
}

function facadeTexture(key) {
  const normalizedKey = String(key || "default");
  if (facadeTextureCache.has(normalizedKey)) return facadeTextureCache.get(normalizedKey);
  const canvas = document.createElement("canvas");
  canvas.width = 96;
  canvas.height = 192;
  const ctx = canvas.getContext("2d");
  const theme = facadeTextureTheme(normalizedKey);
  ctx.fillStyle = theme.base;
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = theme.shadow;
  ctx.fillRect(0, 0, canvas.width, 192);
  ctx.fillStyle = theme.window;
  const rows = theme.rows;
  const cols = theme.cols;
  const cellW = canvas.width / cols;
  const cellH = canvas.height / rows;
  for (let row = 1; row < rows; row += 1) {
    for (let col = 0; col < cols; col += 1) {
      if ((row + col) % theme.skip === 0) continue;
      const x = col * cellW + cellW * 0.23;
      const y = row * cellH + cellH * 0.24;
      ctx.fillRect(x, y, cellW * 0.42, Math.max(2, cellH * 0.16));
    }
  }
  ctx.strokeStyle = theme.grid;
  ctx.lineWidth = 1;
  for (let row = 1; row < rows; row += 2) {
    const y = row * cellH;
    ctx.beginPath();
    ctx.moveTo(8, y);
    ctx.lineTo(canvas.width - 8, y);
    ctx.stroke();
  }
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  facadeTextureCache.set(normalizedKey, texture);
  return texture;
}

function facadeTextureTheme(key) {
  if (key.includes("highrise") || key.includes("mixed")) {
    return {
      base: "rgba(236, 229, 216, 0.26)",
      shadow: "rgba(54, 70, 64, 0.10)",
      window: "rgba(36, 112, 143, 0.32)",
      grid: "rgba(74, 91, 83, 0.10)",
      rows: 15,
      cols: 6,
      skip: 7,
    };
  }
  if (key.includes("industrial") || key.includes("warehouse")) {
    return {
      base: "rgba(224, 218, 206, 0.24)",
      shadow: "rgba(54, 70, 64, 0.12)",
      window: "rgba(184, 116, 27, 0.28)",
      grid: "rgba(74, 91, 83, 0.09)",
      rows: 7,
      cols: 5,
      skip: 5,
    };
  }
  if (key.includes("civic") || key.includes("hospital") || key.includes("school")) {
    return {
      base: "rgba(238, 232, 220, 0.24)",
      shadow: "rgba(54, 70, 64, 0.10)",
      window: "rgba(255, 253, 248, 0.44)",
      grid: "rgba(36, 112, 143, 0.10)",
      rows: 9,
      cols: 5,
      skip: 6,
    };
  }
  return {
    base: "rgba(236, 229, 216, 0.22)",
    shadow: "rgba(54, 70, 64, 0.08)",
    window: "rgba(255, 253, 248, 0.34)",
    grid: "rgba(74, 91, 83, 0.08)",
    rows: 6,
    cols: 4,
    skip: 5,
  };
}

function createRoadStrip(road) {
  const points = road.points?.length >= 2 ? road.points : [road.from || [0, 0], road.to || [0, 0]];
  const group = new THREE.Group();
  if (points.length > 2) {
    const shoulder = createRoadRibbon(points, Math.max(2, (road.width_m || 5) + 2.2), roadShoulderColor(road.class), 0.38, 0.105);
    if (shoulder) group.add(shoulder);
    const ribbon = createRoadRibbon(points, Math.max(2, road.width_m || 5), roadColor(road.class), road.class === "arterial" ? 0.86 : 0.76, 0.135);
    if (ribbon) group.add(ribbon);
    const centerLine = createRoadPolylineLine(points, centerLineColor(road.class), road.class === "footway" || road.class === "pedestrian" ? 0.0 : 0.42, 0.23);
    if (centerLine) group.add(centerLine);
    return group;
  }
  const from = road.from || [0, 0];
  const to = road.to || [0, 0];
  return createRoadSegmentGroup(road, from, to);
}

function createRoadSegmentGroup(road, from, to) {
  const dx = to[0] - from[0];
  const dz = -(to[1] - from[1]);
  const length = Math.hypot(dx, dz);
  const group = new THREE.Group();
  const roadWidth = Math.max(2, road.width_m || 5);
  const mesh = new THREE.Mesh(
    new THREE.BoxGeometry(Math.max(1, length), 0.08, roadWidth),
    new THREE.MeshBasicMaterial({ color: roadColor(road.class), transparent: true, opacity: road.class === "ring" ? 0.88 : 0.76 })
  );
  mesh.position.y = 0.12;
  group.add(mesh);
  if (["arterial", "collector", "ring", "motorway", "trunk", "secondary", "tertiary"].includes(road.class)) {
    const centerLine = new THREE.Mesh(
      new THREE.BoxGeometry(Math.max(1, length * 0.92), 0.035, 0.32),
      new THREE.MeshBasicMaterial({ color: 0xd6dde3, transparent: true, opacity: 0.46 })
    );
    centerLine.position.y = 0.2;
    group.add(centerLine);
  }
  if (["arterial", "ring", "motorway", "trunk", "secondary"].includes(road.class)) {
    for (const side of [-1, 1]) {
      const curb = new THREE.Mesh(
        new THREE.BoxGeometry(Math.max(1, length), 0.08, 0.42),
        new THREE.MeshBasicMaterial({ color: 0x6f7d89, transparent: true, opacity: 0.45 })
      );
      curb.position.set(0, 0.22, side * roadWidth * 0.48);
      group.add(curb);
    }
  }
  group.position.set((from[0] + to[0]) / 2, 0, -(from[1] + to[1]) / 2);
  group.rotation.y = Math.atan2(dz, dx);
  return group;
}

function createRoadRibbon(points, width, color, opacity, y) {
  if (!points || points.length < 2) return null;
  const half = width / 2;
  const left = [];
  const right = [];
  for (let index = 0; index < points.length; index += 1) {
    const prev = points[Math.max(0, index - 1)];
    const current = points[index];
    const next = points[Math.min(points.length - 1, index + 1)];
    const dx = next[0] - prev[0];
    const dy = next[1] - prev[1];
    const len = Math.hypot(dx, dy) || 1;
    const nx = -dy / len;
    const ny = dx / len;
    left.push([current[0] + nx * half, current[1] + ny * half]);
    right.unshift([current[0] - nx * half, current[1] - ny * half]);
  }
  const shape = new THREE.Shape([...left, ...right].map((point) => new THREE.Vector2(point[0], point[1])));
  const mesh = new THREE.Mesh(
    new THREE.ShapeGeometry(shape),
    new THREE.MeshBasicMaterial({ color, transparent: true, opacity, side: THREE.DoubleSide })
  );
  mesh.rotation.x = -Math.PI / 2;
  mesh.position.y = y;
  return mesh;
}

function createRoadPolylineLine(points, color, opacity, y) {
  if (!opacity || points.length < 2) return null;
  const line = new THREE.Line(
    new THREE.BufferGeometry().setFromPoints(points.map((point) => new THREE.Vector3(point[0], y, -point[1]))),
    new THREE.LineBasicMaterial({ color, transparent: true, opacity })
  );
  return line;
}

function createTerrainPatch(zone) {
  if (zone.points?.length >= 3) {
    const shape = new THREE.Shape(zone.points.map((point) => new THREE.Vector2(point[0], point[1])));
    const mesh = new THREE.Mesh(
      new THREE.ShapeGeometry(shape),
      new THREE.MeshBasicMaterial({
        color: terrainHexColor(zone.type),
        transparent: true,
        opacity: zone.type === "water" ? 0.58 : 0.28,
        side: THREE.DoubleSide,
      })
    );
    mesh.rotation.x = -Math.PI / 2;
    mesh.position.y = 0.11;
    return mesh;
  }
  if (!zone.center || !zone.radius) return null;
  const opacity = zone.type === "water" ? 0.56 : 0.28;
  const mesh = new THREE.Mesh(
    new THREE.CircleGeometry(zone.radius, 64),
    new THREE.MeshBasicMaterial({ color: terrainHexColor(zone.type), transparent: true, opacity, side: THREE.DoubleSide })
  );
  mesh.rotation.x = -Math.PI / 2;
  mesh.position.set(zone.center[0], 0.09, -zone.center[1]);
  return mesh;
}

function createTreeCluster(cluster) {
  const explicitTrees = Array.isArray(cluster.trees) && cluster.trees.length ? cluster.trees : null;
  if (!explicitTrees && (!cluster.center || !cluster.radius || !cluster.count)) return null;
  const group = new THREE.Group();
  const trunkMaterial = new THREE.MeshBasicMaterial({ color: 0x5d4630, transparent: true, opacity: 0.86 });
  const crownMaterial = new THREE.MeshBasicMaterial({ color: 0x2f6b45, transparent: true, opacity: 0.82 });
  const generatedTrees = [];
  if (!explicitTrees) {
    const count = Math.min(70, Math.max(4, Number(cluster.count || 0)));
    for (let index = 0; index < count; index += 1) {
      const angle = (index * 2.3999632297) % (Math.PI * 2);
      const ring = Math.sqrt((index + 0.5) / count) * cluster.radius;
      generatedTrees.push({
        x: cluster.center[0] + Math.cos(angle) * ring,
        y: cluster.center[1] + Math.sin(angle) * ring,
        height: 3.2 + (index % 5) * 0.42,
        crown_radius: 1.7 + (index % 3) * 0.28,
      });
    }
  }
  const trees = explicitTrees || generatedTrees;
  for (let index = 0; index < trees.length; index += 1) {
    const item = trees[index];
    const x = Number(item.x || 0);
    const y = Number(item.y || 0);
    const height = Number(item.height || (3.2 + (index % 5) * 0.42));
    const crownRadius = Number(item.crown_radius || (1.7 + (index % 3) * 0.28));
    const tree = new THREE.Group();
    const base = new THREE.Mesh(
      new THREE.CylinderGeometry(Math.max(0.9, crownRadius * 0.62), Math.max(0.9, crownRadius * 0.62), 0.08, 14),
      new THREE.MeshBasicMaterial({ color: 0x1f3f2b, transparent: true, opacity: 0.42 })
    );
    base.position.y = 0.04;
    const trunk = new THREE.Mesh(new THREE.CylinderGeometry(0.28, 0.36, height, 7), trunkMaterial);
    trunk.position.y = 0.08 + height / 2;
    const crown = new THREE.Mesh(new THREE.ConeGeometry(crownRadius, 4.4 + (index % 4) * 0.34, 9), crownMaterial);
    crown.position.y = height + 1.88;
    tree.add(base, trunk, crown);
    tree.position.set(x, 0.12, -y);
    group.add(tree);
  }
  return group;
}

function terrainHexColor(type) {
  return {
    forest: 0x91b58e,
    wood: 0x91b58e,
    water: 0x91c2c7,
    hill: 0xc8b17a,
    grass: 0xa8c89b,
    meadow: 0xb9d2a6,
    farmland: 0xc8c38a,
    park: 0x8fbd91,
    residential: 0xded8c6,
    commercial: 0xd5c6b2,
    industrial: 0xc7c3b8,
    military: 0xc49c91,
  }[type] || 0xd4ccb9;
}

function createLandmarkMarker(landmark) {
  const group = new THREE.Group();
  const color = landmarkColor(landmark.type);
  if (landmark.anchor?.mode === "roof") {
    const disk = new THREE.Mesh(
      new THREE.CylinderGeometry(2.2, 2.2, 0.35, 24),
      new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.86 })
    );
    const head = new THREE.Mesh(
      new THREE.OctahedronGeometry(1.4),
      new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.96 })
    );
    head.position.y = 2.3;
    group.add(disk, head);
    return group;
  }
  const base = new THREE.Mesh(
    new THREE.CylinderGeometry(3.6, 3.6, 0.45, 24),
    new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.78 })
  );
  base.position.y = 0.25;
  const mast = new THREE.Mesh(
    new THREE.CylinderGeometry(0.22, 0.22, 9, 10),
    new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.82 })
  );
  mast.position.y = 4.5;
  const head = new THREE.Mesh(
    new THREE.OctahedronGeometry(1.8),
    new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.94 })
  );
  head.position.y = 9.6;
  group.add(base, mast, head);
  return group;
}

function landmarkWorldPosition(landmark) {
  return {
    x: Number(landmark.anchor?.x ?? landmark.x ?? 0),
    y: Number(landmark.anchor?.y ?? landmark.y ?? 0),
    z: Number(landmark.anchor?.z ?? 0),
  };
}

function createRoofMarker(building) {
  if (building.roof === "gable") {
    const roof = new THREE.Mesh(
      new THREE.ConeGeometry(Math.max(building.width, building.depth) * 0.54, 3.4, 4),
      new THREE.MeshBasicMaterial({ color: 0xb07d52, transparent: true, opacity: 0.92 })
    );
    roof.rotation.y = Math.PI / 4;
    roof.scale.z = Math.max(0.62, building.depth / Math.max(building.width, 1));
    return roof;
  }
  if (building.roof === "helipad") {
    const ring = new THREE.Mesh(
      new THREE.TorusGeometry(Math.max(2.2, Math.min(building.width, building.depth) * 0.24), 0.14, 8, 32),
      new THREE.MeshBasicMaterial({ color: 0xb8741b, transparent: true, opacity: 0.9 })
    );
    ring.rotation.x = Math.PI / 2;
    return ring;
  }
  if (building.roof === "antenna") {
    return new THREE.Mesh(
      new THREE.CylinderGeometry(0.35, 0.35, 5, 10),
      new THREE.MeshBasicMaterial({ color: 0x69539b, transparent: true, opacity: 0.86 })
    );
  }
  if (building.roof === "solar") {
    const panel = new THREE.Mesh(
      new THREE.BoxGeometry(Math.max(3, building.width * 0.55), 0.12, Math.max(2, building.depth * 0.32)),
      new THREE.MeshBasicMaterial({ color: 0x24708f, transparent: true, opacity: 0.86 })
    );
    panel.rotation.y = 0.22;
    return panel;
  }
  return null;
}

function buildingColor(district, category) {
  if (category === "detached_house") return 0xc8b99d;
  if (category === "garden_house") return 0xc4b28f;
  if (category === "row_house") return 0xbfab8a;
  if (category === "mixed_highrise") return 0xb9c2c0;
  if (category === "apartment") return 0xc2c6bd;
  if (category === "medical") return 0xd3a7a0;
  if (category === "education") return 0xd4c286;
  if (category === "university") return 0xaebbd0;
  if (category === "commercial") return 0xc4b5a5;
  if (category === "civic") return 0xa7bdc1;
  if (category === "osm_building") return 0xbeb8ad;
  if (category === "industrial") return 0xb7b5ae;
  if (category === "warehouse") return 0xc0a36f;
  return {
    cbd: 0xaeb8bb,
    apartment_north: 0xb7c0b7,
    apartment_east: 0xb9c2bc,
    residential_west: 0xc8b99d,
    residential_south: 0xc3b08e,
    garden_residential: 0xc2ad88,
    civic_campus: 0x94b6bd,
    hospital_quarter: 0xd0a19c,
    school_quarter: 0xd4c286,
    industrial_east: 0xb6b4ac,
    logistics_south: 0xc1a46e,
  }[district] || 0xbdb7aa;
}

function roadColor(roadClass) {
  return {
    motorway: 0x8d9692,
    motorway_link: 0x949c98,
    trunk: 0x8b9694,
    trunk_link: 0x929b97,
    secondary: 0x929c98,
    secondary_link: 0x9ba49f,
    tertiary: 0x9ca59e,
    tertiary_link: 0xa4aca5,
    unclassified: 0xa7ada7,
    residential: 0xaab0a8,
    living_street: 0xa9b1a8,
    service: 0xb4b5ad,
    pedestrian: 0xb7b69c,
    footway: 0xb8b99f,
    path: 0xb8b99f,
    track: 0xb0a985,
    cycleway: 0x92aaa1,
    arterial: 0x8a9693,
    collector: 0x98a39e,
    avenue: 0xa2aaa3,
    ring: 0x858f8b,
    local_street: 0xb0b3aa,
    residential_spine: 0xa2ada8,
  }[roadClass] || 0xa8aea7;
}

function roadShoulderColor(roadClass) {
  return {
    arterial: 0xd0c9b9,
    secondary: 0xd5cebf,
    collector: 0xd8d1c2,
    residential: 0xded7c8,
    service: 0xe1dacb,
    pedestrian: 0xd9d5ba,
    footway: 0xd9d5ba,
  }[roadClass] || 0xded7c8;
}

function centerLineColor(roadClass) {
  return roadClass === "arterial" || roadClass === "secondary" || roadClass === "collector" ? 0xfff8e8 : 0xece2cf;
}

function landmarkColor(type) {
  return {
    operations: 0x24708f,
    hospital: 0xba4b42,
    pharmacy: 0xc96e56,
    school: 0xb8741b,
    university: 0x5b729b,
    civic: 0x5b7d89,
    cafe: 0x9b6f2e,
    shop: 0x63736d,
    square: 0x69539b,
    market: 0xb8741b,
    park: 0x2f7d55,
    industrial: 0x7e8983,
    logistics: 0x9b6f2e,
    transit: 0x69539b,
    residential: 0x2f7d55,
  }[type] || 0x25302b;
}

function landmarkColorCss(type, alpha = 1) {
  const hex = landmarkColor(type);
  const r = (hex >> 16) & 255;
  const g = (hex >> 8) & 255;
  const b = hex & 255;
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

function addCircleLine(radius, y, color) {
  const curve = new THREE.EllipseCurve(0, 0, radius, radius, 0, Math.PI * 2);
  const points = curve.getPoints(160).map((point) => new THREE.Vector3(point.x, y, point.y));
  const line = new THREE.Line(
    new THREE.BufferGeometry().setFromPoints(points),
    new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.75 })
  );
  sceneState.scene.add(line);
  sceneState.noFlyMeshes.push(line);
}

function bindSceneDrag() {
  els.scene3d.addEventListener("pointerdown", (event) => {
    state.drag.active = true;
    state.drag.x = event.clientX;
    state.drag.y = event.clientY;
    els.scene3d.setPointerCapture(event.pointerId);
  });
  els.scene3d.addEventListener("pointermove", (event) => {
    if (!state.drag.active) return;
    const dx = event.clientX - state.drag.x;
    const dy = event.clientY - state.drag.y;
    state.drag.x = event.clientX;
    state.drag.y = event.clientY;
    state.drag.theta -= dx * 0.006;
    state.drag.height = Math.max(58, Math.min(240, state.drag.height + dy * 0.28));
    updateCamera();
  });
  window.addEventListener("pointerup", () => {
    state.drag.active = false;
  });
}

function updateCamera() {
  if (!sceneState.camera) return;
  const radius = 245;
  sceneState.camera.position.set(
    Math.cos(state.drag.theta) * radius,
    state.drag.height,
    Math.sin(state.drag.theta) * radius
  );
  sceneState.camera.lookAt(0, 16, 0);
}

function resize3d() {
  const { renderer, camera } = sceneState;
  if (!renderer || !camera) return;
  const rect = els.scene3d.getBoundingClientRect();
  const width = Math.max(1, Math.floor(rect.width));
  const height = Math.max(1, Math.floor(rect.height));
  const canvas = renderer.domElement;
  if (canvas.width !== Math.floor(width * renderer.getPixelRatio()) || canvas.height !== Math.floor(height * renderer.getPixelRatio())) {
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
  }
}

function setTelemetryInstant(data) {
  state.telemetry = data;
  state.renderedTelemetry = { ...data };
  state.trail = [simVector(data)];
  updateTelemetryText(data);
  updateSceneObjects();
  drawMap2d();
}

function swarmMembers() {
  return state.swarm?.members || [];
}

function memberSortValue(memberOrId) {
  const id = typeof memberOrId === "string" ? memberOrId : memberOrId?.id;
  const match = String(id || "").match(/(\d+)$/);
  return match ? Number(match[1]) : Number.MAX_SAFE_INTEGER;
}

function sortedSwarmMembers(members = swarmMembers()) {
  return [...members].sort((left, right) => {
    const numberDelta = memberSortValue(left) - memberSortValue(right);
    if (numberDelta !== 0) return numberDelta;
    return String(left.id || "").localeCompare(String(right.id || ""), "tr");
  });
}

function normalizeSwarmSelection(members = swarmMembers()) {
  const memberIds = new Set(members.map((member) => member.id));
  [...state.selectedSwarmMembers].forEach((id) => {
    if (!memberIds.has(id)) state.selectedSwarmMembers.delete(id);
  });
  if (state.activeTelemetryMemberId && !memberIds.has(state.activeTelemetryMemberId)) {
    state.activeTelemetryMemberId = null;
  }
  if (!state.selectedSwarmMembers.size) {
    state.selectionLeaderId = null;
    return;
  }
  const selected = selectedMemberIds();
  if (selected.length === 1) {
    state.selectionLeaderId = selected[0];
    return;
  }
  if (!state.selectionLeaderId || !state.selectedSwarmMembers.has(state.selectionLeaderId)) {
    state.selectionLeaderId = members.find((member) => state.selectedSwarmMembers.has(member.id))?.id || selectedMemberIds()[0] || null;
  }
}

function normalizeActiveTelemetryMember(members = swarmMembers(), leaderId = state.swarm?.leader_id) {
  if (!members.length) {
    state.activeTelemetryMemberId = null;
    return null;
  }
  const memberIds = new Set(members.map((member) => member.id));
  if (state.activeTelemetryMemberId && memberIds.has(state.activeTelemetryMemberId)) {
    return members.find((member) => member.id === state.activeTelemetryMemberId);
  }
  const preferredId = state.selectionLeaderId && memberIds.has(state.selectionLeaderId)
    ? state.selectionLeaderId
    : selectedMemberIds().find((id) => memberIds.has(id)) || (leaderId && memberIds.has(leaderId) ? leaderId : null);
  state.activeTelemetryMemberId = preferredId || sortedSwarmMembers(members)[0]?.id || null;
  return members.find((member) => member.id === state.activeTelemetryMemberId) || null;
}

function setActiveTelemetryMember(memberId) {
  if (!memberId) return;
  if (!swarmMembers().some((member) => member.id === memberId)) return;
  state.activeTelemetryMemberId = memberId;
}

function setSelectionLeader(memberId) {
  if (!memberId || !state.selectedSwarmMembers.has(memberId)) return;
  setActiveTelemetryMember(memberId);
  state.selectionLeaderId = memberId;
  persistSwarmSelectionContext();
  clearPreviewForContextChange();
  renderSwarm(state.swarm);
  updateSwarmScene();
  drawMap2d();
  renderOpsPanels();
}

function animateTelemetry(next) {
  if (state.reduceMotion) {
    setTelemetryInstant(next);
    return;
  }
  const start = state.renderedTelemetry || state.telemetry || next;
  const end = next;
  state.telemetry = next;
  const startedAt = performance.now();
  state.animation = { start, end, startedAt, duration: 900 };
  if (!samePosition(start, end)) {
    state.trail.push(simVector(end));
    state.trail = state.trail.slice(-12);
  }
  updateTelemetryText(next);
}

function animateSwarm(next) {
  if (!next) return;
  state.previewSwarm = null;
  sceneState.previewSwarmSignature = "";
  updatePreviewSwarmScene();
  const start = cloneSwarmState(state.swarm || next);
  const end = cloneSwarmState(next);
  renderSwarm(end);
  if (state.reduceMotion || !start?.members?.length) {
    state.swarm = end;
    sceneState.swarmSignature = "";
    updateSwarmScene();
    drawMap2d();
    return;
  }
  state.swarmAnimation = {
    start,
    end,
    startedAt: performance.now(),
    duration: swarmAnimationDuration(start, end),
  };
  state.swarm = start;
  sceneState.swarmSignature = "";
  updateSwarmScene();
  drawMap2d();
}

function swarmAnimationDuration(start, end) {
  const startMembers = new Map((start?.members || []).map((member) => [member.id, member]));
  let longestMs = 850;
  (end?.members || []).forEach((member) => {
    const previous = startMembers.get(member.id);
    if (!previous) return;
    const distance = Math.hypot(
      Number(member.x || 0) - Number(previous.x || 0),
      Number(member.y || 0) - Number(previous.y || 0),
      Number(member.altitude || 0) - Number(previous.altitude || 0),
    );
    if (distance < 0.05) return;
    const speed = Math.max(
      0.3,
      Math.hypot(Number(member.vx || 0), Number(member.vy || 0), Number(member.vz || 0)) || Number(member.max_speed_mps || 4),
    );
    longestMs = Math.max(longestMs, (distance / speed) * 230);
  });
  return Math.max(650, Math.min(8500, longestMs));
}

function focusActorScope(result) {
  const ids = Array.isArray(result?.actor_scope?.affected_member_ids)
    ? result.actor_scope.affected_member_ids.filter(Boolean)
    : [];
  if (!ids.length) return;
  const available = new Set((result.swarm_state?.members || state.swarm?.members || []).map((member) => member.id));
  const selected = ids.filter((id) => available.has(id));
  if (!selected.length) return;
  state.selectedSwarmMembers = new Set(selected);
  const leaderId = result.actor_scope?.leader_id;
  state.selectionLeaderId = leaderId && state.selectedSwarmMembers.has(leaderId) ? leaderId : selected[0];
  state.activeTelemetryMemberId = state.selectionLeaderId || selected[0];
  persistSwarmSelectionContext();
}

function samePosition(a, b) {
  return a.x === b.x && a.y === b.y && a.altitude === b.altitude;
}

function updateTelemetryText(data) {
  const activeMember = normalizeActiveTelemetryMember(swarmMembers(), state.swarm?.leader_id);
  els.position.textContent = activeMember ? memberPositionLabel(activeMember) : format3dPosition(data);
  els.target.textContent = activeMember ? memberTargetLabel(activeMember) : formatTelemetryTarget(data);
  renderPrimaryMemberTelemetry(data);
}

function renderPrimaryMemberTelemetry(fallbackTelemetry = state.telemetry) {
  if (!els.memberIdMetric) return;
  const member = normalizeActiveTelemetryMember(swarmMembers(), state.swarm?.leader_id);
  if (!member) {
    const fallback = fallbackTelemetry || {};
    if (els.primaryTelemetryTitle) els.primaryTelemetryTitle.textContent = "Seçili İHA Telemetrisi";
    els.memberIdMetric.textContent = "İHA";
    els.memberRoleMetric.textContent = flightModeLabel(fallback.mode || "LANDED");
    els.memberPositionMetric.textContent = format3dPosition(fallback);
    els.memberBatteryMetric.textContent = "%" + Number(fallback.battery || 0).toFixed(1);
    els.memberNetworkMetric.textContent = "-";
    els.memberMotionMetric.textContent = "-";
    els.memberTargetMetric.textContent = formatTelemetryTarget(fallback);
    els.memberPayloadMetric.textContent = "-";
    updatePrimaryBatteryState(Number(fallback.battery || 0));
    return;
  }
  const payload = member.payload || {};
  const role = member.is_leader ? "Ana lider" : memberRoleLabel(member.role);
  const status = followingStatusLabel(member.following_status);
  const payloadText = payloadIsActive(payload)
    ? `${payloadTaskLabel(payload.active_task)} · ${payloadModeLabel(payload.camera?.mode || payload.coverage?.mode)}`
    : `${capabilityListLabel(payload.capabilities || [])} hazır`;
  if (els.primaryTelemetryTitle) els.primaryTelemetryTitle.textContent = `${member.id} Telemetrisi`;
  if (els.position) els.position.textContent = memberPositionLabel(member);
  if (els.target) els.target.textContent = memberTargetLabel(member);
  els.memberIdMetric.textContent = member.id || "-";
  els.memberRoleMetric.textContent = `${role} · ${status}`;
  els.memberPositionMetric.textContent = memberPositionLabel(member);
  els.memberBatteryMetric.textContent = "%" + Number(member.battery || 0).toFixed(1);
  els.memberNetworkMetric.textContent = Number(member.communication_quality || 0).toFixed(2);
  els.memberMotionMetric.textContent = `${memberSpeedLabel(member)} · yatış ${Number(member.bank_angle_deg || 0).toFixed(0)}°`;
  els.memberTargetMetric.textContent = memberTargetLabel(member);
  els.memberPayloadMetric.textContent = payloadText;
  updatePrimaryBatteryState(Number(member.battery || 0));
}

function updatePrimaryBatteryState(battery) {
  const batteryMetric = els.memberBatteryMetric?.closest(".batteryMetric");
  if (!batteryMetric) return;
  batteryMetric.classList.toggle("warn", battery < 30 && battery >= 15);
  batteryMetric.classList.toggle("danger", battery < 15);
}

function renderSwarm(stateData) {
  if (!stateData) return;
  const members = stateData.members || [];
  normalizeSwarmSelection(members);
  normalizeSwarmGroups(members);
  normalizeActiveTelemetryMember(members, stateData.leader_id);
  renderPrimaryMemberTelemetry(state.telemetry);
  // The swarm is configurable. Never hide members just because the first
  // demo profile had ten vehicles; the telemetry panel must reflect the API.
  const ordered = sortedSwarmMembers(members);
  const splitAt = Math.ceil(ordered.length / 2);
  const leftMembers = ordered.slice(0, splitAt);
  const rightMembers = ordered.slice(splitAt);
  els.swarmMembers.innerHTML = `
    ${renderTelemetryColumn("Sol filo", leftMembers, stateData)}
    ${renderTelemetryColumn("Sağ filo", rightMembers, stateData)}
  `;
  bindSwarmMemberButtons();
  renderSwarmGroups();
  updateSwarmSelectionTools();
}

function renderTelemetryColumn(title, members, stateData) {
  return `
    <div class="telemetryColumn">
      <div class="telemetryColumnTitle">${escapeHtml(title)}</div>
      ${members.length ? members.map((member) => renderTelemetryMemberCard(member, stateData)).join("") : `<div class="telemetryEmpty">İHA yok</div>`}
    </div>
  `;
}

function renderTelemetryMemberCard(member, stateData) {
  const payload = member.payload || {};
  const activePayload = payloadIsActive(payload);
  const selected = state.selectedSwarmMembers.has(member.id);
  const activeTelemetry = state.activeTelemetryMemberId === member.id;
  const groupLeader = selected && state.selectionLeaderId === member.id;
  const role = member.is_leader ? "Ana lider" : memberRoleLabel(member.role);
  const status = followingStatusLabel(member.following_status);
  const energyLocked = Number(member.battery || 0) <= 0
    || ["battery_return_home", "energy_safe_hold"].includes(member.following_status)
    || ["returning_home", "safe_hold"].includes(member.role);
  const payloadText = activePayload ? payloadTaskLabel(payload.active_task) : "Hazır";
  const targetText = memberTargetLabel(member);
  return `
    <div class="telemetryMemberCard ${member.is_leader ? "leader" : ""} ${groupLeader ? "groupLeader" : ""} ${selected ? "selected" : ""} ${activeTelemetry ? "active" : ""} ${activePayload ? "payloadActive" : ""} ${energyLocked ? "energyLocked" : ""}"
      data-member-card="${escapeHtml(member.id)}"
      data-member-id="${escapeHtml(member.id)}"
      role="button"
      tabindex="0"
      aria-pressed="${selected ? "true" : "false"}">
      <div class="telemetryCardHeader">
        <strong>${escapeHtml(member.id)}</strong>
        <span>${escapeHtml(role)}</span>
      </div>
      <div class="telemetryCardSub">${escapeHtml(status)}</div>
      <div class="telemetryCardMetrics">
        <span><b>XYZ</b>${escapeHtml(memberPositionLabel(member))}</span>
        <span><b>Hedef</b>${escapeHtml(targetText)}</span>
        <span><b>Batarya</b>%${Number(member.battery || 0).toFixed(0)}</span>
        <span><b>Ağ</b>${Number(member.communication_quality || 0).toFixed(2)}</span>
        <span><b>Hız</b>${escapeHtml(memberSpeedLabel(member))}</span>
        <span><b>Yatış</b>${Number(member.bank_angle_deg || 0).toFixed(0)}°</span>
        <span><b>Yük</b>${escapeHtml(payloadText)}</span>
      </div>
      <div class="telemetryCardActions">
        <button type="button" data-member-select="${escapeHtml(member.id)}">${selected ? "Seçili" : "Seç"}</button>
        <button type="button" data-member-group-leader="${escapeHtml(member.id)}" ${selected ? "" : "disabled"} title="Grup lideri yap">${groupLeader ? "G lider" : "G lider"}</button>
        <button type="button" data-member-leader="${escapeHtml(member.id)}" title="Ana lider yap">${member.is_leader ? "Ana" : "Ana yap"}</button>
      </div>
    </div>
  `;
}

function memberPositionLabel(member) {
  return `${Number(member.x || 0).toFixed(1)}, ${Number(member.y || 0).toFixed(1)}, ${Number(member.altitude || 0).toFixed(1)} m`;
}

function memberTargetLabel(member) {
  const hasTarget = member.target_x !== null && member.target_x !== undefined && member.target_y !== null && member.target_y !== undefined;
  return hasTarget
    ? `${Number(member.target_x || 0).toFixed(1)}, ${Number(member.target_y || 0).toFixed(1)}`
    : "Yok";
}

function memberSpeedLabel(member) {
  const speed = Math.hypot(Number(member.vx || 0), Number(member.vy || 0), Number(member.vz || 0));
  return `${speed.toFixed(1)} m/sn`;
}

function bindSwarmMemberButtons() {
  // Click actions are delegated once from `els.swarmMembers` below. Binding the
  // same click handlers on every rendered card toggled a selection twice.
  els.swarmMembers.querySelectorAll("[data-member-card]").forEach((card) => {
    card.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      toggleSwarmMemberSelection(card.dataset.memberCard);
    });
  });
}

function selectedMemberIds() {
  const order = new Map(swarmMembers().map((member, index) => [member.id, index]));
  return [...state.selectedSwarmMembers].sort((left, right) => {
    const leftIndex = order.has(left) ? order.get(left) : Number.MAX_SAFE_INTEGER;
    const rightIndex = order.has(right) ? order.get(right) : Number.MAX_SAFE_INTEGER;
    if (leftIndex !== rightIndex) return leftIndex - rightIndex;
    return left.localeCompare(right);
  });
}

function selectedMemberIdsForTask() {
  const selected = selectedMemberIds();
  if (!state.selectionLeaderId || !selected.includes(state.selectionLeaderId)) return selected;
  return [state.selectionLeaderId, ...selected.filter((id) => id !== state.selectionLeaderId)];
}

function persistSwarmSelectionContext() {
  try {
    localStorage.setItem(SELECTION_STORAGE_KEY, JSON.stringify({
      selected_member_ids: selectedMemberIds(),
      selection_leader_id: state.selectionLeaderId,
      active_member_id: state.activeTelemetryMemberId,
      active_group_id: state.activeSwarmGroupId,
      active_group_name: activeSwarmGroup()?.name || null,
      updated_at: new Date().toISOString(),
    }));
  } catch (_error) {
    // localStorage kapalıysa inspect sayfası sadece tüm filoyu gösterir.
  }
}

function restoreSwarmSelectionContext() {
  if (state.selectionContextRestored) return;
  state.selectionContextRestored = true;
  try {
    const parsed = JSON.parse(localStorage.getItem(SELECTION_STORAGE_KEY) || "{}");
    const selected = Array.isArray(parsed.selected_member_ids)
      ? parsed.selected_member_ids.map((id) => String(id))
      : [];
    state.selectedSwarmMembers = new Set(selected);
    state.selectionLeaderId = parsed.selection_leader_id ? String(parsed.selection_leader_id) : null;
    state.activeTelemetryMemberId = parsed.active_member_id ? String(parsed.active_member_id) : null;
    state.activeSwarmGroupId = parsed.active_group_id ? String(parsed.active_group_id) : null;
  } catch (_error) {
    state.selectedSwarmMembers = new Set();
    state.selectionLeaderId = null;
    state.activeTelemetryMemberId = null;
    state.activeSwarmGroupId = null;
  }
}

function loadSwarmGroups() {
  try {
    const parsed = JSON.parse(localStorage.getItem(GROUPS_STORAGE_KEY) || "[]");
    state.swarmGroups = Array.isArray(parsed)
      ? parsed
        .map((item) => ({
          id: String(item.id || "").trim(),
          name: sanitizeGroupName(item.name || "Görev Grubu"),
          member_ids: Array.isArray(item.member_ids) ? item.member_ids.map((id) => String(id)) : [],
          leader_id: item.leader_id ? String(item.leader_id) : null,
          child_group_ids: Array.isArray(item.child_group_ids) ? item.child_group_ids.map((id) => String(id)) : [],
          parent_group_id: item.parent_group_id ? String(item.parent_group_id) : null,
          coordinator_id: item.coordinator_id ? String(item.coordinator_id) : null,
          created_at: item.created_at || new Date().toISOString(),
          updated_at: item.updated_at || item.created_at || new Date().toISOString(),
          context_hash: item.context_hash || null,
        }))
        .filter((item) => item.id && item.member_ids.length)
      : [];
  } catch (_error) {
    state.swarmGroups = [];
  }
}

function persistSwarmGroups() {
  try {
    localStorage.setItem(GROUPS_STORAGE_KEY, JSON.stringify(state.swarmGroups));
  } catch (_error) {
    // Grup kaydı tarayıcı depolaması kapalıysa sadece oturum içinde yaşar.
  }
}

function normalizeSwarmGroups(members = swarmMembers()) {
  const memberIds = new Set(members.map((member) => member.id));
  state.swarmGroups = state.swarmGroups
    .map((group) => {
      const selected = group.member_ids.filter((id) => memberIds.has(id));
      return {
        ...group,
        member_ids: selected,
        leader_id: selected.includes(group.leader_id) ? group.leader_id : selected[0] || null,
        coordinator_id: selected.includes(group.coordinator_id) ? group.coordinator_id : (selected.includes(group.leader_id) ? group.leader_id : selected[0] || null),
        child_group_ids: Array.isArray(group.child_group_ids) ? group.child_group_ids : [],
        parent_group_id: group.parent_group_id || null,
      };
    })
    .filter((group) => group.member_ids.length);
  if (state.activeSwarmGroupId && !state.swarmGroups.some((group) => group.id === state.activeSwarmGroupId)) {
    state.activeSwarmGroupId = null;
  }
}

function sanitizeGroupName(value) {
  return String(value || "")
    .replace(/\s+/g, " ")
    .replace(/[<>]/g, "")
    .trim()
    .slice(0, 32);
}

function defaultGroupName() {
  return `Görev Grubu ${state.swarmGroups.length + 1}`;
}

function activeSwarmGroup() {
  return state.swarmGroups.find((group) => group.id === state.activeSwarmGroupId) || null;
}

function setManualSelectionContext() {
  state.activeSwarmGroupId = null;
}

async function createOrUpdateSwarmGroup() {
  normalizeSwarmSelection();
  const selected = selectedMemberIds();
  if (selected.length < 2) {
    renderPlainDecision("Grup oluşturmak için en az iki İHA seçmelisin.", "rejected", {
      title: "Grup oluşturulamadı",
      chips: ["En az 2 İHA", "Filo yönetimi"],
    });
    return;
  }
  const inputName = sanitizeGroupName(els.swarmGroupName?.value);
  const name = inputName || defaultGroupName();
  const normalizedName = name.toLocaleLowerCase("tr-TR");
  const explicitLeaderId = state.selectionLeaderId && selected.includes(state.selectionLeaderId)
    ? state.selectionLeaderId
    : null;
  const leaderId = explicitLeaderId || selected[0];
  const existing = state.swarmGroups.find((group) => group.name.toLocaleLowerCase("tr-TR") === normalizedName);
  const childGroupIds = inferChildGroupIdsForSelection(selected, existing?.id);
  let group;
  try {
    group = await requestJson(existing ? `/api/swarm/groups/${encodeURIComponent(existing.id)}` : "/api/swarm/groups", {
      method: existing ? "PUT" : "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, member_ids: selected, leader_id: explicitLeaderId, child_group_ids: childGroupIds }),
    });
  } catch (error) {
    renderPlainDecision(error.message || "Grup kaydedilemedi.", "rejected", {
      title: "Grup kaydedilemedi",
      chips: ["Backend grup state"],
    });
    return;
  }
  state.swarmGroups = [
    ...state.swarmGroups.filter((item) => item.id !== group.id),
    group,
  ];
  state.activeSwarmGroupId = group.id;
  if (els.swarmGroupName) els.swarmGroupName.value = group.name;
  persistSwarmSelectionContext();
  renderSwarmGroups();
  updateSwarmSelectionTools();
  renderOpsPanels();
  const hierarchyNote = childGroupIds.length ? ` Üst ekip: ${childGroupIds.length} alt takım bağlandı.` : "";
  const savedLeader = group.coordinator_id || group.leader_id || leaderId;
  renderPlainDecision(`${group.name} oluşturuldu: ${selected.join(", ")}. Grup lideri ${savedLeader}.${hierarchyNote}`, "accepted", {
    title: existing ? "Grup güncellendi" : "Grup oluşturuldu",
    chips: [group.name, `${selected.length} İHA`, childGroupIds.length ? `${childGroupIds.length} alt takım` : `Lider ${savedLeader}`],
  });
  addSessionEvent("accepted", `${group.name} görev grubu hazırlandı`);
}

function inferChildGroupIdsForSelection(selected, existingId = null) {
  const selectedSet = new Set(selected);
  return state.swarmGroups
    .filter((group) => group.id !== existingId)
    .filter((group) => Array.isArray(group.member_ids) && group.member_ids.length >= 2)
    .filter((group) => group.member_ids.every((id) => selectedSet.has(id)))
    .map((group) => group.id);
}

function applySwarmGroup(groupId) {
  const group = state.swarmGroups.find((item) => item.id === groupId);
  if (!group) return;
  const available = new Set(swarmMembers().map((member) => member.id));
  const ids = group.member_ids.filter((id) => available.has(id));
  if (ids.length < 2) {
    renderPlainDecision(`${group.name} için yeterli aktif İHA bulunamadı.`, "rejected", {
      title: "Grup çağrılamadı",
      chips: [group.name, `${ids.length} İHA`],
    });
    return;
  }
  state.selectedSwarmMembers = new Set(ids);
  const preferredLeader = group.coordinator_id || group.leader_id;
  state.selectionLeaderId = ids.includes(preferredLeader) ? preferredLeader : ids[0];
  state.activeTelemetryMemberId = state.selectionLeaderId;
  state.activeSwarmGroupId = group.id;
  if (els.swarmGroupName) els.swarmGroupName.value = group.name;
  persistSwarmSelectionContext();
  clearPreviewForContextChange(`${group.name} aktif edildiği için mevcut ön izleme iptal edildi.`);
  sceneState.swarmSignature = "";
  renderSwarm(state.swarm);
  updateSwarmScene();
  drawMap2d();
  renderOpsPanels();
  renderPlainDecision(`${group.name} aktif görev grubu yapıldı. Komutlar bu grup bağlamıyla gönderilecek.`, "accepted", {
    title: "Grup seçildi",
    chips: [group.name, `Lider ${state.selectionLeaderId}`, `${ids.length} İHA`],
  });
}

async function deleteSwarmGroup(groupId) {
  const group = state.swarmGroups.find((item) => item.id === groupId);
  try {
    await requestJson(`/api/swarm/groups/${encodeURIComponent(groupId)}`, { method: "DELETE" });
  } catch (error) {
    renderPlainDecision(error.message || "Grup silinemedi.", "rejected", {
      title: "Grup silinemedi",
      chips: ["Backend grup state"],
    });
    return;
  }
  state.swarmGroups = state.swarmGroups.filter((item) => item.id !== groupId);
  if (state.activeSwarmGroupId === groupId) state.activeSwarmGroupId = null;
  persistSwarmSelectionContext();
  renderSwarmGroups();
  updateSwarmSelectionTools();
  renderOpsPanels();
  if (group) {
    renderPlainDecision(`${group.name} kayıtlı gruplardan kaldırıldı.`, "ready", {
      title: "Grup silindi",
      chips: [group.name],
    });
  }
}

function renderSwarmGroups() {
  if (!els.swarmGroupList) return;
  normalizeSwarmGroups();
  if (!state.swarmGroups.length) {
    els.swarmGroupList.innerHTML = `<div class="swarmGroupEmpty">Kayıtlı grup yok. En az iki İHA seçip grup oluştur.</div>`;
    return;
  }
  els.swarmGroupList.innerHTML = state.swarmGroups.map((group) => {
    const active = group.id === state.activeSwarmGroupId;
    const childIds = Array.isArray(group.child_group_ids) ? group.child_group_ids : [];
    const childNames = childIds
      .map((id) => state.swarmGroups.find((item) => item.id === id)?.name || id)
      .join(", ");
    const parentName = group.parent_group_id
      ? state.swarmGroups.find((item) => item.id === group.parent_group_id)?.name || group.parent_group_id
      : "";
    const typeLabel = childIds.length ? "Üst ekip" : (parentName ? "Alt takım" : "Takım");
    const leaderLabel = childIds.length ? `koordinatör ${group.coordinator_id || group.leader_id || "-"}` : `lider ${group.leader_id || "-"}`;
    const detail = childIds.length
      ? `${typeLabel} · ${leaderLabel} · alt takımlar: ${childNames}`
      : parentName
        ? `${typeLabel} · ${leaderLabel} · üst ekip: ${parentName}`
        : `${typeLabel} · ${escapeHtml(group.member_ids.join(", "))} · ${leaderLabel}`;
    return `
      <div class="swarmGroupCard ${active ? "active" : ""}" data-group-id="${escapeHtml(group.id)}">
        <div>
          <strong>${escapeHtml(group.name)}</strong>
          <span>${escapeHtml(detail)}</span>
        </div>
        <div class="swarmGroupActions">
          <button type="button" data-swarm-group-apply="${escapeHtml(group.id)}">${active ? "Aktif" : "Grubu seç"}</button>
          <button type="button" data-swarm-group-delete="${escapeHtml(group.id)}">Sil</button>
        </div>
      </div>
    `;
  }).join("");
}

function commandContextPayload(command) {
  normalizeSwarmSelection();
  const selected = selectedMemberIdsForTask();
  const group = activeSwarmGroup();
  return {
    command,
    selected_member_ids: selected,
    selection_leader_id: selected.length ? (state.selectionLeaderId || selected[0]) : null,
    active_group_id: group?.id || state.activeSwarmGroupId || null,
    active_group_name: group?.name || null,
    group_context_hash: group?.context_hash || null,
    map_targets: mapTargetsPayload(),
  };
}

function mapTargetsPayload() {
  return Object.fromEntries(
    Object.entries(state.mapTargets)
      .filter(([, target]) => Boolean(target))
      .map(([slot, target]) => [slot, {
        x: Number(target.x),
        y: Number(target.y),
        altitude: Number(target.altitude || 12),
      }])
  );
}

function renderMapInfoPanel() {
  const layers = state.world?.research_layers || {};
  renderMapNameList(layers);
  if (!els.mapTargetList) return;
  els.mapTargetList.innerHTML = ["A", "B", "C"].map((slot) => {
    const target = state.mapTargets[slot];
    const value = target
      ? `${Number(target.x).toFixed(1)}, ${Number(target.y).toFixed(1)}, ${Number(target.altitude || 12).toFixed(1)} m`
      : "Haritadan nokta seç";
    const command = target ? `Nokta ${slot}'ya git` : "";
    return `
      <div class="mapTargetItem ${target ? "active" : ""}">
        <strong>Nokta ${slot}</strong>
        <span>${escapeHtml(value)}</span>
        <button type="button" data-map-command="${escapeHtml(command)}" ${target ? "" : "disabled"}>Komuta ekle</button>
      </div>
    `;
  }).join("");
}

function renderMapNameList(layers) {
  if (!els.mapNameList) return;
  const terrainTargets = (layers.terrain_zones || [])
    .filter((zone) => ["park", "forest", "wood", "grass", "meadow", "water"].includes(String(zone.type || "")))
    .slice(0, 6)
    .map((zone) => ({
      name: zone.label || zone.name || "Yeşil alan",
      meta: terrainTypeLabel(zone.type),
    }));
  const roads = (layers.road_segments || [])
    .filter((road) => shouldLabel2dRoad(road))
    .slice(0, 6)
    .map((road) => ({
      name: road.display_label || road.name || road.label || "Yol",
      meta: roadClassLabel(road.class),
    }));
  const buildings = (layers.buildings || [])
    .filter((building) => isImportantBuilding(building))
    .slice(0, 6)
    .map((building) => ({
      name: building.display_label || building.name || building.label || "Bina",
      meta: building.address || building.function_label || building.category || "",
    }));
  const landmarks = (layers.landmarks || [])
    .filter((landmark) => landmark.id !== "lm-home")
    .map((landmark) => ({
      name: landmark.label || landmark.name || "Görev noktası",
      meta: landmark.function_label || landmark.type || "Görev referansı",
    }));
  const seenTargets = new Set();
  const targetItems = [...terrainTargets, ...landmarks, ...buildings].filter((item) => {
    const key = `${item.name}|${item.meta}`;
    if (seenTargets.has(key)) return false;
    seenTargets.add(key);
    return true;
  });
  els.mapNameList.innerHTML = [
    mapNameSection("Hedef alanları", targetItems),
    mapNameSection("Ana yollar", roads),
  ].join("");
}

function mapNameSection(title, items) {
  if (!items.length) return "";
  return `
    <section class="mapNameSection">
      <h3>${escapeHtml(title)}</h3>
      <ul>
        ${items.map((item) => `
          <li><strong>${escapeHtml(item.name)}</strong><span>${escapeHtml(item.meta)}</span></li>
        `).join("")}
      </ul>
    </section>
  `;
}

function setMapTargetFromEvent(event) {
  if (!state.world || !els.map2d) return;
  const point = mapToWorld(event.clientX, event.clientY);
  if (!point) return;
  const slot = state.nextMapTargetSlot || "A";
  state.mapTargets[slot] = {
    x: Number(point.x.toFixed(1)),
    y: Number(point.y.toFixed(1)),
    altitude: 12,
  };
  state.nextMapTargetSlot = slot === "A" ? "B" : slot === "B" ? "C" : "A";
  renderMapInfoPanel();
  drawMap2d();
  renderPlainDecision(`Nokta ${slot} seçildi: ${state.mapTargets[slot].x.toFixed(1)}, ${state.mapTargets[slot].y.toFixed(1)}, 12.0 m`, "ready", {
    title: "Harita hedefi kaydedildi",
    chips: ["Saha hedefi", `Nokta ${slot}`],
  });
}

function clearMapTargets() {
  state.mapTargets = { A: null, B: null, C: null };
  state.nextMapTargetSlot = "A";
  renderMapInfoPanel();
  drawMap2d();
}

function appendMapCommand(command) {
  if (!command) return;
  const current = els.command.value.trim();
  els.command.value = current ? `${current}, ${command}` : command;
  els.command.focus();
}

function updateSwarmSelectionTools() {
  normalizeSwarmSelection();
  normalizeSwarmGroups();
  persistSwarmSelectionContext();
  const selected = selectedMemberIds();
  const count = selected.length;
  if (els.swarmMakeLeader) {
    els.swarmMakeLeader.disabled = state.busy || count !== 1;
    els.swarmMakeLeader.textContent = count === 1 ? `${selected[0]} ana` : "Ana lider";
  }
  if (els.swarmRecordSelected) els.swarmRecordSelected.disabled = state.busy || count < 1;
  if (els.swarmPhotoSelected) els.swarmPhotoSelected.disabled = state.busy || count < 1;
  if (els.swarmCreateGroup) els.swarmCreateGroup.disabled = state.busy || count < 2;
  renderSwarmGroups();
}

function toggleSwarmMemberSelection(memberId) {
  if (!memberId) return;
  // An active group and its temporary manual selection are distinct contexts.
  // Adjusting a card refines the selected task actors; it must not silently
  // discard the active-group context that is sent with the command.
  setActiveTelemetryMember(memberId);
  if (state.selectedSwarmMembers.has(memberId)) state.selectedSwarmMembers.delete(memberId);
  else {
    state.selectedSwarmMembers.add(memberId);
  }
  normalizeSwarmSelection();
  persistSwarmSelectionContext();
  clearPreviewForContextChange();
  sceneState.swarmSignature = "";
  renderSwarm(state.swarm);
  updateSwarmScene();
  drawMap2d();
  renderOpsPanels();
}

function selectAllSwarmMembers() {
  setManualSelectionContext();
  for (const member of state.swarm?.members || []) state.selectedSwarmMembers.add(member.id);
  state.activeTelemetryMemberId = state.selectionLeaderId || state.swarm?.leader_id || sortedSwarmMembers(state.swarm?.members || [])[0]?.id || null;
  normalizeSwarmSelection();
  persistSwarmSelectionContext();
  clearPreviewForContextChange();
  sceneState.swarmSignature = "";
  renderSwarm(state.swarm);
  updateSwarmScene();
  drawMap2d();
  renderOpsPanels();
}

function clearSwarmSelection() {
  setManualSelectionContext();
  state.selectedSwarmMembers.clear();
  state.selectionLeaderId = null;
  state.activeTelemetryMemberId = state.swarm?.leader_id || sortedSwarmMembers(state.swarm?.members || [])[0]?.id || null;
  persistSwarmSelectionContext();
  clearPreviewForContextChange();
  sceneState.swarmSignature = "";
  renderSwarm(state.swarm);
  updateSwarmScene();
  drawMap2d();
}

async function makeSelectedLeader() {
  const selected = selectedMemberIds();
  if (selected.length !== 1 || state.busy) return;
  await makeMemberLeader(selected[0]);
}

async function makeMemberLeader(memberId) {
  if (!memberId || state.busy) return;
  setActiveTelemetryMember(memberId);
  setBusy(true, `${memberId} lider adayı değerlendiriliyor`);
  try {
    const payload = await requestJson("/api/swarm/leader", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ leader_id: memberId }),
    });
    state.swarm = payload.state;
    sceneState.swarmSignature = "";
    renderSwarm(state.swarm);
    updateSwarmScene();
    drawMap2d();
    const accepted = payload.decision?.accepted !== false && payload.decision?.status !== "rejected";
    renderPlainDecision(payload.decision?.reason || "Lider değişimi tamamlandı.", accepted ? "accepted" : "rejected", {
      title: accepted ? "Ana lider güncellendi" : "Ana lider değişmedi",
      chips: [memberId, profileLabel(payload.decision?.selected_profile || payload.state?.members?.find((member) => member.id === memberId)?.profile) || "Liderlik"],
    });
    addSessionEvent(accepted ? "accepted" : "rejected", accepted ? `${memberId} ana lider yapıldı` : `${memberId} ana lider olamadı`);
  } catch (error) {
    renderPlainDecision(error.message || "Lider değişimi tamamlanamadı.", "rejected", {
      title: "Lider değişimi reddedildi",
      chips: [memberId],
    });
  } finally {
    setBusy(false);
    if (state.telemetry) updateTelemetryText(state.telemetry);
  }
}

async function runPayloadForSelection(task) {
  normalizeSwarmSelection();
  const selected = selectedMemberIdsForTask();
  if (!selected.length || state.busy) return;
  const groupLeader = state.selectionLeaderId || selected[0];
  setBusy(true, `${selected.length} seçili İHA görev alıyor`);
  const successes = [];
  const failures = [];
  try {
    for (const memberId of selected) {
      try {
        const payload = await requestJson("/api/swarm/payload", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ task, member_id: memberId }),
        });
        state.swarm = payload.state;
        successes.push(memberId);
      } catch (error) {
        failures.push(`${memberId}: ${error.message || "reddedildi"}`);
      }
    }
    sceneState.swarmSignature = "";
    renderSwarm(state.swarm);
    updateSwarmScene();
    drawMap2d();
    const okText = successes.length ? `${successes.length} İHA için ${payloadTaskLabel(task)} uygulandı.` : "";
    const failText = failures.length ? ` Reddedilen: ${failures.join(" · ")}` : "";
    renderPlainDecision((okText + failText).trim() || "Seçili payload görevi tamamlanamadı.", failures.length && !successes.length ? "rejected" : "accepted", {
      title: failures.length && !successes.length ? "Görev atanamadı" : "Grup görevi atandı",
      chips: [`Grup lideri ${groupLeader}`, `${successes.length}/${selected.length} başarılı`, payloadTaskLabel(task)],
    });
    addSessionEvent(failures.length && !successes.length ? "rejected" : "accepted", `${selected.length} İHA · ${payloadTaskLabel(task)}`);
  } finally {
    setBusy(false);
    if (state.telemetry) updateTelemetryText(state.telemetry);
  }
}

function updateSceneObjects() {
  const t = state.renderedTelemetry;
  if (!t || !sceneState.drone) return;
  const dronePos = simVector(t);
  sceneState.drone.position.copy(dronePos);
  sceneState.drone.rotation.y = t.target_x !== null && t.target_y !== null
    ? Math.atan2(-(t.target_y - t.y), t.target_x - t.x)
    : 0;
  sceneState.altitudeLine.geometry.setFromPoints([
    new THREE.Vector3(t.x, 0.2, -t.y),
    dronePos,
  ]);
  if (t.target_x !== null && t.target_y !== null) {
    sceneState.target.visible = true;
    sceneState.target.position.set(t.target_x, 0, -t.target_y);
    sceneState.routeLine.visible = true;
    sceneState.routeLine.geometry.setFromPoints([
      dronePos,
      new THREE.Vector3(t.target_x, Math.max(t.altitude, 2), -t.target_y),
    ]);
  } else {
    sceneState.target.visible = false;
    sceneState.routeLine.visible = false;
  }
  updatePreviewLine();
  if (state.trail.length >= 2) {
    sceneState.trailLine.visible = true;
    sceneState.trailLine.geometry.setFromPoints(state.trail);
  } else {
    sceneState.trailLine.visible = false;
  }
  updateSwarmScene();
  updatePreviewSwarmScene();
}

function updateSwarmScene() {
  if (!sceneState.swarmGroup || !state.swarm) return;
  const members = state.swarm.members || [];
  const selectedMembers = new Set(state.selectedSwarmMembers || []);
  const visibleMembers = selectedMembers.size ? members.filter((member) => selectedMembers.has(member.id)) : [];
  const signature = JSON.stringify({
    leader: state.swarm.leader_id,
    formation: state.swarm.formation?.type,
    selected: [...state.selectedSwarmMembers].sort(),
    members: visibleMembers.map((member) => [
      member.id,
      member.x,
      member.y,
      member.altitude,
      member.vx,
      member.vy,
      member.vz,
      member.heading_deg,
      member.bank_angle_deg,
      member.is_leader,
      member.following_status,
      member.payload?.active_task,
      member.payload?.camera?.recording,
      member.payload?.camera?.mode,
      member.payload?.coverage?.mode,
      member.payload?.coverage?.coverage_percent,
      member.payload?.relay_active,
      member.payload?.spotlight_on,
    ]),
    boids: state.swarm.boid_metrics,
    events: (state.swarm.events || []).slice(0, 3).map((event) => [event.id, event.type, event.x, event.y]),
  });
  if (signature === sceneState.swarmSignature) return;
  sceneState.swarmSignature = signature;
  sceneState.swarmGroup.clear();
  if (!visibleMembers.length) return;
  const groupLeaderId = state.selectionLeaderId && selectedMembers.has(state.selectionLeaderId)
    ? state.selectionLeaderId
    : visibleMembers[0].id;
  const leader = visibleMembers.find((member) => member.id === groupLeaderId) || visibleMembers[0];
  for (const member of visibleMembers) {
    if (leader && member.id !== leader.id) {
      const link = createLine(0x69539b, 0.28);
      link.geometry.setFromPoints([
        new THREE.Vector3(leader.x, Math.max(leader.altitude, 2), -leader.y),
        new THREE.Vector3(member.x, Math.max(member.altitude, 2), -member.y),
      ]);
      sceneState.swarmGroup.add(link);
    }
  }
  for (const member of visibleMembers) {
    const mesh = createSwarmMemberMesh(member);
    mesh.position.set(member.x, member.altitude, -member.y);
    mesh.rotation.y = -THREE.MathUtils.degToRad(member.heading_deg || 0);
    mesh.rotation.z = THREE.MathUtils.degToRad(member.bank_angle_deg || 0);
    sceneState.swarmGroup.add(mesh);
  }
  for (const event of (state.swarm.events || []).slice(0, 4)) {
    if (event.x === null || event.y === null || event.x === undefined || event.y === undefined) continue;
    const radius = event.radius_m || 14;
    const marker = new THREE.Mesh(
      new THREE.CylinderGeometry(radius, radius, 1.2, 48, 1, true),
      new THREE.MeshBasicMaterial({ color: 0xb8741b, transparent: true, opacity: 0.10, side: THREE.DoubleSide })
    );
    marker.position.set(event.x, 0.7, -event.y);
    sceneState.swarmGroup.add(marker);
  }
}

function updatePreviewSwarmScene() {
  if (!sceneState.previewSwarmGroup) return;
  const preview = state.previewSwarm;
  if (!preview || !preview.members?.length) {
    if (sceneState.previewSwarmSignature !== "" || sceneState.previewSwarmGroup.children.length) {
      sceneState.previewSwarmGroup.clear();
      sceneState.previewSwarmSignature = "";
    }
    return;
  }
  const canonicalMembers = new Map((state.swarm?.members || []).map((member) => [member.id, member]));
  const selectedMembers = new Set(state.selectedSwarmMembers || []);
  const changedMembers = preview.members.filter((member) => {
    if (!selectedMembers.size || !selectedMembers.has(member.id)) return false;
    const current = canonicalMembers.get(member.id);
    return !current || Math.hypot((member.x || 0) - (current.x || 0), (member.y || 0) - (current.y || 0), (member.altitude || 0) - (current.altitude || 0)) > 0.2;
  });
  const signature = JSON.stringify({
    members: changedMembers.map((member) => [member.id, member.x, member.y, member.altitude, member.heading_deg, member.is_leader]),
  });
  if (signature === sceneState.previewSwarmSignature) return;
  sceneState.previewSwarmSignature = signature;
  sceneState.previewSwarmGroup.clear();
  for (const member of changedMembers.slice(0, 18)) {
    const current = canonicalMembers.get(member.id);
    if (current) {
      const link = createLine(0x69539b, 0.42);
      link.geometry.setFromPoints([
        new THREE.Vector3(current.x, Math.max(current.altitude, 1.5), -current.y),
        new THREE.Vector3(member.x, Math.max(member.altitude, 1.5), -member.y),
      ]);
      sceneState.previewSwarmGroup.add(link);
    }
    const ghost = createPreviewSwarmMemberMesh(member);
    ghost.position.set(member.x, Math.max(member.altitude, 1.5), -member.y);
    ghost.rotation.y = -THREE.MathUtils.degToRad(member.heading_deg || 0);
    sceneState.previewSwarmGroup.add(ghost);
  }
}

function createPreviewSwarmMemberMesh(member) {
  const group = new THREE.Group();
  const color = member.is_leader ? 0x69539b : 0xb8741b;
  const body = new THREE.Mesh(
    new THREE.SphereGeometry(member.is_leader ? 2.2 : 1.7, 16, 10),
    new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.34, depthWrite: false })
  );
  group.add(body);
  const ring = new THREE.Mesh(
    new THREE.TorusGeometry(member.is_leader ? 4.8 : 3.8, 0.14, 8, 42),
    new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.64, depthWrite: false })
  );
  ring.rotation.x = Math.PI / 2;
  group.add(ring);
  const label = createLabel(`ÖN ${member.id}`, member.is_leader ? "#6b5b88" : "#b8741b", {
    maxChars: 10,
    width: 15,
    height: 4.2,
    fontSize: 25,
  });
  label.position.set(0, 8, 0);
  group.add(label);
  return group;
}

function createSwarmMemberMesh(member) {
  const group = new THREE.Group();
  const selected = state.selectedSwarmMembers.has(member.id);
  const color = member.is_leader ? 0x69539b : selected ? 0xb8741b : 0x24708f;
  const body = new THREE.Mesh(new THREE.SphereGeometry(member.is_leader ? 2.4 : 1.8, 18, 12), makeMaterial(color));
  body.castShadow = true;
  group.add(body);
  const nose = new THREE.Mesh(
    new THREE.ConeGeometry(member.is_leader ? 1.2 : 0.9, member.is_leader ? 4.6 : 3.5, 18),
    new THREE.MeshBasicMaterial({ color: member.is_leader ? 0xf7f2e7 : 0xd8e6e4, transparent: true, opacity: 0.92 })
  );
  nose.rotation.z = -Math.PI / 2;
  nose.position.x = member.is_leader ? 3.6 : 2.8;
  group.add(nose);
  const armMat = new THREE.MeshBasicMaterial({ color: member.is_leader ? 0xd9d0e8 : 0xd8e6e4, transparent: true, opacity: 0.78 });
  const armA = new THREE.Mesh(new THREE.BoxGeometry(member.is_leader ? 9 : 7, 0.16, 0.16), armMat);
  const armB = new THREE.Mesh(new THREE.BoxGeometry(0.16, 0.16, member.is_leader ? 9 : 7), armMat);
  group.add(armA, armB);
  if (member.is_leader) {
    const ring = new THREE.Mesh(new THREE.TorusGeometry(4.6, 0.18, 8, 42), new THREE.MeshBasicMaterial({ color: 0xb8741b }));
    ring.rotation.x = Math.PI / 2;
    group.add(ring);
  }
  if (selected && !member.is_leader) {
    const ring = new THREE.Mesh(new THREE.TorusGeometry(4.1, 0.18, 8, 42), new THREE.MeshBasicMaterial({ color: 0xb8741b }));
    ring.rotation.x = Math.PI / 2;
    group.add(ring);
  }
  if ((member.vx || member.vy || member.vz) && !member.is_leader) {
    const speed = Math.hypot(member.vx || 0, member.vy || 0, member.vz || 0);
    const trail = new THREE.Mesh(
      new THREE.CylinderGeometry(0.08, 0.08, Math.max(4, speed * 1.8), 8),
      new THREE.MeshBasicMaterial({ color: 0x24708f, transparent: true, opacity: 0.32 })
    );
    trail.rotation.z = Math.PI / 2;
    trail.position.x = -Math.max(2.4, speed * 0.9);
    group.add(trail);
  }
  addPayloadVisuals(group, member);
  return group;
}

function addPayloadVisuals(group, member) {
  const payload = member.payload;
  if (!payloadIsActive(payload)) return;
  const color = payloadColor(payload);
  const range = Math.max(10, Math.min(34, (member.sensor_range_m || 40) * 0.38));
  const cone = new THREE.Mesh(
    new THREE.ConeGeometry(range * 0.42, Math.max(10, member.altitude || 10), 32, 1, true),
    new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.18, side: THREE.DoubleSide })
  );
  cone.rotation.x = Math.PI;
  cone.position.set(0, -Math.max(5, (member.altitude || 10) * 0.5), 0);
  group.add(cone);
  const groundRing = new THREE.Mesh(
    new THREE.CylinderGeometry(range, range, 0.35, 54, 1, true),
    new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.12, side: THREE.DoubleSide })
  );
  groundRing.position.set(0, -(member.altitude || 10) + 0.3, 0);
  group.add(groundRing);
  const marker = new THREE.Mesh(
    new THREE.TorusGeometry(member.is_leader ? 5.5 : 4.4, 0.16, 8, 42),
    new THREE.MeshBasicMaterial({ color })
  );
  marker.rotation.x = Math.PI / 2;
  marker.position.y = 1.2;
  group.add(marker);
  if (payload.camera?.recording) {
    const rec = new THREE.Mesh(new THREE.SphereGeometry(0.9, 14, 10), new THREE.MeshBasicMaterial({ color: 0xba4b42 }));
    rec.position.set(3.2, 3.0, -2.6);
    group.add(rec);
  }
  if (payload.relay_active) {
    const mast = new THREE.Mesh(new THREE.CylinderGeometry(0.18, 0.18, 7, 10), new THREE.MeshBasicMaterial({ color: 0x69539b }));
    mast.position.set(-2.8, 3.5, 2.4);
    group.add(mast);
  }
  const label = createLabel(
    payloadTaskLabel(payload.active_task || payload.coverage?.mode || "PAYLOAD").toUpperCase(),
    "#68430e",
    { maxChars: 12, width: 16, height: 4.6, fontSize: 26 }
  );
  label.position.set(0, member.is_leader ? 14 : 10, 0);
  group.add(label);
}

function payloadColor(payload) {
  if (!payload) return 0xb8741b;
  if (payload.spotlight_on) return 0xd7a72c;
  if (payload.relay_active) return 0x69539b;
  if (payload.camera?.mode === "thermal") return 0xb8741b;
  if (payload.coverage?.mode === "mapping") return 0x24708f;
  if (payload.coverage?.mode === "agriculture" || payload.camera?.mode === "multispectral") return 0x2f7d55;
  if (payload.coverage?.mode === "inspection" || payload.camera?.mode === "inspection") return 0xb8741b;
  if (payload.camera?.recording) return 0xba4b42;
  return 0xb8741b;
}

function updatePreviewLine() {
  if (!sceneState.previewLine) return;
  const legs = previewLegs();
  if (!legs.length) {
    sceneState.previewLine.visible = false;
    return;
  }
  const points = [];
  for (const leg of legs) {
    const from = leg.from || {};
    const to = leg.to || {};
    if (to.x === null || to.y === null || to.x === undefined || to.y === undefined) continue;
    if (!points.length) {
      points.push(new THREE.Vector3(from.x || 0, Math.max(from.altitude || 0, 1.5), -(from.y || 0)));
    }
    points.push(new THREE.Vector3(to.x || 0, Math.max(to.altitude || from.altitude || 2, 2), -(to.y || 0)));
  }
  if (points.length < 2) {
    sceneState.previewLine.visible = false;
    return;
  }
  sceneState.previewLine.visible = true;
  sceneState.previewLine.geometry.setFromPoints(points);
}

function clearObstacleHighlights() {
  if (!sceneState.scene) return;
  sceneState.obstacleHighlights.forEach((mesh) => sceneState.scene.remove(mesh));
  sceneState.obstacleHighlights = [];
}

function renderObstacleHighlights(result) {
  clearObstacleHighlights();
  if (!sceneState.scene) return;
  const evidenceItems = extractObstacleEvidence(result);
  for (const evidence of evidenceItems.slice(0, 4)) {
    const required = Number(evidence.required_altitude_m || evidence.height_m || 8);
    const x = Number(evidence.x ?? evidence.first_collision_point?.[0] ?? 0);
    const y = Number(evidence.y ?? evidence.first_collision_point?.[1] ?? 0);
    const footprint = new THREE.Mesh(
      new THREE.CylinderGeometry(7.5, 7.5, Math.max(3, required), 32, 1, true),
      new THREE.MeshBasicMaterial({
        color: evidence.rule === "obstacle.target_inside_building" ? 0xba4b42 : 0xb8741b,
        transparent: true,
        opacity: 0.30,
        side: THREE.DoubleSide,
      })
    );
    footprint.position.set(x, Math.max(3, required) / 2, -y);
    const cap = new THREE.Mesh(
      new THREE.SphereGeometry(2.7, 20, 14),
      new THREE.MeshBasicMaterial({ color: 0xfff1c2, transparent: true, opacity: 0.95 })
    );
    const collision = evidence.first_collision_point || [x, y];
    cap.position.set(Number(collision[0]), Math.max(3, Number(evidence.requested_altitude_m || 2)), -Number(collision[1]));
    const label = createLabel(obstacleSceneLabel(evidence, required), "#ffe8ad", {
      maxChars: 24,
      width: 24,
      height: 5.8,
      fontSize: 25,
    });
    label.position.set(x, required + 7, -y);
    sceneState.scene.add(footprint, cap, label);
    sceneState.obstacleHighlights.push(footprint, cap, label);
  }
}

function extractObstacleEvidence(result) {
  return (result?.decisions || []).flatMap((decision) => decision.obstacle_evidence || []);
}

function obstacleSceneLabel(evidence, required) {
  const base = String(evidence?.label || "Engel");
  const clipped = base.length > 22 ? `${base.slice(0, 21)}…` : base;
  return `${clipped} · ${Math.round(required)} m`;
}

function drawMap2d() {
  if (!state.world || !state.renderedTelemetry) return;
  const rect = els.map2d.getBoundingClientRect();
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  els.map2d.width = Math.max(1, Math.floor(rect.width * dpr));
  els.map2d.height = Math.max(1, Math.floor(rect.height * dpr));
  mapCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const width = rect.width;
  const height = rect.height;
  mapCtx.clearRect(0, 0, width, height);
  mapCtx.fillStyle = "#f7f3e8";
  mapCtx.fillRect(0, 0, width, height);
  mapLabelBoxes = [];
  draw2dGrid(width, height);
  draw2dResearchLayers();
  draw2dWorld();
  draw2dPreview();
  draw2dObstacleEvidence();
  draw2dSwarm();
  draw2dPreviewSwarm();
  draw2dMapTargets();
  draw2dTelemetry();
}

function worldToMap(x, y) {
  const bounds = state.world.bounds;
  const pad = 14;
  const rect = els.map2d.getBoundingClientRect();
  const nx = (x - bounds.min_x) / (bounds.max_x - bounds.min_x);
  const ny = (y - bounds.min_y) / (bounds.max_y - bounds.min_y);
  return {
    x: pad + nx * (rect.width - pad * 2),
    y: rect.height - pad - ny * (rect.height - pad * 2),
  };
}

function mapToWorld(clientX, clientY) {
  const bounds = state.world?.bounds;
  if (!bounds) return null;
  const rect = els.map2d.getBoundingClientRect();
  const pad = 14;
  const x = ((clientX - rect.left - pad) / Math.max(1, rect.width - pad * 2)) * (bounds.max_x - bounds.min_x) + bounds.min_x;
  const y = bounds.min_y + ((rect.height - pad - (clientY - rect.top)) / Math.max(1, rect.height - pad * 2)) * (bounds.max_y - bounds.min_y);
  return {
    x: Math.max(bounds.min_x, Math.min(bounds.max_x, x)),
    y: Math.max(bounds.min_y, Math.min(bounds.max_y, y)),
  };
}

function draw2dGrid(width, height) {
  mapCtx.strokeStyle = "rgba(74, 91, 83, 0.055)";
  mapCtx.lineWidth = 1;
  for (let x = 0; x <= width; x += 28) {
    mapCtx.beginPath();
    mapCtx.moveTo(x, 0);
    mapCtx.lineTo(x, height);
    mapCtx.stroke();
  }
  for (let y = 0; y <= height; y += 28) {
    mapCtx.beginPath();
    mapCtx.moveTo(0, y);
    mapCtx.lineTo(width, y);
    mapCtx.stroke();
  }
}

function draw2dWorld() {
  const homeData = worldHome();
  const home = worldToMap(Number(homeData.x || 0), Number(homeData.y || 0));
  mapCtx.strokeStyle = "rgba(184, 116, 27, 0.80)";
  mapCtx.lineWidth = 1.8;
  mapCtx.beginPath();
  mapCtx.arc(home.x, home.y, 8, 0, Math.PI * 2);
  mapCtx.stroke();
  mapCtx.fillStyle = "rgba(184, 116, 27, 0.22)";
  mapCtx.beginPath();
  mapCtx.arc(home.x, home.y, 5, 0, Math.PI * 2);
  mapCtx.fill();
}

function draw2dResearchLayers() {
  const layers = state.world?.research_layers;
  if (!layers) return;
  mapCtx.save();
  draw2dBaseAreas(layers);
  draw2dBuildings(layers);
  draw2dRoads(layers);
  draw2dTrees(layers);
  draw2dSensitiveZones(layers);
  draw2dKeyPoints(layers);
  draw2dNameLabels(layers);
  if (hasActiveRouteOrEvidence()) draw2dRiskSegments(layers);
  mapCtx.restore();
}

function hasActiveRouteOrEvidence() {
  return Boolean(
    previewLegs().length ||
    extractObstacleEvidence(state.previewResult || state.lastResult).length ||
    (state.renderedTelemetry?.target_x !== null && state.renderedTelemetry?.target_y !== null)
  );
}

function draw2dBaseAreas(layers) {
  for (const zone of layers.terrain_zones || []) {
    if (!["park", "forest", "wood", "grass", "meadow", "water"].includes(String(zone.type || ""))) continue;
    if (zone.points?.length >= 3) {
      drawPolygonLayer(zone.points, terrainColor(zone.type), "rgba(74, 91, 83, 0.08)");
    } else if (zone.center && zone.radius) {
      drawWorldCircle(zone.center[0], zone.center[1], zone.radius, terrainColor(zone.type), "rgba(74, 91, 83, 0.08)");
    }
  }
}

function draw2dRoads(layers) {
  for (const road of layers.road_segments || []) {
    const points = road.points?.length >= 2 ? road.points : [road.from, road.to];
    mapCtx.strokeStyle = road2dColor(road.class);
    mapCtx.lineWidth = road2dWidth(road);
    mapCtx.lineCap = "round";
    mapCtx.lineJoin = "round";
    mapCtx.beginPath();
    points.forEach((item, index) => {
      if (!item) return;
      const point = worldToMap(item[0], item[1]);
      if (index === 0) mapCtx.moveTo(point.x, point.y);
      else mapCtx.lineTo(point.x, point.y);
    });
    mapCtx.stroke();
  }
  mapCtx.lineCap = "butt";
  mapCtx.lineJoin = "miter";
}

function draw2dTrees(layers) {
  for (const cluster of layers.tree_clusters || []) {
    if (Array.isArray(cluster.trees) && cluster.trees.length) {
      for (const tree of cluster.trees.slice(0, 140)) {
        const point = worldToMap(Number(tree.x || 0), Number(tree.y || 0));
        const radius = Math.max(1.1, Number(tree.crown_radius || 1.8) * 0.32);
        mapCtx.fillStyle = "rgba(47, 103, 64, 0.42)";
        mapCtx.beginPath();
        mapCtx.arc(point.x, point.y, radius, 0, Math.PI * 2);
        mapCtx.fill();
        mapCtx.strokeStyle = "rgba(30, 68, 43, 0.30)";
        mapCtx.lineWidth = 0.45;
        mapCtx.stroke();
      }
    } else {
      drawWorldCircle(cluster.center[0], cluster.center[1], cluster.radius, "rgba(47, 125, 85, 0.04)", "rgba(47, 125, 85, 0.10)");
    }
  }
}

function draw2dBuildings(layers) {
  for (const building of layers.buildings || []) {
    if (isResidentialCategory(building.category)) {
      const lotExtra = building.category === "garden_house" ? 9 : 6.5;
      drawWorldRect(
        building.x,
        building.y,
        building.width + lotExtra,
        building.depth + lotExtra,
        residentialLotFill(building.category),
        "rgba(128, 118, 98, 0.10)",
        building.rotation_deg || 0
      );
    }
    drawWorldRect(
      building.x,
      building.y,
      building.width,
      building.depth,
      building2dFill(building.district),
      building.height > 30 ? "rgba(54, 70, 64, 0.26)" : "rgba(74, 91, 83, 0.16)",
      building.rotation_deg || 0
    );
  }
  for (const obstacle of layers.obstacles || []) {
    const point = worldToMap(obstacle.x ?? obstacle.points?.[0]?.[0] ?? 0, obstacle.y ?? obstacle.points?.[0]?.[1] ?? 0);
    drawMapGlyph(point.x, point.y, "#ba4b42", "!", { compact: true });
  }
}

function draw2dSensitiveZones(layers) {
  for (const zone of layers.sensitive_zones || []) {
    const radius = zone.radius ?? zone.radius_m;
    if (!zone.center || !radius) continue;
    drawWorldCircle(zone.center[0], zone.center[1], radius, "rgba(186, 75, 66, 0.018)", "rgba(186, 75, 66, 0.10)");
    const center = worldToMap(zone.center[0], zone.center[1]);
    mapCtx.fillStyle = "rgba(186, 75, 66, 0.48)";
    mapCtx.beginPath();
    mapCtx.arc(center.x, center.y, 2.1, 0, Math.PI * 2);
    mapCtx.fill();
  }
}

function draw2dKeyPoints(layers) {
  for (const pad of layers.landing_pads || []) {
    const point = worldToMap(pad.x, pad.y);
    drawMapGlyph(point.x, point.y, "#b8741b", "H", { compact: true, important: pad.id === "pad-home" });
  }
}

function draw2dNameLabels(layers) {
  const terrainZones = (layers.terrain_zones || [])
    .filter((zone) => ["park", "forest", "grass", "meadow", "water"].includes(String(zone.type || "")))
    .slice(0, 5);
  for (const zone of terrainZones) {
    const point = terrainLabelPoint(zone);
    if (!point) continue;
    drawMapLabel(zone.label || zone.name || terrainTypeLabel(zone.type), point.x + 4, point.y - 4, "#2f6f4b", {
      maxWidth: 84,
      fontSize: 8,
    });
  }
  for (const road of (layers.road_segments || []).filter(shouldLabel2dRoad).slice(0, 7)) {
    const point = roadLabelPoint(road.points?.length ? road.points : [road.from, road.to]);
    drawMapLabel(road.display_label || road.name || road.label || "Yol", point.x + 4, point.y - 4, "#4a5b53", {
      maxWidth: 96,
      fontSize: 8,
    });
  }
  for (const building of (layers.buildings || []).filter(isImportantBuilding).slice(0, 9)) {
    const point = worldToMap(building.x, building.y);
    drawMapLabel(building.display_label || building.name || building.label || "Bina", point.x + 5, point.y - 5, "#68430e", {
      maxWidth: 92,
      fontSize: 8,
    });
  }
}

function draw2dRiskSegments(layers) {
  for (const segment of layers.risk_segments || []) {
    const start = worldToMap(segment.from[0], segment.from[1]);
    const end = worldToMap(segment.to[0], segment.to[1]);
    mapCtx.strokeStyle = segment.risk === "high" ? "rgba(186, 75, 66, 0.42)" : "rgba(184, 116, 27, 0.34)";
    mapCtx.lineWidth = 2;
    mapCtx.setLineDash([5, 5]);
    mapCtx.beginPath();
    mapCtx.moveTo(start.x, start.y);
    mapCtx.lineTo(end.x, end.y);
    mapCtx.stroke();
    mapCtx.setLineDash([]);
  }
}

function drawWorldRect(x, y, width, depth, fill, stroke, rotationDeg = 0) {
  const center = worldToMap(x, y);
  const xEdge = worldToMap(x + width / 2, y);
  const yEdge = worldToMap(x, y + depth / 2);
  const pixelWidth = Math.abs(xEdge.x - center.x) * 2;
  const pixelDepth = Math.abs(yEdge.y - center.y) * 2;
  if (Math.abs(rotationDeg) > 0.01) {
    mapCtx.save();
    mapCtx.translate(center.x, center.y);
    mapCtx.rotate(-THREE.MathUtils.degToRad(rotationDeg));
    mapCtx.fillStyle = fill;
    mapCtx.strokeStyle = stroke;
    mapCtx.lineWidth = 1;
    mapCtx.beginPath();
    mapCtx.rect(-pixelWidth / 2, -pixelDepth / 2, pixelWidth, pixelDepth);
    mapCtx.fill();
    mapCtx.stroke();
    mapCtx.restore();
    return;
  }
  const topLeft = worldToMap(x - width / 2, y + depth / 2);
  const bottomRight = worldToMap(x + width / 2, y - depth / 2);
  mapCtx.fillStyle = fill;
  mapCtx.strokeStyle = stroke;
  mapCtx.lineWidth = 1;
  mapCtx.beginPath();
  mapCtx.rect(topLeft.x, topLeft.y, bottomRight.x - topLeft.x, bottomRight.y - topLeft.y);
  mapCtx.fill();
  mapCtx.stroke();
}

function building2dFill(district) {
  return {
    osm_health: "rgba(186, 75, 66, 0.15)",
    osm_education: "rgba(184, 116, 27, 0.14)",
    osm_campus: "rgba(36, 112, 143, 0.13)",
    osm_commercial: "rgba(105, 83, 155, 0.12)",
    osm_industrial: "rgba(108, 119, 112, 0.15)",
    osm_logistics: "rgba(184, 116, 27, 0.11)",
    osm_apartment: "rgba(128, 137, 130, 0.12)",
    osm_residential: "rgba(151, 139, 116, 0.10)",
    osm_civic: "rgba(36, 112, 143, 0.12)",
    osm_mixed: "rgba(111, 119, 113, 0.09)",
    cbd: "rgba(105, 83, 155, 0.11)",
    apartment_north: "rgba(128, 137, 130, 0.12)",
    apartment_east: "rgba(128, 137, 130, 0.11)",
    residential_west: "rgba(151, 139, 116, 0.10)",
    residential_south: "rgba(151, 139, 116, 0.095)",
    garden_residential: "rgba(151, 139, 116, 0.105)",
    civic_campus: "rgba(36, 112, 143, 0.12)",
    hospital_quarter: "rgba(186, 75, 66, 0.11)",
    school_quarter: "rgba(184, 116, 27, 0.10)",
    industrial_east: "rgba(108, 119, 112, 0.14)",
    logistics_south: "rgba(184, 116, 27, 0.10)",
  }[district] || "rgba(111, 119, 113, 0.09)";
}

function isResidentialCategory(category) {
  return ["detached_house", "garden_house", "row_house", "apartment", "osm_building"].includes(category);
}

function isImportantBuilding(building) {
  const category = String(building.category || "");
  const district = String(building.district || "");
  return Boolean(
    building.sensitive ||
    ["education", "medical", "civic", "commercial"].includes(category) ||
    district.includes("health") ||
    district.includes("school") ||
    district.includes("civic")
  );
}

function terrainLabelPoint(zone) {
  if (zone.center) return worldToMap(zone.center[0], zone.center[1]);
  if (!zone.points?.length) return null;
  const sum = zone.points.reduce((acc, point) => [acc[0] + Number(point[0] || 0), acc[1] + Number(point[1] || 0)], [0, 0]);
  return worldToMap(sum[0] / zone.points.length, sum[1] / zone.points.length);
}

function terrainTypeLabel(type) {
  return {
    park: "Park",
    forest: "Yeşil koridor",
    wood: "Ağaçlık",
    grass: "Çim alan",
    meadow: "Yeşil cep",
    water: "Yağmur bahçesi",
  }[type] || "Açık alan";
}

function roadClassLabel(roadClass) {
  return {
    arterial: "Ana cadde",
    secondary: "Bulvar",
    collector: "Bağlantı",
    residential: "Sokak",
    service: "Servis",
    footway: "Yaya yolu",
    pedestrian: "Yaya yolu",
  }[roadClass] || "Yol";
}

function residentialLotFill(category) {
  return {
    detached_house: "rgba(196, 183, 154, 0.070)",
    garden_house: "rgba(193, 176, 139, 0.075)",
    row_house: "rgba(188, 170, 135, 0.065)",
  }[category] || "rgba(196, 183, 154, 0.060)";
}

function road2dColor(roadClass) {
  return {
    motorway: "rgba(64, 76, 72, 0.72)",
    motorway_link: "rgba(64, 76, 72, 0.60)",
    trunk: "rgba(72, 86, 81, 0.66)",
    trunk_link: "rgba(72, 86, 81, 0.52)",
    secondary: "rgba(87, 102, 96, 0.46)",
    secondary_link: "rgba(87, 102, 96, 0.34)",
    tertiary: "rgba(96, 110, 104, 0.32)",
    tertiary_link: "rgba(96, 110, 104, 0.25)",
    unclassified: "rgba(108, 119, 113, 0.23)",
    residential: "rgba(116, 126, 119, 0.20)",
    living_street: "rgba(47, 125, 85, 0.18)",
    service: "rgba(116, 126, 119, 0.16)",
    pedestrian: "rgba(36, 112, 143, 0.15)",
    footway: "rgba(36, 112, 143, 0.11)",
    path: "rgba(36, 112, 143, 0.10)",
    track: "rgba(84, 105, 84, 0.24)",
    cycleway: "rgba(47, 125, 85, 0.23)",
    arterial: "rgba(64, 76, 72, 0.58)",
    collector: "rgba(87, 102, 96, 0.36)",
    avenue: "rgba(96, 110, 104, 0.28)",
    ring: "rgba(64, 76, 72, 0.52)",
    local_street: "rgba(116, 126, 119, 0.16)",
    residential_spine: "rgba(47, 125, 85, 0.21)",
  }[roadClass] || "rgba(96, 110, 104, 0.20)";
}

function road2dWidth(road) {
  const roadClass = String(road.class || "");
  if (["arterial", "ring", "motorway", "trunk"].includes(roadClass)) return 3.1;
  if (["secondary", "collector", "tertiary"].includes(roadClass)) return 2.2;
  if (["service", "footway", "path", "pedestrian"].includes(roadClass)) return 1;
  return 1.4;
}

function landmarkGlyph(type) {
  return {
    operations: "O",
    hospital: "H",
    pharmacy: "+",
    school: "S",
    university: "U",
    civic: "C",
    cafe: "K",
    shop: "İ",
    square: "M",
    market: "P",
    park: "K",
    industrial: "I",
    logistics: "L",
    transit: "T",
    residential: "E",
  }[type] || "•";
}

function drawPolygonLayer(points, fill, stroke) {
  if (!points || !points.length) return;
  mapCtx.fillStyle = fill;
  mapCtx.strokeStyle = stroke;
  mapCtx.lineWidth = 1;
  mapCtx.beginPath();
  points.forEach((item, index) => {
    const point = worldToMap(item[0], item[1]);
    if (index === 0) mapCtx.moveTo(point.x, point.y);
    else mapCtx.lineTo(point.x, point.y);
  });
  mapCtx.closePath();
  mapCtx.fill();
  mapCtx.stroke();
}

function drawWorldCircle(x, y, radius, fill, stroke) {
  const center = worldToMap(x, y);
  const edge = worldToMap(x + radius, y);
  mapCtx.fillStyle = fill;
  mapCtx.strokeStyle = stroke;
  mapCtx.lineWidth = 1;
  mapCtx.beginPath();
  mapCtx.arc(center.x, center.y, Math.abs(edge.x - center.x), 0, Math.PI * 2);
  mapCtx.fill();
  mapCtx.stroke();
}

function terrainColor(type) {
  return {
    forest: "rgba(47, 125, 85, 0.11)",
    wood: "rgba(47, 125, 85, 0.10)",
    water: "rgba(36, 112, 143, 0.13)",
    hill: "rgba(184, 116, 27, 0.10)",
    grass: "rgba(47, 125, 85, 0.085)",
    meadow: "rgba(47, 125, 85, 0.075)",
    farmland: "rgba(184, 116, 27, 0.075)",
    orchard: "rgba(47, 125, 85, 0.08)",
    park: "rgba(47, 125, 85, 0.11)",
    residential: "rgba(108, 119, 113, 0.045)",
    commercial: "rgba(105, 83, 155, 0.050)",
    industrial: "rgba(108, 119, 113, 0.060)",
    military: "rgba(186, 75, 66, 0.055)",
  }[type] || "rgba(108, 119, 113, 0.08)";
}

function drawMapGlyph(x, y, color, text, options = {}) {
  const radius = options.important ? 5.6 : (options.compact ? 4.2 : 5.8);
  mapCtx.fillStyle = "rgba(255, 253, 248, 0.95)";
  mapCtx.strokeStyle = color;
  mapCtx.lineWidth = options.compact ? 1 : 1.2;
  mapCtx.beginPath();
  mapCtx.arc(x, y, radius, 0, Math.PI * 2);
  mapCtx.fill();
  mapCtx.stroke();
  mapCtx.fillStyle = "#25302b";
  mapCtx.font = `800 ${options.compact ? 6.8 : 7.5}px IBM Plex Sans, system-ui, sans-serif`;
  mapCtx.textAlign = "center";
  mapCtx.textBaseline = "middle";
  mapCtx.fillText(text, x, y + 0.5);
  mapCtx.textAlign = "start";
  mapCtx.textBaseline = "alphabetic";
}

function draw2dSwarm() {
  const swarm = state.swarm;
  if (!swarm || !swarm.members?.length) return;
  const selectedMembers = new Set(state.selectedSwarmMembers || []);
  const visibleMembers = swarm.members.filter((member) => selectedMembers.has(member.id));
  if (!visibleMembers.length) return;
  const groupLeaderId = state.selectionLeaderId && selectedMembers.has(state.selectionLeaderId)
    ? state.selectionLeaderId
    : visibleMembers[0].id;
  const groupLeader = visibleMembers.find((member) => member.id === groupLeaderId) || visibleMembers[0];
  const leaderPoint = worldToMap(groupLeader.x, groupLeader.y);
  mapCtx.save();
  mapCtx.strokeStyle = "rgba(105, 83, 155, 0.20)";
  mapCtx.lineWidth = 1.2;
  for (const member of visibleMembers) {
    if (member.id === groupLeader.id) continue;
    const point = worldToMap(member.x, member.y);
    mapCtx.beginPath();
    mapCtx.moveTo(leaderPoint.x, leaderPoint.y);
    mapCtx.lineTo(point.x, point.y);
    mapCtx.stroke();
  }
  for (const member of visibleMembers) {
    const point = worldToMap(member.x, member.y);
    const selected = true;
    const isGroupLeader = member.id === groupLeader.id;
    const payload = member.payload;
    if (payloadIsActive(payload)) {
      mapCtx.strokeStyle = payloadColorCss(payload, selected ? 0.56 : 0.28);
      mapCtx.lineWidth = selected ? 1.8 : 1.1;
      mapCtx.beginPath();
      mapCtx.arc(point.x, point.y, selected ? 9.8 : 7.2, 0, Math.PI * 2);
      mapCtx.stroke();
    }
    mapCtx.strokeStyle = isGroupLeader ? "rgba(105, 83, 155, 0.88)" : "rgba(184, 116, 27, 0.76)";
    mapCtx.lineWidth = isGroupLeader ? 2.2 : 1.8;
    mapCtx.beginPath();
    mapCtx.arc(point.x, point.y, isGroupLeader ? 9.8 : 8.8, 0, Math.PI * 2);
    mapCtx.stroke();
    if (swarm.formation?.behavior_mode === "distributed_boids") {
      drawVelocityArrow(point, member, { compact: !selected && !member.is_leader });
    }
    if (isGroupLeader || member.is_leader) {
      mapCtx.fillStyle = isGroupLeader ? "#69539b" : "#24708f";
      mapCtx.beginPath();
      mapCtx.moveTo(point.x, point.y - 8);
      mapCtx.lineTo(point.x + 8, point.y);
      mapCtx.lineTo(point.x, point.y + 8);
      mapCtx.lineTo(point.x - 8, point.y);
      mapCtx.closePath();
      mapCtx.fill();
      mapCtx.fillStyle = "#fffdf8";
      mapCtx.font = "800 7px IBM Plex Sans, system-ui, sans-serif";
      mapCtx.textAlign = "center";
      mapCtx.textBaseline = "middle";
      mapCtx.fillText(isGroupLeader ? "G" : "A", point.x, point.y + 0.5);
      mapCtx.textAlign = "start";
      mapCtx.textBaseline = "alphabetic";
    } else {
      mapCtx.fillStyle = selected ? "#b8741b" : "rgba(36, 112, 143, 0.72)";
      mapCtx.beginPath();
      mapCtx.arc(point.x, point.y, selected ? 5.4 : 4.2, 0, Math.PI * 2);
      mapCtx.fill();
    }
  }
  mapCtx.restore();
}

function draw2dPreviewSwarm() {
  const preview = state.previewSwarm;
  if (!preview || !preview.members?.length) return;
  const canonicalMembers = new Map((state.swarm?.members || []).map((member) => [member.id, member]));
  const changed = preview.members.filter((member) => {
    const current = canonicalMembers.get(member.id);
    return !current || Math.hypot((member.x || 0) - (current.x || 0), (member.y || 0) - (current.y || 0), (member.altitude || 0) - (current.altitude || 0)) > 0.2;
  });
  if (!changed.length) return;
  mapCtx.save();
  mapCtx.setLineDash([5, 4]);
  for (const member of changed.slice(0, 18)) {
    const point = worldToMap(member.x, member.y);
    const current = canonicalMembers.get(member.id);
    if (current) {
      const start = worldToMap(current.x, current.y);
      mapCtx.strokeStyle = "rgba(105, 83, 155, 0.48)";
      mapCtx.lineWidth = 1.6;
      mapCtx.beginPath();
      mapCtx.moveTo(start.x, start.y);
      mapCtx.lineTo(point.x, point.y);
      mapCtx.stroke();
    }
    mapCtx.setLineDash([]);
    mapCtx.fillStyle = member.is_leader ? "rgba(105, 83, 155, 0.18)" : "rgba(184, 116, 27, 0.18)";
    mapCtx.strokeStyle = member.is_leader ? "rgba(105, 83, 155, 0.84)" : "rgba(184, 116, 27, 0.80)";
    mapCtx.lineWidth = 1.6;
    mapCtx.beginPath();
    mapCtx.arc(point.x, point.y, member.is_leader ? 7.2 : 6.2, 0, Math.PI * 2);
    mapCtx.fill();
    mapCtx.stroke();
    mapCtx.fillStyle = member.is_leader ? "#69539b" : "#9a6015";
    mapCtx.font = "800 6.8px IBM Plex Sans, system-ui, sans-serif";
    mapCtx.textAlign = "center";
    mapCtx.textBaseline = "middle";
    mapCtx.fillText("ÖN", point.x, point.y + 0.4);
    mapCtx.setLineDash([5, 4]);
  }
  mapCtx.setLineDash([]);
  mapCtx.textAlign = "start";
  mapCtx.textBaseline = "alphabetic";
  mapCtx.restore();
}

function draw2dMapTargets() {
  const slots = ["A", "B", "C"];
  mapCtx.save();
  slots.forEach((slot) => {
    const target = state.mapTargets[slot];
    if (!target) return;
    const point = worldToMap(target.x, target.y);
    mapCtx.fillStyle = "#ffffff";
    mapCtx.strokeStyle = "#1f6f78";
    mapCtx.lineWidth = 2;
    mapCtx.beginPath();
    mapCtx.arc(point.x, point.y, 8.5, 0, Math.PI * 2);
    mapCtx.fill();
    mapCtx.stroke();
    mapCtx.fillStyle = "#1f6f78";
    mapCtx.font = "800 10px IBM Plex Sans, system-ui, sans-serif";
    mapCtx.textAlign = "center";
    mapCtx.textBaseline = "middle";
    mapCtx.fillText(slot, point.x, point.y + 0.5);
  });
  mapCtx.textAlign = "start";
  mapCtx.textBaseline = "alphabetic";
  mapCtx.restore();
}

function drawVelocityArrow(point, member, options = {}) {
  const vx = Number(member.vx || 0);
  const vy = Number(member.vy || 0);
  const speed = Math.hypot(vx, vy);
  if (speed < 0.05) return;
  const scale = options.compact ? Math.min(9, Math.max(5, speed * 1.6)) : Math.min(16, Math.max(7, speed * 2.6));
  const dx = (vx / speed) * scale;
  const dy = -(vy / speed) * scale;
  mapCtx.strokeStyle = member.is_leader ? "rgba(105, 83, 155, 0.86)" : (options.compact ? "rgba(36, 112, 143, 0.34)" : "rgba(36, 112, 143, 0.68)");
  mapCtx.lineWidth = member.is_leader ? 1.8 : (options.compact ? 0.9 : 1.3);
  mapCtx.beginPath();
  mapCtx.moveTo(point.x, point.y);
  mapCtx.lineTo(point.x + dx, point.y + dy);
  mapCtx.stroke();
  mapCtx.beginPath();
  mapCtx.arc(point.x + dx, point.y + dy, member.is_leader ? 2 : (options.compact ? 1.2 : 1.6), 0, Math.PI * 2);
  mapCtx.fillStyle = member.is_leader ? "#69539b" : "#24708f";
  mapCtx.fill();
}

function payloadColorCss(payload, alpha = 1) {
  const hex = payloadColor(payload);
  const r = (hex >> 16) & 255;
  const g = (hex >> 8) & 255;
  const b = hex & 255;
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

function draw2dTelemetry() {
  const t = state.renderedTelemetry;
  if (!t) return;
  const drone = worldToMap(t.x, t.y);
  if (state.trail.length >= 2) {
    mapCtx.strokeStyle = "rgba(74, 91, 83, 0.28)";
    mapCtx.lineWidth = 2;
    mapCtx.beginPath();
    state.trail.forEach((point, index) => {
      const p = worldToMap(point.x, -point.z);
      if (index === 0) mapCtx.moveTo(p.x, p.y);
      else mapCtx.lineTo(p.x, p.y);
    });
    mapCtx.stroke();
  }
  if (t.target_x !== null && t.target_y !== null) {
    const target = worldToMap(t.target_x, t.target_y);
    mapCtx.strokeStyle = "#24708f";
    mapCtx.lineWidth = 2;
    mapCtx.beginPath();
    mapCtx.moveTo(drone.x, drone.y);
    mapCtx.lineTo(target.x, target.y);
    mapCtx.stroke();
    mapCtx.fillStyle = "#69539b";
    mapCtx.fillRect(target.x - 5, target.y - 5, 10, 10);
  }
  mapCtx.fillStyle = "#24708f";
  mapCtx.beginPath();
  mapCtx.arc(drone.x, drone.y, 8, 0, Math.PI * 2);
  mapCtx.fill();
  mapCtx.fillStyle = "#fffdf8";
  mapCtx.beginPath();
  mapCtx.arc(drone.x, drone.y, 3, 0, Math.PI * 2);
  mapCtx.fill();
}

function draw2dPreview() {
  const legs = previewLegs();
  if (!legs.length) return;
  mapCtx.save();
  mapCtx.setLineDash([7, 5]);
  mapCtx.strokeStyle = "rgba(105, 83, 155, 0.82)";
  mapCtx.lineWidth = 3;
  mapCtx.beginPath();
  let lastEnd = null;
  legs.forEach((leg, index) => {
    const from = leg.from || {};
    const to = leg.to || {};
    if (to.x === null || to.y === null || to.x === undefined || to.y === undefined) return;
    const start = worldToMap(from.x || 0, from.y || 0);
    const end = worldToMap(to.x, to.y);
    if (index === 0) mapCtx.moveTo(start.x, start.y);
    else mapCtx.lineTo(start.x, start.y);
    mapCtx.lineTo(end.x, end.y);
    lastEnd = end;
  });
  mapCtx.stroke();
  mapCtx.setLineDash([]);
  if (lastEnd) {
    mapCtx.fillStyle = "#69539b";
    mapCtx.beginPath();
    mapCtx.arc(lastEnd.x, lastEnd.y, 5, 0, Math.PI * 2);
    mapCtx.fill();
  }
  mapCtx.restore();
}

function draw2dObstacleEvidence() {
  const evidenceItems = extractObstacleEvidence(state.previewResult || state.lastResult);
  for (const evidence of evidenceItems.slice(0, 5)) {
    const point = evidence.first_collision_point || [evidence.x, evidence.y];
    if (!point || point[0] === null || point[1] === null) continue;
    const marker = worldToMap(Number(point[0]), Number(point[1]));
    mapCtx.save();
    mapCtx.setLineDash([]);
    mapCtx.fillStyle = evidence.rule === "obstacle.target_inside_building" ? "#ba4b42" : "#b8741b";
    mapCtx.strokeStyle = "rgba(255, 253, 248, 0.95)";
    mapCtx.lineWidth = 2;
    mapCtx.beginPath();
    mapCtx.arc(marker.x, marker.y, 7, 0, Math.PI * 2);
    mapCtx.fill();
    mapCtx.stroke();
    drawMapLabel(evidence.label || "Engel", marker.x + 9, marker.y - 7, "#68430e", { maxWidth: 102, fontSize: 9 });
    mapCtx.restore();
  }
}

function shouldLabel2dRoad(road) {
  return ["arterial", "secondary", "collector"].includes(String(road.class || ""));
}

function roadLabelPoint(points) {
  const clean = (points || []).filter(Boolean);
  if (!clean.length) return { x: 0, y: 0 };
  const middle = clean[Math.floor((clean.length - 1) / 2)];
  return worldToMap(Number(middle[0]), Number(middle[1]));
}

function firstPreviewLeg() {
  const legs = previewLegs();
  return legs.length ? legs[0] : null;
}

function previewLegs() {
  return (state.previewResult || state.lastResult)?.route_summary?.legs || [];
}

function drawMapLabel(text, x, y, color, options = {}) {
  const fontSize = Number(options.fontSize || 9);
  mapCtx.font = `800 ${fontSize}px IBM Plex Sans, system-ui, sans-serif`;
  const label = compactMapLabel(text, options.maxWidth || 96);
  const padX = 5;
  const padY = 3;
  const width = mapCtx.measureText(label).width + padX * 2;
  const height = fontSize + padY * 2;
  const rect = els.map2d.getBoundingClientRect();
  const labelX = Math.max(6, Math.min(x, rect.width - width - 6));
  const labelY = Math.max(12, Math.min(y, rect.height - 6));
  const box = { x: labelX - padX, y: labelY - fontSize - padY + 1, width, height };
  if (!options.force && mapLabelBoxes.some((item) => boxesOverlap(item, box))) return false;
  mapLabelBoxes.push(box);
  mapCtx.fillStyle = "rgba(255, 253, 248, 0.86)";
  mapCtx.strokeStyle = "rgba(74, 91, 83, 0.22)";
  mapCtx.lineWidth = 1;
  roundRect(mapCtx, labelX - padX, labelY - fontSize - padY + 1, width, height, 4);
  mapCtx.fill();
  mapCtx.stroke();
  mapCtx.fillStyle = color || "#25302b";
  mapCtx.fillText(label, labelX, labelY);
  return true;
}

function compactMapLabel(text, maxWidth) {
  const value = String(text || "");
  if (mapCtx.measureText(value).width <= maxWidth) return value;
  let clipped = value;
  while (clipped.length > 4 && mapCtx.measureText(`${clipped}…`).width > maxWidth) {
    clipped = clipped.slice(0, -1);
  }
  return `${clipped}…`;
}

function boxesOverlap(a, b) {
  return !(
    a.x + a.width + 4 < b.x ||
    b.x + b.width + 4 < a.x ||
    a.y + a.height + 3 < b.y ||
    b.y + b.height + 3 < a.y
  );
}

function renderDecision(result) {
  state.lastResult = result;
  state.previewResult = null;
  state.previewSwarm = null;
  sceneState.previewSwarmSignature = "";
  updatePreviewSwarmScene();
  focusActorScope(result);
  if (result.swarm_state && result.status === "needs_confirmation") {
    state.previewSwarm = cloneSwarmState(result.swarm_state);
    sceneState.previewSwarmSignature = "";
    updatePreviewSwarmScene();
  } else if (result.swarm_state) {
    animateSwarm(result.swarm_state);
  }
  state.pendingConfirmationId = result.confirmation_id;
  renderDecisionCard(result, false);
  els.confirmActions.classList.toggle("visible", result.status === "needs_confirmation" && !!state.pendingConfirmationId);
  appendTimeline(result);
}

function renderPreview(result) {
  state.previewResult = result;
  state.pendingConfirmationId = null;
  // Preview is strictly read-only, including the client-side actor context.
  // The decision card and ghost route expose the projected actors without
  // replacing the user's current selection for the command that follows.
  state.previewSwarm = result.swarm_state ? cloneSwarmState(result.swarm_state) : null;
  sceneState.previewSwarmSignature = "";
  updatePreviewSwarmScene();
  renderDecisionCard(result, true);
  els.confirmActions.classList.remove("visible");
  addSessionEvent("log", `Ön izleme hazırlandı: ${result.raw_command}`);
  drawMap2d();
}

function renderDecisionCard(result, isPreview) {
  renderObstacleHighlights(result);
  const riskPercent = Math.round((result.risk_score || 0) * 100);
  const synthetic = result.synthetic_risk;
  const action = result.intent?.action;
  const status = outcomeForResult(result);
  const primaryDecision = (result.decisions || [])[0] || {};
  const requiresConfirmation = status === "needs_confirmation" || !!result.confirmation_id || !!result.requires_confirmation;
  const actionText = actionLabelForResult(result, action);
  els.hudRisk.textContent = synthetic
    ? `${syntheticRiskLabel(synthetic.risk_class)} · ${Math.round(synthetic.score * 100)}%`
    : `${riskLabel(result.risk_level)} · ${riskPercent}%`;
  els.decision.className = `decisionCard ${result.status} ${status}`;
  els.decision.dataset.outcome = status;
  const riskClass = String(result.risk_level || "low").toLowerCase();
  const rules = (result.decisions || []).flatMap((item) => item.rule_checks || []);
  const obstacleEvidence = extractObstacleEvidence(result);
  const visibleRules = rules.slice(0, 8).map((rule) => `
    <div class="rule">
      <span class="ruleStatus ${escapeHtml(rule.status)}">${escapeHtml(ruleStatusLabel(rule.status))}</span>
      <span><strong>${escapeHtml(ruleLabel(rule.rule))}</strong><br>${escapeHtml(rule.detail)}</span>
    </div>
  `).join("");
  const safeCommand = safeCommandFromAlternative(result.safe_alternative);
  const safeAlt = result.safe_alternative ? `
    <div class="safeAlt">
      <strong>Güvenli alternatif:</strong> ${escapeHtml(result.safe_alternative.message)}
      ${safeCommand ? `<button type="button" data-safe-command="${escapeHtml(safeCommand)}">Alternatifi komuta yaz</button>` : ""}
    </div>
  ` : "";
  const decisionActions = result.status === "needs_confirmation" && state.pendingConfirmationId ? `
    <div class="decisionActions">
      <button class="primary confirm" type="button" data-decision-action="confirm">Görevi onayla</button>
      <button class="danger" type="button" data-decision-action="cancel">Onayı iptal et</button>
    </div>
  ` : "";
  const certificate = result.certificate_id ? `
    <div class="certificateLine">
      <strong>Görev Güvenlik Sertifikası:</strong>
      <span>${escapeHtml(result.certificate_id)}</span>
    </div>
  ` : "";
  const projected = result.projected_after || result.after;
  const energy = result.energy_estimate;
  const route = result.route_summary;
  const evidence = `
    <div class="evidenceGrid">
      <div><span>Sözleşme</span><strong>${escapeHtml(displayProfile(state.contract?.profile))}</strong></div>
      <div><span>Versiyon</span><strong>${escapeHtml(state.contract?.version || "-")}</strong></div>
      <div><span>Hash</span><strong>${escapeHtml(shortHash(state.contract?.hash))}</strong></div>
      <div><span>Rota</span><strong>${route ? `${route.distance_m.toFixed(1)} m` : "0.0 m"}</strong></div>
      <div><span>Tekrar doğrulama</span><strong>${result.certificate_id ? "Uygun" : "Ön izleme"}</strong></div>
    </div>
  `;
  const previewBlock = `
    <div class="previewGrid">
      <div><span>Enerji</span><strong>${energy ? `${feasibilityLabel(energy.feasibility)} · %${energy.projected_battery.toFixed(1)}` : "-"}</strong></div>
      <div><span>Batarya</span><strong>${projected ? `%${Number(projected.battery || 0).toFixed(1)}` : "-"}</strong></div>
      <div><span>Görev riski</span><strong>${synthetic ? syntheticRiskLabel(synthetic.risk_class) : "-"}</strong></div>
      <div><span>Projeksiyon</span><strong>${projected ? `${projected.x.toFixed(1)}, ${projected.y.toFixed(1)} · ${projected.altitude.toFixed(1)} m` : "-"}</strong></div>
    </div>
    ${synthetic ? `<div class="riskReasons">${synthetic.reasons.map((item) => `<span>${escapeHtml(item)}</span>`).join("")}</div>` : ""}
  `;
  const swarmState = result.swarm_state;
  const swarmDecision = result.swarm_decision;
  const actorSelection = result.actor_scope?.selection_evidence || {};
  const actorSelectionBlock = actorSelection.selector ? `
    <section class="decisionSection">
      <h4>Aktör seçimi</h4>
      <div class="previewGrid">
        <div><span>Parametre</span><strong>${escapeHtml(actorSelection.descriptor_label || actorSelection.descriptor || "-")}</strong></div>
        <div><span>Seçilen İHA</span><strong>${escapeHtml(actorSelection.selected_member_id || "-")}</strong></div>
        <div><span>Havuz</span><strong>${escapeHtml(actorPoolLabel(actorSelection.pool_source))}</strong></div>
        <div><span>Skor</span><strong>${Number(actorSelection.score || 0).toFixed(2)}</strong></div>
      </div>
      ${actorSelection.detail ? `<div class="decisionMessage">${escapeHtml(actorSelection.detail)}</div>` : ""}
    </section>
  ` : "";
  const boidMetrics = swarmDecision?.boid_metrics || swarmState?.boid_metrics;
  const boidDecision = boidMetrics ? `
        <div><span>Boid model</span><strong>${escapeHtml(boidMetrics.model ? "Reynolds dağıtık model" : "Dağıtık boid")}</strong></div>
        <div><span>Min ayrışma</span><strong>${Number(boidMetrics.min_separation_m || 0).toFixed(1)} m</strong></div>
        <div><span>Ort. hız</span><strong>${Number(boidMetrics.avg_speed_mps || 0).toFixed(1)} m/sn</strong></div>
        <div><span>Bank limiti</span><strong>${Number(boidMetrics.max_bank_angle_deg || 0).toFixed(0)}°</strong></div>
        <div><span>Öncelik</span><strong>${escapeHtml(humanizeToken(boidMetrics.priority || "-"))}</strong></div>
        <div><span>Karmaşıklık</span><strong>${escapeHtml(boidMetrics.complexity || "-")}</strong></div>
  ` : "";
  const payloadDecision = swarmDecision?.payload_task ? `
        <div><span>Faydalı yük</span><strong>${escapeHtml(payloadTaskLabel(swarmDecision.payload_task))}</strong></div>
        <div><span>İHA</span><strong>${escapeHtml(swarmDecision.affected_member_id || "-")}</strong></div>
        <div><span>Sektör</span><strong>${escapeHtml(swarmDecision.target_sector || "-")}</strong></div>
  ` : "";
  const swarmBlock = swarmState ? `
    <section class="decisionSection">
      <h4>Sürü</h4>
      <div class="previewGrid">
        <div><span>Lider</span><strong>${escapeHtml(swarmState.leader_id || "-")}</strong></div>
        <div><span>Üye</span><strong>${escapeHtml(String(swarmState.size || 0))} İHA</strong></div>
        <div><span>Formasyon</span><strong>${escapeHtml(formationLabel(swarmState.formation?.type))}</strong></div>
        <div><span>Strateji</span><strong>${escapeHtml(leaderStrategyLabel(swarmDecision?.strategy))}</strong></div>
        <div><span>Olay</span><strong>${escapeHtml(eventLabel(swarmDecision?.event?.type))}</strong></div>
        ${boidDecision}
        ${payloadDecision}
      </div>
    </section>
  ` : "";
  const chips = `
    <div class="decisionChips">
      <span>Intent: ${escapeHtml(actionText)}</span>
      <span>Risk: ${escapeHtml(riskLabel(result.risk_level))}</span>
      <span>${requiresConfirmation ? "İki adımlı onay" : "Onaysız uygulanabilir"}</span>
      <span>Güven: %${Math.round((result.intent?.confidence || 0) * 100)}</span>
    </div>
  `;
  const obstacleBlock = obstacleEvidence.length ? `
    <section class="decisionSection obstacleEvidence">
      <h4>Engel doğrulaması</h4>
      ${obstacleEvidence.slice(0, 4).map((item) => `
        <div class="obstacleEvidenceItem">
          <strong>${escapeHtml(item.label)}</strong>
          ${item.address ? `<small>${escapeHtml(item.address)}</small>` : ""}
          <span>${escapeHtml(ruleLabel(item.rule))} · istenen ${Number(item.requested_altitude_m || 0).toFixed(1)} m · gereken ${Number(item.required_altitude_m || 0).toFixed(1)} m</span>
          <em>${escapeHtml(item.recommendation || "Rota/hedef yeniden planlanmalı.")}</em>
        </div>
      `).join("")}
    </section>
  ` : "";
  els.decision.innerHTML = `
    <div class="decisionTop">
      <div>
        <h3 class="decisionTitle">${isPreview ? "Ön İzleme" : escapeHtml(statusLabel(status))}</h3>
        <div class="decisionSubtitle">${escapeHtml(actionText)} · ${escapeHtml(primaryDecision.reason || result.decision_summary || "Güvenlik sözleşmesi değerlendirildi.")}</div>
      </div>
      <span class="riskBadge ${riskClass}">Risk ${escapeHtml(riskLabel(result.risk_level))} · ${riskPercent}%</span>
    </div>
    <div class="decisionBody">
      <div class="riskMeter ${riskClass}" style="--risk-width: ${riskPercent}%"><span></span></div>
      <section class="decisionSection">
        <h4>Karar</h4>
        ${chips}
        <div class="decisionMessage">${escapeHtml(decisionMessageForResult(result))}</div>
        ${safeAlt}
        ${decisionActions}
      </section>
      <section class="decisionSection">
        <h4>Ön İzleme</h4>
        ${previewBlock}
      </section>
      ${actorSelectionBlock}
      ${obstacleBlock}
      ${swarmBlock}
      <section class="decisionSection">
        <h4>Sözleşme bilgisi</h4>
        ${evidence}
        ${certificate}
      </section>
      <div class="rules">${visibleRules}</div>
    </div>
  `;
}

function appendTimeline(result) {
  state.sessionEvents.unshift({ status: result.status, command: logCommandForResult(result) });
  state.sessionEvents = state.sessionEvents.slice(0, 10);
  renderSessionLogs();
}

function addSessionEvent(status, command) {
  state.sessionEvents.unshift({ status, command });
  state.sessionEvents = state.sessionEvents.slice(0, 10);
  renderSessionLogs();
}

function renderSessionLogs() {
  els.logs.innerHTML = state.sessionEvents.length
    ? state.sessionEvents
      .map((item) => `<div><strong>${escapeHtml(statusLabel(item.status))}:</strong> ${escapeHtml(item.command)}</div>`)
      .join("")
    : `<div>Oturum zaman çizelgesi boş. İlk görev değerlendirmesinden sonra olaylar burada görünecek.</div>`;
}

function setOpsTab(tabName) {
  state.activeOpsTab = tabName || "decision";
  els.opsTabs?.forEach((button) => {
    button.classList.toggle("active", button.dataset.opsTab === state.activeOpsTab);
  });
  els.opsPanes?.forEach((pane) => {
    pane.classList.toggle("active", pane.dataset.opsPanel === state.activeOpsTab);
  });
}

function renderOpsPanels() {
  renderOpsDecisionSummary();
  renderCrisisPanel();
  renderTeamHierarchy();
  renderCertificatePanel();
  renderMissionGraph();
  renderBatteryCrisisPanel();
  updateFormationScopeHint();
}

function renderOpsDecisionSummary() {
  if (!els.opsDecisionSummary) return;
  const result = state.previewResult || state.lastResult;
  if (!result) {
    els.opsDecisionSummary.innerHTML = `
      <div class="opsEmpty">Henüz görev değerlendirmesi yok. Komut gönderildiğinde karar, aktör kapsamı ve görev özeti burada görünecek.</div>
    `;
    return;
  }
  const affected = result.actor_scope?.affected_member_ids || [];
  const swarmFormation = result.swarm_state?.formation || state.swarm?.formation || {};
  els.opsDecisionSummary.innerHTML = `
    <div class="opsMetricGrid">
      <div><span>Durum</span><strong>${escapeHtml(statusLabel(result.status))}</strong></div>
      <div><span>Intent</span><strong>${escapeHtml(actionLabelForResult(result, result.intent?.action))}</strong></div>
      <div><span>Aktör</span><strong>${escapeHtml(affected.length ? affected.join(", ") : result.actor_scope?.group_name || "Genel")}</strong></div>
      <div><span>Formasyon</span><strong>${escapeHtml(formationLabel(swarmFormation.type))} · ${Number(swarmFormation.spacing_m || 0).toFixed(0)} m</strong></div>
    </div>
    <div class="opsMessage">${escapeHtml(decisionMessageForResult(result))}</div>
  `;
}

function renderCrisisPanel() {
  if (!els.crisisEventList) return;
  const events = (state.swarm?.events || []).slice(0, 8);
  if (!events.length) {
    els.crisisEventList.innerHTML = `<div class="opsEmpty">Henüz arıza/kriz olayı yok. Üstteki butonlarla kontrollü olay simülasyonu başlatabilirsin.</div>`;
    return;
  }
  els.crisisEventList.innerHTML = events.map((event) => {
    const member = swarmMemberById(event.affected_member_id);
    const handoff = event.leadership_handoff || {};
    const hasHandoff = Boolean(handoff.successor_id || handoff.continuity === "safe_hold");
    const isLeaderEvent = ["leader_loss", "leader_battery_drop"].includes(event.type) || member?.is_leader;
    const returnHome = member && ["returning_home", "safe_hold"].includes(member.role) || ["battery_return_home", "energy_safe_hold"].includes(member?.following_status);
    const newLeader = handoff.successor_id || (isLeaderEvent ? state.swarm?.leader_id || "-" : "Değişmedi");
    const continuity = handoff.continuity === "safe_hold"
      ? `${handoff.group_name || "İlgili ekip"} güvenli beklemede`
      : hasHandoff
        ? `${handoff.group_name || "İlgili ekip"} yeni liderle devam ediyor`
        : isLeaderEvent ? "Yedek liderle devam" : "Göreve devam";
    return `
      <div class="opsItem crisisItem severity-${escapeHtml(event.severity || "medium")}">
        <div>
          <strong>${escapeHtml(eventLabel(event.type))}</strong>
          <span>${escapeHtml(event.detail || "Olay işlendi.")}</span>
        </div>
        <dl>
          <div><dt>Etkilenen</dt><dd>${escapeHtml(event.affected_member_id || "-")}</dd></div>
          <div><dt>Yeni lider</dt><dd>${escapeHtml(newLeader)}</dd></div>
          <div><dt>Takım</dt><dd>${escapeHtml(continuity)}</dd></div>
          <div><dt>Eve dönüş</dt><dd>${returnHome ? "Var" : "Yok"}</dd></div>
        </dl>
      </div>
    `;
  }).join("");
}

function renderTeamHierarchy() {
  if (!els.teamHierarchy) return;
  normalizeSelectedChildGroups();
  renderUpperGroupChoices();
  if (!state.swarmGroups.length) {
    els.teamHierarchy.innerHTML = `<div class="opsEmpty">Kayıtlı alt takım veya üst ekip yok. Önce filo kartlarından en az iki İHA seçip grup oluştur.</div>`;
    return;
  }
  const childLookup = new Map(state.swarmGroups.map((group) => [group.id, group]));
  const upperTeams = state.swarmGroups.filter((group) => (group.child_group_ids || []).length);
  const standalone = state.swarmGroups.filter((group) => !(group.child_group_ids || []).length && !group.parent_group_id);
  const upperMarkup = upperTeams.map((group) => renderTeamNode(group, childLookup)).join("");
  const standaloneMarkup = standalone.map((group) => renderTeamNode(group, childLookup)).join("");
  els.teamHierarchy.innerHTML = `
    ${upperMarkup || ""}
    ${standaloneMarkup || ""}
  ` || `<div class="opsEmpty">Gösterilecek ekip yok.</div>`;
}

function renderTeamNode(group, childLookup) {
  const childIds = group.child_group_ids || [];
  const isUpper = childIds.length > 0;
  const formationText = group.formation ? `${formationLabel(group.formation)} · ${Number(group.spacing_m || 0).toFixed(0)} m` : "Formasyon atanmadı";
  const children = childIds.map((id) => childLookup.get(id)).filter(Boolean);
  return `
    <div class="teamNode ${isUpper ? "upper" : "child"} ${group.id === state.activeSwarmGroupId ? "active" : ""}">
      <div class="teamNodeHead">
        <div>
          <strong>${escapeHtml(group.name)}</strong>
          <span>${isUpper ? "Üst ekip" : group.parent_group_id ? "Alt takım" : "Takım"} · ${escapeHtml(formationText)}</span>
        </div>
        <button type="button" data-swarm-group-apply="${escapeHtml(group.id)}">${group.id === state.activeSwarmGroupId ? "Aktif" : "Seç"}</button>
      </div>
      <div class="teamFacts">
        <span>Koordinatör: ${escapeHtml(group.coordinator_id || "-")}</span>
        <span>Lider: ${escapeHtml(group.leader_id || "-")}</span>
        <span>Üye: ${escapeHtml((group.member_ids || []).join(", "))}</span>
      </div>
      ${children.length ? `
        <div class="childTeamList">
          ${children.map((child) => `
            <div>
              <strong>${escapeHtml(child.name)}</strong>
              <span>Lider ${escapeHtml(child.leader_id || "-")} · ${escapeHtml((child.member_ids || []).join(", "))}</span>
            </div>
          `).join("")}
        </div>
      ` : ""}
    </div>
  `;
}

function renderUpperGroupChoices() {
  if (!els.upperGroupChoices) return;
  const candidates = state.swarmGroups.filter((group) => !(group.child_group_ids || []).length && (group.member_ids || []).length >= 2);
  if (!candidates.length) {
    els.upperGroupChoices.innerHTML = `<div class="opsEmpty">Üst ekip için en az iki kayıtlı alt takım gerekir.</div>`;
    if (els.createUpperGroup) els.createUpperGroup.disabled = true;
    return;
  }
  els.upperGroupChoices.innerHTML = candidates.map((group) => `
    <button type="button" class="${state.selectedChildGroupIds.has(group.id) ? "selected" : ""}" data-child-group-toggle="${escapeHtml(group.id)}">
      <strong>${escapeHtml(group.name)}</strong>
      <span>${escapeHtml(group.leader_id || "-")} · ${(group.member_ids || []).length} İHA</span>
    </button>
  `).join("");
  if (els.createUpperGroup) els.createUpperGroup.disabled = state.busy || state.selectedChildGroupIds.size < 2;
}

function renderCertificatePanel() {
  renderPendingConfirmations();
  renderCertificates();
  renderReplayResult();
}

function renderPendingConfirmations() {
  if (!els.pendingConfirmations) return;
  const items = state.pendingConfirmations || [];
  if (!items.length) {
    els.pendingConfirmations.innerHTML = `<div class="opsEmpty">Bekleyen onay yok.</div>`;
    return;
  }
  els.pendingConfirmations.innerHTML = items.map((item) => `
    <div class="opsItem confirmationItem">
      <div>
        <strong>${escapeHtml(actionLabel(item.intent?.action))}</strong>
        <span>${escapeHtml(compactReason(item.raw_command, 96))}</span>
      </div>
      <div class="inlineActions">
        <button type="button" data-ops-confirm="${escapeHtml(item.id)}">Onayla</button>
        <button type="button" data-ops-cancel="${escapeHtml(item.id)}">İptal</button>
      </div>
    </div>
  `).join("");
}

function renderCertificates() {
  if (!els.certificateList) return;
  const items = state.certificates || [];
  if (!items.length) {
    els.certificateList.innerHTML = `<div class="opsEmpty">Sertifika kaydı yok.</div>`;
    return;
  }
  els.certificateList.innerHTML = items.slice(0, 8).map((item) => `
    <div class="opsItem certificateItem">
      <div>
        <strong>${escapeHtml(item.certificate_id)}</strong>
        <span>${escapeHtml(statusLabel(item.status))} · ${escapeHtml(compactReason(item.command, 76))}</span>
      </div>
      <button type="button" data-replay-id="${escapeAttribute(item.certificate_id)}">Replay</button>
    </div>
  `).join("");
}

function renderReplayResult() {
  if (!els.replayResult) return;
  const id = state.activeReplayId;
  const result = id ? state.replayResults[id] : null;
  if (!result) {
    els.replayResult.innerHTML = "";
    return;
  }
  els.replayResult.innerHTML = `
    <div class="replayBox ${result.match ? "match" : "mismatch"}">
      <strong>${result.match ? "Replay eşleşti" : "Replay eşleşmedi"}</strong>
      <span>${escapeHtml(id)} · kural ${result.rule_match ? "eşleşti" : "farklı"} · telemetri ${result.telemetry_match ? "eşleşti" : "farklı"}</span>
      ${(result.differences || []).length ? `<em>${escapeHtml(result.differences.join(" · "))}</em>` : ""}
    </div>
  `;
}

function renderMissionGraph() {
  if (!els.missionGraph) return;
  const result = state.previewResult || state.lastResult;
  if (!result) {
    els.missionGraph.innerHTML = `<div class="opsEmpty">Görev grafiği için önce komut önizlemesi veya yürütme sonucu gerekir.</div>`;
    return;
  }
  const steps = missionGraphSteps(result);
  if (!steps.length) {
    els.missionGraph.innerHTML = `<div class="opsEmpty">Bu komut tek adımlı; ayrıntılı görev grafiği oluşmadı.</div>`;
    return;
  }
  els.missionGraph.innerHTML = steps.map((step, index) => `
    <div class="missionStep">
      <div class="stepIndex">${index + 1}</div>
      <div>
        <strong>${escapeHtml(actionLabel(step.action))}</strong>
        <span>Aktör: ${escapeHtml(stepActorLabel(step, result))}</span>
        <span>Hedef: ${escapeHtml(stepTargetLabel(step))}</span>
        <span>Payload: ${escapeHtml(payloadTaskLabel(step.payload_task))}</span>
        <em>Hata: ${escapeHtml(step.failure_policy || "Başarısızsa bağlı adımlar durur")} · Rollback: ${escapeHtml(step.rollback_policy || "State korunur")}</em>
      </div>
    </div>
  `).join("");
}

function renderBatteryCrisisPanel() {
  if (!els.batteryCrisisList) return;
  const members = sortedSwarmMembers(swarmMembers());
  if (!members.length) {
    els.batteryCrisisList.innerHTML = `<div class="opsEmpty">Filo batarya bilgisi yok.</div>`;
    return;
  }
  els.batteryCrisisList.innerHTML = members.map((member) => {
    const estimate = estimateReturnBudget(member);
    const crisis = estimate.returnPossible === false
      || estimate.afterReturn <= estimate.criticalReserve
      || estimate.missionUsable < 0;
    const warn = !crisis && (
      estimate.missionUsable < 10
      || estimate.afterReturn < estimate.safeReserve
      || Number(member.battery || 0) < estimate.safeReserve
    );
    const groupRoles = groupRolesForMember(member.id);
    return `
      <div class="batteryRow ${crisis ? "critical" : warn ? "warning" : ""}" title="${escapeHtml(estimate.detail)}">
        <div>
          <strong>${escapeHtml(member.id)}</strong>
          <span>${escapeHtml(groupRoles || memberRoleLabel(member.role))}</span>
        </div>
        <div><span>Batarya</span><b>%${Number(member.battery || 0).toFixed(1)}</b></div>
        <div><span>Eve dönüş gerekir</span><b>%${estimate.returnCost.toFixed(1)}</b></div>
        <div><span>Görev payı</span><b>%${estimate.missionUsable.toFixed(1)}</b></div>
        <div><span>Mesafe</span><b>${estimate.distance.toFixed(0)} m</b></div>
        <div><span>Durum</span><b>${escapeHtml(crisis ? "Eve dönüş" : warn ? "Rezerv uyarısı" : "Yeterli")}</b></div>
      </div>
    `;
  }).join("");
}

function missionGraphSteps(result) {
  const dslSteps = result?.mission_dsl?.steps;
  if (Array.isArray(dslSteps) && dslSteps.length) return dslSteps;
  const intentSteps = result?.intent?.steps;
  if (Array.isArray(intentSteps) && intentSteps.length) return intentSteps;
  return result?.intent ? [result.intent] : [];
}

function stepActorLabel(step, result) {
  const ids = step.target_member_ids || result.actor_scope?.affected_member_ids || [];
  if (ids.length) return ids.join(", ");
  if (step.target_member_id) return step.target_member_id;
  if (result.actor_scope?.group_name) return result.actor_scope.group_name;
  return "Genel";
}

function stepTargetLabel(step) {
  if (step.target_ref) return step.target_ref;
  if (step.x !== null && step.x !== undefined && step.y !== null && step.y !== undefined) {
    return `${Number(step.x).toFixed(1)}, ${Number(step.y).toFixed(1)} · ${Number(step.target_altitude || 0).toFixed(1)} m`;
  }
  if (step.target_altitude !== null && step.target_altitude !== undefined) return `İrtifa ${Number(step.target_altitude).toFixed(1)} m`;
  return "-";
}

function estimateReturnBudget(member) {
  const homeX = Number(state.telemetry?.home_x ?? -156);
  const homeY = Number(state.telemetry?.home_y ?? -42);
  const battery = Number(member.battery || 0);
  const distance = Math.hypot(Number(member.x || 0) - homeX, Number(member.y || 0) - homeY);
  const safeReserve = Number(state.contract?.battery?.rtl_threshold ?? 30);
  const criticalReserve = Number(state.contract?.battery?.critical_land ?? 15);
  const returnCost = 1.0 + distance * 0.01;
  const afterReturn = battery - returnCost;
  const missionUsable = afterReturn - safeReserve;
  const detail = [
    `Eve dönüş maliyeti konuma göre hesaplanır: 1.0 + mesafe(${distance.toFixed(0)} m) × 0.01 = %${returnCost.toFixed(1)}.`,
    `Görev payı = batarya(%${battery.toFixed(1)}) - dönüş maliyeti(%${returnCost.toFixed(1)}) - emniyet rezervi(%${safeReserve.toFixed(1)}).`,
    "Bu değer bataryanın yalnız küçük bir kısmının kullanılacağı anlamına gelmez; dönüş rezervi korunduktan sonra kalan görev payını gösterir.",
  ].join(" ");
  return {
    distance,
    returnCost,
    afterReturn,
    missionUsable,
    safeReserve,
    criticalReserve,
    returnPossible: afterReturn > criticalReserve,
    detail,
  };
}

function groupRolesForMember(memberId) {
  const roles = [];
  for (const group of state.swarmGroups || []) {
    if (!(group.member_ids || []).includes(memberId)) continue;
    if (group.coordinator_id === memberId && (group.child_group_ids || []).length) roles.push(`${group.name} koordinatörü`);
    else if (group.leader_id === memberId) roles.push(`${group.name} lideri`);
  }
  return roles.slice(0, 2).join(" · ");
}

function swarmMemberById(memberId) {
  return (state.swarm?.members || []).find((member) => member.id === memberId) || null;
}

function normalizeSelectedChildGroups() {
  const valid = new Set((state.swarmGroups || []).map((group) => group.id));
  state.selectedChildGroupIds = new Set([...state.selectedChildGroupIds].filter((id) => valid.has(id)));
}

function updateFormationScopeHint() {
  if (!els.formationScopeHint) return;
  const group = activeSwarmGroup();
  const selected = selectedMemberIdsForTask();
  if (group) {
    els.formationScopeHint.textContent = `${group.name} için uygulanacak · ${group.member_ids.length} İHA · lider ${group.coordinator_id || group.leader_id || "-"}`;
  } else if (selected.length >= 2) {
    els.formationScopeHint.textContent = `Geçici seçim için uygulanacak · ${selected.length} İHA · grup lideri ${state.selectionLeaderId || selected[0]}`;
  } else {
    els.formationScopeHint.textContent = "Formasyon için aktif grup veya en az iki seçili İHA gerekli.";
  }
  if (els.formationSpacingValue && els.formationSpacing) {
    els.formationSpacingValue.textContent = `${Number(els.formationSpacing.value || 18).toFixed(0)} m`;
  }
}

async function refreshOperationalData() {
  const [confirmations, certificates, events, groups] = await Promise.all([
    requestJson("/api/confirmations"),
    requestJson("/api/certificates"),
    requestJson("/api/swarm/events"),
    requestJson("/api/swarm/groups"),
  ]);
  state.pendingConfirmations = Array.isArray(confirmations) ? confirmations : [];
  state.certificates = Array.isArray(certificates) ? certificates : [];
  state.swarmGroups = Array.isArray(groups) ? groups : state.swarmGroups;
  if (state.swarm && Array.isArray(events)) {
    state.swarm = { ...state.swarm, events };
  }
  normalizeSwarmGroups(state.swarm?.members || []);
  renderOpsPanels();
}

async function simulateCrisisEvent(eventType) {
  if (!eventType || state.busy) return;
  const selected = selectedMemberIdsForTask();
  const memberId = state.activeTelemetryMemberId || selected[0] || null;
  setBusy(true, `${eventLabel(eventType)} işleniyor`);
  try {
    const payload = await requestJson("/api/swarm/event", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ event_type: eventType, member_id: memberId }),
    });
    animateSwarm(payload.state);
    const accepted = payload.decision?.accepted !== false && payload.decision?.status !== "rejected";
    renderPlainDecision(payload.decision?.reason || `${eventLabel(eventType)} işlendi.`, accepted ? "accepted" : "rejected", {
      title: accepted ? "Kriz olayı işlendi" : "Kriz olayı reddedildi",
      chips: [eventLabel(eventType), payload.decision?.affected_member_id || payload.decision?.leader_id || "Filo"],
    });
    addSessionEvent(accepted ? "accepted" : "rejected", `${eventLabel(eventType)} · ${payload.decision?.affected_member_id || "filo"}`);
    await refreshOperationalData();
  } catch (error) {
    renderPlainDecision(error.message || "Kriz olayı uygulanamadı.", "rejected", {
      title: "Kriz simülasyonu başarısız",
      chips: [eventLabel(eventType)],
    });
  } finally {
    setBusy(false);
    if (state.telemetry) updateTelemetryText(state.telemetry);
  }
}

async function applyFormationControl() {
  if (state.busy) return;
  normalizeSwarmSelection();
  const group = activeSwarmGroup();
  const selected = selectedMemberIdsForTask();
  if (!group && selected.length < 2) {
    renderPlainDecision("Formasyon için aktif grup veya en az iki seçili İHA gerekli.", "rejected", {
      title: "Formasyon uygulanamadı",
      chips: ["Kapsam eksik"],
    });
    return;
  }
  const formation = els.formationType?.value || "v_shape";
  const spacing = Number(els.formationSpacing?.value || 18);
  setBusy(true, "Formasyon uygulanıyor");
  try {
    const payload = await requestJson("/api/swarm/formation", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        group_id: group?.id || null,
        member_ids: group ? [] : selected,
        formation,
        spacing_m: spacing,
        preserve_leader: true,
      }),
    });
    animateSwarm(payload.state);
    const accepted = payload.decision?.accepted !== false && payload.decision?.status !== "rejected";
    renderPlainDecision(payload.decision?.reason || "Formasyon güncellendi.", accepted ? "accepted" : "rejected", {
      title: accepted ? "Formasyon uygulandı" : "Formasyon reddedildi",
      chips: [formationLabel(formation), `${spacing.toFixed(0)} m`, group?.name || `${selected.length} İHA`],
    });
    addSessionEvent(accepted ? "accepted" : "rejected", `${group?.name || "Geçici seçim"} · ${formationLabel(formation)}`);
    await refreshOperationalData();
  } catch (error) {
    renderPlainDecision(error.message || "Formasyon uygulanamadı.", "rejected", {
      title: "Formasyon uygulanamadı",
      chips: [formationLabel(formation)],
    });
  } finally {
    setBusy(false);
    if (state.telemetry) updateTelemetryText(state.telemetry);
  }
}

async function createUpperGroupFromSelection() {
  if (state.busy) return;
  normalizeSelectedChildGroups();
  const childIds = [...state.selectedChildGroupIds];
  if (childIds.length < 2) {
    renderPlainDecision("Üst ekip için en az iki alt takım seç.", "rejected", {
      title: "Üst ekip oluşturulamadı",
      chips: ["Alt takım seçimi"],
    });
    return;
  }
  const children = childIds
    .map((id) => state.swarmGroups.find((group) => group.id === id))
    .filter(Boolean);
  const memberIds = [...new Set(children.flatMap((group) => group.member_ids || []))];
  const coordinator = children.map((group) => group.leader_id).find(Boolean) || memberIds[0] || null;
  const name = sanitizeGroupName(els.upperGroupName?.value) || `Üst Ekip ${state.swarmGroups.filter((group) => (group.child_group_ids || []).length).length + 1}`;
  if (memberIds.length < 2) {
    renderPlainDecision("Seçili alt takımların geçerli İHA üyesi yok.", "rejected", {
      title: "Üst ekip oluşturulamadı",
      chips: ["Üye yok"],
    });
    return;
  }
  setBusy(true, "Üst ekip oluşturuluyor");
  try {
    const group = await requestJson("/api/swarm/groups", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name,
        member_ids: memberIds,
        leader_id: coordinator,
        child_group_ids: childIds,
      }),
    });
    state.swarmGroups = [
      ...state.swarmGroups.filter((item) => item.id !== group.id),
      group,
    ];
    state.activeSwarmGroupId = group.id;
    state.selectedChildGroupIds.clear();
    if (els.upperGroupName) els.upperGroupName.value = "";
    applySwarmGroup(group.id);
    await refreshOperationalData();
    renderPlainDecision(`${group.name} üst ekip olarak oluşturuldu. Koordinatör ${group.coordinator_id || group.leader_id}.`, "accepted", {
      title: "Üst ekip hazır",
      chips: [group.name, `${childIds.length} alt takım`, `Koordinatör ${group.coordinator_id || group.leader_id}`],
    });
  } catch (error) {
    renderPlainDecision(error.message || "Üst ekip oluşturulamadı.", "rejected", {
      title: "Üst ekip oluşturulamadı",
      chips: [name],
    });
  } finally {
    setBusy(false);
    if (state.telemetry) updateTelemetryText(state.telemetry);
  }
}

async function confirmById(confirmationId) {
  if (!confirmationId || state.busy) return;
  state.pendingConfirmationId = confirmationId;
  await confirmPending();
  await refreshOperationalData().catch(() => {});
}

async function cancelById(confirmationId) {
  if (!confirmationId || state.busy) return;
  state.pendingConfirmationId = confirmationId;
  await cancelPending();
  await refreshOperationalData().catch(() => {});
}

async function replayCertificate(certificateId) {
  if (!certificateId || state.busy) return;
  setBusy(true, "Replay çalıştırılıyor");
  try {
    const result = await requestJson(`/api/replay/${encodeURIComponent(certificateId)}`, { method: "POST" });
    state.activeReplayId = certificateId;
    state.replayResults[certificateId] = result;
    renderCertificatePanel();
  } catch (error) {
    renderPlainDecision(error.message || "Replay çalıştırılamadı.", "rejected", {
      title: "Replay hatası",
      chips: [certificateId],
    });
  } finally {
    setBusy(false);
  }
}

async function refresh() {
  const [telemetry, contract, world, swarm, groups] = await Promise.all([
    requestJson("/api/telemetry"),
    requestJson("/api/contract"),
    requestJson("/api/world"),
    requestJson("/api/swarm"),
    requestJson("/api/swarm/groups"),
  ]);
  state.contract = contract;
  state.world = world;
  state.swarm = swarm;
  state.swarmGroups = Array.isArray(groups) ? groups : [];
  restoreSwarmSelectionContext();
  normalizeSwarmGroups(swarm.members || []);
  state.previewSwarm = null;
  sceneState.swarmSignature = "";
  sceneState.previewSwarmSignature = "";
  renderMapInfoPanel();
  if (sceneState.scene && sceneState.noFlyMeshes.length === 0) buildWorldObjects();
  setTelemetryInstant(telemetry);
  renderSwarm(swarm);
  renderSwarmGroups();
  renderSessionLogs();
  await refreshOperationalData();
}

async function resetUiSuiteContext() {
  // Test-only client reset. The scenario runner installs server-side fixture
  // state separately, then uses the normal card controls to establish the
  // actor selection. Reusing the page preserves the real renderer while
  // avoiding hundreds of unnecessary Three.js document recreations.
  window.localStorage.removeItem(SELECTION_STORAGE_KEY);
  window.localStorage.removeItem(GROUPS_STORAGE_KEY);
  state.selectedSwarmMembers = new Set();
  state.selectionLeaderId = null;
  state.activeTelemetryMemberId = null;
  state.activeSwarmGroupId = null;
  state.selectedChildGroupIds.clear();
  state.selectionContextRestored = false;
  state.lastResult = null;
  state.previewResult = null;
  state.previewSwarm = null;
  state.pendingConfirmationId = null;
  state.mapTargets = { A: null, B: null, C: null };
  state.nextMapTargetSlot = "A";
  state.sessionEvents = [];
  state.trail = [];
  sceneState.previewSwarmSignature = "";
  await refreshUiSuiteScenario();
}

async function refreshUiSuiteScenario() {
  // The world and contract are immutable for an isolated Excel case. Reusing
  // them keeps the actual 2D/3D scene mounted while refreshing all mutable
  // mission data that the normal UI renders and submits.
  const [telemetry, swarm, groups] = await Promise.all([
    requestJson("/api/telemetry"),
    requestJson("/api/swarm"),
    requestJson("/api/swarm/groups"),
  ]);
  state.swarm = swarm;
  state.swarmGroups = Array.isArray(groups) ? groups : [];
  restoreSwarmSelectionContext();
  normalizeSwarmGroups(swarm.members || []);
  sceneState.swarmSignature = "";
  setTelemetryInstant(telemetry);
  renderSwarm(swarm);
  renderSwarmGroups();
  renderSessionLogs();
}

async function sendCommand() {
  if (state.busy) return;
  const command = els.command.value.trim();
  if (!command) {
    renderPlainDecision("Görev komutu boş olamaz.", "rejected");
    els.command.focus();
    return;
  }
  renderPlainDecision("Komut ayrıştırılıyor, güvenlik sözleşmesi denetleniyor...");
  state.previewSwarm = null;
  sceneState.previewSwarmSignature = "";
  updatePreviewSwarmScene();
  els.confirmActions.classList.remove("visible");
  setBusy(true, "Görev değerlendiriliyor");
  try {
    const result = await requestJson("/api/command", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(commandContextPayload(command)),
    });
    renderDecision(result);
    animateTelemetry(result.after);
    await refreshOperationalData();
  } catch (error) {
    renderPlainDecision(error.message || "Görev değerlendirilemedi.", "rejected");
  } finally {
    setBusy(false);
    if (state.telemetry) updateTelemetryText(state.telemetry);
  }
}

async function previewCommand() {
  if (state.busy) return;
  const command = els.command.value.trim();
  if (!command) {
    renderPlainDecision("Ön izleme için görev komutu gerekli.", "rejected");
    els.command.focus();
    return;
  }
  renderPlainDecision("Ön izleme hazırlanıyor; state değiştirilmeden rota ve risk hesaplanıyor...");
  setBusy(true, "Ön izleme hazırlanıyor");
  try {
    const result = await requestJson("/api/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(commandContextPayload(command)),
    });
    renderPreview(result);
    await refreshOperationalData();
  } catch (error) {
    renderPlainDecision(error.message || "Ön izleme hazırlanamadı.", "rejected");
  } finally {
    setBusy(false);
    if (state.telemetry) updateTelemetryText(state.telemetry);
  }
}

async function confirmPending() {
  if (!state.pendingConfirmationId || state.busy) return;
  setBusy(true, "Görev yeniden doğrulanıyor");
  try {
    const result = await requestJson(`/api/confirm/${state.pendingConfirmationId}`, { method: "POST" });
    renderDecision(result);
    animateTelemetry(result.after);
    await refreshOperationalData();
  } catch (error) {
    renderPlainDecision(error.message || "Onay uygulanamadı.", "rejected");
    els.confirmActions.classList.remove("visible");
  } finally {
    setBusy(false);
    if (state.telemetry) updateTelemetryText(state.telemetry);
  }
}

async function cancelPending() {
  if (!state.pendingConfirmationId || state.busy) return;
  setBusy(true, "İptal ediliyor");
  try {
    await requestJson(`/api/confirm/${state.pendingConfirmationId}`, { method: "DELETE" });
    state.pendingConfirmationId = null;
    els.confirmActions.classList.remove("visible");
    renderPlainDecision("Bekleyen görev onayı iptal edildi.");
    addSessionEvent("log", "Bekleyen görev onayı iptal edildi");
    await refreshOperationalData();
  } catch (error) {
    renderPlainDecision(error.message || "İptal tamamlanamadı.", "rejected");
  } finally {
    setBusy(false);
    if (state.telemetry) updateTelemetryText(state.telemetry);
  }
}

async function resetSimulation() {
  if (state.busy) return;
  setBusy(true, "Simülasyon sıfırlanıyor");
  try {
    const telemetry = await requestJson("/api/reset", { method: "POST" });
    // /api/reset resets both vehicle and swarm state. Fetching the fresh swarm
    // is essential: otherwise cards and both maps keep rendering stale members.
    const swarm = await requestJson("/api/swarm");
    state.lastResult = null;
    state.previewResult = null;
    state.previewSwarm = null;
    state.pendingConfirmationId = null;
    state.swarm = swarm;
    sceneState.previewSwarmSignature = "";
    sceneState.swarmSignature = "";
    updatePreviewSwarmScene();
    els.confirmActions.classList.remove("visible");
    els.hudRisk.textContent = "Değerlendirme bekleniyor";
    renderPlainDecision("Simülasyon sıfırlandı. Yeni görev değerlendirmesi bekleniyor.");
    state.sessionEvents = [];
    normalizeSwarmSelection();
    normalizeSwarmGroups(swarm.members || []);
    setTelemetryInstant(telemetry);
    renderSwarm(swarm);
    updateSwarmScene();
    drawMap2d();
    renderSwarmGroups();
    renderSessionLogs();
    await refreshOperationalData();
  } catch (error) {
    renderPlainDecision(error.message || "Sıfırlama tamamlanamadı.", "rejected");
  } finally {
    setBusy(false);
    if (state.telemetry) updateTelemetryText(state.telemetry);
  }
}

function animationLoop(now) {
  animationFrameId = null;
  if (document.hidden) return;
  resize3d();
  if (state.animation) {
    const progress = Math.min(1, (now - state.animation.startedAt) / state.animation.duration);
    const eased = 1 - Math.pow(1 - progress, 3);
    state.renderedTelemetry = interpolateTelemetry(state.animation.start, state.animation.end, eased);
    if (progress >= 1) {
      state.renderedTelemetry = { ...state.animation.end };
      state.animation = null;
    }
  }
  if (state.swarmAnimation) {
    const progress = Math.min(1, (now - state.swarmAnimation.startedAt) / state.swarmAnimation.duration);
    const eased = progress < 0.5 ? 2 * progress * progress : 1 - Math.pow(-2 * progress + 2, 2) / 2;
    state.swarm = interpolateSwarmState(state.swarmAnimation.start, state.swarmAnimation.end, eased);
    renderPrimaryMemberTelemetry(state.telemetry);
    if (progress >= 1) {
      state.swarm = cloneSwarmState(state.swarmAnimation.end);
      state.swarmAnimation = null;
      renderPrimaryMemberTelemetry(state.telemetry);
      renderSwarm(state.swarm);
      renderOpsPanels();
    }
  }
  sceneState.droneRotors.forEach((rotor, index) => {
    const speed = state.reduceMotion ? 0.08 : 0.42;
    rotor.rotation.y += index % 2 === 0 ? speed : -speed;
  });
  updateSceneObjects();
  drawMap2d();
  if (sceneState.renderer && sceneState.scene && sceneState.camera) {
    sceneState.renderer.render(sceneState.scene, sceneState.camera);
  }
  if (uiSuiteMode && !state.animation && !state.swarmAnimation) return;
  animationFrameId = requestAnimationFrame(animationLoop);
}

function startAnimationLoop() {
  if (animationFrameId === null && !document.hidden) {
    animationFrameId = requestAnimationFrame(animationLoop);
  }
}

function stopAnimationLoop() {
  if (animationFrameId !== null) {
    cancelAnimationFrame(animationFrameId);
    animationFrameId = null;
  }
}

function interpolateTelemetry(start, end, progress) {
  return {
    ...end,
    x: lerp(start.x, end.x, progress),
    y: lerp(start.y, end.y, progress),
    altitude: lerp(start.altitude, end.altitude, progress),
    home_distance_m: lerp(start.home_distance_m, end.home_distance_m, progress),
    battery: lerp(start.battery, end.battery, progress),
  };
}

function interpolateSwarmState(start, end, progress) {
  if (!start || !end) return end;
  const startMembers = new Map((start.members || []).map((member) => [member.id, member]));
  return {
    ...end,
    members: (end.members || []).map((member) => {
      const previous = startMembers.get(member.id);
      if (!previous) return member;
      return {
        ...member,
        x: lerp(previous.x, member.x, progress),
        y: lerp(previous.y, member.y, progress),
        altitude: lerp(previous.altitude, member.altitude, progress),
        vx: lerp(previous.vx || 0, member.vx || 0, progress),
        vy: lerp(previous.vy || 0, member.vy || 0, progress),
        vz: lerp(previous.vz || 0, member.vz || 0, progress),
        heading_deg: lerp(previous.heading_deg || 0, member.heading_deg || 0, progress),
        bank_angle_deg: lerp(previous.bank_angle_deg || 0, member.bank_angle_deg || 0, progress),
      };
    }),
  };
}

function cloneSwarmState(value) {
  return value ? JSON.parse(JSON.stringify(value)) : value;
}

function lerp(a, b, progress) {
  return Number(a || 0) + (Number(b || 0) - Number(a || 0)) * progress;
}

function bindEvents() {
  els.send.addEventListener("click", sendCommand);
  els.preview.addEventListener("click", previewCommand);
  els.confirmBtn.addEventListener("click", confirmPending);
  els.cancelBtn.addEventListener("click", cancelPending);
  els.reset.addEventListener("click", resetSimulation);
  els.swarmSelectAll?.addEventListener("click", selectAllSwarmMembers);
  els.swarmClearSelection?.addEventListener("click", clearSwarmSelection);
  els.swarmMakeLeader?.addEventListener("click", makeSelectedLeader);
  els.swarmRecordSelected?.addEventListener("click", () => runPayloadForSelection("start_recording"));
  els.swarmPhotoSelected?.addEventListener("click", () => runPayloadForSelection("take_photo"));
  els.swarmCreateGroup?.addEventListener("click", createOrUpdateSwarmGroup);
  els.opsTabs?.forEach((button) => {
    button.addEventListener("click", () => setOpsTab(button.dataset.opsTab));
  });
  els.crisisButtons?.addEventListener("click", (event) => {
    if (!(event.target instanceof Element)) return;
    const button = event.target.closest("[data-crisis-event]");
    if (button) simulateCrisisEvent(button.dataset.crisisEvent);
  });
  els.formationSpacing?.addEventListener("input", updateFormationScopeHint);
  els.applyFormation?.addEventListener("click", applyFormationControl);
  els.createUpperGroup?.addEventListener("click", createUpperGroupFromSelection);
  els.upperGroupChoices?.addEventListener("click", (event) => {
    if (!(event.target instanceof Element)) return;
    const button = event.target.closest("[data-child-group-toggle]");
    if (!button) return;
    const groupId = button.dataset.childGroupToggle;
    if (state.selectedChildGroupIds.has(groupId)) state.selectedChildGroupIds.delete(groupId);
    else state.selectedChildGroupIds.add(groupId);
    renderTeamHierarchy();
  });
  els.pendingConfirmations?.addEventListener("click", (event) => {
    if (!(event.target instanceof Element)) return;
    const confirmButton = event.target.closest("[data-ops-confirm]");
    if (confirmButton) {
      confirmById(confirmButton.dataset.opsConfirm);
      return;
    }
    const cancelButton = event.target.closest("[data-ops-cancel]");
    if (cancelButton) cancelById(cancelButton.dataset.opsCancel);
  });
  els.certificateList?.addEventListener("click", (event) => {
    if (!(event.target instanceof Element)) return;
    const button = event.target.closest("[data-replay-id]");
    if (button) replayCertificate(button.dataset.replayId);
  });
  els.swarmGroupName?.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      createOrUpdateSwarmGroup();
    }
  });
  els.swarmGroupList?.addEventListener("click", (event) => {
    if (!(event.target instanceof Element)) return;
    const applyButton = event.target.closest("[data-swarm-group-apply]");
    if (applyButton) {
      applySwarmGroup(applyButton.dataset.swarmGroupApply);
      return;
    }
    const deleteButton = event.target.closest("[data-swarm-group-delete]");
    if (deleteButton) {
      deleteSwarmGroup(deleteButton.dataset.swarmGroupDelete);
    }
  });
  els.teamHierarchy?.addEventListener("click", (event) => {
    if (!(event.target instanceof Element)) return;
    const applyButton = event.target.closest("[data-swarm-group-apply]");
    if (applyButton) applySwarmGroup(applyButton.dataset.swarmGroupApply);
  });
  els.map2d?.addEventListener("click", setMapTargetFromEvent);
  els.clearMapTargets?.addEventListener("click", clearMapTargets);
  els.mapTargetList?.addEventListener("click", (event) => {
    if (!(event.target instanceof Element)) return;
    const button = event.target.closest("[data-map-command]");
    if (!button) return;
    appendMapCommand(button.dataset.mapCommand || "");
  });
  els.command.addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") sendCommand();
  });
  document.querySelectorAll("[data-command]").forEach((button) => {
    button.addEventListener("click", () => {
      els.command.value = button.dataset.command;
      els.command.focus();
      setMobileTab("command");
    });
  });
  els.mobileTabs.forEach((button) => {
    button.addEventListener("click", () => setMobileTab(button.dataset.mobileTab));
  });
  els.swarmMembers.addEventListener("click", (event) => {
    if (!(event.target instanceof Element)) return;
    const groupLeaderButton = event.target.closest("[data-member-group-leader]");
    if (groupLeaderButton) {
      setSelectionLeader(groupLeaderButton.dataset.memberGroupLeader);
      return;
    }
    const selectButton = event.target.closest("[data-member-select]");
    if (selectButton) {
      toggleSwarmMemberSelection(selectButton.dataset.memberSelect);
      return;
    }
    const leaderButton = event.target.closest("[data-member-leader]");
    if (leaderButton) {
      makeMemberLeader(leaderButton.dataset.memberLeader);
      return;
    }
    const memberCard = event.target.closest("[data-member-card]");
    if (memberCard) {
      toggleSwarmMemberSelection(memberCard.dataset.memberCard);
    }
  });
  els.decision.addEventListener("click", (event) => {
    if (!(event.target instanceof Element)) return;
    const safeButton = event.target.closest("[data-safe-command]");
    if (safeButton) {
      els.command.value = safeButton.dataset.safeCommand;
      setMobileTab("command");
      els.command.focus();
      return;
    }
    const actionButton = event.target.closest("[data-decision-action]");
    if (!actionButton) return;
    if (actionButton.dataset.decisionAction === "confirm") confirmPending();
    if (actionButton.dataset.decisionAction === "cancel") cancelPending();
  });
  window.addEventListener("resize", () => {
    resize3d();
    drawMap2d();
  });
  window.matchMedia("(prefers-reduced-motion: reduce)").addEventListener("change", (event) => {
    state.reduceMotion = event.matches;
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) stopAnimationLoop();
    else startAnimationLoop();
  });
}

initScene();
if (uiSuiteMode) {
  window.__ihaUiSuite = { reset: resetUiSuiteContext };
}
loadSwarmGroups();
bindEvents();
refresh()
  .then(startAnimationLoop)
  .catch((error) => {
    setConnection(false);
    renderPlainDecision(`Arayüz başlatılamadı: ${error.message || error}`, "rejected");
  });
