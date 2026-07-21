from __future__ import annotations

import json
from pathlib import Path

import typer
import uvicorn

from .agent import ConfirmationError, PilotAssistant
from .config import load_config
from .contract import diff_contract_profiles, load_contract
from .excel_prompt_suite import DEFAULT_INPUT as DEFAULT_EXCEL_PROMPT_INPUT
from .excel_prompt_suite import ExcelPromptSuiteError, run_excel_prompt_suite
from .osm_world import DEFAULT_PROFILE, import_osm_world
from .parser import ParserError, build_parser
from .prompt_suite import run_prompt_suite
from .reliability_lab import run_failure_scenarios, run_fidelity_check, run_reliability_lab
from .replay import replay_certificate
from .scenarios import run_scenarios
from .ui_excel_prompt_suite import UiExcelPromptSuiteError, run_ui_excel_prompt_suite
from .web import create_app


app = typer.Typer(help="İHA Pilot Asistanı CLI")


def _selected_parser(parser: str | None) -> str:
    return parser or load_config().default_parser


def _assistant(parser_mode: str | None) -> PilotAssistant:
    config = load_config()
    return PilotAssistant(config, build_parser(_selected_parser(parser_mode), config))


@app.command()
def ask(
    command: str = typer.Argument(..., help="Doğal dil İHA komutu."),
    parser: str | None = typer.Option(None, "--parser", help="qwen, openai veya rule"),
) -> None:
    """Doğal dil komutunu yorumla, güvenlikten geçir ve uygula."""
    try:
        result = _assistant(parser).process(command)
    except ParserError as exc:
        typer.echo(f"Parser yapılandırması hatalı: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(result.response)
    typer.echo(
        f"log_id={result.log_id} action={result.intent.action.value} "
        f"status={result.status.value} risk={result.risk_level.value}:{result.risk_score:.2f}"
    )
    if result.confirmation_id:
        typer.echo(f"confirmation_id={result.confirmation_id}")
    if result.certificate_path:
        typer.echo(f"certificate={result.certificate_path}")
    if result.safe_alternative:
        typer.echo(f"safe_alternative={result.safe_alternative.message}")


@app.command()
def preview(
    command: str = typer.Argument(..., help="Doğal dil İHA komutunu state değiştirmeden ön izle."),
    parser: str | None = typer.Option(None, "--parser", help="qwen, openai veya rule"),
) -> None:
    """Komutu dry-run olarak doğrula ve projected telemetry üret."""
    try:
        result = _assistant(parser).preview(command)
    except ParserError as exc:
        typer.echo(f"Parser yapılandırması hatalı: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(result.response)
    typer.echo(
        f"action={result.intent.action.value} status={result.status.value} "
        f"risk={result.synthetic_risk.risk_class.value}:{result.synthetic_risk.score:.2f} "
        f"energy={result.energy_estimate.feasibility.value}:{result.energy_estimate.projected_battery:.1f}"
    )
    typer.echo(f"projected_after={result.projected_after.model_dump_json()}")


@app.command()
def confirm(confirmation_id: str = typer.Argument(..., help="Bekleyen görev onay tokenı.")) -> None:
    """Bekleyen kritik görevi yeniden doğrula ve uygula."""
    try:
        result = _assistant("rule").confirm(confirmation_id)
    except ConfirmationError as exc:
        typer.echo(f"Onay uygulanamadı: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(result.response)
    typer.echo(f"log_id={result.log_id} status={result.status.value} risk={result.risk_level.value}:{result.risk_score:.2f}")
    if result.certificate_path:
        typer.echo(f"certificate={result.certificate_path}")


@app.command()
def replay(certificate_id: str = typer.Argument(..., help="Sertifika id veya JSON dosya yolu.")) -> None:
    """Bir görev güvenlik sertifikasını deterministik olarak yeniden oynat."""
    config = load_config()
    payload = _load_certificate(config.certificate_dir, certificate_id)
    result = replay_certificate(payload, active_contract=load_contract(config.safety_contract_path, config.safety_profile))
    typer.echo(result.model_dump_json(indent=2))
    if not result.match:
        raise typer.Exit(code=1)


@app.command("contract-diff")
def contract_diff(
    from_profile: str = typer.Option("strict_demo", "--from", help="Kaynak contract profili."),
    to_profile: str = typer.Option("relaxed_demo", "--to", help="Hedef contract profili."),
) -> None:
    """İki güvenlik sözleşmesi profilinin farkını göster."""
    typer.echo(json.dumps(diff_contract_profiles(from_profile, to_profile), ensure_ascii=False, indent=2))


@app.command()
def status() -> None:
    """Güncel simüle telemetriyi göster."""
    telemetry = _assistant("rule").telemetry()
    typer.echo(telemetry.model_dump_json(indent=2))


@app.command()
def reset() -> None:
    """Simülasyon durumunu sıfırla."""
    telemetry = _assistant("rule").reset()
    typer.echo(f"Simülasyon sıfırlandı: {telemetry.model_dump_json()}")


@app.command("run-scenarios")
def run_scenario_command(
    output: Path = typer.Option(Path("logs/evaluation_results.jsonl"), "--output", help="Eval sonuç JSONL dosyası."),
    summary: Path = typer.Option(Path("logs/evaluation_summary.json"), "--summary", help="Eval özet JSON dosyası."),
    bundle: Path = typer.Option(Path("logs/experiment_bundle.json"), "--bundle", help="Deterministic experiment bundle dosyası."),
) -> None:
    """67 standart deterministik eval senaryosunu kural tabanlı parser ile çalıştır."""
    results = run_scenarios(load_config(), output, summary, bundle)
    passed = sum(1 for item in results if item.passed)
    typer.echo(f"{passed}/{len(results)} senaryo başarılı. Çıktı: {output} Özet: {summary} Bundle: {bundle}")
    if passed != len(results):
        raise typer.Exit(code=1)


@app.command("run-audit-edge-scenarios")
def run_audit_edge_scenario_command(
    output: Path = typer.Option(Path("logs/audit_edge_results.jsonl"), "--output", help="Audit edge eval sonuç JSONL dosyası."),
    summary: Path = typer.Option(Path("logs/audit_edge_summary.json"), "--summary", help="Audit edge eval özet JSON dosyası."),
    bundle: Path = typer.Option(Path("logs/audit_edge_experiment_bundle.json"), "--bundle", help="Audit edge experiment bundle dosyası."),
) -> None:
    """150 senaryoluk aktör, grup, payload ve rota açık uç havuzunu çalıştır."""
    results = run_scenarios(load_config(), output, summary, bundle, parser_mode="rule", suite="audit_edge")
    passed = sum(1 for item in results if item.passed)
    typer.echo(f"{passed}/{len(results)} audit edge senaryosu başarılı. Çıktı: {output} Özet: {summary} Bundle: {bundle}")
    if passed != len(results):
        raise typer.Exit(code=1)


@app.command("run-cloud-llm-scenarios")
def run_cloud_llm_scenario_command(
    output: Path = typer.Option(Path("logs/cloud_llm_evaluation_results.jsonl"), "--output", help="Bulut LLM eval sonuç JSONL dosyası."),
    summary: Path = typer.Option(Path("logs/cloud_llm_evaluation_summary.json"), "--summary", help="Bulut LLM eval özet JSON dosyası."),
    bundle: Path = typer.Option(Path("logs/cloud_llm_experiment_bundle.json"), "--bundle", help="Bulut LLM experiment bundle dosyası."),
) -> None:
    """Standart ve genişletilmiş komut senaryolarını Qwen Cloud parser ile tek tek çalıştır."""
    results = run_scenarios(load_config(), output, summary, bundle, parser_mode="qwen", suite="cloud_llm_full")
    passed = sum(1 for item in results if item.passed)
    typer.echo(f"{passed}/{len(results)} bulut LLM senaryosu başarılı. Çıktı: {output} Özet: {summary} Bundle: {bundle}")
    if passed != len(results):
        raise typer.Exit(code=1)


@app.command("run-actor-selector-scenarios")
def run_actor_selector_scenario_command(
    output: Path = typer.Option(Path("logs/actor_selector_results.jsonl"), "--output", help="Aktör seçici eval sonuç JSONL dosyası."),
    summary: Path = typer.Option(Path("logs/actor_selector_summary.json"), "--summary", help="Aktör seçici eval özet JSON dosyası."),
    bundle: Path = typer.Option(Path("logs/actor_selector_experiment_bundle.json"), "--bundle", help="Aktör seçici experiment bundle dosyası."),
) -> None:
    """80 senaryoluk parametre tabanlı İHA seçim havuzunu çalıştır."""
    results = run_scenarios(load_config(), output, summary, bundle, parser_mode="rule", suite="actor_selector")
    passed = sum(1 for item in results if item.passed)
    typer.echo(f"{passed}/{len(results)} aktör seçici senaryosu başarılı. Çıktı: {output} Özet: {summary} Bundle: {bundle}")
    if passed != len(results):
        raise typer.Exit(code=1)


@app.command("run-stress-scenarios")
def run_stress_scenario_command(
    output: Path = typer.Option(Path("logs/stress_evaluation_results.jsonl"), "--output", help="Stress eval sonuç JSONL dosyası."),
    summary: Path = typer.Option(Path("logs/stress_evaluation_summary.json"), "--summary", help="Stress eval özet JSON dosyası."),
    bundle: Path = typer.Option(Path("logs/stress_experiment_bundle.json"), "--bundle", help="Stress experiment bundle dosyası."),
) -> None:
    """330 senaryoluk kapsamlı stres havuzunu kural parser ile çalıştır."""
    results = run_scenarios(load_config(), output, summary, bundle, parser_mode="rule", suite="stress")
    passed = sum(1 for item in results if item.passed)
    typer.echo(f"{passed}/{len(results)} stres senaryosu başarılı. Çıktı: {output} Özet: {summary} Bundle: {bundle}")
    if passed != len(results):
        raise typer.Exit(code=1)


@app.command("run-cloud-llm-stress-scenarios")
def run_cloud_llm_stress_scenario_command(
    output: Path = typer.Option(Path("logs/cloud_llm_stress_results.jsonl"), "--output", help="Bulut LLM stress eval sonuç JSONL dosyası."),
    summary: Path = typer.Option(Path("logs/cloud_llm_stress_summary.json"), "--summary", help="Bulut LLM stress eval özet JSON dosyası."),
    bundle: Path = typer.Option(Path("logs/cloud_llm_stress_experiment_bundle.json"), "--bundle", help="Bulut LLM stress experiment bundle dosyası."),
) -> None:
    """330 senaryoluk stres havuzunu Qwen Cloud parser ile çalıştır."""
    results = run_scenarios(load_config(), output, summary, bundle, parser_mode="qwen", suite="stress")
    passed = sum(1 for item in results if item.passed)
    typer.echo(f"{passed}/{len(results)} bulut LLM stres senaryosu başarılı. Çıktı: {output} Özet: {summary} Bundle: {bundle}")
    if passed != len(results):
        raise typer.Exit(code=1)


@app.command("run-prompt-suite")
def run_prompt_suite_command(
    output: Path = typer.Option(Path("logs/prompt_suite_results.jsonl"), "--output", help="Çok adımlı prompt suite sonuç JSONL dosyası."),
    summary: Path = typer.Option(Path("logs/prompt_suite_summary.json"), "--summary", help="Çok adımlı prompt suite özet JSON dosyası."),
    parser: str = typer.Option("rule", "--parser", help="rule, qwen veya openai"),
) -> None:
    """Ekteki 10 çok adımlı sürü promptunu gerçek yürütme ve state doğrulamasıyla çalıştır."""
    results = run_prompt_suite(load_config(), output, summary, parser_mode=parser)
    passed = sum(1 for item in results if item["status"] == "geçti")
    partial = sum(1 for item in results if item["status"] == "kısmi")
    failed = sum(1 for item in results if item["status"] == "başarısız")
    typer.echo(f"{passed}/{len(results)} prompt geçti. Kısmi: {partial} Başarısız: {failed}. Çıktı: {output} Özet: {summary}")
    if failed:
        raise typer.Exit(code=1)


@app.command("run-excel-prompt-suite")
def run_excel_prompt_suite_command(
    input_path: Path = typer.Option(DEFAULT_EXCEL_PROMPT_INPUT, "--input", help="Excel prompt havuzu dosyası."),
    output: Path = typer.Option(Path("logs/excel_prompt_suite_results.jsonl"), "--output", help="Excel prompt suite sonuç JSONL dosyası."),
    summary: Path = typer.Option(Path("logs/excel_prompt_suite_summary.json"), "--summary", help="Excel prompt suite özet JSON dosyası."),
    parser: str = typer.Option("rule", "--parser", help="rule, qwen veya openai"),
) -> None:
    """Excel prompt havuzunu izole state ile tek tek çalıştır."""
    try:
        results = run_excel_prompt_suite(load_config(), input_path, output, summary, parser_mode=parser)
    except ExcelPromptSuiteError as exc:
        typer.echo(f"Excel prompt suite çalıştırılamadı: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    passed = sum(1 for item in results if item["passed"])
    typer.echo(f"{passed}/{len(results)} Excel promptu geçti. Çıktı: {output} Özet: {summary}")
    if passed != len(results):
        raise typer.Exit(code=1)


@app.command("run-ui-excel-prompt-suite")
def run_ui_excel_prompt_suite_command(
    input_path: Path = typer.Option(DEFAULT_EXCEL_PROMPT_INPUT, "--input", help="Excel prompt havuzu dosyası."),
    server_url: str = typer.Option("http://127.0.0.1:8010", "--server", help="IHA_E2E_MODE=1 ile açılmış web sunucusu."),
    output: Path = typer.Option(Path("logs/ui_excel_prompt_suite_results.jsonl"), "--output", help="UI Excel sonuç JSONL dosyası."),
    summary: Path = typer.Option(Path("logs/ui_excel_prompt_suite_summary.json"), "--summary", help="UI Excel özet JSON dosyası."),
    parser: str = typer.Option("rule", "--parser", help="Sunucunun parser modu: rule veya qwen."),
    start: int = typer.Option(0, "--start", help="İzole parça koşusu için sıfır tabanlı başlangıç satırı."),
    limit: int | None = typer.Option(None, "--limit", help="Ön prova için ilk N satırı çalıştır."),
    session: str = typer.Option("iha-ui-excel-suite", "--session", help="Playwright tarayıcı oturum adı."),
    headed: bool = typer.Option(False, "--headed", help="Tarayıcıyı görünür aç."),
) -> None:
    """Excel satırlarını gerçek web seçimi, önizleme ve komut akışıyla doğrula."""
    try:
        results = run_ui_excel_prompt_suite(
            load_config(),
            input_path,
            output,
            summary,
            server_url=server_url,
            parser_mode=parser,
            start=start,
            limit=limit,
            session=session,
            headed=headed,
        )
    except UiExcelPromptSuiteError as exc:
        typer.echo(f"UI Excel prompt suite çalıştırılamadı: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    passed = sum(1 for item in results if item["passed"])
    typer.echo(f"{passed}/{len(results)} UI Excel promptu geçti. Çıktı: {output} Özet: {summary}")
    if passed != len(results):
        raise typer.Exit(code=1)


@app.command("run-failure-scenarios")
def run_failure_scenarios_command(
    output: Path = typer.Option(Path("logs/failure_scenarios_results.jsonl"), "--output", help="Arıza senaryosu sonuç JSONL dosyası."),
    summary: Path = typer.Option(Path("logs/failure_scenarios_summary.json"), "--summary", help="Arıza senaryosu özet JSON dosyası."),
    parser: str = typer.Option("rule", "--parser", help="rule, qwen veya openai"),
) -> None:
    """Lider kaybı, motor, GPS, sensör, payload ve batarya arıza akışlarını çalıştır."""
    results = run_failure_scenarios(load_config(), output, summary, parser_mode=parser)
    passed = sum(1 for item in results if item["passed"])
    typer.echo(f"{passed}/{len(results)} arıza senaryosu başarılı. Çıktı: {output} Özet: {summary}")
    if passed != len(results):
        raise typer.Exit(code=1)


@app.command("run-reliability-lab")
def run_reliability_lab_command(
    output: Path = typer.Option(Path("logs/reliability_lab_results.jsonl"), "--output", help="Reliability lab sonuç JSONL dosyası."),
    summary: Path = typer.Option(Path("logs/reliability_lab_summary.json"), "--summary", help="Reliability lab özet JSON dosyası."),
    parser: str = typer.Option("rule", "--parser", help="rule, qwen veya openai"),
) -> None:
    """Paraphrase, preview, confirmation ve prompt saldırısı güvenilirlik testlerini çalıştır."""
    results = run_reliability_lab(load_config(), output, summary, parser_mode=parser)
    passed = sum(1 for item in results if item["passed"])
    typer.echo(f"{passed}/{len(results)} reliability lab senaryosu başarılı. Çıktı: {output} Özet: {summary}")
    if passed != len(results):
        raise typer.Exit(code=1)


@app.command("run-fidelity-check")
def run_fidelity_check_command(
    output: Path = typer.Option(Path("logs/fidelity_check_results.jsonl"), "--output", help="Fidelity check sonuç JSONL dosyası."),
    summary: Path = typer.Option(Path("logs/fidelity_check_summary.json"), "--summary", help="Fidelity check özet JSON dosyası."),
    parser: str = typer.Option("rule", "--parser", help="rule, qwen veya openai"),
) -> None:
    """Görev DSL, görev diff'i, replay ve fidelity metriklerini doğrula."""
    results = run_fidelity_check(load_config(), output, summary, parser_mode=parser)
    passed = sum(1 for item in results if item["passed"])
    typer.echo(f"{passed}/{len(results)} fidelity check senaryosu başarılı. Çıktı: {output} Özet: {summary}")
    if passed != len(results):
        raise typer.Exit(code=1)


@app.command("import-world")
def import_world_command(
    profile: str = typer.Option(DEFAULT_PROFILE, "--profile", help="OSM dünya profili."),
    refresh: bool = typer.Option(False, "--refresh", help="Overpass'tan yeniden indir."),
    input_file: Path | None = typer.Option(None, "--input", help="Ağ yerine yerel ham Overpass JSON dosyası kullan."),
) -> None:
    """OSM/Overpass verisini cache'le ve /api/world için normalize et."""
    try:
        result = import_osm_world(load_config().data_dir, profile=profile, refresh=refresh, input_file=input_file)
    except Exception as exc:
        typer.echo(f"Dünya import edilemedi: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


@app.command()
def web(
    host: str = typer.Option("127.0.0.1", "--host"),
    port: int = typer.Option(8000, "--port"),
    parser: str | None = typer.Option(None, "--parser", help="qwen, openai veya rule"),
) -> None:
    """Web arayüzünü başlat."""
    uvicorn.run(create_app(parser_mode=_selected_parser(parser)), host=host, port=port)


def _load_certificate(directory: Path, certificate_id: str) -> dict:
    candidate = Path(certificate_id)
    path = candidate if candidate.exists() else directory / f"{certificate_id}.json"
    if not path.exists():
        typer.echo(f"Sertifika bulunamadı: {certificate_id}", err=True)
        raise typer.Exit(code=1)
    return json.loads(path.read_text(encoding="utf-8"))
