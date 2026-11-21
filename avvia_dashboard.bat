@echo off
rem Avvia la dashboard locale con l'ambiente virtuale del progetto (.venv).
rem Chiude prima l'eventuale dashboard gia' aperta sulla stessa porta, cosi' si parte
rem sempre dal codice aggiornato. Apre il browser da solo su http://127.0.0.1:8765
rem (chiudi la finestra per fermarla). Accetta gli stessi argomenti di main.py.
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Ambiente .venv non trovato in "%~dp0".
    echo Crealo prima con: python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\stop_dashboard.ps1" %*

".venv\Scripts\python.exe" main.py %*
if errorlevel 1 pause
