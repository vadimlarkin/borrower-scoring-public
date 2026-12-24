#!/usr/bin/env python3
"""Build a reproducible ZIP of the verified borrower-scoring skill."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import stat
import tomllib
import zipfile

from build_skill import ROOT, SKILL, digest, files_under, main as build_skill


def package(output: Path) -> None:
    if build_skill(["--check"]):
        raise SystemExit("Skill differs from the canonical snapshot")
    manifest = json.loads((SKILL / "MANIFEST.json").read_text())
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    version = manifest["version"]
    if version != project["version"]:
        raise SystemExit("Project and skill versions differ")

    files = files_under(SKILL)
    output.mkdir(parents=True, exist_ok=True)
    archive = output / f"borrower-scoring-{version}.zip"
    checksums = output / "SHA256SUMS"
    if archive.exists() or checksums.exists():
        raise SystemExit("Release package already exists at the requested destination")
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_STORED) as bundle:
        for name, file in sorted(files.items()):
            info = zipfile.ZipInfo(f"borrower-scoring/{name}")
            info.create_system = 3
            mode = 0o755 if file.stat().st_mode & 0o111 else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            bundle.writestr(info, file.read_bytes())
    with checksums.open("x", encoding="ascii", newline="\n") as sums:
        sums.write(f"{digest(archive.read_bytes())}  {archive.name}\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    package(parser.parse_args().output)
