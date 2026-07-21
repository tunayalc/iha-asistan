from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


load_dotenv()


@dataclass(frozen=True)
class AppConfig:
    data_dir: Path
    openai_model: str
    max_altitude_m: float
    max_distance_m: float
    low_battery_percent: float
    critical_battery_percent: float
    default_parser: str = "qwen"
    qwen_model: str = "qwen3.7-plus"
    qwen_fallback_models: tuple[str, ...] = (
        "qwen3.7-max",
        "qwen3.6-plus",
        "qwen3.6-flash",
        "qwen3.5-plus",
        "qwen3.5-flash",
        "qwen-plus",
        "qwen-flash",
    )
    qwen_base_url: str = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    qwen_timeout_seconds: float = 20.0
    qwen_max_retries: int = 1
    certificate_dir: Path = Path("logs/certificates")
    safety_profile: str = "strict_demo"
    safety_contract_path: Path | None = None
    swarm_size: int = 10
    swarm_seed: int = 20260626
    swarm_profile: str = "research_demo"
    world_mode: str = "synthetic"
    world_profile: str = "compact_district"
    e2e_mode: bool = False

    @property
    def state_file(self) -> Path:
        return self.data_dir / "state.json"

    @property
    def command_log_file(self) -> Path:
        return self.data_dir / "command_log.jsonl"

    @property
    def pending_confirmation_file(self) -> Path:
        return self.data_dir / "pending_confirmations.json"

    @property
    def swarm_state_file(self) -> Path:
        return self.data_dir / "swarm_state.json"

    @property
    def task_group_file(self) -> Path:
        return self.data_dir / "task_groups.json"

    @property
    def qwen_models(self) -> tuple[str, ...]:
        """Primary model followed by unique, configured fallback candidates."""
        candidates = (self.qwen_model, *self.qwen_fallback_models)
        return tuple(dict.fromkeys(model.strip() for model in candidates if model.strip()))


def load_config(data_dir: str | Path | None = None) -> AppConfig:
    selected_data_dir = Path(data_dir or os.getenv("IHA_DATA_DIR", "data"))
    qwen_fallback_models = tuple(
        model.strip()
        for model in os.getenv(
            "IHA_QWEN_FALLBACK_MODELS",
            "qwen3.7-max,qwen3.6-plus,qwen3.6-flash,qwen3.5-plus,qwen3.5-flash,qwen-plus,qwen-flash",
        ).split(",")
        if model.strip()
    )
    return AppConfig(
        data_dir=selected_data_dir,
        openai_model=os.getenv("OPENAI_MODEL", "gpt-5.4-mini"),
        default_parser=os.getenv("IHA_PARSER_MODE", "qwen").strip().lower() or "qwen",
        qwen_model=os.getenv("IHA_QWEN_MODEL", "qwen3.7-plus").strip() or "qwen3.7-plus",
        qwen_fallback_models=qwen_fallback_models,
        qwen_base_url=os.getenv(
            "IHA_QWEN_BASE_URL",
            "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        ).rstrip("/"),
        qwen_timeout_seconds=float(os.getenv("IHA_QWEN_TIMEOUT_SECONDS", "20")),
        qwen_max_retries=int(os.getenv("IHA_QWEN_MAX_RETRIES", "1")),
        max_altitude_m=float(os.getenv("IHA_MAX_ALTITUDE_M", "120")),
        max_distance_m=float(os.getenv("IHA_MAX_DISTANCE_M", "500")),
        low_battery_percent=float(os.getenv("IHA_LOW_BATTERY_PERCENT", "20")),
        critical_battery_percent=float(os.getenv("IHA_CRITICAL_BATTERY_PERCENT", "10")),
        certificate_dir=Path(os.getenv("IHA_CERTIFICATE_DIR", "logs/certificates")),
        safety_profile=os.getenv("IHA_SAFETY_PROFILE", "strict_demo"),
        safety_contract_path=Path(os.environ["IHA_SAFETY_CONTRACT"])
        if os.getenv("IHA_SAFETY_CONTRACT")
        else None,
        swarm_size=int(os.getenv("IHA_SWARM_SIZE", "10")),
        swarm_seed=int(os.getenv("IHA_SWARM_SEED", "20260626")),
        swarm_profile=os.getenv("IHA_SWARM_PROFILE", "research_demo"),
        world_mode=os.getenv("IHA_WORLD_MODE", "synthetic"),
        world_profile=os.getenv("IHA_WORLD_PROFILE", "compact_district"),
        e2e_mode=os.getenv("IHA_E2E_MODE", "0").strip().lower() in {"1", "true", "yes"},
    )
