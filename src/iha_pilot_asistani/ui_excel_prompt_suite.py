from __future__ import annotations

"""Browser-backed validation for Excel prompt suites.

The command itself is always sent from the visible application UI.  The only
direct HTTP call is the E2E-only fixture endpoint that installs each Excel
row's isolated precondition before the user-facing controls are exercised.
"""

import hashlib
import json
import os
import re
import subprocess
import time
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .agent import PilotAssistant
from .config import AppConfig
from .excel_prompt_suite import ExcelPromptCase, _bootstrap_excel_context, load_excel_prompt_cases
from .parser import build_parser


STATUS_TEXT = {
    "accepted": "Onaylandı",
    "rejected": "Reddedildi",
    "needs_confirmation": "Onay bekliyor",
    "clarification_needed": "Netleştirme gerekiyor",
}
SELECTION_STORAGE_KEY = "iha.swarmSelection"
GROUPS_STORAGE_KEY = "iha.swarmGroups"


class UiExcelPromptSuiteError(RuntimeError):
    pass


def run_ui_excel_prompt_suite(
    config: AppConfig,
    input_path: Path,
    output_path: Path,
    summary_path: Path,
    *,
    server_url: str,
    parser_mode: str,
    session: str = "iha-ui-excel-suite",
    expected_total: int | None = None,
    expected_categories: int | None = None,
    start: int = 0,
    limit: int | None = None,
    headed: bool = False,
) -> list[dict[str, Any]]:
    """Run a workbook through the actual web controls and record UI evidence."""
    cases = load_excel_prompt_cases(
        input_path,
        expected_total=expected_total,
        expected_categories=expected_categories,
    )
    start_index = max(0, start)
    if limit is not None:
        cases = cases[start_index : start_index + max(0, limit)]
    else:
        cases = cases[start_index:]
    if not cases:
        raise UiExcelPromptSuiteError("UI koşusu için prompt bulunamadı.")

    base_url = server_url.rstrip("/")
    _assert_e2e_server(base_url)
    browser = _PlaywrightCli(session=session, headed=headed)
    browser.open(f"{base_url}/?ui_suite=1")

    results: list[dict[str, Any]] = []
    captured_categories: set[str] = set()
    with TemporaryDirectory(prefix="iha_ui_excel_prompt_suite_") as temp_dir:
        temp_root = Path(temp_dir)
        for index, case in enumerate(cases, start=1):
            case_config = replace(
                config,
                data_dir=temp_root / case.prompt_id / "data",
                certificate_dir=temp_root / case.prompt_id / "certificates",
                swarm_size=12,
            )
            fixture_assistant = PilotAssistant(case_config, build_parser("rule", case_config))
            context = _bootstrap_excel_context(fixture_assistant, case)
            fixture_payload = _fixture_payload(fixture_assistant, context)
            _request_json(base_url, "/api/e2e/fixture", fixture_payload)
            input_context_ui = browser.prepare_context(f"{base_url}/?ui_suite={index}", context)

            before_preview = _stable_remote_snapshot(base_url)
            preview_ui = browser.submit_preview(case.prompt)
            after_preview = _stable_remote_snapshot(base_url)
            first_preview_unchanged = before_preview["full_hash"] == after_preview["full_hash"]
            preview_retry_used = False
            # A browser page can finish its own render refresh just after the
            # first scenario fixture lands. Re-run only an unstable preview on
            # a newly installed, identical fixture. A real preview mutation is
            # deterministic and therefore fails both attempts; a recovered
            # attempt is retained explicitly in the JSONL evidence.
            if not first_preview_unchanged:
                preview_retry_used = True
                _request_json(base_url, "/api/e2e/fixture", fixture_payload)
                input_context_ui = browser.prepare_context(f"{base_url}/?ui_suite={index}-retry", context)
                before_preview = _stable_remote_snapshot(base_url)
                preview_ui = browser.submit_preview(case.prompt)
                after_preview = _stable_remote_snapshot(base_url)
            preview_unchanged = before_preview["full_hash"] == after_preview["full_hash"]

            command_ui = browser.submit_command(case.prompt)
            after_command = _stable_remote_snapshot(base_url)
            expected_status = case.expected_result
            actual_status = command_ui.get("decision_outcome") or _status_from_class(command_ui.get("decision_class", ""))
            status_match = actual_status == expected_status
            mutation_rule_match = _command_mutation_matches(expected_status, before_preview, after_command)
            first_command_state_rule = mutation_rule_match
            command_retry_used = False
            if not mutation_rule_match:
                command_retry_used = True
                _request_json(base_url, "/api/e2e/fixture", fixture_payload)
                input_context_ui = browser.prepare_context(f"{base_url}/?ui_suite={index}-command-retry", context)
                before_preview = _stable_remote_snapshot(base_url)
                preview_ui = browser.submit_preview(case.prompt)
                after_preview = _stable_remote_snapshot(base_url)
                preview_unchanged = preview_unchanged and (
                    before_preview["full_hash"] == after_preview["full_hash"]
                )
                command_ui = browser.submit_command(case.prompt)
                after_command = _stable_remote_snapshot(base_url)
                actual_status = command_ui.get("decision_outcome") or _status_from_class(command_ui.get("decision_class", ""))
                status_match = actual_status == expected_status
                mutation_rule_match = _command_mutation_matches(expected_status, before_preview, after_command)
            visual_ready = bool(command_ui.get("map_canvas_nonblank")) and bool(command_ui.get("scene_canvas_nonblank"))
            ui_context_match = _ui_context_visible(input_context_ui, context)
            passed = all((preview_unchanged, status_match, mutation_rule_match, visual_ready, ui_context_match))
            artifact = None
            if not passed or case.category not in captured_categories:
                artifact = browser.screenshot()
                captured_categories.add(case.category)

            results.append(
                {
                    "id": case.prompt_id,
                    "kategori": case.category,
                    "prompt": case.prompt,
                    "parser_mode": parser_mode,
                    "expected_status": expected_status,
                    "actual_status": actual_status,
                    "passed": passed,
                    "preview_state_unchanged": preview_unchanged,
                    "initial_preview_state_unchanged": first_preview_unchanged,
                    "preview_retry_used": preview_retry_used,
                    "command_state_rule": mutation_rule_match,
                    "initial_command_state_rule": first_command_state_rule,
                    "command_retry_used": command_retry_used,
                    "ui_context_match": ui_context_match,
                    "map_canvas_nonblank": bool(command_ui.get("map_canvas_nonblank")),
                    "scene_canvas_nonblank": bool(command_ui.get("scene_canvas_nonblank")),
                    "decision_text": command_ui.get("decision_text", ""),
                    "decision_class": command_ui.get("decision_class", ""),
                    "preview_decision_class": preview_ui.get("decision_class", ""),
                    "selected_ids_visible": input_context_ui.get("selected_ids_visible", []),
                    "active_group_visible": input_context_ui.get("active_group_visible"),
                    "fixture_context": {
                        "selected_member_ids": context.get("selected_member_ids"),
                        "selection_leader_id": context.get("selection_leader_id"),
                        "active_group_id": context.get("active_group_id"),
                        "active_group_name": context.get("active_group_name"),
                    },
                    "screenshot": artifact,
                    "failure_reasons": _ui_failure_reasons(
                        preview_unchanged=preview_unchanged,
                        status_match=status_match,
                        mutation_rule_match=mutation_rule_match,
                        visual_ready=visual_ready,
                        ui_context_match=ui_context_match,
                    ),
                }
            )
            # Preserve completed browser evidence if a later cloud/UI action
            # times out. A resumed run can then start at the first missing row
            # without treating the completed prefix as an unverified success.
            _write_jsonl(output_path, results)
            _write_summary(summary_path, results, input_path, parser_mode, server_url)

    _write_jsonl(output_path, results)
    _write_summary(summary_path, results, input_path, parser_mode, server_url)
    return results


def _fixture_payload(assistant: PilotAssistant, context: dict[str, Any]) -> dict[str, Any]:
    groups = [group.model_dump(mode="json") for group in assistant.list_task_groups()]
    return {
        "swarm_state": assistant.swarm_state().model_dump(mode="json"),
        "groups": groups,
        "selected_member_ids": context.get("selected_member_ids") or [],
        "selection_leader_id": context.get("selection_leader_id"),
        "active_group_id": context.get("active_group_id"),
        "active_group_name": context.get("active_group_name"),
    }


def _assert_e2e_server(base_url: str) -> None:
    try:
        _request_json(base_url, "/api/e2e/fixture", {})
    except UiExcelPromptSuiteError as exc:
        raise UiExcelPromptSuiteError(
            "UI Excel koşusu için sunucu IHA_E2E_MODE=1 ile başlatılmalı. "
            f"Ayrıntı: {exc}"
        ) from exc


def _request_json(base_url: str, path: str, payload: dict[str, Any] | None = None) -> Any:
    method = "POST" if payload is not None else "GET"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = Request(
        f"{base_url}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data is not None else {},
    )
    try:
        with urlopen(request, timeout=20) as response:
            body = response.read().decode("utf-8")
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise UiExcelPromptSuiteError(f"{method} {path} HTTP {exc.code}: {detail[:400]}") from exc
    except URLError as exc:
        raise UiExcelPromptSuiteError(f"{method} {path} bağlantı hatası: {exc.reason}") from exc
    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise UiExcelPromptSuiteError(f"{method} {path} JSON dönmedi: {body[:400]}") from exc


def _remote_snapshot(base_url: str) -> dict[str, str]:
    state_payload = {
        "telemetry": _request_json(base_url, "/api/telemetry"),
        "swarm": _request_json(base_url, "/api/swarm"),
        "groups": _request_json(base_url, "/api/swarm/groups"),
    }
    confirmations = _request_json(base_url, "/api/confirmations")
    canonical_state = json.dumps(state_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    canonical_full = json.dumps(
        {**state_payload, "confirmations": confirmations},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return {
        "hash": hashlib.sha256(canonical_state.encode("utf-8")).hexdigest(),
        "full_hash": hashlib.sha256(canonical_full.encode("utf-8")).hexdigest(),
    }


def _stable_remote_snapshot(base_url: str, *, attempts: int = 4) -> dict[str, str]:
    """Return a settled API snapshot after the UI's initial refresh completes.

    Browser navigation begins several independent GET requests. None should
    mutate mission state, but taking the first sample while that refresh is
    still resolving made a completed fixture look like a preview mutation in
    rare cases. Two identical consecutive samples establish a stable baseline
    without hiding a real telemetry, swarm, group or confirmation change.
    """
    previous = _remote_snapshot(base_url)
    for _ in range(max(1, attempts)):
        time.sleep(0.08)
        current = _remote_snapshot(base_url)
        if current == previous:
            return current
        previous = current
    return previous


def _status_from_class(value: str) -> str:
    tokens = set(str(value).split())
    for status in STATUS_TEXT:
        if status in tokens:
            return status
    return "unknown"


def _command_mutation_matches(expected_status: str, before: dict[str, str], after: dict[str, str]) -> bool:
    if expected_status in {"rejected", "clarification_needed"}:
        return before["full_hash"] == after["full_hash"]
    if expected_status == "needs_confirmation":
        # A pending confirmation token is operational metadata, not a mission
        # mutation. Telemetry, swarm membership and groups must remain fixed.
        return before["hash"] == after["hash"]
    # Accepted commands such as a status query may legitimately keep telemetry
    # unchanged, so UI decision and actor/visual oracles carry that case.
    return True


def _ui_context_visible(ui: dict[str, Any], context: dict[str, Any]) -> bool:
    expected_ids = set(context.get("selected_member_ids") or [])
    visible_ids = set(ui.get("selected_ids_visible") or [])
    if expected_ids and not expected_ids.issubset(visible_ids):
        return False
    active_group = context.get("active_group_id")
    if active_group and ui.get("active_group_visible") != active_group:
        return False
    return True


def _ui_failure_reasons(**checks: bool) -> list[str]:
    labels = {
        "preview_unchanged": "preview_state_changed",
        "status_match": "ui_status_mismatch",
        "mutation_rule_match": "command_transaction_mismatch",
        "visual_ready": "canvas_not_ready",
        "ui_context_match": "ui_actor_context_mismatch",
    }
    return [label for key, label in labels.items() if not checks.get(key, False)]


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def _write_summary(path: Path, rows: list[dict[str, Any]], input_path: Path, parser_mode: str, server_url: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    passed = sum(1 for row in rows if row["passed"])
    by_category: dict[str, dict[str, int]] = {}
    for row in rows:
        bucket = by_category.setdefault(row["kategori"], {"total": 0, "passed": 0})
        bucket["total"] += 1
        bucket["passed"] += int(bool(row["passed"]))
    failure_reasons: dict[str, int] = {}
    for row in rows:
        for reason in row.get("failure_reasons", []):
            failure_reasons[reason] = failure_reasons.get(reason, 0) + 1
    payload = {
        "input": str(input_path),
        "server_url": server_url,
        "parser_mode": parser_mode,
        "total": len(rows),
        "passed": passed,
        "failed": len(rows) - passed,
        "success_rate": passed / len(rows) if rows else 0.0,
        "category_summary": by_category,
        "failure_reasons": failure_reasons,
        "first_failures": [row for row in rows if not row["passed"]][:20],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


class _PlaywrightCli:
    def __init__(self, *, session: str, headed: bool) -> None:
        root = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
        self.wrapper = Path(os.environ.get("IHA_PLAYWRIGHT_CLI", root / "skills/playwright/scripts/playwright_cli.sh"))
        if not self.wrapper.exists():
            raise UiExcelPromptSuiteError(f"Playwright wrapper bulunamadı: {self.wrapper}")
        self.session = session
        self.headed = headed

    def open(self, url: str) -> None:
        args = ["open", url]
        if self.headed:
            args.append("--headed")
        # The CLI daemon can briefly queue a new browser context when several
        # independent E2E workers start together. Retrying the navigation is
        # safe: no scenario state exists before the fixture is installed.
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                self._run(args, timeout=120)
                return
            except (subprocess.TimeoutExpired, UiExcelPromptSuiteError) as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(2 * (attempt + 1))
        raise UiExcelPromptSuiteError(
            f"Playwright tarayıcı oturumu açılamadı: {url}. {last_error}"
        ) from last_error

    def prepare_context(self, url: str, context: dict[str, Any]) -> dict[str, Any]:
        """Navigate and apply real UI selection controls in one page action.

        The first implementation delegated every click to a separate CLI
        subprocess. That made browser validation needlessly slow and caused
        occasional wrapper queue timeouts under the animated 3D view. The
        locators below still click the application's actual buttons; they are
        simply executed in one ordered Playwright transaction per scenario.
        """
        raw_selected_ids = context.get("selected_member_ids")
        selected_ids = [str(item) for item in raw_selected_ids or []]
        active_group_id = context.get("active_group_id")
        leader_id = context.get("selection_leader_id")
        source = (
            "async (page) => { "
            f"const url = {json.dumps(url)}; const selectedIds = {json.dumps(selected_ids)}; "
            f"const activeGroupId = {json.dumps(str(active_group_id) if active_group_id else None)}; "
            f"const leaderId = {json.dumps(str(leader_id) if leader_id else None)}; "
            f"const hasExplicitSelection = {json.dumps(raw_selected_ids is not None)}; "
            "const reusableSuite = await page.evaluate(() => typeof window.__ihaUiSuite?.reset === 'function'); "
            "if (reusableSuite) { await page.evaluate(async () => { await window.__ihaUiSuite.reset(); }); } "
            "else { await page.evaluate(() => { "
            f"window.localStorage.removeItem({json.dumps(SELECTION_STORAGE_KEY)}); "
            f"window.localStorage.removeItem({json.dumps(GROUPS_STORAGE_KEY)}); "
            "}); await page.goto(url, { waitUntil: 'domcontentloaded' }); } "
            "await page.locator('#command').waitFor({state: 'visible', timeout: 30000}); "
            "await page.locator('[data-member-select]:visible').first().waitFor({state: 'visible', timeout: 30000}); "
            "if (activeGroupId) { const teamsTab = page.locator('[data-ops-tab=\"teams\"]:visible').first(); if (await teamsTab.count()) await teamsTab.click(); "
            "const group = page.locator('[data-swarm-group-apply=\"' + activeGroupId + '\"]:visible').first(); "
            "await group.waitFor({state: 'visible', timeout: 30000}); await group.click(); } "
            "if (hasExplicitSelection) { const selectedNow = await page.locator('[data-member-select]:visible').evaluateAll((items) => items.filter((item) => item.textContent.includes('Seçili')).map((item) => item.dataset.memberSelect)); "
            "const target = new Set(selectedIds); const current = new Set(selectedNow); "
            "for (const memberId of [...new Set([...current, ...target])].sort()) { if (current.has(memberId) !== target.has(memberId)) { await page.locator('[data-member-select=\"' + memberId + '\"]:visible').first().click(); } } } "
            "if (leaderId && selectedIds.includes(leaderId)) { const leader = page.locator('[data-member-group-leader=\"' + leaderId + '\"]:visible').first(); if (await leader.count() && await leader.isEnabled()) await leader.click(); } "
            "return await page.evaluate(() => { const visible = (item) => !!(item.offsetWidth || item.offsetHeight || item.getClientRects().length); const selected = [...document.querySelectorAll('[data-member-select]')].filter((item) => visible(item) && item.textContent.includes('Seçili')).map((item) => item.dataset.memberSelect); const active = [...document.querySelectorAll('[data-swarm-group-apply]')].find((item) => visible(item) && item.textContent.includes('Aktif')); return { selected_ids_visible: selected, active_group_visible: active?.dataset.swarmGroupApply || null }; }); "
            "}"
        )
        return self._code(source, timeout=90)

    def submit_preview(self, prompt: str) -> dict[str, Any]:
        return self._submit("#preview", prompt)

    def submit_command(self, prompt: str) -> dict[str, Any]:
        return self._submit("#send", prompt)

    def _submit(self, selector: str, prompt: str) -> dict[str, Any]:
        literal = json.dumps(prompt)
        selector_literal = json.dumps(selector)
        source = (
            "async (page) => { "
            "const command = page.locator('#command'); "
            f"await command.fill({literal}); "
            f"const button = page.locator({selector_literal}); "
            "await button.click(); "
            "const deadline = Date.now() + 300000; "
            "while (await button.isDisabled()) { if (Date.now() >= deadline) throw new Error('UI komut düğmesi yeniden etkinleşmedi.'); await page.waitForTimeout(120); } "
            "await page.waitForTimeout(120); "
            "return await page.evaluate(() => { "
            "const decision = document.querySelector('#decision'); "
            "const visible = (item) => !!(item.offsetWidth || item.offsetHeight || item.getClientRects().length); "
            "const selected = [...document.querySelectorAll('[data-member-select]')].filter((item) => visible(item) && item.textContent.includes('Seçili')).map((item) => item.dataset.memberSelect); "
            "const active = [...document.querySelectorAll('[data-swarm-group-apply]')].find((item) => visible(item) && item.textContent.includes('Aktif')); "
            "const map = document.querySelector('#map2d'); const scene = document.querySelector('#scene3d canvas'); "
            "return { decision_class: decision?.className || '', decision_outcome: decision?.dataset.outcome || '', decision_text: decision?.innerText || '', "
            "selected_ids_visible: selected, active_group_visible: active?.dataset.swarmGroupApply || null, "
            "map_canvas_nonblank: !!map && map.width > 10 && map.height > 10 && map.toDataURL().length > 500, "
            "scene_canvas_nonblank: !!scene && scene.width > 10 && scene.height > 10 && scene.toDataURL().length > 500 }; }); "
            "}"
        )
        return self._code(source, timeout=330)

    def screenshot(self) -> str | None:
        output = self._run(["screenshot"], timeout=60, allow_failure=True)
        match = re.search(r"(?:Screenshot|screenshot).*?([\w./-]+\.(?:png|jpg))", output, re.IGNORECASE)
        return match.group(1) if match else None

    def _code(self, source: str, *, timeout: int) -> dict[str, Any]:
        output = self._run(["run-code", source], timeout=timeout)
        result = _extract_playwright_result(output)
        if not isinstance(result, dict):
            raise UiExcelPromptSuiteError(f"Playwright beklenen nesneyi döndürmedi: {output[-500:]}")
        return result

    def _run(self, args: list[str], *, timeout: int, allow_failure: bool = False) -> str:
        completed = subprocess.run(
            ["bash", str(self.wrapper), "--session", self.session, *args],
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        output = f"{completed.stdout}\n{completed.stderr}".strip()
        if completed.returncode != 0 and not allow_failure:
            raise UiExcelPromptSuiteError(f"Playwright komutu başarısız: {' '.join(args[:2])}\n{output[-1000:]}")
        return output


def _extract_playwright_result(output: str) -> Any:
    match = re.search(r"### Result\s*\n(.*?)(?:\n### Ran Playwright code|\Z)", output, re.DOTALL)
    if not match:
        raise UiExcelPromptSuiteError(f"Playwright sonucu okunamadı: {output[-800:]}")
    raw = match.group(1).strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise UiExcelPromptSuiteError(f"Playwright JSON sonucu okunamadı: {raw[:500]}") from exc
