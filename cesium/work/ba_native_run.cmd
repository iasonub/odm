@echo off
setlocal
set ODMDONTSETPYCACHE=1
set PYTHONDONTWRITEBYTECODE=1
set PYTHONUTF8=1
call D:\opendronemap\odm_win\win32env.bat
if errorlevel 1 exit /b 2
cd /d D:\opendronemap\cesium
python work\ba_native_benchmark.py --openblas-threads %1 --output work\ba_native_%1.json
exit /b %ERRORLEVEL%
