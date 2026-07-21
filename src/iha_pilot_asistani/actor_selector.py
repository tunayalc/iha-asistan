from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Callable

from .models import PayloadCapability, SwarmMember, SwarmState


@dataclass(frozen=True)
class ActorDescriptor:
    key: str
    label: str
    score_label: str
    requires_target: bool = False
    capability: PayloadCapability | None = None


@dataclass(frozen=True)
class ActorSelection:
    member: SwarmMember
    descriptor: ActorDescriptor
    candidate_ids: list[str]
    score: float
    detail: str

    def evidence(self, *, pool_source: str) -> dict:
        return {
            "selector": "actor_descriptor",
            "descriptor": self.descriptor.key,
            "descriptor_label": self.descriptor.label,
            "score_label": self.descriptor.score_label,
            "score": round(self.score, 3),
            "selected_member_id": self.member.id,
            "candidate_ids": self.candidate_ids,
            "pool_source": pool_source,
            "detail": self.detail,
        }


def select_actor_by_descriptor(
    raw_command: str,
    state: SwarmState,
    *,
    candidate_ids: list[str] | None = None,
    target_x: float | None = None,
    target_y: float | None = None,
    payload_capability: PayloadCapability | None = None,
) -> ActorSelection | None:
    text = _plain_text(raw_command)
    if _explicit_member_ids_from_text(text):
        return None
    descriptor = descriptor_from_text(text, payload_capability=payload_capability)
    if descriptor is None:
        return None
    candidates, _ = candidate_pool(raw_command, state, candidate_ids)
    if descriptor.requires_target and (target_x is None or target_y is None):
        return None
    if descriptor.capability is not None:
        capable = [member for member in candidates if descriptor.capability in member.payload.capabilities]
        if not capable:
            return None
        candidates = capable
    if not candidates:
        return None
    scored = [
        (_score_member(member, descriptor, target_x=target_x, target_y=target_y), member)
        for member in candidates
    ]
    score_tuple, member = max(scored, key=lambda item: item[0])
    score = float(score_tuple[0])
    detail = _selection_detail(member, descriptor, score, target_x=target_x, target_y=target_y)
    return ActorSelection(
        member=member,
        descriptor=descriptor,
        candidate_ids=[item.id for item in candidates],
        score=score,
        detail=detail,
    )


def candidate_pool(
    raw_command: str,
    state: SwarmState,
    candidate_ids: list[str] | None,
) -> tuple[list[SwarmMember], str]:
    valid = {member.id: member for member in state.members}
    text = _plain_text(raw_command)
    use_all = _all_swarm_pool_requested(text)
    if candidate_ids and not use_all:
        selected = [valid[member_id] for member_id in candidate_ids if member_id in valid]
        if selected:
            return selected, "selected_members"
    return list(state.members), "swarm"


def descriptor_from_text(
    raw_text: str,
    *,
    payload_capability: PayloadCapability | None = None,
) -> ActorDescriptor | None:
    text = _plain_text(raw_text)
    payload_descriptor = _payload_descriptor_from_text(text)
    if payload_descriptor is not None:
        return payload_descriptor
    if payload_capability is not None and _payload_actor_phrase_present(text):
        return _payload_capability_descriptor(payload_capability)
    for descriptor, patterns in _DESCRIPTOR_PATTERNS:
        if any(re.search(pattern, text) for pattern in patterns):
            return descriptor
    return None


def ambiguous_descriptor_reason(raw_command: str) -> str | None:
    text = _plain_text(raw_command)
    if descriptor_from_text(text) is not None:
        return None
    if re.search(r"\b(?:en\s+iyi|en\s+uygun|ideal|optimum)\s+(?:iha|drone)\b", text):
        return (
            "Hangi parametreye göre İHA seçileceği belirsiz. "
            "Örnek: `ağı en iyi olan`, `riski en düşük olan`, `kameralı olan`."
        )
    return None


def _score_member(
    member: SwarmMember,
    descriptor: ActorDescriptor,
    *,
    target_x: float | None,
    target_y: float | None,
) -> tuple[float, float, float, float, str]:
    scorers: dict[str, Callable[[SwarmMember], float]] = {
        "energy": lambda item: item.battery / 100,
        "communication": lambda item: item.communication_quality,
        "sensor": lambda item: item.sensor_range_m / 80,
        "speed": lambda item: item.max_speed_mps / 14,
        "trust": lambda item: item.trust_score,
        "risk": lambda item: 1 - item.risk_score,
        "load": lambda item: 1 - item.task_load,
        "closest": lambda item: _target_closeness(item, target_x, target_y),
        "payload_camera": lambda item: _payload_score(item, PayloadCapability.CAMERA),
        "payload_thermal": lambda item: _payload_score(item, PayloadCapability.THERMAL),
        "payload_mapping": lambda item: _payload_score(item, PayloadCapability.MAPPING),
        "payload_relay": lambda item: _payload_score(item, PayloadCapability.RELAY),
        "payload_cargo": lambda item: _payload_score(item, PayloadCapability.CARGO),
        "payload_gimbal": lambda item: _payload_score(item, PayloadCapability.GIMBAL),
        "payload_agriculture": lambda item: _payload_score(item, PayloadCapability.AGRICULTURE),
        "payload_inspection": lambda item: _payload_score(item, PayloadCapability.INSPECTION),
    }
    primary = scorers.get(descriptor.key, scorers["trust"])(member)
    return (
        primary,
        member.trust_score,
        member.battery / 100,
        member.communication_quality,
        member.id,
    )


def _target_closeness(member: SwarmMember, target_x: float | None, target_y: float | None) -> float:
    if target_x is None or target_y is None:
        return 0.0
    distance = math.hypot(member.x - target_x, member.y - target_y)
    return max(0.0, 1 - distance / 260)


def _payload_score(member: SwarmMember, capability: PayloadCapability) -> float:
    if capability not in member.payload.capabilities:
        return -1.0
    if capability == PayloadCapability.RELAY:
        return member.communication_quality
    if capability == PayloadCapability.CARGO:
        return (member.battery / 100) * 0.52 + (member.max_speed_mps / 14) * 0.28 + (1 - member.task_load) * 0.2
    if capability in {PayloadCapability.CAMERA, PayloadCapability.GIMBAL, PayloadCapability.THERMAL, PayloadCapability.MAPPING, PayloadCapability.AGRICULTURE, PayloadCapability.INSPECTION}:
        return (member.sensor_range_m / 80) * 0.45 + member.trust_score * 0.35 + (1 - member.task_load) * 0.2
    return member.trust_score


def _selection_detail(
    member: SwarmMember,
    descriptor: ActorDescriptor,
    score: float,
    *,
    target_x: float | None,
    target_y: float | None,
) -> str:
    if descriptor.key == "closest" and target_x is not None and target_y is not None:
        distance = math.hypot(member.x - target_x, member.y - target_y)
        return f"{member.id} seçildi: hedefe uzaklık {distance:.1f} m."
    values = {
        "energy": f"batarya %{member.battery:.1f}",
        "communication": f"ağ kalitesi {member.communication_quality:.2f}",
        "sensor": f"sensör menzili {member.sensor_range_m:.1f} m",
        "speed": f"azami hız {member.max_speed_mps:.1f} m/sn",
        "trust": f"güven skoru {member.trust_score:.2f}",
        "risk": f"risk skoru {member.risk_score:.2f}",
        "load": f"görev yükü {member.task_load:.2f}",
    }
    value = values.get(descriptor.key, descriptor.score_label)
    return f"{member.id} seçildi: {value}; skor {score:.2f}."


def _payload_descriptor_from_text(text: str) -> ActorDescriptor | None:
    payload_patterns: list[tuple[PayloadCapability, list[str]]] = [
        (PayloadCapability.CAMERA, [r"\bkamerali\s+(?:iha|drone)\b", r"\bkamera\s+(?:iha|drone)\b", r"\bfotograf\s+(?:iha|drone)\b"]),
        (PayloadCapability.THERMAL, [r"\btermal(?:li)?\s+(?:iha|drone)\b", r"\bisi\s+(?:kamerali|sensorlu)\s+(?:iha|drone)\b"]),
        (PayloadCapability.MAPPING, [r"\bharitalama\s+(?:iha|drone)\b", r"\bortofoto\s+(?:iha|drone)\b"]),
        (PayloadCapability.RELAY, [r"\b(?:role|relay)\s+(?:iha|drone)\b", r"\biletisim\s+koprusu\s+(?:iha|drone)\b"]),
        (PayloadCapability.CARGO, [r"\bkargo\s+(?:iha|drone)\b", r"\btasima\s+(?:iha|drone)\b"]),
        (PayloadCapability.GIMBAL, [r"\bgimbal(?:li)?\s+(?:iha|drone)\b"]),
        (PayloadCapability.AGRICULTURE, [r"\b(?:tarim|ndvi|multispektral|multispectral)\s+(?:iha|drone)\b"]),
        (PayloadCapability.INSPECTION, [r"\b(?:inspeksiyon|kontrol|denetim)\s+(?:iha|drone)\b"]),
    ]
    for capability, patterns in payload_patterns:
        if any(re.search(pattern, text) for pattern in patterns):
            return _payload_capability_descriptor(capability)
    return None


def _payload_capability_descriptor(capability: PayloadCapability) -> ActorDescriptor:
    labels = {
        PayloadCapability.CAMERA: ("payload_camera", "kameralı İHA", "kamera kabiliyeti"),
        PayloadCapability.THERMAL: ("payload_thermal", "termal kabiliyetli İHA", "termal kabiliyeti"),
        PayloadCapability.MAPPING: ("payload_mapping", "haritalama kabiliyetli İHA", "haritalama kabiliyeti"),
        PayloadCapability.RELAY: ("payload_relay", "röle kabiliyetli İHA", "röle/ağ kabiliyeti"),
        PayloadCapability.CARGO: ("payload_cargo", "kargo kabiliyetli İHA", "kargo kabiliyeti"),
        PayloadCapability.GIMBAL: ("payload_gimbal", "gimbal kabiliyetli İHA", "gimbal kabiliyeti"),
        PayloadCapability.AGRICULTURE: ("payload_agriculture", "tarım sensörlü İHA", "tarım/NDVI kabiliyeti"),
        PayloadCapability.INSPECTION: ("payload_inspection", "inspeksiyon kabiliyetli İHA", "inspeksiyon kabiliyeti"),
    }
    key, label, score_label = labels[capability]
    return ActorDescriptor(key=key, label=label, score_label=score_label, capability=capability)


def _payload_actor_phrase_present(text: str) -> bool:
    return bool(re.search(r"\b(?:iha|drone)\b", text)) and any(
        word in text
        for word in ["kamerali", "termal", "haritalama", "role", "relay", "kargo", "gimbal", "tarim", "ndvi", "inspeksiyon"]
    )


def _explicit_member_ids_from_text(text: str) -> list[str]:
    return [f"IHA-{int(match):02d}" for match in re.findall(r"\b(?:iha|drone)[-\s]?(\d{1,2})\b", text)]


def _all_swarm_pool_requested(text: str) -> bool:
    return any(
        marker in text
        for marker in [
            "tum suru icinden",
            "butun suru icinden",
            "tum filo icinden",
            "butun filo icinden",
            "tum ihalar arasindan",
            "butun ihalar arasindan",
        ]
    )


def _plain_text(value: str) -> str:
    text = unicodedata.normalize("NFKD", value.lower())
    text = "".join(char for char in text if not unicodedata.combining(char))
    return text.replace("ı", "i").replace("ğ", "g").replace("ş", "s").replace("ç", "c").replace("ö", "o").replace("ü", "u")


ENERGY = ActorDescriptor("energy", "enerji/menzil", "batarya/menzil")
COMMUNICATION = ActorDescriptor("communication", "iletişim/ağ", "ağ kalitesi")
SENSOR = ActorDescriptor("sensor", "sensör/keşif", "sensör menzili")
SPEED = ActorDescriptor("speed", "hız", "azami hız")
TRUST = ActorDescriptor("trust", "güvenilirlik", "güven skoru")
RISK = ActorDescriptor("risk", "düşük risk", "risk skoru")
LOAD = ActorDescriptor("load", "müsaitlik/görev yükü", "görev yükü")
CLOSEST = ActorDescriptor("closest", "hedefe yakınlık", "hedefe uzaklık", requires_target=True)


_DESCRIPTOR_PATTERNS: list[tuple[ActorDescriptor, list[str]]] = [
    (
        ENERGY,
        [
            r"\b(?:sarj\w*|batarya\w*|pil\w*|enerji\w*|aku\w*|guc\w*|menzil\w*)\s+(?:en\s+)?(?:fazla|cok|yuksek|iyi|dolu|saglam|uzun|dayanikli|kalan)\b",
            r"\b(?:sarj|batarya|pil|enerji|aku|guc)\w*\s+(?:seviyesi|orani|duzeyi|kapasitesi|dolulugu)\s+(?:en\s+)?(?:fazla|cok|yuksek|iyi|dolu|saglam|uzun|dayanikli|kalan)\b",
            r"\b(?:en\s+)?(?:uzun|fazla|cok|yuksek|iyi|dolu|saglam|dayanikli)\s+(?:sarj\w*|batarya\w*|pil\w*|enerji\w*|aku\w*|guc\w*|menzil\w*)\b",
            r"\b(?:en\s+)?uzun\s+(?:sure\s+)?(?:ucabilecek|ucabilen|ucan|dayanacak)\b",
            r"\bhavada\s+(?:en\s+)?uzun\s+(?:kalabilecek|kalabilen|kalan)\b",
            r"\b(?:en\s+)?(?:az|min(?:imum)?)\s+(?:sarj|batarya|pil|enerji|guc)\w*\s+harca\w*",
            r"\b(?:gucu|akusu|sarji|bataryasi|pili|enerjisi)\s+(?:yerinde|diri|saglam|iyi\s+durumda|iyi|yuksek|dolu|fazla)\b",
        ],
    ),
    (
        COMMUNICATION,
        [
            r"\b(?:ag|mesh|sinyal|baglanti|haberlesme|iletisim)\w*\s+(?:en\s+)?(?:iyi|yuksek|guclu|saglam|stabil|kuvvetli)\b",
            r"\b(?:en\s+)?(?:iyi|yuksek|guclu|saglam|stabil|kuvvetli)\s+(?:ag|mesh|sinyal|baglanti|haberlesme|iletisim)\w*\b",
            r"\b(?:kopmayan|stabil)\s+(?:baglantili|ag)\s+(?:iha|drone)\b",
        ],
    ),
    (
        SENSOR,
        [
            r"\b(?:sensor|gorus|kesif)\w*\s+(?:en\s+)?(?:genis|iyi|guclu|yuksek|uzak)\b",
            r"\b(?:en\s+)?(?:genis|iyi|guclu|yuksek|uzak)\s+(?:sensor|gorus|kesif)\w*\b",
            r"\b(?:en\s+)?iyi\s+kesif\s+(?:iha|drone)\b",
        ],
    ),
    (
        SPEED,
        [
            r"\b(?:en\s+)?(?:hizli|cabuk|seri)\s+(?:iha|drone)\b",
            r"\b(?:hizi|surati|tepki(?:si)?|mudahalesi)\s+(?:en\s+)?(?:yuksek|iyi|hizli|cabuk)\b",
            r"\bhizli\s+mudahale\s+(?:edebilen|eden)\b",
        ],
    ),
    (
        TRUST,
        [
            r"\b(?:en\s+)?(?:guvenilir|istikrarli)\s+(?:iha|drone)\b",
            r"\bguven\s+skoru\s+(?:en\s+)?(?:yuksek|iyi)\b",
            r"\b(?:saglikli|stabil)\s+(?:iha|drone)\b",
        ],
    ),
    (
        RISK,
        [
            r"\b(?:risk\w*)\s+(?:en\s+)?(?:dusuk|az)\b",
            r"\b(?:en\s+)?(?:dusuk|az)\s+risk\w*\b",
            r"\b(?:en\s+)?(?:emniyetli|guvenli)\s+(?:iha|drone)\b",
        ],
    ),
    (
        LOAD,
        [
            r"\b(?:en\s+)?(?:bosta|musait|uygun)\s+(?:olan\s+)?(?:iha|drone)\b",
            r"\bgorev\s+yuku\s+(?:en\s+)?(?:az|dusuk)\b",
            r"\b(?:en\s+)?(?:az|dusuk)\s+(?:mesgul|yuklu)\b",
        ],
    ),
    (
        CLOSEST,
        [
            r"\b(?:hedefe|noktaya|konuma|oraya|buraya|sahaya)\s+(?:en\s+)?yakin\b",
            r"\b(?:en\s+)?yakin\s+(?:iha|drone)\b",
        ],
    ),
]
