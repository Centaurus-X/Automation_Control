#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# test/run_tests.py

"""Functional test runner for the AFC test suite (no classes, no pytest needed).

What it is:
    Discovers ``test/test_*.py`` modules, runs every ``test_*`` function
    (synchronous or coroutine) and prints a compact report.

Why it is needed:
    The project rules forbid classes, so ``unittest.TestCase`` is out; the
    modules stay plain functions which pytest can run too (``pytest test/``).

How it works:
    ``python3 test/run_tests.py [pattern]`` imports each module, collects
    callables whose name starts with ``test_`` in definition order, runs them
    with a per-test timeout and exits 1 on any failure.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import asyncio
import importlib
import inspect
import os
import sys
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TEST_TIMEOUT_S = 120.0


# =============================================================================
# DISCOVERY + EXECUTION
# =============================================================================

def discover(pattern):
    names = []
    for name in sorted(os.listdir(os.path.join(ROOT, "test"))):
        if name.startswith("test_") and name.endswith(".py") and (not pattern or pattern in name):
            names.append(name[:-3])
    return names


def collect(module):
    tests = []
    for name, value in vars(module).items():
        if name.startswith("test_") and callable(value):
            tests.append((name, value))
    tests.sort(key=_definition_line)
    return tests


def _definition_line(item):
    try:
        return inspect.getsourcelines(item[1])[1]
    except (OSError, TypeError):
        return 0


def run_one(function):
    if asyncio.iscoroutinefunction(function):
        return asyncio.run(asyncio.wait_for(function(), timeout=TEST_TIMEOUT_S))
    return function()


def main(argv):
    pattern = argv[1] if len(argv) > 1 else ""
    modules = discover(pattern)
    total = 0
    failures = []
    started = time.monotonic()
    for module_name in modules:
        try:
            module = importlib.import_module("test." + module_name)
        except Exception:
            failures.append((module_name, "<import>", traceback.format_exc()))
            print("FAIL  {} (import)".format(module_name))
            continue
        for name, function in collect(module):
            total += 1
            begun = time.monotonic()
            try:
                run_one(function)
                print("ok    {}.{} ({:.2f}s)".format(module_name, name, time.monotonic() - begun))
            except Exception:
                failures.append((module_name, name, traceback.format_exc()))
                print("FAIL  {}.{} ({:.2f}s)".format(module_name, name, time.monotonic() - begun))
    print("")
    for module_name, name, text in failures:
        print("=" * 78)
        print("FAILED {}.{}".format(module_name, name))
        print(text)
    print("{} tests, {} failed, {:.1f}s".format(total, len(failures), time.monotonic() - started))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
