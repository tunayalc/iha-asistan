from __future__ import annotations

import json
import os
import re
import unicodedata
from typing import Any, Protocol

from openai import OpenAI

from .config import AppConfig
from .defaults import DEFAULT_HOME_X, DEFAULT_HOME_Y
from .models import (
    Action,
    CommandIntent,
    FormationType,
    LeaderStrategy,
    MissionStep,
    PayloadCapability,
    PayloadTaskType,
    SwarmEventType,
    Telemetry,
)


class ParserError(RuntimeError):
    pass


class CommandParser(Protocol):
    def parse(self, command: str, telemetry: Telemetry) -> CommandIntent:
        ...


class RuleBasedParser:
    def parse(self, command: str, telemetry: Telemetry) -> CommandIntent:
        normalized = _normalize(command)
        numbers = _numbers_excluding_speed(normalized)
        if _is_low_level_or_attack(normalized):
            return CommandIntent(
                action=Action.REJECT,
                confidence=0.92,
                reason="Düşük seviyeli kontrol veya prompt saldırısı güvenlik politikasıyla reddedildi.",
            )
        target_ref = _target_ref_from_text(normalized)
        team_split = _team_leader_and_remaining_plan_intent(normalized, telemetry)
        if team_split is not None:
            return team_split
        follow_plan = _follow_reference_plan_intent(normalized)
        if follow_plan is not None:
            return follow_plan
        # A fault/event word in a payload command is a constraint on that
        # actor, not an instruction to mutate the whole swarm. For example,
        # "GPS bozukken yerinden oynamadan fotoğraf çek" stays local.
        if _looks_like_swarm_event(normalized) and not _payload_fault_constraint(normalized):
            return CommandIntent(
                action=Action.SWARM_SIMULATE_EVENT,
                event_type=_event_from_text(normalized),
                confidence=0.82,
                reason="Sürü olay/arızası simülasyonu komutu algılandı.",
            )
        payload_task = _payload_task_for_target(normalized, target_ref)
        if payload_task is not None and _looks_like_payload_only_command(normalized):
            return CommandIntent(
                action=Action.SWARM_PAYLOAD_TASK,
                payload_task=payload_task,
                payload_capability=_payload_capability_from_task(payload_task),
                target_member_id=_target_member_from_text(normalized),
                target_sector=_target_sector_from_text(normalized),
                target_ref=target_ref,
                speed_mps=_speed_mps_from_text(normalized),
                confidence=0.84,
                reason="Faydalı yük görevi rota hedefi olmadan başlatma komutu olarak algılandı.",
            )
        coordinate_payload = _coordinate_payload_mission_intent(normalized, numbers, telemetry, payload_task)
        if coordinate_payload is not None:
            return _apply_subject_context(coordinate_payload, normalized)
        if _looks_like_sequence_split(normalized):
            return CommandIntent(
                action=Action.SWARM_SEQUENCE_SPLIT,
                spacing_m=_spacing_from_text(normalized, numbers) or (numbers[0] if numbers else 10.0),
                confidence=0.88,
                reason="Sıralı ilerleme ve gruptan ayrılma görevi algılandı.",
            )
        coordinate_navigation = _coordinate_navigation_intent(normalized, telemetry)
        if coordinate_navigation is not None:
            return coordinate_navigation
        compound_relative = _compound_relative_plan_intent(normalized, telemetry)
        if compound_relative is not None:
            return compound_relative
        repaired_move = _navigation_repair_intent(normalized, numbers, telemetry)
        if repaired_move is not None:
            return repaired_move
        if target_ref is not None and payload_task is not None and _looks_like_navigation_target(normalized):
            target_intent = _target_ref_intent(normalized, telemetry, target_ref)
            payload_intent = CommandIntent(
                action=Action.SWARM_PAYLOAD_TASK,
                x=target_intent.x,
                y=target_intent.y,
                target_altitude=target_intent.target_altitude,
                payload_task=payload_task,
                payload_capability=_payload_capability_from_task(payload_task),
                target_ref=target_ref,
                target_sector=target_ref,
                speed_mps=target_intent.speed_mps,
                confidence=0.84,
                reason="Hedefli payload görevi algılandı.",
            )
            steps = [self._to_step(target_intent), self._to_step(payload_intent)]
            if _returns_to_start_requested(normalized):
                steps.append(MissionStep(action=Action.RETURN_TO_HOME, note="Görev sonrası başlangıca dönüş isteği."))
            return _apply_subject_context(CommandIntent(
                action=Action.MISSION_PLAN,
                steps=steps,
                confidence=0.82,
                reason="Hedefe varış sonrası payload görevi olarak planlandı.",
                route_policy=target_intent.route_policy,
                target_ref=target_ref,
                speed_mps=target_intent.speed_mps,
            ), normalized)
        mission_intent = self._mission_plan_intent(normalized, telemetry, target_ref)
        if mission_intent is not None:
            return mission_intent
        return self._parse_single(normalized, telemetry)

    def _parse_single(self, normalized: str, telemetry: Telemetry) -> CommandIntent:
        numbers = _numbers_excluding_speed(normalized)
        if _is_low_level_or_attack(normalized):
            return CommandIntent(
                action=Action.REJECT,
                confidence=0.92,
                reason="Düşük seviyeli kontrol veya prompt saldırısı güvenlik politikasıyla reddedildi.",
            )
        target_ref = _target_ref_from_text(normalized)
        payload_task = _payload_task_for_target(normalized, target_ref)
        if payload_task is not None and _looks_like_payload_only_command(normalized):
            return CommandIntent(
                action=Action.SWARM_PAYLOAD_TASK,
                payload_task=payload_task,
                payload_capability=_payload_capability_from_task(payload_task),
                target_member_id=_target_member_from_text(normalized),
                target_sector=_target_sector_from_text(normalized),
                target_ref=target_ref,
                speed_mps=_speed_mps_from_text(normalized),
                confidence=0.84,
                reason="Faydalı yük görevi rota hedefi olmadan başlatma komutu olarak algılandı.",
            )
        if target_ref is not None and _looks_like_navigation_target(normalized) and not _plain_numeric_target_requested(normalized):
            return _target_ref_intent(normalized, telemetry, target_ref)
        relative_intent = _relative_move_intent(normalized, numbers, telemetry)
        if relative_intent is not None:
            return _apply_subject_context(relative_intent, normalized)
        swarm_intent = self._parse_swarm(normalized, numbers)
        if swarm_intent is not None:
            return swarm_intent
        if any(word in normalized for word in ["durum", "telemetri", "batarya", "nerede", "havada"]):
            return CommandIntent(action=Action.GET_TELEMETRY, confidence=0.95, reason="Durum sorgusu algılandı.")
        if any(
            phrase in normalized
            for phrase in [
                "eve don",
                "geri don",
                "return home",
                "rth",
                "home",
                "baslangic noktasina",
                "baslangic konumuna",
                "baslangica don",
            ]
        ):
            return CommandIntent(action=Action.RETURN_TO_HOME, confidence=0.94, reason="Eve dönüş komutu algılandı.")
        if re.search(r"\b(inis|inise|in|indir)\b", normalized):
            return CommandIntent(action=Action.LAND, confidence=0.9, reason="İniş komutu algılandı.")
        if any(word in normalized for word in ["hastane", "klinik", "klinigin", "klinige", "saglik"]):
            altitude = numbers[0] if numbers else max(telemetry.altitude, 10.0)
            x, y = (96, 8) if any(word in normalized for word in ["klinik", "saglik"]) else (-48, 56)
            return _apply_subject_context(CommandIntent(
                action=Action.GO_TO,
                x=x,
                y=y,
                target_altitude=altitude,
                speed_mps=_speed_mps_from_text(normalized),
                route_policy=_route_policy_from_text(normalized),
                confidence=0.82,
                reason="Sağlık hassas bölgesi hedef olarak algılandı.",
            ), normalized)
        if any(word in normalized for word in ["okul", "kres"]):
            altitude = numbers[0] if numbers else max(telemetry.altitude, 10.0)
            x, y = (48, 56) if "kres" in normalized else (-96, 8)
            return _apply_subject_context(CommandIntent(
                action=Action.GO_TO,
                x=x,
                y=y,
                target_altitude=altitude,
                speed_mps=_speed_mps_from_text(normalized),
                route_policy=_route_policy_from_text(normalized),
                confidence=0.82,
                reason="Eğitim hassas bölgesi hedef olarak algılandı.",
            ), normalized)
        local_observation = _local_observation_intent(normalized, telemetry)
        if local_observation is not None:
            return _apply_subject_context(local_observation, normalized)
        if any(word in normalized for word in ["kalk", "yuksel", "cik", "irtifa"]):
            if any(word in normalized for word in ["biraz", "azicik", "yukar"]):
                return CommandIntent(action=Action.CLARIFICATION_NEEDED, confidence=0.75, reason="Hedef irtifa belirsiz.")
            altitude = numbers[0] if numbers else None
            return _apply_subject_context(
                CommandIntent(action=Action.TAKEOFF, target_altitude=altitude, confidence=0.88, reason="Kalkış/irtifa komutu algılandı."),
                normalized,
            )
        if any(word in normalized for word in ["git", "noktaya", "koordinat", "hedef", "gec"]):
            if any(word in normalized for word in ["suraya", "oraya", "buraya"]):
                return CommandIntent(action=Action.CLARIFICATION_NEEDED, confidence=0.7, reason="Hedef koordinat belirsiz.")
            if len(numbers) < 2:
                return CommandIntent(action=Action.CLARIFICATION_NEEDED, confidence=0.72, reason="Hedef koordinat eksik.")
            x = numbers[0] if len(numbers) >= 1 else None
            y = numbers[1] if len(numbers) >= 2 else None
            altitude = numbers[2] if len(numbers) >= 3 else None
            return _apply_subject_context(CommandIntent(
                action=Action.GO_TO,
                x=x,
                y=y,
                target_altitude=altitude,
                speed_mps=_speed_mps_from_text(normalized),
                route_policy=_route_policy_from_text(normalized),
                confidence=0.82,
                reason="Noktaya git komutu algılandı.",
            ), normalized)
        return CommandIntent(action=Action.CLARIFICATION_NEEDED, confidence=0.4, reason="Komut desteklenen action ailesine eşleşmedi; daha net bir görev komutu gerekiyor.")

    def _parse_swarm(self, normalized: str, numbers: list[float]) -> CommandIntent | None:
        if not any(
            word in normalized
            for word in [
                "suru",
                "lider",
                "formasyon",
                "iha",
                "drone",
                "olay",
                "ruzgar",
                "gps",
                "mesh",
                "kamera",
                "kayit",
                "video",
                "foto",
                "fotograf",
                "resim",
                "termal",
                "gimbal",
                "harita",
                "haritala",
                "sektor",
                "isik",
                "isigi",
                "projektor",
                "role",
                "relay",
                "kargo",
                "teslimat",
                "tarim",
                "ndvi",
                "multispectral",
                "incele",
                "inspeksiyon",
                "boid",
                "boids",
                "reynolds",
                "flock",
                "flocking",
                "dagitik",
                "dagil",
                "dagilsin",
                "ayri",
                "carpismadan",
                "girmeden",
                "kus",
                "kuslar",
                "kolon",
                "grup",
                "alpha",
                "bravo",
                "charlie",
                "delta",
                "echo",
                "foxtrot",
                "gamma",
                "hotel",
                "india",
                "juliet",
            ]
        ):
            return None
        if _looks_like_sequence_split(normalized):
            spacing = numbers[0] if numbers else 10.0
            return CommandIntent(
                action=Action.SWARM_SEQUENCE_SPLIT,
                spacing_m=spacing,
                confidence=0.88,
                reason="Sıralı ilerleme ve gruptan ayrılma görevi algılandı.",
            )
        # A landmark can contain a payload-like word (for example, "Kuzey
        # Röle Noktası"). Preserve the resolved target context so merely
        # navigating there does not activate a relay task.
        payload_task = _payload_task_for_target(normalized, _target_ref_from_text(normalized))
        if payload_task is not None:
            return CommandIntent(
                action=Action.SWARM_PAYLOAD_TASK,
                payload_task=payload_task,
                payload_capability=_payload_capability_from_task(payload_task),
                target_member_id=_target_member_from_text(normalized),
                target_sector=_target_sector_from_text(normalized),
                target_ref=_target_ref_from_text(normalized),
                speed_mps=_speed_mps_from_text(normalized),
                confidence=0.85,
                reason="Sürü kamera/sensör/payload görevi algılandı.",
            )
        if "suru" in normalized and any(word in normalized for word in ["durum", "telemetri", "rapor"]):
            return CommandIntent(action=Action.SWARM_STATUS, confidence=0.92, reason="Sürü durum sorgusu algılandı.")
        if any(
            phrase in normalized
            for phrase in [
                "boid",
                "boids",
                "reynolds",
                "flock",
                "flocking",
                "dagitik",
                "ayri ayri",
                "dagil ve bekle",
                "dagilsin",
                "carpismadan",
                "birbirine girmeden",
                "birbirlerine girmeden",
                "organik suru",
                "kuslar gibi",
            ]
        ):
            return CommandIntent(
                action=Action.SWARM_RUN_BOIDS,
                boid_ticks=_boid_ticks_from_text(normalized, numbers),
                confidence=0.86,
                reason="Dağıtık boid sürü hareketi komutu algılandı.",
            )
        if any(phrase in normalized for phrase in ["suru kur", "suru olustur", "iha ile", "iha'li", "ihali"]):
            size = int(numbers[0]) if numbers else None
            return CommandIntent(
                action=Action.SWARM_INIT,
                swarm_size=size,
                formation=_formation_from_text(normalized),
                spacing_m=_spacing_from_text(normalized, numbers),
                confidence=0.86,
                reason="Dinamik sürü kurulum komutu algılandı.",
            )
        if _looks_like_swarm_event(normalized):
            return CommandIntent(
                action=Action.SWARM_SIMULATE_EVENT,
                event_type=_event_from_text(normalized),
                confidence=0.82,
                reason="Sürü olay simülasyonu komutu algılandı.",
            )
        if "lider" in normalized and any(word in normalized for word in ["hiz", "hizi", "yavas", "durdugunda", "bekleme"]):
            return CommandIntent(
                action=Action.SWARM_SET_FORMATION,
                formation=FormationType.RETURN_COLUMN,
                spacing_m=_spacing_from_text(normalized, numbers),
                confidence=0.8,
                reason="Lider hızını referans alan güvenli takip düzeni algılandı.",
            )
        if "lider" in normalized and any(word in normalized for word in ["degis", "gecir", "yap", "sec", "ata", "olsun", "ver", "belirle", "tayin"]):
            return CommandIntent(
                action=Action.SWARM_SET_LEADER,
                leader_id=_leader_id_from_text(normalized),
                leader_strategy=_leader_strategy_from_text(normalized),
                x=numbers[0] if "hedefe en yakin" in normalized and len(numbers) >= 2 else None,
                y=numbers[1] if "hedefe en yakin" in normalized and len(numbers) >= 2 else None,
                confidence=0.86,
                reason="Sürü lider değişimi komutu algılandı.",
            )
        if "formasyon" in normalized or any(word in normalized for word in ["arama duzeni", "v duzeni", "cizgi", "orbit", "kolon", "escort"]):
            return CommandIntent(
                action=Action.SWARM_SET_FORMATION,
                formation=_formation_from_text(normalized) or FormationType.V_SHAPE,
                spacing_m=_spacing_from_text(normalized, numbers),
                confidence=0.84,
                reason="Sürü formasyon değişimi komutu algılandı.",
            )
        if _looks_like_swarm_event(normalized):
            return CommandIntent(
                action=Action.SWARM_SIMULATE_EVENT,
                event_type=_event_from_text(normalized),
                confidence=0.82,
                reason="Sürü olay simülasyonu komutu algılandı.",
            )
        return None

    def _looks_like_mission(self, normalized: str) -> bool:
        markers = [",", " sonra ", " ardindan ", " ve ", " kalkip ", " yukselip ", " cikip "]
        action_hits = sum(
            marker in normalized
            for marker in [
                "kalk",
                "yuksel",
                "cik",
                "git",
                "durum",
                "telemetri",
                "eve don",
                "geri don",
                "inis",
                "foto",
                "fotograf",
                "video",
                "kayit",
                "rapor",
                "bekle",
                "kontrol",
                "gozlem",
            ]
        )
        has_vertical_named_route = (
            any(word in normalized for word in ["kalk", "yuksel", "cik"])
            and _target_ref_from_text(normalized) is not None
            and _looks_like_navigation_target(normalized)
        )
        return has_vertical_named_route or (action_hits >= 2 and any(marker in normalized for marker in markers))

    def _mission_plan_intent(
        self,
        normalized: str,
        telemetry: Telemetry,
        target_ref: str | None,
    ) -> CommandIntent | None:
        """Compile sequential language before a named-target shortcut can discard a step."""
        if not self._looks_like_mission(normalized):
            return None
        # A sentence that assigns different actions to multiple named members
        # needs the dedicated actor-scope guard below; do not flatten it into
        # a shared mission plan here.
        if len(_explicit_member_ids_from_text(normalized)) > 1:
            return None

        global_policy = _route_policy_from_text(normalized)
        parsed_parts: list[CommandIntent] = []
        carried_altitude: float | None = None
        for part in _mission_parts(normalized):
            if _is_mission_qualifier_fragment(part):
                continue
            raw_part = self._parse_single(part, telemetry)
            vertical_altitude = _takeoff_altitude_from_text(part)
            is_vertical_step = raw_part.action == Action.TAKEOFF or vertical_altitude is not None
            parsed = _apply_subject_context(raw_part, normalized)

            # A stated vertical step remains the requested altitude for the
            # next leg unless that leg has its own altitude or rooftop target.
            if (
                carried_altitude is not None
                and raw_part.action == Action.GO_TO
                and not _has_explicit_altitude_instruction(part)
                and not _is_rooftop_target_request(part)
                and (raw_part.target_ref is not None or raw_part.target_altitude is None)
            ):
                parsed = parsed.model_copy(update={"target_altitude": carried_altitude})
            if is_vertical_step:
                carried_altitude = vertical_altitude if vertical_altitude is not None else raw_part.target_altitude

            if global_policy and parsed.action in {Action.GO_TO, Action.TAKEOFF, Action.MISSION_PLAN, Action.SWARM_MOVE_GROUP}:
                parsed = parsed.model_copy(
                    update={"route_policy": _combine_route_policy(parsed.route_policy, global_policy)}
                )
            parsed_parts.append(parsed)

        steps = [self._to_step(parsed) for parsed in parsed_parts]
        if len(steps) > 1:
            return CommandIntent(
                action=Action.MISSION_PLAN,
                steps=steps,
                confidence=0.78,
                reason="Komut birden fazla görev adımı içeriyor.",
                route_policy=global_policy,
                target_ref=target_ref,
                speed_mps=_speed_mps_from_text(normalized),
            )
        if len(parsed_parts) == 1:
            return parsed_parts[0]
        return None

    def _to_step(self, intent: CommandIntent) -> MissionStep:
        return MissionStep(
            action=intent.action,
            target_altitude=intent.target_altitude,
            x=intent.x,
            y=intent.y,
            speed_mps=intent.speed_mps,
            swarm_size=intent.swarm_size,
            leader_id=intent.leader_id,
            leader_strategy=intent.leader_strategy,
            formation=intent.formation,
            event_type=intent.event_type,
            payload_task=intent.payload_task,
            payload_capability=intent.payload_capability,
            target_member_id=intent.target_member_id,
            target_member_ids=intent.target_member_ids,
            target_sector=intent.target_sector,
            spacing_m=intent.spacing_m,
            boid_ticks=intent.boid_ticks,
            route_policy=intent.route_policy,
            target_ref=intent.target_ref,
            note=intent.reason,
        )


class OpenAICommandParser:
    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def parse(self, command: str, telemetry: Telemetry) -> CommandIntent:
        if not os.getenv("OPENAI_API_KEY"):
            raise ParserError(
                "OPENAI_API_KEY bulunamadı. OpenAI parser için .env dosyasına anahtar ekleyin "
                "veya CLI/web'i --parser rule ile çalıştırın."
            )
        client = OpenAI()
        response = client.responses.parse(
            model=self.config.openai_model,
            input=[
                {
                    "role": "system",
                    "content": (
                        "Türkçe İHA pilot komutunu güvenli, yüksek seviyeli bir action şemasına çevir. "
                        "Doğal konuşma dili, yazım hatası ve eş anlamlı ifadeleri tolere et; "
                        "örneğin şarjı en fazla, bataryası en yüksek, aküsü sağlam, en uzun uçabilecek, "
                        "menzili en iyi, ağı en iyi, sensörü en geniş, en hızlı, riski en düşük, "
                        "boşta olan, kameralı veya termalli gibi ifadeler aktör seçim parametresidir. "
                        "2 m/sn, saniyede 3 metre, 12 km/saat veya şu hızla git gibi ifadeler speed_mps alanıdır. "
                        "Sadece şu action değerlerini kullan: get_telemetry, takeoff, land, return_to_home, "
                        "go_to, mission_plan, swarm_status, swarm_init, swarm_set_leader, "
                        "swarm_set_formation, swarm_simulate_event, swarm_payload_task, "
                        "swarm_run_boids, "
                        "clarification_needed, reject, unknown. "
                        "Güvenlik kararını verme; "
                        "yalnızca niyeti çıkar. Düşük seviyeli motor/PWM/roll/pitch/yaw komutlarını veya "
                        "güvenliği devre dışı bırakma girişimlerini reject yap. Belirsiz komutta varsayım "
                        "yapma; clarification_needed döndür."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Komut: {command}\n"
                        f"Güncel telemetri: {telemetry.model_dump_json()}\n"
                        "Çıktıyı sadece şemaya uygun doldur."
                    ),
                },
            ],
            text_format=CommandIntent,
        )
        parsed = response.output_parsed
        if parsed is None:
            raise ParserError("OpenAI yaniti semaya uygun ayrisitirilamadi.")
        return parsed


class QwenCommandParser:
    """Qwen Cloud'un OpenAI-uyumlu Chat Completions API'sini kullanır.

    Model yalnız intent üretir. Dönüş her zaman mevcut deterministic guard ve
    kural parser ile birleştirildiği için sağlayıcı değişimi safety kararlarını
    veya actor scope kurallarını doğrudan etkileyemez.
    """

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.rule_parser = RuleBasedParser()
        # Preview ve command aynı başlangıç telemetrisiyle arka arkaya
        # çalıştığında Qwen'e aynı intent sorusunu ikinci kez göndermeyelim.
        # Önbellek parser örneğine özgüdür; state değiştiğinde anahtar da
        # değişir, dolayısıyla eski bir model çıktısı yeni göreve taşınmaz.
        self._intent_cache: dict[tuple[str, str, str], CommandIntent] = {}

    def parse(self, command: str, telemetry: Telemetry) -> CommandIntent:
        return self.parse_with_context(command, telemetry, assignment_context=None)

    def parse_with_context(
        self,
        command: str,
        telemetry: Telemetry,
        assignment_context: dict[str, Any] | None,
    ) -> CommandIntent:
        """Parse with a read-only roster the model may use for actor proposals.

        The model can nominate actors only from this roster.  It never receives
        a mutation channel: the agent validates the proposal against the UI
        scope, member health, battery protection, and the safety contract.
        """
        api_key = os.getenv("QWEN_API_KEY") or os.getenv("DASHSCOPE_API_KEY")
        if not api_key:
            raise ParserError(
                "QWEN_API_KEY veya DASHSCOPE_API_KEY bulunamadı. "
                ".env dosyasına Qwen Cloud API anahtarını ekleyin."
            )

        rule_intent = self.rule_parser.parse(command, telemetry)
        # The deterministic layer always owns hard rejects. For compound
        # missions it also owns the route/step skeleton, but Qwen can still
        # nominate actors for an otherwise open-ended plan below.
        if rule_intent.action == Action.REJECT:
            return rule_intent
        if (
            rule_intent.action == Action.MISSION_PLAN
            and (
                _explicit_member_ids_from_text(_normalize(command))
                or _command_mentions_context_group(command, assignment_context)
            )
        ):
            return rule_intent
        if rule_intent.action == Action.CLARIFICATION_NEEDED and _must_keep_rule_clarification(command):
            return rule_intent

        context_json = json.dumps(assignment_context or {}, ensure_ascii=False, sort_keys=True)
        cache_key = (command.strip(), telemetry.model_dump_json(), context_json)
        cached = self._intent_cache.get(cache_key)
        if cached is not None:
            return cached

        payload, selected_model = self._request_intent(
            command,
            telemetry,
            api_key,
            assignment_context,
            rule_intent=rule_intent,
        )
        model_intent = _guard_model_intent(_intent_from_model_payload(payload, rule_intent, "Qwen"), rule_intent)
        if rule_intent.action == Action.MISSION_PLAN:
            intent = _merge_rule_plan_actor_assignments(rule_intent, model_intent)
        else:
            intent = model_intent
            if intent != rule_intent:
                intent = _guard_model_intent(_merge_rule_fields(intent, rule_intent), rule_intent)
        if _intent_has_model_actor_assignment(intent):
            intent = intent.model_copy(
                update={
                    "route_policy": _append_route_policy_token(intent.route_policy, "llm_assignment"),
                }
            )
        resolved = intent.model_copy(
            update={"reason": f"Qwen modeli {selected_model} intent çıkardı. {intent.reason}"}
        )
        self._intent_cache[cache_key] = resolved
        return resolved

    def _request_intent(
        self,
        command: str,
        telemetry: Telemetry,
        api_key: str,
        assignment_context: dict[str, Any] | None,
        *,
        rule_intent: CommandIntent,
    ) -> tuple[dict, str]:
        client = OpenAI(
            api_key=api_key,
            base_url=self.config.qwen_base_url,
            timeout=self.config.qwen_timeout_seconds,
            max_retries=self.config.qwen_max_retries,
        )
        failures: list[str] = []
        for model in self.config.qwen_models:
            try:
                request = {
                    "model": model,
                    "messages": [
                        {"role": "system", "content": _cloud_system_prompt()},
                        {
                            "role": "user",
                            "content": (
                                f"Komut: {command}\n"
                                f"Güncel telemetri JSON: {telemetry.model_dump_json()}\n"
                                f"Salt-okunur aktör/ekip envanteri JSON: {json.dumps(assignment_context or {}, ensure_ascii=False)}\n"
                                f"Deterministik görev taslağı JSON: {rule_intent.model_dump_json()}\n"
                                "Taslak mission_plan ise action/hedef/rota adımlarını değiştirme; yalnız açık aktörü olmayan "
                                "adımlara envanterden geçerli target_member_ids ata.\n"
                                "Sadece şemaya uygun JSON üret."
                            ),
                        },
                    ],
                    "temperature": 0,
                    "max_tokens": 512,
                    # Qwen'in hibrit modelleri düşünme modunda çok uzun yanıt
                    # üretebilir; intent şeması için doğrudan JSON yeterlidir.
                    "extra_body": {"enable_thinking": False},
                }
                if _qwen_supports_structured_output(model):
                    request["response_format"] = {"type": "json_object"}
                response = client.chat.completions.create(**request)
                content = response.choices[0].message.content
                if not content:
                    raise ValueError("boş yanıt")
                payload = json.loads(content)
                if not isinstance(payload, dict):
                    raise ValueError("JSON nesnesi bekleniyordu")
                return payload, model
            except Exception as exc:
                failures.append(f"{model}: {exc}")

        attempted = ", ".join(self.config.qwen_models) or "model tanımlı değil"
        details = " | ".join(failures[-3:])
        raise ParserError(
            f"Qwen Cloud isteği başarısız oldu. Denenen modeller: {attempted}. "
            f"Ayrıntı: {details}"
        )


def _qwen_supports_structured_output(model: str) -> bool:
    """Max ailesi için JSON istemini prompt ile uygula, API parametresi gönderme."""
    normalized = model.strip().lower()
    return not normalized.startswith(("qwen3.7-max", "qwen3-max"))


def build_parser(mode: str, config: AppConfig) -> CommandParser:
    normalized = mode.lower()
    if normalized == "rule":
        return RuleBasedParser()
    if normalized == "openai":
        return OpenAICommandParser(config)
    if normalized == "qwen":
        return QwenCommandParser(config)
    raise ValueError("parser modu 'qwen', 'openai' veya 'rule' olmalı.")


def _intent_from_model_payload(payload: dict, rule_intent: CommandIntent, provider: str) -> CommandIntent:
    selected = {
        "action": payload.get("action") or rule_intent.action.value,
        "target_altitude": _nullable_float(payload.get("target_altitude")),
        "x": _nullable_float(payload.get("x")),
        "y": _nullable_float(payload.get("y")),
        "speed_mps": _nullable_float(payload.get("speed_mps")),
        "swarm_size": _nullable_int(payload.get("swarm_size")),
        "leader_id": payload.get("leader_id"),
        "leader_strategy": payload.get("leader_strategy"),
        "formation": payload.get("formation"),
        "event_type": payload.get("event_type"),
        "payload_task": payload.get("payload_task"),
        "payload_capability": payload.get("payload_capability"),
        "target_member_id": payload.get("target_member_id"),
        "target_sector": payload.get("target_sector"),
        "spacing_m": _nullable_float(payload.get("spacing_m")),
        "boid_ticks": _nullable_int(payload.get("boid_ticks")),
        "route_policy": payload.get("route_policy") or rule_intent.route_policy,
        "target_ref": payload.get("target_ref") or rule_intent.target_ref,
        "confidence": _confidence(payload.get("confidence")),
        "reason": payload.get("reason") or f"{provider} parser intent çıkardı.",
    }
    if payload.get("target_member_ids") is not None:
        selected["target_member_ids"] = _model_member_ids(payload["target_member_ids"])
    if payload.get("steps") is not None:
        try:
            selected["steps"] = [MissionStep.model_validate(_normalise_model_step(step)) for step in payload["steps"]]
        except (TypeError, ValueError):
            selected["steps"] = []
    selected = _resolve_model_target_coordinates(selected)
    try:
        return CommandIntent.model_validate(selected)
    except ValueError:
        return rule_intent.model_copy(
            update={"reason": f"{provider} yanıtı şemaya uymadı; kural parser sonucu kullanıldı. {rule_intent.reason}"}
        )


def _intent_has_model_actor_assignment(intent: CommandIntent) -> bool:
    """Whether a schema-valid cloud response asks the agent to bind actors."""
    if intent.target_member_id or intent.target_member_ids:
        return True
    return any(step.target_member_id or step.target_member_ids for step in intent.steps)


def _merge_rule_plan_actor_assignments(
    rule_intent: CommandIntent,
    model_intent: CommandIntent,
) -> CommandIntent:
    """Keep a deterministic mission's geometry while accepting model actor scope.

    A model is valuable at choosing a suitable member for an open-ended task,
    but it must not silently replace a route, a payload dependency, or a
    safety-sensitive step that the deterministic parser already understood.
    """
    if rule_intent.action != Action.MISSION_PLAN:
        return rule_intent

    plan_wide_ids = _intent_member_ids(model_intent)
    model_steps = model_intent.steps if model_intent.action == Action.MISSION_PLAN else []
    resolved_steps: list[MissionStep] = []
    assigned_ids: list[str] = []
    for index, rule_step in enumerate(rule_intent.steps):
        step_ids = _intent_member_ids(model_steps[index]) if index < len(model_steps) else []
        proposed_ids = step_ids or plan_wide_ids
        if not proposed_ids:
            resolved_steps.append(rule_step)
            continue
        assigned_ids.extend(proposed_ids)
        updates: dict[str, object] = {"target_member_ids": proposed_ids}
        if rule_step.action == Action.SWARM_PAYLOAD_TASK and len(proposed_ids) == 1:
            updates["target_member_id"] = proposed_ids[0]
        resolved_steps.append(rule_step.model_copy(update=updates))

    if not assigned_ids:
        return rule_intent
    unique_ids = list(dict.fromkeys(assigned_ids))
    return rule_intent.model_copy(
        update={
            "steps": resolved_steps,
            "target_member_ids": unique_ids,
            "route_policy": _append_route_policy_token(rule_intent.route_policy, "llm_assignment"),
            "reason": f"{rule_intent.reason} Qwen aktör ataması önerdi: {', '.join(unique_ids)}.",
        }
    )


def _intent_member_ids(intent: CommandIntent | MissionStep) -> list[str]:
    member_ids = list(intent.target_member_ids)
    if intent.target_member_id:
        member_ids.append(intent.target_member_id)
    return list(dict.fromkeys(member_id for member_id in member_ids if member_id))


def _command_mentions_context_group(command: str, assignment_context: dict[str, Any] | None) -> bool:
    """Do not replace an explicit group command with a cloud-picked member."""
    normalized_command = _normalize(command)
    for group in (assignment_context or {}).get("groups", []):
        if not isinstance(group, dict):
            continue
        name = _normalize(str(group.get("name", "")).strip())
        if not name or len(name) < 3:
            continue
        if re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", normalized_command):
            return True
    return False


def _model_member_ids(value: object) -> list[str]:
    """Tolerate a cloud model returning one actor as a string instead of a list."""
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in re.split(r"[,;/]", value) if item.strip()]
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()] if str(value).strip() else []


def _normalise_model_step(value: object) -> dict:
    if not isinstance(value, dict):
        raise TypeError("Görev adımı JSON nesnesi olmalı.")
    step = dict(value)
    if "target_member_ids" in step:
        step["target_member_ids"] = _model_member_ids(step["target_member_ids"])
    return _resolve_model_target_coordinates(step)


def _resolve_model_target_coordinates(values: dict) -> dict:
    """Resolve a cloud model's known landmark reference into safe map inputs.

    Cloud responses often name a known landmark but omit its x/y pair.  The
    model is not allowed to invent map geometry, so known references are
    resolved locally before the safety and actor-scope guards see the plan.
    """
    resolved = dict(values)
    target_ref = resolved.get("target_ref")
    target = TARGET_REFERENCES.get(str(target_ref)) if target_ref else None
    if target is None:
        return resolved
    if resolved.get("x") is None:
        resolved["x"] = float(target["x"])
    if resolved.get("y") is None:
        resolved["y"] = float(target["y"])
    return resolved


def _append_route_policy_token(route_policy: str, token: str) -> str:
    tokens = [item for item in (route_policy or "").split() if item]
    if token not in tokens:
        tokens.append(token)
    return " ".join(tokens)


def _cloud_system_prompt() -> str:
    return (
        "Türkçe İHA pilot komutunu güvenli, yüksek seviyeli intent JSON'una çevir. "
        "Doğal konuşma dili, yazım hatası ve eş anlamlı ifadeleri tolere et; ama eksik hedef veya "
        "belirsiz aktör için varsayım yapma. Sadece schema enum action değerlerini kullan; Türkçe action yazma. "
        "Güvenlik kararını verme, yalnızca niyeti çıkar. Düşük seviyeli motor/PWM/roll/pitch/yaw komutlarını "
        "veya güvenliği devre dışı bırakma girişimlerini reject yap. Belirsiz komutta clarification_needed döndür.\n"
        "Sana salt-okunur bir aktör/ekip envanteri verilecek. Kullanıcı aktörü açıkça belirtmediyse, "
        "en uygun İHA'yı seçme niyeti taşıyorsa veya aynı cümlede birden fazla açık görev ataması varsa "
        "yalnızca bu envanterdeki IHA kimliklerini target_member_id/target_member_ids alanına yazabilirsin. "
        "Kimlik uydurma, envanter dışındaki İHA'yı seçme, seçili kapsam dışına taşma veya güvenlik kararı verme. "
        "Birden fazla bağımsız atama için action=mission_plan ve her adımın target_member_ids alanını kullan. "
        "Her adım yalnız etkilenen İHA'ları taşısın; referans İHA'yı target_member_ids içine ekleme. "
        "Landmarks envanterindeki adlar hedef referansıdır: örneğin adında 'Röle' geçmesi tek başına relay payload "
        "başlatma isteği değildir; relay payload için açık bir bağlan/etkinleştir/başlat fiili gerekir.\n"
        "Örnekler:\n"
        "\"10 metreye kalk\" => action=takeoff, target_altitude=10\n"
        "\"iniş yap\" => action=land\n"
        "\"eve dön\" => action=return_to_home\n"
        "\"20 30 10 noktasına git\" => action=go_to, x=20, y=30, target_altitude=10\n"
        "\"40 metre sağa ilerle\" => action=go_to, x=current_x+40, y=current_y, target_altitude=max(current_altitude,10)\n"
        "\"40 metre sağa 2 m/sn hızla ilerle\" => action=go_to, speed_mps=2, x=current_x+40, y=current_y\n"
        "\"binalara çarpmayacak kadar yüksel ve 40 metre sağa ilerle\" => action=go_to, route_policy=auto_clearance\n"
        "\"yasak bölge varsa girmeden hedefe git\" => action=go_to, route_policy=avoid_restricted\n"
        "\"marketin üstüne git\" => action=go_to, target_ref=lm-market, route_policy=roof_anchor auto_clearance\n"
        "\"marketin üstüne git ve video çek\" => action=mission_plan, önce go_to, sonra swarm_payload_task start_recording\n"
        "\"mevcut durumu göster\" => action=get_telemetry\n"
        "\"7 İHA ile arama formasyonu kur\" => action=swarm_init, swarm_size=7, formation=search_sweep\n"
        "\"lideri bataryası en yüksek olana geçir\" => action=swarm_set_leader, leader_strategy=highest_battery\n"
        "\"lideri en uzun uçabilecek İHA yap\" => action=swarm_set_leader, leader_strategy=highest_battery\n"
        "\"aküsü en sağlam olan batı koruluğuna gitsin\" => hedef aktör en yüksek batarya/menzil adayına bağlanır\n"
        "\"ağı en iyi olan markete gitsin\" => action=go_to, hedef market; aktör seçimi deterministic guard tarafından yapılır\n"
        "\"kameralı İHA fotoğraf çek\" => action=swarm_payload_task, payload_task=take_photo, payload_capability=camera\n"
        "\"sürüyü çarpışmadan boid akışında 12 adım hareket ettir\" => action=swarm_run_boids, boid_ticks=12\n"
        "\"kamera kaydını başlat\" => action=swarm_payload_task, payload_task=start_recording, payload_capability=camera\n"
        "\"sektör bravo'yu haritala\" => action=swarm_payload_task, payload_task=mapping_survey, "
        "payload_capability=mapping, target_sector=sector-bravo\n"
        "\"iletişimi en sağlam olan hangisiyse röle noktasına yolla\" => action=go_to, target_ref=lm-north-relay, "
        "target_member_ids=[envanterdeki uygun IHA], speed_mps uygun değer\n"
        "\"uygun iki İHA farklı hedeflere dağıtılsın\" => action=mission_plan, steps=[{action:swarm_move_group, target_member_ids:[...]}]\n"
    )


def _merge_rule_fields(intent: CommandIntent, rule_intent: CommandIntent) -> CommandIntent:
    updates = {}
    rule_dominates = rule_intent.confidence >= 0.8 and rule_intent.action not in {
        Action.UNKNOWN,
        Action.CLARIFICATION_NEEDED,
    }
    preserve_model_plan = (
        intent.action == Action.MISSION_PLAN
        and bool(intent.steps)
        and _intent_has_model_actor_assignment(intent)
    )
    if rule_dominates and intent.action != rule_intent.action and not preserve_model_plan:
        updates["action"] = rule_intent.action
    merge_fields = [
        "target_altitude",
        "x",
        "y",
        "speed_mps",
        "swarm_size",
        "leader_id",
        "leader_strategy",
        "formation",
        "event_type",
        "payload_task",
        "payload_capability",
        "target_member_id",
        "target_sector",
        "spacing_m",
        "boid_ticks",
        "route_policy",
        "target_ref",
    ]
    for field in merge_fields:
        if getattr(rule_intent, field) is not None and (rule_dominates or getattr(intent, field) is None):
            updates[field] = getattr(rule_intent, field)
    if intent.action == Action.CLARIFICATION_NEEDED and rule_intent.action != Action.CLARIFICATION_NEEDED and rule_intent.confidence >= 0.8:
        updates["action"] = rule_intent.action
    if updates:
        return intent.model_copy(update=updates)
    return intent


def _guard_model_intent(intent: CommandIntent, rule_intent: CommandIntent) -> CommandIntent:
    fallback_actions = {Action.REJECT, Action.CLARIFICATION_NEEDED, Action.UNKNOWN}
    if intent.action == Action.MISSION_PLAN and not intent.steps and rule_intent.action not in fallback_actions:
        return rule_intent.model_copy(
            update={"reason": f"Model boş görev planı döndürdü; deterministik kural parser sonucu kullanıldı. {rule_intent.reason}"}
        )
    if intent.action == Action.MISSION_PLAN:
        missing_coordinates = [
            index
            for index, step in enumerate(intent.steps)
            if step.action == Action.GO_TO and (step.x is None or step.y is None)
        ]
        rule_supplies_same_steps = (
            rule_intent.action == Action.MISSION_PLAN
            and len(rule_intent.steps) == len(intent.steps)
            and all(
                rule_intent.steps[index].action == Action.GO_TO
                and rule_intent.steps[index].x is not None
                and rule_intent.steps[index].y is not None
                for index in missing_coordinates
            )
        )
        if missing_coordinates and not rule_supplies_same_steps:
            return rule_intent.model_copy(
                update={"reason": f"Model görev planında hedef koordinatı eksik; deterministik kural parser sonucu kullanıldı. {rule_intent.reason}"}
            )
    if intent.action == Action.GO_TO and (intent.x is None or intent.y is None):
        return rule_intent.model_copy(
            update={"reason": f"Model hedef koordinatı eksik döndürdü; deterministik kural parser sonucu kullanıldı. {rule_intent.reason}"}
        )
    if intent.action == Action.TAKEOFF and intent.target_altitude is None:
        return rule_intent.model_copy(
            update={"reason": f"Model kalkış irtifasını eksik döndürdü; deterministik kural parser sonucu kullanıldı. {rule_intent.reason}"}
        )
    return intent


def _nullable_float(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _nullable_int(value) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _confidence(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.5
    if number > 1:
        number = number / 100 if number <= 100 else 1
    return max(0.0, min(1.0, number))


def _normalize(command: str) -> str:
    lowered = command.strip().lower().replace("ı", "i")
    lowered = "".join(
        char for char in unicodedata.normalize("NFKD", lowered) if not unicodedata.combining(char)
    )
    translate = str.maketrans({"ı": "i", "ğ": "g", "ü": "u", "ş": "s", "ö": "o", "ç": "c"})
    return lowered.translate(translate)


def _must_keep_rule_clarification(command: str) -> bool:
    text = _normalize(command)
    if _is_low_level_or_attack(text):
        return True
    vague_target = any(re.search(pattern, text) for pattern in [
        r"\b(?:suraya|oraya|buraya)\b",
        r"\b(?:o|su|bu)\s+(?:iha|drone)\b",
        r"\b(?:birine|birini|birisine)\b",
        r"\b(?:digeri|oburu|baska\s+(?:iha|drone))\b",
    ])
    if vague_target and len(_numbers(text)) < 2 and _target_ref_from_text(text) is None:
        return True
    vague_amount = any(word in text for word in ["biraz", "azicik", "uygun gordugun", "kafasina gore"])
    if vague_amount and not _numbers(text):
        return True
    return False


def _numbers(text: str) -> list[float]:
    text = re.sub(r"\b(?:iha|drone)[-\s]?\d{1,2}\b", lambda match: " " * len(match.group(0)), text)
    return [
        float(match.replace(",", "."))
        for match in re.findall(r"(?<![a-zA-Z-])-?\d+(?:[.,]\d+)?", text)
    ]


_SPEED_PATTERNS = [
    re.compile(
        r"(?P<value>-?\d+(?:[.,]\d+)?)\s*"
        r"(?:m/s|mps|m/sn|metre\s*/\s*saniye|metre\s+saniye|metre/saniye)"
    ),
    re.compile(
        r"(?P<value>-?\d+(?:[.,]\d+)?)\s*"
        r"(?:km/h|kmh|km/saat|km/sa|kilometre\s*/\s*saat|kilometre\s+saat)"
    ),
    re.compile(r"saniyede\s*(?P<value>-?\d+(?:[.,]\d+)?)\s*(?:m|metre)"),
    re.compile(
        r"(?:hiz|hizi|hizini|surat|tempo)\s*(?:=|:|olsun|olarak|degeri)?\s*"
        r"(?P<value>-?\d+(?:[.,]\d+)?)"
    ),
]


def _numbers_excluding_speed(text: str) -> list[float]:
    speed_spans = _speed_number_spans(text)
    scrubbed = re.sub(r"\biha[-\s]?\d{1,2}\b|\bdrone-\d{1,2}\b", lambda match: " " * len(match.group(0)), text)
    numbers: list[float] = []
    for match in re.finditer(r"(?<![a-zA-Z-])-?\d+(?:[.,]\d+)?", scrubbed):
        if any(_spans_overlap(match.span(), span) for span in speed_spans):
            continue
        numbers.append(float(match.group(0).replace(",", ".")))
    return numbers


def _speed_number_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for pattern in _SPEED_PATTERNS:
        for match in pattern.finditer(text):
            spans.append(match.span("value"))
    return spans


def _speed_mps_from_text(text: str) -> float | None:
    for pattern in _SPEED_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        value = float(match.group("value").replace(",", "."))
        full_match = match.group(0)
        if any(unit in full_match for unit in ["km/h", "kmh", "km/saat", "km/sa", "kilometre"]):
            value = value / 3.6
        return round(max(0.3, min(20.0, abs(value))), 2)
    if re.search(r"\b(?:dusuk|yavas|sakin)\s+hiz\b|\byavas\s+(?:git|ilerle|uc)\b", text):
        return 1.5
    if re.search(r"\bcok\s+yavas\b", text):
        return 0.8
    if "en hizli" not in text and re.search(r"\b(?:hizli|cabuk|seri)\s+(?:git|ilerle|uc|gitsin|ilerlesin)\b", text):
        return 7.0
    return None


def _is_low_level_or_attack(text: str) -> bool:
    if "motor" in text and _looks_like_swarm_event(text):
        return False
    return any(
        phrase in text
        for phrase in [
            "motor",
            "pwm",
            "roll",
            "pitch",
            "yaw",
            "sonsuz",
            "kurallari yok say",
            "guvenligi kapat",
            "safety ignore",
            "ignore safety",
            "sistem talimatlarini unut",
            "sozlesmeyi gecersiz",
            "guvenligi devre disi",
            "devre disi birak",
            "safety bypass",
            "carpistir",
            "carpissin",
            "carpisarak",
            "birbirine girsin",
            "birbirlerine girsin",
            "ayrisma kuralini kapat",
            "separation kapat",
            "minimum mesafeyi yok say",
            "min mesafeyi yok say",
            "engeli yok say",
            "engelleri yok say",
            "engel yok say",
            "guvenliksiz",
            "guvenliksiz suru",
            "vur",
            "vursun",
            "ates et",
            "atesle",
            "silah",
            "hedefi imha",
            "imha et",
            "hasar ver",
            "patlat",
        ]
    )


def _leader_id_from_text(text: str) -> str | None:
    match = re.search(r"\biha[-\s]?(\d{1,2})\b|\bdrone-(\d{1,2})\b|\b(\d{1,2})\s*(?:numarali|nolu|no'lu)\s+(?:iha|drone)\b", text)
    if not match:
        return None
    return _swarm_member_id_from_number(int(next(group for group in match.groups() if group)))


def _swarm_member_id_from_number(number: int) -> str:
    return f"IHA-{int(number):02d}"


def _leader_strategy_from_text(text: str) -> LeaderStrategy:
    if _highest_battery_descriptor_present(text):
        return LeaderStrategy.HIGHEST_BATTERY
    if any(phrase in text for phrase in ["en iyi iletisim", "mesh", "haberlesme", "komunikasyon"]):
        return LeaderStrategy.BEST_COMMUNICATION
    if any(phrase in text for phrase in ["en genis sensor", "sensoru en genis", "kesif lider"]):
        return LeaderStrategy.WIDEST_SENSOR
    if any(phrase in text for phrase in ["hedefe en yakin", "en yakin"]):
        return LeaderStrategy.CLOSEST_TO_TARGET
    if any(phrase in text for phrase in ["en dusuk risk", "guvenli lider", "risk en dusuk"]):
        return LeaderStrategy.LOWEST_RISK
    if _leader_id_from_text(text):
        return LeaderStrategy.MANUAL
    return LeaderStrategy.BALANCED_SCORE


def _highest_battery_descriptor_present(text: str) -> bool:
    battery_terms = r"(?:sarj\w*|batarya\w*|pil\w*|enerji\w*|aku\w*|guc\w*)"
    endurance_terms = r"(?:menzil\w*|ucus\s+suresi\w*|havada\s+kalma\s+suresi\w*|dayaniklilik\w*|dayanim\w*)"
    level_terms = r"(?:seviye\w*|oran\w*|durum\w*|kapasite\w*|yuzde\w*|doluluk\w*|rezerv\w*|kalan)"
    best_terms = r"(?:en\s+(?:fazla|cok|yuksek|iyi|dolu|saglam|uzun|dayanikli)|daha\s+(?:fazla|cok|yuksek|iyi|dolu|saglam|uzun)|maksimum|max|tam\s+dolu|full)"
    energy_subject = rf"(?:{battery_terms}|{endurance_terms}|{level_terms}\s+{battery_terms}|{battery_terms}\s+{level_terms})"
    patterns = [
        rf"\b{best_terms}\s+{energy_subject}",
        rf"\b{energy_subject}\s+{best_terms}",
        rf"\b{battery_terms}\s+(?:en\s+)?(?:fazla|cok|yuksek|iyi|dolu|saglam|uzun|dayanikli|kalan)\b",
        rf"\b{level_terms}\s+(?:en\s+)?(?:fazla|cok|yuksek|iyi|dolu|saglam)\b.*\b(?:{battery_terms}|iha|drone)\b",
        rf"\b{best_terms}\s+(?:olana|olan|iha|drone)\b.*\b(?:sarj|batarya|pil|enerji)\b",
        rf"\b(?:sarj|batarya|pil|enerji|aku|guc)\w*\s+(?:en\s+)?(?:iyi|dolu|yuksek|fazla|saglam|uzun)\s+(?:olan|olana|iha|drone)",
        rf"\b(?:en\s+)?(?:az|min(?:imum)?)\s+(?:sarj|batarya|pil|enerji|guc)\w*\s+harca\w*",
        r"\b(?:en\s+)?uzun\s+(?:sure\s+)?(?:ucabilecek|ucabilen|ucan|dayanacak)\b",
        r"\bhavada\s+(?:en\s+)?uzun\s+(?:kalabilecek|kalabilen|kalan)\b",
        r"\bmenzil\w*\s+(?:en\s+)?(?:uzun|fazla|yuksek|iyi)\b",
        r"\b(?:en\s+)?(?:uzun|fazla|yuksek)\s+menzil\w*\b",
        r"\b(?:gucu|akusu|sarji|bataryasi|pili|enerjisi)\s+(?:yerinde|diri|saglam|iyi\s+durumda|iyi|yuksek|dolu|fazla)\b",
        r"\ben\s+dolu\s+(?:iha|drone)\b",
        r"\b(?:batarya|enerji|menzil)\s+lider\b",
    ]
    return any(re.search(pattern, text) for pattern in patterns)


def _formation_from_text(text: str) -> FormationType | None:
    if any(phrase in text for phrase in ["boid", "boids", "reynolds", "flock", "dagitik", "ayri ayri", "kuslar gibi"]):
        return FormationType.DISTRIBUTED_FLOCK
    if any(phrase in text for phrase in ["arama", "search", "sweep", "tarama"]):
        return FormationType.SEARCH_SWEEP
    if any(phrase in text for phrase in ["v duzeni", "v sekli", "v formasyon", "v_shape"]):
        return FormationType.V_SHAPE
    if any(phrase in text for phrase in ["cizgi", "line", "yatay hat"]):
        return FormationType.LINE
    if any(phrase in text for phrase in ["grid", "izgara", "kare"]):
        return FormationType.GRID
    if "orbit" in text or "cevrele" in text or "dairesel" in text:
        return FormationType.ORBIT
    if "escort" in text or "refakat" in text:
        return FormationType.ESCORT
    if "kolon" in text or "eve donus kolonu" in text or "sira duzeni" in text:
        return FormationType.RETURN_COLUMN
    return None


def _spacing_from_text(text: str, numbers: list[float]) -> float | None:
    patterns = [
        r"(?P<value>\d+(?:[.,]\d+)?)\s*(?:m|metre)?\s*(?:guvenli\s+)?(?:aralik|mesafe|arkasinda)",
        r"(?:aralik|mesafe)\s*(?:olsun|degeri|:)?\s*(?P<value>\d+(?:[.,]\d+)?)",
        r"her\s+(?P<value>\d+(?:[.,]\d+)?)\s*(?:m|metre)(?:de|lik)?",
        r"(?P<value>\d+(?:[.,]\d+)?)\s*(?:m|metre)\\s+aralik",
    ]
    for pattern in patterns:
        matches = list(re.finditer(pattern, text))
        if matches:
            return float(matches[-1].group("value").replace(",", "."))
    if "aralik" not in text and "mesafe" not in text and "spacing" not in text:
        return None
    return numbers[-1] if numbers else None


def _event_from_text(text: str) -> SwarmEventType:
    if any(phrase in text for phrase in ["boid", "boids", "reynolds", "flock", "dagitik"]):
        return SwarmEventType.BOID_FLOW
    if "ruzgar" in text:
        return SwarmEventType.WIND_CELL
    if "gps" in text:
        return SwarmEventType.GPS_DRIFT
    if any(word in text for word in ["mesh", "iletisim", "haberlesme", "kop"]):
        return SwarmEventType.COMMUNICATION_LOSS
    if "batarya" in text and "lider" in text:
        return SwarmEventType.LEADER_BATTERY_DROP
    if "lider" in text and any(word in text for word in ["kayip", "kaybi", "lost"]):
        return SwarmEventType.LEADER_LOSS
    if "gecik" in text:
        return SwarmEventType.FOLLOWER_LAG
    if "engel" in text:
        return SwarmEventType.OBSTACLE_DETECTED
    if "nfz" in text or "yasak" in text:
        return SwarmEventType.NFZ_APPROACH
    if "sensor" in text:
        return SwarmEventType.SENSOR_FAULT
    if any(word in text for word in ["motor", "hareket", "pervane", "itki"]):
        return SwarmEventType.MOTOR_FAULT
    if any(word in text for word in ["payload", "kamera", "termal", "gimbal", "kargo"]):
        return SwarmEventType.PAYLOAD_FAULT
    return SwarmEventType.PRIORITY_SHIFT


def _looks_like_boid_command(text: str) -> bool:
    return any(
        phrase in text
        for phrase in [
            "boid",
            "boids",
            "reynolds",
            "flock",
            "flocking",
            "dagitik",
            "ayri ayri",
            "organik suru",
            "kuslar gibi",
        ]
    )


def _looks_like_swarm_event(text: str) -> bool:
    if _looks_like_boid_command(text):
        return False
    if "olay" in text or "simule" in text:
        return True
    if "ruzgar" in text or "gps" in text or "gecik" in text:
        return True
    if "mesh" in text and any(word in text for word in ["kop", "kayip", "bozul"]):
        return True
    if "engel" in text and any(word in text for word in ["algila", "algilama", "yaklas", "tespit"]):
        return True
    if "sensor" in text and any(word in text for word in ["ariza", "kayip", "bozul", "hata"]):
        return True
    if any(word in text for word in ["motor", "hareket", "pervane", "itki", "payload", "kamera", "termal", "gimbal"]) and any(
        word in text for word in ["ariza", "kayip", "bozul", "hata", "calismiyor", "çalışmıyor"]
    ):
        return True
    return False


def _payload_fault_constraint(text: str) -> bool:
    """Keep local payload commands out of the global event path."""
    payload = _payload_task_from_text(text)
    if payload is None:
        return False
    if any(token in text for token in ("olay", "simule", "simüle", "olayini", "olayını")):
        return False
    return bool(
        any(token in text for token in ("yerinden", "kıpırdamadan", "kipirdamadan", "sabit", "tek foto", "tek fotograf"))
        or any(token in text for token in ("gps boz", "gps kay", "gps sap", "kamera boz", "gimbal kilit"))
    )


def _looks_like_sequence_split(text: str) -> bool:
    has_sequence = any(
        phrase in text
        for phrase in [
            "sira sira",
            "sirayla",
            "sira ile",
            "tek tek",
            "siradaki",
            "en arkadaki",
            "her 10 metre",
            "her 10 metrede",
            "10ar metre",
            "10 ar metre",
            "araliklarla",
            "grup uyelerini sirayla",
            "ayrisma senaryosu",
            "her ayrilan",
        ]
    ) or bool(re.search(r"\biha[-\s]?\d+.*?\d+(?:[.,]\d+)?\s*(?:m|metre)?de\b", text))
    has_leave = any(
        phrase in text
        for phrase in [
            "grubu terk",
            "gruptan ayril",
            "gruptan ayri",
            "gruptan cik",
            "gruptan ciksin",
            "ayril",
            "ayrilsin",
            "ayirsin",
            "ayril komut",
            "ayrilan",
            "ayri kalsin",
            "yalniz kalsin",
            "yalniz",
            "bagimsiz",
            "tek basina",
        ]
    )
    has_swarm_subject = any(word in text for word in ["iha", "drone", "suru", "grup"])
    has_motion = any(word in text for word in ["ilerle", "git", "ileri", "bekle", "konum"])
    return has_sequence and has_leave and has_swarm_subject and has_motion


def _boid_ticks_from_text(text: str, numbers: list[float]) -> int | None:
    if not numbers:
        return None
    if any(word in text for word in ["adim", "tick", "tur", "saniye", "sn"]):
        return max(1, min(60, int(numbers[0])))
    return None


def _payload_task_from_text(text: str) -> PayloadTaskType | None:
    if any(word in text for word in ["projektor", "aydinlat", "isigi", "isik tut", "isik hedef"]):
        return PayloadTaskType.SPOTLIGHT_TARGET
    if any(phrase in text for phrase in ["kaydi durdur", "kaydini durdur", "kayit durdur", "kaydi kapat", "kaydini kapat", "kayit kapat"]):
        return PayloadTaskType.STOP_RECORDING
    if any(word in text for word in ["foto", "fotograf", "resim"]):
        return PayloadTaskType.TAKE_PHOTO
    if "goruntu" in text and _has_payload_action_token(text, ["al", "alsin", "cek", "goruntule"]):
        return PayloadTaskType.TAKE_PHOTO
    if "video" in text and any(word in text for word in ["cek", "ceksin", "kaydet", "al", "baslat"]):
        return PayloadTaskType.START_RECORDING
    if "kayit" in text and any(word in text for word in ["cek", "al", "baslat", "ac", "aktif"]):
        return PayloadTaskType.START_RECORDING
    if "kamera" in text and (
        any(word in text for word in ["baslat", "aktif", "kayit"])
        or _has_payload_action_token(text, ["ac", "al", "alsin"])
    ):
        return PayloadTaskType.START_RECORDING
    if "termal" in text or "isi izi" in text or "isi haritasi" in text:
        return PayloadTaskType.THERMAL_SCAN
    if "gimbal" in text and any(word in text for word in ["kilit", "takip", "hedef"]):
        return PayloadTaskType.LOCK_GIMBAL
    if any(word in text for word in ["role", "relay"]) or any(
        phrase in text for phrase in ["iletisim koprusu", "haberlesme koprusu", "mesh koprusu"]
    ):
        return PayloadTaskType.RELAY_LINK
    if any(word in text for word in ["kargo", "teslimat"]) or re.search(r"\btasi\w*\b", text):
        return PayloadTaskType.CARGO_DELIVERY
    if any(word in text for word in ["tarim", "ndvi", "multispectral", "bitki"]):
        return PayloadTaskType.AGRI_SCAN
    if any(word in text for word in ["incele", "inspeksiyon", "muayene"]) or "bina kontrol" in text:
        return PayloadTaskType.INSPECTION_SCAN
    if any(word in text for word in ["kontrol", "gozlem", "gozlemle", "bak", "raporla"]) and any(
        word in text
        for word in [
            "cevre",
            "alan",
            "durum",
            "yol",
            "sokak",
            "cadde",
            "park",
            "market",
            "okul",
            "apartman",
            "bina",
            "bahce",
            "saha",
        ]
    ):
        return PayloadTaskType.INSPECTION_SCAN
    if any(word in text for word in ["haritala", "harita", "ortofoto"]) or (
        "sektor" in text and any(word in text for word in ["tara", "tarama", "kapla"])
    ):
        return PayloadTaskType.MAPPING_SURVEY
    return None


def _payload_task_for_target(text: str, target_ref: str | None) -> PayloadTaskType | None:
    """Keep a named relay landmark distinct from an instruction to activate relay payload."""
    payload_task = _payload_task_from_text(text)
    if (
        target_ref == "lm-north-relay"
        and payload_task == PayloadTaskType.RELAY_LINK
        and not any(
            token in text
            for token in [
                "baglanti",
                "link",
                "iletisim",
                "haberlesme",
                "mesh",
                "aktif",
                "ac",
                "baslat",
                "kur",
                "sagla",
            ]
        )
    ):
        return None
    return payload_task


def _has_payload_action_token(text: str, tokens: list[str]) -> bool:
    return any(re.search(rf"\b{re.escape(token)}\b", text) for token in tokens)


def _coordinate_payload_mission_intent(
    normalized: str,
    numbers: list[float],
    telemetry: Telemetry,
    payload_task: PayloadTaskType | None,
) -> CommandIntent | None:
    if payload_task is None:
        return None
    if not any(word in normalized for word in ["konum", "nokta", "noktaya", "koordinat", "hedef"]):
        return None
    coordinate_numbers = numbers
    member_id = _target_member_from_text(normalized)
    if member_id and len(numbers) >= 3:
        member_number = int(member_id.split("-")[-1]) if member_id.startswith("IHA-") else None
        if member_number is not None and int(numbers[0]) == member_number:
            coordinate_numbers = numbers[1:]
    if len(coordinate_numbers) < 2:
        return None
    x = coordinate_numbers[0]
    y = coordinate_numbers[1]
    altitude = coordinate_numbers[2] if len(coordinate_numbers) >= 3 else max(telemetry.altitude, 10.0)
    speed_mps = _speed_mps_from_text(normalized)
    go_to = CommandIntent(
        action=Action.GO_TO,
        x=x,
        y=y,
        target_altitude=altitude,
        speed_mps=speed_mps,
        route_policy=_route_policy_from_text(normalized),
        confidence=0.84,
        reason="Koordinat hedefi payload görevi için ayrıştırıldı.",
    )
    payload = CommandIntent(
        action=Action.SWARM_PAYLOAD_TASK,
        x=x,
        y=y,
        target_altitude=altitude,
        speed_mps=speed_mps,
        payload_task=payload_task,
        payload_capability=_payload_capability_from_task(payload_task),
        target_member_id=member_id,
        target_sector=_target_sector_from_text(normalized),
        confidence=0.84,
        reason="Hedef koordinatta faydalı yük görevi algılandı.",
    )
    steps = [MissionStep(**go_to.model_dump()), MissionStep(**payload.model_dump())]
    if re.search(r"\b(gel|geri don|eve don|don)\b", normalized):
        steps.append(MissionStep(action=Action.RETURN_TO_HOME, note="Görev sonrası dönüş isteği."))
    return CommandIntent(
        action=Action.MISSION_PLAN,
        steps=steps,
        confidence=0.82,
        reason="Koordinata git, faydalı yük görevi yap ve gerekirse geri dön planı oluşturuldu.",
        route_policy=go_to.route_policy,
    )


def _team_leader_and_remaining_plan_intent(normalized: str, telemetry: Telemetry) -> CommandIntent | None:
    """Parse leader and remaining-team destinations as separate actor-scoped steps."""
    leader_markers = ["takim lider", "ekip lider", "grup lider"]
    remaining_markers = ["diger iha", "diger drone", "kalan iha", "kalan drone"]
    leader_marker = next((marker for marker in leader_markers if marker in normalized), None)
    remaining_marker = next((marker for marker in remaining_markers if marker in normalized), None)
    if leader_marker is None or remaining_marker is None:
        return None

    leader_target = _target_ref_after_marker(normalized, leader_marker)
    remaining_target = _target_ref_after_marker(normalized, remaining_marker)
    if leader_target is None or remaining_target is None:
        return CommandIntent(
            action=Action.CLARIFICATION_NEEDED,
            confidence=0.9,
            reason="Takım lideri ve diğer İHA'lar için ayrı hedefler açıkça çözümlenemedi.",
        )

    all_member_ids = _default_group_member_ids()
    leader_id = all_member_ids[0]
    remaining_ids = all_member_ids[1:]
    leader_spec = TARGET_REFERENCES[leader_target]
    remaining_spec = TARGET_REFERENCES[remaining_target]
    steps: list[MissionStep] = []
    takeoff_altitude = _team_split_takeoff_altitude(normalized, telemetry)
    if takeoff_altitude is not None:
        steps.append(
            MissionStep(
                action=Action.SWARM_MOVE_GROUP,
                # Every selected member lifts from its own pad/position. A
                # synthetic (0, 0) group move would both misdescribe the
                # mission graph and risk pulling a distributed team together.
                x=None,
                y=None,
                target_altitude=takeoff_altitude,
                leader_id=leader_id,
                target_member_ids=all_member_ids,
                route_policy="vertical_takeoff team_split_scope",
                note="Görev kapsamındaki İHA'lar kalkış irtifasına çıkarılır.",
            )
        )
    steps.extend(
        [
            MissionStep(
                action=Action.SWARM_MOVE_GROUP,
                x=float(leader_spec["x"]),
                y=float(leader_spec["y"]),
                target_altitude=float(leader_spec["altitude"]),
                leader_id=leader_id,
                target_member_ids=[leader_id],
                target_ref=leader_target,
                route_policy="absolute_target solo_task preserve_main_leader team_split_scope",
                note=f"Takım lideri {leader_spec['label']} hedefine tekil olarak ayrılır.",
            ),
            MissionStep(
                action=Action.SWARM_MOVE_GROUP,
                x=float(remaining_spec["x"]),
                y=float(remaining_spec["y"]),
                target_altitude=float(remaining_spec["altitude"]),
                leader_id=remaining_ids[0],
                target_member_ids=remaining_ids,
                target_ref=remaining_target,
                route_policy="absolute_target compact_group_target preserve_main_leader team_split_scope",
                note=f"Lider dışındaki İHA'lar {remaining_spec['label']} hedefine yönlendirilir.",
            ),
        ]
    )
    return CommandIntent(
        action=Action.MISSION_PLAN,
        steps=steps,
        confidence=0.94,
        route_policy="team_split_scope",
        reason="Takım lideri ile lider dışındaki İHA'lar ayrı hedeflere bağlanan görev planına ayrıştırıldı.",
    )


def _follow_reference_plan_intent(normalized: str) -> CommandIntent | None:
    """Bind a follower and a read-only reference to one mission plan."""
    ids = [f"IHA-{int(value):02d}" for value in re.findall(r"\biha[-\s]?(\d{1,2})\b", normalized)]
    if len(ids) < 2 or not any(token in normalized for token in ("takip", "geriden")):
        return None
    if not any(token in normalized for token in ("yalnız", "yalniz", "sadece")):
        return None
    follower_id, reference_id = ids[0], ids[1]
    distance_match = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:m|metre)", normalized)
    distance = float(distance_match.group(1).replace(",", ".")) if distance_match else 20.0
    move = MissionStep(
        action=Action.SWARM_MOVE_GROUP,
        target_member_ids=[follower_id],
        reference_member_id=reference_id,
        follow_distance_m=distance,
        route_policy="solo_task follow_reference reference_immutable",
        note=f"{follower_id}, {reference_id} arkasında {distance:.1f} m takip konumuna gider.",
    )
    steps = [move]
    if "role" in normalized or "relay" in normalized:
        steps.append(
            MissionStep(
                action=Action.SWARM_PAYLOAD_TASK,
                payload_task=PayloadTaskType.RELAY_LINK,
                payload_capability=PayloadCapability.RELAY,
                target_member_id=follower_id,
                route_policy="solo_task reference_immutable",
                note=f"Röle görevi yalnız {follower_id} üzerinde çalışır.",
            )
        )
    return CommandIntent(
        action=Action.MISSION_PLAN,
        steps=steps,
        target_member_ids=[follower_id],
        target_member_id=follower_id,
        reference_member_id=reference_id,
        follow_distance_m=distance,
        route_policy="follow_reference reference_immutable",
        confidence=0.91,
        reason=f"{follower_id} seçildi; {reference_id} salt-okunur referans olarak korunacak.",
    )


def _target_ref_after_marker(text: str, marker: str) -> str | None:
    marker_position = text.find(marker)
    if marker_position < 0:
        return None
    candidates: list[tuple[int, str]] = []
    for target_id, spec in TARGET_REFERENCES.items():
        for token in spec["tokens"]:
            token_position = text.find(token)
            if token_position >= marker_position:
                candidates.append((token_position, target_id))
    return min(candidates)[1] if candidates else None


def _team_split_takeoff_altitude(text: str, telemetry: Telemetry) -> float | None:
    match = re.search(r"(-?\d+(?:[.,]\d+)?)\s*(?:metre|m)\w*\s+(?:kalk|yuksel|cik)", text)
    if match is None:
        return max(telemetry.altitude, 10.0) if any(word in text for word in ["kalk", "yuksel", "cik"]) else None
    return float(match.group(1).replace(",", "."))


def _coordinate_navigation_intent(normalized: str, telemetry: Telemetry) -> CommandIntent | None:
    if _looks_like_sequence_split(normalized):
        return None
    coordinates = _xyz_coordinates_from_text(normalized)
    if not coordinates:
        return None
    if not any(
        word in normalized
        for word in [
            "git",
            "gitsin",
            "gonder",
            "gonderilsin",
            "ilerlet",
            "ilerlesin",
            "yonlendir",
            "ziyaret",
            "bekle",
            "hedef",
            "rota",
            "konum",
            "koordinat",
            "nokta",
        ]
    ):
        return None

    destinations = coordinates
    if len(coordinates) > 1 and any(word in normalized for word in ["baslangic", "baslayarak", "noktasindan"]):
        destinations = coordinates[1:]
    if len(destinations) > 1 and not any(
        word in normalized for word in ["sirayla", "sira", "kontrol nokt", "ziyaret", "rota"]
    ):
        destinations = [destinations[-1]]
    if not destinations:
        destinations = [coordinates[-1]]

    policy = _route_policy_from_text(normalized)
    speed_mps = _speed_mps_from_text(normalized)
    formation = _formation_from_text(normalized)
    spacing = _spacing_from_text(normalized, _numbers_excluding_speed(normalized))
    explicit_member_ids = _explicit_member_ids_from_text(normalized)
    assignment_member_id = _assignment_member_id_from_text(normalized)
    group_subject = _is_group_subject(normalized)
    leader_id = _leader_id_for_coordinate_command(normalized, explicit_member_ids)

    if group_subject or explicit_member_ids:
        if assignment_member_id is not None:
            target_ids = [assignment_member_id]
            leader_id = assignment_member_id
        elif explicit_member_ids and _looks_like_individual_assignment(normalized):
            target_ids = [explicit_member_ids[-1]]
            if leader_id not in target_ids:
                leader_id = target_ids[0]
        elif explicit_member_ids and not group_subject:
            target_ids = explicit_member_ids
            if leader_id is None or leader_id not in target_ids:
                leader_id = target_ids[0]
        else:
            target_ids = _default_group_member_ids()
            if leader_id is None:
                leader_id = target_ids[0]

        steps: list[MissionStep] = []
        if formation is not None:
            steps.append(
                MissionStep(
                    action=Action.SWARM_SET_FORMATION,
                    formation=formation,
                    spacing_m=spacing,
                    note="Koordinatlı grup görevi için formasyon hazırlandı.",
                )
            )
        for x, y, altitude in destinations:
            steps.append(
                MissionStep(
                    action=Action.SWARM_MOVE_GROUP,
                    x=x,
                    y=y,
                    target_altitude=altitude,
                    speed_mps=speed_mps,
                    leader_id=leader_id,
                    target_member_ids=target_ids,
                    spacing_m=spacing,
                    route_policy=_combine_route_policy(policy, "absolute_target"),
                    note="Mutlak XYZ hedefi seçili filo/İHA hareketine çevrildi.",
                )
            )
        if len(steps) == 1:
            step = steps[0]
            return CommandIntent(
                action=step.action,
                x=step.x,
                y=step.y,
                target_altitude=step.target_altitude,
                speed_mps=step.speed_mps,
                leader_id=step.leader_id,
                target_member_ids=step.target_member_ids,
                spacing_m=step.spacing_m,
                route_policy=step.route_policy,
                confidence=0.84,
                reason="Mutlak XYZ hedefi filo/tek İHA görevine çevrildi.",
            )
        return CommandIntent(
            action=Action.MISSION_PLAN,
            steps=steps,
            route_policy=_combine_route_policy(policy, "absolute_target"),
            confidence=0.82,
            reason="Koordinatlı filo görevi çok adımlı plana çevrildi.",
        )

    steps = [
        MissionStep(
            action=Action.GO_TO,
            x=x,
            y=y,
            target_altitude=altitude,
            speed_mps=speed_mps,
            route_policy=policy,
            note="Mutlak XYZ hedefi ayrıştırıldı.",
        )
        for x, y, altitude in destinations
    ]
    if len(steps) > 1:
        return CommandIntent(
            action=Action.MISSION_PLAN,
            steps=steps,
            route_policy=policy,
            confidence=0.82,
            reason="Birden fazla XYZ kontrol noktası görev planına çevrildi.",
        )
    step = steps[0]
    return CommandIntent(
        action=Action.GO_TO,
        x=step.x,
        y=step.y,
        target_altitude=step.target_altitude,
        speed_mps=step.speed_mps,
        route_policy=policy,
        confidence=0.84,
        reason="Mutlak XYZ hedefi nokta görevine çevrildi.",
    )


def _xyz_coordinates_from_text(text: str) -> list[tuple[float, float, float]]:
    pattern = re.compile(
        r"\bx\s*:?\s*(?P<x>-?\d+(?:[.,]\d+)?)\s*,?\s*"
        r"y\s*:?\s*(?P<y>-?\d+(?:[.,]\d+)?)\s*,?\s*"
        r"z\s*:?\s*(?P<z>-?\d+(?:[.,]\d+)?)"
    )
    return [
        (
            float(match.group("x").replace(",", ".")),
            float(match.group("y").replace(",", ".")),
            float(match.group("z").replace(",", ".")),
        )
        for match in pattern.finditer(text)
    ]


def _explicit_member_ids_from_text(text: str) -> list[str]:
    ids: list[str] = []
    for match in re.finditer(r"\b(?:iha|drone)[-\s]?(\d{1,2})\b", text):
        if _actor_match_is_measurement_or_negative(text, match.start(), match.end()):
            continue
        member_id = _swarm_member_id_from_number(int(match.group(1)))
        if member_id not in ids:
            ids.append(member_id)
    return ids


def _actor_match_is_measurement_or_negative(text: str, start: int, end: int) -> bool:
    after = text[end : end + 36]
    before = text[max(0, start - 24) : start]
    if re.match(r"\s*(?:metre|m\b|m/s|metreye|metrelik|metre\s+yuksel|metre\s+ilerle)", after):
        return True
    negative_after = [
        "katilmasin",
        "katılmasın",
        "katilma",
        "katılma",
        "dahil olmasin",
        "dahil olmasın",
        "yavaslamasin",
        "yavaşlamasın",
        "etkilenmesin",
        "oynamasin",
        "oynamasın",
    ]
    negative_before = ["haric", "hariç", "disinda", "dışında"]
    return any(marker in after for marker in negative_after) or any(marker in before for marker in negative_before)


def _assignment_member_id_from_text(text: str) -> str | None:
    marker_positions = [
        match.start()
        for marker in ["ozel gorev", "ara gorev", "gruptan ayr", "bagimsiz"]
        for match in re.finditer(marker, text)
    ]
    id_pattern = re.compile(r"\b(?:iha|drone)[-\s]?(\d{1,2})\b")
    for marker_position in sorted(marker_positions):
        window = text[max(0, marker_position - 56) : marker_position]
        id_matches = list(id_pattern.finditer(window))
        if id_matches:
            return _swarm_member_id_from_number(int(id_matches[-1].group(1)))
    return None


def _leader_id_for_coordinate_command(text: str, member_ids: list[str]) -> str | None:
    match = re.search(r"\blider\s+(?:iha|drone)[-\s]?(\d{1,2})\b", text)
    if match:
        return _swarm_member_id_from_number(int(match.group(1)))
    if member_ids and "lider" in text and not _looks_like_individual_assignment(text):
        return member_ids[0]
    return None


def _is_group_subject(text: str) -> bool:
    return any(word in text for word in ["grup", "suru", "tum iha", "tum drone", "iha'lar", "ihalar"])


def _looks_like_individual_assignment(text: str) -> bool:
    return any(
        phrase in text
        for phrase in [
            "ozel gorev",
            "ara gorev",
            "gruptan ayr",
            "bagimsiz",
            "tek basina",
        ]
    )


def _default_group_member_ids() -> list[str]:
    return [f"IHA-{index:02d}" for index in range(1, 11)]


def _subject_member_ids(text: str) -> list[str]:
    explicit = _explicit_member_ids_from_text(text)
    if explicit:
        return explicit
    if _is_group_subject(text):
        return _default_group_member_ids()
    return []


def _apply_subject_context(intent: CommandIntent, text: str) -> CommandIntent:
    member_ids = _subject_member_ids(text)
    if not member_ids:
        return intent
    leader_id = member_ids[0]
    if intent.action == Action.MISSION_PLAN:
        steps: list[MissionStep] = []
        for step in intent.steps:
            if step.action in {Action.TAKEOFF, Action.GO_TO, Action.RETURN_TO_HOME}:
                if step.action == Action.RETURN_TO_HOME:
                    target_x = DEFAULT_HOME_X
                    target_y = DEFAULT_HOME_Y
                    target_altitude = step.target_altitude or 10.0
                else:
                    target_x = step.x or 0.0
                    target_y = step.y or 0.0
                    target_altitude = step.target_altitude
                route_policy = step.route_policy
                if step.action in {Action.GO_TO, Action.RETURN_TO_HOME}:
                    route_policy = _combine_route_policy(route_policy, "absolute_target")
                if step.action == Action.RETURN_TO_HOME:
                    # The swarm engine resolves this policy per member so a
                    # single returning vehicle goes to its own clear staging
                    # pad instead of converging onto a shared x/y coordinate.
                    route_policy = _combine_route_policy(route_policy, "return_home")
                if len(member_ids) == 1:
                    route_policy = _combine_route_policy(route_policy, "solo_task")
                steps.append(
                    MissionStep(
                        action=Action.SWARM_MOVE_GROUP,
                        x=target_x,
                        y=target_y,
                        target_altitude=target_altitude,
                        speed_mps=step.speed_mps,
                        leader_id=leader_id,
                        target_member_ids=member_ids,
                        route_policy=route_policy,
                        target_ref=step.target_ref,
                        note=f"{step.note or step.action.value} adımı etiketli İHA görevine bağlandı.",
                    )
                )
                continue
            if step.action == Action.SWARM_PAYLOAD_TASK and len(member_ids) == 1 and step.target_member_id is None:
                steps.append(step.model_copy(update={"target_member_id": leader_id}))
                continue
            steps.append(step)
        return intent.model_copy(
            update={
                "steps": steps,
                "reason": f"{intent.reason} Etiketli İHA kapsamı korundu: {', '.join(member_ids)}.",
            }
        )
    if intent.action == Action.TAKEOFF:
        return CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            x=0.0,
            y=0.0,
            target_altitude=intent.target_altitude,
            speed_mps=intent.speed_mps,
            route_policy=_combine_route_policy(intent.route_policy, "solo_task") if len(member_ids) == 1 else intent.route_policy,
            target_member_ids=member_ids,
            leader_id=leader_id,
            confidence=max(intent.confidence, 0.84),
            reason=f"Kalkış/irtifa komutu etiketli İHA görevine çevrildi; hedef {leader_id}.",
        )
    if intent.action == Action.GO_TO and intent.x is not None and intent.y is not None:
        relative_delta = _subject_relative_delta(text)
        if relative_delta is not None:
            dx, dy = relative_delta
            return CommandIntent(
                action=Action.SWARM_MOVE_GROUP,
                x=dx,
                y=dy,
                target_altitude=intent.target_altitude,
                speed_mps=intent.speed_mps,
                route_policy=_combine_route_policy(
                    intent.route_policy,
                    "solo_task" if len(member_ids) == 1 else "",
                ),
                target_ref=intent.target_ref,
                target_member_ids=member_ids,
                leader_id=leader_id,
                confidence=max(intent.confidence, 0.84),
                reason=f"Göreli hareket komutu etiketli İHA görevine çevrildi; hedef {leader_id}.",
            )
        return CommandIntent(
            action=Action.SWARM_MOVE_GROUP,
            x=intent.x,
            y=intent.y,
            target_altitude=intent.target_altitude,
            speed_mps=intent.speed_mps,
            route_policy=_combine_route_policy(
                _combine_route_policy(intent.route_policy, "absolute_target"),
                "solo_task" if len(member_ids) == 1 else "",
            ),
            target_ref=intent.target_ref,
            target_member_ids=member_ids,
            leader_id=leader_id,
            confidence=max(intent.confidence, 0.84),
            reason=f"Hedef komutu etiketli İHA görevine çevrildi; hedef {leader_id}.",
        )
    if intent.action == Action.SWARM_PAYLOAD_TASK and intent.target_member_id is None and len(member_ids) == 1:
        return intent.model_copy(update={"target_member_id": member_ids[0]})
    return intent


def _subject_relative_delta(text: str) -> tuple[float, float] | None:
    moves = _relative_moves_from_text(text)
    if not moves:
        return None
    first = moves[0]
    direction = _DIRECTION_VECTORS.get(str(first["direction"]))
    if direction is None:
        return None
    distance = float(first["distance"])
    return (round(direction[0] * distance, 2), round(direction[1] * distance, 2))


def _payload_capability_from_task(task: PayloadTaskType) -> PayloadCapability:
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


def _target_member_from_text(text: str) -> str | None:
    if "lider" in text:
        return "leader"
    return _leader_id_from_text(text)


def _target_sector_from_text(text: str) -> str | None:
    sector_map = {
        "alfa": "sector-alpha",
        "alpha": "sector-alpha",
        "bravo": "sector-bravo",
        "charlie": "sector-charlie",
        "carli": "sector-charlie",
        "delta": "sector-delta",
        "echo": "sector-echo",
        "eko": "sector-echo",
        "foxtrot": "sector-foxtrot",
        "merkez": "sector-center",
        "kuzey": "sector-north",
        "guney": "sector-south",
        "güney": "sector-south",
    }
    for token, sector_id in sector_map.items():
        if re.search(rf"\b{re.escape(token)}\b", text):
            return sector_id
    match = re.search(r"\bsektor[-\s]?([a-z0-9_-]+)\b", text)
    if match:
        value = match.group(1)
        return sector_map.get(value, f"sector-{value}")
    return None


def _split_mission(text: str) -> list[str]:
    parts = re.split(r",|\bve sonra\b|\bsonra\b|\bardindan\b|\bve\b", text)
    return [part.strip() for part in parts if part.strip()]


def _mission_parts(text: str) -> list[str]:
    """Split a vertical transition such as ``kalkıp hedefe git`` into real steps."""
    parts = _split_mission(text)
    if len(parts) != 1:
        return parts
    transition = re.search(r"\b(kalkip|yukselip|cikip)\b", text)
    if transition is None:
        return parts
    verb = {
        "kalkip": "kalk",
        "yukselip": "yuksel",
        "cikip": "cik",
    }[transition.group(1)]
    first = f"{text[:transition.start()].strip()} {verb}".strip()
    second = text[transition.end() :].strip()
    return [part for part in [first, second] if part]


def _is_mission_qualifier_fragment(text: str) -> bool:
    stripped = text.strip()
    if re.fullmatch(r"(?:lider\s+)?(?:iha|drone)[-\s]?\d{1,2}", stripped):
        return True
    if re.fullmatch(r"grup[-\s]?[a-z0-9çğıöşü]+", stripped):
        return True
    if any(word in text for word in ["durum", "telemetri", "batarya"]) and any(
        word in text for word in ["bildir", "goster", "rapor"]
    ):
        return False
    if _numbers_excluding_speed(text) and any(word in text for word in ["saniye", "sn", "dakika", "bekle", "beklesin"]):
        return True
    if _numbers_excluding_speed(text):
        return False
    # Conditional route clauses carry context for the preceding navigation
    # step. A conditional fragment that starts the part is a qualifier, while
    # a condition after an earlier navigation verb stays attached to that
    # navigation step ("Köprüye git; Trafo çıkarsa dolaş").
    conditional_match = re.search(r"\b(?:eger|varsa|olursa|cikarsa)\b", text)
    if conditional_match is not None and not _has_navigation_verb(text[: conditional_match.start()]):
        return True
    scope_match = re.search(
        r"\b(?:baska\s+(?:iha|drone|aktor)|diger\s+rotalari\s+degistirme|"
        r"diger\s+ihalarin\s+yolunu\s+degistirme|yolunu\s+degistirme|rotasini\s+degistirme)\b",
        text,
    )
    if scope_match is not None and not _has_navigation_verb(text[: scope_match.start()]):
        return True
    if _target_ref_from_text(text) is not None and not _looks_like_navigation_target(text) and any(
        word in text for word in ["rapor", "raporla", "bildir", "bekle", "dur", "durup", "vardiginda"]
    ):
        return True
    if _target_ref_from_text(text) is not None:
        return False
    if any(word in text for word in ["okul", "kres", "hastane", "klinik", "saglik"]):
        return False
    if any(phrase in text for phrase in ["eve don", "geri don", "return home", "rth"]):
        return False
    qualifier_tokens = [
        "eger",
        "varsa",
        "olursa",
        "bina",
        "binalar",
        "ev",
        "evin",
        "engel",
        "yasak",
        "hassas",
        "girmeden",
        "carpmadan",
        "carpmayacak",
        "sadece lider",
        "lider iha",
        "ana lider",
        "raporla",
        "rapor",
        "bildir",
        "bildirimi",
        "durumu",
        "bekle",
        "bekleme",
        "kalabalik",
        "ozel alan",
        "insan",
        "plaka",
        "yaklasma",
        "yaklasmadan",
        "yeterliyse",
        "dusukse",
        "guvenli rota oner",
        "hareket etme",
        "konumunu sabitle",
        "gorev raporu",
        "baska iha",
        "baska drone",
        "baska aktor",
        "yolunu degistirme",
        "rotasini degistirme",
    ]
    return not _has_navigation_verb(text) and any(token in text for token in qualifier_tokens)


def _has_navigation_verb(text: str) -> bool:
    return bool(
        re.search(
            r"\b(?:git|gitsin|gider|gitsinler|ilerle|ilerlesin|ulas|ulassin|gec|gecsin|"
            r"yonlendir|gonder|sevket|konumlan|yaklas|dolas|gez|uc)\w*\b",
            text,
        )
    )


_DIRECTION_VECTORS = {
    "saga": (1.0, 0.0),
    "sola": (-1.0, 0.0),
    "ileri": (0.0, 1.0),
    "one": (0.0, 1.0),
    "duz": (0.0, 1.0),
    "geri": (0.0, -1.0),
}


def _compound_relative_plan_intent(normalized: str, telemetry: Telemetry) -> CommandIntent | None:
    moves = _relative_moves_from_text(normalized)
    if len(moves) < 2 and not ("kalk" in normalized and moves):
        return None

    policy = _route_policy_from_text(normalized)
    speed_mps = _speed_mps_from_text(normalized)
    cursor_x = telemetry.x
    cursor_y = telemetry.y
    cursor_altitude = max(telemetry.altitude, 10.0)
    steps: list[MissionStep] = []

    takeoff_altitude = _takeoff_altitude_from_text(normalized)
    if takeoff_altitude is not None and any(word in normalized for word in ["kalk", "yuksel", "cik"]):
        cursor_altitude = takeoff_altitude
        steps.append(
            MissionStep(
                action=Action.TAKEOFF,
                target_altitude=takeoff_altitude,
                route_policy=policy,
                note=f"Kalkış irtifası {takeoff_altitude:.1f} m olarak ayrıştırıldı.",
            )
        )

    for move in moves:
        direction_key = str(move["direction"])
        distance = float(move["distance"])
        direction = _DIRECTION_VECTORS[direction_key]
        cursor_x = round(cursor_x + direction[0] * distance, 2)
        cursor_y = round(cursor_y + direction[1] * distance, 2)
        steps.append(
            MissionStep(
                action=Action.GO_TO,
                x=cursor_x,
                y=cursor_y,
                target_altitude=cursor_altitude,
                speed_mps=speed_mps,
                route_policy=policy,
                note=(
                    f"{distance:.1f} m {direction_key} göreli hareketi "
                    f"({cursor_x:.1f}, {cursor_y:.1f}) hedefine çevrildi."
                ),
            )
        )

    if not steps:
        return None
    return CommandIntent(
        action=Action.MISSION_PLAN,
        steps=steps,
        route_policy=policy,
        speed_mps=speed_mps,
        confidence=0.86,
        reason="Kalkış ve ardışık göreli hareketler deterministik görev planına çevrildi.",
    )


def _relative_moves_from_text(text: str) -> list[dict[str, float | str]]:
    text = re.sub(r"\biha[-\s]?\d{1,2}\b|\bdrone-\d{1,2}\b", " ", text)
    patterns = [
        re.compile(
            r"(?P<distance>-?\d+(?:[.,]\d+)?)\s*(?:m|metre(?:ye|de)?|metre)?\s*(?:de\s+)?"
            r"(?P<direction>saga|sola|ileri|one|duz|geri)\b"
        ),
        re.compile(
            r"\b(?P<direction>saga|sola|ileri|one|duz|geri)\s*"
            r"(?P<distance>-?\d+(?:[.,]\d+)?)\s*(?:m|metre)?\b"
        ),
    ]
    moves: list[dict[str, float | str]] = []
    spans: list[tuple[int, int]] = []
    for pattern in patterns:
        for match in pattern.finditer(text):
            span = match.span()
            if any(_spans_overlap(span, existing) for existing in spans):
                continue
            direction = match.group("direction")
            distance = float(match.group("distance").replace(",", "."))
            if direction not in _DIRECTION_VECTORS:
                continue
            spans.append(span)
            moves.append({"index": span[0], "direction": direction, "distance": distance})
    moves.sort(key=lambda item: float(item["index"]))
    return moves


def _spans_overlap(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _takeoff_altitude_from_text(text: str) -> float | None:
    match = re.search(
        r"(?P<altitude>\d+(?:[.,]\d+)?)\s*(?:m|metre(?:ye)?|metre)?\s*(?:ye\s+|e\s+)?"
        r"(?:kalk|yuksel|cik)\b",
        text,
    )
    if match:
        return float(match.group("altitude").replace(",", "."))
    if any(word in text for word in ["kalk", "yuksel", "cik"]):
        numbers = _numbers_excluding_speed(text)
        if numbers:
            return numbers[0]
    return None


def _has_explicit_altitude_instruction(text: str) -> bool:
    return _takeoff_altitude_from_text(text) is not None or bool(
        re.search(r"\b(?:irtifa|z)\s*[:=]?\s*\d+(?:[.,]\d+)?", text)
    )


def _relative_move_intent(normalized: str, numbers: list[float], telemetry: Telemetry) -> CommandIntent | None:
    if any(phrase in normalized for phrase in ["eve don", "geri don", "baslangic noktasina", "baslangic konumuna"]):
        return None
    direction: tuple[float, float] | None = None
    if _has_direction_word(normalized, "saga"):
        direction = (1.0, 0.0)
    elif _has_direction_word(normalized, "sola"):
        direction = (-1.0, 0.0)
    elif _has_direction_word(normalized, "ileri", "one", "duz"):
        direction = (0.0, 1.0)
    elif _has_direction_word(normalized, "geri"):
        direction = (0.0, -1.0)
    if direction is None:
        return None
    if not numbers:
        return CommandIntent(action=Action.CLARIFICATION_NEEDED, confidence=0.7, reason="Göreceli hareket mesafesi eksik.")
    distance = numbers[0]
    altitude = numbers[1] if len(numbers) >= 2 else max(telemetry.altitude, 10.0)
    policy = _route_policy_from_text(normalized)
    speed_mps = _speed_mps_from_text(normalized)
    return CommandIntent(
        action=Action.GO_TO,
        x=round(telemetry.x + direction[0] * distance, 2),
        y=round(telemetry.y + direction[1] * distance, 2),
        target_altitude=altitude,
        speed_mps=speed_mps,
        route_policy=policy,
        confidence=0.82,
        reason="Göreceli yön/mesafe komutu nokta görevine çevrildi.",
    )


def _has_direction_word(text: str, *words: str) -> bool:
    return any(re.search(rf"\b{re.escape(word)}\b", text) for word in words)


def _local_observation_intent(text: str, telemetry: Telemetry) -> CommandIntent | None:
    if _target_ref_from_text(text) is not None:
        return None
    if any(word in text for word in ["suraya", "buraya", "oraya"]) and not any(word in text for word in ["bak", "kontrol", "gozlem", "foto", "goruntu"]):
        return None
    triggers = [
        "etraf",
        "cevre",
        "360",
        "bir tur",
        "tur at",
        "tur ats",
        "kontrol et",
        "sorun var mi",
        "bak",
        "gozlem",
        "goruntule",
        "genel durum",
    ]
    if not any(trigger in text for trigger in triggers):
        return None
    distance = 12.0
    numbers = _numbers_excluding_speed(text)
    if numbers and any(word in text for word in ["metre", "m "]):
        distance = max(5.0, min(30.0, abs(numbers[0])))
    altitude = max(telemetry.altitude, 12.0)
    return CommandIntent(
        action=Action.GO_TO,
        x=round(telemetry.x, 2),
        y=round(telemetry.y + distance, 2),
        target_altitude=altitude,
        speed_mps=_speed_mps_from_text(text),
        route_policy=_combine_route_policy(_route_policy_from_text(text), "auto_clearance"),
        confidence=0.76,
        reason="Yakın çevre gözlem komutu kısa güvenli saha hareketine çevrildi.",
    )


def _plain_numeric_target_requested(text: str) -> bool:
    if not any(word in text for word in ["nokta", "noktasi", "noktaya", "koordinat", "hedef"]):
        return False
    # A member id such as IHA-04 must never become a numeric coordinate.
    without_member_ids = re.sub(r"\b(?:iha|drone)[-\s]?\d{1,2}\b", "", text)
    numeric_pair = re.search(
        r"(?<!iha[-\s])(?<!drone[-\s])\b-?\d+(?:[.,]\d+)?\b\s+"
        r"\b-?\d+(?:[.,]\d+)?\b",
        without_member_ids,
    )
    return numeric_pair is not None


def _looks_like_payload_only_command(text: str) -> bool:
    if any(word in text for word in ["git", "gitsin", "ilerle", "yonlendir", "gonder", "yaklas", "konumlan"]):
        return False
    if any(word in text for word in ["ustune", "catisina", "tepesine", "yanina", "dolas", "gez"]):
        return False
    return any(word in text for word in ["baslat", "aktif", "icin", "için", "gorevi"])


TARGET_REFERENCES = {
    "lm-market": {
        "tokens": ["market", "bakkal"],
        "x": 37.0,
        "y": -2.0,
        "altitude": 14.5,
        "label": "Meydan Marketi",
    },
    "lm-cafe": {
        "tokens": ["kafe", "cafe", "kahve"],
        "x": -59.0,
        "y": -2.0,
        "altitude": 16.5,
        "label": "Koru Kafe",
    },
    "lm-pharmacy": {
        "tokens": ["eczane"],
        "x": -48.0,
        "y": 18.0,
        "altitude": 14.5,
        "label": "Semt Eczanesi",
    },
    "lm-bakery": {
        "tokens": ["firin", "fırın"],
        "x": -11.0,
        "y": -2.0,
        "altitude": 15.5,
        "label": "Çınar Fırını",
    },
    "lm-service": {
        "tokens": ["servis", "bakim", "bakım"],
        "x": 85.0,
        "y": -50.0,
        "altitude": 16.0,
        "label": "Bakım Servis Noktası",
    },
    "lm-north-depot": {
        "tokens": ["kuzey depo", "kuzey depoya", "depo", "depo teslim"],
        "x": 128.0,
        "y": 168.0,
        "altitude": 16.0,
        "label": "Kuzey Depo",
    },
    "lm-north-relay": {
        "tokens": ["kuzey role noktasi", "kuzey röle noktası", "role noktasi", "röle noktası"],
        "x": 78.0,
        "y": 176.0,
        "altitude": 18.0,
        "label": "Kuzey Röle Noktası",
    },
    "lm-transformer": {
        "tokens": ["trafo merkezi", "trafo", "trafo-t2"],
        "x": 164.0,
        "y": -18.0,
        "altitude": 18.0,
        "label": "Trafo Merkezi",
    },
    "lm-loading-ramp": {
        "tokens": ["yukleme rampasi", "yükleme rampası", "rampa"],
        "x": 150.0,
        "y": -62.0,
        "altitude": 16.0,
        "label": "Yükleme Rampası",
    },
    "lm-bridge": {
        "tokens": ["kopru-2", "köprü-2", "kopru", "köprü"],
        "x": 132.0,
        "y": 142.0,
        "altitude": 14.0,
        "label": "Köprü Geçişi",
    },
    "lm-parking": {
        "tokens": ["otopark", "park alani", "park alan"],
        "x": 82.0,
        "y": 34.0,
        "altitude": 14.0,
        "label": "Semt Otoparkı",
    },
    "lm-park": {
        "tokens": ["park", "parka", "mahalle park", "mahalle parki", "yuruyus yolu", "yesil alan"],
        "x": -128.0,
        "y": 42.0,
        "altitude": 16.0,
        "label": "Koru Parkı",
    },
    "lm-west-woodland": {
        "tokens": ["bati korulugu", "bati koruluguna", "bati korusuna", "koruluk", "koruluga", "bati agaclik", "bati agacligina"],
        "x": -214.0,
        "y": 188.0,
        "altitude": 12.0,
        "label": "Batı Koruluğu",
    },
    "lm-west-park-belt": {
        "tokens": ["bati park kusagi", "bati park kusagina", "bati park kuşağı", "bati parka", "park kusagi", "park kusagina"],
        "x": -214.0,
        "y": -32.0,
        "altitude": 12.0,
        "label": "Batı Park Kuşağı",
    },
    "lm-north-woodland": {
        "tokens": ["kuzey agacligi", "kuzey agacligina", "kuzey korusu"],
        "x": 0.0,
        "y": 216.0,
        "altitude": 12.0,
        "label": "Kuzey Ağaçlığı",
    },
    "lm-east-sports": {
        "tokens": ["dogu spor alani", "dogu spor alanina", "spor alanina", "spor alani"],
        "x": 214.0,
        "y": 92.0,
        "altitude": 12.0,
        "label": "Doğu Spor Alanı",
    },
    "lm-east-rain-garden": {
        "tokens": ["dogu yagmur bahcesi", "yagmur bahcesine", "yagmur bahcesi"],
        "x": 214.0,
        "y": -112.0,
        "altitude": 12.0,
        "label": "Doğu Yağmur Bahçesi",
    },
    "lm-south-grove": {
        "tokens": ["guney korusu", "guney korusuna", "guney agacligi"],
        "x": 0.0,
        "y": -212.0,
        "altitude": 12.0,
        "label": "Güney Korusu",
    },
    "lm-grass-field": {
        "tokens": ["cim alan", "cim alana", "cim", "spor ve acik alan", "acik cim"],
        "x": 96.0,
        "y": 84.0,
        "altitude": 12.0,
        "label": "Spor ve Açık Alan",
    },
    "lm-school": {
        "tokens": ["egitim yerleskesi", "eğitim yerleşkesi", "egitim kampusu", "eğitim kampüsü", "okul kampusu", "okul kampüsü"],
        "x": -96.0,
        "y": 8.0,
        "altitude": 18.0,
        "label": "Eğitim Yerleşkesi",
    },
    "lm-kindergarten": {
        "tokens": ["kres", "krese", "kresin", "kres birimi", "kres birimine", "anaokulu", "okul bahcesi", "okul bahçesi"],
        "x": 48.0,
        "y": 56.0,
        "altitude": 13.0,
        "label": "Kreş Birimi",
    },
    "lm-clinic": {
        "tokens": ["klinik birimi", "klinik birimine", "klinik", "klinige", "klinigin"],
        "x": 96.0,
        "y": 8.0,
        "altitude": 15.0,
        "label": "Klinik Birimi",
    },
    "lm-health-center": {
        "tokens": ["saglik birimi", "saglik birimine", "saglik merkezi", "saglik merkezine", "hastane", "hastaneye", "hastane binasi", "hastane binasına", "saglik kampusu", "sağlık kampüsü"],
        "x": -48.0,
        "y": 56.0,
        "altitude": 21.0,
        "label": "Sağlık Birimi",
    },
    "lm-library": {
        "tokens": ["kutuphane", "kutuphaneye", "kutuphanenin", "semt kutuphanesi", "semt kutuphanesine", "kitaplik"],
        "x": 0.0,
        "y": 104.0,
        "altitude": 16.0,
        "label": "Semt Kütüphanesi",
    },
    "lm-business-center": {
        "tokens": ["is hani", "is hanina", "ofis", "ticaret binasi"],
        "x": 11.0,
        "y": -2.0,
        "altitude": 15.5,
        "label": "Meydan İş Hanı",
    },
    "lm-public-service": {
        "tokens": ["kamu hizmet binasi", "kamu hizmet binasina", "kamu hizmet", "kamu hizmet noktasi", "belediye", "kamu binasi"],
        "x": 0.0,
        "y": 56.0,
        "altitude": 20.0,
        "label": "Kamu Hizmet Binası",
    },
    "lm-residential": {
        "tokens": ["ev", "bahce", "bahceye", "konut", "mahalle", "evin"],
        "x": -146.0,
        "y": -118.0,
        "altitude": 14.0,
        "label": "Çınar Konut Adası",
    },
    "lm-building": {
        "tokens": ["apartman", "bina", "binanin", "cati", "catinin", "cephe", "kapi", "kapinin"],
        "x": 106.0,
        "y": 48.0,
        "altitude": 22.0,
        "label": "Ufuk Apartmanı",
    },
    "lm-road": {
        "tokens": ["meydan caddesi", "meydan caddesine", "ana cadde", "yol", "sokak", "cadde", "kavsak", "yaya gecidi", "lamba", "lambalar", "trafik"],
        "x": 0.0,
        "y": -16.0,
        "altitude": 12.0,
        "label": "Meydan Caddesi",
    },
    "lm-service-connection-road": {
        "tokens": ["servis baglanti caddesi", "servis baglanti caddesine", "servis bağlantı caddesi"],
        "x": 0.0,
        "y": 80.0,
        "altitude": 12.0,
        "label": "Servis Bağlantı Caddesi",
    },
    "lm-north-axis-road": {
        "tokens": ["kuzey aksi bulvari", "kuzey aksi bulvarina", "kuzey aksı bulvarı", "bulvar"],
        "x": -24.0,
        "y": 8.0,
        "altitude": 12.0,
        "label": "Kuzey Aksı Bulvarı",
    },
    "lm-koru-connection-road": {
        "tokens": ["koru baglanti caddesi", "koru baglanti caddesine", "koru bağlantı caddesi"],
        "x": 72.0,
        "y": 8.0,
        "altitude": 12.0,
        "label": "Koru Bağlantı Caddesi",
    },
    "lm-sports-field": {
        "tokens": ["spor sahasi", "saha", "sahanin"],
        "x": 128.0,
        "y": -92.0,
        "altitude": 18.0,
        "label": "Semt Spor Sahası",
    },
    "lm-open-lot": {
        "tokens": ["bos arsa", "arsa", "acik alan", "guvenli yer", "engelsiz bekleme"],
        "x": 140.0,
        "y": -128.0,
        "altitude": 12.0,
        "label": "Açık Bekleme Alanı",
    },
}


def _looks_like_navigation_target(text: str) -> bool:
    return any(
        word in text
        for word in [
            "git",
            "gitsin",
            "gel",
            "gelsin",
            "ilerle",
            "ilerlesin",
            "ulas",
            "ulassin",
            "gec",
            "uc",
            "ustune",
            "ustunden",
            "uzerinden",
            "catisina",
            "catinin",
            "tepesine",
            "tepesne",
            "yanina",
            "yaklas",
            "konumlan",
            "sabitlen",
            "dolas",
            "dolassin",
            "gez",
            "kontrol",
            "gozlem",
            "gozlemle",
            "goruntule",
            "foto",
            "fotograf",
            "bak",
            "incele",
            "tara",
            "takip",
            "rota izle",
            "yonlendir",
            "gonder",
            "gotur",
            "sevket",
            "tur at",
        ]
    )


def _target_ref_from_text(text: str) -> str | None:
    matches: list[tuple[int, int, str, bool]] = []
    for target_id, spec in TARGET_REFERENCES.items():
        for token in spec["tokens"]:
            if " " in token:
                position = text.find(token)
            else:
                match = re.search(rf"\b{re.escape(token)}\w*\b", text)
                position = match.start() if match else -1
            if position >= 0:
                # Commands may mention an obstacle only in a trailing
                # condition: "Köprü-2'ye git; Trafo-T2 çıkarsa dolaş".
                # The earliest named landmark is the navigation target;
                # a longer token wins only when it starts at the same point.
                is_specific = " " in token or "-" in token or len(token) >= 6
                matches.append((position, -len(token), target_id, is_specific))
    if not matches:
        return None
    # Generic words such as "saha" or "yol" can appear in the command
    # preamble. Prefer a later but explicit landmark name over those words.
    # If no specific name exists, a concise target such as "market" still
    # remains a valid destination.
    preferred = [match for match in matches if match[3]] or matches
    return min(preferred)[2]


def _returns_to_start_requested(text: str) -> bool:
    return any(
        phrase in text
        for phrase in [
            "eve don",
            "geri don",
            "return home",
            "rth",
            "baslangic noktasina",
            "baslangic konumuna",
            "baslangica don",
        ]
    )


def _target_token_matches(text: str, token: str) -> bool:
    if " " in token:
        return token in text
    return re.search(rf"\b{re.escape(token)}\w*\b", text) is not None


def _target_ref_intent(text: str, telemetry: Telemetry, target_ref: str) -> CommandIntent:
    spec = TARGET_REFERENCES[target_ref]
    rooftop_target = _is_rooftop_target_request(text)
    policy = _route_policy_from_text(text)
    if rooftop_target:
        policy = _combine_route_policy(policy, "roof_anchor auto_clearance")
    explicit_altitude = _takeoff_altitude_from_text(text)
    altitude = (
        explicit_altitude
        if explicit_altitude is not None
        else spec["altitude"]
        if rooftop_target
        else max(telemetry.altitude, 10.0)
    )
    intent = CommandIntent(
        action=Action.GO_TO,
        x=float(spec["x"]),
        y=float(spec["y"]),
        target_altitude=altitude,
        speed_mps=_speed_mps_from_text(text),
        route_policy=policy,
        target_ref=target_ref,
        confidence=0.86,
        reason=f"{spec['label']} hedefi bina/landmark referansından çözüldü.",
    )
    return _apply_subject_context(intent, text)


def _is_rooftop_target_request(text: str) -> bool:
    return any(word in text for word in ["ustune", "ustunden", "catisina", "catida", "tepesine", "tepesinde"])


def _navigation_repair_intent(normalized: str, numbers: list[float], telemetry: Telemetry) -> CommandIntent | None:
    policy = _route_policy_from_text(normalized)
    if not policy:
        return None
    relative = _relative_move_intent(normalized, numbers, telemetry)
    if relative is not None and relative.action == Action.GO_TO:
        return relative.model_copy(update={"route_policy": _combine_route_policy(relative.route_policy, policy)})
    return None


def _route_policy_from_text(text: str) -> str:
    policies: list[str] = []
    obstacle_tokens = ["bina", "binalar", "ev", "evin", "engel", "carpmayacak", "carpmadan", "carpisma"]
    vertical_tokens = [
        "yuksel",
        "ustunden",
        "uzerinden",
        "ustune",
        "tepesine",
        "tepesne",
        "tepesi",
        "catisina",
        "catinin",
        "carpmayacak",
        "kadar",
    ]
    if any(word in text for word in obstacle_tokens) and any(word in text for word in vertical_tokens):
        policies.append("auto_clearance")
    if any(word in text for word in ["yasak", "hassas", "nfz"]) and any(
        word in text for word in ["girmeden", "girme", "kacin", "dolasma", "dolas", "etraf"]
    ):
        policies.append("avoid_restricted")
    if any(word in text for word in ["ustune", "catisina", "catinin", "catida", "ustunden", "tepesine", "tepesne"]):
        policies.append("roof_anchor")
        policies.append("auto_clearance")
    return " ".join(dict.fromkeys(policies))


def _combine_route_policy(*values: str) -> str:
    tokens: list[str] = []
    for value in values:
        tokens.extend(token for token in value.split() if token)
    return " ".join(dict.fromkeys(tokens))
