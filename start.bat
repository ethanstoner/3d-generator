@echo off
cd /d "%~dp0"
set PY=python
if exist venv\Scripts\python.exe set PY=venv\Scripts\python.exe
%PY% -m uvicorn backend.main:app --host 0.0.0.0 --port 8080 --reload
