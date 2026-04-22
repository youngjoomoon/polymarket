@echo off
REM ASCII-only batch wrapper. %~dp0 resolves to this file's dir at runtime,
REM so Korean path chars never appear in the source.

"C:\Python_projects\roop-unleashed-main\installer\installer_files\env\python.exe" "%~dp0daily_paper.py"
exit /b 0
