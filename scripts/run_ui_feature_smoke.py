#!/usr/bin/env python3
"""Exercise the operational UI surfaces with real browser clicks.

The Excel suite proves every command is entered through the UI.  This focused
smoke complements it by covering the surrounding operator panels that are not
necessarily opened by each individual Excel case: formation, crisis handling,
confirmation, certificate replay, mission graph, battery and inspect views.
Only the E2E-only fixture endpoint seeds an isolated scenario; every product
action below is a visible application control click.
"""

from __future__ import annotations

import argparse
import json
import os
import unicodedata
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from iha_pilot_asistani.agent import PilotAssistant
from iha_pilot_asistani.config import load_config
from iha_pilot_asistani.excel_prompt_suite import _bootstrap_excel_context, load_excel_prompt_cases
from iha_pilot_asistani.parser import build_parser
from iha_pilot_asistani.ui_excel_prompt_suite import (
    _PlaywrightCli,
    _fixture_payload,
    _request_json,
)


ROOT = Path(__file__).resolve().parents[1]
WORKBOOK = Path(
    os.getenv("IHA_PROMPT_WORKBOOK", "IHA_Pilot_Asistani_Test_Prompt_Havuzu_600.xlsx")
).expanduser()


def _case_by_id(case_id: str) -> Any:
    for case in load_excel_prompt_cases(WORKBOOK, expected_total=600, expected_categories=13):
        if case.prompt_id == case_id:
            return case
    raise RuntimeError(f"UI smoke için Excel satırı bulunamadı: {case_id}")


def _install_case(base_url: str, case: Any, temp_root: Path, browser: _PlaywrightCli, suffix: str) -> dict[str, Any]:
    base_config = load_config()
    config = replace(
        base_config,
        data_dir=temp_root / suffix / "data",
        certificate_dir=temp_root / suffix / "certificates",
        swarm_size=12,
    )
    assistant = PilotAssistant(config, build_parser("rule", config))
    context = _bootstrap_excel_context(assistant, case)
    _request_json(base_url, "/api/e2e/fixture", _fixture_payload(assistant, context))
    browser.prepare_context(f"{base_url}/?ui_suite=feature-{suffix}", context)
    return context


def _click_and_wait(browser: _PlaywrightCli, source: str) -> dict[str, Any]:
    return browser._code(source, timeout=120)


def _fold_text(value: str) -> str:
    """Compare Turkish UI labels without CSS case-transform artifacts."""
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def main() -> None:
    parser = argparse.ArgumentParser(description="Ana arayüz operasyon yüzeylerini browser smoke ile doğrular.")
    parser.add_argument("--server", default="http://127.0.0.1:8011")
    parser.add_argument("--output", default="evidence/ui_smoke_report.json")
    args = parser.parse_args()

    base_url = args.server.rstrip("/")
    output = ROOT / args.output
    browser = _PlaywrightCli(session="iha-ui-feature-smoke-final", headed=False)
    browser.open(f"{base_url}/?ui_suite=feature-smoke")
    result: dict[str, Any] = {"server": base_url, "checks": {}, "screenshots": []}

    with TemporaryDirectory(prefix="iha_ui_feature_smoke_") as directory:
        temp_root = Path(directory)

        # Selection and formation use a normal two-member temporary team.
        _install_case(base_url, _case_by_id("TPH-001"), temp_root, browser, "formation")
        formation = _click_and_wait(
            browser,
            """async (page) => {
              const cards = await page.locator('[data-member-card]:visible').count();
              await page.locator('[data-member-select="IHA-02"]:visible').first().click();
              await page.locator('[data-ops-tab="teams"]:visible').click();
              await page.locator('#formationType').selectOption('distributed_flock');
              await page.locator('#formationSpacing').evaluate((input) => {
                input.value = '24'; input.dispatchEvent(new Event('input', {bubbles: true}));
              });
              const apply = page.locator('#applyFormation:visible');
              await apply.click();
              const end = Date.now() + 30000;
              while (await apply.isDisabled()) { if (Date.now() > end) throw new Error('Formasyon düğmesi tekrar etkinleşmedi.'); await page.waitForTimeout(100); }
              return await page.evaluate(() => ({
                card_count: document.querySelectorAll('[data-member-card]').length,
                team_panel_visible: !!document.querySelector('[data-ops-panel="teams"].active'),
                decision_text: document.querySelector('#decision')?.innerText || '',
                team_text: document.querySelector('#teamHierarchy')?.innerText || '',
                scope_text: document.querySelector('#formationScopeHint')?.textContent || '',
                map_ready: document.querySelector('#map2d')?.toDataURL().length > 500,
                scene_ready: document.querySelector('#scene3d canvas')?.toDataURL().length > 500,
              }));
            }""",
        )
        result["checks"]["formation"] = {
            **formation,
            "passed": formation["card_count"] == 12
            and formation["team_panel_visible"]
            and "Formasyon uygulandı" in formation["decision_text"]
            and "Saha-Üst" in formation["team_text"]
            and formation["map_ready"]
            and formation["scene_ready"],
        }
        screenshot = browser.screenshot()
        if screenshot:
            result["screenshots"].append(screenshot)

        crisis = _click_and_wait(
            browser,
            """async (page) => {
              await page.locator('[data-ops-tab="crisis"]:visible').click();
              const button = page.locator('[data-crisis-event="motor_fault"]:visible');
              await button.click();
              const end = Date.now() + 30000;
              while (await button.isDisabled()) { if (Date.now() > end) throw new Error('Kriz düğmesi tekrar etkinleşmedi.'); await page.waitForTimeout(100); }
              return await page.evaluate(() => ({
                panel_visible: !!document.querySelector('[data-ops-panel="crisis"].active'),
                event_text: document.querySelector('#crisisEventList')?.innerText || '',
              }));
            }""",
        )
        result["checks"]["crisis"] = {
            **crisis,
            "passed": crisis["panel_visible"]
            and _fold_text("motor arızası") in _fold_text(crisis["event_text"])
            and _fold_text("etkilenen") in _fold_text(crisis["event_text"]),
        }

        battery = _click_and_wait(
            browser,
            """async (page) => {
              await page.locator('[data-ops-tab="battery"]:visible').click();
              return await page.evaluate(() => ({
                panel_visible: !!document.querySelector('[data-ops-panel="battery"].active'),
                row_count: document.querySelectorAll('#batteryCrisisList .batteryRow').length,
                text: document.querySelector('#batteryCrisisList')?.innerText || '',
              }));
            }""",
        )
        result["checks"]["battery"] = {
            **battery,
            "passed": battery["panel_visible"]
            and battery["row_count"] == 12
            and _fold_text("eve dönüş gerekir") in _fold_text(battery["text"]),
        }

        # A sensitive command exercises real confirmation, certificate, replay
        # and mission graph controls without relying on an API-side command.
        _install_case(base_url, _case_by_id("TPH-007"), temp_root, browser, "confirmation")
        command = browser.submit_command("Sadece IHA-09 Hastane Binası için 130 m standofftan kargo teslimi yapsın; kalanlar devam etsin.")
        result["checks"]["confirmation_command"] = {
            **command,
            "passed": command["decision_outcome"] == "needs_confirmation",
        }
        confirmation = _click_and_wait(
            browser,
            """async (page) => {
              await page.locator('[data-ops-tab="certificates"]:visible').click();
              const pending = page.locator('[data-ops-confirm]:visible').first();
              await pending.waitFor({state: 'visible', timeout: 30000});
              await pending.click();
              const end = Date.now() + 30000;
              while (await page.locator('[data-ops-confirm]:visible').count()) { if (Date.now() > end) throw new Error('Onay satırı kaybolmadı.'); await page.waitForTimeout(100); }
              return await page.evaluate(() => ({
                panel_visible: !!document.querySelector('[data-ops-panel="certificates"].active'),
                pending_count: document.querySelectorAll('[data-ops-confirm]').length,
              }));
            }""",
        )
        result["checks"]["confirmation"] = {
            **confirmation,
            "passed": confirmation["panel_visible"] and confirmation["pending_count"] == 0,
        }

        # Replay must be run from a completed command certificate, not the
        # earlier pending-decision certificate. The latter intentionally has
        # no executed state to replay.
        accepted_case = _case_by_id("TPH-001")
        _install_case(base_url, accepted_case, temp_root, browser, "replay")
        accepted_command = browser.submit_command(accepted_case.prompt)
        result["checks"]["accepted_certificate_command"] = {
            **accepted_command,
            "passed": accepted_command["decision_outcome"] == "accepted",
        }
        replay = _click_and_wait(
            browser,
            """async (page) => {
              await page.locator('[data-ops-tab="certificates"]:visible').click();
              const replay = page.locator('[data-replay-id]:visible').first();
              await replay.waitFor({state: 'visible', timeout: 30000});
              await replay.click();
              const end = Date.now() + 30000;
              while (!(await page.locator('#replayResult').innerText()).trim()) { if (Date.now() > end) throw new Error('Replay sonucu görünmedi.'); await page.waitForTimeout(100); }
              return await page.evaluate(() => ({
                panel_visible: !!document.querySelector('[data-ops-panel="certificates"].active'),
                certificate_count: document.querySelectorAll('[data-replay-id]').length,
                replay_text: document.querySelector('#replayResult')?.innerText || '',
              }));
            }""",
        )
        result["checks"]["certificate_replay"] = {
            **replay,
            "passed": replay["panel_visible"] and replay["certificate_count"] >= 1 and "Replay eşleşti" in replay["replay_text"],
        }

        mission = _click_and_wait(
            browser,
            """async (page) => {
              await page.locator('[data-ops-tab="mission"]:visible').click();
              return await page.evaluate(() => ({
                panel_visible: !!document.querySelector('[data-ops-panel="mission"].active'),
                steps: document.querySelectorAll('#missionGraph .missionStep').length,
                text: document.querySelector('#missionGraph')?.innerText || '',
              }));
            }""",
        )
        result["checks"]["mission_graph"] = {
            **mission,
            "passed": mission["panel_visible"] and mission["steps"] >= 1 and "Aktör:" in mission["text"],
        }
        screenshot = browser.screenshot()
        if screenshot:
            result["screenshots"].append(screenshot)

        # Inspect endpoints are normal user-facing pages, not API snapshots.
        browser.open(f"{base_url}/inspect/3d")
        inspect_3d = _click_and_wait(
            browser,
            """async (page) => {
              await page.locator('#inspectMemberTitle').waitFor({state: 'visible', timeout: 30000});
              await page.locator('[data-camera-preset="side"]:visible').click();
              await page.waitForTimeout(200);
              return await page.evaluate(() => ({
                title: document.querySelector('#inspectMemberTitle')?.textContent || '',
                canvas_ready: document.querySelector('#inspectScene3d canvas')?.toDataURL().length > 500,
                camera_buttons: document.querySelectorAll('[data-camera-preset]').length,
              }));
            }""",
        )
        result["checks"]["inspect_3d"] = {
            **inspect_3d,
            "passed": bool(inspect_3d["title"].strip()) and inspect_3d["canvas_ready"] and inspect_3d["camera_buttons"] >= 5,
        }
        screenshot = browser.screenshot()
        if screenshot:
            result["screenshots"].append(screenshot)

        browser.open(f"{base_url}/inspect/2d")
        inspect_2d = _click_and_wait(
            browser,
            """async (page) => {
              await page.locator('#inspectMap2d').waitFor({state: 'visible', timeout: 30000});
              await page.waitForTimeout(200);
              return await page.evaluate(() => ({
                title: document.querySelector('#inspectMemberTitle')?.textContent || '',
                map_ready: document.querySelector('#inspectMap2d')?.toDataURL().length > 500,
                names_ready: (document.querySelector('#inspectNameList')?.innerText || '').trim().length > 0,
              }));
            }""",
        )
        result["checks"]["inspect_2d"] = {
            **inspect_2d,
            "passed": bool(inspect_2d["title"].strip()) and inspect_2d["map_ready"] and inspect_2d["names_ready"],
        }
        screenshot = browser.screenshot()
        if screenshot:
            result["screenshots"].append(screenshot)

    result["passed"] = all(check.get("passed") for check in result["checks"].values())
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"passed": result["passed"], "checks": {key: value["passed"] for key, value in result["checks"].items()}}, ensure_ascii=False))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
