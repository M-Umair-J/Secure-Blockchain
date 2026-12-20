@echo off
rem Starts the demo on this computer. Options: --lan (phones can join), --reset (new ledger)
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo First start: installing packages...
  python -m venv .venv && .venv\Scripts\python.exe -m pip install --no-cache-dir -q -r requirements.txt
)
.venv\Scripts\python.exe run_demo.py %*
pause
