@echo off
cd /d "%~dp0"
where ffmpeg >nul 2>nul || (echo Install FFmpeg and add it to PATH. See README.md. & pause & exit /b 1)
where ffprobe >nul 2>nul || (echo ffprobe missing from PATH. & pause & exit /b 1)
if not exist ".venv\Scripts\python.exe" (
  py -3.12 -m venv .venv
  if errorlevel 1 python -m venv .venv
)
if not exist ".venv\Scripts\python.exe" (echo Could not create Python environment. & pause & exit /b 1)
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (echo Dependency installation failed. & pause & exit /b 1)
".venv\Scripts\python.exe" app.py
pause
