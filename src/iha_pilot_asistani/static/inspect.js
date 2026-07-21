import * as THREE from "./vendor/three.module.min.js";

const view = location.pathname.includes("/2d") ? "2d" : "3d";
const els = {
  title: document.getElementById("viewTitle"),
  kind: document.getElementById("viewKind"),
  open2d: document.getElementById("open2d"),
  open3d: document.getElementById("open3d"),
  stage2d: document.getElementById("stage2d"),
  stage3d: document.getElementById("stage3d"),
  scene3d: document.getElementById("inspectScene3d"),
  map2d: document.getElementById("inspectMap2d"),
  memberTitle: document.getElementById("inspectMemberTitle"),
  memberId: document.getElementById("inspectMemberId"),
  memberRole: document.getElementById("inspectMemberRole"),
  memberPosition: document.getElementById("inspectMemberPosition"),
  memberBattery: document.getElementById("inspectMemberBattery"),
  memberNetwork: document.getElementById("inspectMemberNetwork"),
  memberMotion: document.getElementById("inspectMemberMotion"),
  memberTarget: document.getElementById("inspectMemberTarget"),
  memberPayload: document.getElementById("inspectMemberPayload"),
  contextLine: document.getElementById("inspectContextLine"),
  stageStatuses: [...document.querySelectorAll("[data-stage-status]")],
  nameList: document.getElementById("inspectNameList"),
};

const state = {
  world: null,
  telemetry: null,
  swarm: null,
  taskGroups: [],
  displayedSwarm: null,
  nameIndex: null,
  selection: { selected_member_ids: [], selection_leader_id: null, active_member_id: null, active_group_id: null, updated_at: null },
  transition: null,
};

const sceneState = {
  scene: null,
  camera: null,
  renderer: null,
  staticGroup: null,
  swarmGroup: null,
  controls: {
    target: new THREE.Vector3(0, 0, 0),
    yaw: -0.62,
    pitch: 0.58,
    distance: 560,
    minDistance: 90,
    maxDistance: 860,
    dragging: false,
    mode: "rotate",
    pointerId: null,
    lastX: 0,
    lastY: 0,
    preset: "iso",
  },
};

const ctx = els.map2d.getContext("2d");
let mapLabelBoxes = [];
let pageIsLeaving = false;
const SELECTION_STORAGE_KEY = "iha.swarmSelection";

init();

async function init() {
  els.stage2d.classList.toggle("active", view === "2d");
  els.stage3d.classList.toggle("active", view === "3d");
  els.open2d.classList.toggle("active", view === "2d");
  els.open3d.classList.toggle("active", view === "3d");
  els.title.textContent = view === "3d" ? "3B Saha İncelemesi" : "2B Taktik Harita İncelemesi";
  els.kind.textContent = "Canlı ilçe sahası";

  const payload = await fetchSnapshot();
  state.world = payload.world;
  state.nameIndex = payload.name_index || buildNameIndex(payload.world);
  state.telemetry = payload.telemetry;
  state.swarm = payload.swarm;
  state.taskGroups = payload.task_groups || [];
  state.selection = readSelectionContext();
  state.displayedSwarm = clone(payload.swarm);
  updateHud();
  renderNameInfo();

  if (view === "3d") {
    init3d();
    buildStatic3d();
  }
  render();
  window.addEventListener("resize", render);
  window.addEventListener("pagehide", () => {
    pageIsLeaving = true;
  });
  setInterval(refresh, 650);
  requestAnimationFrame(animationLoop);
}

async function fetchSnapshot() {
  const response = await fetch(`/api/inspect/${view}?t=${Date.now()}`, { cache: "no-store" });
  if (!response.ok) {
    throw new Error("İnceleme snapshot alınamadı.");
  }
  return response.json();
}

async function refresh() {
  try {
    const payload = await fetchSnapshot();
    state.world = payload.world;
    state.nameIndex = payload.name_index || buildNameIndex(payload.world);
    state.telemetry = payload.telemetry;
    state.taskGroups = payload.task_groups || [];
    state.selection = readSelectionContext();
    startSwarmTransition(payload.swarm);
    updateHud();
    renderNameInfo();
  } catch (error) {
    if (pageIsLeaving || document.visibilityState === "hidden" || String(error?.message || "").includes("Failed to fetch")) {
      return;
    }
    console.error(error);
  }
}

function startSwarmTransition(nextSwarm) {
  const from = state.displayedSwarm || state.swarm || nextSwarm;
  state.swarm = nextSwarm;
  state.transition = {
    from: clone(from),
    to: clone(nextSwarm),
    startedAt: performance.now(),
    duration: swarmTransitionDuration(from, nextSwarm),
  };
}

function swarmTransitionDuration(from, to) {
  const fromMembers = new Map((from?.members || []).map((member) => [member.id, member]));
  let longestMs = 850;
  (to?.members || []).forEach((member) => {
    const start = fromMembers.get(member.id);
    if (!start) return;
    const distance = Math.hypot(
      Number(member.x || 0) - Number(start.x || 0),
      Number(member.y || 0) - Number(start.y || 0),
      Number(member.altitude || 0) - Number(start.altitude || 0),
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

function animationLoop(now) {
  if (state.transition) {
    const t = Math.min(1, (now - state.transition.startedAt) / state.transition.duration);
    state.displayedSwarm = interpolateSwarm(state.transition.from, state.transition.to, ease(t));
    if (t >= 1) {
      state.displayedSwarm = clone(state.transition.to);
      state.transition = null;
    }
  }
  render();
  requestAnimationFrame(animationLoop);
}

function render() {
  if (!state.world) return;
  if (view === "3d") {
    render3d();
  } else {
    render2d();
  }
}

function init3d() {
  sceneState.scene = new THREE.Scene();
  sceneState.scene.background = new THREE.Color(0x0b1116);
  sceneState.camera = new THREE.PerspectiveCamera(46, 1, 1, 1200);
  sceneState.camera.position.set(0, 250, 330);
  sceneState.camera.lookAt(0, 0, 0);
  sceneState.renderer = new THREE.WebGLRenderer({ antialias: true });
  sceneState.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  sceneState.renderer.setSize(els.scene3d.clientWidth, els.scene3d.clientHeight);
  els.scene3d.appendChild(sceneState.renderer.domElement);
  sceneState.staticGroup = new THREE.Group();
  sceneState.swarmGroup = new THREE.Group();
  sceneState.scene.add(sceneState.staticGroup, sceneState.swarmGroup);
  sceneState.scene.add(new THREE.AmbientLight(0xdde8ef, 0.76));
  const sun = new THREE.DirectionalLight(0xffffff, 0.72);
  sun.position.set(-90, 180, 80);
  sceneState.scene.add(sun);
  setupOrbitControls();
  setCameraPreset("iso");
}

function createLabel3d(text, color = "#e7eef3") {
  const canvas = document.createElement("canvas");
  canvas.width = 320;
  canvas.height = 72;
  const labelCtx = canvas.getContext("2d");
  labelCtx.clearRect(0, 0, canvas.width, canvas.height);
  labelCtx.fillStyle = "rgba(11, 17, 22, 0.78)";
  roundRect(labelCtx, 8, 10, 304, 48, 8);
  labelCtx.fill();
  labelCtx.strokeStyle = "rgba(231, 238, 243, 0.24)";
  labelCtx.lineWidth = 2;
  labelCtx.stroke();
  labelCtx.font = "900 23px Inter, system-ui, sans-serif";
  labelCtx.textAlign = "center";
  labelCtx.textBaseline = "middle";
  labelCtx.fillStyle = color;
  labelCtx.fillText(compactCanvasLabel(labelCtx, text, 250), 160, 34);
  const texture = new THREE.CanvasTexture(canvas);
  texture.needsUpdate = true;
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: texture, transparent: true, depthTest: false }));
  sprite.scale.set(34, 7.6, 1);
  sprite.renderOrder = 20;
  return sprite;
}

function compactCanvasLabel(context, text, maxWidth) {
  const value = String(text || "");
  if (context.measureText(value).width <= maxWidth) return value;
  let clipped = value;
  while (clipped.length > 4 && context.measureText(`${clipped}…`).width > maxWidth) {
    clipped = clipped.slice(0, -1);
  }
  return `${clipped}…`;
}

function buildStatic3d() {
  const bounds = state.world.bounds;
  const width = bounds.max_x - bounds.min_x;
  const depth = bounds.max_y - bounds.min_y;
  const ground = new THREE.Mesh(
    new THREE.PlaneGeometry(width, depth, 32, 32),
    new THREE.MeshStandardMaterial({ color: 0x172127, roughness: 0.92, metalness: 0.02 })
  );
  ground.rotation.x = -Math.PI / 2;
  sceneState.staticGroup.add(ground);

  for (const road of state.world.research_layers?.road_segments || []) {
    const points = road.points || [road.from, road.to];
    for (let index = 1; index < points.length; index += 1) {
      const a = points[index - 1];
      const b = points[index];
      const dx = b[0] - a[0];
      const dy = b[1] - a[1];
      const length = Math.hypot(dx, dy);
      const mesh = new THREE.Mesh(
        new THREE.PlaneGeometry(length, road.width_m || 5),
        new THREE.MeshBasicMaterial({ color: 0x41515a, transparent: true, opacity: 0.92 })
      );
      mesh.rotation.x = -Math.PI / 2;
      mesh.rotation.z = -Math.atan2(dy, dx);
      mesh.position.set((a[0] + b[0]) / 2, 0.05, -(a[1] + b[1]) / 2);
      sceneState.staticGroup.add(mesh);
    }
  }
  for (const road of (state.world.research_layers?.road_segments || []).filter(shouldLabelRoad).slice(0, 8)) {
    const points = road.points || [road.from, road.to];
    const middle = points[Math.floor((points.length - 1) / 2)] || [0, 0];
    const label = createLabel3d(road.display_label || road.name || road.label || "Yol", "#e7eef3");
    label.position.set(middle[0], 4, -middle[1]);
    sceneState.staticGroup.add(label);
  }

  const terrainZones = Array.isArray(state.world.research_layers?.terrain_zones)
    ? state.world.research_layers.terrain_zones
    : Array.isArray(state.world.terrain)
      ? state.world.terrain
      : [];
  for (const zone of terrainZones) {
    if (zone.points?.length >= 3) {
      const shape = new THREE.Shape(zone.points.map((point) => new THREE.Vector2(point[0], point[1])));
      const mesh = new THREE.Mesh(
        new THREE.ShapeGeometry(shape),
        new THREE.MeshBasicMaterial({ color: 0x315d43, transparent: true, opacity: 0.20, side: THREE.DoubleSide })
      );
      mesh.rotation.x = -Math.PI / 2;
      mesh.position.y = 0.08;
      sceneState.staticGroup.add(mesh);
    } else if (zone.center && zone.radius) {
      const color = zone.type === "park" ? 0x315d43 : zone.type === "water" ? 0x245c6e : 0x263b30;
      const mesh = new THREE.Mesh(
        new THREE.CircleGeometry(zone.radius, 48),
        new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.22 })
      );
      mesh.rotation.x = -Math.PI / 2;
      mesh.position.set(zone.center[0], 0.08, -zone.center[1]);
      sceneState.staticGroup.add(mesh);
    }
    const point = terrainCenter3d(zone);
    if (point) {
      const label = createLabel3d(zone.label || terrainTypeLabel(zone.type), "#9ee6b6");
      label.position.set(point[0], 7, -point[1]);
      sceneState.staticGroup.add(label);
    }
  }

  for (const zone of state.world.research_layers?.sensitive_zones || state.world.no_fly_zones || []) {
    const center = zone.center || [zone.x || 0, zone.y || 0];
    const radius = zone.radius || zone.radius_m || 20;
    const mesh = new THREE.Mesh(
      new THREE.CircleGeometry(radius, 64),
      new THREE.MeshBasicMaterial({ color: 0xcc6a5d, transparent: true, opacity: 0.22 })
    );
    mesh.rotation.x = -Math.PI / 2;
    mesh.position.set(center[0], 0.12, -center[1]);
    sceneState.staticGroup.add(mesh);
  }

  for (const building of state.world.research_layers?.buildings || []) {
    const height = building.height_m || building.height || 10;
    const mesh = new THREE.Mesh(
      new THREE.BoxGeometry(building.width || 8, height, building.depth || 8),
      new THREE.MeshStandardMaterial({ color: building.sensitive ? 0xa85b55 : building.category === "commercial" ? 0x8b7040 : 0x6d7c80, roughness: 0.86 })
    );
    mesh.position.set(building.x, height / 2, -building.y);
    mesh.rotation.y = THREE.MathUtils.degToRad(building.rotation_deg || 0);
    sceneState.staticGroup.add(mesh);
    if (isImportantBuilding(building)) {
      const label = createLabel3d(building.display_label || building.name || building.label || "Bina", "#ffe4a6");
      label.position.set(building.x, height + 5, -building.y);
      sceneState.staticGroup.add(label);
    }
  }

  for (const cluster of state.world.research_layers?.tree_clusters || []) {
    for (const tree of cluster.trees || []) {
      const trunk = new THREE.Mesh(
        new THREE.CylinderGeometry(0.35, 0.45, tree.height * 0.42, 8),
        new THREE.MeshStandardMaterial({ color: 0x6b5532 })
      );
      trunk.position.set(tree.x, (tree.height * 0.42) / 2, -tree.y);
      const crown = new THREE.Mesh(
        new THREE.SphereGeometry(tree.crown_radius || 1.6, 12, 8),
        new THREE.MeshStandardMaterial({ color: 0x3f7d55 })
      );
      crown.position.set(tree.x, tree.height * 0.62, -tree.y);
      sceneState.staticGroup.add(trunk, crown);
    }
  }
}

function render3d() {
  const rect = els.scene3d.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  sceneState.camera.aspect = rect.width / rect.height;
  sceneState.camera.updateProjectionMatrix();
  sceneState.renderer.setSize(rect.width, rect.height);
  updateCameraFromOrbit();
  renderSwarm3d();
  sceneState.renderer.render(sceneState.scene, sceneState.camera);
}

function setupOrbitControls() {
  const canvas = sceneState.renderer.domElement;
  canvas.addEventListener("contextmenu", (event) => event.preventDefault());
  canvas.addEventListener("pointerdown", handleOrbitPointerDown);
  canvas.addEventListener("pointermove", handleOrbitPointerMove);
  canvas.addEventListener("pointerup", handleOrbitPointerUp);
  canvas.addEventListener("pointercancel", handleOrbitPointerUp);
  canvas.addEventListener("lostpointercapture", handleOrbitPointerUp);
  canvas.addEventListener("wheel", handleOrbitWheel, { passive: false });
  canvas.addEventListener("dblclick", () => setCameraPreset("iso"));
  document.querySelectorAll("[data-camera-preset]").forEach((button) => {
    button.addEventListener("click", () => setCameraPreset(button.dataset.cameraPreset));
  });
}

function handleOrbitPointerDown(event) {
  if (!sceneState.controls || !sceneState.renderer) return;
  event.preventDefault();
  const controls = sceneState.controls;
  controls.dragging = true;
  controls.pointerId = event.pointerId;
  controls.lastX = event.clientX;
  controls.lastY = event.clientY;
  controls.mode = event.button === 2 || event.shiftKey ? "pan" : "rotate";
  try {
    sceneState.renderer.domElement.setPointerCapture(event.pointerId);
  } catch {
    // Synthetic pointer events used in smoke checks may not have an active pointer.
  }
  els.scene3d.classList.add("isDragging");
}

function handleOrbitPointerMove(event) {
  const controls = sceneState.controls;
  if (!controls.dragging || controls.pointerId !== event.pointerId) return;
  event.preventDefault();
  const dx = event.clientX - controls.lastX;
  const dy = event.clientY - controls.lastY;
  controls.lastX = event.clientX;
  controls.lastY = event.clientY;
  controls.preset = "free";
  if (controls.mode === "pan") {
    panCameraTarget(dx, dy);
  } else {
    controls.yaw -= dx * 0.006;
    controls.pitch = clamp(controls.pitch + dy * 0.004, 0.16, 1.42);
  }
  syncOrbitButtons();
}

function handleOrbitPointerUp(event) {
  const controls = sceneState.controls;
  if (!controls.dragging || controls.pointerId !== event.pointerId) return;
  controls.dragging = false;
  controls.pointerId = null;
  els.scene3d.classList.remove("isDragging");
  try {
    sceneState.renderer?.domElement.releasePointerCapture(event.pointerId);
  } catch {
    // Pointer capture may already be released by the browser.
  }
}

function handleOrbitWheel(event) {
  const controls = sceneState.controls;
  if (!controls) return;
  event.preventDefault();
  controls.distance = clamp(controls.distance * Math.exp(event.deltaY * 0.0012), controls.minDistance, controls.maxDistance);
  controls.preset = "free";
  syncOrbitButtons();
}

function panCameraTarget(dx, dy) {
  const controls = sceneState.controls;
  const scale = controls.distance / 520;
  const right = new THREE.Vector3(Math.cos(controls.yaw), 0, -Math.sin(controls.yaw));
  const forward = new THREE.Vector3(Math.sin(controls.yaw), 0, Math.cos(controls.yaw));
  controls.target.addScaledVector(right, -dx * scale);
  controls.target.addScaledVector(forward, dy * scale);
  clampCameraTarget();
}

function updateCameraFromOrbit() {
  const controls = sceneState.controls;
  const horizontal = controls.distance * Math.cos(controls.pitch);
  sceneState.camera.position.set(
    controls.target.x + Math.sin(controls.yaw) * horizontal,
    controls.target.y + Math.sin(controls.pitch) * controls.distance,
    controls.target.z + Math.cos(controls.yaw) * horizontal,
  );
  sceneState.camera.lookAt(controls.target);
}

function setCameraPreset(preset) {
  const controls = sceneState.controls;
  if (!controls) return;
  const center = worldCenter3d();
  controls.target.copy(center);
  controls.preset = preset || "iso";
  if (preset === "top") {
    controls.yaw = 0;
    controls.pitch = 1.42;
    controls.distance = 640;
  } else if (preset === "side") {
    controls.yaw = Math.PI / 2;
    controls.pitch = 0.42;
    controls.distance = 560;
  } else if (preset === "drone" && focusCameraOnActiveMember()) {
    // focusCameraOnActiveMember updates the orbit values.
  } else {
    controls.preset = preset === "reset" || preset === "drone" ? "iso" : (preset || "iso");
    controls.yaw = -0.62;
    controls.pitch = 0.58;
    controls.distance = 560;
  }
  clampCameraTarget();
  syncOrbitButtons();
}

function focusCameraOnActiveMember() {
  const controls = sceneState.controls;
  const swarm = state.displayedSwarm || state.swarm;
  const members = visibleMembers(swarm);
  const preferredId = state.selection.active_member_id || state.selection.selection_leader_id || visibleLeaderId(swarm, members);
  const member = members.find((item) => item.id === preferredId) || members[0];
  if (!member) return false;
  controls.target.set(member.x, Math.max(0, Number(member.altitude || 0) * 0.35), -member.y);
  controls.yaw = THREE.MathUtils.degToRad(Number(member.heading_deg || 0)) - 0.72;
  controls.pitch = 0.48;
  controls.distance = 150;
  controls.preset = "drone";
  return true;
}

function worldCenter3d() {
  const bounds = state.world?.bounds;
  if (!bounds) return new THREE.Vector3(0, 0, 0);
  return new THREE.Vector3(
    (Number(bounds.min_x || 0) + Number(bounds.max_x || 0)) / 2,
    0,
    -((Number(bounds.min_y || 0) + Number(bounds.max_y || 0)) / 2),
  );
}

function clampCameraTarget() {
  const controls = sceneState.controls;
  const bounds = state.world?.bounds;
  if (!bounds) return;
  const margin = 110;
  controls.target.x = clamp(controls.target.x, Number(bounds.min_x || -240) - margin, Number(bounds.max_x || 240) + margin);
  controls.target.z = clamp(controls.target.z, -Number(bounds.max_y || 240) - margin, -Number(bounds.min_y || -240) + margin);
  controls.target.y = clamp(controls.target.y, 0, 80);
}

function syncOrbitButtons() {
  const preset = sceneState.controls?.preset;
  document.querySelectorAll("[data-camera-preset]").forEach((button) => {
    button.classList.toggle("active", button.dataset.cameraPreset === preset);
  });
}

function clamp(value, min, max) {
  return Math.max(min, Math.min(max, value));
}

function renderSwarm3d() {
  sceneState.swarmGroup.clear();
  const swarm = state.displayedSwarm || state.swarm;
  const members = visibleMembers(swarm);
  const leaderId = visibleLeaderId(swarm, members);
  const leader = members.find((member) => member.id === leaderId);
  for (const member of members) {
    if (leader && member.id !== leader.id) {
      const geometry = new THREE.BufferGeometry().setFromPoints([
        new THREE.Vector3(leader.x, Math.max(leader.altitude, 2), -leader.y),
        new THREE.Vector3(member.x, Math.max(member.altitude, 2), -member.y),
      ]);
      const link = new THREE.Line(geometry, new THREE.LineBasicMaterial({ color: 0x8b75c6, transparent: true, opacity: 0.42 }));
      sceneState.swarmGroup.add(link);
    }
  }
  for (const member of members) {
    const isLeader = member.id === leaderId;
    const body = new THREE.Mesh(
      new THREE.ConeGeometry(isLeader ? 2.9 : 2.1, isLeader ? 7.5 : 5.8, 4),
      new THREE.MeshStandardMaterial({ color: isLeader ? 0x53c6d6 : 0xd89b38, roughness: 0.45 })
    );
    body.rotation.x = Math.PI / 2;
    body.rotation.z = -THREE.MathUtils.degToRad(member.heading_deg || 0);
    body.position.set(member.x, Math.max(member.altitude, 1.8), -member.y);
    sceneState.swarmGroup.add(body);
  }
}

function render2d() {
  const rect = els.map2d.getBoundingClientRect();
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  els.map2d.width = Math.max(1, Math.floor(rect.width * dpr));
  els.map2d.height = Math.max(1, Math.floor(rect.height * dpr));
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, rect.width, rect.height);
  ctx.fillStyle = "#101820";
  ctx.fillRect(0, 0, rect.width, rect.height);
  mapLabelBoxes = [];
  drawGrid(rect);

  for (const zone of state.world.research_layers?.terrain_zones || []) {
    drawTerrain2d(zone, rect);
  }

  for (const road of state.world.research_layers?.road_segments || []) {
    const points = road.points || [road.from, road.to];
    ctx.beginPath();
    points.forEach((point, index) => {
      const p = mapPoint(point[0], point[1], rect);
      if (index === 0) ctx.moveTo(p.x, p.y);
      else ctx.lineTo(p.x, p.y);
    });
    ctx.lineWidth = Math.max(2, (road.width_m || 5) * mapScale(rect));
    ctx.strokeStyle = "#60727a";
    ctx.stroke();
  }

  for (const building of state.world.research_layers?.buildings || []) {
    const p = mapPoint(building.x, building.y, rect);
    const scale = mapScale(rect);
    ctx.save();
    ctx.translate(p.x, p.y);
    ctx.rotate(-THREE.MathUtils.degToRad(building.rotation_deg || 0));
    ctx.fillStyle = building.sensitive ? "rgba(204, 106, 93, 0.74)" : "rgba(132, 151, 153, 0.72)";
    ctx.fillRect(-(building.width || 8) * scale / 2, -(building.depth || 8) * scale / 2, (building.width || 8) * scale, (building.depth || 8) * scale);
    ctx.restore();
  }

  for (const zone of state.world.research_layers?.sensitive_zones || []) {
    const center = mapPoint(zone.center[0], zone.center[1], rect);
    ctx.beginPath();
    ctx.arc(center.x, center.y, zone.radius * mapScale(rect), 0, Math.PI * 2);
    ctx.strokeStyle = "rgba(204, 106, 93, 0.78)";
    ctx.lineWidth = 2;
    ctx.stroke();
  }
  drawInspectLabels(rect);

  const swarm = state.displayedSwarm || state.swarm;
  const members = visibleMembers(swarm);
  const leaderId = visibleLeaderId(swarm, members);
  for (const member of members) {
    const p = mapPoint(member.x, member.y, rect);
    const isLeader = member.id === leaderId;
    ctx.beginPath();
    ctx.arc(p.x, p.y, isLeader ? 7 : 5, 0, Math.PI * 2);
    ctx.fillStyle = isLeader ? "#53c6d6" : "#d89b38";
    ctx.fill();
    ctx.strokeStyle = "#0b1116";
    ctx.lineWidth = 2;
    ctx.stroke();
  }
}

function drawTerrain2d(zone, rect) {
  if (zone.points?.length >= 3) {
    ctx.beginPath();
    zone.points.forEach((point, index) => {
      const p = mapPoint(point[0], point[1], rect);
      if (index === 0) ctx.moveTo(p.x, p.y);
      else ctx.lineTo(p.x, p.y);
    });
    ctx.closePath();
    ctx.fillStyle = terrainFill(zone.type);
    ctx.strokeStyle = "rgba(109, 185, 138, 0.28)";
    ctx.lineWidth = 1;
    ctx.fill();
    ctx.stroke();
    return;
  }
  if (!zone.center || !zone.radius) return;
  const center = mapPoint(zone.center[0], zone.center[1], rect);
  ctx.beginPath();
  ctx.arc(center.x, center.y, zone.radius * mapScale(rect), 0, Math.PI * 2);
  ctx.fillStyle = terrainFill(zone.type);
  ctx.strokeStyle = "rgba(109, 185, 138, 0.24)";
  ctx.lineWidth = 1;
  ctx.fill();
  ctx.stroke();
}

function drawInspectLabels(rect) {
  const layers = state.world.research_layers || {};
  for (const zone of (layers.terrain_zones || []).slice(0, 7)) {
    const point = terrainLabelPoint(zone, rect);
    if (point) drawMapLabel(zone.label || terrainTypeLabel(zone.type), point.x + 5, point.y - 5, "#9ee6b6", { maxWidth: 116 });
  }
  for (const road of (layers.road_segments || []).filter(shouldLabelRoad).slice(0, 9)) {
    const point = roadLabelPoint(road.points || [road.from, road.to], rect);
    drawMapLabel(road.display_label || road.name || road.label || "Yol", point.x + 5, point.y - 5, "#e7eef3", { maxWidth: 128 });
  }
  for (const building of (layers.buildings || []).filter(isImportantBuilding).slice(0, 10)) {
    const point = mapPoint(building.x, building.y, rect);
    drawMapLabel(building.display_label || building.name || building.label || "Bina", point.x + 5, point.y - 6, "#ffe4a6", { maxWidth: 124 });
  }
}

function drawGrid(rect) {
  ctx.strokeStyle = "rgba(83, 198, 214, 0.09)";
  ctx.lineWidth = 1;
  for (let x = 0; x < rect.width; x += 32) {
    ctx.beginPath();
    ctx.moveTo(x, 0);
    ctx.lineTo(x, rect.height);
    ctx.stroke();
  }
  for (let y = 0; y < rect.height; y += 32) {
    ctx.beginPath();
    ctx.moveTo(0, y);
    ctx.lineTo(rect.width, y);
    ctx.stroke();
  }
}

function mapPoint(x, y, rect) {
  const bounds = state.world.bounds;
  const scale = mapScale(rect);
  const worldWidth = (bounds.max_x - bounds.min_x) * scale;
  const worldHeight = (bounds.max_y - bounds.min_y) * scale;
  const offsetX = (rect.width - worldWidth) / 2;
  const offsetY = (rect.height - worldHeight) / 2;
  return {
    x: offsetX + (x - bounds.min_x) * scale,
    y: offsetY + (bounds.max_y - y) * scale,
  };
}

function mapScale(rect) {
  const bounds = state.world.bounds;
  const pad = 32;
  return Math.min((rect.width - pad * 2) / (bounds.max_x - bounds.min_x), (rect.height - pad * 2) / (bounds.max_y - bounds.min_y));
}

function readSelectionContext() {
  try {
    const payload = JSON.parse(localStorage.getItem(SELECTION_STORAGE_KEY) || "{}");
    return {
      selected_member_ids: Array.isArray(payload.selected_member_ids) ? payload.selected_member_ids : [],
      selection_leader_id: payload.selection_leader_id || null,
      active_member_id: payload.active_member_id || null,
      active_group_id: payload.active_group_id || null,
      updated_at: payload.updated_at || null,
    };
  } catch (_error) {
    return { selected_member_ids: [], selection_leader_id: null, active_member_id: null, active_group_id: null, updated_at: null };
  }
}

function visibleMembers(swarm = state.swarm) {
  const members = swarm?.members || [];
  const selected = new Set(state.selection?.selected_member_ids || []);
  if (!selected.size) return members;
  return members.filter((member) => selected.has(member.id));
}

function visibleLeaderId(swarm = state.swarm, members = visibleMembers(swarm)) {
  const selectedLeader = state.selection?.selection_leader_id;
  if (selectedLeader && members.some((member) => member.id === selectedLeader)) return selectedLeader;
  if (members.some((member) => member.id === swarm?.leader_id)) return swarm.leader_id;
  return members[0]?.id || swarm?.leader_id || "-";
}

function activeInspectMember(swarm = state.swarm, members = visibleMembers(swarm)) {
  if (!members.length) return null;
  const activeId = state.selection?.active_member_id;
  if (activeId) {
    const active = members.find((member) => member.id === activeId);
    if (active) return active;
  }
  const leaderId = visibleLeaderId(swarm, members);
  return members.find((member) => member.id === leaderId) || members[0] || null;
}

function updateHud() {
  const swarm = state.swarm;
  const visible = visibleMembers(swarm);
  const selectedCount = state.selection?.selected_member_ids?.length || 0;
  const activeGroup = state.taskGroups.find((group) => group.id === state.selection?.active_group_id);
  const member = activeInspectMember(swarm, visible);
  if (!member) return;
  const payload = member.payload || {};
  const activeGroupText = activeGroup
    ? `${activeGroup.name} · ${activeGroup.member_ids.length} İHA`
    : (selectedCount ? "Geçici seçim" : "Tüm filo");
  const leaderId = visibleLeaderId(swarm, visible);
  const visibleText = selectedCount ? `${visible.length}/${swarm?.members?.length || 0}` : String(swarm?.size || swarm?.members?.length || 0);
  els.memberTitle.textContent = `${member.id} Telemetrisi`;
  els.memberId.textContent = member.id || "-";
  els.memberRole.textContent = `${member.is_leader ? "Ana lider" : memberRoleLabel(member.role)} · ${followingStatusLabel(member.following_status)}`;
  els.memberPosition.textContent = memberPositionLabel(member);
  els.memberBattery.textContent = `%${Number(member.battery || 0).toFixed(1)}`;
  els.memberNetwork.textContent = Number(member.communication_quality || 0).toFixed(2);
  els.memberMotion.textContent = `${memberSpeedLabel(member)} · yatış ${Number(member.bank_angle_deg || 0).toFixed(0)}°`;
  els.memberTarget.textContent = memberTargetLabel(member);
  els.memberPayload.textContent = payloadIsActive(payload)
    ? `${payloadTaskLabel(payload.active_task)} · ${payloadModeLabel(payload.camera?.mode || payload.coverage?.mode)}`
    : `${capabilityListLabel(payload.capabilities || [])} hazır`;
  const contextText = `Görünen ${visibleText} · ${activeGroupText} · Lider ${leaderId} · ${new Date().toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit", second: "2-digit" })}`;
  els.contextLine.textContent = contextText;
  els.stageStatuses.forEach((element) => {
    element.textContent = contextText;
  });
}

function memberPositionLabel(member) {
  return `${Number(member?.x || 0).toFixed(1)}, ${Number(member?.y || 0).toFixed(1)}, ${Number(member?.altitude || 0).toFixed(1)} m`;
}

function memberTargetLabel(member) {
  const hasTarget = member?.target_x !== null && member?.target_x !== undefined && member?.target_y !== null && member?.target_y !== undefined;
  return hasTarget
    ? `${Number(member.target_x || 0).toFixed(1)}, ${Number(member.target_y || 0).toFixed(1)}`
    : "Yok";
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
  }[value] || humanizeToken(value);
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
  }[value] || humanizeToken(value);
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
    solo_detached: "Yalnız görev",
  }[value] || humanizeToken(value);
}

function memberSpeedLabel(member) {
  const speed = Math.hypot(Number(member.vx || 0), Number(member.vy || 0), Number(member.vz || 0));
  return `${speed.toFixed(1)} m/sn`;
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

function renderNameInfo() {
  const index = state.nameIndex || buildNameIndex(state.world);
  if (!els.nameList) return;
  els.nameList.innerHTML = [
    nameGroup("Sokak / yol", index.roads),
    nameGroup("Bina", index.buildings),
    nameGroup("Yeşil alan", index.terrain),
  ].join("");
}

function nameGroup(title, items = []) {
  const visible = items.slice(0, 8);
  if (!visible.length) return "";
  return `
    <div class="inspectNameGroup">
      <h3>${escapeHtml(title)}</h3>
      ${visible.map((item) => `<div><strong>${escapeHtml(item.name)}</strong><span>${escapeHtml(item.meta || "")}</span></div>`).join("")}
    </div>
  `;
}

function buildNameIndex(world) {
  const layers = world?.research_layers || {};
  return {
    terrain: (layers.terrain_zones || [])
      .filter((zone) => ["park", "forest", "wood", "grass", "meadow", "water"].includes(String(zone.type || "")))
      .map((zone) => ({ name: zone.label || zone.name || "Yeşil alan", meta: terrainTypeLabel(zone.type) })),
    roads: (layers.road_segments || [])
      .filter(shouldLabelRoad)
      .map((road) => ({ name: road.display_label || road.name || road.label || "Yol", meta: roadClassLabel(road.class) })),
    buildings: (layers.buildings || [])
      .filter(isImportantBuilding)
      .map((building) => ({ name: building.display_label || building.name || building.label || "Bina", meta: building.address || building.function_label || building.category || "" })),
  };
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#039;",
  }[char]));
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

function shouldLabelRoad(road) {
  return ["arterial", "secondary", "collector"].includes(String(road.class || ""));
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

function terrainFill(type) {
  return {
    park: "rgba(109, 185, 138, 0.24)",
    forest: "rgba(109, 185, 138, 0.17)",
    wood: "rgba(109, 185, 138, 0.15)",
    grass: "rgba(109, 185, 138, 0.13)",
    meadow: "rgba(109, 185, 138, 0.12)",
    water: "rgba(83, 198, 214, 0.16)",
  }[type] || "rgba(109, 185, 138, 0.10)";
}

function terrainLabelPoint(zone, rect) {
  if (zone.center) return mapPoint(zone.center[0], zone.center[1], rect);
  if (!zone.points?.length) return null;
  const sum = zone.points.reduce((acc, point) => [acc[0] + Number(point[0] || 0), acc[1] + Number(point[1] || 0)], [0, 0]);
  return mapPoint(sum[0] / zone.points.length, sum[1] / zone.points.length, rect);
}

function terrainCenter3d(zone) {
  if (zone.center) return zone.center;
  if (!zone.points?.length) return null;
  const sum = zone.points.reduce((acc, point) => [acc[0] + Number(point[0] || 0), acc[1] + Number(point[1] || 0)], [0, 0]);
  return [sum[0] / zone.points.length, sum[1] / zone.points.length];
}

function roadLabelPoint(points, rect) {
  const clean = (points || []).filter(Boolean);
  const middle = clean[Math.floor((clean.length - 1) / 2)] || [0, 0];
  return mapPoint(Number(middle[0] || 0), Number(middle[1] || 0), rect);
}

function drawMapLabel(text, x, y, color, options = {}) {
  const fontSize = Number(options.fontSize || 10);
  ctx.font = `800 ${fontSize}px Inter, system-ui, sans-serif`;
  const label = compactLabel(text, options.maxWidth || 112);
  const padX = 6;
  const padY = 4;
  const width = ctx.measureText(label).width + padX * 2;
  const height = fontSize + padY * 2;
  const box = { x: x - padX, y: y - fontSize - padY, width, height };
  if (mapLabelBoxes.some((item) => boxesOverlap(item, box))) return false;
  mapLabelBoxes.push(box);
  ctx.fillStyle = "rgba(11, 17, 22, 0.76)";
  ctx.strokeStyle = "rgba(231, 238, 243, 0.18)";
  ctx.lineWidth = 1;
  roundRect(ctx, box.x, box.y, width, height, 5);
  ctx.fill();
  ctx.stroke();
  ctx.fillStyle = color || "#e7eef3";
  ctx.fillText(label, x, y);
  return true;
}

function compactLabel(text, maxWidth) {
  const value = String(text || "");
  if (ctx.measureText(value).width <= maxWidth) return value;
  let clipped = value;
  while (clipped.length > 4 && ctx.measureText(`${clipped}…`).width > maxWidth) {
    clipped = clipped.slice(0, -1);
  }
  return `${clipped}…`;
}

function boxesOverlap(a, b) {
  return !(a.x + a.width + 4 < b.x || b.x + b.width + 4 < a.x || a.y + a.height + 4 < b.y || b.y + b.height + 4 < a.y);
}

function roundRect(context, x, y, width, height, radius) {
  const r = Math.min(radius, width / 2, height / 2);
  context.beginPath();
  context.moveTo(x + r, y);
  context.arcTo(x + width, y, x + width, y + height, r);
  context.arcTo(x + width, y + height, x, y + height, r);
  context.arcTo(x, y + height, x, y, r);
  context.arcTo(x, y, x + width, y, r);
  context.closePath();
}

function interpolateSwarm(from, to, t) {
  if (!from || !to) return to;
  const fromMembers = new Map((from.members || []).map((member) => [member.id, member]));
  return {
    ...to,
    members: (to.members || []).map((member) => {
      const start = fromMembers.get(member.id);
      if (!start) return member;
      return {
        ...member,
        x: lerp(start.x, member.x, t),
        y: lerp(start.y, member.y, t),
        altitude: lerp(start.altitude, member.altitude, t),
        heading_deg: lerp(start.heading_deg || 0, member.heading_deg || 0, t),
        bank_angle_deg: lerp(start.bank_angle_deg || 0, member.bank_angle_deg || 0, t),
      };
    }),
  };
}

function ease(t) {
  return t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
}

function lerp(a, b, t) {
  return Number(a || 0) + (Number(b || 0) - Number(a || 0)) * t;
}

function clone(value) {
  return value ? JSON.parse(JSON.stringify(value)) : value;
}
