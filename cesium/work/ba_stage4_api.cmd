@echo off
setlocal
set ODMDONTSETPYCACHE=1
set PYTHONDONTWRITEBYTECODE=1
set PYTHONUTF8=1
call D:\opendronemap\odm_win\win32env.bat
if errorlevel 1 exit /b 2
set PYTHONPATH=D:\opendronemap\odm_win;D:\opendronemap\cesium;%PYTHONPATH%
cd /d D:\opendronemap\cesium
python -m unittest realtime.tests.test_opensfm_coordinates -v
exit /b %ERRORLEVEL%
