@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

set SERVICE_NAME=bda-doc-agent
if not defined REGION set REGION=asia-northeast3
if not defined PROJECT_ID set PROJECT_ID=engaged-talon-518322-n0

set OUTLINE_API_KEY_VAL=ol_api_hT59gdzGKOfZuPVnHHgdHX9eS8l2eRPlDs7oDt
set OUTLINE_API_URL_VAL=https://docs.opsman.kr/api
set OUTLINE_VERIFY_SSL_VAL=true
set OUTLINE_READ_ONLY_VAL=true
set FIRESTORE_PROJECT_ID_VAL=
set FIRESTORE_COLLECTION_VAL=slack_embeddings
set VERTEX_GEMINI_API_KEY_VAL=

if exist ".env" (
    for /f "usebackq tokens=1,* delims==" %%A in (".env") do (
        set "K=%%A"
        set "V=%%B"
        if not "!K:~0,1!"=="#" (
            if "!K!"=="GOOGLE_CLOUD_PROJECT" if not "!V!"=="" set "PROJECT_ID=!V!"
            if "!K!"=="OUTLINE_API_KEY" set "OUTLINE_API_KEY_VAL=!V!"
            if "!K!"=="OUTLINE_API_URL" set "OUTLINE_API_URL_VAL=!V!"
            if "!K!"=="OUTLINE_VERIFY_SSL" set "OUTLINE_VERIFY_SSL_VAL=!V!"
            if "!K!"=="OUTLINE_READ_ONLY" set "OUTLINE_READ_ONLY_VAL=!V!"
            if "!K!"=="FIRESTORE_PROJECT_ID" if not "!V!"=="" set "FIRESTORE_PROJECT_ID_VAL=!V!"
            if "!K!"=="FIRESTORE_COLLECTION" set "FIRESTORE_COLLECTION_VAL=!V!"
            if "!K!"=="VERTEX_GEMINI_API_KEY" set "VERTEX_GEMINI_API_KEY_VAL=!V!"
        )
    )
)
if "%FIRESTORE_PROJECT_ID_VAL%"=="" set "FIRESTORE_PROJECT_ID_VAL=%PROJECT_ID%"

echo ====================================================================
echo Deploying Main BDA Agent (%SERVICE_NAME%) from main_agent_service/
echo   Project: %PROJECT_ID% (%REGION%)
echo ====================================================================
call gcloud run deploy %SERVICE_NAME% ^
  --source . ^
  --project %PROJECT_ID% ^
  --region %REGION% ^
  --platform managed ^
  --allow-unauthenticated ^
  --no-invoker-iam-check ^
  --memory 1Gi ^
  --cpu 1 ^
  --timeout 300 ^
  --set-env-vars "GOOGLE_CLOUD_PROJECT=%PROJECT_ID%,FIRESTORE_PROJECT_ID=%FIRESTORE_PROJECT_ID_VAL%,FIRESTORE_COLLECTION=%FIRESTORE_COLLECTION_VAL%,OUTLINE_API_URL=%OUTLINE_API_URL_VAL%,OUTLINE_API_KEY=%OUTLINE_API_KEY_VAL%,OUTLINE_VERIFY_SSL=%OUTLINE_VERIFY_SSL_VAL%,OUTLINE_READ_ONLY=%OUTLINE_READ_ONLY_VAL%,VERTEX_GEMINI_API_KEY=%VERTEX_GEMINI_API_KEY_VAL%"

if %ERRORLEVEL% neq 0 (
    echo [ERROR] Main BDA Agent deployment failed.
    exit /b %ERRORLEVEL%
)

for /f "delims=" %%i in ('gcloud run services describe %SERVICE_NAME% --project %PROJECT_ID% --region %REGION% --format="value(status.url)"') do set MAIN_URL=%%i
echo.
echo [SUCCESS] Main BDA Agent Deployed: %MAIN_URL%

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

