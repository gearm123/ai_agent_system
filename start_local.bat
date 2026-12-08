@echo off
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"

if not exist "%PY%" (
    echo Creating .venv ...
    py -3.12 -m venv .venv || python -m venv .venv
)
if not exist "%PY%" (
    echo STOPPED: could not create .venv. Install Python 3.12 from python.org and run this again.
    goto end
)
"%PY%" -c "import fastapi, uvicorn, sqlalchemy, alembic, aiosqlite, pydantic_settings, google.genai" >nul 2>&1
if errorlevel 1 (
    echo Installing requirements, this takes a few minutes ...
    "%PY%" -m pip install -r requirements.txt || goto failed
)

"%PY%" -m scripts.local_start || goto end
echo Updating the database ...
"%PY%" -m alembic upgrade head || goto failed

start "bot_system web" cmd /k "%PY% -m uvicorn app.main:app --host 127.0.0.1 --port 8000"
start "bot_system worker" cmd /k "%PY% -m app.worker"

echo.
echo Running at http://127.0.0.1:8000   (the app: http://127.0.0.1:8000/app)
echo To stop: close the "bot_system web" and "bot_system worker" windows.
goto end

:failed
echo.
echo STOPPED: the step above failed. Nothing was started.

:end
echo.
pause
