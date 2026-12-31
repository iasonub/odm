@echo off
setlocal
set ODMDONTSETPYCACHE=1
set PYTHONDONTWRITEBYTECODE=1
set PYTHONUTF8=1
call D:\opendronemap\odm_win\win32env.bat
if errorlevel 1 exit /b 2
cd /d D:\opendronemap\cesium
python tools\ba_offline.py --session scale_fix674_20261113 --calibrate --output docs\ba_offline_674.json
exit /b %ERRORLEVEL%
