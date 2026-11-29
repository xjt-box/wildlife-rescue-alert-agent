@echo off
setlocal
pushd "%~dp0outputs\rescue-agent-local" || exit /b 1
set "RESCUE_MODEL_MODE=mock"
where py >nul 2>&1
if errorlevel 1 goto use_python
py -3.12 -c "import sys" >nul 2>&1
if errorlevel 1 goto use_python
py -3.12 -B -X utf8 learning_hub.py --choose
goto done
:use_python
where python >nul 2>&1
if errorlevel 1 goto missing
python -B -X utf8 learning_hub.py --choose
goto done
:missing
echo Python 3.12 is required. Install it and add Python to PATH.
cmd /d /c exit 9009
:done
set "DEMO_EXIT=%ERRORLEVEL%"
popd
if not "%DEMO_EXIT%"=="0" pause
exit /b %DEMO_EXIT%
