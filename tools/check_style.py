#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# tools/check_style.py

"""Project style gate for the AFC code base.

What it is:
    A static checker that enforces the functional code rules of this project
    on Python and JavaScript sources.

Why it is needed:
    The rules (no classes, no decorators, no lambdas / arrow functions, no
    method shorthand, ``functools.partial`` instead of ``lambda``) are easy to
    break by accident; this gate runs before every release and in ``test_all.sh``.

How it works:
    Python files are parsed with ``ast``; class definitions, lambdas and
    decorators are reported.  JavaScript modules are parsed with the
    TypeScript compiler API (node + ``typescript`` package, version 5.x) and
    class declarations/expressions, arrow functions and method shorthand are
    reported.  When node or typescript are unavailable a regex fallback is
    used and clearly marked as such.  Exit code 1 on any violation.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import ast
import json
import os
import re
import shutil
import subprocess
import sys


# =============================================================================
# CONSTANTS
# =============================================================================

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYTHON_DIRS = ("src", "tools", "test", "deploy")
PYTHON_FILES = ("afc.py",)
JS_DIRS = ("src/web/js", "tools/standalone")
JS_EXCLUDE = ()

JS_CHECKER = r"""
const ts = require(process.argv[process.argv.length - 1]);
const fs = require('fs');
const files = JSON.parse(fs.readFileSync(0, 'utf8'));
const report = [];
function scan(file) {
  const src = fs.readFileSync(file, 'utf8');
  const sf = ts.createSourceFile(file, src, ts.ScriptTarget.ES2020, true, ts.ScriptKind.JS);
  function pos(node) { const p = sf.getLineAndCharacterOfPosition(node.getStart(sf)); return (p.line + 1) + ':' + (p.character + 1); }
  function visit(node) {
    if (ts.isArrowFunction(node)) report.push({ file: file, pos: pos(node), rule: 'arrow-function' });
    if (ts.isClassDeclaration(node) || ts.isClassExpression(node)) report.push({ file: file, pos: pos(node), rule: 'class' });
    if (ts.isMethodDeclaration(node) && ts.isObjectLiteralExpression(node.parent)) report.push({ file: file, pos: pos(node), rule: 'method-shorthand' });
    if (ts.isNewExpression(node) && node.expression.getText(sf) === 'Function') report.push({ file: file, pos: pos(node), rule: 'new-Function' });
    ts.forEachChild(node, visit);
  }
  visit(sf);
  const diagnostics = sf.parseDiagnostics || [];
  for (const d of diagnostics) report.push({ file: file, pos: 'parse', rule: 'syntax: ' + ts.flattenDiagnosticMessageText(d.messageText, ' ') });
}
for (const f of files) scan(f);
process.stdout.write(JSON.stringify(report));
"""


# =============================================================================
# FILE DISCOVERY
# =============================================================================

def _walk(directory, suffix):
    found = []
    for base, _dirs, names in os.walk(directory):
        if "__pycache__" in base or "node_modules" in base:
            continue
        for name in sorted(names):
            if name.endswith(suffix):
                found.append(os.path.join(base, name))
    return found


def python_sources(root):
    files = [os.path.join(root, name) for name in PYTHON_FILES if os.path.isfile(os.path.join(root, name))]
    for directory in PYTHON_DIRS:
        path = os.path.join(root, directory)
        if os.path.isdir(path):
            files.extend(_walk(path, ".py"))
    return files


def js_sources(root):
    files = []
    for directory in JS_DIRS:
        path = os.path.join(root, directory)
        if os.path.isdir(path):
            files.extend(_walk(path, ".js"))
    return [f for f in files if os.path.basename(f) not in JS_EXCLUDE]


# =============================================================================
# PYTHON RULES
# =============================================================================

def check_python_file(path):
    violations = []
    with open(path, "r", encoding="utf-8") as handle:
        source = handle.read()
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as exc:
        return [(path, exc.lineno or 0, "syntax: " + str(exc.msg))]
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            violations.append((path, node.lineno, "class"))
        elif isinstance(node, ast.Lambda):
            violations.append((path, node.lineno, "lambda"))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.decorator_list:
            violations.append((path, node.lineno, "decorator"))
    return violations


# =============================================================================
# JAVASCRIPT RULES
# =============================================================================

def _find_typescript():
    candidates = [
        os.environ.get("AFC_TYPESCRIPT_PATH"),
        os.path.join(ROOT, "node_modules", "typescript"),
        os.path.join(ROOT, "tools", "node_modules", "typescript"),
        os.path.join(os.path.dirname(ROOT), "nodetools", "node_modules", "typescript"),
    ]
    for candidate in candidates:
        if candidate and os.path.isdir(candidate):
            package = os.path.join(candidate, "package.json")
            try:
                with open(package, "r", encoding="utf-8") as handle:
                    version = json.load(handle).get("version", "")
            except (OSError, ValueError):
                version = ""
            if version.startswith("5.") or version.startswith("4."):
                return candidate
    return None


def _regex_fallback(path):
    violations = []
    with open(path, "r", encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            stripped = line.strip()
            if stripped.startswith("//") or stripped.startswith("*") or stripped.startswith("/*"):
                continue
            if "=>" in line and "'=>'" not in line and '"=>"' not in line:
                violations.append((path, number, "arrow-function (regex)"))
            if re.search(r"\bclass\s+[A-Za-z_$][\w$]*\s*(extends|\{)", line):
                violations.append((path, number, "class (regex)"))
    return violations


def check_js_files(files):
    node = shutil.which("node")
    typescript = _find_typescript()
    if not files:
        return [], "no files"
    if node is None or typescript is None:
        violations = []
        for path in files:
            violations.extend(_regex_fallback(path))
        return violations, "regex fallback (node/typescript 5.x not found)"
    process = subprocess.run([node, "-e", JS_CHECKER, typescript], input=json.dumps(files),
                             capture_output=True, text=True, check=False)
    if process.returncode != 0:
        return [("<node>", 0, "checker failed: " + process.stderr.strip()[:400])], "typescript ast"
    report = json.loads(process.stdout or "[]")
    return [(item["file"], item["pos"], item["rule"]) for item in report], "typescript ast"


# =============================================================================
# ENTRY POINT
# =============================================================================

def main(argv):
    root = argv[1] if len(argv) > 1 else ROOT
    py_files = python_sources(root)
    js_files = js_sources(root)
    violations = []
    for path in py_files:
        violations.extend(check_python_file(path))
    js_violations, js_mode = check_js_files(js_files)
    violations.extend(js_violations)
    print("style gate: {} python files, {} javascript files ({})".format(len(py_files), len(js_files), js_mode))
    for path, line, rule in violations:
        print("  VIOLATION {}:{} {}".format(os.path.relpath(str(path), root), line, rule))
    if violations:
        print("style gate FAILED with {} violation(s)".format(len(violations)))
        return 1
    print("style gate OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
