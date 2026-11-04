@echo off
setlocal
cd /d "%~dp0"

echo ====================================================================
echo [Step 1/2] Deploying main_agent_service (bda-doc-agent)
echo ====================================================================
call "%~dp0main_agent_service\deploy_cloudrun.bat"
if %ERRORLEVEL% neq 0 exit /b %ERRORLEVEL%

echo.
echo ====================================================================
echo [Step 2/2] Deploying onboarding_service (bda-onboarding-portal)
echo ====================================================================
call "%~dp0onboarding_service\deploy_cloudrun.bat"
if %ERRORLEVEL% neq 0 exit /b %ERRORLEVEL%

echo.
echo ====================================================================
echo [SUCCESS] Both services deployed to Cloud Run!
echo ====================================================================
