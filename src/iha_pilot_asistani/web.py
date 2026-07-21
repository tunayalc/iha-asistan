from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .agent import ConfirmationError, PilotAssistant
from .certificates import contract_fingerprint
from .config import AppConfig, load_config
from .contract import SafetyContract, available_contract_profiles, diff_contract_profiles
from .defaults import DEFAULT_HOME_LABEL, DEFAULT_HOME_X, DEFAULT_HOME_Y
from .mission_analysis import summarize_route_with_decisions
from .models import Action, CommandIntent, CommandRequest, RouteAnalyzeRequest, SwarmState
from .osm_world import DEFAULT_PROFILE as DEFAULT_OSM_PROFILE
from .osm_world import build_runtime_osm_world, load_cached_osm_world
from .parser import ParserError, build_parser
from .replay import replay_certificate
from .scenarios import scenario_pool_summary
from .task_groups import group_context_hash


STATIC_DIR = Path(__file__).with_name("static")
INDEX_FILE = STATIC_DIR / "index.html"
INSPECT_FILE = STATIC_DIR / "inspect.html"
MIN_BUILDING_CLEARANCE_M = 4.0
COMPACT_WORLD_PROFILE = "compact_district"
COMPACT_WORLD_RADIUS_M = 240
OPERATION_CLEAR_ZONE = {
    "id": "operation-clear-zone",
    "label": "Kenar Operasyon Plazası",
    "center": [DEFAULT_HOME_X, DEFAULT_HOME_Y],
    "radius_m": 16.0,
    "road_clearance_m": 8.0,
    "tree_clearance_m": 8.0,
    "pad_clearance_m": 8.0,
}
TREE_BUILDING_CLEARANCE_M = 3.0
TREE_ROAD_CLEARANCE_M = 2.5
TREE_PAD_CLEARANCE_M = 4.0
TREE_LANDMARK_CLEARANCE_M = 3.0
TREE_PLACEMENT_MARGIN_M = 0.15
TREE_TERRAIN_EDGE_CLEARANCE_M = 3.0
TREE_CROWN_SPACING_M = 0.75
GREEN_BUILDING_CLEARANCE_M = 6.0
GREEN_ROAD_CLEARANCE_M = 4.0
GREEN_PAD_CLEARANCE_M = 8.0
FORBIDDEN_PUBLIC_NAME_TOKENS = (
    "A101",
    "Migros",
    "Şok",
    "Gölbaşı",
    "Y=",
    "X=",
    "Bina 01",
    "Konut 04",
    "İş yeri 04",
)
ROAD_NAME_BANKS: dict[str, list[str]] = {
    "arterial": ["Meydan Caddesi", "Ufuk Caddesi"],
    "secondary": ["Kuzey Aksı Bulvarı", "Güney Aksı Bulvarı"],
    "collector": ["Servis Bağlantı Caddesi", "Koru Bağlantı Caddesi"],
    "residential": [
        "Çınar Sokak",
        "Koru Sokak",
        "Poyraz Sokak",
        "Ihlamur Sokak",
        "Defne Sokak",
        "Menekşe Sokak",
        "Sedir Sokak",
        "Akasya Sokak",
        "Söğüt Sokak",
        "Kardelen Sokak",
        "Yasemin Sokak",
        "Kavak Sokak",
    ],
    "service": ["Bakım Yolu", "Lojistik Servis Yolu", "Çevre Servis Yolu", "Atölye Servis Yolu"],
}
BUILDING_NAME_STEMS = [
    "Çınar",
    "Koru",
    "Poyraz",
    "Ihlamur",
    "Defne",
    "Sedir",
    "Akasya",
    "Menekşe",
    "Kardelen",
    "Yasemin",
]
BUILDING_FUNCTION_LABELS = {
    "apartment": "Konut",
    "detached_house": "Konut",
    "row_house": "Konut",
    "garden_house": "Konut",
    "commercial": "Ticari birim",
    "warehouse": "Servis ve depo",
    "education": "Eğitim",
    "medical": "Sağlık",
    "civic": "Kamu hizmeti",
}
SPECIAL_BUILDING_NAMES = {
    "bld-operations-hangar": "Operasyon Hazırlık Binası",
    "bld-school-main": "Eğitim Yerleşkesi",
    "bld-kindergarten": "Kreş Birimi",
    "bld-clinic": "Klinik Birimi",
    "bld-health-center": "Sağlık Birimi",
    "bld-municipal": "Kamu Hizmet Binası",
    "bld-library": "Semt Kütüphanesi",
}
COMMERCIAL_BUILDING_NAMES = ["Meydan İş Hanı", "Ufuk Ofis", "Semt Çarşı Birimi", "Koru Ofis", "Merkez İşlik"]
SERVICE_BUILDING_NAMES = ["Servis Atölyesi", "Bakım Deposu", "Lojistik Birim", "Teknik Servis Birimi"]
CITY_LAYOUTS: list[dict[str, Any]] = [
    {
        "district": "cbd",
        "label": "Merkez İş Bölgesi",
        "origin": (-74, -62),
        "cols": 8,
        "rows": 7,
        "step": (22, 20),
        "size": (9.8, 13.8, 8.8, 12.8),
        "height": (26, 72),
        "category": "mixed_highrise",
        "angle_deg": -7,
        "min_gap_m": 5.0,
    },
    {
        "district": "apartment_north",
        "label": "Kuzey Apartman Kuşağı",
        "origin": (-166, 138),
        "cols": 15,
        "rows": 6,
        "step": (20, 21),
        "size": (9.0, 13.2, 9.2, 13.4),
        "height": (16, 38),
        "category": "apartment",
        "angle_deg": 11,
        "min_gap_m": 6.0,
    },
    {
        "district": "apartment_east",
        "label": "Doğu Apartman Kuşağı",
        "origin": (142, -128),
        "cols": 9,
        "rows": 11,
        "step": (20, 20),
        "size": (8.8, 13.0, 8.8, 13.0),
        "height": (15, 34),
        "category": "apartment",
        "angle_deg": -14,
        "min_gap_m": 6.0,
    },
    {
        "district": "residential_west",
        "label": "Batı Müstakil Ev Mahallesi",
        "origin": (-312, -166),
        "cols": 13,
        "rows": 7,
        "step": (22, 21),
        "size": (6.0, 9.0, 6.0, 9.0),
        "height": (5, 9),
        "category": "detached_house",
        "angle_deg": 18,
        "min_gap_m": 10.0,
    },
    {
        "district": "residential_south",
        "label": "Güney Konut Dokusu",
        "origin": (-112, -292),
        "cols": 12,
        "rows": 6,
        "step": (22, 21),
        "size": (6.2, 9.4, 6.2, 9.4),
        "height": (5, 11),
        "category": "row_house",
        "angle_deg": -9,
        "min_gap_m": 10.0,
    },
    {
        "district": "garden_residential",
        "label": "Bahçeli Ev Adaları",
        "origin": (-306, 78),
        "cols": 7,
        "rows": 6,
        "step": (25, 24),
        "size": (6.4, 9.6, 6.4, 9.6),
        "height": (5, 10),
        "category": "garden_house",
        "angle_deg": 24,
        "min_gap_m": 13.0,
    },
    {
        "district": "civic_campus",
        "label": "Kamu Kampüsü",
        "origin": (-154, 30),
        "cols": 6,
        "rows": 5,
        "step": (23, 22),
        "size": (11.0, 16.0, 10.0, 15.0),
        "height": (10, 26),
        "category": "civic",
        "angle_deg": -4,
        "min_gap_m": 7.0,
    },
    {
        "district": "hospital_quarter",
        "label": "Sağlık Yerleşkesi",
        "origin": (74, 68),
        "cols": 5,
        "rows": 4,
        "step": (22, 22),
        "size": (10.0, 15.0, 9.5, 14.5),
        "height": (12, 30),
        "category": "medical",
        "angle_deg": 8,
        "min_gap_m": 8.0,
    },
    {
        "district": "school_quarter",
        "label": "Eğitim Yerleşkesi",
        "origin": (-158, -104),
        "cols": 5,
        "rows": 4,
        "step": (21, 21),
        "size": (9.0, 14.0, 8.5, 13.5),
        "height": (8, 20),
        "category": "education",
        "angle_deg": -12,
        "min_gap_m": 8.0,
    },
    {
        "district": "industrial_east",
        "label": "Doğu Sanayi Parselleri",
        "origin": (150, 104),
        "cols": 8,
        "rows": 7,
        "step": (24, 23),
        "size": (14.0, 20.0, 12.5, 18.5),
        "height": (10, 28),
        "category": "industrial",
        "angle_deg": 16,
        "min_gap_m": 7.0,
    },
    {
        "district": "logistics_south",
        "label": "Güney Lojistik Depoları",
        "origin": (142, -278),
        "cols": 8,
        "rows": 5,
        "step": (25, 23),
        "size": (15.0, 21.0, 13.5, 19.5),
        "height": (9, 24),
        "category": "warehouse",
        "angle_deg": -18,
        "min_gap_m": 8.0,
    },
]

CITY_DISTRICTS: list[dict[str, Any]] = [
    {"id": "district-cbd", "district": "cbd", "label": "Merkez İş Bölgesi", "center": [3, -2], "radius": 92, "land_use": "karma yüksek kat"},
    {"id": "district-apartment-north", "district": "apartment_north", "label": "Kuzey Apartman Kuşağı", "center": [-26, 190], "radius": 146, "land_use": "apartman"},
    {"id": "district-apartment-east", "district": "apartment_east", "label": "Doğu Apartman Kuşağı", "center": [222, -28], "radius": 132, "land_use": "apartman"},
    {"id": "district-residential-west", "district": "residential_west", "label": "Batı Müstakil Ev Mahallesi", "center": [-180, -103], "radius": 150, "land_use": "müstakil ev"},
    {"id": "district-residential-south", "district": "residential_south", "label": "Güney Konut Dokusu", "center": [9, -240], "radius": 134, "land_use": "sıra ev"},
    {"id": "district-garden-residential", "district": "garden_residential", "label": "Bahçeli Ev Adaları", "center": [-231, 138], "radius": 102, "land_use": "bahçeli konut"},
    {"id": "district-civic-campus", "district": "civic_campus", "label": "Kamu Kampüsü", "center": [-96, 74], "radius": 76, "land_use": "kamu"},
    {"id": "district-hospital-quarter", "district": "hospital_quarter", "label": "Sağlık Yerleşkesi", "center": [118, 101], "radius": 64, "land_use": "sağlık"},
    {"id": "district-school-quarter", "district": "school_quarter", "label": "Eğitim Yerleşkesi", "center": [-116, -72], "radius": 62, "land_use": "eğitim"},
    {"id": "district-industrial-east", "district": "industrial_east", "label": "Doğu Sanayi Parselleri", "center": [234, 173], "radius": 132, "land_use": "sanayi"},
    {"id": "district-logistics-south", "district": "logistics_south", "label": "Güney Lojistik Depoları", "center": [230, -232], "radius": 112, "land_use": "lojistik"},
]


def create_app(config: AppConfig | None = None, parser_mode: str | None = None) -> FastAPI:
    selected_config = config or load_config()
    selected_parser_mode = parser_mode or selected_config.default_parser
    assistant = PilotAssistant(selected_config, build_parser(selected_parser_mode, selected_config))
    app = FastAPI(title="İHA Pilot Asistanı", version="0.3.0")
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return INDEX_FILE.read_text(encoding="utf-8")

    @app.get("/inspect/{view}", response_class=HTMLResponse)
    def inspect_page(view: str) -> str:
        if view not in {"2d", "3d"}:
            raise HTTPException(status_code=404, detail="İnceleme görünümü bulunamadı.")
        return INSPECT_FILE.read_text(encoding="utf-8")

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> RedirectResponse:
        return RedirectResponse(url="/static/favicon.svg")

    @app.get("/health")
    def health() -> dict:
        return {
            "ok": True,
            "parser": selected_parser_mode,
            "world": selected_config.world_mode,
            "swarm": selected_config.swarm_profile,
        }

    @app.get("/api/telemetry")
    def telemetry() -> dict:
        return assistant.telemetry().model_dump(mode="json")

    @app.get("/api/contract")
    def contract() -> dict:
        payload = assistant.safety.contract.model_dump(mode="json")
        payload["hash"] = contract_fingerprint(assistant.safety.contract)
        return payload

    @app.get("/api/contracts/profiles")
    def contract_profiles() -> list[dict]:
        return available_contract_profiles()

    @app.get("/api/contracts/diff")
    def contract_diff(
        from_profile: str = Query("strict_demo", alias="from"),
        to_profile: str = Query("relaxed_demo", alias="to"),
    ) -> dict:
        return diff_contract_profiles(from_profile, to_profile)

    @app.get("/api/world")
    def world() -> dict:
        return _world_model(assistant.safety.contract, selected_config)

    @app.get("/api/swarm")
    def swarm() -> dict:
        return assistant.swarm_state().model_dump(mode="json")

    @app.get("/api/swarm/groups")
    def swarm_groups() -> list[dict]:
        return [_task_group_payload(group) for group in assistant.list_task_groups()]

    @app.post("/api/swarm/groups")
    def swarm_group_create(payload: dict[str, Any] | None = None) -> dict:
        body = payload or {}
        try:
            group = assistant.upsert_task_group(
                name=str(body.get("name") or ""),
                member_ids=[str(item) for item in body.get("member_ids", [])],
                leader_id=body.get("leader_id"),
                child_group_ids=[str(item) for item in body.get("child_group_ids", [])],
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _task_group_payload(group)

    @app.put("/api/swarm/groups/{group_id}")
    def swarm_group_update(group_id: str, payload: dict[str, Any] | None = None) -> dict:
        body = payload or {}
        if assistant.get_task_group(group_id) is None:
            raise HTTPException(status_code=404, detail="Görev grubu bulunamadı.")
        try:
            group = assistant.upsert_task_group(
                name=str(body.get("name") or ""),
                member_ids=[str(item) for item in body.get("member_ids", [])],
                leader_id=body.get("leader_id"),
                group_id=group_id,
                child_group_ids=[str(item) for item in body.get("child_group_ids", [])],
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _task_group_payload(group)

    @app.delete("/api/swarm/groups/{group_id}")
    def swarm_group_delete(group_id: str) -> dict:
        return {"deleted": assistant.delete_task_group(group_id)}

    @app.get("/api/inspect/{view}")
    def inspect_snapshot(view: str) -> dict:
        if view not in {"2d", "3d"}:
            raise HTTPException(status_code=404, detail="İnceleme görünümü bulunamadı.")
        world_payload = _world_model(assistant.safety.contract, selected_config)
        return {
            "view": view,
            "world": world_payload,
            "name_index": _inspect_name_index(world_payload),
            "telemetry": assistant.telemetry().model_dump(mode="json"),
            "swarm": assistant.swarm_state().model_dump(mode="json"),
            "task_groups": [_task_group_payload(group) for group in assistant.list_task_groups()],
        }

    @app.post("/api/swarm/reset")
    def swarm_reset(payload: dict[str, Any] | None = None) -> dict:
        size = (payload or {}).get("size")
        return assistant.reset_swarm(size=int(size) if size is not None else None).model_dump(mode="json")

    @app.post("/api/e2e/fixture")
    def e2e_fixture(payload: dict[str, Any] | None = None) -> dict:
        """Install an isolated scenario fixture for browser evaluation only.

        This endpoint is deliberately disabled in normal runs. It creates no
        public project capability; it only makes the Excel precondition
        reproducible before the actual command is entered through the UI.
        """
        if not selected_config.e2e_mode:
            raise HTTPException(status_code=404, detail="E2E fixture endpointi kapalı.")
        body = payload or {}
        serialized_state = body.get("swarm_state")
        if isinstance(serialized_state, dict):
            try:
                state = SwarmState.model_validate(serialized_state)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"Geçersiz E2E sürü state'i: {exc}") from exc
        else:
            state = assistant.reset_swarm(size=int(body.get("size") or selected_config.swarm_size))
            updates = body.get("members") or {}
            for member in state.members:
                values = updates.get(member.id, {}) if isinstance(updates, dict) else {}
                if not isinstance(values, dict):
                    continue
                for field in ("battery", "x", "y", "altitude", "role", "health_status", "fault_type", "fault_detail", "following_status"):
                    if field in values:
                        setattr(member, field, values[field])
        assistant.swarm.commit_projected(state)
        # Replace the full E2E group snapshot in one atomic write. Deleting
        # groups one by one creates avoidable intermediate states and writes.
        assistant.task_groups.save([])
        groups: list[dict[str, Any]] = []
        for group in body.get("groups", []) or []:
            if not isinstance(group, dict):
                continue
            try:
                item = assistant.upsert_task_group(
                    name=str(group.get("name") or "E2E Grup"),
                    member_ids=[str(value) for value in group.get("member_ids", [])],
                    leader_id=group.get("leader_id"),
                    group_id=group.get("id"),
                    child_group_ids=[str(value) for value in group.get("child_group_ids", [])],
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            groups.append(_task_group_payload(item))
        return {
            "ok": True,
            "state": assistant.swarm_state().model_dump(mode="json"),
            "groups": groups,
            "active_group_id": body.get("active_group_id"),
            "active_group_name": body.get("active_group_name"),
            "selected_member_ids": body.get("selected_member_ids", []),
        }

    @app.post("/api/swarm/leader")
    def swarm_leader(payload: dict[str, Any] | None = None) -> dict:
        body = payload or {}
        try:
            state, decision = assistant.set_swarm_leader(
                leader_id=body.get("leader_id"),
                strategy=body.get("strategy"),
                target_x=body.get("target_x"),
                target_y=body.get("target_y"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"state": state.model_dump(mode="json"), "decision": decision.model_dump(mode="json")}

    @app.post("/api/swarm/formation")
    def swarm_formation(payload: dict[str, Any] | None = None) -> dict:
        body = payload or {}
        formation = body.get("formation")
        if not formation:
            raise HTTPException(status_code=400, detail="Formasyon tipi gerekli.")
        try:
            state, decision = assistant.set_swarm_formation(
                formation=str(formation),
                spacing_m=float(body["spacing_m"]) if body.get("spacing_m") is not None else None,
                member_ids=[str(item) for item in body.get("member_ids", [])],
                group_id=body.get("group_id"),
                preserve_leader=bool(body.get("preserve_leader", True)),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"state": state.model_dump(mode="json"), "decision": decision.model_dump(mode="json")}

    @app.post("/api/swarm/event")
    def swarm_event(payload: dict[str, Any] | None = None) -> dict:
        body = payload or {}
        try:
            state, decision = assistant.trigger_swarm_event(
                body.get("event_type"),
                member_id=str(body["member_id"]) if body.get("member_id") else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"state": state.model_dump(mode="json"), "decision": decision.model_dump(mode="json")}

    @app.get("/api/swarm/events")
    def swarm_events() -> list[dict]:
        return [event.model_dump(mode="json") for event in assistant.swarm_events()]

    @app.post("/api/swarm/payload")
    def swarm_payload(payload: dict[str, Any] | None = None) -> dict:
        body = payload or {}
        task = body.get("task")
        if not task:
            raise HTTPException(status_code=400, detail="Payload görevi için task alanı gerekli.")
        try:
            state, decision = assistant.run_swarm_payload(
                task=task,
                member_id=body.get("member_id"),
                sector=body.get("sector"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"state": state.model_dump(mode="json"), "decision": decision.model_dump(mode="json")}

    @app.post("/api/swarm/payload/batch")
    def swarm_payload_batch(payload: dict[str, Any] | None = None) -> dict:
        body = payload or {}
        task = body.get("task")
        if not task:
            raise HTTPException(status_code=400, detail="Payload batch için task alanı gerekli.")
        try:
            state, decision, decisions = assistant.run_swarm_payload_batch(
                task=task,
                member_ids=[str(item) for item in body.get("member_ids", [])],
                sector=body.get("sector"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "state": state.model_dump(mode="json"),
            "decision": decision.model_dump(mode="json"),
            "decisions": [item.model_dump(mode="json") for item in decisions],
        }

    @app.get("/api/swarm/media")
    def swarm_media() -> list[dict]:
        media: list[dict[str, Any]] = []
        for member in assistant.swarm_state().members:
            for item in member.payload.media_log:
                media.append({"member_id": member.id, **item})
        return media[:50]

    @app.post("/api/reset")
    def reset() -> dict:
        return assistant.reset().model_dump(mode="json")

    @app.get("/api/logs")
    def logs(limit: int = 50) -> list[dict]:
        selected_limit = max(1, min(limit, 200))
        return assistant.logger.tail(selected_limit)

    @app.get("/api/confirmations")
    def confirmations() -> list[dict]:
        return [
            {
                "id": item.id,
                "raw_command": item.raw_command,
                "intent": item.intent.model_dump(mode="json"),
                "created_at": item.created_at,
                "expires_at": item.expires_at,
                "context": item.context,
            }
            for item in assistant.list_confirmations()
        ]

    @app.get("/api/certificates")
    def certificates(limit: int = 20) -> list[dict]:
        selected_limit = max(1, min(limit, 100))
        directory = assistant.config.certificate_dir
        if not directory.exists():
            return []
        files = sorted(directory.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True)
        items: list[dict] = []
        for path in files[:selected_limit]:
            payload = _read_certificate(path)
            items.append(
                {
                    "certificate_id": path.stem,
                    "path": str(path),
                    "generated_at": payload.get("generated_at"),
                    "status": payload.get("command", {}).get("status"),
                    "risk_level": payload.get("risk", {}).get("level"),
                    "command": payload.get("command", {}).get("raw"),
                }
            )
        return items

    @app.get("/api/certificates/{certificate_id}")
    def certificate(certificate_id: str) -> dict:
        path = _certificate_path(assistant.config.certificate_dir, certificate_id)
        if not path.exists():
            raise HTTPException(status_code=404, detail="Sertifika bulunamadı.")
        return _read_certificate(path)

    @app.post("/api/replay/{certificate_id}")
    def replay(certificate_id: str) -> dict:
        path = _certificate_path(assistant.config.certificate_dir, certificate_id)
        if not path.exists():
            raise HTTPException(status_code=404, detail="Sertifika bulunamadı.")
        return replay_certificate(_read_certificate(path), active_contract=assistant.safety.contract).model_dump(mode="json")

    @app.post("/api/route/analyze")
    def route_analyze(request: RouteAnalyzeRequest) -> dict:
        telemetry = assistant.telemetry()
        start = telemetry.model_copy(deep=True)
        if request.from_x is not None:
            start.x = request.from_x
        if request.from_y is not None:
            start.y = request.from_y
        intent = CommandIntent(
            action=Action.GO_TO,
            x=request.x,
            y=request.y,
            target_altitude=request.altitude,
            route_policy=request.route_policy,
            target_ref=request.target_ref,
            confidence=1.0,
            reason="API rota/engel analizi isteği.",
        )
        decision = assistant.safety.evaluate(intent, start, skip_confirmation=True)
        route_summary = summarize_route_with_decisions(intent, start, [decision])
        return {
            "intent": intent.model_dump(mode="json"),
            "decision": decision.model_dump(mode="json"),
            "route_summary": route_summary.model_dump(mode="json"),
            "from": {"x": start.x, "y": start.y, "altitude": start.altitude},
            "to": {"x": request.x, "y": request.y, "altitude": request.altitude},
        }

    @app.get("/api/eval/scenario-pool")
    def eval_scenario_pool() -> dict:
        return scenario_pool_summary()

    @app.post("/api/preview")
    def preview(request: CommandRequest) -> dict:
        try:
            result = assistant.preview(
                request.command,
                selected_member_ids=request.selected_member_ids,
                selection_leader_id=request.selection_leader_id,
                active_group_id=request.active_group_id,
                active_group_name=request.active_group_name,
                group_context_hash=request.group_context_hash,
                map_targets=request.map_targets,
            )
        except ParserError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return result.model_dump(mode="json")

    @app.post("/api/command")
    def command(request: CommandRequest) -> dict:
        try:
            result = assistant.process(
                request.command,
                selected_member_ids=request.selected_member_ids,
                selection_leader_id=request.selection_leader_id,
                active_group_id=request.active_group_id,
                active_group_name=request.active_group_name,
                group_context_hash=request.group_context_hash,
                map_targets=request.map_targets,
            )
        except ParserError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return result.model_dump(mode="json")

    @app.post("/api/confirm/{confirmation_id}")
    def confirm(confirmation_id: str) -> dict:
        try:
            result = assistant.confirm(confirmation_id)
        except ConfirmationError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return result.model_dump(mode="json")

    @app.delete("/api/confirm/{confirmation_id}")
    def cancel_confirmation(confirmation_id: str) -> dict:
        return {"cancelled": assistant.cancel_confirmation(confirmation_id)}

    return app


def _world_model(contract: SafetyContract, config: AppConfig | None = None) -> dict[str, Any]:
    fallback = _synthetic_world_model(contract)
    if config is not None and config.world_mode == "osm":
        osm_profile = config.world_profile if config.world_profile != COMPACT_WORLD_PROFILE else DEFAULT_OSM_PROFILE
        cached_world = load_cached_osm_world(config.data_dir, profile=osm_profile)
        if cached_world:
            return build_runtime_osm_world(cached_world, fallback)
    return fallback


def _task_group_payload(group) -> dict[str, Any]:
    payload = group.model_dump(mode="json")
    payload["context_hash"] = group_context_hash(group)
    return payload


def _inspect_name_index(world_payload: dict[str, Any]) -> dict[str, Any]:
    layers = world_payload.get("research_layers") or {}
    terrain = [
        {
            "id": zone.get("id"),
            "name": zone.get("label") or zone.get("name") or "Yeşil alan",
            "type": zone.get("type"),
            "meta": _terrain_type_label(str(zone.get("type") or "")),
        }
        for zone in layers.get("terrain_zones", [])
        if str(zone.get("type") or "") in {"park", "forest", "wood", "grass", "meadow", "water"}
    ]
    roads = [
        {
            "id": road.get("id"),
            "name": road.get("display_label") or road.get("name") or road.get("label") or "Yol",
            "meta": _road_class_label(str(road.get("class") or "")),
        }
        for road in layers.get("road_segments", [])
        if str(road.get("class") or "") in {"arterial", "secondary", "collector"}
    ]
    buildings = [
        {
            "id": building.get("id"),
            "name": building.get("display_label") or building.get("name") or building.get("label") or "Bina",
            "meta": building.get("address") or building.get("function_label") or building.get("category") or "",
        }
        for building in layers.get("buildings", [])
        if _is_inspect_named_building(building)
    ]
    return {
        "terrain": terrain[:8],
        "roads": roads[:10],
        "buildings": buildings[:12],
        "summary": {
            "terrain": len(terrain),
            "roads": len(roads),
            "buildings": len(buildings),
        },
    }


def _is_inspect_named_building(building: dict[str, Any]) -> bool:
    category = str(building.get("category") or "")
    district = str(building.get("district") or "")
    return bool(
        building.get("sensitive")
        or category in {"education", "medical", "civic", "commercial"}
        or "health" in district
        or "school" in district
        or "civic" in district
    )


def _terrain_type_label(kind: str) -> str:
    return {
        "park": "Park",
        "forest": "Yeşil koridor",
        "wood": "Ağaçlık",
        "grass": "Çim alan",
        "meadow": "Yeşil cep",
        "water": "Yağmur bahçesi",
    }.get(kind, "Açık alan")


def _road_class_label(kind: str) -> str:
    return {
        "arterial": "Ana cadde",
        "secondary": "Bulvar",
        "collector": "Bağlantı",
        "residential": "Sokak",
        "service": "Servis",
    }.get(kind, "Yol")


def _synthetic_world_model(contract: SafetyContract) -> dict[str, Any]:
    return _compact_world_model(contract)


def _compact_world_model(contract: SafetyContract) -> dict[str, Any]:
    visual_radius = COMPACT_WORLD_RADIUS_M
    zones: list[dict[str, Any]] = []
    for zone in contract.no_fly_zones:
        data = zone.model_dump(mode="json")
        data["label"] = zone.name
        data["source"] = "compact_district"
        zones.append(data)
    return {
        "id": "synthetic_compact_district",
        "name": "İlçe Araştırma Sahası",
        "description": (
            "Bu ortam tamamen anonim bir ilçe dokusudur; görev emniyeti, "
            "sürü davranışı ve telemetri kararlarını göstermek için oluşturulmuştur."
        ),
        "units": "meters",
        "bounds": {
            "min_x": -visual_radius,
            "max_x": visual_radius,
            "min_y": -visual_radius,
            "max_y": visual_radius,
            "max_altitude": contract.limits.max_altitude_m,
        },
        "grid": {"spacing_m": 10, "major_spacing_m": 50},
        "home": {"x": DEFAULT_HOME_X, "y": DEFAULT_HOME_Y, "altitude": 0, "label": DEFAULT_HOME_LABEL},
        "geofence": contract.geofence.model_dump(mode="json"),
        "no_fly_zones": zones,
        "terrain": {
            "type": "synthetic_compact_district",
            "label": "Anonim ilçe zemini",
            "claim": "no_real_map_data",
        },
        "research_layers": _compact_research_layers(contract, visual_radius),
        "source": {
            "kind": "synthetic_compact",
            "profile": COMPACT_WORLD_PROFILE,
            "fallback": False,
            "attribution": "Anonim prosedürel ilçe verisi",
            "visual_radius_m": visual_radius,
        },
        "swarm_defaults": _swarm_defaults(),
    }


def _swarm_defaults() -> dict[str, Any]:
    return {
        "default_size": 10,
        "dynamic_size": True,
        "leader_strategies": [
            "manual",
            "highest_battery",
            "best_communication",
            "widest_sensor",
            "closest_to_target",
            "lowest_risk",
            "balanced_score",
        ],
        "formations": ["line", "v_shape", "grid", "orbit", "search_sweep", "escort", "return_column", "distributed_flock"],
        "behavior_models": [
            {
                "id": "distributed_boids",
                "reference": "Reynolds 1987 distributed behavioral model",
                "rules": ["separation", "alignment", "cohesion", "obstacle_force_field", "steering_lookahead"],
                "claim": "synthetic_research_behavior",
            }
        ],
        "event_types": [
            "communication_loss",
            "leader_battery_drop",
            "gps_drift",
            "wind_cell",
            "follower_lag",
            "obstacle_detected",
            "nfz_approach",
            "sensor_fault",
            "motor_fault",
            "payload_fault",
            "payload_task",
            "priority_shift",
            "leader_loss",
            "boid_flow",
        ],
        "payload_capabilities": [
            "camera",
            "thermal",
            "gimbal",
            "mapping",
            "spotlight",
            "speaker",
            "cargo",
            "relay",
            "agriculture",
            "inspection",
        ],
        "payload_tasks": [
            "start_recording",
            "stop_recording",
            "take_photo",
            "thermal_scan",
            "lock_gimbal",
            "mapping_survey",
            "spotlight_target",
            "relay_link",
            "cargo_delivery",
            "agri_scan",
            "inspection_scan",
        ],
    }


def _compact_research_layers(contract: SafetyContract, visual_radius: float) -> dict[str, Any]:
    raw_buildings = _compact_building_candidates()
    terrain_zones = _compact_green_zones()
    buildings = _enforce_building_clearance(raw_buildings, MIN_BUILDING_CLEARANCE_M)
    buildings = _filter_operation_clear_zone_buildings(buildings)
    buildings = _filter_green_zone_buildings(buildings, terrain_zones)
    spacing_summary = _compact_building_spacing_summary(raw_buildings, buildings)
    roads = _compact_roads(visual_radius)
    _apply_professional_road_names(roads)
    _apply_professional_building_names(buildings, roads)
    _apply_landmark_building_identity(buildings)
    _attach_building_collision_metadata(buildings)
    landmarks = _compact_landmarks(buildings)
    landing_pads = _compact_landing_pads(buildings, roads)
    tree_clusters = _compact_tree_clusters(buildings, roads, landing_pads, landmarks, contract, terrain_zones)
    _assert_professional_public_names(roads, buildings, landmarks)
    return {
        "mission_sectors": [
            {"id": "sector-north", "label": "Kuzey konut arama sektörü", "polygon": [[-160, 84], [-28, 88], [-18, 162], [-170, 158]], "priority": "search"},
            {"id": "sector-center", "label": "Merkez iş yeri inceleme sektörü", "polygon": [[-132, -30], [136, -24], [132, 34], [-136, 28]], "priority": "inspection"},
            {"id": "sector-south", "label": "Güney konut ve servis sektörü", "polygon": [[-164, -156], [170, -158], [154, -82], [-170, -88]], "priority": "medium"},
        ],
        "mission_corridors": [
            {"id": "corridor-main", "label": "Ana cadde görev koridoru", "from": [-166, -8], "to": [166, 16], "width_m": 12},
            {"id": "corridor-north-south", "label": "Kuzey-güney emniyet aksı", "from": [8, -166], "to": [-14, 166], "width_m": 10},
            {"id": "corridor-park", "label": "Park kenarı gözlem hattı", "from": [-154, 28], "to": [-104, 92], "width_m": 7},
        ],
        "road_segments": roads,
        "districts": _compact_districts(buildings),
        "buildings": buildings,
        "building_summary": {
            "count": len(buildings),
            "district_count": len(_compact_districts(buildings)),
            "housing_units": _housing_count(buildings),
            "block_pattern": "synthetic_compact_district_parcel_grid",
            "typical_gap_m": "4-10 m parsel açıklığı",
            "minimum_clearance_rule_m": MIN_BUILDING_CLEARANCE_M,
            "measured_min_clearance_m": spacing_summary["measured_min_clearance_m"],
            "removed_overlapping_candidates": spacing_summary["removed_overlapping_candidates"],
            "claim": "synthetic_anonymous_compact_district",
            "detail": "Binalar gerçek veri veya marka adı içermez; yol/parsel mantığıyla deterministik üretilir.",
        },
        "landmarks": landmarks,
        "sensitive_zones": _sensitive_zones_from_contract(contract, landmarks),
        "operation_clear_zone": OPERATION_CLEAR_ZONE,
        "landing_pads": landing_pads,
        "charging_points": [
            {"id": "charge-market", "label": "Meydan ticaret noktası batarya istasyonu", "x": 118, "y": -18, "slots": 2},
            {"id": "charge-park", "label": "Park bakım noktası", "x": -132, "y": 18, "slots": 2},
            {"id": "charge-service", "label": "Servis garajı batarya bankası", "x": 150, "y": -62, "slots": 3},
        ],
        "obstacles": [
            {"id": "mast-central", "label": "Haberleşme direği", "type": "cylinder", "x": 18, "y": 34, "radius": 2.4, "height": 22},
            {"id": "water-tank", "label": "Su deposu", "type": "cylinder", "x": 142, "y": 118, "radius": 5, "height": 16},
        ],
        "terrain_zones": terrain_zones,
        "tree_clusters": tree_clusters,
        "green_space_summary": _compact_green_space_summary(terrain_zones, tree_clusters),
        "communication_towers": [
            {"id": "mesh-center", "label": "Merkez Mesh", "x": 18, "y": 34, "radius_m": 105},
            {"id": "mesh-north", "label": "Kuzey Mesh", "x": -122, "y": 122, "radius_m": 84},
            {"id": "mesh-south", "label": "Güney Mesh", "x": 136, "y": -118, "radius_m": 90},
        ],
        "weather_cells": [
            {"id": "wind-corridor", "label": "Dar sokak rüzgar bandı", "center": [42, -18], "radius": 17, "severity": "low", "vector": [0.9, 0.4]},
        ],
        "gps_degraded_zones": [
            {"id": "gps-midrise-shadow", "label": "Yapı gölgesi", "center": [-12, 32], "radius": 14, "severity": "low"},
        ],
        "search_targets": [
            {"id": "target-park", "label": "Park gözlem noktası", "x": -118, "y": 18, "confidence": 0.73},
            {"id": "target-service", "label": "Servis alanı kontrol noktası", "x": 142, "y": -58, "confidence": 0.66},
        ],
        "risk_segments": [
            {"id": "risk-school-buffer", "label": "Eğitim tamponu yaklaşımı", "from": [-86, -52], "to": [-28, -20], "risk": "high"},
            {"id": "risk-health-buffer", "label": "Sağlık tamponu yaklaşımı", "from": [-98, 36], "to": [-54, 76], "risk": "high"},
        ],
        "bounds_note": (
            f"Görsel saha ±{visual_radius:.0f} m anonim ilçe bağlamı gösterir; görev emniyeti "
            f"operasyon pedi merkezli {contract.limits.max_distance_from_home_m:.0f} m yarıçapı korur."
        ),
    }


def _compact_building_candidates() -> list[dict[str, Any]]:
    buildings: list[dict[str, Any]] = []

    def add_building(
        building_id: str,
        label: str,
        district: str,
        category: str,
        x: float,
        y: float,
        width: float,
        depth: float,
        height: float,
        rotation: float,
        roof: str | None = None,
    ) -> None:
        buildings.append(
            {
                "id": building_id,
                "label": label,
                "district": district,
                "type": "building",
                "x": round(x, 1),
                "y": round(y, 1),
                "width": round(width, 1),
                "depth": round(depth, 1),
                "height": round(height, 1),
                "rotation_deg": round(rotation, 1),
                "roof": roof or _roof_for(category, len(buildings), len(buildings) % 5),
                "category": category,
                "floors": max(1, round(height / 3.2)),
                "minimum_clearance_target_m": MIN_BUILDING_CLEARANCE_M,
            }
        )

    key_buildings = [
        ("bld-operations-hangar", "Operasyon Hazırlık Binası", "operations_edge", "civic", -132, -42, 8, 10, 8.5, 0, "flat"),
        ("bld-school-main", "İlköğretim Yerleşkesi", "education_core", "education", -96, 8, 20, 14, 12, 0, "flat"),
        ("bld-kindergarten", "Kreş Yapısı", "education_core", "education", 48, 56, 18, 13, 8, 0, "gable"),
        ("bld-clinic", "Klinik", "health_core", "medical", 96, 8, 18, 13, 10, 0, "flat"),
        ("bld-health-center", "Sağlık Merkezi", "health_core", "medical", -48, 56, 20, 14, 16, 0, "helipad"),
        ("bld-municipal", "Kamu Hizmet Noktası", "civic_core", "civic", 0, 56, 20, 14, 15, 0, "antenna"),
        ("bld-library", "Kütüphane", "civic_core", "civic", 0, 104, 18, 13, 11, 0, "flat"),
    ]
    for item in key_buildings:
        add_building(*item)

    cell_centers_x = [-144, -96, -48, 0, 48, 96, 144]
    cell_centers_y = [-136, -88, -40, 8, 56, 104, 152]
    occupied_key_cells = {(-96, 8), (48, 56), (96, 8), (-48, 56), (0, 56), (0, 104)}
    in_cell_offsets = [(-11, -10), (11, -10), (0, 10)]

    def parcel_style(x_center: float, y_center: float) -> tuple[str, str, str, str, float, float, float]:
        if y_center == 8:
            return ("commercial_main", "İş yeri", "commercial", "İş yeri", 8.2, 7.8, 9.5)
        if x_center >= 96 and y_center <= -40:
            return ("service_edge", "Servis yapısı", "warehouse", "Servis yapısı", 9.2, 8.4, 9.0)
        if y_center >= 56:
            category = "apartment" if x_center in {-96, -48, 0, 48, 96} else "garden_house"
            district = "apartment_west" if x_center < 0 else "apartment_east"
            if category == "garden_house":
                district = "residential_north"
            return (district, "Apartman" if category == "apartment" else "Kuzey konutu", category, "Konut", 8.6, 8.8, 16.0 if category == "apartment" else 6.8)
        if x_center < 0:
            return ("residential_west", "Batı konutu", "detached_house", "Konut", 7.0, 7.4, 6.4)
        return ("residential_east", "Doğu konutu", "row_house", "Konut", 7.2, 7.8, 6.8)

    for row_index, y_center in enumerate(cell_centers_y, start=1):
        for col_index, x_center in enumerate(cell_centers_x, start=1):
            if (x_center, y_center) in occupied_key_cells:
                continue
            district, label_prefix, category, id_prefix, base_width, base_depth, base_height = parcel_style(x_center, y_center)
            for slot_index, (offset_x, offset_y) in enumerate(in_cell_offsets, start=1):
                variation = (row_index * 5 + col_index * 3 + slot_index) % 4
                rotation = ((row_index + col_index + slot_index) % 5 - 2) * 1.2
                add_building(
                    f"{district}-{row_index:02d}-{col_index:02d}-{slot_index}",
                    f"{label_prefix} {row_index:02d}-{col_index:02d}-{slot_index}",
                    district,
                    category,
                    x_center + offset_x,
                    y_center + offset_y,
                    base_width + variation * 0.3,
                    base_depth + ((variation + 1) % 3) * 0.3,
                    _compact_building_height(base_height, category, row_index, col_index, slot_index),
                    rotation,
                )

    return buildings


def _compact_building_height(
    base_height: float,
    category: str,
    row_index: int,
    col_index: int,
    slot_index: int,
) -> float:
    signature = (row_index * 17 + col_index * 31 + slot_index * 13) % 13
    if category == "apartment":
        deltas = [-2.2, 0.0, 3.4, 6.8, 1.6, 8.4, -1.0, 4.8, 2.4, 7.2, 0.8, 5.6, -1.6]
        return max(11.0, base_height + deltas[signature])
    if category == "commercial":
        deltas = [-1.4, 0.6, 3.2, 5.8, 1.2, 4.4, -0.6, 6.6, 2.0, 3.8, 0.0, 5.2, 1.6]
        return max(6.5, base_height + deltas[signature])
    if category == "warehouse":
        deltas = [-1.2, 1.0, 4.6, 0.4, 6.2, 2.6, -0.4, 5.4, 1.8, 3.8, 0.0, 4.8, 2.2]
        return max(7.0, base_height + deltas[signature])
    if category in {"detached_house", "row_house", "garden_house"}:
        deltas = [-1.0, 0.4, 1.8, 2.6, -0.4, 1.2, 3.1, 0.0, 2.2, 1.0, -0.8, 2.8, 0.6]
        return max(4.6, base_height + deltas[signature])
    if category == "civic":
        deltas = [-1.5, 0.0, 2.5, 4.0, 1.0, 5.0, -0.5, 3.4, 1.8, 4.6, 0.6, 2.8, 3.8]
        return max(7.0, base_height + deltas[signature])
    return max(5.0, base_height + (signature % 5) * 1.1)


def _compact_roads(visual_radius: float) -> list[dict[str, Any]]:
    x_nodes = [-168, -120, -72, -24, 24, 72, 120, 168]
    y_nodes = [-160, -112, -64, -16, 32, 80, 128, 176]
    road_specs: list[tuple[str, str, list[list[float]], float, str]] = []

    for y in y_nodes:
        if y == -16:
            width, road_class, label = 11.0, "arterial", "Ana cadde"
        elif y == 80:
            width, road_class, label = 6.4, "collector", "Kuzey kolektör yolu"
        elif y in {-160, 168}:
            width, road_class, label = 4.6, "service", "Dış servis yolu"
        else:
            width, road_class, label = 4.8, "residential", "Mahalle sokağı"
        road_specs.append(
            (
                f"road-horizontal-{int(y)}",
                f"{label} Y={int(y)}",
                [[x, y] for x in x_nodes],
                width,
                road_class,
            )
        )

    for x in x_nodes:
        if x == -24:
            width, road_class, label = 9.5, "secondary", "Kuzey-güney bulvarı"
        elif x == 72:
            width, road_class, label = 6.4, "collector", "Doğu kolektör yolu"
        elif x in {-168, 168}:
            width, road_class, label = 4.6, "service", "Dış servis yolu"
        else:
            width, road_class, label = 4.8, "residential", "Parsel bağlantı yolu"
        road_specs.append(
            (
                f"road-vertical-{int(x)}",
                f"{label} X={int(x)}",
                [[x, y] for y in y_nodes],
                width,
                road_class,
            )
        )
    return [_road_polyline(*spec) for spec in road_specs]


def _road_polyline(prefix: str, label: str, points: list[list[float]], width: float, road_class: str) -> dict[str, Any]:
    rounded = [[round(point[0], 1), round(point[1], 1)] for point in points]
    return {
        "id": prefix,
        "label": label,
        "from": rounded[0],
        "to": rounded[-1],
        "points": rounded,
        "width_m": width,
        "class": road_class,
    }


def _apply_professional_road_names(roads: list[dict[str, Any]]) -> None:
    class_counts: dict[str, int] = {}
    for road_index, road in enumerate(roads, start=1):
        road_class = str(road.get("class") or "residential")
        class_index = class_counts.get(road_class, 0)
        class_counts[road_class] = class_index + 1
        bank = ROAD_NAME_BANKS.get(road_class, ROAD_NAME_BANKS["residential"])
        name = bank[class_index] if class_index < len(bank) else f"{bank[class_index % len(bank)]} {class_index + 1}"
        road["name"] = name
        road["display_label"] = name
        road["label"] = name
        road["road_number"] = f"{_road_class_code(road_class)}-{class_index + 1:02d}"
        road["district_hint"] = _road_district_hint(road)
        road["sort_order"] = road_index


def _apply_professional_building_names(buildings: list[dict[str, Any]], roads: list[dict[str, Any]]) -> None:
    parcel_counters: dict[str, int] = {}
    category_counters: dict[str, int] = {}
    ordered_buildings = sorted(buildings, key=lambda item: (str(item.get("district", "")), float(item["y"]), float(item["x"]), str(item["id"])))
    for building in ordered_buildings:
        nearest_road = _nearest_road(building, roads)
        road_id = str(nearest_road.get("id", "road"))
        parcel_counters[road_id] = parcel_counters.get(road_id, 0) + 1
        parcel_no = parcel_counters[road_id] * 2
        category = str(building.get("category") or "")
        category_index = category_counters.get(category, 0)
        category_counters[category] = category_index + 1
        name = _professional_building_name(building, nearest_road, category_index)
        road_name = str(nearest_road["name"])
        building["name"] = name
        building["display_label"] = name
        building["label"] = name
        building["address"] = f"{road_name} No:{parcel_no}"
        building["parcel_no"] = parcel_no
        building["nearest_road_id"] = road_id
        building["nearest_road_name"] = road_name
        building["function_label"] = BUILDING_FUNCTION_LABELS.get(category, "Yapı")


def _professional_building_name(building: dict[str, Any], road: dict[str, Any], category_index: int) -> str:
    special = SPECIAL_BUILDING_NAMES.get(str(building.get("id", "")))
    if special:
        return special
    category = str(building.get("category") or "")
    stem = _friendly_building_stem(road, category_index)
    if category == "commercial":
        return COMMERCIAL_BUILDING_NAMES[category_index % len(COMMERCIAL_BUILDING_NAMES)]
    if category == "warehouse":
        return SERVICE_BUILDING_NAMES[category_index % len(SERVICE_BUILDING_NAMES)]
    if category == "apartment":
        return f"{stem} Apartmanı"
    if category in {"detached_house", "row_house", "garden_house"}:
        return f"{stem} Evleri"
    if category == "education":
        return "Eğitim Birimi"
    if category == "medical":
        return "Sağlık Birimi"
    if category == "civic":
        return "Kamu Hizmet Binası"
    return f"{stem} Yapısı"


def _friendly_building_stem(road: dict[str, Any], index: int) -> str:
    first_word = str(road.get("name", "")).split()[0] if road.get("name") else ""
    if first_word and first_word not in {"Bakım", "Lojistik", "Çevre", "Atölye", "Servis"}:
        return first_word
    return BUILDING_NAME_STEMS[index % len(BUILDING_NAME_STEMS)]


def _nearest_road(building: dict[str, Any], roads: list[dict[str, Any]]) -> dict[str, Any]:
    if not roads:
        return {"id": "road-unknown", "name": "Merkez Caddesi"}
    x = float(building["x"])
    y = float(building["y"])
    return min(roads, key=lambda road: _point_to_polyline_distance_for_naming(x, y, road.get("points") or [road["from"], road["to"]]))


def _point_to_polyline_distance_for_naming(x: float, y: float, points: list[list[float]]) -> float:
    if len(points) < 2:
        return math.inf
    return min(_point_to_segment_distance_for_naming(x, y, start, end) for start, end in zip(points, points[1:]))


def _point_to_segment_distance_for_naming(x: float, y: float, start: list[float], end: list[float]) -> float:
    start_x, start_y = float(start[0]), float(start[1])
    end_x, end_y = float(end[0]), float(end[1])
    dx = end_x - start_x
    dy = end_y - start_y
    if dx == 0 and dy == 0:
        return math.hypot(x - start_x, y - start_y)
    t = max(0.0, min(1.0, ((x - start_x) * dx + (y - start_y) * dy) / (dx * dx + dy * dy)))
    projected_x = start_x + t * dx
    projected_y = start_y + t * dy
    return math.hypot(x - projected_x, y - projected_y)


def _road_class_code(road_class: str) -> str:
    return {
        "arterial": "AC",
        "secondary": "BL",
        "collector": "BC",
        "residential": "SK",
        "service": "SR",
    }.get(road_class, "RD")


def _road_district_hint(road: dict[str, Any]) -> str:
    points = road.get("points") or [road.get("from"), road.get("to")]
    xs = [float(point[0]) for point in points if point]
    ys = [float(point[1]) for point in points if point]
    if not xs or not ys:
        return "merkez"
    span_x = max(xs) - min(xs)
    span_y = max(ys) - min(ys)
    center_x = sum(xs) / len(xs)
    center_y = sum(ys) / len(ys)
    if span_x >= span_y:
        if center_y > 70:
            return "kuzey yatay aks"
        if center_y < -70:
            return "güney yatay aks"
        return "merkez yatay aks"
    if center_x > 70:
        return "doğu dikey aks"
    if center_x < -70:
        return "batı dikey aks"
    return "merkez dikey aks"


def _assert_professional_public_names(
    roads: list[dict[str, Any]],
    buildings: list[dict[str, Any]],
    landmarks: list[dict[str, Any]],
) -> None:
    public_values: list[str] = []
    for road in roads:
        public_values.extend(str(road.get(field, "")) for field in ["name", "display_label", "label", "district_hint"])
    for building in buildings:
        public_values.extend(
            str(building.get(field, ""))
            for field in ["name", "display_label", "label", "address", "nearest_road_name", "function_label"]
        )
    for landmark in landmarks:
        public_values.append(str(landmark.get("label", "")))
    joined = "\n".join(public_values)
    forbidden = [token for token in FORBIDDEN_PUBLIC_NAME_TOKENS if token in joined]
    if forbidden:
        raise RuntimeError(f"Profesyonel isimlendirme filtresi başarısız: {', '.join(forbidden)}")


POI_BUILDING_BINDINGS = {
    "lm-market": ("commercial_main-04-05-1", "Meydan Marketi", "market", "Market"),
    "lm-cafe": ("commercial_main-04-03-1", "Koru Kafe", "cafe", "Kafe"),
    "lm-pharmacy": ("commercial_main-04-03-3", "Semt Eczanesi", "pharmacy", "Eczane"),
    "lm-bakery": ("commercial_main-04-04-1", "Çınar Fırını", "shop", "Fırın"),
    "lm-service": ("service_edge-03-06-1", "Bakım Servis Noktası", "logistics", "Servis noktası"),
}


def _rect_green_zone(
    zone_id: str,
    label: str,
    zone_type: str,
    min_x: float,
    min_y: float,
    max_x: float,
    max_y: float,
) -> dict[str, Any]:
    return {
        "id": zone_id,
        "label": label,
        "type": zone_type,
        "points": [[min_x, min_y], [max_x, min_y], [max_x, max_y], [min_x, max_y]],
        "clearance_m": {
            "building": GREEN_BUILDING_CLEARANCE_M,
            "vehicle_road": GREEN_ROAD_CLEARANCE_M,
            "operation_pad": GREEN_PAD_CLEARANCE_M,
        },
        "geometry": "parcel_polygon",
    }


def _compact_green_zones() -> list[dict[str, Any]]:
    return [
        _rect_green_zone("west-park-belt", "Batı park kuşağı", "park", -236, -196, -190, 132),
        _rect_green_zone("west-woodland", "Batı koruluğu", "forest", -236, 148, -190, 226),
        _rect_green_zone("north-woodland", "Kuzey ağaçlığı", "forest", -156, 202, 156, 232),
        _rect_green_zone("east-sports-field", "Doğu spor alanı", "grass", 194, 36, 234, 132),
        _rect_green_zone("east-rain-garden", "Doğu yağmur bahçesi", "water", 194, -140, 234, -82),
        _rect_green_zone("south-grove", "Güney korusu", "forest", -120, -232, 120, -190),
    ]


def _filter_green_zone_buildings(
    buildings: list[dict[str, Any]],
    terrain_zones: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    green_polygons = [_terrain_zone_polygon(zone) for zone in terrain_zones]
    green_polygons = [polygon for polygon in green_polygons if polygon]
    if not green_polygons:
        return buildings
    accepted: list[dict[str, Any]] = []
    for building in buildings:
        footprint = _building_polygon(building)
        if any(_polygon_distance(footprint, polygon) < GREEN_BUILDING_CLEARANCE_M for polygon in green_polygons):
            continue
        accepted.append(building)
    return accepted


def _terrain_zone_polygon(zone: dict[str, Any]) -> list[tuple[float, float]]:
    points = zone.get("points")
    if points and len(points) >= 3:
        return [(float(point[0]), float(point[1])) for point in points]
    center = zone.get("center")
    radius = zone.get("radius")
    if center and radius:
        steps = 18
        return [
            (
                float(center[0]) + math.cos(index / steps * math.pi * 2) * float(radius),
                float(center[1]) + math.sin(index / steps * math.pi * 2) * float(radius),
            )
            for index in range(steps)
        ]
    return []


def _point_inside_terrain_zone(point: tuple[float, float], zone: dict[str, Any]) -> bool:
    polygon = _terrain_zone_polygon(zone)
    if polygon:
        return _point_in_polygon(point, polygon)
    center = zone.get("center")
    radius = zone.get("radius")
    if center and radius:
        return _distance(point, (float(center[0]), float(center[1]))) <= float(radius)
    return False


def _compact_green_space_summary(
    terrain_zones: list[dict[str, Any]],
    tree_clusters: list[dict[str, Any]],
) -> dict[str, Any]:
    requested = sum(int(cluster.get("count_requested", cluster.get("count", 0))) for cluster in tree_clusters)
    actual = sum(int(cluster.get("count_actual", len(cluster.get("trees", [])))) for cluster in tree_clusters)
    rejected = 0
    for cluster in tree_clusters:
        rejected += sum(
            int(value)
            for key, value in (cluster.get("placement_summary") or {}).items()
            if str(key).startswith("rejected_by_")
        )
    return {
        "zone_count": len(terrain_zones),
        "tree_count": actual,
        "count_requested": requested,
        "count_actual": actual,
        "rejected_candidate_count": rejected,
        "clearance_m": {
            "building": GREEN_BUILDING_CLEARANCE_M,
            "vehicle_road": GREEN_ROAD_CLEARANCE_M,
            "operation_pad": GREEN_PAD_CLEARANCE_M,
            "tree_building": TREE_BUILDING_CLEARANCE_M,
            "tree_road": TREE_ROAD_CLEARANCE_M,
            "tree_pad": TREE_PAD_CLEARANCE_M,
            "tree_green_edge": TREE_TERRAIN_EDGE_CLEARANCE_M,
            "tree_crown_spacing": TREE_CROWN_SPACING_M,
        },
        "legend": ["Park kuşağı", "Koru", "Spor alanı", "Yağmur bahçesi"],
    }


def _apply_landmark_building_identity(buildings: list[dict[str, Any]]) -> None:
    building_by_id = {str(building["id"]): building for building in buildings}
    for building_id, name, _landmark_type, function_label in POI_BUILDING_BINDINGS.values():
        building = building_by_id.get(building_id)
        if not building:
            continue
        building["name"] = name
        building["display_label"] = name
        building["label"] = name
        building["function_label"] = function_label
        building["poi_anchor"] = True


def _compact_landmarks(buildings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    landmarks = [
        {
            "id": "lm-home",
            "label": "Kenar Operasyon Merkezi",
            "type": "operations",
            "x": DEFAULT_HOME_X,
            "y": DEFAULT_HOME_Y,
            "note": "Ana kalkış ve komuta referansı; araçlar yerde bu açık plazada başlar.",
        },
        {"id": "lm-school", "label": "Eğitim Yerleşkesi", "type": "school", "x": -96, "y": 8, "attached_building_id": "bld-school-main", "note": "Hassas eğitim tamponu."},
        {"id": "lm-kindergarten", "label": "Kreş Birimi", "type": "school", "x": 48, "y": 56, "attached_building_id": "bld-kindergarten", "note": "Hassas eğitim tamponu."},
        {"id": "lm-clinic", "label": "Klinik Birimi", "type": "hospital", "x": 96, "y": 8, "attached_building_id": "bld-clinic", "note": "Hassas sağlık tamponu."},
        {"id": "lm-health-center", "label": "Sağlık Birimi", "type": "hospital", "x": -48, "y": 56, "attached_building_id": "bld-health-center", "note": "Hassas sağlık tamponu."},
        {"id": "lm-park", "label": "Koru Parkı", "type": "park", "x": -214, "y": -32, "note": "Yeşil alan."},
        {"id": "lm-square", "label": "Semt Meydanı", "type": "square", "x": 10, "y": -8, "note": "Merkez açık alan."},
        {"id": "lm-north-depot", "label": "Kuzey Depo", "type": "logistics", "x": 128, "y": 168, "note": "Lojistik, kargo ve röle görev referansı."},
        {"id": "lm-north-relay", "label": "Kuzey Röle Noktası", "type": "relay", "x": 78, "y": 176, "note": "Mesh bağlantı ve röle görev referansı."},
        {"id": "lm-transformer", "label": "Trafo Merkezi", "type": "utility", "x": 164, "y": -18, "note": "Altyapı inceleme ve termal tarama referansı."},
        {"id": "lm-loading-ramp", "label": "Yükleme Rampası", "type": "logistics", "x": 150, "y": -62, "note": "Kargo teslim ve servis referansı."},
        {"id": "lm-bridge", "label": "Köprü Geçişi", "type": "infrastructure", "x": 132, "y": 142, "note": "Koridor ve rota onarım referansı."},
    ]
    for landmark_id, (building_id, label, landmark_type, function_label) in POI_BUILDING_BINDINGS.items():
        building = next((item for item in buildings if item["id"] == building_id), None)
        if not building:
            continue
        height = float(building.get("height_m", building.get("height", 8.0)) or 8.0)
        landmarks.append(
            {
                "id": landmark_id,
                "label": label,
                "type": landmark_type,
                "x": round(float(building["x"]), 1),
                "y": round(float(building["y"]), 1),
                "attached_building_id": building_id,
                "attached_building_name": building.get("display_label") or label,
                "address": building.get("address"),
                "function_label": function_label,
                "anchor": {
                    "mode": "roof",
                    "x": round(float(building["x"]), 1),
                    "y": round(float(building["y"]), 1),
                    "z": round(height + 1.4, 1),
                    "target_altitude": round(height + 5.0, 1),
                },
                "note": "Anonim ticari nokta; işaret bağlı binanın çatısına ankrajlıdır.",
            }
        )
    return landmarks


def _filter_operation_clear_zone_buildings(buildings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    center = tuple(float(value) for value in OPERATION_CLEAR_ZONE["center"])
    radius = float(OPERATION_CLEAR_ZONE["radius_m"])
    return [
        building
        for building in buildings
        if _point_to_polygon_distance(center, _building_polygon(building)) >= radius
    ]


def _compact_landing_pads(buildings: list[dict[str, Any]], roads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    pads = [{"id": "pad-home", "label": DEFAULT_HOME_LABEL, "x": DEFAULT_HOME_X, "y": DEFAULT_HOME_Y, "capacity": 4, "role": "home"}]
    candidate_groups = [
        (
            "pad-park",
            "Park kenarı yedek iniş",
            2,
            [(-146, 54), (-150, 104), (-104, 54), (-144, 100), (-96, 116)],
        ),
        (
            "pad-service",
            "Servis cebi yedek iniş",
            3,
            [(146, -90), (144, -42), (96, -92), (148, -118), (100, -42)],
        ),
    ]
    for pad_id, label, capacity, candidates in candidate_groups:
        x, y = _first_clear_pad_candidate(candidates, buildings, roads)
        pads.append({"id": pad_id, "label": label, "x": x, "y": y, "capacity": capacity, "role": "reserve"})
    return pads


def _first_clear_pad_candidate(
    candidates: list[tuple[float, float]],
    buildings: list[dict[str, Any]],
    roads: list[dict[str, Any]],
) -> tuple[float, float]:
    for x, y in candidates:
        point = (float(x), float(y))
        if _distance(point, tuple(OPERATION_CLEAR_ZONE["center"])) < float(OPERATION_CLEAR_ZONE["radius_m"]) + 6.0:
            continue
        if _point_to_building_clearance(point, buildings) < TREE_PAD_CLEARANCE_M:
            continue
        if _point_to_road_clearance(point, roads) < TREE_PAD_CLEARANCE_M:
            continue
        return (round(float(x), 1), round(float(y), 1))
    return (round(float(candidates[0][0]), 1), round(float(candidates[0][1]), 1))


def _compact_tree_cluster_specs() -> list[dict[str, Any]]:
    return [
        {"id": "trees-west-park", "label": "Batı park kuşağı ağaçları", "terrain_zone_id": "west-park-belt", "center": [-214, -32], "radius": 18, "count": 70, "distribution": "zone"},
        {"id": "trees-west-woodland", "label": "Batı koruluğu ağaçları", "terrain_zone_id": "west-woodland", "center": [-214, 188], "radius": 19, "count": 34, "distribution": "zone"},
        {"id": "trees-north-woodland", "label": "Kuzey ağaçlığı", "terrain_zone_id": "north-woodland", "center": [0, 216], "radius": 18, "count": 42, "distribution": "zone"},
        {"id": "trees-east-sports", "label": "Doğu spor alanı çevresi", "terrain_zone_id": "east-sports-field", "center": [214, 84], "radius": 15, "count": 18, "distribution": "zone"},
        {"id": "trees-east-rain", "label": "Doğu yağmur bahçesi ağaçları", "terrain_zone_id": "east-rain-garden", "center": [214, -112], "radius": 14, "count": 18, "distribution": "zone"},
        {"id": "trees-south-grove", "label": "Güney korusu ağaçları", "terrain_zone_id": "south-grove", "center": [0, -212], "radius": 18, "count": 44, "distribution": "zone"},
    ]


def _compact_tree_clusters(
    buildings: list[dict[str, Any]],
    roads: list[dict[str, Any]],
    landing_pads: list[dict[str, Any]],
    landmarks: list[dict[str, Any]],
    contract: SafetyContract,
    terrain_zones: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    clusters: list[dict[str, Any]] = []
    terrain_by_id = {str(zone["id"]): zone for zone in terrain_zones}
    for spec in _compact_tree_cluster_specs():
        summary = {
            "attempted": 0,
            "rejected_by_green_zone": 0,
            "rejected_by_terrain_edge": 0,
            "rejected_by_tree_spacing": 0,
            "rejected_by_building": 0,
            "rejected_by_road": 0,
            "rejected_by_pad": 0,
            "rejected_by_landmark": 0,
            "rejected_by_sensitive_zone": 0,
            "rejected_by_operation_zone": 0,
        }
        trees: list[dict[str, Any]] = []
        requested = int(spec["count"])
        attempts = max(requested * 24, 220)
        center = spec["center"]
        radius = float(spec["radius"])
        terrain_zone = terrain_by_id.get(str(spec.get("terrain_zone_id", "")))
        for index in range(attempts):
            if len(trees) >= requested:
                break
            summary["attempted"] += 1
            if terrain_zone and spec.get("distribution") == "zone":
                x, y = _distributed_tree_point(terrain_zone, index, str(spec["id"]))
            else:
                angle = (index * 2.3999632297) % (math.pi * 2)
                ring = math.sqrt((index + 0.5) / attempts) * radius
                wobble = ((index * 17 + len(trees) * 5) % 9 - 4) * 0.28
                x = float(center[0]) + math.cos(angle) * (ring + wobble)
                y = float(center[1]) + math.sin(angle) * (ring - wobble)
            point = (x, y)
            candidate_tree_index = len(trees)
            crown_radius = round(1.7 + (candidate_tree_index % 3) * 0.28, 2)
            if terrain_zone and not _point_inside_terrain_zone(point, terrain_zone):
                summary["rejected_by_green_zone"] += 1
                continue
            if terrain_zone and not _tree_crown_inside_terrain_zone(point, crown_radius, terrain_zone):
                summary["rejected_by_terrain_edge"] += 1
                continue
            if _tree_spacing_conflict(point, crown_radius, trees):
                summary["rejected_by_tree_spacing"] += 1
                continue
            rejection = _tree_rejection_reason(point, buildings, roads, landing_pads, landmarks, contract)
            if rejection:
                summary[rejection] += 1
                continue
            trees.append(
                {
                    "id": f"{spec['id']}-{candidate_tree_index + 1:02d}",
                    "x": round(x, 1),
                    "y": round(y, 1),
                    "height": round(3.2 + (candidate_tree_index % 5) * 0.42, 2),
                    "crown_radius": crown_radius,
                    "terrain_zone_id": spec.get("terrain_zone_id"),
                }
            )
        clusters.append(
            {
                **spec,
                "count_requested": requested,
                "count_actual": len(trees),
                "count": len(trees),
                "trees": trees,
                "placement_summary": summary,
            }
        )
    return clusters


def _distributed_tree_point(zone: dict[str, Any], index: int, seed_text: str) -> tuple[float, float]:
    polygon = _terrain_zone_polygon(zone)
    if not polygon:
        center = zone.get("center") or [0.0, 0.0]
        return (float(center[0]), float(center[1]))
    inset = 6.0
    min_x = min(point[0] for point in polygon) + inset
    max_x = max(point[0] for point in polygon) - inset
    min_y = min(point[1] for point in polygon) + inset
    max_y = max(point[1] for point in polygon) - inset
    seed = sum(ord(char) for char in seed_text) % 97
    candidate = index + seed + 1
    x = min_x + _halton(candidate, 2) * max(0.1, max_x - min_x)
    y = min_y + _halton(candidate, 3) * max(0.1, max_y - min_y)
    return (x, y)


def _halton(index: int, base: int) -> float:
    result = 0.0
    factor = 1.0 / base
    value = index
    while value > 0:
        result += factor * (value % base)
        value //= base
        factor /= base
    return result


def _tree_spacing_conflict(point: tuple[float, float], crown_radius: float, trees: list[dict[str, Any]]) -> bool:
    return any(
        _distance(point, (float(tree["x"]), float(tree["y"])))
        < float(crown_radius) + float(tree.get("crown_radius", 1.8)) + TREE_CROWN_SPACING_M
        for tree in trees
    )


def _tree_crown_inside_terrain_zone(point: tuple[float, float], crown_radius: float, zone: dict[str, Any]) -> bool:
    polygon = _terrain_zone_polygon(zone)
    required_clearance = float(crown_radius) + TREE_TERRAIN_EDGE_CLEARANCE_M
    if polygon:
        if not _point_in_polygon(point, polygon):
            return False
        return _point_to_polygon_edge_distance(point, polygon) >= required_clearance
    center = zone.get("center")
    radius = zone.get("radius")
    if center and radius:
        return _distance(point, (float(center[0]), float(center[1]))) + required_clearance <= float(radius)
    return False


def _tree_rejection_reason(
    point: tuple[float, float],
    buildings: list[dict[str, Any]],
    roads: list[dict[str, Any]],
    landing_pads: list[dict[str, Any]],
    landmarks: list[dict[str, Any]],
    contract: SafetyContract,
) -> str | None:
    center = tuple(float(value) for value in OPERATION_CLEAR_ZONE["center"])
    if _distance(point, center) < float(OPERATION_CLEAR_ZONE["radius_m"]) + float(OPERATION_CLEAR_ZONE["tree_clearance_m"]):
        return "rejected_by_operation_zone"
    if _point_to_building_clearance(point, buildings) < TREE_BUILDING_CLEARANCE_M + TREE_PLACEMENT_MARGIN_M:
        return "rejected_by_building"
    if _point_to_road_clearance(point, roads) < TREE_ROAD_CLEARANCE_M + TREE_PLACEMENT_MARGIN_M:
        return "rejected_by_road"
    if _point_to_landing_pad_clearance(point, landing_pads) < TREE_PAD_CLEARANCE_M + TREE_PLACEMENT_MARGIN_M:
        return "rejected_by_pad"
    if _point_to_landmark_anchor_clearance(point, landmarks) < TREE_LANDMARK_CLEARANCE_M + TREE_PLACEMENT_MARGIN_M:
        return "rejected_by_landmark"
    if _point_to_sensitive_zone_clearance(point, contract) < 2.0:
        return "rejected_by_sensitive_zone"
    return None


def _sensitive_zones_from_contract(contract: SafetyContract, landmarks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    landmark_by_position = {(round(item["x"], 1), round(item["y"], 1)): item for item in landmarks}
    zones: list[dict[str, Any]] = []
    for zone in contract.no_fly_zones:
        if zone.type != "circle" or zone.center is None or zone.radius is None:
            continue
        center = [round(zone.center[0], 1), round(zone.center[1], 1)]
        landmark = landmark_by_position.get((center[0], center[1]))
        zone_type = "education" if any(word in zone.name for word in ["Okul", "Kreş"]) else "health"
        zones.append(
            {
                "id": f"sensitive-{len(zones) + 1:02d}",
                "label": zone.name,
                "type": zone_type,
                "center": center,
                "radius": zone.radius,
                "source_landmark_id": landmark["id"] if landmark else None,
                "rule": "no_fly_zone.route_intersection",
            }
        )
    return zones


def _compact_districts(buildings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    labels = {
        "education_core": ("Eğitim hassas alanı", "eğitim"),
        "health_core": ("Sağlık hassas alanı", "sağlık"),
        "civic_core": ("Kamu ve hizmet alanı", "kamu"),
        "residential_west": ("Batı konut dokusu", "konut"),
        "residential_north": ("Kuzey konut dokusu", "konut"),
        "residential_east": ("Güneydoğu konut dokusu", "konut"),
        "apartment_west": ("Apartman dokusu batı", "apartman"),
        "apartment_east": ("Apartman dokusu doğu", "apartman"),
        "commercial_main": ("Ana cadde iş yerleri", "ticaret"),
        "service_edge": ("Servis ve bakım alanı", "servis"),
    }
    districts: list[dict[str, Any]] = []
    for district in sorted({building["district"] for building in buildings}):
        items = [building for building in buildings if building["district"] == district]
        center = (sum(item["x"] for item in items) / len(items), sum(item["y"] for item in items) / len(items))
        radius = max(14.0, max(math.hypot(item["x"] - center[0], item["y"] - center[1]) for item in items) + 10)
        label, land_use = labels.get(district, (district, district))
        districts.append(
            {
                "id": f"district-{district}",
                "district": district,
                "label": label,
                "center": [round(center[0], 1), round(center[1], 1)],
                "radius": round(radius, 1),
                "land_use": land_use,
                "building_count": len(items),
            }
        )
    return districts


def _compact_building_spacing_summary(raw_buildings: list[dict[str, Any]], buildings: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "measured_min_clearance_m": _minimum_building_clearance(buildings),
        "removed_overlapping_candidates": max(0, len(raw_buildings) - len(buildings)),
    }


def _attach_building_collision_metadata(buildings: list[dict[str, Any]]) -> None:
    for building in buildings:
        footprint = _building_polygon(building)
        building["footprint"] = [[round(x, 2), round(y, 2)] for x, y in footprint]
        building["height_m"] = building.get("height", 0)
        building["clearance_m"] = 5.0
        building["sensitive"] = building.get("category") in {"education", "medical"}
        building["collision_volume"] = {
            "type": "extruded_footprint",
            "height_m": building["height_m"],
            "clearance_m": building["clearance_m"],
        }


def _research_layers(radius: float, visual_radius: float) -> dict[str, Any]:
    buildings = _synthetic_buildings()
    spacing_summary = _building_spacing_summary(buildings)
    return {
        "mission_sectors": [
            {"id": "sector-alpha", "label": "Arama Sektörü Alfa", "polygon": [[-170, 42], [-72, 118], [-18, 48], [-108, -8]], "priority": "high"},
            {"id": "sector-bravo", "label": "Enerji Koridoru Bravo", "polygon": [[-186, -146], [-42, -158], [-10, -72], [-150, -54]], "priority": "medium"},
            {"id": "sector-charlie", "label": "İletişim Röle Alanı", "polygon": [[24, -168], [180, -146], [148, -48], [36, -60]], "priority": "relay"},
            {"id": "sector-delta", "label": "Gözlem Terası", "polygon": [[-18, 98], [76, 182], [178, 112], [112, 42]], "priority": "survey"},
            {"id": "sector-echo", "label": "Yoğun Bina İnceleme Alanı", "polygon": [[-250, 150], [-92, 220], [-54, 112], [-210, 72]], "priority": "inspection"},
            {"id": "sector-foxtrot", "label": "Lojistik Terminal Alanı", "polygon": [[120, -238], [270, -202], [230, -92], [88, -122]], "priority": "logistics"},
        ],
        "mission_corridors": [
            {"id": "corridor-north", "label": "Kuzey güvenli geçiş", "from": [-184, 12], "to": [-22, 106], "width_m": 10},
            {"id": "corridor-east", "label": "Doğu röle hattı", "from": [4, -132], "to": [180, -90], "width_m": 12},
            {"id": "corridor-home", "label": "Home dönüş kolonu", "from": [0, 0], "to": [-166, -120], "width_m": 14},
            {"id": "corridor-inspection", "label": "Bina inceleme koridoru", "from": [-250, 168], "to": [230, 132], "width_m": 9},
            {"id": "corridor-logistics", "label": "Lojistik servis koridoru", "from": [64, -246], "to": [284, -116], "width_m": 16},
            {"id": "corridor-civic", "label": "Kamu kampüsü emniyet geçişi", "from": [-122, 72], "to": [78, 58], "width_m": 10},
        ],
        "road_segments": _synthetic_roads(visual_radius),
        "districts": [
            {**district, "building_count": _district_count(buildings, district["district"])}
            for district in CITY_DISTRICTS
        ],
        "buildings": buildings,
        "building_summary": {
            "count": len(buildings),
            "district_count": len(CITY_DISTRICTS),
            "housing_units": _housing_count(buildings),
            "block_pattern": "synthetic_osm_like_city_morphology",
            "typical_gap_m": "4+ dense core, 8-16 residential parcel setback",
            "minimum_clearance_rule_m": MIN_BUILDING_CLEARANCE_M,
            "measured_min_clearance_m": spacing_summary["measured_min_clearance_m"],
            "removed_overlapping_candidates": spacing_summary["removed_overlapping_candidates"],
            "claim": "synthetic_procedural_buildings",
            "detail": (
                "Binalar gerçek veri değil; OSM benzeri yol hiyerarşisi, dönük mahalle adaları, "
                "müstakil ev parselleri, yüksek katlı merkez, sanayi/depo parselleri, landmark "
                "konumları ve footprint clearance doğrulaması deterministik üretilmiştir."
            ),
        },
        "landmarks": _city_landmarks(),
        "landing_pads": [
            {"id": "pad-home", "label": "Home Pad", "x": 0, "y": 0, "capacity": 4},
            {"id": "pad-north", "label": "Kuzey yedek iniş", "x": -136, "y": 96, "capacity": 2},
            {"id": "pad-east", "label": "Doğu bakım pisti", "x": 156, "y": -86, "capacity": 3},
            {"id": "pad-campus", "label": "Kampüs çatı inişi", "x": -238, "y": 204, "capacity": 2},
            {"id": "pad-logistics", "label": "Lojistik teslimat pisti", "x": 234, "y": -204, "capacity": 4},
        ],
        "charging_points": [
            {"id": "charge-1", "label": "Batarya değişim noktası", "x": -166, "y": -132, "slots": 3},
            {"id": "charge-2", "label": "Mobil şarj istasyonu", "x": 148, "y": -78, "slots": 2},
            {"id": "charge-3", "label": "Kampüs hızlı şarj", "x": -214, "y": 136, "slots": 4},
            {"id": "charge-4", "label": "Terminal batarya bankası", "x": 262, "y": -178, "slots": 5},
        ],
        "obstacles": [
            {"id": "mast-1", "label": "Anten direği", "type": "cylinder", "x": -28, "y": 12, "radius": 5, "height": 24},
            {"id": "tower-2", "label": "Kule bloğu", "type": "box", "x": 8, "y": 62, "width": 12, "depth": 10, "height": 28},
            {"id": "ridge-1", "label": "Yükselti sırtı", "type": "ridge", "points": [[-78, -8], [-42, 4], [-18, -18]], "height": 16},
        ],
        "terrain_zones": [
            {"id": "linear-park-field", "label": "Lineer mahalle parkı", "type": "forest", "center": [150, 18], "radius": 34},
            {"id": "water-basin", "label": "Su alanı", "type": "water", "center": [128, -142], "radius": 32},
            {"id": "hill-zone", "label": "Yükselti alanı", "type": "hill", "center": [-34, -108], "radius": 46, "height": 14},
            {"id": "district-park", "label": "Semt parkı", "type": "forest", "center": [-230, -58], "radius": 30},
            {"id": "low-altitude-basin", "label": "Düşük irtifa havzası", "type": "water", "center": [-238, 12], "radius": 24},
        ],
        "communication_towers": [
            {"id": "mesh-a", "label": "Mesh Röle A", "x": -184, "y": 0, "radius_m": 118},
            {"id": "mesh-b", "label": "Mesh Röle B", "x": 178, "y": -86, "radius_m": 112},
            {"id": "mesh-c", "label": "Mesh Röle C", "x": 68, "y": 184, "radius_m": 104},
            {"id": "mesh-d", "label": "Mesh Röle D", "x": -246, "y": -188, "radius_m": 94},
        ],
        "weather_cells": [
            {"id": "wind-1", "label": "Rüzgar hücresi", "center": [-34, -50], "radius": 18, "severity": "medium", "vector": [1.8, 0.7]},
            {"id": "wind-2", "label": "Türbülans bandı", "center": [62, 24], "radius": 14, "severity": "low", "vector": [-1.2, 1.1]},
        ],
        "gps_degraded_zones": [
            {"id": "gps-shadow-1", "label": "GPS gölge alanı", "center": [22, 46], "radius": 15, "severity": "medium"},
            {"id": "gps-shadow-2", "label": "Manyetik karışım noktası", "center": [-58, -16], "radius": 11, "severity": "low"},
        ],
        "search_targets": [
            {"id": "target-a", "label": "Isı izi A", "x": -62, "y": 32, "confidence": 0.72},
            {"id": "target-b", "label": "Görsel işaret B", "x": 54, "y": 18, "confidence": 0.64},
            {"id": "target-c", "label": "Öncelikli keşif noktası C", "x": -18, "y": -64, "confidence": 0.81},
        ],
        "risk_segments": [
            {"id": "risk-nfz-edge", "label": "NFZ yaklaşım eşiği", "from": [42, 48], "to": [72, 66], "risk": "high"},
            {"id": "risk-wind-cross", "label": "Rüzgar kesişimi", "from": [-52, -62], "to": [-12, -36], "risk": "medium"},
        ],
        "bounds_note": (
            f"Görsel saha ±{visual_radius:.0f} m görev bağlamı gösterir; güvenlik sözleşmesi "
            f"home merkezli {radius:.0f} m görev yarıçapını korur."
        ),
    }


def _district_count(buildings: list[dict[str, Any]], district: str) -> int:
    return sum(1 for building in buildings if building["district"] == district)


def _housing_count(buildings: list[dict[str, Any]]) -> int:
    return sum(
        1
        for building in buildings
        if building["category"] in {"detached_house", "garden_house", "row_house", "apartment"}
    )


def _city_landmarks() -> list[dict[str, Any]]:
    return [
        {"id": "lm-home", "label": "Home Pad / Operasyon Merkezi", "type": "operations", "x": 0, "y": 0, "note": "Ana kalkış ve komuta referansı."},
        {"id": "lm-hospital", "label": "Hastane Bölgesi", "type": "hospital", "x": 62, "y": 46, "note": "Hassas sağlık alanı referansı."},
        {"id": "lm-school", "label": "Okul Bölgesi", "type": "school", "x": -64, "y": -44, "note": "Hassas eğitim alanı referansı."},
        {"id": "lm-square", "label": "Kent Meydanı", "type": "square", "x": 8, "y": -18, "note": "Merkez iş bölgesi yoğunluğu."},
        {"id": "lm-fire", "label": "İtfaiye İstasyonu", "type": "civic", "x": -122, "y": 84, "note": "Acil durum görevi referansı."},
        {"id": "lm-police", "label": "Emniyet Noktası", "type": "civic", "x": -28, "y": 34, "note": "Kamu kampüsü koordinatı."},
        {"id": "lm-market", "label": "Mahalle Pazarı", "type": "market", "x": -186, "y": -78, "note": "Konut bölgesi kalabalık referansı."},
        {"id": "lm-park", "label": "Semt Parkı", "type": "park", "x": -230, "y": -58, "note": "Açık alan ve düşük irtifa gözlem noktası."},
        {"id": "lm-industrial", "label": "Sanayi Girişi", "type": "industrial", "x": 204, "y": 118, "note": "İnceleme ve engel kaçınma görevi."},
        {"id": "lm-logistics", "label": "Lojistik Terminal", "type": "logistics", "x": 226, "y": -206, "note": "Teslimat/payload senaryosu."},
        {"id": "lm-station", "label": "Toplu Taşıma Durağı", "type": "transit", "x": 34, "y": -92, "note": "Ana arter üzerinde durak."},
        {"id": "lm-housing", "label": "Müstakil Ev Adaları", "type": "residential", "x": -214, "y": -176, "note": "Konut yoğunluğu ve dar sokak dokusu."},
    ]


def _synthetic_buildings() -> list[dict[str, Any]]:
    buildings: list[dict[str, Any]] = []
    for layout in CITY_LAYOUTS:
        district = layout["district"]
        label = layout["label"]
        origin_x, origin_y = layout["origin"]
        cols = layout["cols"]
        rows = layout["rows"]
        step_x, step_y = layout["step"]
        min_width, max_width, min_depth, max_depth = layout["size"]
        min_height, max_height = layout["height"]
        category = layout["category"]
        layout_angle = float(layout.get("angle_deg", 0))
        layout_min_gap = float(layout.get("min_gap_m", MIN_BUILDING_CLEARANCE_M))
        jitter_scale = min(0.42, max(0.12, layout_min_gap * 0.055))
        width_cap = max(min_width, min(max_width, step_x - layout_min_gap - jitter_scale * 6))
        depth_cap = max(min_depth, min(max_depth, step_y - layout_min_gap - jitter_scale * 6))
        center_x, center_y = _layout_center(layout)
        for row in range(rows):
            for col in range(cols):
                index = row * cols + col + 1
                jitter_x = ((row * 5 + col * 3) % 7 - 3) * jitter_scale
                jitter_y = ((row * 2 + col * 4) % 7 - 3) * jitter_scale
                width = min(width_cap, min_width + ((row * 2 + col) % 5) / 4 * (width_cap - min_width))
                depth = min(depth_cap, min_depth + ((row + col * 2) % 5) / 4 * (depth_cap - min_depth))
                height = min_height + ((row * 7 + col * 5 + len(district)) % 11) / 10 * (max_height - min_height)
                if district == "cbd" and 2 <= row <= 5 and 2 <= col <= 6:
                    height += 14 + ((row + col) % 3) * 5
                if district == "industrial_east" and col % 3 == 0:
                    height += 6
                if category in {"detached_house", "garden_house"} and (row + col) % 4 == 0:
                    width *= 0.86
                    depth *= 0.88
                if category == "warehouse" and row % 2 == 0:
                    width *= 1.08
                    depth *= 1.06
                raw_x = origin_x + col * step_x + jitter_x
                raw_y = origin_y + row * step_y + jitter_y
                x, y = _rotate_around(raw_x, raw_y, center_x, center_y, layout_angle)
                rotation = layout_angle + ((row * 3 + col * 5) % 5 - 2) * (1.8 if category in {"detached_house", "garden_house", "row_house"} else 0.8)
                buildings.append(
                    {
                        "id": f"bld-{district}-{index:02d}",
                        "label": f"{label} Bina {index:02d}",
                        "district": district,
                        "type": "building",
                        "x": round(x, 1),
                        "y": round(y, 1),
                        "width": round(width, 1),
                        "depth": round(depth, 1),
                        "height": round(height, 1),
                        "rotation_deg": round(rotation, 1),
                        "roof": _roof_for(category, row, col),
                        "category": category,
                        "floors": max(1, round(height / 3.2)),
                        "minimum_clearance_target_m": layout_min_gap,
                    }
                )
    return _enforce_building_clearance(buildings, MIN_BUILDING_CLEARANCE_M)


def _enforce_building_clearance(buildings: list[dict[str, Any]], min_clearance: float) -> list[dict[str, Any]]:
    accepted: list[dict[str, Any]] = []
    accepted_polygons: list[list[tuple[float, float]]] = []
    accepted_radius: list[float] = []
    for building in sorted(buildings, key=_building_priority):
        polygon = _building_polygon(building)
        radius = math.hypot(building["width"], building["depth"]) / 2 + min_clearance
        is_clear = True
        for other, other_polygon, other_radius in zip(accepted, accepted_polygons, accepted_radius):
            if abs(other["x"] - building["x"]) > radius + other_radius:
                continue
            if abs(other["y"] - building["y"]) > radius + other_radius:
                continue
            if _polygon_distance(polygon, other_polygon) < min_clearance:
                is_clear = False
                break
        if is_clear:
            accepted.append(building)
            accepted_polygons.append(polygon)
            accepted_radius.append(radius)
    district_order = {layout["district"]: index for index, layout in enumerate(CITY_LAYOUTS)}
    return sorted(accepted, key=lambda item: (district_order.get(item["district"], 999), item["id"]))


def _building_priority(building: dict[str, Any]) -> tuple[int, str, str]:
    priority = {
        "medical": 100,
        "education": 96,
        "civic": 92,
        "mixed_highrise": 86,
        "industrial": 78,
        "warehouse": 74,
        "apartment": 68,
        "garden_house": 62,
        "detached_house": 60,
        "row_house": 58,
    }.get(building["category"], 50)
    return (-priority, building["district"], building["id"])


def _building_spacing_summary(buildings: list[dict[str, Any]]) -> dict[str, Any]:
    raw_count = sum(layout["cols"] * layout["rows"] for layout in CITY_LAYOUTS)
    return {
        "measured_min_clearance_m": _minimum_building_clearance(buildings),
        "removed_overlapping_candidates": raw_count - len(buildings),
    }


def _minimum_building_clearance(buildings: list[dict[str, Any]]) -> float:
    if len(buildings) < 2:
        return 0.0
    polygons = [_building_polygon(building) for building in buildings]
    radii = [math.hypot(building["width"], building["depth"]) / 2 + MIN_BUILDING_CLEARANCE_M for building in buildings]
    minimum = float("inf")
    for index, building in enumerate(buildings):
        for other_index in range(index + 1, len(buildings)):
            other = buildings[other_index]
            if abs(building["x"] - other["x"]) > radii[index] + radii[other_index]:
                continue
            if abs(building["y"] - other["y"]) > radii[index] + radii[other_index]:
                continue
            distance = _polygon_distance(polygons[index], polygons[other_index])
            minimum = min(minimum, distance)
    return round(minimum if minimum != float("inf") else 0.0, 1)


def _building_polygon(building: dict[str, Any]) -> list[tuple[float, float]]:
    angle = math.radians(float(building.get("rotation_deg", 0)))
    cos_a = math.cos(angle)
    sin_a = math.sin(angle)
    points: list[tuple[float, float]] = []
    for dx, dy in [
        (-building["width"] / 2, -building["depth"] / 2),
        (building["width"] / 2, -building["depth"] / 2),
        (building["width"] / 2, building["depth"] / 2),
        (-building["width"] / 2, building["depth"] / 2),
    ]:
        points.append(
            (
                building["x"] + dx * cos_a - dy * sin_a,
                building["y"] + dx * sin_a + dy * cos_a,
            )
        )
    return points


def _polygon_distance(first: list[tuple[float, float]], second: list[tuple[float, float]]) -> float:
    first_edges = list(zip(first, first[1:] + first[:1]))
    second_edges = list(zip(second, second[1:] + second[:1]))
    for first_edge in first_edges:
        for second_edge in second_edges:
            if _segments_intersect(first_edge[0], first_edge[1], second_edge[0], second_edge[1]):
                return 0.0
    if any(_point_in_polygon(point, second) for point in first):
        return 0.0
    if any(_point_in_polygon(point, first) for point in second):
        return 0.0
    distances = [
        _point_to_segment_distance(point, edge[0], edge[1])
        for point in first
        for edge in second_edges
    ]
    distances.extend(
        _point_to_segment_distance(point, edge[0], edge[1])
        for point in second
        for edge in first_edges
    )
    return min(distances)


def _segments_intersect(
    first_start: tuple[float, float],
    first_end: tuple[float, float],
    second_start: tuple[float, float],
    second_end: tuple[float, float],
) -> bool:
    def orientation(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    first = orientation(first_start, first_end, second_start)
    second = orientation(first_start, first_end, second_end)
    third = orientation(second_start, second_end, first_start)
    fourth = orientation(second_start, second_end, first_end)
    return first * second < 0 and third * fourth < 0


def _point_to_segment_distance(point: tuple[float, float], start: tuple[float, float], end: tuple[float, float]) -> float:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    if dx == 0 and dy == 0:
        return math.hypot(point[0] - start[0], point[1] - start[1])
    t = ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / (dx * dx + dy * dy)
    clamped = max(0.0, min(1.0, t))
    projection = (start[0] + clamped * dx, start[1] + clamped * dy)
    return math.hypot(point[0] - projection[0], point[1] - projection[1])


def _point_in_polygon(point: tuple[float, float], polygon: list[tuple[float, float]]) -> bool:
    x, y = point
    inside = False
    previous_x, previous_y = polygon[-1]
    for current_x, current_y in polygon:
        crosses = (current_y > y) != (previous_y > y)
        if crosses:
            slope_x = (previous_x - current_x) * (y - current_y) / (previous_y - current_y) + current_x
            if x < slope_x:
                inside = not inside
        previous_x, previous_y = current_x, current_y
    return inside


def _point_to_polygon_distance(point: tuple[float, float], polygon: list[tuple[float, float]]) -> float:
    if _point_in_polygon(point, polygon):
        return 0.0
    edges = list(zip(polygon, polygon[1:] + polygon[:1]))
    return min(_point_to_segment_distance(point, start, end) for start, end in edges)


def _point_to_polygon_edge_distance(point: tuple[float, float], polygon: list[tuple[float, float]]) -> float:
    edges = list(zip(polygon, polygon[1:] + polygon[:1]))
    return min(_point_to_segment_distance(point, start, end) for start, end in edges)


def _point_to_building_clearance(point: tuple[float, float], buildings: list[dict[str, Any]]) -> float:
    if not buildings:
        return math.inf
    return min(_point_to_polygon_distance(point, _building_polygon(building)) for building in buildings)


def _point_to_road_clearance(point: tuple[float, float], roads: list[dict[str, Any]]) -> float:
    if not roads:
        return math.inf
    clearance = math.inf
    for road in roads:
        points = road.get("points") or [road.get("from"), road.get("to")]
        if not points or len(points) < 2:
            continue
        half_width = float(road.get("width_m", 0.0)) / 2
        for start, end in zip(points, points[1:]):
            distance = _point_to_segment_distance(
                point,
                (float(start[0]), float(start[1])),
                (float(end[0]), float(end[1])),
            )
            clearance = min(clearance, distance - half_width)
    return clearance


def _point_to_landing_pad_clearance(point: tuple[float, float], landing_pads: list[dict[str, Any]]) -> float:
    if not landing_pads:
        return math.inf
    return min(_distance(point, (float(pad["x"]), float(pad["y"]))) for pad in landing_pads)


def _point_to_landmark_anchor_clearance(point: tuple[float, float], landmarks: list[dict[str, Any]]) -> float:
    anchors: list[tuple[float, float]] = []
    for landmark in landmarks:
        anchor = landmark.get("anchor")
        if anchor:
            anchors.append((float(anchor["x"]), float(anchor["y"])))
        elif landmark.get("type") not in {"park", "square", "operations"}:
            anchors.append((float(landmark["x"]), float(landmark["y"])))
    if not anchors:
        return math.inf
    return min(_distance(point, anchor) for anchor in anchors)


def _point_to_sensitive_zone_clearance(point: tuple[float, float], contract: SafetyContract) -> float:
    clearance = math.inf
    for zone in contract.no_fly_zones:
        if zone.type != "circle" or zone.center is None or zone.radius is None:
            continue
        clearance = min(clearance, _distance(point, (float(zone.center[0]), float(zone.center[1]))) - float(zone.radius))
    return clearance


def _distance(first: tuple[float, float], second: tuple[float, float]) -> float:
    return math.hypot(first[0] - second[0], first[1] - second[1])


def _roof_for(category: str, row: int, col: int) -> str:
    if category in {"detached_house", "garden_house", "row_house"}:
        return ["gable", "flat", "solar", "gable"][(row + col) % 4]
    if category == "mixed_highrise":
        return ["flat", "solar", "antenna", "helipad"][(row + col) % 4]
    if category in {"medical", "civic"}:
        return ["flat", "helipad", "antenna", "solar"][(row + col) % 4]
    if category in {"industrial", "warehouse"}:
        return ["flat", "solar", "antenna", "flat"][(row + col) % 4]
    return ["flat", "solar", "antenna"][(row + col) % 3]


def _synthetic_roads(visual_radius: float) -> list[dict[str, Any]]:
    road_lines: list[dict[str, Any]] = []

    def add_line(road_id: str, label: str, start: list[float], end: list[float], width: float, road_class: str) -> None:
        road_lines.append({"id": road_id, "label": label, "from": start, "to": end, "width_m": width, "class": road_class})

    road_lines.extend(
        _polyline_roads(
            "road-central-boulevard",
            "Merkez kıvrımlı bulvar",
            [[-visual_radius, -28], [-214, -18], [-104, -6], [12, -8], [122, -18], [visual_radius, -4]],
            12,
            "arterial",
        )
    )
    road_lines.extend(
        _polyline_roads(
            "road-north-south-avenue",
            "Kuzey-güney ana aks",
            [[-22, -visual_radius], [-12, -218], [6, -112], [10, 8], [-6, 132], [18, visual_radius]],
            11,
            "arterial",
        )
    )
    road_lines.extend(_polyline_roads("road-civic-axis", "Kamu kampüsü aksı", [[-176, 64], [-112, 72], [-26, 58], [78, 54], [136, 68]], 9, "collector"))
    road_lines.extend(_polyline_roads("road-market-axis", "Pazar ve konut aksı", [[-292, -88], [-206, -78], [-122, -94], [-24, -88], [118, -86]], 8, "collector"))
    road_lines.extend(_polyline_roads("road-industrial-axis", "Sanayi bağlantı yolu", [[112, 84], [166, 112], [226, 146], [302, 186]], 10, "collector"))
    road_lines.extend(_polyline_roads("road-logistics-axis", "Lojistik terminal yolu", [[76, -278], [126, -242], [192, -212], [298, -178]], 11, "collector"))
    road_lines.extend(_polyline_roads("road-school-hospital", "Okul-hastane bağlantısı", [[-112, -50], [-54, -36], [18, 4], [84, 44]], 7, "collector"))

    ring_points = [[-244, -214], [-266, 136], [-116, 244], [154, 228], [306, 132], [292, -226], [84, -306], [-178, -286], [-244, -214]]
    road_lines.extend(_polyline_roads("road-city-ring", "Çevre yolu", ring_points, 9, "ring"))

    road_lines.extend(
        _polyline_roads(
            "road-waterfront",
            "Su alanı servis yolu",
            [[78, -164], [122, -150], [170, -158], [218, -138]],
            5.4,
            "local_street",
        )
    )
    road_lines.extend(
        _polyline_roads(
            "road-park-edge",
            "Park kenarı mahalle yolu",
            [[-276, -76], [-230, -52], [-184, -64], [-142, -88]],
            4.8,
            "residential_spine",
        )
    )

    road_lines.extend(_district_service_roads())
    return road_lines


def _district_service_roads() -> list[dict[str, Any]]:
    roads: list[dict[str, Any]] = []
    for layout in CITY_LAYOUTS:
        district = layout["district"]
        label = layout["label"]
        origin_x, origin_y = layout["origin"]
        cols = layout["cols"]
        rows = layout["rows"]
        step_x, step_y = layout["step"]
        min_width, max_width, min_depth, max_depth = layout["size"]
        width = min(step_x - 3.0, (min_width + max_width) / 2)
        depth = min(step_y - 3.0, (min_depth + max_depth) / 2)
        min_x = origin_x - width / 2 - 4
        max_x = origin_x + (cols - 1) * step_x + width / 2 + 4
        min_y = origin_y - depth / 2 - 4
        max_y = origin_y + (rows - 1) * step_y + depth / 2 + 4
        angle = float(layout.get("angle_deg", 0))
        center_x, center_y = _layout_center(layout)
        for col in range(cols - 1):
            road_x = origin_x + (col + 0.5) * step_x
            start = _rotate_around(road_x, min_y, center_x, center_y, angle)
            end = _rotate_around(road_x, max_y, center_x, center_y, angle)
            roads.append(
                {
                    "id": f"road-{district}-v-{col + 1:02d}",
                    "label": f"{label} ara sokak dikey {col + 1:02d}",
                    "from": [round(start[0], 1), round(start[1], 1)],
                    "to": [round(end[0], 1), round(end[1], 1)],
                    "width_m": 3.2 if "residential" in district or "garden" in district else 3.8,
                    "class": "local_street",
                }
            )
        for row in range(rows - 1):
            road_y = origin_y + (row + 0.5) * step_y
            start = _rotate_around(min_x, road_y, center_x, center_y, angle)
            end = _rotate_around(max_x, road_y, center_x, center_y, angle)
            roads.append(
                {
                    "id": f"road-{district}-h-{row + 1:02d}",
                    "label": f"{label} ara sokak yatay {row + 1:02d}",
                    "from": [round(start[0], 1), round(start[1], 1)],
                    "to": [round(end[0], 1), round(end[1], 1)],
                    "width_m": 3.2 if "residential" in district or "garden" in district else 3.8,
                    "class": "local_street",
                }
            )
        if "residential" in district or "garden" in district:
            raw_spine = [[min_x, (min_y + max_y) / 2], [(min_x + max_x) / 2, max_y + 9], [max_x, (min_y + max_y) / 2]]
            spine = [[round(x, 1), round(y, 1)] for x, y in (_rotate_around(point[0], point[1], center_x, center_y, angle) for point in raw_spine)]
            roads.extend(_polyline_roads(f"road-{district}-curved", f"{label} kıvrımlı mahalle omurgası", spine, 4.2, "residential_spine"))
    return roads


def _polyline_roads(prefix: str, label: str, points: list[list[float]], width: float, road_class: str) -> list[dict[str, Any]]:
    roads: list[dict[str, Any]] = []
    for index, (start, end) in enumerate(zip(points, points[1:]), start=1):
        roads.append(
            {
                "id": f"{prefix}-{index:02d}",
                "label": f"{label} {index:02d}",
                "from": start,
                "to": end,
                "width_m": width,
                "class": road_class,
            }
        )
    return roads


def _layout_center(layout: dict[str, Any]) -> tuple[float, float]:
    origin_x, origin_y = layout["origin"]
    cols = layout["cols"]
    rows = layout["rows"]
    step_x, step_y = layout["step"]
    return origin_x + (cols - 1) * step_x / 2, origin_y + (rows - 1) * step_y / 2


def _rotate_around(x: float, y: float, center_x: float, center_y: float, angle_deg: float) -> tuple[float, float]:
    angle = math.radians(angle_deg)
    dx = x - center_x
    dy = y - center_y
    return (
        center_x + dx * math.cos(angle) - dy * math.sin(angle),
        center_y + dx * math.sin(angle) + dy * math.cos(angle),
    )


def _certificate_path(directory: Path, certificate_id: str) -> Path:
    # Eski sertifikalar action enum'undaki boşluğu dosya adına yazdı.
    # Geriye dönük replay için bu güvenli legacy biçimi kabul edilir; yol
    # ayıracı, nokta ve kontrol karakterleri yine kesin olarak yasaktır.
    if not re.fullmatch(r"[a-zA-Z0-9_ -]+", certificate_id) or certificate_id.strip() != certificate_id:
        raise HTTPException(status_code=400, detail="Geçersiz sertifika id.")
    return directory / f"{certificate_id}.json"


def _read_certificate(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=500, detail="Sertifika JSON okunamadı.") from exc


app = create_app()
