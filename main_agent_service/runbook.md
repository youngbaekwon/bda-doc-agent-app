# 📘 BDA 통합 운영 에이전트 & 신규 인력 온보딩 포털 — 종합 운영 및 타 GCP 프로젝트 이관 런북 (Runbook)

> **최종 갱신일:** 2026-12-14 (v2.5 — AI 에이전트 자율 이관 Playbook 및 데이터 무손실 이관 이중 경로 반영)  
> **관련 설계 문서:** 시스템 상세 아키텍처, 컴포넌트 책임, API 명세는 **[`DESIGN_DOCUMENT.md`](./DESIGN_DOCUMENT.md)**를 참조하세요.

---

## 🤖 0. AI 에이전트 자율 이관 실행 지침 (AI Agent Autonomous Migration Playbook)

> **다음 프로젝트에서 이관 작업을 수행하는 AI 에이전트에게:**  
> 사용자가 *"런북을 보고 신규 프로젝트로 서비스(데이터 포함)를 이관·배포해줘"*라고 요청하면, 추가 질문으로 시간을 끌지 말고 아래 체크리스트와 **Step 1 ~ Step 6**을 순서대로 실행하여 이관과 검증을 완수하세요.

### 0.1 이관 전 확인 변수 (4개)
1. **`OLD_PROJECT_ID` (원본 프로젝트):** 기본값 `turing-outrider-509407-d7` (Firestore `slack_embeddings` **57,137건** 보유)
2. **`NEW_PROJECT_ID` (신규 대상 프로젝트):** 사용자에게 전달받거나 `gcloud config get-value project`로 확인
3. **`REGION` (배포 및 DB 리전):** 기본값 `asia-northeast3` (서울)
4. **`OUTLINE_API_KEY`:** 기존 `main_agent_service/.env` 또는 `main_agent_service/deploy_cloudrun.bat`의 키 그대로 승계 (별도 변경 요청이 없는 한 동일 위키 `https://docs.opsman.kr/api` 바라봄)

### 0.2 데이터 이관 경로 자동 선택 기준 (Step 2)
* **경로 A (GCS 네이티브 Export/Import — 약 2~3분 소요, 최우선 시도):** 현재 `gcloud` 계정이 `OLD_PROJECT_ID`와 `NEW_PROJECT_ID` 양쪽에 접근 가능하고, 조직 정책(Domain Restricted Sharing)이 크로스 프로젝트 GCS IAM 바인딩을 차단하지 않을 때 사용합니다.
  * *주의:* 원본 프로젝트에는 타 앱 컬렉션(`mock_exam_*`)도 존재하므로 반드시 **`--collection-ids=slack_embeddings`** 옵션을 지정해야 합니다.
* **경로 B (로컬 JSONL 무과금 벡터 덤프 & 배치 복원 — 계정/조직 분리 시 100% 성공 보장):** `OLD_PROJECT_ID`와 `NEW_PROJECT_ID`의 Google 계정이 다르거나 조직 정책으로 GCS 교차 권한 부여가 거부(`FAILED_PRECONDITION` / `PERMISSION_DENIED`)될 때 즉시 **Step 2.3-B** 파이썬 스크립트로 전환하세요. 768차원 `embedding` 벡터 배열까지 로컬 파일로 그대로 덤프·복원하므로 Vertex AI 재임베딩 비용이 0원입니다.

---

## 🏗️ 1. 시스템 아키텍처 및 최신 코드 구조

### 1.1 2-Service 상호 동작 아키텍처
본 시스템은 역할과 접근 대상에 따라 **완전히 분리된 2개의 독립 Cloud Run 서비스**로 구성되며, HTTP REST API로 실시간 연동됩니다.

```mermaid
flowchart LR
    subgraph Users["사용자 그룹"]
        U1["신규 투입 인력 (다중 사용자)<br/>URL만으로 즉시 접속"]
        U2["운영 엔지니어 / 관리자<br/>작업계획서 생성 · AI 모델 설정"]
    end

    subgraph Onboarding["1. 온보딩 포털 서비스 (onboarding_service)"]
        OB_UI["React 온보딩 가이드북 UI<br/>(DQA · DHS · SCOUTER · 공통)"]
        OB_BFF["FastAPI BFF 서버<br/>(Port 8001 / bda-onboarding-portal)"]
        OB_UI --> OB_BFF
    end

    subgraph MainAgent["2. 메인 BDA Agent 서비스 (main_agent_service)"]
        MA_UI["메인 Agent 웹 UI<br/>(작업계획서 · Q&A · AI 설정)"]
        MA_API["Supervisor Orchestrator<br/>(Port 8000 / bda-doc-agent)"]
        ROUTER["Hybrid Intent Analyzer<br/>(Fast-Path + gemini-3.5-flash-lite)"]
        SUB["4대 전문 SubAgents<br/>(QA / WorkPlan / History / Onboarding)"]
        EXCEL["openpyxl 표준 작업계획서 생성기<br/>(standard_work_plan_template.xlsx)"]
        MA_UI --> MA_API
        MA_API --> ROUTER
        ROUTER --> SUB
        SUB --> EXCEL
    end

    subgraph External["사내 지식베이스 & GCP AI 인프라"]
        OUTLINE["사내 Outline 위키 API<br/>(docs.opsman.kr)"]
        FS["Google Cloud Firestore (Native)<br/>(slack_embeddings · 57,137건 · 768차원 벡터)"]
        GEMINI["Vertex AI (locations/global)<br/>Gemini 4 (Hydrogen/Argon/Carbon)<br/>+ 3.5 Flash Lite + text-embedding-004"]
    end

    U1 --> OB_UI
    U2 --> MA_UI
    OB_BFF -- "HTTP REST 프록시<br/>(/api/onboarding/*, /api/chat)" --> MA_API
    ROUTER --> GEMINI
    SUB --> OUTLINE
    SUB --> FS
    SUB --> GEMINI
```

### 1.2 전체 디렉터리 구조
두 서비스는 코드 의존성 없이 각각 독립된 `Dockerfile`, `requirements.txt`, `deploy_cloudrun.bat`을 보유합니다.

```text
bda_doc_agent_app/
├── deploy_cloudrun.bat                        # 루트 통합 배포 스크립트 (두 서비스 순차 배포 + 최근 2개 빌드 유지)
├── runbook.md                                 # 종합 운영 및 타 프로젝트 이관 런북 (본 문서)
├── DESIGN_DOCUMENT.md                         # 두 서비스 통합 아키텍처 및 상세 설계서
├── README.md                                  # 프로젝트 요약 안내서
│
├── main_agent_service/                        # [서비스 1] 메인 BDA 통합 운영 에이전트 (Port 8000 / bda-doc-agent)
│   ├── backend/
│   │   ├── main.py                            # FastAPI 엔드포인트 (/api/health, /api/chat, /api/onboarding/*, /api/ai-config 등)
│   │   ├── agent.py                           # DocumentGenAgent (Supervisor & 중앙 AI 모델/키 설정 관리)
│   │   ├── subagents/                         # 모듈화된 의도 분석기 및 4대 전문 서브에이전트 패키지
│   │   │   ├── intent_router.py               # 하이브리드 의도 분석기 (Fast-Path + gemini-3.5-flash-lite 맥락·방향·의미 확장)
│   │   │   ├── qa_subagent.py                 # 기술/운영 Q&A 서브에이전트 (Outline + Firestore + Google Search Grounding)
│   │   │   ├── workplan_subagent.py           # 사내 표준 작업계획서(.xlsx) 생성 서브에이전트
│   │   │   ├── history_subagent.py            # 작업계획서 목록 및 기간별 작업 내역 통합 요약 서브에이전트
│   │   │   └── onboarding_subagent.py         # 신규 투입 인력 온보딩/인수인계 브리핑 서브에이전트
│   │   ├── outline_client.py                  # 사내 Outline 위키 API 연동 (병렬 검색, 다중 과제 스코어링, 첨부 이미지 프록시)
│   │   ├── firestore_client.py                # Firestore 768차원 벡터 + 채널 하이브리드 검색 (의미 확장 + 다양성 균형)
│   │   ├── gemini_client.py                   # Gemini 4 (Vertex AI global) / 3.x / AI Studio 통합 호출기 (ADC OAuth & 키 지원)
│   │   ├── excel_generator.py                 # 사내 표준 작업계획서(.xlsx) 원본 서식 매핑 빌더
│   │   ├── ticket_repository.py               # 과거 작업계획서/티켓 참조 저장소
│   │   └── session_store.py                   # 멀티턴 대화 세션 및 실시간 작업 단계 로그 관리
│   ├── frontend/index.html                    # 메인 Agent 웹 UI (React 18 + Tailwind CSS, Gemini 4 모델 선택 지원)
│   ├── templates/                             # 사내 표준 작업계획서 엑셀 원본 템플릿 (standard_work_plan_template.xlsx)
│   ├── data/                                  # 중앙 AI 설정(server_ai_config.json) 및 세션 저장 폴더 (.gcloudignore 제외)
│   ├── Dockerfile / .dockerignore / .gcloudignore
│   ├── requirements.txt
│   ├── .env / .env.example
│   ├── run.py / run.bat
│   └── deploy_cloudrun.bat                    # 메인 Agent 단독 Cloud Run 배포 + 최근 2개 리비전/이미지 유지
│
└── onboarding_service/                        # [서비스 2] 신규 인력 온보딩 포털 (Port 8001 / bda-onboarding-portal)
    ├── main.py                                # 경량 FastAPI BFF 서버 (MAIN_AGENT_URL로 API 프록시)
    ├── frontend/index.html                    # 온보딩 가이드북 + 문서/다이어그램 뷰어 + AI 멘토 채팅 UI
    ├── Dockerfile / .dockerignore / .gcloudignore
    ├── requirements.txt
    ├── .env / .env.example
    ├── run.py / run.bat
    └── deploy_cloudrun.bat                    # 온보딩 포털 단독 Cloud Run 배포 + 최근 2개 리비전/이미지 유지
```

---

## 🚀 2. 타 GCP 프로젝트 이관(Migration) & 배포 완전 가이드 (Step 1 ~ Step 6)

기존 프로젝트(`OLD_PROJECT_ID=turing-outrider-509407-d7`)에서 신규 프로젝트(`NEW_PROJECT_ID`)로 서비스와 데이터를 모두 이관할 때 아래 6단계를 순서대로 실행합니다.  
모든 명령은 **Windows PowerShell**과 **Linux/macOS(Cloud Shell) Bash** 두 가지 버전을 함께 제공합니다.

---

### Step 1: 신규 GCP 프로젝트 필수 API 활성화 (9종)

Cloud Run 소스 빌드/배포, Firestore(Native + Vector), Vertex AI(Gemini 4 / 3.5 / Embedding), GCS 이관에 필요한 API를 모두 활성화합니다.

#### Windows PowerShell
```powershell
$NEW_PROJECT_ID = "your-new-gcp-project-id"
$REGION = "asia-northeast3"

gcloud config set project $NEW_PROJECT_ID

gcloud services enable `
  run.googleapis.com `
  cloudbuild.googleapis.com `
  artifactregistry.googleapis.com `
  firestore.googleapis.com `
  aiplatform.googleapis.com `
  storage.googleapis.com `
  cloudresourcemanager.googleapis.com `
  iam.googleapis.com `
  logging.googleapis.com `
  --project=$NEW_PROJECT_ID
```

#### Linux / Cloud Shell (Bash)
```bash
NEW_PROJECT_ID="your-new-gcp-project-id"
REGION="asia-northeast3"

gcloud config set project "${NEW_PROJECT_ID}"

gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  firestore.googleapis.com \
  aiplatform.googleapis.com \
  storage.googleapis.com \
  cloudresourcemanager.googleapis.com \
  iam.googleapis.com \
  logging.googleapis.com \
  --project="${NEW_PROJECT_ID}"
```

---

### Step 2: Firestore 데이터베이스 생성 · `slack_embeddings` 데이터(57,137건) 이관 · 벡터 인덱스 2종 생성

#### 2.1 신규 프로젝트 Firestore Native 모드 데이터베이스 생성 (서울 리전)

##### Windows PowerShell
```powershell
gcloud firestore databases create `
  --location=asia-northeast3 `
  --type=firestore-native `
  --project=$NEW_PROJECT_ID
```

##### Linux / Cloud Shell (Bash)
```bash
gcloud firestore databases create \
  --location=asia-northeast3 \
  --type=firestore-native \
  --project="${NEW_PROJECT_ID}"
```
*(이미 `(default)` 데이터베이스가 생성되어 있는 프로젝트라면 `ALREADY_EXISTS`가 출력되며 정상입니다.)*

---

#### 2.2 [경로 A] GCS 버킷 경유 네이티브 Export / Import (동일 계정·조직일 때 권장, 약 2~3분 소요)

> **주의:** 원본 프로젝트(`turing-outrider-509407-d7`)에는 다른 앱의 컬렉션(`mock_exam_*`)도 존재하므로 반드시 **`--collection-ids=slack_embeddings`**만 지정해 추출합니다. 또한 **양쪽 프로젝트의 Firestore Service Agent(`service-{PROJECT_NUM}@gcp-sa-firestore.iam.gserviceaccount.com`)**에 GCS 버킷 권한을 부여해야 합니다.

##### Windows PowerShell
```powershell
$OLD_PROJECT_ID = "turing-outrider-509407-d7"
$NEW_PROJECT_ID = "your-new-gcp-project-id"
$REGION = "asia-northeast3"
$MIGRATION_BUCKET = "gs://${NEW_PROJECT_ID}-firestore-migration"

# 1) 임시 이관용 GCS 버킷 생성
gcloud storage buckets create $MIGRATION_BUCKET `
  --project=$NEW_PROJECT_ID `
  --location=$REGION `
  --uniform-bucket-level-access

# 2) 양쪽 프로젝트 번호 조회 및 Firestore Service Agent 권한 부여
$OLD_NUM = (gcloud projects describe $OLD_PROJECT_ID --format="value(projectNumber)").Trim()
$NEW_NUM = (gcloud projects describe $NEW_PROJECT_ID --format="value(projectNumber)").Trim()

gcloud storage buckets add-iam-policy-binding $MIGRATION_BUCKET `
  --member="serviceAccount:service-${OLD_NUM}@gcp-sa-firestore.iam.gserviceaccount.com" `
  --role="roles/storage.objectAdmin"

gcloud storage buckets add-iam-policy-binding $MIGRATION_BUCKET `
  --member="serviceAccount:service-${NEW_NUM}@gcp-sa-firestore.iam.gserviceaccount.com" `
  --role="roles/storage.objectViewer"

# 3) 기존 프로젝트에서 slack_embeddings 컬렉션만 Export
gcloud firestore export "${MIGRATION_BUCKET}/slack_export" `
  --collection-ids=slack_embeddings `
  --project=$OLD_PROJECT_ID

# 4) 신규 프로젝트로 Import
gcloud firestore import "${MIGRATION_BUCKET}/slack_export" `
  --project=$NEW_PROJECT_ID
```

##### Linux / Cloud Shell (Bash)
```bash
OLD_PROJECT_ID="turing-outrider-509407-d7"
NEW_PROJECT_ID="your-new-gcp-project-id"
REGION="asia-northeast3"
MIGRATION_BUCKET="gs://${NEW_PROJECT_ID}-firestore-migration"

gcloud storage buckets create "${MIGRATION_BUCKET}" \
  --project="${NEW_PROJECT_ID}" \
  --location="${REGION}" \
  --uniform-bucket-level-access

OLD_NUM=$(gcloud projects describe "${OLD_PROJECT_ID}" --format="value(projectNumber)")
NEW_NUM=$(gcloud projects describe "${NEW_PROJECT_ID}" --format="value(projectNumber)")

gcloud storage buckets add-iam-policy-binding "${MIGRATION_BUCKET}" \
  --member="serviceAccount:service-${OLD_NUM}@gcp-sa-firestore.iam.gserviceaccount.com" \
  --role="roles/storage.objectAdmin"

gcloud storage buckets add-iam-policy-binding "${MIGRATION_BUCKET}" \
  --member="serviceAccount:service-${NEW_NUM}@gcp-sa-firestore.iam.gserviceaccount.com" \
  --role="roles/storage.objectViewer"

gcloud firestore export "${MIGRATION_BUCKET}/slack_export" \
  --collection-ids=slack_embeddings \
  --project="${OLD_PROJECT_ID}"

gcloud firestore import "${MIGRATION_BUCKET}/slack_export" \
  --project="${NEW_PROJECT_ID}"
```

---

#### 2.3 [경로 B] 계정·조직 분리 환경용 로컬 JSONL 무손실 백업 & 복원 (GCS 교차 권한 불가 시 대체 경로)

원본 프로젝트와 신규 프로젝트가 **서로 다른 Google 계정**에 있거나 기업 조직 정책(`constraints/iam.allowedPolicyMemberDomains`)으로 크로스 프로젝트 GCS 권한 부여가 차단된 경우, 아래 파이썬 스크립트로 **768차원 `embedding` 벡터까지 포함하여 로컬 파일(`slack_embeddings_backup.jsonl`)로 백업 후 신규 프로젝트에 그대로 복원**합니다 (재임베딩 API 비용 $0).

```powershell
# [1단계: 원본 프로젝트 인증 상태에서 로컬 파일로 전체 백업]
@'
import json, subprocess
from google.cloud import firestore
from google.oauth2.credentials import Credentials

OLD_PROJECT = "turing-outrider-509407-d7"
BACKUP_FILE = "slack_embeddings_backup.jsonl"

token = subprocess.check_output("gcloud.cmd auth print-access-token", shell=True, text=True).strip()
db = firestore.Client(project=OLD_PROJECT, credentials=Credentials(token))

count = 0
with open(BACKUP_FILE, "w", encoding="utf-8") as f:
    for doc in db.collection("slack_embeddings").stream():
        d = doc.to_dict()
        emb = d.get("embedding")
        vec_list = list(emb) if emb is not None else None
        rec = {
            "id": doc.id,
            "channel": d.get("channel", ""),
            "author": d.get("author", ""),
            "created_at": str(d.get("created_at", "")),
            "thread_ts": str(d.get("thread_ts", "")),
            "reply_count": int(d.get("reply_count") or 0),
            "summary": d.get("summary", ""),
            "text": d.get("text", ""),
            "dimension": int(d.get("dimension") or 768),
            "embedding": vec_list,
        }
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        count += 1
        if count % 2000 == 0:
            print(f"[EXPORT] {count} docs saved...")
print(f"[EXPORT DONE] Total {count} docs saved to {BACKUP_FILE}")
'@ | python -
```

```powershell
# [2단계: 신규 프로젝트 인증 상태에서 로컬 백업 파일을 신규 Firestore로 고속 배치 복원]
@'
import json, subprocess
from google.cloud import firestore
from google.cloud.firestore_v1.vector import Vector
from google.oauth2.credentials import Credentials

NEW_PROJECT = "your-new-gcp-project-id"
BACKUP_FILE = "slack_embeddings_backup.jsonl"

token = subprocess.check_output("gcloud.cmd auth print-access-token", shell=True, text=True).strip()
db = firestore.Client(project=NEW_PROJECT, credentials=Credentials(token))
col = db.collection("slack_embeddings")

batch = db.batch()
batch_cnt = 0
total = 0

with open(BACKUP_FILE, "r", encoding="utf-8") as f:
    for line in f:
        if not line.strip():
            continue
        rec = json.loads(line)
        doc_id = rec.pop("id")
        vec = rec.pop("embedding", None)
        if vec and len(vec) == 768:
            rec["embedding"] = Vector(vec)
        rec["updated_at"] = firestore.SERVER_TIMESTAMP
        batch.set(col.document(doc_id), rec, merge=True)
        batch_cnt += 1
        total += 1
        if batch_cnt >= 400:
            batch.commit()
            batch = db.batch()
            batch_cnt = 0
            if total % 2000 == 0:
                print(f"[IMPORT] {total} docs uploaded...")

if batch_cnt > 0:
    batch.commit()
print(f"[IMPORT DONE] Total {total} docs restored to {NEW_PROJECT}/slack_embeddings")
'@ | python -
```
> *복원 완료 후에는 로컬 임시 백업 파일(`slack_embeddings_backup.jsonl`)을 삭제하세요.*

---

#### 2.4 Firestore 768차원 벡터 인덱스 2종 생성 (필수)

원본 프로젝트(`turing-outrider-509407-d7`)와 동일하게 **① 전체 컬렉션 768차원 벡터 인덱스**와 **② `channel` 필터 결합 복합 벡터 인덱스** 2종을 모두 생성합니다.

##### Windows PowerShell (Windows `cmd.exe` 따옴표 파싱 충돌을 방지하는 Firestore Admin REST API 방식 권장)
```powershell
@'
import subprocess, httpx
NEW_PROJECT = "your-new-gcp-project-id"
token = subprocess.check_output("gcloud.cmd auth print-access-token", shell=True, text=True).strip()
idx_url = f"https://firestore.googleapis.com/v1/projects/{NEW_PROJECT}/databases/(default)/collectionGroups/slack_embeddings/indexes"
headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

for idx_body in [
    {"queryScope": "COLLECTION", "fields": [{"fieldPath": "embedding", "vectorConfig": {"dimension": 768, "flat": {}}}]},
    {"queryScope": "COLLECTION", "fields": [{"fieldPath": "channel", "order": "ASCENDING"}, {"fieldPath": "embedding", "vectorConfig": {"dimension": 768, "flat": {}}}]},
]:
    r = httpx.post(idx_url, headers=headers, json=idx_body, timeout=20.0)
    print("Index create status:", r.status_code, r.text[:160])
'@ | python -

# 인덱스 상태 확인 (STATE가 READY가 될 때까지 대기)
gcloud firestore indexes composite list --project=$NEW_PROJECT_ID
```

##### Linux / Cloud Shell (Bash)
```bash
NEW_PROJECT_ID="your-new-gcp-project-id"

gcloud firestore indexes composite create \
  --project="${NEW_PROJECT_ID}" \
  --collection-group=slack_embeddings \
  --query-scope=COLLECTION \
  --field-config=field-path=embedding,vector-config='{"dimension":"768","flat": "{}"}'

gcloud firestore indexes composite create \
  --project="${NEW_PROJECT_ID}" \
  --collection-group=slack_embeddings \
  --query-scope=COLLECTION \
  --field-config=field-path=channel,order=ASCENDING \
  --field-config=field-path=embedding,vector-config='{"dimension":"768","flat": "{}"}'

gcloud firestore indexes composite list --project="${NEW_PROJECT_ID}"
```
> **참고:** 인덱스 빌드가 진행 중(`CREATING`)인 동안에도 `FirestoreClient`는 자동으로 채널 하이브리드 검색 모드로 무중단 폴백합니다.

---

### Step 3: Cloud Run 런타임 및 소스 빌드 IAM 권한 설정 (가장 중요)

> **⚠️ 실운영 장애 예방 필수 체크:**  
> 신규 GCP 프로젝트에서 Cloud Run 런타임 서비스 계정에 **`roles/datastore.viewer`**(또는 `roles/datastore.user`) 권한이 빠져 있으면, 배포는 성공하더라도 런타임에서 **`403 Missing or insufficient permissions`** 오류가 발생하며 **사내 슬랙 검색 결과가 0건**으로 반환됩니다. 반드시 아래 권한을 부여한 뒤 배포하세요.

#### 3.1 필수 IAM 역할 요약

| 대상 서비스 계정 | 부여 역할 (IAM Role) | 용도 | 필수 여부 |
| :--- | :--- | :--- | :--- |
| Cloud Run 런타임 SA (`{PROJECT_NUM}-compute@developer.gserviceaccount.com` 또는 전용 SA) | **`roles/datastore.viewer`** *(쓰기 필요 시 `roles/datastore.user`)* | Firestore `slack_embeddings` 컬렉션 읽기 및 벡터 검색 | **필수** |
| Cloud Run 런타임 SA | **`roles/aiplatform.user`** | Vertex AI `locations/global` Gemini 4 / 3.5 Flash Lite 호출 및 `text-embedding-004` 임베딩 생성 (별도 API 키 없이 ADC OAuth 자동 인증) | **필수** |
| Cloud Build / 소스 배포 SA (`{PROJECT_NUM}-compute@...` 및 `{PROJECT_NUM}@cloudbuild.gserviceaccount.com`) | **`roles/run.builder`** | `gcloud run deploy --source .` 컨테이너 빌드 및 Cloud Run 배포 | **필수** |
| Cloud Build / 소스 배포 SA | **`roles/artifactregistry.writer`** | `cloud-run-source-deploy` Artifact Registry 이미지 Push/정리 | **필수** |
| Cloud Build / 소스 배포 SA | **`roles/logging.logWriter`** | Cloud Build 및 Cloud Run 로그 기록 | 권장 |

#### 3.2 IAM 권한 일괄 부여 명령어

##### Windows PowerShell
```powershell
$NEW_PROJECT_ID = "your-new-gcp-project-id"
$PROJECT_NUM = (gcloud projects describe $NEW_PROJECT_ID --format="value(projectNumber)").Trim()
$RUNTIME_SA = "${PROJECT_NUM}-compute@developer.gserviceaccount.com"
$CLOUDBUILD_SA = "${PROJECT_NUM}@cloudbuild.gserviceaccount.com"

# 1) Cloud Run 런타임 권한: Firestore 읽기(최소권한) + Vertex AI 호출
gcloud projects add-iam-policy-binding $NEW_PROJECT_ID --member="serviceAccount:${RUNTIME_SA}" --role="roles/datastore.viewer" --condition=None --quiet
gcloud projects add-iam-policy-binding $NEW_PROJECT_ID --member="serviceAccount:${RUNTIME_SA}" --role="roles/aiplatform.user" --condition=None --quiet

# 2) Cloud Run --source 배포(Cloud Build / Artifact Registry / Logging) 권한
gcloud projects add-iam-policy-binding $NEW_PROJECT_ID --member="serviceAccount:${RUNTIME_SA}" --role="roles/run.builder" --condition=None --quiet
gcloud projects add-iam-policy-binding $NEW_PROJECT_ID --member="serviceAccount:${RUNTIME_SA}" --role="roles/artifactregistry.writer" --condition=None --quiet
gcloud projects add-iam-policy-binding $NEW_PROJECT_ID --member="serviceAccount:${RUNTIME_SA}" --role="roles/logging.logWriter" --condition=None --quiet
gcloud projects add-iam-policy-binding $NEW_PROJECT_ID --member="serviceAccount:${CLOUDBUILD_SA}" --role="roles/cloudbuild.builds.builder" --condition=None --quiet

# 3) 부여 결과 확인
gcloud projects get-iam-policy $NEW_PROJECT_ID `
  --flatten="bindings[].members" `
  --filter="bindings.members:${RUNTIME_SA}" `
  --format="table(bindings.role,bindings.members)"
```

##### Linux / Cloud Shell (Bash)
```bash
NEW_PROJECT_ID="your-new-gcp-project-id"
PROJECT_NUM=$(gcloud projects describe "${NEW_PROJECT_ID}" --format="value(projectNumber)")
RUNTIME_SA="${PROJECT_NUM}-compute@developer.gserviceaccount.com"
CLOUDBUILD_SA="${PROJECT_NUM}@cloudbuild.gserviceaccount.com"

for ROLE in roles/datastore.viewer roles/aiplatform.user roles/run.builder roles/artifactregistry.writer roles/logging.logWriter; do
  gcloud projects add-iam-policy-binding "${NEW_PROJECT_ID}" \
    --member="serviceAccount:${RUNTIME_SA}" \
    --role="${ROLE}" --condition=None --quiet
done

gcloud projects add-iam-policy-binding "${NEW_PROJECT_ID}" \
  --member="serviceAccount:${CLOUDBUILD_SA}" \
  --role="roles/cloudbuild.builds.builder" --condition=None --quiet

gcloud projects get-iam-policy "${NEW_PROJECT_ID}" \
  --flatten="bindings[].members" \
  --filter="bindings.members:${RUNTIME_SA}" \
  --format="table(bindings.role,bindings.members)"
```

---

### Step 4: 환경변수(`main_agent_service/.env`) 및 프로젝트 ID 설정

`main_agent_service/deploy_cloudrun.bat`과 `onboarding_service/deploy_cloudrun.bat` 모두 `main_agent_service/.env`의 `GOOGLE_CLOUD_PROJECT`(또는 `FIRESTORE_PROJECT_ID`)를 자동으로 읽어 배포하도록 구성되어 있습니다.

#### 1) `main_agent_service/.env` 설정 (필수)
```ini
OUTLINE_API_KEY=ol_api_hT59gdzGKOfZuPVnHHgdHX9eS8l2eRPlDs7oDt
OUTLINE_API_URL=https://docs.opsman.kr/api
OUTLINE_VERIFY_SSL=true
OUTLINE_READ_ONLY=true

GOOGLE_CLOUD_PROJECT=your-new-gcp-project-id
FIRESTORE_PROJECT_ID=your-new-gcp-project-id
FIRESTORE_COLLECTION=slack_embeddings
FIRESTORE_EMBEDDING_MODEL=text-embedding-004

# Cloud Run SA에 roles/aiplatform.user가 있으면 비워두어도 ADC OAuth로 Gemini 4 / 3.5 정상 호출
VERTEX_GEMINI_API_KEY=
```

#### 2) (선택) 배포 배치 파일 기본값 변경
`.env` 파일 없이도 항상 신규 프로젝트로 배포되게 하려면 아래 두 파일 상단의 기본값을 `NEW_PROJECT_ID`로 변경합니다:
* `main_agent_service/deploy_cloudrun.bat` (7행): `if not defined PROJECT_ID set PROJECT_ID=NEW_PROJECT_ID`
* `onboarding_service/deploy_cloudrun.bat` (8행): `if not defined PROJECT_ID set PROJECT_ID=NEW_PROJECT_ID`

---

### Step 5: Cloud Run 2개 서비스 배포 실행

#### 방법 A: Windows 통합 배포 스크립트 (권장)
루트 폴더(`bda_doc_agent_app/`)에서 실행하면 `bda-doc-agent` 배포 후 생성된 Cloud Run URL을 자동으로 조회해 `bda-onboarding-portal`의 `MAIN_AGENT_URL` 환경변수로 주입하여 순차 배포합니다.

```powershell
# main_agent_service/.env에 GOOGLE_CLOUD_PROJECT가 설정되어 있으면 자동 반영됨
.\deploy_cloudrun.bat

# 또는 환경변수로 프로젝트 ID를 명시해 즉시 배포
$env:PROJECT_ID = "your-new-gcp-project-id"; .\deploy_cloudrun.bat
```

#### 방법 B: Linux / macOS / Cloud Shell 직접 배포 (`gcloud run deploy`)

```bash
NEW_PROJECT_ID="your-new-gcp-project-id"
REGION="asia-northeast3"
OUTLINE_API_KEY="ol_api_hT59gdzGKOfZuPVnHHgdHX9eS8l2eRPlDs7oDt"

# 1) 메인 BDA Agent 배포 (bda-doc-agent)
cd main_agent_service
gcloud run deploy bda-doc-agent \
  --source . \
  --project "${NEW_PROJECT_ID}" \
  --region "${REGION}" \
  --platform managed \
  --allow-unauthenticated \
  --no-invoker-iam-check \
  --memory 1Gi \
  --cpu 1 \
  --timeout 300 \
  --set-env-vars "GOOGLE_CLOUD_PROJECT=${NEW_PROJECT_ID},FIRESTORE_PROJECT_ID=${NEW_PROJECT_ID},FIRESTORE_COLLECTION=slack_embeddings,OUTLINE_API_URL=https://docs.opsman.kr/api,OUTLINE_API_KEY=${OUTLINE_API_KEY},OUTLINE_VERIFY_SSL=true,OUTLINE_READ_ONLY=true,VERTEX_GEMINI_API_KEY="

MAIN_URL=$(gcloud run services describe bda-doc-agent --project "${NEW_PROJECT_ID}" --region "${REGION}" --format="value(status.url)")
echo "Main Agent URL: ${MAIN_URL}"

# 2) 온보딩 포털 배포 (bda-onboarding-portal)
cd ../onboarding_service
gcloud run deploy bda-onboarding-portal \
  --source . \
  --project "${NEW_PROJECT_ID}" \
  --region "${REGION}" \
  --platform managed \
  --allow-unauthenticated \
  --no-invoker-iam-check \
  --memory 512Mi \
  --cpu 1 \
  --timeout 300 \
  --set-env-vars "MAIN_AGENT_URL=${MAIN_URL},MAIN_AGENT_PUBLIC_URL=${MAIN_URL}"
```

---

### Step 6: 배포 후 라이브 검증 체크리스트 (4단계 자동 검증)

배포 직후 아래 검증 스크립트를 실행하여 **① 헬스체크(`firestore_project`), ② Firestore 데이터 건수, ③ `/api/chat` (의도분석 + Outline + Firestore 슬랙 검색), ④ 온보딩 포털 BFF 연동**이 모두 통과하는지 확인합니다.

```powershell
$NEW_PROJECT_ID = "your-new-gcp-project-id"
$REGION = "asia-northeast3"

$MAIN_URL = (gcloud run services describe bda-doc-agent --project=$NEW_PROJECT_ID --region=$REGION --format="value(status.url)").Trim()
$OB_URL   = (gcloud run services describe bda-onboarding-portal --project=$NEW_PROJECT_ID --region=$REGION --format="value(status.url)").Trim()
Write-Host "MAIN_URL: $MAIN_URL"
Write-Host "OB_URL  : $OB_URL"

# 1) 메인 Agent 헬스 체크
$health = Invoke-RestMethod "$MAIN_URL/api/health"
Write-Host "[1/4] Main Health:" $health.status "| Firestore Project:" $health.firestore_project

# 2) 온보딩 포털 <-> 메인 Agent 연결 체크
$obStatus = Invoke-RestMethod "$OB_URL/api/agent-status"
Write-Host "[2/4] Onboarding Connected:" $obStatus.connected "| Target:" $obStatus.main_agent_url

# 3) 종단간 채팅 검증 (하이브리드 의도 분석 + Outline 위키 + Firestore 슬랙 이력 동시 매칭 확인)
$body = @{
  session_id = "migration_verify_01"
  message    = "최근 취약점 조치 내역 정리해줘"
} | ConvertTo-Json -Compress

$chatRes = Invoke-RestMethod -Uri "$MAIN_URL/api/chat" -Method Post -ContentType "application/json; charset=utf-8" -Body ([System.Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 120
Write-Host "[3/4] Subagent:" $chatRes.subagent "| Outline refs:" $chatRes.references.Count "| Firestore refs:" $chatRes.firestore_references.Count
Write-Host "      Step1:" $chatRes.execution_steps[0].step

# 4) Cloud Run 최근 에러 로그(403 등) 유무 점검
Write-Host "[4/4] Checking Cloud Run logs for 403/ERROR..."
gcloud logging read "resource.type=cloud_run_revision AND resource.labels.service_name=bda-doc-agent" --project=$NEW_PROJECT_ID --limit=15 --format="value(timestamp,severity,textPayload)"
```

* **합격 기준:**
  * `[1/4]` `status: ok`, `firestore_project`가 `NEW_PROJECT_ID`와 일치
  * `[2/4]` `Onboarding Connected: True`
  * `[3/4]` `Outline refs >= 4` **AND** **`Firestore refs >= 4`** (`Firestore refs`가 0이면 Step 3의 `roles/datastore.viewer` IAM 전파 1~2분 대기 후 재호출)
  * `[4/4]` `403 Missing or insufficient permissions` 로그 없음

---

## 🤖 3. Gemini 4 / Vertex AI 인증 및 하이브리드 의도 분석 구성

### 3.1 모델별 역할 및 엔드포인트 라우팅 (`gemini_client.py`)
* **최종 답변/작업계획서 생성 기본 모델:** `gemini-4-hydrogen` (UI `[⚙️ AI 연결 설정]`에서 `gemini-4-argon`, `gemini-4-carbon`, `gemini-3.8-flash` 등으로 전환 가능)
* **질문 의도·맥락·방향 분석 전용 고속 모델:** `gemini-3.5-flash-lite` (Vertex AI/ADC 환경, 약 1~2초 소요; AI Studio 키 환경은 `gemini-2.5-flash` 자동 선택, 5.5초 타임아웃 시 규칙 엔진 무중단 폴백)
* **Vertex AI 글로벌 엔드포인트:** Gemini 4 계열(`gemini-4-*`)은 리전 경로가 아닌 **`https://aiplatform.googleapis.com/v1/projects/{PROJECT_ID}/locations/global/publishers/google/models/{MODEL}:generateContent`** 경로로 자동 라우팅됩니다.

### 3.2 3가지 AI 인증 모드 우선순위
1. **서버 ADC OAuth 무키 인증 (Cloud Run 운영 권장):** `VERTEX_GEMINI_API_KEY`를 비워두면 Cloud Run 런타임 SA의 `roles/aiplatform.user` 메타데이터 OAuth 토큰(`__VERTEX_ADC__`)으로 자동 인증합니다.
2. **Vertex AI / Agent Platform API 키 (`AQ.*`):** 환경변수 `VERTEX_GEMINI_API_KEY` 또는 메인 UI `[⚙️ AI 연결 설정]`에 저장 시 `x-goog-api-key` 헤더로 글로벌 엔드포인트를 호출합니다.
3. **Google AI Studio API 키 (`AIza...`):** 메인 UI `[⚙️ AI 연결 설정]`에서 저장 시 `generativelanguage.googleapis.com`으로 호출하며, 서버 중앙 설정(`data/server_ai_config.json`)에 저장되어 온보딩 포털 다중 사용자가 공유합니다.

---

## 🔗 4. 사내 Outline 위키(Wiki) 연동 상세 가이드

### 4.1 Outline API Key 발급 및 환경변수 설정
1. 사내 Outline 위키(`https://docs.opsman.kr`) 로그인 → 좌측 하단 프로필 → **Settings** → **API** → **[New API Key]** (`ol_api_...`).
2. `main_agent_service/.env`에 `OUTLINE_API_KEY` 설정 (`OUTLINE_READ_ONLY=true` 유지).

### 4.2 Outline 컬렉션 및 과제별 폴더 ID 구조 (`main_agent_service/backend/outline_client.py` 최신 기준)
타 Outline 인스턴스나 컬렉션으로 이관할 때만 아래 상수를 변경합니다 (동일 사내 위키 사용 시 변경 불필요).

| 상수명 | 현재 코드 설정값 (UUID) | 설명 |
| :--- | :--- | :--- |
| `BDA_COLLECTION_ID` | `48c972c5-c475-46c4-8b61-474d7fc6f204` | `[삼성전자] BigData Analytics` 전체 컬렉션 ID (`collections.documents` 트리 조회용) |
| `PROJECT_ROOT_FOLDER_IDS["COMMON"]` | `3366ec94-07d7-4e30-937a-edff28a1f667` (0. 프로젝트 관리)<br/>`c5ba49d1-e4df-41b3-8318-07225bcfeeb7` (Onboarding)<br/>`9832f4db-8c8a-4fe8-99c1-130e13075077` (2. DevOps > Cloud) | Day-1 공통 환경 세팅, 티켓/배포 원칙, 리소스 네이밍 규칙 |
| `PROJECT_ROOT_FOLDER_IDS["DQA"]` | `f2b40bb5-c4d4-4872-b4a4-5a8d48edc770` (1.5 DQA)<br/>`1d359593-134b-40be-aa34-fe04a76e9e1f` (91-02. DQA 인수인계)<br/>`933980c9-e939-4e09-91ca-47e791ed2f07` (Onboarding 정리) | DQA 아키텍처(TA/DE), CL/Regular 파이프라인, 게이트웨이, 모니터링, 인수인계서 |
| `PROJECT_ROOT_FOLDER_IDS["DHS"]` | `6cc1058d-aacd-44fd-a9dd-3398f55a1bf9` (1.7 DHS)<br/>`416fa36a-9006-4f55-b947-6b117e6921b6` (1.6 Scouter 내 DHS 문서)<br/>`2484da3e-a18e-4f81-8330-9dd38b32114d` (91-05. SCOUTER 인수인계) | DHS 아키텍처, SLO/SLI, 모니터링, 서버/SQL 목록, 인수인계서 |
| `PROJECT_ROOT_FOLDER_IDS["SCOUTER"]` | `416fa36a-9006-4f55-b947-6b117e6921b6` (1.6 Scouter)<br/>`2484da3e-a18e-4f81-8330-9dd38b32114d` (91-05. SCOUTER 인수인계) | Scouter(DIR) 아키텍처, Grafana/Niffler 관제, Jenkins 설정, 헬스체크 런북 |
| `WORK_PLAN_FOLDER_IDS` | `1c157d71-ecd9-4d1e-b85e-c6c8708d9682` (DQA 26년)<br/>`199ced85-ae23-4f48-8404-19202146a82a` (DHS/Scouter 26년) | 과제별 최신 작업계획서 실시간 목록 조회 상위 폴더 ID |

---

## 💬 5. Slack 데이터 수집 · 임베딩 · Firestore 신규 적재 파이프라인 (선택)

기존 Firestore 데이터를 Step 2(경로 A 또는 경로 B)로 복제하는 대신, **신규 슬랙 워크스페이스에서 처음부터 적재하거나 증분 업데이트**할 때 사용합니다.

### 5.1 Slack App 권한 (Bot Token Scopes)
1. [Slack API 콘솔](https://api.slack.com/apps) → **Create New App** → **OAuth & Permissions** → **Bot Token Scopes** 추가:
   * 필수: `channels:read`, `channels:history`, `groups:read`, `groups:history`, `users:read`
   * 선택 (첨부 `.xlsx`/`.csv`·이미지 표 OCR 파싱 확장 시): `files:read`
2. 워크스페이스 설치 후 `xoxb-...` 토큰 발급, 수집 대상 채널에 봇 초대(`/invite @봇이름`).

> **엑셀 표 복사·붙여넣기 참고:**  
> * 슬랙 본문/댓글에 **텍스트(탭 `\t` 구분 표)**로 붙여넣어진 내용은 `message.text`에 그대로 저장되어 Firestore 검색·임베딩에 자동 반영됩니다.  
> * 슬랙 기본 동작으로 **PNG 이미지 캡처**로 올라간 표, **첨부 `.xlsx` 파일**, **Slack `blocks(type="table")`**는 순수 `message.text`에 포함되지 않으므로, 수집 스크립트 확장 시 `files:read` + `openpyxl`/Gemini Vision OCR + `blocks` 파싱을 추가해 `text`에 병합해야 합니다.

### 5.2 과제별 핵심 수집 대상 채널 (`PROJECT_OPS_CHANNELS`)
| 과제 구분 | 수집 대상 슬랙 채널명 |
| :--- | :--- |
| **DQA** | `cloit-in-dqa`, `dqa_bespin_ops`, `dqa-정규잡-운영`, `dqa-ingest-ops`, `dqa-mits`, `cloit-in-dqa-monitor`, `dqa-gcp-alarm`, `dqa-profile-alarm` |
| **DHS** | `dhs-op`, `dhs-jira-noti`, `dhs-data-ops`, `scouter-service-alert`, `cloit-in-devops` |
| **SCOUTER** | `dhs-op`, `dhs-jira-noti`, `scouter-service-alert`, `cloit-in-devops`, `cloit-in-all` |
| **BDA 공통** | `cloit-in-sa`, `cloit-in-devops`, `sadmin`, `sa-ops`, `sa-service-ops`, `cloit-in-bda-ta` |

### 5.3 슬랙 수집(`download_slack_threads.py`) & 임베딩 적재(`embed_and_upload_firestore.py`)
```python
# download_slack_threads.py — 슬랙 루트 메시지 + 댓글을 JSONL로 추출
import os, json, time, datetime, httpx

SLACK_BOT_TOKEN = os.getenv("SLACK_BOT_TOKEN", "xoxb-your-slack-bot-token")
TARGET_CHANNELS = [
    "cloit-in-dqa", "dqa_bespin_ops", "dqa-정규잡-운영", "dqa-ingest-ops", "dqa-mits",
    "dhs-op", "dhs-jira-noti", "dhs-data-ops", "scouter-service-alert",
    "cloit-in-devops", "sadmin", "cloit-in-sa", "sa-ops", "sa-service-ops", "cloit-in-bda-ta",
]
HEADERS = {"Authorization": f"Bearer {SLACK_BOT_TOKEN}"}

def ts_to_kst_str(ts_val: str) -> str:
    dt = datetime.datetime.fromtimestamp(float(ts_val), tz=datetime.timezone(datetime.timedelta(hours=9)))
    return dt.strftime("%Y-%m-%d %H:%M:%S")

def fetch_user_map(client: httpx.Client) -> dict:
    users, cursor = {}, None
    while True:
        r = client.get("https://slack.com/api/users.list", headers=HEADERS, params={"limit": 200, **({"cursor": cursor} if cursor else {})}).json()
        for m in r.get("members", []):
            p = m.get("profile", {})
            users[m.get("id")] = p.get("real_name") or p.get("display_name") or m.get("name") or m.get("id")
        cursor = r.get("response_metadata", {}).get("next_cursor")
        if not cursor:
            break
    return users

def fetch_channel_id_map(client: httpx.Client) -> dict:
    ch_map, cursor = {}, None
    while True:
        r = client.get("https://slack.com/api/conversations.list", headers=HEADERS, params={"types": "public_channel,private_channel", "limit": 200, **({"cursor": cursor} if cursor else {})}).json()
        for ch in r.get("channels", []):
            ch_map[ch["name"]] = ch["id"]
        cursor = r.get("response_metadata", {}).get("next_cursor")
        if not cursor:
            break
    return ch_map

def download_channel_threads(output_jsonl: str = "slack_threads_export.jsonl"):
    with httpx.Client(timeout=20.0) as client, open(output_jsonl, "w", encoding="utf-8") as out_f:
        user_map, ch_map = fetch_user_map(client), fetch_channel_id_map(client)
        for ch_name in TARGET_CHANNELS:
            ch_id = ch_map.get(ch_name)
            if not ch_id:
                continue
            cursor = None
            while True:
                res = client.get("https://slack.com/api/conversations.history", headers=HEADERS, params={"channel": ch_id, "limit": 100, **({"cursor": cursor} if cursor else {})}).json()
                for msg in res.get("messages", []):
                    ts = msg.get("ts")
                    if msg.get("thread_ts") and msg.get("thread_ts") != ts:
                        continue
                    author = user_map.get(msg.get("user", ""), msg.get("username", "담당자"))
                    created_at = ts_to_kst_str(ts)
                    root_text = (msg.get("text") or "").strip()
                    reply_count = int(msg.get("reply_count") or 0)
                    full_text = f"[채널: #{ch_name} | 일시: {created_at} | 작성자: {author}]\n내용: {root_text}"
                    if reply_count > 0:
                        time.sleep(0.6)
                        rep_res = client.get("https://slack.com/api/conversations.replies", headers=HEADERS, params={"channel": ch_id, "ts": ts, "limit": 100}).json()
                        replies = rep_res.get("messages", [])[1:]
                        if replies:
                            lines = [f"\n\n--- 스레드 댓글 ({len(replies)}개) ---"]
                            for rep in replies:
                                r_author = user_map.get(rep.get("user", ""), rep.get("username", "담당자"))
                                lines.append(f"• [{ts_to_kst_str(rep.get('ts', ts))} {r_author}]: {(rep.get('text') or '').strip()}")
                            full_text += "\n".join(lines)
                    out_f.write(json.dumps({
                        "id": f"{ch_name}_{ts.replace('.', '_')}",
                        "channel": ch_name, "author": author, "created_at": created_at,
                        "thread_ts": ts, "reply_count": reply_count,
                        "summary": root_text.split("\n")[0][:160], "text": full_text,
                    }, ensure_ascii=False) + "\n")
                cursor = res.get("response_metadata", {}).get("next_cursor")
                if not cursor:
                    break
                time.sleep(0.5)

if __name__ == "__main__":
    download_channel_threads()
```

```python
# embed_and_upload_firestore.py — Vertex AI text-embedding-004 임베딩 및 Firestore 적재
import os, json, time, httpx, google.auth
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.cloud import firestore
from google.cloud.firestore_v1.vector import Vector

PROJECT_ID = os.getenv("FIRESTORE_PROJECT_ID", "your-new-gcp-project-id")
COLLECTION_NAME = os.getenv("FIRESTORE_COLLECTION", "slack_embeddings")
EMBEDDING_MODEL = os.getenv("FIRESTORE_EMBEDDING_MODEL", "text-embedding-004")

def get_access_token() -> str:
    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    if not creds.valid:
        creds.refresh(GoogleAuthRequest())
    return creds.token

def generate_embeddings_batch(texts: list[str], token: str) -> list[list[float]]:
    url = f"https://aiplatform.googleapis.com/v1/projects/{PROJECT_ID}/locations/global/publishers/google/models/{EMBEDDING_MODEL}:predict"
    resp = httpx.post(
        url,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"instances": [{"content": (t or "")[:2000]} for t in texts]},
        timeout=30.0,
    )
    resp.raise_for_status()
    return [p["embeddings"]["values"] for p in resp.json().get("predictions", [])]

def upload_jsonl_to_firestore(input_jsonl: str = "slack_threads_export.jsonl"):
    db = firestore.Client(project=PROJECT_ID)
    col_ref = db.collection(COLLECTION_NAME)
    token = get_access_token()
    with open(input_jsonl, "r", encoding="utf-8") as f:
        records = [json.loads(ln) for ln in f if ln.strip()]
    for i in range(0, len(records), 50):
        chunk = records[i : i + 50]
        vectors = generate_embeddings_batch([f"[{r['channel']}] {r['summary']}\n{r['text'][:1500]}" for r in chunk], token)
        batch = db.batch()
        for rec, vec in zip(chunk, vectors):
            batch.set(col_ref.document(rec["id"]), {**{k: rec[k] for k in ("channel", "author", "created_at", "thread_ts", "reply_count", "summary", "text")}, "embedding": Vector(vec), "dimension": 768}, merge=True)
        batch.commit()
        print(f"[UPLOADED] {i + len(chunk)} / {len(records)}")
        time.sleep(0.2)

if __name__ == "__main__":
    upload_jsonl_to_firestore()
```

---

## 🧹 6. 빌드/리비전 히스토리 관리 (최근 2개만 유지)

각 서비스의 `deploy_cloudrun.bat`은 배포 성공 시 자동으로 **최신 2개 Cloud Run 리비전 및 최신 2개 Artifact Registry 컨테이너 이미지만 유지**하고 이전 빌드를 삭제합니다. 수동 정리 명령은 다음과 같습니다.

```powershell
$NEW_PROJECT_ID = "your-new-gcp-project-id"
$SERVICE = "bda-doc-agent"
$REGION = "asia-northeast3"

# 1) Cloud Run 리비전 최신 2개만 유지
gcloud run revisions list --service=$SERVICE --region=$REGION --project=$NEW_PROJECT_ID --sort-by="~metadata.creationTimestamp" --format="value(metadata.name)" | Select-Object -Skip 2 | ForEach-Object {
  gcloud run revisions delete $_ --region=$REGION --project=$NEW_PROJECT_ID --quiet
}

# 2) Artifact Registry 이미지 최신 2개만 유지
$REPO = "${REGION}-docker.pkg.dev/${NEW_PROJECT_ID}/cloud-run-source-deploy/${SERVICE}"
gcloud artifacts docker images list $REPO --sort-by="~UPDATE_TIME" --format="value(version)" | Select-Object -Skip 2 | ForEach-Object {
  gcloud artifacts docker images delete "${REPO}@$_" --delete-tags --quiet
}
```

---

## 🔧 7. 주요 트러블슈팅 가이드 (실운영 검증 반영)

| 증상 | 원인 | 해결 방법 |
| :--- | :--- | :--- |
| Cloud Run에서 슬랙 검색이 항상 0건이고 로그에 `403 Missing or insufficient permissions` 출력 | Cloud Run 런타임 서비스 계정에 Firestore 읽기 권한 누락 | **Step 3** 실행: 런타임 SA에 `roles/datastore.viewer`(또는 `roles/datastore.user`) 부여 후 1~2분 전파 대기 |
| `gcloud firestore export/import` 실행 시 `PERMISSION_DENIED` 또는 조직 정책 차단 | `gcp-sa-firestore` 서비스 에이전트에 GCS 버킷 권한이 없거나 서로 다른 계정/조직 간 GCS 공유가 차단됨 | 동일 조직이면 **Step 2.2**의 `gcp-sa-firestore` 권한 바인딩 수행, 계정·조직이 다르면 **Step 2.3 (경로 B: 로컬 JSONL 백업·복원 스크립트)**으로 즉시 이관 |
| Gemini 4 모델 호출 시 `404 NOT_FOUND` 또는 `403 PERMISSION_DENIED` | Gemini 4(`gemini-4-*`)는 글로벌 엔드포인트(`locations/global`) 전용이며, 런타임 SA에 `roles/aiplatform.user` 필요 | **Step 3**에서 `roles/aiplatform.user` 부여 및 `GOOGLE_CLOUD_PROJECT=NEW_PROJECT_ID` 설정 확인 (브라우저 `localStorage`에 구 프로젝트 ID가 캐시된 경우 UI `[⚙️ AI 연결 설정]`에서 프로젝트 ID를 비우고 저장) |
| Cloud Run `--source .` 배포 시 `Container import failed` 또는 권한 오류 | 한글 임시 엑셀 파일 포함 또는 Cloud Build/Artifact Registry 권한 누락 | `.gcloudignore`/`.dockerignore`에 `backend/generated_docs/`, `data/` 포함 확인 및 **Step 3**의 `roles/run.builder`, `roles/artifactregistry.writer` 부여 |
| 온보딩 포털에서 아키텍처 다이어그램 이미지가 깨짐 | Outline `/api/attachments.redirect` 인증 필요 | `main_agent_service`의 `OUTLINE_API_KEY` 유효성 및 `onboarding_service`의 `MAIN_AGENT_URL` 확인 |
| 질문 의도 분석이 느리거나 `rule_fallback`으로 전환됨 | 의도 분석기에 `gemini-4-*` 등 대형 모델이 지정되거나 5.5초 타임아웃 발생 | `intent_router.py`는 자동으로 고속 경량 모델(`gemini-3.5-flash-lite`)을 사용하므로 Vertex AI `aiplatform.googleapis.com` 활성화 및 `roles/aiplatform.user` 권한 확인 |
