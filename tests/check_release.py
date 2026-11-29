#!/usr/bin/env python3
"""Release gate: one version everywhere, and a changelog entry for it.

    python3 tests/check_release.py           consistency check (every CI run)
    python3 tests/check_release.py v15.0.0   also: the tag matches, and the
                                             release notes go to stdout

Exits non-zero with a reason on stderr, so CI fails before anything ships.
"""
import os
import re
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

SOURCES = {
    "scripts/adbconnect.sh": r'^readonly VERSION="([^"]+)"',
    "tray/adbtray.py": r'^__version__ = "([^"]+)"',
    "scripts/adbconnect.ps1 (header)": r"Windows CLI\s+v(\S+)",
    "scripts/adbconnect.ps1 (help)": r"^ADB Wireless Manager v(\S+) \(Windows\)",
}


def read(rel):
    path = rel.split(" ")[0]
    with open(os.path.join(ROOT, path), encoding="utf-8") as f:
        return f.read()


def versions():
    found = {}
    for rel, pattern in SOURCES.items():
        m = re.search(pattern, read(rel), re.M)
        found[rel] = m.group(1) if m else None
    return found


def changelog_section(version, text=None):
    """Body of the '## <version>' section, or None."""
    text = read("CHANGELOG.md") if text is None else text
    m = re.search(r"^## " + re.escape(version) + r"\b[^\n]*\n(.*?)(?=^## |\Z)",
                  text, re.M | re.S)
    return m.group(1).strip() if m else None


def check(tag=None):
    """List of problems; empty when the release may ship."""
    problems = []
    found = versions()
    missing = [k for k, v in found.items() if not v]
    if missing:
        problems.append("no version found in: " + ", ".join(missing))
    distinct = {v for v in found.values() if v}
    if len(distinct) > 1:
        problems.append("versions disagree: " + ", ".join(
            f"{k}={v}" for k, v in found.items()))
    version = next(iter(distinct)) if len(distinct) == 1 else None
    if version and not changelog_section(version):
        problems.append(f"CHANGELOG.md has no '## {version}' section")
    if tag is not None and version and tag.lstrip("v") != version:
        problems.append(f"tag {tag} does not match version {version}")
    return problems, version


def main(argv):
    tag = argv[1] if len(argv) > 1 else None
    problems, version = check(tag)
    for p in problems:
        print(f"::error::{p}", file=sys.stderr)
    if problems:
        return 1
    if tag is not None:
        print(changelog_section(version))
    else:
        print(f"version {version}: consistent, changelog entry present",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
