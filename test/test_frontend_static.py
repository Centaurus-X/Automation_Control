# -*- coding: utf-8 -*-

# test/test_frontend_static.py

"""Static checks of the vanilla-JS frontend: syntax, i18n completeness, icon sprite, style gate."""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import json
import os
import re
import shutil
import subprocess

from tools.check_style import check_python_file, check_js_files, python_sources, js_sources

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "src", "web")
JS_DIR = os.path.join(WEB, "js")
I18N_DIR = os.path.join(WEB, "i18n")
LANGUAGES = ("de", "en", "fr", "es", "ja")
DYNAMIC_PREFIXES = {
    "conn.": ("idle", "connecting", "open", "ready", "closed", "reconnecting", "error"),
    "upstream.": ("created", "connecting", "connected", "disconnected", "error", "stopped"),
    "mode.": ("manual", "automatic", "AI"),
    "value.": ("activated", "deactivated", "error", "maintenance"),
    "severity.": ("critical", "warn", "info"),
    "theme.": ("light", "dark", "dark-contrast"),
    "nav.section.": ("operate", "manage", "system"),
    "ops.filter_": ("all", "pending", "confirmed", "failed"),
    "settings.font_": ("normal", "large", "xlarge"),
}


def _read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def _js_files():
    return sorted(os.path.join(JS_DIR, name) for name in os.listdir(JS_DIR) if name.endswith(".js"))


# =============================================================================
# TESTS
# =============================================================================

def test_javascript_modules_have_valid_syntax():
    node = shutil.which("node")
    if node is None:
        return  # node is optional at runtime; the style gate covers parsing when TypeScript is present
    for path in _js_files():
        process = subprocess.run([node, "--input-type=module", "--check"], input=_read(path),
                                 capture_output=True, text=True, check=False)
        assert process.returncode == 0, path + "\n" + process.stderr


def test_i18n_dictionaries_are_complete_and_consistent():
    dictionaries = {code: json.load(open(os.path.join(I18N_DIR, code + ".json"), encoding="utf-8")) for code in LANGUAGES}
    english = dictionaries["en"]
    used = set()
    for path in _js_files():
        source = _read(path)
        used.update(re.findall(r"\bt\('([^']+)'", source))
        used.update(re.findall(r"titleKey: '([^']+)'", source))
        for prefix, values in DYNAMIC_PREFIXES.items():
            if "'" + prefix + "' +" in source or '"' + prefix + '" +' in source:
                used.update(prefix + value for value in values)
    html = _read(os.path.join(WEB, "index.html"))
    used.update(re.findall(r'data-i18n(?:-title|-aria|-placeholder)?="([^"]+)"', html))
    used = {key for key in used if not key.endswith(".") and not key.endswith("_")}
    missing = sorted(key for key in used if key not in english)
    assert not missing, "keys without English text: {}".format(missing)
    for code, dictionary in dictionaries.items():
        absent = sorted(key for key in english if key not in dictionary)
        extra = sorted(key for key in dictionary if key not in english)
        assert not absent and not extra, "{}: missing {} extra {}".format(code, absent, extra)
        for key, text in dictionary.items():
            assert set(re.findall(r"\{(\w+)\}", text)) == set(re.findall(r"\{(\w+)\}", english[key])), (code, key)


def test_icon_sprite_contains_every_icon_used():
    sprite = _read(os.path.join(WEB, "assets", "icons.svg"))
    available = set(re.findall(r'<symbol id="([^"]+)"', sprite))
    used = set()
    for path in _js_files():
        source = _read(path)
        used.update(re.findall(r"icon\('([a-z-]+)'", source))
        used.update(re.findall(r"icon: '([a-z-]+)'", source))
    used.update(re.findall(r'icons\.svg#([a-z-]+)', _read(os.path.join(WEB, "index.html"))))
    assert used <= available, "missing icons: {}".format(sorted(used - available))


def test_index_references_existing_assets():
    html = _read(os.path.join(WEB, "index.html"))
    for reference in re.findall(r'(?:href|src)="/(css|js|assets)/([^"#]+)', html):
        assert os.path.isfile(os.path.join(WEB, reference[0], reference[1])), reference


def test_style_gate_passes():
    violations = []
    for path in python_sources(ROOT):
        violations.extend(check_python_file(path))
    js_violations, _mode = check_js_files(js_sources(ROOT))
    violations.extend(js_violations)
    assert not violations, violations
