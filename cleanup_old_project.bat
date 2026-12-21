@echo off
cd /d "%~dp0"
python "%~dp0cleanup_old_project.py"
exit /b %ERRORLEVEL%