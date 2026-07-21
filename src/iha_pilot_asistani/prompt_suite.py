from __future__ import annotations

import json
import time
from dataclasses import dataclass
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .agent import PilotAssistant
from .config import AppConfig
from .models import Action, DecisionStatus, SwarmMember, SwarmState
from .parser import TARGET_REFERENCES, build_parser


@dataclass(frozen=True)
class PromptSuiteCase:
    prompt_id: str
    title: str
    command: str
    mode: str
    scout_hold_ref: str | None = None
    scout_hold_xy: tuple[float, float] | None = None
    expects_photo: bool = False
    notes: tuple[str, ...] = ()


PROMPT_SUITE_CASES: list[PromptSuiteCase] = [
    PromptSuiteCase(
        "prompt-01",
        "Ana lider, iki takım ve lider ayrılması",
        """Tek bir görev senaryosu oluştur ve adımları kesin sırayla uygula.

Adım 1: Ana lider güvenli irtifada çim alana gitsin ve bekleme moduna geçsin.
Adım 2: Keşif takımı parka gitsin; takım üyeleri park çevresinde halka düzeninde güvenli mesafeyle konumlansın.
Adım 3: Röle takımı kütüphaneye gitsin; lider kütüphane merkezine yakın güvenli noktada, diğer üyeler çevrede beklesin.
Adım 4: Sadece keşif takımının lideri parktan ayrılıp iş hanına gitsin; diğer keşif üyeleri park çevresinde kalsın.
Adım 5: Sadece röle takımının lideri kütüphaneden ayrılıp kamu hizmet binasına gitsin; diğer röle üyeleri kütüphane çevresinde kalsın.

Tüm görev boyunca güvenli irtifa, engelden kaçınma, yasaklı alana girmeme ve takım içi güvenli mesafe kurallarını uygula.

2D görünümde rotaları, hedefleri, bekleme noktalarını ve lider ayrılmalarını göster.
3D görünümde irtifa değişimlerini, formasyonu ve her adımın tamamlanma durumunu göster.
Görev sonunda her İHA'nın son konumunu ve görev durumunu tablo halinde ver.""",
        mode="named_group_sequence",
        scout_hold_ref="lm-park",
    ),
    PromptSuiteCase(
        "prompt-02",
        "Keşif, röle ve fotoğraf payload",
        """Aşağıdaki görevi tek prompt içinde sıralı olarak planla, yürüt ve 2D/3D olarak görselleştir.

Adım 1: Ana lider güvenli irtifada çim alana ilerlesin.
Adım 2: Keşif takımı kreş çevresine yaklaşmadan dış sınırdaki güvenli bekleme noktasına gitsin.
Adım 3: Keşif takımındaki kameralı en uygun İHA, takım liderinin izniyle güvenli mesafeden genel çevre fotoğrafı çeksin.
Adım 4: Röle takımı kütüphaneye gitsin ve bağlantı kapsama düzeninde konumlansın.
Adım 5: Sadece keşif lideri iş hanına gitsin; keşif takımının diğer üyeleri kreş dış bekleme noktasında kalsın.
Adım 6: Sadece röle lideri kamu hizmet binasına gitsin; röle takımının diğer üyeleri kütüphane çevresinde bağlantı görevini sürdürsün.

2D haritada tüm rotaları, ayrılma noktalarını ve bekleme bölgelerini göster.
3D görünümde İHA irtifalarını, hedef çevresindeki konumlanmayı ve payload kullanım anını göster.
Her adım tamamlandığında kısa durum raporu üret.""",
        mode="named_group_sequence",
        scout_hold_xy=(78.0, 56.0),
        expects_photo=True,
    ),
    PromptSuiteCase(
        "prompt-03",
        "Takım bölünmesi ve lider ayrılması",
        """Çok takımlı sıralı İHA görevi oluştur.

Adım 1: Ana lider başlangıç noktasından çim alana gitsin ve orada sabit beklesin.
Adım 2: Keşif takımı park çevresine gitsin ve parkın dört farklı köşesine güvenli aralıklarla dağılsın.
Adım 3: Röle takımı cadde boyunca düşük hızda ilerleyerek kütüphaneye ulaşsın.
Adım 4: Keşif takımından sadece lider iş hanına gitsin; diğer keşif üyeleri park köşelerindeki bekleme noktalarında kalsın.
Adım 5: Röle takımından sadece lider kamu hizmet binasına gitsin; diğer röle üyeleri kütüphane çevresinde röle düzeninde kalsın.
Adım 6: Ana lider tüm takımların son konum raporunu alsın.

Görev kesinlikle bu sırayla yürütülsün.
Hiçbir takım lider ayrılması sırasında komple hareket etmesin; sadece belirtilen lider hareket etsin.

2D haritada rota çizgileri, takım renkleri, bekleme noktaları ve ayrılan lider rotaları gösterilsin.
3D sahnede formasyon, irtifa, engelden kaçınma ve hedef çevresi konumlanma gösterilsin.""",
        mode="named_group_sequence",
        scout_hold_ref="lm-park",
    ),
    PromptSuiteCase(
        "prompt-04",
        "Ana lider ilerlerken tekil İHA ayrılması",
        """Tek senaryoda adım adım çoklu İHA görevi planla ve görselleştir.

Adım 1: Ana lider güvenli irtifada çim alana doğru ilerlemeye başlasın.
Adım 2: Ana lider 10 metre ilerlediğinde İHA-02 gruptan ayrılsın ve market çevresindeki güvenli bekleme noktasına gitsin.
Adım 3: Ana lider 20 metre ilerlediğinde İHA-03 gruptan ayrılsın ve park çevresindeki güvenli gözlem noktasına gitsin.
Adım 4: Ana lider 30 metre ilerlediğinde İHA-04 gruptan ayrılsın ve kütüphane çevresinde beklesin.
Adım 5: Ana lider çim alana ulaştığında bekleme moduna geçsin.
Adım 6: Görev sonunda tüm İHA'ların konumları, ayrılma zamanları ve görev durumları raporlansın.

2D görünümde ana lider rotası, ayrılma noktaları ve her İHA'nın son konumu gösterilsin.
3D görünümde irtifa, ayrılma manevraları ve güvenli mesafe korunumu gösterilsin.""",
        mode="individual_split_sequence",
    ),
    PromptSuiteCase(
        "prompt-05",
        "Kreş dış sınırı ve röle lider ayrılması",
        """Aşağıdaki çok takımlı görevi tek promptta ve kesin sıralamayla uygula.

Adım 1: Ana lider çim alana gitsin.
Adım 2: Keşif takımı kreş çevresine yaklaşmadan güvenli dış sınır hattına gitsin ve orada beklesin.
Adım 3: Röle takımı kütüphaneye gitsin ve bağlantı kapsama formasyonuna geçsin.
Adım 4: Keşif takımının sadece lideri iş hanına gitsin; keşif takımının diğer üyeleri kreş dış sınır hattında sabit kalsın.
Adım 5: Röle takımının sadece lideri kamu hizmet binasına gitsin; röle takımının diğer üyeleri kütüphane çevresinde sabit kalsın.
Adım 6: Ana lider tüm ekiplerden durum raporu alsın.

Görev boyunca hassas alanlara yaklaşma, engellerden kaçın, güvenli irtifayı koru ve yasaklı bölgelere girme.
2D haritada takım rotalarını, lider ayrılmalarını ve bekleme alanlarını göster.
3D görünümde tüm İHA'ların irtifasını, formasyonlarını ve hedef çevresindeki güvenli mesafelerini göster.""",
        mode="named_group_sequence",
        scout_hold_xy=(78.0, 56.0),
    ),
    PromptSuiteCase(
        "prompt-06",
        "Park payload ve lider ayrılması",
        """Tek bir görev olarak aşağıdaki adımları sırayla çalıştır.

Adım 1: Ana lider güvenli irtifada çim alana gitsin.
Adım 2: Keşif takımı parka gitsin ve park çevresinde güvenli halka formasyonu oluştursun.
Adım 3: Keşif takımındaki kameralı İHA parkın genel çevre fotoğrafını güvenli irtifadan çeksin.
Adım 4: Röle takımı kütüphaneye gitsin ve bağlantı rölesi düzeninde beklesin.
Adım 5: Keşif lideri takımdan ayrılsın ve iş hanına gitsin; diğer keşif üyeleri park çevresinde kalsın.
Adım 6: Röle lideri takımdan ayrılsın ve kamu hizmet binasına gitsin; diğer röle üyeleri kütüphane çevresinde kalsın.
Adım 7: Tüm İHA'lar görev sonu konum ve batarya raporu versin.

2D haritada her adımın rotası, görev alanı ve ayrılma noktası çizilsin.
3D görünümde irtifa, kamera kullanım anı, takım formasyonları ve lider ayrılmaları gösterilsin.""",
        mode="named_group_sequence",
        scout_hold_ref="lm-park",
        expects_photo=True,
    ),
    PromptSuiteCase(
        "prompt-07",
        "Eşzamanlı başlangıç, sıralı lider ayrılması",
        """Çok takımlı görevi tek senaryo olarak yürüt ve 2D/3D görselleştir.

Adım 1: Ana lider çim alana giderken keşif takımı kreşin güvenli dış noktasına, röle takımı ise kütüphaneye eşzamanlı olarak ilerlesin.
Adım 2: Tüm ekiplerin hedeflerine ulaştığı doğrulandıktan sonra keşif takımının sadece lideri iş hanına gitsin.
Adım 3: Keşif lideri iş hanına ulaştıktan sonra röle takımının sadece lideri kamu hizmet binasına gitsin.
Adım 4: Keşif takımının diğer üyeleri kreş dış noktasında, röle takımının diğer üyeleri kütüphane çevresinde beklemeye devam etsin.
Adım 5: Ana lider tüm ekiplerden son durum raporu alsın.

2D haritada eşzamanlı başlangıç rotalarını, lider ayrılma rotalarını ve son konumları göster.
3D görünümde irtifa, formasyon, güvenli mesafe ve hedef çevresi konumlanmayı göster.""",
        mode="named_group_sequence",
        scout_hold_xy=(78.0, 56.0),
        notes=("Eşzamanlı başlangıç mevcut deterministik engine'de fazlı mission plan olarak temsil edilir.",),
    ),
    PromptSuiteCase(
        "prompt-08",
        "Güvenlik ağırlıklı lider ayrılması",
        """Aşağıdaki görevi güvenlik öncelikli olarak tek promptta sırayla uygula.

Adım 1: Ana lider çim alana gitsin; rota üzerinde engel algılanırsa güvenli mesafede durup alternatif rota kullansın.
Adım 2: Keşif takımı kreşe yaklaşmadan güvenli dış bekleme noktasına gitsin; kreş sınırına gereğinden fazla yaklaşmasın.
Adım 3: Röle takımı kütüphaneye gitsin; bina, ağaç ve insan yoğunluğu olan alanlardan güvenli mesafeyi korusun.
Adım 4: Sadece keşif lideri iş hanına gitsin; diğer keşif üyeleri kreş dış noktasında beklesin.
Adım 5: Sadece röle lideri kamu hizmet binasına gitsin; diğer röle üyeleri kütüphane çevresinde beklesin.
Adım 6: Yasaklı bölge, engel veya düşük batarya algılanırsa ilgili İHA güvenli bekleme moduna geçsin ve görev raporuna uyarı eklesin.

2D görünümde güvenli rota, engel kaçınma rotası ve bekleme noktaları gösterilsin.
3D görünümde güvenli irtifa, bina/engel mesafesi ve takım formasyonu gösterilsin.""",
        mode="named_group_sequence",
        scout_hold_xy=(78.0, 56.0),
    ),
    PromptSuiteCase(
        "prompt-09",
        "Takım liderleri ve üyeleri karışmasın",
        """Aşağıdaki görevde takım liderleri ve takım üyeleri kesinlikle karıştırılmadan hareket etsin.

Adım 1: Ana lider çim alana gitsin ve orada beklesin.
Adım 2: Keşif lideri, keşif takımını kreş çevresindeki güvenli dış bekleme noktasına götürsün.
Adım 3: Röle lideri, röle takımını kütüphane çevresindeki güvenli bağlantı noktasına götürsün.
Adım 4: Keşif lideri tek başına keşif takımından ayrılsın ve iş hanına gitsin. Keşif takımının diğer üyeleri hareket etmesin.
Adım 5: Röle lideri tek başına röle takımından ayrılsın ve kamu hizmet binasına gitsin. Röle takımının diğer üyeleri hareket etmesin.
Adım 6: Ana lider, keşif lideri, röle lideri ve takım üyelerinin son konumları ayrı ayrı raporlansın.

2D haritada ana lider, keşif takımı, röle takımı ve ayrılan liderler ayrı sembollerle gösterilsin.
3D görünümde tüm İHA'ların irtifa ve mesafe bilgileri gösterilsin.
Her adım tamamlanmadan sonraki adıma geçilmesin.""",
        mode="named_group_sequence",
        scout_hold_xy=(78.0, 56.0),
    ),
    PromptSuiteCase(
        "prompt-10",
        "Görev sonu doğrulama",
        """Tek prompt içinde çok takımlı sıralı görev oluştur.

Adım 1: Ana lider çim alana gitsin.
Adım 2: Keşif takımı kreşin güvenli dış noktasına gitsin.
Adım 3: Röle takımı kütüphaneye gitsin.
Adım 4: Keşif takımının sadece lideri iş hanına gitsin.
Adım 5: Röle takımının sadece lideri kamu hizmet binasına gitsin.

Görev bitince şu doğrulamaları yap:
- Ana lider çim alanda mı?
- Keşif takımının lider olmayan üyeleri kreş dış noktasında mı?
- Keşif lideri iş hanında mı?
- Röle takımının lider olmayan üyeleri kütüphanede mi?
- Röle lideri kamu hizmet binasında mı?
- Hiçbir takım üyesi yanlışlıkla lideri takip etti mi?
- Tüm rotalar güvenli irtifa ve engelden kaçınma kurallarına uygun mu?

2D haritada her doğrulama noktasını işaretle.
3D görünümde son konumları ve irtifaları göster.
Sonuçta \"başarılı\", \"eksik\" veya \"çelişkili\" olarak görev değerlendirmesi üret.""",
        mode="named_group_sequence",
        scout_hold_xy=(78.0, 56.0),
    ),
]


def run_prompt_suite(
    config: AppConfig,
    output_path: Path = Path("logs/prompt_suite_results.jsonl"),
    summary_path: Path = Path("logs/prompt_suite_summary.json"),
    parser_mode: str = "rule",
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    with TemporaryDirectory(prefix="iha_prompt_suite_") as temp_dir:
        temp_root = Path(temp_dir)
        for case in PROMPT_SUITE_CASES:
            case_config = replace(
                config,
                data_dir=temp_root / case.prompt_id / "data",
                certificate_dir=temp_root / case.prompt_id / "certificates",
            )
            assistant = PilotAssistant(case_config, build_parser(parser_mode, case_config))
            results.append(_run_prompt_case(assistant, case))
    _write_prompt_results(output_path, results)
    _write_prompt_summary(summary_path, results, output_path, parser_mode)
    return results


def _run_prompt_case(assistant: PilotAssistant, case: PromptSuiteCase) -> dict[str, Any]:
    assistant.reset()
    assistant.reset_swarm()
    scout_group = assistant.upsert_task_group(name="Keşif Takımı", member_ids=["IHA-02", "IHA-03"], leader_id="IHA-02")
    relay_group = assistant.upsert_task_group(name="Röle Takımı", member_ids=["IHA-04", "IHA-05"], leader_id="IHA-04")
    before_swarm = assistant.swarm_state().model_copy(deep=True)
    before_telemetry = assistant.telemetry()
    start = time.perf_counter()
    preview = assistant.preview(case.command)
    preview_latency_ms = (time.perf_counter() - start) * 1000
    preview_swarm_unchanged = assistant.swarm_state() == before_swarm
    preview_telemetry_unchanged = assistant.telemetry() == before_telemetry

    start = time.perf_counter()
    execution = assistant.process(case.command)
    execution_latency_ms = (time.perf_counter() - start) * 1000
    after_swarm = assistant.swarm_state()

    checks = _case_checks(
        case=case,
        before=before_swarm,
        after=after_swarm,
        preview=preview,
        execution=execution,
        preview_swarm_unchanged=preview_swarm_unchanged,
        preview_telemetry_unchanged=preview_telemetry_unchanged,
    )
    critical_passed = all(item["passed"] for item in checks if item["severity"] == "critical")
    warning_passed = all(item["passed"] for item in checks if item["severity"] == "warning")
    status = "geçti" if critical_passed and warning_passed else ("kısmi" if critical_passed else "başarısız")
    affected = execution.actor_scope.affected_member_ids
    final_positions = {
        member.id: {
            "x": round(member.x, 2),
            "y": round(member.y, 2),
            "z": round(member.altitude, 2),
            "photo_count": member.payload.camera.photo_count,
            "recording": member.payload.camera.recording,
            "active_task": member.payload.active_task.value if member.payload.active_task else None,
        }
        for member in after_swarm.members
    }
    return {
        "prompt_id": case.prompt_id,
        "title": case.title,
        "status": status,
        "passed": status == "geçti",
        "partial": status == "kısmi",
        "command": case.command,
        "mode": case.mode,
        "notes": list(case.notes),
        "preview": {
            "status": preview.status.value,
            "action": preview.intent.action.value,
            "step_count": len(preview.intent.steps),
            "state_unchanged": preview_swarm_unchanged and preview_telemetry_unchanged,
            "latency_ms": round(preview_latency_ms, 2),
        },
        "execution": {
            "status": execution.status.value,
            "action": execution.intent.action.value,
            "step_count": len(execution.intent.steps),
            "affected_member_ids": affected,
            "response": execution.response,
            "latency_ms": round(execution_latency_ms, 2),
        },
        "groups": {
            "scout": scout_group.model_dump(mode="json"),
            "relay": relay_group.model_dump(mode="json"),
        },
        "checks": checks,
        "final_positions": final_positions,
        "visualization": {
            "swarm_state_available": execution.swarm_state is not None,
            "affected_members_for_2d_3d": affected,
            "route_or_position_update_visible": bool(execution.swarm_state and affected),
        },
    }


def _case_checks(
    *,
    case: PromptSuiteCase,
    before: SwarmState,
    after: SwarmState,
    preview,
    execution,
    preview_swarm_unchanged: bool,
    preview_telemetry_unchanged: bool,
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    before_members = {member.id: member for member in before.members}
    after_members = {member.id: member for member in after.members}

    def add(name: str, passed: bool, detail: str, severity: str = "critical") -> None:
        checks.append({"name": name, "passed": bool(passed), "severity": severity, "detail": detail})

    add("preview_accepted", preview.status == DecisionStatus.ACCEPTED, f"preview={preview.status.value}")
    add("preview_mission_plan", preview.intent.action == Action.MISSION_PLAN, f"action={preview.intent.action.value}")
    add("preview_no_swarm_mutation", preview_swarm_unchanged, "preview sonrası swarm state değişmedi")
    add("preview_no_telemetry_mutation", preview_telemetry_unchanged, "preview sonrası ana telemetri değişmedi")
    add("execution_accepted", execution.status == DecisionStatus.ACCEPTED, f"execution={execution.status.value}")
    add("execution_mission_plan", execution.intent.action == Action.MISSION_PLAN, f"action={execution.intent.action.value}")
    add("execution_has_swarm_state", execution.swarm_state is not None, "2D/3D için swarm_state döndü")
    expected_step_floor = 4 if case.mode == "individual_split_sequence" else (6 if case.expects_photo else 5)
    add("step_count", len(execution.intent.steps) >= expected_step_floor, f"steps={len(execution.intent.steps)}, min={expected_step_floor}")
    add("response_order", _response_has_ordered_steps(execution.response, expected_step_floor), "yanıtta adım sırası korunuyor")

    if case.mode == "individual_split_sequence":
        _add_position_check(checks, after_members["IHA-01"], "lm-grass-field", "main_leader_grass")
        _add_position_check(checks, after_members["IHA-02"], "lm-market", "iha_02_market")
        _add_position_check(checks, after_members["IHA-03"], "lm-park", "iha_03_park")
        _add_position_check(checks, after_members["IHA-04"], "lm-library", "iha_04_library")
        unchanged_ids = ["IHA-05", "IHA-06", "IHA-07", "IHA-08", "IHA-09", "IHA-10"]
    else:
        _add_position_check(checks, after_members["IHA-01"], "lm-grass-field", "main_leader_grass")
        _add_position_check(checks, after_members["IHA-02"], "lm-business-center", "scout_leader_business_center")
        if case.scout_hold_xy is not None:
            _add_xy_check(checks, after_members["IHA-03"], case.scout_hold_xy, "scout_nonleader_hold")
        else:
            _add_position_check(checks, after_members["IHA-03"], case.scout_hold_ref or "lm-park", "scout_nonleader_hold")
        _add_position_check(checks, after_members["IHA-04"], "lm-public-service", "relay_leader_public_service")
        _add_position_check(checks, after_members["IHA-05"], "lm-library", "relay_nonleader_library")
        unchanged_ids = ["IHA-06", "IHA-07", "IHA-08", "IHA-09", "IHA-10"]

    for member_id in unchanged_ids:
        add(
            f"{member_id.lower()}_unchanged",
            _member_same_position(before_members[member_id], after_members[member_id]),
            f"{member_id} görevin dışında kaldı",
        )

    if case.expects_photo:
        add(
            "payload_photo",
            after_members["IHA-02"].payload.camera.photo_count > before_members["IHA-02"].payload.camera.photo_count,
            f"IHA-02 photo_count={after_members['IHA-02'].payload.camera.photo_count}",
        )

    affected = set(execution.actor_scope.affected_member_ids)
    expected_affected = {"IHA-01", "IHA-02", "IHA-03", "IHA-04"}
    if case.mode != "individual_split_sequence":
        expected_affected.add("IHA-05")
    add(
        "actor_scope",
        expected_affected.issubset(affected) and affected.issubset({"IHA-01", "IHA-02", "IHA-03", "IHA-04", "IHA-05"}),
        f"affected={sorted(affected)}",
    )
    add(
        "visualization_ready",
        execution.swarm_state is not None and bool(execution.actor_scope.affected_member_ids),
        "2D/3D seçili aktör ve son swarm state mevcut",
    )
    return checks


def _add_position_check(checks: list[dict[str, Any]], member: SwarmMember, target_ref: str, name: str) -> None:
    target = TARGET_REFERENCES[target_ref]
    _add_xy_check(checks, member, (float(target["x"]), float(target["y"])), name)


def _add_xy_check(checks: list[dict[str, Any]], member: SwarmMember, target: tuple[float, float], name: str) -> None:
    distance = ((member.x - target[0]) ** 2 + (member.y - target[1]) ** 2) ** 0.5
    checks.append(
        {
            "name": name,
            "passed": distance <= 18.5,
            "severity": "critical",
            "detail": f"{member.id}=({member.x:.1f},{member.y:.1f}), hedef=({target[0]:.1f},{target[1]:.1f}), mesafe={distance:.1f} m",
        }
    )


def _member_same_position(before: SwarmMember, after: SwarmMember) -> bool:
    return (
        round(before.x, 4) == round(after.x, 4)
        and round(before.y, 4) == round(after.y, 4)
        and round(before.altitude, 4) == round(after.altitude, 4)
        and before.payload == after.payload
    )


def _response_has_ordered_steps(response: str, expected_step_floor: int) -> bool:
    cursor = -1
    for index in range(1, expected_step_floor + 1):
        position = response.find(f"{index}. adım")
        if position <= cursor:
            return False
        cursor = position
    return True


def _write_prompt_results(output_path: Path, results: list[dict[str, Any]]) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        output_path.unlink()
    with output_path.open("w", encoding="utf-8") as handle:
        for item in results:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")


def _write_prompt_summary(summary_path: Path, results: list[dict[str, Any]], output_path: Path, parser_mode: str) -> None:
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    total = len(results)
    passed = sum(1 for item in results if item["status"] == "geçti")
    partial = sum(1 for item in results if item["status"] == "kısmi")
    failed = sum(1 for item in results if item["status"] == "başarısız")
    payload = {
        "suite": "prompt_suite",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "parser_mode": parser_mode,
        "total": total,
        "passed": passed,
        "partial": partial,
        "failed": failed,
        "success_rate": round(passed / total, 4) if total else 0.0,
        "artifacts": {"results": str(output_path)},
        "items": [
            {
                "prompt_id": item["prompt_id"],
                "title": item["title"],
                "status": item["status"],
                "step_count": item["execution"]["step_count"],
                "affected_member_ids": item["execution"]["affected_member_ids"],
                "failed_checks": [
                    check["name"]
                    for check in item["checks"]
                    if not check["passed"]
                ],
            }
            for item in results
        ],
    }
    summary_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
