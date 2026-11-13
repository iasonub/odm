@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "LIVE_APP_DIR=%~dp0"
if not defined ODM_ROOT set "ODM_ROOT=%~dp0..\odm_win"
rem Parse a root override before loading that installation's environment.
set "LIVE_ORIGINAL_ARGS=%*"
:parse
if "%~1"=="" goto activate
if /I "%~1"=="--odm-root" (
    if "%~2"=="" goto invalid
    set "ODM_ROOT=%~2"
    shift
)
shift
goto parse
:activate
if not exist "%ODM_ROOT%\opendm\context.py" goto invalid
if not exist "%ODM_ROOT%\win32env.bat" goto invalid
rem Prevent OpenSfM imports writing bytecode inside the ODM installation.
set "ODMDONTSETPYCACHE=1"
set "PYTHONPYCACHEPREFIX=%LIVE_APP_DIR%work\pycache"
call "%ODM_ROOT%\win32env.bat"
if errorlevel 1 exit /b 2
set "PYTHONPATH=%ODM_ROOT%;%LIVE_APP_DIR%;%PYTHONPATH%"
set "PYTHONUTF8=1"
cd /d "%LIVE_APP_DIR%"
python -X utf8 -m realtime.live_mosaic --odm-root "%ODM_ROOT%" %LIVE_ORIGINAL_ARGS%
exit /b %ERRORLEVEL%
:invalid
echo [ERROR] ODM_ROOT is missing or incomplete: "%ODM_ROOT%"
echo Install ODM, set ODM_ROOT, or pass --odm-root. Do not use system Python.
exit /b 2
