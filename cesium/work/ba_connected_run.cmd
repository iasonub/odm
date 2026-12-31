@echo off
setlocal
set ODMDONTSETPYCACHE=1
set PYTHONDONTWRITEBYTECODE=1
set PYTHONUTF8=1
call D:\opendronemap\odm_win\win32env.bat
if errorlevel 1 exit /b 2
cd /d D:\opendronemap\cesium
python work\ba_connected_diagnostics.py --session ba674_final_20261114 --profile --output work\ba_connected_diagnostics.json
exit /b %ERRORLEVEL%
