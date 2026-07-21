#!/usr/bin/env python3
"""Build the clean, reproducible delivery ZIP from an explicit allowlist."""

from __future__ import annotations

import hashlib
import shutil
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PACKAGE_NAME = "IHA_Pilot_Asistani_Teslim"
DIST_DIR = ROOT / "dist"
STAGING_DIR = DIST_DIR / ".submission_staging" / PACKAGE_NAME
ARCHIVE_PATH = DIST_DIR / f"{PACKAGE_NAME}.zip"

FILES = (
    "README.md",
    ".env",
    ".env.example",
    "pyproject.toml",
    "requirements.lock",
)
DIRECTORIES = ("configs", "src", "tests")
DOCUMENTS = (
    "docs/KURULUM_VE_CALISTIRMA.md",
    "docs/ORNEK_PROMPT_HAVUZU.md",
    "docs/TEST_DOGRULAMA.md",
    "docs/IHA_Pilot_Asistani_Final_Rapor.pdf",
)
EVIDENCE = (
    "evidence/final_validation.json",
    "evidence/pytest_summary.txt",
    "evidence/scenario_summary.json",
    "evidence/excel_600_rule_results.jsonl",
    "evidence/excel_600_rule_summary.json",
    "evidence/excel_600_qwen_results.jsonl",
    "evidence/excel_600_qwen_summary.json",
    "evidence/ui_600_rule_results.jsonl",
    "evidence/ui_600_rule_summary.json",
    "evidence/ui_600_qwen_results.jsonl",
    "evidence/ui_600_qwen_summary.json",
    "evidence/ui_smoke_report.json",
    "evidence/failure_classification.json",
    "evidence/IHA_Pilot_Asistani_Test_Prompt_Havuzu_600_dogrulanmis.xlsx",
)
EVIDENCE_DIRECTORIES = ("evidence/ui_samples",)
FORBIDDEN_PARTS = (".venv", "__pycache__", ".pytest_cache", ".ds_store", "logs", "data", "tmp", "output")


def _copy_file(relative: str) -> None:
    source = ROOT / relative
    if not source.is_file():
        raise FileNotFoundError(f"Teslim için zorunlu dosya bulunamadı: {source}")
    target = STAGING_DIR / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def _copy_directory(relative: str) -> None:
    source = ROOT / relative
    if not source.is_dir():
        raise FileNotFoundError(f"Teslim için zorunlu dizin bulunamadı: {source}")
    target = STAGING_DIR / relative
    shutil.copytree(
        source,
        target,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"),
    )


def _checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _secret_values() -> tuple[str, ...]:
    values: list[str] = []
    for raw_line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip().upper() in {"QWEN_API_KEY", "DASHSCOPE_API_KEY", "OPENAI_API_KEY"}:
            normalized = value.strip().strip('"').strip("'")
            if normalized:
                values.append(normalized)
    return tuple(values)


def _validate_staging() -> list[Path]:
    files = sorted(path for path in STAGING_DIR.rglob("*") if path.is_file())
    secrets = _secret_values()
    for path in files:
        relative = path.relative_to(STAGING_DIR).as_posix()
        lowered_parts = {part.lower() for part in Path(relative).parts}
        if lowered_parts.intersection(FORBIDDEN_PARTS):
            raise RuntimeError(f"Yasak çalışma çıktısı teslim paketine girdi: {relative}")
        if "/Users/" in path.read_text(encoding="utf-8", errors="ignore"):
            raise RuntimeError(f"Kişisel mutlak yol teslim paketine girdi: {relative}")
        if relative != ".env":
            content = path.read_text(encoding="utf-8", errors="ignore")
            if any(secret in content for secret in secrets):
                raise RuntimeError(f"API anahtarı .env dışına sızdı: {relative}")
    return files


def _write_manifest(files: list[Path]) -> None:
    lines = [
        "# Teslim Manifesti",
        "",
        "Bu paket yalnız uygulama kaynakları, güncel kurulum belgeleri, güncel doğrulama kanıtları ve yapılandırmayı içerir.",
        "",
        "| Dosya | SHA-256 |",
        "|---|---|",
    ]
    for path in files:
        relative = path.relative_to(STAGING_DIR).as_posix()
        if relative == "TESLIM_MANIFESTI.md":
            continue
        lines.append(f"| `{relative}` | `{_checksum(path)}` |")
    (STAGING_DIR / "TESLIM_MANIFESTI.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    if STAGING_DIR.parent.exists():
        shutil.rmtree(STAGING_DIR.parent)
    STAGING_DIR.mkdir(parents=True)
    for relative in FILES:
        _copy_file(relative)
    for relative in DIRECTORIES:
        _copy_directory(relative)
    for relative in (*DOCUMENTS, *EVIDENCE):
        _copy_file(relative)
    for relative in EVIDENCE_DIRECTORIES:
        _copy_directory(relative)
    files = _validate_staging()
    _write_manifest(files)
    files = _validate_staging()
    DIST_DIR.mkdir(exist_ok=True)
    if ARCHIVE_PATH.exists():
        ARCHIVE_PATH.unlink()
    with zipfile.ZipFile(ARCHIVE_PATH, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, f"{PACKAGE_NAME}/{path.relative_to(STAGING_DIR).as_posix()}")
    print(ARCHIVE_PATH)


if __name__ == "__main__":
    main()
