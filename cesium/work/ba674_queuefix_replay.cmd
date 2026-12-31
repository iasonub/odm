@echo off
setlocal
set ODMDONTSETPYCACHE=1
set PYTHONDONTWRITEBYTECODE=1
set PYTHONUTF8=1
call D:\opendronemap\odm_win\win32env.bat
if errorlevel 1 exit /b 2
set PYTHONPATH=D:\opendronemap\odm_win;D:\opendronemap\cesium;%PYTHONPATH%
cd /d D:\opendronemap\cesium
python tools\replay.py --src D:\yancheng_compressed\wz_flight2 --dst D:\opendronemap\cesium\work\ba674_queuefix_input --rate 1 --run-live --session ba674_queuefix_20261114 --port 8081 --odm-root D:\opendronemap\odm_win
exit /b %ERRORLEVEL%
