#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# tools/build_release.py

"""Build the distributable ZIP of Automation Frontend Control.

What it is:
    Packs the project into ``automation_frontend_control_v<version>.zip`` with a
    ``SHA256SUMS`` manifest of every packed file, excluding secrets, caches,
    virtual environments and runtime data.

Why it is needed:
    Releases must be reproducible and free of private keys or local state;
    the manifest lets operators verify the archive after download.

How it works:
    ``python3 tools/build_release.py [--out dist]`` walks the project root,
    applies the exclusion rules, writes the ZIP (deterministic order, fixed
    timestamps) plus ``<zip>.sha256`` and prints a summary.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import argparse
import hashlib
import os
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXCLUDED_DIRS = {".venv", "__pycache__", "node_modules", ".git", "data", "dist", ".pytest_cache"}
EXCLUDED_SUFFIXES = (".pyc", ".pyo", ".key", ".srl", ".log", ".tmp")
EXCLUDED_FILES = {".DS_Store", "afc_state_snapshot.json"}
KEEP_EMPTY_DIRS = ("cfg/certs/control_web", "cfg/certs/wss", "cfg/certs/upstream", "data")


# =============================================================================
# PACKING
# =============================================================================

def _version():
    try:
        with open(os.path.join(ROOT, "VERSION"), "r", encoding="utf-8") as handle:
            return handle.read().strip().split()[0]
    except OSError:
        return "0.0.0"


def _included(relative):
    parts = relative.split("/")
    if any(part in EXCLUDED_DIRS for part in parts[:-1]):
        return False
    name = parts[-1]
    if name in EXCLUDED_FILES or name.endswith(EXCLUDED_SUFFIXES):
        return False
    if relative.startswith("cfg/certs/") and name.endswith((".crt", ".pem")):
        return False  # generated/lab certificates never ship
    return True


def collect_files():
    files = []
    for base, directories, names in os.walk(ROOT):
        directories[:] = sorted(d for d in directories if d not in EXCLUDED_DIRS)
        for name in sorted(names):
            path = os.path.join(base, name)
            relative = os.path.relpath(path, ROOT).replace(os.sep, "/")
            if _included(relative):
                files.append((relative, path))
    return files


def build(out_dir):
    version = _version()
    prefix = "automation_frontend_control_v{}".format(version.replace(".", "").rjust(4, "0"))
    os.makedirs(out_dir, exist_ok=True)
    zip_path = os.path.join(out_dir, prefix + ".zip")
    files = collect_files()
    manifest = []
    fixed_time = (2026, 8, 23, 0, 0, 0)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for relative, path in files:
            with open(path, "rb") as handle:
                data = handle.read()
            digest = hashlib.sha256(data).hexdigest()
            manifest.append("{}  {}".format(digest, relative))
            info = zipfile.ZipInfo(prefix + "/" + relative, date_time=fixed_time)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o755 if relative.endswith(".sh") or relative in ("afc.py",) else 0o644) << 16
            archive.writestr(info, data)
        for folder in KEEP_EMPTY_DIRS:
            info = zipfile.ZipInfo(prefix + "/" + folder + "/", date_time=fixed_time)
            info.external_attr = (0o755 << 16) | 0x10
            archive.writestr(info, b"")
        info = zipfile.ZipInfo(prefix + "/SHA256SUMS", date_time=fixed_time)
        archive.writestr(info, "\n".join(manifest) + "\n")
    with open(zip_path, "rb") as handle:
        zip_digest = hashlib.sha256(handle.read()).hexdigest()
    with open(zip_path + ".sha256", "w", encoding="utf-8") as handle:
        handle.write("{}  {}\n".format(zip_digest, os.path.basename(zip_path)))
    return {"zip": zip_path, "sha256": zip_digest, "files": len(files), "bytes": os.path.getsize(zip_path),
            "version": version, "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def main(argv):
    parser = argparse.ArgumentParser(description="Build the AFC release archive")
    parser.add_argument("--out", default=os.path.join(ROOT, "dist"))
    args = parser.parse_args(argv[1:])
    result = build(args.out)
    print("release: {zip}\nfiles: {files}  size: {bytes} bytes  sha256: {sha256}".format(**result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
