#!/usr/bin/env python3
"""Run all non-actuating Echo regressions, including delayed completion lifecycle.

No production state/runtime credentials or network services are required. The
fixtures replace Gateway, provider and household sources; real ledger/spool/job
control runs solely in temporary directories.
"""
import os, pathlib, subprocess, sys
ROOT=pathlib.Path(__file__).resolve().parent

def main():
    commands=[
        [sys.executable,'-m','unittest','discover','-s',str(ROOT),'-p','test_*.py','-v'],
        ['node',str(ROOT/'test_relay_automation.js')],
    ]
    failures=0
    for command in commands:
        result=subprocess.run(command,cwd=ROOT,check=False,env={**os.environ,'JARVIS_FAST_TOOLS_CONFIG':'off'})
        failures+=result.returncode!=0
    return 1 if failures else 0

if __name__=='__main__':raise SystemExit(main())
