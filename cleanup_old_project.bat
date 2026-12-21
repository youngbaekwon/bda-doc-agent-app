@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

set OLD_PROJECT_ID=turing-outrider-509407-d7
set OLD_ACCOUNT=yb021.kwon@nexthi.xyz
set REGION=asia-northeast3
set ZONE=asia-northeast3-a

REM ====================================================================
REM CLEANUP_MODE 설정:
REM   ALL      : 이전 프로젝트의 모든 리소스 정리
REM              (VM, BigQuery, Cloud Run 4종, Firestore 전체 DB, Artifact Registry, GCS 버킷)
REM   BDA_ONLY : BDA 에이전트 관련 리소스만 선택 정리
REM              (Cloud Run 2종, slack_embeddings 컬렉션/인덱스, BDA 컨테이너 이미지)
REM ====================================================================
if not defined CLEANUP_MODE set CLEANUP_MODE=ALL

echo ====================================================================
echo [Cleanup] Old GCP Project Resource ^& Data Cleanup (%CLEANUP_MODE% mode)
echo   Target Project : %OLD_PROJECT_ID% (%REGION%)
echo   Target Account : %OLD_ACCOUNT%
echo ====================================================================

REM 현재 활성 계정 및 프로젝트를 백업하여 작업 완료 후 원복
for /f "delims=" %%a in ('gcloud config get-value account 2^>nul') do set ORIG_ACCOUNT=%%a
for /f "delims=" %%p in ('gcloud config get-value project 2^>nul') do set ORIG_PROJECT=%%p

echo.
echo [Step 0/6] Switching gcloud context to %OLD_ACCOUNT% (%OLD_PROJECT_ID%)...
call gcloud config set account %OLD_ACCOUNT% --quiet
call gcloud config set project %OLD_PROJECT_ID% --quiet

if /I "%CLEANUP_MODE%"=="ALL" (
    echo.
    echo [Step 1/6] Deleting Compute Engine VM instances (e.g. tomcat-vuln-test-vm)...
    for /f "tokens=1,2" %%v in ('gcloud compute instances list --project=%OLD_PROJECT_ID% --format="value(name,zone)" 2^>nul') do (
        if not "%%v"=="" (
            echo   Deleting VM instance: %%v ^(zone: %%w^)
            call gcloud compute instances delete %%v --zone=%%w --project=%OLD_PROJECT_ID% --delete-disks=all --quiet
        )
    )

    echo.
    echo [Step 2/6] Deleting BigQuery datasets (e.g. scouter_metrics)...
    python -c "import subprocess, httpx; tok=subprocess.check_output('gcloud.cmd auth print-access-token',shell=True,text=True).strip(); h={'Authorization':f'Bearer {tok}'}; r=httpx.get('https://bigquery.googleapis.com/bigquery/v2/projects/%OLD_PROJECT_ID%/datasets',headers=h); ds=r.json().get('datasets',[]); [print('  Deleting BigQuery dataset:',d['datasetReference']['datasetId']) or httpx.delete(f\"https://bigquery.googleapis.com/bigquery/v2/projects/%OLD_PROJECT_ID%/datasets/{d['datasetReference']['datasetId']}?deleteContents=true\",headers=h) for d in ds]"

    echo.
    echo [Step 3/6] Deleting ALL Cloud Run services (bda-doc-agent, bda-onboarding-portal, math-exec-app, mock-exam-app)...
    for /f "tokens=1,2" %%s in ('gcloud run services list --project=%OLD_PROJECT_ID% --format="value(metadata.name,region)" 2^>nul') do (
        if not "%%s"=="" (
            echo   Deleting Cloud Run service: %%s ^(region: %%t^)
            call gcloud run services delete %%s --region=%%t --project=%OLD_PROJECT_ID% --quiet
        )
    )

    echo.
    echo [Step 4/6] Deleting Artifact Registry repository (cloud-run-source-deploy)...
    call gcloud artifacts repositories delete cloud-run-source-deploy --location=%REGION% --project=%OLD_PROJECT_ID% --quiet 2>nul

    echo.
    echo [Step 5/6] Deleting Firestore composite indexes and entire (default) database...
    for /f "delims=" %%i in ('gcloud firestore indexes composite list --project=%OLD_PROJECT_ID% --format="value(name)" 2^>nul') do (
        if not "%%i"=="" (
            echo   Deleting Firestore composite index: %%i
            call gcloud firestore indexes composite delete "%%i" --project=%OLD_PROJECT_ID% --quiet 2>nul
        )
    )
    call gcloud firestore databases update --database="(default)" --no-delete-protection --project=%OLD_PROJECT_ID% --quiet 2>nul
    call gcloud firestore databases delete --database="(default)" --project=%OLD_PROJECT_ID% --quiet

    echo.
    echo [Step 6/6] Deleting GCS buckets (e.g. run-sources-%OLD_PROJECT_ID%-%REGION%)...
    for /f "delims=" %%b in ('gcloud storage buckets list --project=%OLD_PROJECT_ID% --format="value(storage_url)" 2^>nul') do (
        if not "%%b"=="" (
            echo   Deleting GCS bucket: %%b
            call gcloud storage rm -r "%%b" --project=%OLD_PROJECT_ID% --quiet
        )
    )
) else (
    echo.
    echo [Step 1/6] [BDA_ONLY] Skipping Compute Engine VM ^& BigQuery deletion...
    echo.
    echo [Step 2/6] [BDA_ONLY] Deleting BDA Cloud Run services (bda-doc-agent, bda-onboarding-portal)...
    for %%s in (bda-doc-agent bda-onboarding-portal) do (
        echo   Deleting Cloud Run service: %%s
        call gcloud run services delete %%s --region=%REGION% --project=%OLD_PROJECT_ID% --quiet 2>nul
    )

    echo.
    echo [Step 3/6] [BDA_ONLY] Deleting BDA Artifact Registry packages...
    for %%s in (bda-doc-agent bda-onboarding-portal) do (
        echo   Deleting Artifact Registry package: cloud-run-source-deploy/%%s
        call gcloud artifacts packages delete %%s --repository=cloud-run-source-deploy --location=%REGION% --project=%OLD_PROJECT_ID% --quiet 2>nul
    )

    echo.
    echo [Step 4/6] [BDA_ONLY] Deleting Firestore vector indexes for 'slack_embeddings'...
    for /f "delims=" %%i in ('gcloud firestore indexes composite list --project=%OLD_PROJECT_ID% --filter="name:collectionGroups/slack_embeddings/indexes/" --format="value(name)" 2^>nul') do (
        if not "%%i"=="" (
            echo   Deleting Firestore composite index: %%i
            call gcloud firestore indexes composite delete "%%i" --project=%OLD_PROJECT_ID% --quiet 2>nul
        )
    )

    echo.
    echo [Step 5/6] [BDA_ONLY] Deleting Firestore 'slack_embeddings' collection (57,137 docs)...
    call gcloud firestore bulk-delete --collection-ids=slack_embeddings --database="(default)" --project=%OLD_PROJECT_ID% --quiet
    if !ERRORLEVEL! neq 0 (
        python -c "import subprocess; from google.cloud import firestore; from google.oauth2.credentials import Credentials; tok=subprocess.check_output('gcloud.cmd auth print-access-token',shell=True,text=True).strip(); db=firestore.Client(project='%OLD_PROJECT_ID%',credentials=Credentials(tok)); col=db.collection('slack_embeddings'); deleted=0; exec('while True:\n docs=list(col.select([]).limit(450).stream())\n if not docs: break\n b=db.batch()\n for d in docs: b.delete(d.reference)\n b.commit(); deleted+=len(docs); print(f\"  Deleted {deleted} docs...\")')"
    )

    echo.
    echo [Step 6/6] [BDA_ONLY] Cleaning up temporary migration GCS bucket (if any)...
    call gcloud storage rm -r "gs://%OLD_PROJECT_ID%-migration" --project=%OLD_PROJECT_ID% --quiet 2>nul
)

echo.
echo [Restore] Restoring active gcloud context to %ORIG_ACCOUNT% (%ORIG_PROJECT%)...
if not "%ORIG_ACCOUNT%"=="" call gcloud config set account %ORIG_ACCOUNT% --quiet
if not "%ORIG_PROJECT%"=="" call gcloud config set project %ORIG_PROJECT% --quiet

echo.
echo ====================================================================
echo [SUCCESS] Old project (%OLD_PROJECT_ID%) cleanup (%CLEANUP_MODE%) completed!
echo ====================================================================
