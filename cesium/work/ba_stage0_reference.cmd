@echo off
setlocal
set ODMDONTSETPYCACHE=1
set PYTHONDONTWRITEBYTECODE=1
set PYTHONUTF8=1
call D:\opendronemap\odm_win\win32env.bat
if errorlevel 1 exit /b 2
cd /d D:\opendronemap\cesium\realtime_ba_reference
python -c "import sys,numpy; print('Python:',sys.executable); print('NumPy:',numpy.__version__)"
if errorlevel 1 exit /b 2
python -m unittest discover -s realtime/tests -t .
exit /b %ERRORLEVEL%
