# 📘 BDA 통합 운영 에이전트 & 신규 인력 온보딩 포털 — 종합 운영 및 타 GCP 프로젝트 이관 런북 (Runbook)

> **최종 갱신일:** 2026-12-01  
> 본 문서는 **메인 BDA 통합 운영 에이전트(`main_agent_service`)**와 **신규 인력 온보딩 포털(`onboarding_service`)**을 **이 런북만 보고 신규 GCP 프로젝트로 이관(Migration) · 권한 설정 · Firestore 벡터 DB 구축 · Cloud Run 배포 · 라이브 검증**까지 한 번에 완료할 수 있도록 작성된 최신 표준 운영 런북입니다.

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
        FS["Google Cloud Firestore (Native)<br/>(slack_embeddings · 768차원 벡터)"]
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

### 1.2 전체 디렉터리 구조 (최신 기준)
두 서비스는 코드 의존성 없이 각각 독립된 `Dockerfile`, `requirements.txt`, `deploy_cloudrun.bat`을 보유합니다.

```text
bda_doc_agent_app/
├── deploy_cloudrun.bat                        # 루트 통합 배포 스크립트 (두 서비스 순차 배포 + 최근 2개 빌드 유지)
├── runbook.md                                 # 종합 운영 및 타 프로젝트 이관 런북 (본 문서)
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
│   ├── data/                                  # 중앙 AI 설정(server_ai_config.json) 및 세션 저장 폴더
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

기존 프로젝트(예: `OLD_PROJECT_ID=turing-outrider-509407-d7`)에서 신규 프로젝트(`NEW_PROJECT_ID`)로 이관할 때 아래 6단계를 순서대로 실행합니다.  
모든 명령은 **Windows PowerShell**과 **Linux/macOS(Cloud Shell) Bash** 두 가지 버전을 함께 제공합니다.

### 사전 준비 (필수 조건)
* `gcloud` CLI 설치 및 로그인 완료 (`gcloud auth login`)
* 신규 GCP 프로젝트(`NEW_PROJECT_ID`)에 **결제 계정(Billing Account)** 연결 완료
* 작업 계정에 신규 프로젝트의 `roles/owner` 또는 (`roles/serviceusage.serviceUsageAdmin`, `roles/resourcemanager.projectIamAdmin`, `roles/datastore.owner`, `roles/run.admin`, `roles/storage.admin`) 권한 보유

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

### Step 2: Firestore 데이터베이스 생성 · 기존 데이터 이관 · 768차원 벡터 인덱스 생성

> **주의:** 기존 프로젝트의 `slack_embeddings` 컬렉션을 신규 프로젝트로 GCS 경유 복제할 때는 **양쪽 프로젝트의 Firestore Service Agent(`gcp-sa-firestore`)**에 GCS 버킷 접근 권한을 부여해야 `PERMISSION_DENIED` 없이 Export/Import가 성공합니다. (신규 슬랙 수집부터 진행하는 경우 아래 2.1과 2.4만 수행하고 5장의 수집/적재 스크립트를 실행합니다.)

#### 2.1 신규 프로젝트 Firestore Native DB 및 마이그레이션용 임시 GCS 버킷 생성

##### Windows PowerShell
```powershell
$OLD_PROJECT_ID = "turing-outrider-509407-d7"
$NEW_PROJECT_ID = "your-new-gcp-project-id"
$REGION = "asia-northeast3"
$MIGRATION_BUCKET = "gs://${NEW_PROJECT_ID}-firestore-migration"

# 1) 신규 프로젝트에 Firestore Native 모드 데이터베이스 생성 (서울 리전)
gcloud firestore databases create `
  --location=$REGION `
  --type=firestore-native `
  --project=$NEW_PROJECT_ID

# 2) 임시 이관용 GCS 버킷 생성 (서울 리전)
gcloud storage buckets create $MIGRATION_BUCKET `
  --project=$NEW_PROJECT_ID `
  --location=$REGION `
  --uniform-bucket-level-access
```

##### Linux / Cloud Shell (Bash)
```bash
OLD_PROJECT_ID="turing-outrider-509407-d7"
NEW_PROJECT_ID="your-new-gcp-project-id"
REGION="asia-northeast3"
MIGRATION_BUCKET="gs://${NEW_PROJECT_ID}-firestore-migration"

gcloud firestore databases create \
  --location="${REGION}" \
  --type=firestore-native \
  --project="${NEW_PROJECT_ID}"

gcloud storage buckets create "${MIGRATION_BUCKET}" \
  --project="${NEW_PROJECT_ID}" \
  --location="${REGION}" \
  --uniform-bucket-level-access
```

#### 2.2 양쪽 프로젝트 Firestore Service Agent에 GCS 버킷 권한 부여

##### Windows PowerShell
```powershell
$OLD_NUM = (gcloud projects describe $OLD_PROJECT_ID --format="value(projectNumber)").Trim()
$NEW_NUM = (gcloud projects describe $NEW_PROJECT_ID --format="value(projectNumber)").Trim()

# 기존 프로젝트 Firestore 서비스 에이전트: Export 쓰기 권한
gcloud storage buckets add-iam-policy-binding $MIGRATION_BUCKET `
  --member="serviceAccount:service-${OLD_NUM}@gcp-sa-firestore.iam.gserviceaccount.com" `
  --role="roles/storage.objectAdmin"

# 신규 프로젝트 Firestore 서비스 에이전트: Import 읽기 권한
gcloud storage buckets add-iam-policy-binding $MIGRATION_BUCKET `
  --member="serviceAccount:service-${NEW_NUM}@gcp-sa-firestore.iam.gserviceaccount.com" `
  --role="roles/storage.objectViewer"
```

##### Linux / Cloud Shell (Bash)
```bash
OLD_NUM=$(gcloud projects describe "${OLD_PROJECT_ID}" --format="value(projectNumber)")
NEW_NUM=$(gcloud projects describe "${NEW_PROJECT_ID}" --format="value(projectNumber)")

gcloud storage buckets add-iam-policy-binding "${MIGRATION_BUCKET}" \
  --member="serviceAccount:service-${OLD_NUM}@gcp-sa-firestore.iam.gserviceaccount.com" \
  --role="roles/storage.objectAdmin"

gcloud storage buckets add-iam-policy-binding "${MIGRATION_BUCKET}" \
  --member="serviceAccount:service-${NEW_NUM}@gcp-sa-firestore.iam.gserviceaccount.com" \
  --role="roles/storage.objectViewer"
```

#### 2.3 `slack_embeddings` 컬렉션 Export → Import 실행

```bash
# 1) 기존 프로젝트에서 Export
gcloud firestore export gs://${NEW_PROJECT_ID}-firestore-migration/slack_export \
  --collection-ids=slack_embeddings \
  --project=${OLD_PROJECT_ID}

# 2) 신규 프로젝트로 Import
gcloud firestore import gs://${NEW_PROJECT_ID}-firestore-migration/slack_export \
  --project=${NEW_PROJECT_ID}
```
> *이관 완료 및 6단계 라이브 검증 통과 후에는 스토리지 비용 절감을 위해 임시 GCS 버킷(`gs://${NEW_PROJECT_ID}-firestore-migration`)을 삭제해도 무방합니다.*

#### 2.4 Firestore 768차원 벡터 인덱스 생성 (필수)
`FirestoreClient`가 `find_nearest(vector_field="embedding", distance_measure=DistanceMeasure.COSINE)` 벡터 검색을 수행할 수 있도록 인덱스를 생성합니다.

##### Windows PowerShell
```powershell
gcloud firestore indexes composite create `
  --project=$NEW_PROJECT_ID `
  --collection-group=slack_embeddings `
  --query-scope=COLLECTION `
  --field-config='field-path=embedding,vector-config={"dimension":"768","flat":"{}"}'

# 인덱스 빌드 상태 확인 (STATE가 READY가 될 때까지 대기)
gcloud firestore indexes composite list --project=$NEW_PROJECT_ID
```

##### Linux / Cloud Shell (Bash)
```bash
gcloud firestore indexes composite create \
  --project="${NEW_PROJECT_ID}" \
  --collection-group=slack_embeddings \
  --query-scope=COLLECTION \
  --field-config=field-path=embedding,vector-config='{"dimension":"768","flat": "{}"}'

gcloud firestore indexes composite list --project="${NEW_PROJECT_ID}"
```
> **참고:** 인덱스 빌드가 진행 중(`CREATING`)이거나 일시 미준비 상태여도 `FirestoreClient`는 자동으로 채널 하이브리드 검색 모드로 무중단 폴백합니다.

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

#### 3.2 IAM 권한 일괄 부여 명령어 (기본 Compute 서비스 계정 기준)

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

> **선택 (보안 강화 — 전용 서비스 계정 사용 시):**  
> 기본 Compute SA 대신 전용 런타임 SA(예: `bda-agent-run@NEW_PROJECT_ID.iam.gserviceaccount.com`)를 생성해 `roles/datastore.viewer`와 `roles/aiplatform.user`만 부여하고, `gcloud run deploy` 명령에 `--service-account=bda-agent-run@NEW_PROJECT_ID.iam.gserviceaccount.com` 옵션을 추가하면 더욱 엄격한 최소 권한 격리가 가능합니다.

---

### Step 4: 환경변수 및 배포 스크립트의 프로젝트 ID 변경 체크리스트

타 프로젝트 이관 시 수정해야 할 파일은 아래 **3개 파일**입니다. (`main_agent_service/frontend/index.html`은 `projectId`가 비어 있으면 서버의 `GOOGLE_CLOUD_PROJECT`/`FIRESTORE_PROJECT_ID`를 자동 사용하므로 프론트엔드 코드를 수정할 필요가 없습니다.)

| 대상 파일 | 변경 항목 | 비고 |
| :--- | :--- | :--- |
| `main_agent_service/.env` | `GOOGLE_CLOUD_PROJECT=NEW_PROJECT_ID`<br/>`FIRESTORE_PROJECT_ID=NEW_PROJECT_ID`<br/>`FIRESTORE_COLLECTION=slack_embeddings`<br/>`OUTLINE_API_KEY=ol_api_...`<br/>`VERTEX_GEMINI_API_KEY=` *(ADC 사용 시 공백 권장)* | `.env.example` 복사 후 작성 |
| `main_agent_service/deploy_cloudrun.bat` | `set PROJECT_ID=NEW_PROJECT_ID`<br/>`set REGION=asia-northeast3` | 배포 시 `.env` 값을 읽어 Cloud Run `--set-env-vars`로 자동 주입 |
| `onboarding_service/deploy_cloudrun.bat` | `set PROJECT_ID=NEW_PROJECT_ID`<br/>`set REGION=asia-northeast3` | `bda-doc-agent`의 배포 URL을 자동 조회해 `MAIN_AGENT_URL`로 주입 |

#### `main_agent_service/.env` 작성 예시
```ini
OUTLINE_API_KEY=ol_api_발급받은키입력
OUTLINE_API_URL=https://docs.opsman.kr/api
OUTLINE_VERIFY_SSL=true
OUTLINE_READ_ONLY=true

GOOGLE_CLOUD_PROJECT=NEW_PROJECT_ID
FIRESTORE_PROJECT_ID=NEW_PROJECT_ID
FIRESTORE_COLLECTION=slack_embeddings
FIRESTORE_EMBEDDING_MODEL=text-embedding-004

# Cloud Run SA에 roles/aiplatform.user가 있으면 비워두어도 ADC OAuth로 Gemini 4 / 3.5 정상 호출
VERTEX_GEMINI_API_KEY=
```

---

### Step 5: Cloud Run 배포 실행

#### 방법 A: Windows 통합 배포 스크립트 (권장)
프로젝트 루트(`bda_doc_agent_app/`)에서 실행하면 `bda-doc-agent` → `bda-onboarding-portal` 순서로 배포하고, 최신 2개 리비전/이미지만 유지하도록 자동 정리합니다.

```powershell
.\deploy_cloudrun.bat
```

개별 서비스만 재배포할 경우:
```powershell
.\main_agent_service\deploy_cloudrun.bat
.\onboarding_service\deploy_cloudrun.bat
```

#### 방법 B: Linux / macOS / Cloud Shell 직접 배포 (`gcloud run deploy`)

```bash
NEW_PROJECT_ID="your-new-gcp-project-id"
REGION="asia-northeast3"
OUTLINE_API_KEY="ol_api_발급받은키입력"

# 1) 메인 BDA Agent 배포 (bda-doc-agent)
cd main_agent_service
gcloud run deploy bda-doc-agent \
  --source . \
  --project "${NEW_PROJECT_ID}" \
  --region "${REGION}" \
  --platform managed \
  --allow-unauthenticated \
  --memory 1Gi \
  --cpu 1 \
  --timeout 300 \
  --set-env-vars "GOOGLE_CLOUD_PROJECT=${NEW_PROJECT_ID},FIRESTORE_PROJECT_ID=${NEW_PROJECT_ID},FIRESTORE_COLLECTION=slack_embeddings,OUTLINE_API_URL=https://docs.opsman.kr/api,OUTLINE_API_KEY=${OUTLINE_API_KEY},OUTLINE_VERIFY_SSL=true,OUTLINE_READ_ONLY=true,VERTEX_GEMINI_API_KEY="

# 배포된 메인 Agent URL 자동 조회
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
  --memory 512Mi \
  --cpu 1 \
  --timeout 300 \
  --set-env-vars "MAIN_AGENT_URL=${MAIN_URL},MAIN_AGENT_PUBLIC_URL=${MAIN_URL}"
```

> **사내 폐쇄/인증 접근 전환 시:** 외부 비인증 접속을 막아야 하는 환경이라면 `--allow-unauthenticated` 대신 `--no-allow-unauthenticated`로 배포하고, Cloud Run Invoker 권한(`roles/run.invoker`)을 허용할 사용자 그룹 및 `bda-onboarding-portal` 서비스 계정에 부여합니다.

---

### Step 6: 배포 후 라이브 검증 체크리스트 (필수)

배포 직후 아래 4가지를 확인하면 이관이 100% 정상 완료된 것입니다.

#### 1) 헬스 체크 (`/api/health`) — 프로젝트 ID · 지원 모델 확인
```powershell
$MAIN_URL = (gcloud run services describe bda-doc-agent --project=$NEW_PROJECT_ID --region=asia-northeast3 --format="value(status.url)").Trim()
Invoke-RestMethod "$MAIN_URL/api/health" | ConvertTo-Json -Depth 4
```
* **통과 기준:** `"status": "ok"`, `"firestore_project": "NEW_PROJECT_ID"`, `"supported_models"`에 `gemini-4-hydrogen` 포함

#### 2) 종단간 Q&A 호출 (`/api/chat`) — 의도 분석 · Outline · Firestore 슬랙 검색 동시 검증
```powershell
$body = @{
  session_id = "migration_smoke_check"
  message    = "최근 취약점 조치 내역 정리해줘"
} | ConvertTo-Json -Compress

$res = Invoke-RestMethod -Uri "$MAIN_URL/api/chat" -Method Post -ContentType "application/json; charset=utf-8" -Body ([System.Text.Encoding]::UTF8.GetBytes($body))
Write-Host "Subagent:" $res.subagent
Write-Host "Outline refs:" $res.references.Count "| Firestore refs:" $res.firestore_references.Count
Write-Host "Step1:" $res.execution_steps[0].step
```
* **통과 기준:**
  * `Subagent`: `TechSupportQASubAgent`
  * `Outline refs >= 1` **AND** **`Firestore refs >= 1`** (만약 `Firestore refs == 0`이면 아래 3번 로그 확인!)
  * `Step1`에 `🧠 질문 의도 분석: ...` 표시

#### 3) Cloud Run 에러 로그 점검 (403 IAM 누락 즉시 탐지)
```bash
gcloud logging read \
  'resource.type=cloud_run_revision AND resource.labels.service_name=bda-doc-agent' \
  --project="${NEW_PROJECT_ID}" --limit=25 --format="value(timestamp,severity,textPayload)"
```
* **통과 기준:** `403 Missing or insufficient permissions` 로그가 없어야 함

#### 4) 온보딩 포털 연동 확인
```powershell
$OB_URL = (gcloud run services describe bda-onboarding-portal --project=$NEW_PROJECT_ID --region=asia-northeast3 --format="value(status.url)").Trim()
Invoke-RestMethod "$OB_URL/api/health" | ConvertTo-Json -Depth 3
```
* 브라우저에서 `$OB_URL` 접속 후 과제별 문서 본문/아키텍처 다이어그램 이미지 로딩 및 우측 AI 멘토 채팅 응답 확인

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
타 Outline 인스턴스나 컬렉션으로 이관할 때 아래 상수를 변경합니다.

| 상수명 | 현재 코드 설정값 (UUID) | 설명 |
| :--- | :--- | :--- |
| `BDA_COLLECTION_ID` | `48c972c5-c475-46c4-8b61-474d7fc6f204` | `[삼성전자] BigData Analytics` 전체 컬렉션 ID (`collections.documents` 트리 조회용) |
| `PROJECT_ROOT_FOLDER_IDS["COMMON"]` | `3366ec94-07d7-4e30-937a-edff28a1f667` (0. 프로젝트 관리)<br/>`c5ba49d1-e4df-41b3-8318-07225bcfeeb7` (Onboarding)<br/>`9832f4db-8c8a-4fe8-99c1-130e13075077` (2. DevOps > Cloud) | Day-1 공통 환경 세팅, 티켓/배포 원칙, 리소스 네이밍 규칙 |
| `PROJECT_ROOT_FOLDER_IDS["DQA"]` | `f2b40bb5-c4d4-4872-b4a4-5a8d48edc770` (1.5 DQA)<br/>`1d359593-134b-40be-aa34-fe04a76e9e1f` (91-02. DQA 인수인계)<br/>`933980c9-e939-4e09-91ca-47e791ed2f07` (Onboarding 정리) | DQA 아키텍처(TA/DE), CL/Regular 파이프라인, 게이트웨이, 모니터링, 인수인계서 |
| `PROJECT_ROOT_FOLDER_IDS["DHS"]` | `6cc1058d-aacd-44fd-a9dd-3398f55a1bf9` (1.7 DHS)<br/>`416fa36a-9006-4f55-b947-6b117e6921b6` (1.6 Scouter 내 DHS 문서)<br/>`2484da3e-a18e-4f81-8330-9dd38b32114d` (91-05. SCOUTER 인수인계) | DHS 아키텍처, SLO/SLI, 모니터링, 서버/SQL 목록, 인수인계서 |
| `PROJECT_ROOT_FOLDER_IDS["SCOUTER"]` | `416fa36a-9006-4f55-b947-6b117e6921b6` (1.6 Scouter)<br/>`2484da3e-a18e-4f81-8330-9dd38b32114d` (91-05. SCOUTER 인수인계) | Scouter(DIR) 아키텍처, Grafana/Niffler 관제, Jenkins 설정, 헬스체크 런북 |
| `WORK_PLAN_FOLDER_IDS` | `1c157d71-ecd9-4d1e-b85e-c6c8708d9682` (DQA 26년)<br/>`199ced85-ae23-4f48-8404-19202146a82a` (DHS/Scouter 26년) | 과제별 최신 작업계획서 실시간 목록 조회 상위 폴더 ID |

### 4.3 주요 Outline API 엔드포인트
* `POST /api/collections.documents` · `POST /api/documents.info` · `POST /api/documents.search` (병렬 6 동시성 쿼리)
* `GET /api/attachments.redirect?id={UUID}`: 아키텍처 다이어그램 이미지를 백엔드(`/api/onboarding/attachment/{id}`)에서 프록시 서빙

---

## 💬 5. Slack 데이터 수집 · 임베딩 · Firestore 신규 적재 파이프라인 (선택)

기존 Firestore 데이터를 Export/Import 하는 대신 **신규 슬랙 워크스페이스에서 처음부터 적재하거나 주기적 증분 업데이트**할 때 사용합니다.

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

### 5.3 Firestore `slack_embeddings` 문서 스키마
| 필드명 | 타입 | 설명 |
| :--- | :--- | :--- |
| `channel` | `string` | 슬랙 채널명 (`FieldFilter("channel", "in", ...)` 10개 단위 분할 조회 대상) |
| `author` | `string` | 루트 메시지 작성자명 |
| `created_at` | `string` | 루트 메시지 작성 시각 KST (`YYYY-MM-DD HH:MM:SS`) |
| `thread_ts` | `string` | 슬랙 원본 타임스탬프 |
| `reply_count` | `number` | 스레드 댓글 수 |
| `summary` | `string` | 첫 줄 요약 (최대 160자) |
| `text` | `string` | 루트 본문 + `--- 스레드 댓글 (N개) ---` + `• [YYYY-MM-DD HH:MM:SS 작성자]: ...` 통합 원문 |
| `embedding` | `Vector(768)` | `text-embedding-004` 768차원 `google.cloud.firestore_v1.vector.Vector` |

### 5.4 슬랙 수집(`download_slack_threads.py`) & 임베딩 적재(`embed_and_upload_firestore.py`)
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
| `gcloud firestore export/import` 실행 시 `PERMISSION_DENIED` | 기존/신규 프로젝트의 `gcp-sa-firestore` 서비스 에이전트에 GCS 버킷 권한 누락 | **Step 2.2** 실행: 기존 SA에 `roles/storage.objectAdmin`, 신규 SA에 `roles/storage.objectViewer` 부여 |
| Gemini 4 모델 호출 시 `404 NOT_FOUND` 또는 `403 PERMISSION_DENIED` | Gemini 4(`gemini-4-*`)는 글로벌 엔드포인트(`locations/global`) 전용이며, 런타임 SA에 `roles/aiplatform.user` 필요 | **Step 3**에서 `roles/aiplatform.user` 부여 및 `GOOGLE_CLOUD_PROJECT=NEW_PROJECT_ID` 설정 확인 (브라우저 `localStorage`에 구 프로젝트 ID가 캐시된 경우 UI `[⚙️ AI 연결 설정]`에서 프로젝트 ID를 비우고 저장) |
| Cloud Run `--source .` 배포 시 `Container import failed` 또는 권한 오류 | 한글 임시 엑셀 파일 포함 또는 Cloud Build/Artifact Registry 권한 누락 | `.gcloudignore`/`.dockerignore`에 `backend/generated_docs/`, `data/` 포함 확인 및 **Step 3**의 `roles/run.builder`, `roles/artifactregistry.writer` 부여 |
| 온보딩 포털에서 아키텍처 다이어그램 이미지가 깨짐 | Outline `/api/attachments.redirect` 인증 필요 | `main_agent_service`의 `OUTLINE_API_KEY` 유효성 및 `onboarding_service`의 `MAIN_AGENT_URL` 확인 |
| 질문 의도 분석이 느리거나 `rule_fallback`으로 전환됨 | 의도 분석기에 `gemini-4-*` 등 대형 모델이 지정되거나 5.5초 타임아웃 발생 | `intent_router.py`는 자동으로 고속 경량 모델(`gemini-3.5-flash-lite`)을 사용하므로 Vertex AI `aiplatform.googleapis.com` 활성화 및 `roles/aiplatform.user` 권한 확인 |
