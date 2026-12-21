@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

set OLD_PROJECT_ID=turing-outrider-509407-d7
set OLD_ACCOUNT=yb021.kwon@nexthi.xyz
set REGION=asia-northeast3
set ZONE=asia-northeast3-a

if not defined CLEANUP_MODE set CLEANUP_MODE=ALL

echo ====================================================================
echo [Cleanup] Old GCP Project Fast Cleanup (%CLEANUP_MODE% mode)
echo   Target Project : %OLD_PROJECT_ID% (%REGION%)
echo   Target Account : %OLD_ACCOUNT%
echo ====================================================================

if /I "%CLEANUP_MODE%"=="ALL" (
    echo.
    echo [Step 1/6] Deleting Compute Engine VM instances (--async)...
    for /f "tokens=1,2" %%v in ('gcloud compute instances list --project=%OLD_PROJECT_ID% --account=%OLD_ACCOUNT% --format="value(name,zone)" 2^>nul') do (
        if not "%%v"=="" (
            echo   Deleting VM instance: %%v [zone: %%w]
            call gcloud compute instances delete %%v --zone=%%w --project=%OLD_PROJECT_ID% --account=%OLD_ACCOUNT% --delete-disks=all --async --quiet
        )
    )

    echo.
    echo [Step 2/6] Deleting BigQuery datasets...
    python -c "import subprocess, httpx; tok=subprocess.check_output('gcloud.cmd auth print-access-token --account=%OLD_ACCOUNT%',shell=True,text=True).strip(); h={'Authorization':f'Bearer {tok}'}; r=httpx.get('https://bigquery.googleapis.com/bigquery/v2/projects/%OLD_PROJECT_ID%/datasets',headers=h,timeout=15); ds=r.json().get('datasets',[]); [print('  Deleting BigQuery dataset:',d['datasetReference']['datasetId']) or httpx.delete(f\"https://bigquery.googleapis.com/bigquery/v2/projects/%OLD_PROJECT_ID%/datasets/{d['datasetReference']['datasetId']}?deleteContents=true\",headers=h,timeout=15) for d in ds]"

    echo.
    echo [Step 3/6] Deleting ALL Cloud Run services (--async)...
    for /f "tokens=1,2" %%s in ('gcloud run services list --project=%OLD_PROJECT_ID% --account=%OLD_ACCOUNT% --format="value(metadata.name,region)" 2^>nul') do (
        if not "%%s"=="" (
            echo   Deleting Cloud Run service: %%s [region: %%t]
            call gcloud run services delete %%s --region=%%t --project=%OLD_PROJECT_ID% --account=%OLD_ACCOUNT% --async --quiet
        )
    )

    echo.
    echo [Step 4/6] Deleting Artifact Registry repository (--async)...
    call gcloud artifacts repositories delete cloud-run-source-deploy --location=%REGION% --project=%OLD_PROJECT_ID% --account=%OLD_ACCOUNT% --async --quiet 2>nul

    echo.
    echo [Step 5/6] Deleting Firestore composite indexes and (default) database...
    for /f "delims=" %%i in ('gcloud firestore indexes composite list --project=%OLD_PROJECT_ID% --account=%OLD_ACCOUNT% --format="value(name)" 2^>nul') do (
        if not "%%i"=="" (
            echo   Deleting Firestore composite index: %%i
            call gcloud firestore indexes composite delete "%%i" --project=%OLD_PROJECT_ID% --account=%OLD_ACCOUNT% --quiet 2>nul
        )
    )
    call gcloud firestore databases update --database="(default)" --no-delete-protection --project=%OLD_PROJECT_ID% --account=%OLD_ACCOUNT% --quiet 2>nul
    call gcloud firestore databases delete --database="(default)" --project=%OLD_PROJECT_ID% --account=%OLD_ACCOUNT% --quiet

    echo.
    echo [Step 6/6] Deleting GCS buckets...
    for /f "delims=" %%b in ('gcloud storage buckets list --project=%OLD_PROJECT_ID% --account=%OLD_ACCOUNT% --format="value(storage_url)" 2^>nul') do (
        if not "%%b"=="" (
            echo   Deleting GCS bucket: %%b
            call gcloud storage rm -r "%%b" --project=%OLD_PROJECT_ID% --account=%OLD_ACCOUNT% --quiet
        )
    )
) else (
    echo.
    echo [Step 1/4] [BDA_ONLY] Deleting BDA Cloud Run services (--async)...
    for %%s in (bda-doc-agent bda-onboarding-portal) do (
        echo   Deleting Cloud Run service: %%s
        call gcloud run services delete %%s --region=%REGION% --project=%OLD_PROJECT_ID% --account=%OLD_ACCOUNT% --async --quiet 2>nul
    )

    echo.
    echo [Step 2/4] [BDA_ONLY] Deleting BDA Artifact Registry packages (--async)...
    for %%s in (bda-doc-agent bda-onboarding-portal) do (
        echo   Deleting Artifact Registry package: cloud-run-source-deploy/%%s
        call gcloud artifacts packages delete %%s --repository=cloud-run-source-deploy --location=%REGION% --project=%OLD_PROJECT_ID% --account=%OLD_ACCOUNT% --async --quiet 2>nul
    )

    echo.
    echo [Step 3/4] [BDA_ONLY] Deleting Firestore vector indexes for 'slack_embeddings'...
    for /f "delims=" %%i in ('gcloud firestore indexes composite list --project=%OLD_PROJECT_ID% --account=%OLD_ACCOUNT% --filter="name:collectionGroups/slack_embeddings/indexes/" --format="value(name)" 2^>nul') do (
        if not "%%i"=="" (
            echo   Deleting Firestore composite index: %%i
            call gcloud firestore indexes composite delete "%%i" --project=%OLD_PROJECT_ID% --account=%OLD_ACCOUNT% --quiet 2>nul
        )
    )

    echo.
    echo [Step 4/4] [BDA_ONLY] Deleting Firestore 'slack_embeddings' collection...
    call gcloud firestore bulk-delete --collection-ids=slack_embeddings --database="(default)" --project=%OLD_PROJECT_ID% --account=%OLD_ACCOUNT% --quiet
)

echo.
echo ====================================================================
echo [SUCCESS] Old project (%OLD_PROJECT_ID%) cleanup (%CLEANUP_MODE%) triggered!
echo ====================================================================