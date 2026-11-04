@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

set SERVICE_NAME=bda-onboarding-portal
set MAIN_SERVICE=bda-doc-agent
set REGION=asia-northeast3
set PROJECT_ID=turing-outrider-509407-d7

set MAIN_URL=https://bda-doc-agent-uaxyhrgyia-du.a.run.app
for /f "delims=" %%i in ('gcloud run services describe %MAIN_SERVICE% --project %PROJECT_ID% --region %REGION% --format="value(status.url)" 2^>nul') do (
    if not "%%i"=="" set MAIN_URL=%%i
)

echo ====================================================================
echo Deploying Onboarding Portal (%SERVICE_NAME%) from onboarding_service/
echo   Project        : %PROJECT_ID% (%REGION%)
echo   Main Agent URL : %MAIN_URL%
echo ====================================================================
call gcloud run deploy %SERVICE_NAME% ^
  --source . ^
  --project %PROJECT_ID% ^
  --region %REGION% ^
  --platform managed ^
  --allow-unauthenticated ^
  --memory 512Mi ^
  --cpu 1 ^
  --timeout 300 ^
  --set-env-vars "MAIN_AGENT_URL=%MAIN_URL%,MAIN_AGENT_PUBLIC_URL=%MAIN_URL%"

if %ERRORLEVEL% neq 0 (
    echo [ERROR] Onboarding Portal deployment failed.
    exit /b %ERRORLEVEL%
)

for /f "delims=" %%i in ('gcloud run services describe %SERVICE_NAME% --project %PROJECT_ID% --region %REGION% --format="value(status.url)"') do set ONBOARDING_URL=%%i
echo.
echo [SUCCESS] Onboarding Portal Deployed: %ONBOARDING_URL%

echo.
echo [Cleanup] Keeping only the latest 2 Cloud Run revisions for %SERVICE_NAME%...
for /f "skip=2 delims=" %%r in ('gcloud run revisions list --service=%SERVICE_NAME% --project=%PROJECT_ID% --region=%REGION% --sort-by="~metadata.creationTimestamp" --format="value(metadata.name)"') do (
    echo   Deleting old revision: %%r
    call gcloud run revisions delete %%r --project=%PROJECT_ID% --region=%REGION% --quiet
)

echo [Cleanup] Keeping only the latest 2 Artifact Registry images for %SERVICE_NAME%...
set IMAGE_REPO=%REGION%-docker.pkg.dev/%PROJECT_ID%/cloud-run-source-deploy/%SERVICE_NAME%
for /f "skip=2 delims=" %%d in ('gcloud artifacts docker images list %IMAGE_REPO% --sort-by="~UPDATE_TIME" --format="value(version)" 2^>nul') do (
    echo   Deleting old container image: %IMAGE_REPO%@%%d
    call gcloud artifacts docker images delete "%IMAGE_REPO%@%%d" --delete-tags --quiet
)
echo [Cleanup] Done.

