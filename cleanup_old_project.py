import os
import sys
import asyncio
import subprocess
import urllib.parse
import httpx

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

OLD_PROJECT_ID = os.getenv("OLD_PROJECT_ID", "turing-outrider-509407-d7").strip()
OLD_ACCOUNT = os.getenv("OLD_ACCOUNT", "yb021.kwon@nexthi.xyz").strip()
REGION = os.getenv("REGION", "asia-northeast3").strip()
CLEANUP_MODE = os.getenv("CLEANUP_MODE", "ALL").strip().upper()
DRY_RUN = os.getenv("DRY_RUN", "").strip().lower() in ("1", "true", "yes", "echo")


def get_token() -> str:
    cmd = f"gcloud.cmd auth print-access-token --account={OLD_ACCOUNT}" if os.name == "nt" else f"gcloud auth print-access-token --account={OLD_ACCOUNT}"
    return subprocess.check_output(cmd, shell=True, text=True, timeout=20).strip()


async def delete_vms(client: httpx.AsyncClient, headers: dict):
    print("[Step 1/6] Checking Compute Engine VMs...")
    url = f"https://compute.googleapis.com/compute/v1/projects/{OLD_PROJECT_ID}/aggregated/instances"
    r = await client.get(url, headers=headers)
    if r.status_code != 200:
        print(f"  Skipped (HTTP {r.status_code})")
        return
    items = r.json().get("items", {})
    tasks = []
    for zone_key, zdata in items.items():
        for inst in zdata.get("instances", []):
            name = inst["name"]
            zone = inst["zone"].split("/")[-1]
            print(f"  Deleting VM: {name} (zone: {zone})")
            if not DRY_RUN:
                del_url = f"https://compute.googleapis.com/compute/v1/projects/{OLD_PROJECT_ID}/zones/{zone}/instances/{name}"
                tasks.append(client.delete(del_url, headers=headers))
    if not tasks and not DRY_RUN:
        print("  (No VMs found)")
    elif tasks:
        resps = await asyncio.gather(*tasks, return_exceptions=True)
        for resp in resps:
            if isinstance(resp, httpx.Response):
                print(f"    -> HTTP {resp.status_code}")


async def delete_bigquery(client: httpx.AsyncClient, headers: dict):
    print("[Step 2/6] Checking BigQuery datasets...")
    url = f"https://bigquery.googleapis.com/bigquery/v2/projects/{OLD_PROJECT_ID}/datasets"
    r = await client.get(url, headers=headers)
    if r.status_code != 200:
        print(f"  Skipped (HTTP {r.status_code})")
        return
    datasets = r.json().get("datasets", [])
    if not datasets:
        print("  (No BigQuery datasets found)")
        return
    tasks = []
    for d in datasets:
        ds_id = d["datasetReference"]["datasetId"]
        print(f"  Deleting BigQuery dataset: {ds_id}")
        if not DRY_RUN:
            tasks.append(client.delete(f"{url}/{ds_id}?deleteContents=true", headers=headers))
    if tasks:
        resps = await asyncio.gather(*tasks, return_exceptions=True)
        for resp in resps:
            if isinstance(resp, httpx.Response):
                print(f"    -> HTTP {resp.status_code}")


async def delete_cloud_run(client: httpx.AsyncClient, headers: dict, bda_only: bool = False):
    print(f"[Step 3/6] Checking Cloud Run services ({'BDA_ONLY' if bda_only else 'ALL'})...")
    url = f"https://run.googleapis.com/v2/projects/{OLD_PROJECT_ID}/locations/{REGION}/services"
    r = await client.get(url, headers=headers)
    if r.status_code != 200:
        print(f"  Skipped (HTTP {r.status_code})")
        return
    services = r.json().get("services", [])
    target_names = {"bda-doc-agent", "bda-onboarding-portal"}
    tasks = []
    found = 0
    for svc in services:
        full_name = svc["name"]
        short_name = full_name.split("/")[-1]
        if bda_only and short_name not in target_names:
            continue
        found += 1
        print(f"  Deleting Cloud Run service: {short_name}")
        if not DRY_RUN:
            tasks.append(client.delete(f"https://run.googleapis.com/v2/{full_name}", headers=headers))
    if found == 0:
        print("  (No matching Cloud Run services found)")
    elif tasks:
        resps = await asyncio.gather(*tasks, return_exceptions=True)
        for resp in resps:
            if isinstance(resp, httpx.Response):
                print(f"    -> HTTP {resp.status_code}")


async def delete_artifact_registry(client: httpx.AsyncClient, headers: dict, bda_only: bool = False):
    print(f"[Step 4/6] Checking Artifact Registry ({'BDA_ONLY' if bda_only else 'ALL'})...")
    repo_base = f"https://artifactregistry.googleapis.com/v1/projects/{OLD_PROJECT_ID}/locations/{REGION}/repositories/cloud-run-source-deploy"
    if bda_only:
        tasks = []
        for pkg in ("bda-doc-agent", "bda-onboarding-portal"):
            print(f"  Deleting Artifact Registry package: {pkg}")
            if not DRY_RUN:
                tasks.append(client.delete(f"{repo_base}/packages/{pkg}", headers=headers))
        if tasks:
            resps = await asyncio.gather(*tasks, return_exceptions=True)
            for resp in resps:
                if isinstance(resp, httpx.Response):
                    print(f"    -> HTTP {resp.status_code}")
    else:
        r = await client.get(repo_base, headers=headers)
        if r.status_code == 404:
            print("  (Repository already deleted)")
            return
        print("  Deleting Artifact Registry repository: cloud-run-source-deploy")
        if not DRY_RUN:
            dr = await client.delete(repo_base, headers=headers)
            print(f"    -> HTTP {dr.status_code}")


async def delete_firestore(client: httpx.AsyncClient, headers: dict, bda_only: bool = False):
    print(f"[Step 5/6] Checking Firestore ({'BDA_ONLY' if bda_only else 'ALL'})...")
    db_url = f"https://firestore.googleapis.com/v1/projects/{OLD_PROJECT_ID}/databases/(default)"
    r = await client.get(db_url, headers=headers)
    if r.status_code == 404:
        print("  (Firestore database already deleted)")
        return
    if r.status_code != 200:
        print(f"  Skipped (HTTP {r.status_code})")
        return

    # Delete composite indexes first
    idx_url = f"{db_url}/collectionGroups/-/indexes"
    ir = await client.get(idx_url, headers=headers)
    if ir.status_code == 200:
        idxs = ir.json().get("indexes", [])
        idx_tasks = []
        for idx in idxs:
            iname = idx.get("name", "")
            if bda_only and "/collectionGroups/slack_embeddings/" not in iname:
                continue
            print(f"  Deleting Firestore index: {iname.split('/')[-1]}")
            if not DRY_RUN:
                idx_tasks.append(client.delete(f"https://firestore.googleapis.com/v1/{iname}", headers=headers))
        if idx_tasks:
            await asyncio.gather(*idx_tasks, return_exceptions=True)

    if bda_only:
        print("  Triggering server-side bulkDelete for 'slack_embeddings'...")
        if not DRY_RUN:
            br = await client.post(f"{db_url}:bulkDeleteDocuments", headers=headers, json={"collectionIds": ["slack_embeddings"]})
            print(f"    -> HTTP {br.status_code}")
    else:
        print("  Deleting Firestore (default) database...")
        if not DRY_RUN:
            dr = await client.delete(db_url, headers=headers)
            print(f"    -> HTTP {dr.status_code}")


async def delete_gcs_buckets(client: httpx.AsyncClient, headers: dict, bda_only: bool = False):
    print(f"[Step 6/6] Checking GCS buckets ({'BDA_ONLY' if bda_only else 'ALL'})...")
    url = f"https://storage.googleapis.com/storage/v1/b?project={OLD_PROJECT_ID}"
    r = await client.get(url, headers=headers)
    if r.status_code != 200:
        print(f"  Skipped (HTTP {r.status_code})")
        return
    buckets = r.json().get("items", [])
    if bda_only:
        buckets = [b for b in buckets if b["name"] == f"{OLD_PROJECT_ID}-migration"]
    if not buckets:
        print("  (No matching GCS buckets found)")
        return
    for b in buckets:
        bname = b["name"]
        print(f"  Deleting GCS bucket (and objects): gs://{bname}")
        if DRY_RUN:
            continue
        # Delete objects inside bucket in parallel pages
        page_token = None
        while True:
            params = {"maxResults": 200}
            if page_token:
                params["pageToken"] = page_token
            lr = await client.get(f"https://storage.googleapis.com/storage/v1/b/{bname}/o", headers=headers, params=params)
            if lr.status_code != 200:
                break
            objs = lr.json().get("items", [])
            if objs:
                await asyncio.gather(
                    *[client.delete(f"https://storage.googleapis.com/storage/v1/b/{bname}/o/{urllib.parse.quote(o['name'], safe='')}", headers=headers) for o in objs],
                    return_exceptions=True,
                )
            page_token = lr.json().get("nextPageToken")
            if not page_token:
                break
        dr = await client.delete(f"https://storage.googleapis.com/storage/v1/b/{bname}", headers=headers)
        print(f"    -> Bucket delete HTTP {dr.status_code}")


async def main():
    print("=" * 68)
    print(f"[Fast Cleanup] Project: {OLD_PROJECT_ID} ({REGION}) | Mode: {CLEANUP_MODE}" + (" [DRY_RUN]" if DRY_RUN else ""))
    print(f"               Account: {OLD_ACCOUNT}")
    print("=" * 68)
    token = get_token()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    bda_only = (CLEANUP_MODE == "BDA_ONLY")

    async with httpx.AsyncClient(timeout=25.0) as client:
        tasks = [
            delete_cloud_run(client, headers, bda_only=bda_only),
            delete_artifact_registry(client, headers, bda_only=bda_only),
            delete_firestore(client, headers, bda_only=bda_only),
            delete_gcs_buckets(client, headers, bda_only=bda_only),
        ]
        if not bda_only:
            tasks.insert(0, delete_vms(client, headers))
            tasks.insert(1, delete_bigquery(client, headers))
        await asyncio.gather(*tasks)

    print("=" * 68)
    print(f"[SUCCESS] Fast parallel cleanup ({CLEANUP_MODE}) completed!")
    print("=" * 68)


if __name__ == "__main__":
    asyncio.run(main())
