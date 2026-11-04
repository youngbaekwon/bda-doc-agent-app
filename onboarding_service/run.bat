@echo off
chcp 65001 > nul
cd /d "%~dp0"
echo ====================================================================
echo [BDA Onboarding Portal Service] 로컬 단독 실행 (Port 8001)
echo ====================================================================
python run.py
pause
