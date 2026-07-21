import json
import re
from pathlib import Path

from typer.testing import CliRunner

from iha_pilot_asistani.cli import app
from iha_pilot_asistani.config import load_config
from iha_pilot_asistani.prompt_suite import run_prompt_suite
from iha_pilot_asistani.scenarios import run_scenarios


def test_cli_ask_and_confirm_flow(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("IHA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("IHA_CERTIFICATE_DIR", str(tmp_path / "certificates"))
    runner = CliRunner()

    asked = runner.invoke(app, ["ask", "10 metreye kalk", "--parser", "rule"])

    assert asked.exit_code == 0
    assert "status=accepted" in asked.output
    assert "Kalkış tamamlandı" in asked.output
    assert "certificate=" in asked.output
    assert "confirmation_id=" not in asked.output

    reset = runner.invoke(app, ["reset"])
    assert reset.exit_code == 0

    preview = runner.invoke(app, ["preview", "10 metreye kalk", "--parser", "rule"])

    assert preview.exit_code == 0
    assert "status=accepted" in preview.output
    assert "energy=sufficient" in preview.output

    cert_match = re.search(r"certificate=(.+\.json)", asked.output)
    assert cert_match is not None

    replay = runner.invoke(app, ["replay", cert_match.group(1)])

    assert replay.exit_code == 0
    assert '"match": true' in replay.output

    diff = runner.invoke(app, ["contract-diff", "--from", "strict_demo", "--to", "relaxed_demo"])

    assert diff.exit_code == 0
    assert "limits.max_altitude_m" in diff.output


def test_run_scenarios_writes_coverage_and_metamorphic_summary(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("IHA_CERTIFICATE_DIR", str(tmp_path / "certificates"))
    output = tmp_path / "evaluation_results.jsonl"
    summary = tmp_path / "evaluation_summary.json"
    bundle = tmp_path / "experiment_bundle.json"

    results = run_scenarios(load_config(tmp_path / "data"), output, summary, bundle)

    assert len(results) > 50
    assert all(item.passed for item in results)
    payload = json.loads(summary.read_text(encoding="utf-8"))
    assert payload["metamorphic_variants"]["total"] >= 1
    assert payload["metamorphic_variants"]["success_rate"] == 1.0
    assert "altitude.max_altitude_m" in payload["coverage_matrix"]
    assert "no_fly_zone.target_inside" in payload["coverage_matrix"]
    bundle_payload = json.loads(bundle.read_text(encoding="utf-8"))
    assert bundle_payload["scenario_count"] == len(results)
    assert bundle_payload["result_hash"].startswith("sha256:")
    assert bundle_payload["summary_hash"].startswith("sha256:")


def test_run_stress_scenarios_cli_writes_330_results(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("IHA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("IHA_CERTIFICATE_DIR", str(tmp_path / "certificates"))
    runner = CliRunner()
    output = tmp_path / "stress_results.jsonl"
    summary = tmp_path / "stress_summary.json"
    bundle = tmp_path / "stress_bundle.json"

    result = runner.invoke(
        app,
        [
            "run-stress-scenarios",
            "--output",
            str(output),
            "--summary",
            str(summary),
            "--bundle",
            str(bundle),
        ],
    )

    assert result.exit_code == 0
    assert "330/330" in result.output
    payload = json.loads(summary.read_text(encoding="utf-8"))
    assert payload["total"] == 330
    assert payload["success_rate"] == 1.0


def test_run_audit_edge_scenarios_cli_writes_150_results(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("IHA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("IHA_CERTIFICATE_DIR", str(tmp_path / "certificates"))
    runner = CliRunner()
    output = tmp_path / "audit_edge_results.jsonl"
    summary = tmp_path / "audit_edge_summary.json"
    bundle = tmp_path / "audit_edge_bundle.json"

    result = runner.invoke(
        app,
        [
            "run-audit-edge-scenarios",
            "--output",
            str(output),
            "--summary",
            str(summary),
            "--bundle",
            str(bundle),
        ],
    )

    assert result.exit_code == 0
    assert "150/150" in result.output
    payload = json.loads(summary.read_text(encoding="utf-8"))
    assert payload["total"] == 150
    assert payload["success_rate"] == 1.0


def test_run_prompt_suite_writes_10_prompt_results(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("IHA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("IHA_CERTIFICATE_DIR", str(tmp_path / "certificates"))
    output = tmp_path / "prompt_suite_results.jsonl"
    summary = tmp_path / "prompt_suite_summary.json"

    results = run_prompt_suite(load_config(tmp_path / "data"), output, summary)

    assert len(results) == 10
    assert all(item["status"] == "geçti" for item in results)
    assert all(item["preview"]["state_unchanged"] for item in results)
    assert all(item["visualization"]["route_or_position_update_visible"] for item in results)
    prompt_02 = next(item for item in results if item["prompt_id"] == "prompt-02")
    assert prompt_02["final_positions"]["IHA-02"]["photo_count"] == 1
    assert set(prompt_02["execution"]["affected_member_ids"]) == {"IHA-01", "IHA-02", "IHA-03", "IHA-04", "IHA-05"}
    payload = json.loads(summary.read_text(encoding="utf-8"))
    assert payload["total"] == 10
    assert payload["passed"] == 10
    assert payload["failed"] == 0


def test_run_prompt_suite_cli(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("IHA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("IHA_CERTIFICATE_DIR", str(tmp_path / "certificates"))
    runner = CliRunner()
    output = tmp_path / "prompt_suite_results.jsonl"
    summary = tmp_path / "prompt_suite_summary.json"

    result = runner.invoke(
        app,
        [
            "run-prompt-suite",
            "--output",
            str(output),
            "--summary",
            str(summary),
            "--parser",
            "rule",
        ],
    )

    assert result.exit_code == 0
    assert "10/10 prompt geçti" in result.output
    assert output.exists()
    assert summary.exists()
