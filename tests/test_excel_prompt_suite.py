import json
from pathlib import Path

import pytest
from openpyxl import Workbook
from typer.testing import CliRunner

from iha_pilot_asistani.cli import app
from iha_pilot_asistani.config import load_config
from iha_pilot_asistani.excel_prompt_suite import (
    ExcelPromptSuiteError,
    REQUIRED_COLUMNS,
    load_excel_prompt_cases,
    run_excel_prompt_suite,
)


def _write_workbook(path: Path, rows: list[list[str]], headers: tuple[str, ...] = REQUIRED_COLUMNS) -> None:
    workbook = Workbook()
    prompt_sheet = workbook.active
    prompt_sheet.title = "Prompt Havuzu"
    prompt_sheet.append(list(headers))
    for row in rows:
        prompt_sheet.append(row)
    workbook.create_sheet("Özet").append(["Toplam", len(rows)])
    workbook.create_sheet("Test Bağlamı").append(["Bağlam", "Alfa aktif grup"])
    workbook.save(path)


def test_excel_loader_reads_small_fixture(tmp_path: Path) -> None:
    workbook = tmp_path / "fixture.xlsx"
    _write_workbook(
        workbook,
        [
            [
                "P001",
                "Tekil İHA",
                "İHA-02 10 metreye kalk, sadece önizleme yap hareket ettirme.",
                "PREVIEW_MOVE_TO_TARGET",
                "single_uav_selected",
                "accepted",
                "İHA-02",
                "İHA-01, İHA-03",
                "Preview state değiştirmemeli.",
                "parser+safety+state",
            ],
            [
                "P002",
                "Tekil İHA",
                "İHA-05 markete gitsin.",
                "MOVE_TO_TARGET",
                "explicit_unselected_uav",
                "rejected",
                "İHA-05",
                "Alfa grubu geneli",
                "Seçili olmayan açık İHA reddedilmeli.",
                "parser+safety+state",
            ],
        ],
    )

    cases = load_excel_prompt_cases(workbook, expected_total=2, expected_categories=1)

    assert [case.prompt_id for case in cases] == ["P001", "P002"]
    assert cases[0].expected_result == "accepted"


def test_excel_loader_reports_missing_columns(tmp_path: Path) -> None:
    workbook = tmp_path / "broken.xlsx"
    _write_workbook(workbook, [], headers=tuple(column for column in REQUIRED_COLUMNS if column != "Prompt"))

    with pytest.raises(ExcelPromptSuiteError, match="eksik sütun"):
        load_excel_prompt_cases(workbook, expected_total=0, expected_categories=0)


def test_run_excel_prompt_suite_small_fixture(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("IHA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("IHA_CERTIFICATE_DIR", str(tmp_path / "certificates"))
    workbook = tmp_path / "fixture.xlsx"
    output = tmp_path / "excel_results.jsonl"
    summary = tmp_path / "excel_summary.json"
    _write_workbook(
        workbook,
        [
            [
                "P001",
                "Tekil İHA",
                "İHA-02 10 metreye kalk, sadece önizleme yap hareket ettirme.",
                "PREVIEW_MOVE_TO_TARGET",
                "single_uav_selected",
                "accepted",
                "İHA-02",
                "İHA-01, İHA-03",
                "Preview state değiştirmemeli.",
                "parser+safety+state",
            ],
            [
                "P002",
                "Tekil İHA",
                "İHA-05 markete gitsin.",
                "MOVE_TO_TARGET",
                "explicit_unselected_uav",
                "rejected",
                "İHA-05",
                "Alfa grubu geneli",
                "Seçili olmayan açık İHA reddedilmeli.",
                "parser+safety+state",
            ],
        ],
    )

    results = run_excel_prompt_suite(
        load_config(tmp_path / "data"),
        workbook,
        output,
        summary,
        parser_mode="rule",
        expected_total=2,
        expected_categories=1,
    )

    assert len(results) == 2
    assert all(item["preview_state_unchanged"] for item in results)
    assert output.exists()
    payload = json.loads(summary.read_text(encoding="utf-8"))
    assert payload["total"] == 2


def test_run_excel_prompt_suite_cli_wiring(tmp_path: Path, monkeypatch) -> None:
    runner = CliRunner()
    output = tmp_path / "excel_results.jsonl"
    summary = tmp_path / "excel_summary.json"

    def fake_run(config, input_path, output_path, summary_path, parser_mode="rule"):
        output_path.write_text("{}\n", encoding="utf-8")
        summary_path.write_text('{"total": 1, "passed": 1}', encoding="utf-8")
        return [{"passed": True}]

    monkeypatch.setattr("iha_pilot_asistani.cli.run_excel_prompt_suite", fake_run)

    result = runner.invoke(
        app,
        [
            "run-excel-prompt-suite",
            "--input",
            str(tmp_path / "fake.xlsx"),
            "--output",
            str(output),
            "--summary",
            str(summary),
            "--parser",
            "rule",
        ],
    )

    assert result.exit_code == 0
    assert "1/1 Excel promptu geçti" in result.output
    assert output.exists()
    assert summary.exists()
