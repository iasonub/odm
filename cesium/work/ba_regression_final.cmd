@echo off
setlocal
set ODMDONTSETPYCACHE=1
set PYTHONDONTWRITEBYTECODE=1
set PYTHONUTF8=1
call D:\opendronemap\odm_win\win32env.bat
if errorlevel 1 exit /b 2
set PYTHONPATH=D:\opendronemap\odm_win;D:\opendronemap\cesium;%PYTHONPATH%
set PATH=%PATH%;D:\software\git\Git\cmd;%SystemRoot%\System32
cd /d D:\opendronemap\cesium
python -m unittest discover -s realtime/tests -v
exit /b %ERRORLEVEL%
