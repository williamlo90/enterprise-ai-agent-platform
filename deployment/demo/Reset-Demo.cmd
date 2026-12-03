@echo off
pushd "%~dp0..\.."
"backend\.venv\Scripts\python.exe" deployment\demo\reset.py
if errorlevel 1 echo Reset belum selesai. Minta bantuan melalui chat ini.
popd
pause
