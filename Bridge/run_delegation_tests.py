#!/usr/bin/env python3
"""Run the Jarvis delegation test suite. Provider and voice checks are opt-ins."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import subprocess
import sys


BRIDGE = Path(__file__).resolve().parent
ROOT = BRIDGE.parent
WEBSITE = ROOT / "Website"
RUNTIME = Path.home() / "Library/Application Support/Jarvis/Bridge"


def check_deployment() -> None:
    if not (RUNTIME / ".venv/bin/python").is_file():
        raise RuntimeError("Missing deployed Family reader Python environment")
    for source, installed in (
        (BRIDGE / "jarvis_voice_bridge.py", RUNTIME / "jarvis_voice_bridge.py"),
        *((p, RUNTIME / p.relative_to(ROOT / "Shared")) for p in (ROOT / "Shared/voice").rglob("*")
          if p.suffix in {".py", ".json", ".md"} and p.name != "README.md"),
        *((WEBSITE / "public" / name, RUNTIME / "web" / name)
          for name in ("index.html", "app.js", "manifest.webmanifest")),
        (ROOT / "Shared/calendar_today.py", RUNTIME / "calendar_today.py"),
        *tuple((source, RUNTIME / source.relative_to(ROOT / "Shared"))
               for source in (ROOT / "Shared/readers/calendar").iterdir() if source.is_file()),
    ):
        if not installed.is_file():
            raise RuntimeError(f"Missing deployed file: {installed}")
        digest = lambda path: hashlib.sha256(path.read_bytes()).digest()
        if digest(source) != digest(installed):
            raise RuntimeError(f"Deployed file differs from source: {installed}")


def gate(label: str, command: list[str], cwd: Path = BRIDGE) -> bool:
    print(f"\n[{label}]", flush=True)
    outcome = subprocess.run(command, cwd=cwd, check=False)
    print(f"[{label}: {'PASS' if outcome.returncode == 0 else 'FAIL'}]", flush=True)
    return outcome.returncode == 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", action="store_true", help="Real Responses model choice, no tool execution")
    parser.add_argument("--repeat", type=int, default=1, help="Provider repeats, 1–10")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--voice", action="store_true", help="Real website/WebRTC read-only voice smoke")
    scope.add_argument("--bridge-only", action="store_true", help="Test a standalone Bridge artifact without Website")
    parser.add_argument("--case", help="Named case for --provider or --voice")
    args = parser.parse_args()
    if args.case and not (args.provider or args.voice):
        parser.error("--case requires --provider or --voice")
    if not 1 <= args.repeat <= 10:
        parser.error("--repeat must be between 1 and 10")

    gates = [
        ("bridge, calendar, ledger and trace", [sys.executable, "-m", "unittest", "discover", "-s", "Bridge", "-p", "test_*.py", "-q"], ROOT),
        ("Family cache and date rules", [sys.executable, "-m", "unittest", "discover", "-s", "Shared", "-p", "test_*.py", "-q"], ROOT),
    ]
    if not args.bridge_only:
        gates.append(("browser Responses event loop", ["node", "test_web_responses.js"], WEBSITE))
    if args.provider:
        command = [sys.executable, "probe_model_choice.py", "--repeat", str(args.repeat)]
        if args.case:
            command += ["--case", args.case]
        gates.append(("real Responses tool choice", command, BRIDGE))
    if args.voice:
        try:
            check_deployment()
        except RuntimeError as error:
            print(f"[deployed source: FAIL] {error}", file=sys.stderr)
            return 1
        gates.append(("real website voice and tool", ["node", "live_voice_smoke.js", args.case or "family_today"], WEBSITE))

    results = [(label, gate(label, command, cwd)) for label, command, cwd in gates]
    print("\n" + " | ".join(f"{name}: {'PASS' if ok else 'FAIL'}" for name, ok in results))
    return 0 if all(ok for _, ok in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
