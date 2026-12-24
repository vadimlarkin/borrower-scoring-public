#!/usr/bin/env python3
"""Локальные проверки без внешних запросов."""
import compileall
from pathlib import Path
import os
import subprocess
import sys

root = Path(__file__).resolve().parents[1]
env = {**os.environ, "PYTHONPATH": str(root / "src")}
if subprocess.call([sys.executable, str(root / 'scripts/build_skill.py'), '--check'], cwd=root, env=env):
    raise SystemExit(1)
if not compileall.compile_dir(root / "src", quiet=1):
    raise SystemExit(1)
raise SystemExit(subprocess.call([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"], cwd=root, env=env))
