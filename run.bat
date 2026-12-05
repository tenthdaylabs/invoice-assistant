@echo off
rem Start the invoice assistant: creates .venv on first run, installs requirements, starts the app.
cd /d "%~dp0"
if not exist .venv (
  py -3 -m venv .venv 2>nul || python -m venv .venv
)
.venv\Scripts\python -m pip install --quiet --upgrade pip
.venv\Scripts\python -m pip install --quiet -r requirements.txt
if "%PORT%"=="" set PORT=8000
echo Invoice assistant: open http://127.0.0.1:%PORT%  (Ctrl+C to stop)
.venv\Scripts\python -m uvicorn --factory app.main:create_app --host 127.0.0.1 --port %PORT%
