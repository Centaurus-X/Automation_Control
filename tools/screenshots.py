#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# tools/screenshots.py

"""Browser smoke test and screenshot generator for the AFC web UI.

What it is:
    A Playwright/Chromium script that opens the running AFC, walks through
    every view in several themes/languages, records console errors and
    failed requests and stores PNG screenshots.

Why it is needed:
    The UI is vanilla JavaScript without a build step; this script is the
    release gate proving that every module loads, every view renders and
    the WebSocket live path works end to end in a real browser.

How it works:
    ``python3 tools/screenshots.py --base http://127.0.0.1:8080 --out docs/screenshots``
    Each view is opened via the hash router (``#plant`` …), the script waits for
    the live connection pill (``#conn-dot.ok``) and captures the page.  Exit
    code 1 when console errors, page errors or failed requests were seen.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import argparse
import json
import os
import sys
import time
from functools import partial

from playwright.sync_api import sync_playwright


# =============================================================================
# CONSTANTS
# =============================================================================

VIEWS = ["dashboard", "plant", "controls", "trends", "alarms", "operations", "system", "metrics", "diagnostics", "settings"]
THEME_SHOTS = [("dark", "de"), ("light", "en"), ("dark-contrast", "ja")]


# =============================================================================
# EVENT CAPTURE
# =============================================================================

def _on_console(problems, message):
    if message.type in ("error", "warning"):
        problems.append({"kind": "console." + message.type, "text": message.text})


def _on_page_error(problems, error):
    problems.append({"kind": "pageerror", "text": str(error)})


def _on_request_failed(problems, request):
    problems.append({"kind": "requestfailed", "text": request.url + " " + str(request.failure)})


def _on_response(problems, response):
    if response.status >= 400:
        problems.append({"kind": "http" + str(response.status), "text": response.url})


# =============================================================================
# UI DRIVING
# =============================================================================

def _wait_live(page, timeout_ms):
    page.wait_for_selector("#conn-dot.ok", timeout=timeout_ms)
    page.wait_for_function("window.afc && window.afc.app && window.afc.app.ready === true", timeout=timeout_ms)


def _set_preferences(page, theme, language):
    page.evaluate("function (prefs) { localStorage.setItem('afc.theme', JSON.stringify(prefs.theme)); localStorage.setItem('afc.language', JSON.stringify(prefs.language)); }", {"theme": theme, "language": language})


def _open_view(page, view):
    page.evaluate("function (view) { window.location.hash = view; }", view)
    page.wait_for_function("function (view) { var node = document.querySelector('#view-' + view); return !!node && node.classList.contains('active'); }", arg=view, timeout=10000)
    time.sleep(0.8)


def _exercise_plant(page, report):
    """Select an SVG element, read the inspector, exercise zoom controls."""
    _open_view(page, "plant")
    page.wait_for_selector(".plant-stage .svg-host svg", timeout=15000)
    time.sleep(1.5)
    count = page.evaluate("document.querySelectorAll('.plant-stage .svg-host svg [data-afc-quality]').length")
    report["plant_bound_elements"] = count
    first = page.query_selector(".plant-stage .svg-host svg [data-afc-quality]")
    if first:
        box = first.bounding_box()
        if box:
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        time.sleep(0.8)
        report["inspector_title"] = page.evaluate("(document.querySelector('.inspector h3') || {}).textContent || ''")
        report["selected_element"] = page.evaluate("(document.querySelector('.plant-stage svg .afc-selected') || {}).id || null")
    toolbar = page.query_selector_all(".stage-toolbar button")
    if len(toolbar) >= 3:
        toolbar[0].click()
        toolbar[2].click()


def _exercise_controls(page, report):
    _open_view(page, "controls")
    switches = page.query_selector_all("#view-controls .switch")
    report["control_switches"] = len(switches)
    if switches:
        switches[0].click()
        time.sleep(0.3)
        confirm = page.query_selector("#modal-root .btn.primary")
        if confirm:
            confirm.click()
        time.sleep(2.5)
        report["operations_after_write"] = page.evaluate("Object.keys(window.afc.store.kinds.operation || {}).length")


def _exercise_settings(page, report):
    _open_view(page, "settings")
    page.wait_for_selector("#settings-shared", timeout=10000)
    time.sleep(1.0)
    report["settings_sections"] = page.evaluate("document.querySelectorAll('#settings-sections .card').length")


def run(base_url, out_dir, headless=True):
    os.makedirs(out_dir, exist_ok=True)
    problems = []
    report = {"base": base_url, "screenshots": [], "problems": problems}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=headless)
        context = browser.new_context(viewport={"width": 1480, "height": 920}, device_scale_factor=1)
        page = context.new_page()
        page.on("console", partial(_on_console, problems))
        page.on("pageerror", partial(_on_page_error, problems))
        page.on("requestfailed", partial(_on_request_failed, problems))
        page.on("response", partial(_on_response, problems))
        page.goto(base_url + "/", wait_until="domcontentloaded")
        _wait_live(page, 30000)
        for theme, language in THEME_SHOTS:
            _set_preferences(page, theme, language)
            page.reload(wait_until="domcontentloaded")
            _wait_live(page, 30000)
            time.sleep(2.0)
            for view in VIEWS:
                _open_view(page, view)
                if view == "plant":
                    page.wait_for_selector(".plant-stage .svg-host svg", timeout=15000)
                    time.sleep(1.0)
                if view == "trends":
                    time.sleep(1.5)
                name = "{}_{}_{}.png".format(theme, language, view)
                page.screenshot(path=os.path.join(out_dir, name), full_page=False)
                report["screenshots"].append(name)
        _set_preferences(page, "dark", "de")
        page.reload(wait_until="domcontentloaded")
        _wait_live(page, 30000)
        time.sleep(3.0)
        _exercise_plant(page, report)
        page.screenshot(path=os.path.join(out_dir, "interaction_plant_inspector.png"))
        _exercise_controls(page, report)
        page.screenshot(path=os.path.join(out_dir, "interaction_controls_write.png"))
        _open_view(page, "operations")
        time.sleep(0.5)
        page.screenshot(path=os.path.join(out_dir, "interaction_operations.png"))
        _exercise_settings(page, report)
        report["store_entities"] = page.evaluate("Object.keys(window.afc.store.entities).length")
        report["client_statistics"] = page.evaluate("JSON.parse(JSON.stringify(window.afc.client.statistics))")
        context.close()
        browser.close()
    with open(os.path.join(out_dir, "report.json"), "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, ensure_ascii=False)
    return report


def main(argv):
    parser = argparse.ArgumentParser(description="AFC browser smoke test + screenshots")
    parser.add_argument("--base", default="http://127.0.0.1:8080")
    parser.add_argument("--out", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "screenshots"))
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args(argv[1:])
    report = run(args.base, args.out, headless=not args.headed)
    print(json.dumps({key: value for key, value in report.items() if key != "screenshots"}, indent=2, ensure_ascii=False))
    print("screenshots:", len(report["screenshots"]), "->", args.out)
    return 1 if report["problems"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
