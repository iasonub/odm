@echo off
setlocal
set ODMDONTSETPYCACHE=1
set PYTHONDONTWRITEBYTECODE=1
set PYTHONUTF8=1
call D:\opendronemap\odm_win\win32env.bat
if errorlevel 1 exit /b 2
set PYTHONPATH=D:\opendronemap\odm_win;D:\opendronemap\cesium;%PYTHONPATH%
cd /d D:\opendronemap\cesium
python tools\validate_geometry.py --session ba674_20261114 --output docs\ba674_initial_validation.json > work\ba674_initial_validation.log
python work\ba674_diagnostics.py --session ba674_20261114 --output docs\ba674_initial_diagnostics.json > work\ba674_initial_diagnostics.log
exit /b %ERRORLEVEL%
