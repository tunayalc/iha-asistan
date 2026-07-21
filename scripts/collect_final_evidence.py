#!/usr/bin/env python3
"""Collect final Excel/UI proof artifacts without modifying source workbooks."""

from __future__ import annotations

import json
import os
import re
import shutil
from collections import Counter
from pathlib import Path
from typing import Any

from openpyxl import load_workbook


ROOT = Path(__file__).resolve().parents[1]
LOGS = ROOT / "logs"
EVIDENCE = ROOT / "evidence"
WORKBOOK = Path(
    os.getenv("IHA_PROMPT_WORKBOOK", "IHA_Pilot_Asistani_Test_Prompt_Havuzu_600.xlsx")
).expanduser()
DELIVERY_WORKBOOK_REFERENCE = "external/IHA_Pilot_Asistani_Test_Prompt_Havuzu_600.xlsx"


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"Final kanıt için sonuç bulunamadı: {path}")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _merge(parser: str, output_name: str) -> list[dict[str, Any]]:
    """Merge only the six final 100-row browser-run chunks.

    The logs directory intentionally keeps exploratory runs while the project is
    being developed.  Final evidence must never silently absorb one of those
    files, even when its prefix happens to match the parser name.
    """
    pattern = re.compile(rf"^600_ui_{re.escape(parser)}_\d{{3}}_\d{{3}}\.jsonl$")
    paths = sorted(path for path in LOGS.iterdir() if pattern.match(path.name))
    if not paths:
        raise FileNotFoundError(f"Final kanıt için {parser} UI parçaları bulunamadı.")
    rows: list[dict[str, Any]] = []
    for path in paths:
        rows.extend(_read_jsonl(path))
    ids = [str(row.get("id", "")) for row in rows]
    if len(ids) != 600 or len(set(ids)) != 600:
        raise RuntimeError(f"{output_name} 600 benzersiz satır içermiyor: {len(ids)} satır, {len(set(ids))} ID")
    target = EVIDENCE / output_name
    target.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    return rows


def _summary(rows: list[dict[str, Any]], *, kind: str) -> dict[str, Any]:
    failed = [row for row in rows if not row.get("passed")]
    categories = Counter(row.get("kategori", "Bilinmeyen") for row in rows)
    category_passed = Counter(row.get("kategori", "Bilinmeyen") for row in rows if row.get("passed"))
    return {
        "kind": kind,
        "total": len(rows),
        "passed": len(rows) - len(failed),
        "failed": len(failed),
        "success_rate": (len(rows) - len(failed)) / len(rows) if rows else 0,
        "by_category": {
            category: {"total": count, "passed": category_passed[category]}
            for category, count in sorted(categories.items())
        },
        "first_failures": failed[:20],
    }


def _require_complete(label: str, rows: list[dict[str, Any]]) -> None:
    failures = [row.get("id", "?") for row in rows if not row.get("passed")]
    if len(rows) != 600 or failures:
        raise RuntimeError(
            f"{label} final kanıtı tamam değil: {len(rows)}/600 satır, "
            f"{len(failures)} başarısız."
        )


def _sanitize_delivery_value(value: Any) -> Any:
    """Remove workstation-specific paths from JSON evidence copied into the ZIP."""
    if isinstance(value, str):
        return value.replace(str(WORKBOOK), DELIVERY_WORKBOOK_REFERENCE)
    if isinstance(value, list):
        return [_sanitize_delivery_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _sanitize_delivery_value(item) for key, item in value.items()}
    return value


def _copy(source_name: str, target_name: str) -> None:
    source = LOGS / source_name
    if not source.is_file():
        raise FileNotFoundError(f"Final kanıt için dosya bulunamadı: {source}")
    target = EVIDENCE / target_name
    if source.suffix == ".json":
        payload = json.loads(source.read_text(encoding="utf-8"))
        target.write_text(
            json.dumps(_sanitize_delivery_value(payload), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return
    if source.suffix == ".jsonl":
        rows = _read_jsonl(source)
        target.write_text(
            "".join(json.dumps(_sanitize_delivery_value(row), ensure_ascii=False) + "\n" for row in rows),
            encoding="utf-8",
        )
        return
    shutil.copy2(source, target)


def _copy_ui_samples(rows: list[dict[str, Any]], *, label: str, limit: int = 13) -> None:
    """Keep one successful browser screenshot per category as delivery proof."""
    destination = EVIDENCE / "ui_samples"
    destination.mkdir(exist_ok=True)
    seen_categories: set[str] = set()
    copied = 0
    for row in rows:
        category = str(row.get("kategori") or "Bilinmeyen")
        artifact = row.get("screenshot")
        if not row.get("passed") or not artifact or category in seen_categories:
            continue
        source = ROOT / str(artifact)
        if not source.is_file():
            continue
        safe_category = re.sub(r"[^a-z0-9]+", "-", category.casefold()).strip("-")[:42] or "kategori"
        target = destination / f"{label}-{copied + 1:02d}-{safe_category}{source.suffix.lower()}"
        shutil.copy2(source, target)
        seen_categories.add(category)
        copied += 1
        if copied >= limit:
            break
    if copied < min(limit, len({str(row.get("kategori") or "Bilinmeyen") for row in rows})):
        raise RuntimeError(f"{label} için yeterli UI ekran görüntüsü bulunamadı: {copied} örnek")


def _copy_smoke_samples() -> None:
    report = EVIDENCE / "ui_smoke_report.json"
    if not report.is_file():
        raise FileNotFoundError("Final UI smoke raporu bulunamadı.")
    payload = json.loads(report.read_text(encoding="utf-8"))
    if payload.get("passed") is not True:
        raise RuntimeError("Başarısız UI smoke raporu final kanıt olarak kullanılamaz.")
    destination = EVIDENCE / "ui_samples"
    destination.mkdir(exist_ok=True)
    copied = 0
    for index, artifact in enumerate(payload.get("screenshots") or [], start=1):
        source = ROOT / str(artifact)
        if not source.is_file():
            continue
        shutil.copy2(source, destination / f"smoke-{index:02d}{source.suffix.lower()}")
        copied += 1
    if not copied:
        raise RuntimeError("UI smoke için ekran görüntüsü bulunamadı.")


def _write_verified_workbook(
    rule_rows: list[dict[str, Any]],
    qwen_rows: list[dict[str, Any]],
    ui_rule_rows: list[dict[str, Any]],
    ui_qwen_rows: list[dict[str, Any]],
) -> None:
    if not WORKBOOK.is_file():
        raise FileNotFoundError(f"Kaynak Excel bulunamadı: {WORKBOOK}")
    by_id = {
        "rule": {str(row["id"]): row for row in rule_rows},
        "qwen": {str(row["id"]): row for row in qwen_rows},
        "ui_rule": {str(row["id"]): row for row in ui_rule_rows},
        "ui_qwen": {str(row["id"]): row for row in ui_qwen_rows},
    }
    workbook = load_workbook(WORKBOOK)
    sheet = workbook["600_Test_Satiri"]
    headers = {str(cell.value).strip(): cell.column for cell in sheet[1] if cell.value is not None}
    id_column = headers.get("ID")
    if id_column is None:
        raise RuntimeError("600 Excel sayfasında ID sütunu bulunamadı.")
    columns = [
        ("Rule doğrulama", "rule"),
        ("Qwen Cloud doğrulama", "qwen"),
        ("UI Rule doğrulama", "ui_rule"),
        ("UI Qwen doğrulama", "ui_qwen"),
    ]
    start_column = sheet.max_column + 1
    for offset, (label, _) in enumerate(columns):
        sheet.cell(1, start_column + offset, label)
    for row_index in range(2, sheet.max_row + 1):
        case_id = str(sheet.cell(row_index, id_column).value or "").strip()
        for offset, (_, key) in enumerate(columns):
            result = by_id[key].get(case_id)
            sheet.cell(row_index, start_column + offset, "GEÇTİ" if result and result.get("passed") else "KALDI")
    workbook.save(EVIDENCE / "IHA_Pilot_Asistani_Test_Prompt_Havuzu_600_dogrulanmis.xlsx")


def main() -> None:
    EVIDENCE.mkdir(exist_ok=True)
    _copy("600_rule_final.jsonl", "excel_600_rule_results.jsonl")
    _copy("600_rule_final_summary.json", "excel_600_rule_summary.json")
    _copy("600_qwen_final.jsonl", "excel_600_qwen_results.jsonl")
    _copy("600_qwen_final_summary.json", "excel_600_qwen_summary.json")
    rule_rows = _read_jsonl(EVIDENCE / "excel_600_rule_results.jsonl")
    qwen_rows = _read_jsonl(EVIDENCE / "excel_600_qwen_results.jsonl")
    ui_rule_rows = _merge("rule", "ui_600_rule_results.jsonl")
    ui_qwen_rows = _merge("qwen", "ui_600_qwen_results.jsonl")
    _require_complete("Rule", rule_rows)
    _require_complete("Qwen Cloud", qwen_rows)
    _require_complete("UI Rule", ui_rule_rows)
    _require_complete("UI Qwen Cloud", ui_qwen_rows)
    (EVIDENCE / "ui_600_rule_summary.json").write_text(
        json.dumps(_summary(ui_rule_rows, kind="ui_rule"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (EVIDENCE / "ui_600_qwen_summary.json").write_text(
        json.dumps(_summary(ui_qwen_rows, kind="ui_qwen"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    all_rows = [*rule_rows, *qwen_rows, *ui_rule_rows, *ui_qwen_rows]
    failures = [row for row in all_rows if not row.get("passed")]
    (EVIDENCE / "failure_classification.json").write_text(
        json.dumps({"total_failures": len(failures), "failures": failures[:100]}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    _write_verified_workbook(rule_rows, qwen_rows, ui_rule_rows, ui_qwen_rows)
    _copy_ui_samples(ui_qwen_rows, label="qwen")
    _copy_smoke_samples()
    print("Final 600 Excel/UI evidence collected.")


if __name__ == "__main__":
    main()
