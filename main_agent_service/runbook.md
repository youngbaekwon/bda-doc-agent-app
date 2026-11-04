# 📘 BDA 통합 운영 에이전트 & 신규 인력 온보딩 포털 — 종합 운영 및 타 프로젝트 이관 런북 (Runbook)

본 문서는 **메인 BDA 통합 운영 에이전트(`main_agent_service`)**와 **신규 인력 온보딩 포털 서비스(`onboarding_service`)**의 전체 아키텍처, **Slack API 데이터 수집 → Vertex AI 임베딩 → Firestore 벡터 DB 구축**, **Outline 위키 연동**, **Cloud Run 배포 및 빌드 히스토리(최근 2개 유지) 관리**, 그리고 **타 GCP 프로젝트로의 전체 이관(Migration) 절차**를 상세히 기술한 표준 엔지니어링 런북입니다.

---

## 🏗️ 1. 시스템 아키텍처 및 폴더 분리 구조

### 1.1 2-Service 상호 동작 아키텍처
본 시스템은 역할과 접근 대상에 따라 **완전히 분리된 2개의 독립 서비스 폴더**로 구성되며, HTTP REST API를 통해 실시간 상호 동작합니다.

```mermaid
flowchart LR
    subgraph Users["사용자 그룹"]
        U1["신규 투입 인력 (다중 사용자)<br/>URL만으로 즉시 접속"]
        U2["운영 엔지니어 / 관리자<br/>작업계획서 생성 · AI 키 설정"]
    end

    subgraph Onboarding["1. 온보딩 포털 서비스 (onboarding_service)"]
        OB_UI["React 온보딩 가이드북 UI<br/>(DQA · DHS · SCOUTER · 공통)"]
        OB_BFF["FastAPI BFF 서버<br/>(Port 8001 / Cloud Run)"]
        OB_UI --> OB_BFF
    end

    subgraph MainAgent["2. 메인 BDA Agent 서비스 (main_agent_service)"]
        MA_UI["메인 Agent 웹 UI<br/>(작업계획서 · Q&A · AI 설정)"]
        MA_API["Supervisor Orchestrator<br/>(Port 8000 / Cloud Run)"]
        SUB["전담 SubAgents<br/>(Onboarding / QA / WorkPlan / History)"]
        EXCEL["openpyxl 표준 작업계획서 생성기<br/>(standard_work_plan_template.xlsx)"]
        MA_UI --> MA_API
        MA_API --> SUB
        SUB --> EXCEL
    end

    subgraph External["사내 지식베이스 & AI 인프라"]
        OUTLINE["사내 Outline 위키 API<br/>(docs.opsman.kr)"]
        FS["Google Cloud Firestore<br/>(slack_embeddings 컬렉션 · 768차원 벡터)"]
        GEMINI["Vertex AI / Gemini API<br/>(LLM 추론 & text-embedding-004)"]
    end

    U1 --> OB_UI
    U2 --> MA_UI
    OB_BFF -- "HTTP REST 프록시 연동<br/>(/api/onboarding/*, /api/chat)" --> MA_API
    SUB --> OUTLINE
    SUB --> FS
    SUB --> GEMINI
```

### 1.2 전체 디렉터리 구조
두 서비스는 코드 의존성 없이 각각 독립된 `Dockerfile`, `requirements.txt`, `deploy_cloudrun.bat`을 보유합니다.

```text
bda_doc_agent_app/
├── deploy_cloudrun.bat                 # 루트 통합 배포 스크립트 (두 서비스 순차 배포 + 최근 2개 빌드만 유지)
├── runbook.md                          # 종합 운영 및 타 프로젝트 이관 런북 (본 문서)
├── README.md                           # 프로젝트 요약 안내서
│
├── main_agent_service/                 # [서비스 1] 메인 BDA 통합 운영 에이전트 (Port 8000 / bda-doc-agent)
│   ├── backend/
│   │   ├── main.py                     # FastAPI 엔드포인트 (/api/chat, /api/onboarding/*, /api/ai-config 등)
│   │   ├── agent.py                    # DocumentGenAgent (Supervisor & 중앙 AI 설정 관리)
│   │   ├── subagents.py                # IntentRouter 및 4대 전문 SubAgent (Onboarding / QA / WorkPlan / History)
│   │   ├── outline_client.py           # 사내 Outline 위키 API 연동, 문서 트리 탐색, 첨부 다이어그램 프록시
│   │   ├── firestore_client.py         # Firestore 768차원 벡터 검색(find_nearest) + 채널 하이브리드 검색 엔진
│   │   ├── gemini_client.py            # Google AI Studio & Vertex AI(AQ.* 키 자동 감지) 통합 호출기
│   │   ├── excel_generator.py          # 사내 표준 작업계획서(.xlsx) 원본 서식 매핑 빌더
│   │   └── session_store.py            # 멀티턴 대화 세션 관리
│   ├── frontend/index.html             # 메인 Agent 웹 UI (React 18 + Tailwind CSS)
│   ├── templates/                      # 사내 표준 작업계획서 엑셀 원본 템플릿 (standard_work_plan_template.xlsx)
│   ├── data/                           # 중앙 AI 설정(server_ai_config.json) 및 세션 저장 폴더
│   ├── Dockerfile                      # 메인 Agent 전용 컨테이너 빌드 명세
│   ├── .dockerignore / .gcloudignore   # 빌드/업로드 제외 규칙 (generated_docs/*.xlsx 등 제외)
│   ├── requirements.txt                # 메인 Agent 파이썬 패키지 의존성
│   ├── .env / .env.example             # Outline / Firestore / Vertex AI 환경변수
│   ├── run.py / run.bat                # 로컬 단독 실행 스크립트 (Port 8000)
│   └── deploy_cloudrun.bat             # 메인 Agent 단독 Cloud Run 배포 + 히스토리 정리(최근 2개 유지)
│
└── onboarding_service/                 # [서비스 2] 신규 인력 온보딩 포털 (Port 8001 / bda-onboarding-portal)
    ├── main.py                         # 경량 FastAPI BFF 서버 (MAIN_AGENT_URL로 API 프록시)
    ├── frontend/index.html             # 온보딩 가이드북 + 중앙 팝업 문서/다이어그램 뷰어 + AI 멘토 채팅 UI
    ├── Dockerfile                      # 온보딩 포털 전용 독립 컨테이너 빌드 명세
    ├── .dockerignore / .gcloudignore   # 빌드/업로드 제외 규칙
    ├── requirements.txt                # 경량 패키지 목록 (fastapi, uvicorn, httpx, pydantic, python-dotenv)
    ├── .env / .env.example             # MAIN_AGENT_URL 설정
    ├── run.py / run.bat                # 로컬 단독 실행 스크립트 (Port 8001)
    └── deploy_cloudrun.bat             # 온보딩 포털 단독 Cloud Run 배포 + 히스토리 정리(최근 2개 유지)
```

---

## 🔗 2. 사내 Outline 위키(Wiki) 연동 상세 가이드

### 2.1 Outline API Key 발급 및 환경변수 설정
1. 사내 Outline 위키(`https://docs.opsman.kr`)에 로그인합니다.
2. 좌측 하단 프로필 클릭 → **Settings(설정)** → **API** 메뉴로 이동합니다.
3. **[New API Key]** 버튼을 클릭하여 키(`ol_api_...` 형식)를 발급받습니다.
4. `main_agent_service/.env` 파일(및 Cloud Run 환경변수)에 아래 값을 설정합니다.
   ```ini
   OUTLINE_API_KEY=ol_api_발급받은키입력
   OUTLINE_API_URL=https://docs.opsman.kr/api
   OUTLINE_VERIFY_SSL=true
   OUTLINE_READ_ONLY=true
   ```

### 2.2 Outline 컬렉션 및 과제별 폴더 ID 구조 (`outline_client.py`)
`main_agent_service/backend/outline_client.py`는 작업계획서 폴더뿐만 아니라 과제 전반의 위키 트리를 탐색합니다. 타 위키 인스턴스로 이관 시 아래 상수를 변경합니다.

| 상수명 | 현재 설정값 (UUID) | 설명 |
| :--- | :--- | :--- |
| `BDA_COLLECTION_ID` | `b490a32c-f62e-4f08-9e14-9b7a2f1584f9` | `[삼성전자] BigData Analytics` 전체 컬렉션 ID (`collections.documents` 트리 조회용) |
| `PROJECT_ROOT_FOLDER_IDS["COMMON"]` | `3366ec94-...` (0. 프로젝트 관리)<br/>`508f3023-...` (Onboarding)<br/>`0d45e9cf-...` (2. DevOps) | Day-1 공통 환경 세팅, 티켓/배포 원칙, 리소스 네이밍 규칙 루트 폴더 |
| `PROJECT_ROOT_FOLDER_IDS["DQA"]` | `f2b40bb5-...` (1.5 DQA)<br/>`1d359593-...` (91-02. DQA 인수인계) | DQA 아키텍처(TA/DE), CL/Regular 파이프라인, 게이트웨이, 모니터링, 인수인계서 |
| `PROJECT_ROOT_FOLDER_IDS["DHS"]` | `6cc1058d-...` (1.7 DHS)<br/>`416fa36a-...` (1.6 Scouter 내 DHS 문서) | DHS 아키텍처, SLO/SLI, Grafana(DIR-alert) 모니터링, 서버/SQL 목록, 인수인계서 |
| `PROJECT_ROOT_FOLDER_IDS["SCOUTER"]` | `416fa36a-...` (1.6 Scouter)<br/>`2484da3e-...` (91-05. SCOUTER 인수인계) | Scouter(DIR) 아키텍처, Grafana/Niffler 관제, Jenkins 설정, 헬스체크 런북 |
| `WORK_PLAN_FOLDER_IDS` | `1c157d71-...` (DQA 26년)<br/>`199ced85-...` (DHS/Scouter 26년) | 과제별 최신 작업계획서 문서를 실시간 조회하는 상위 폴더 ID |

### 2.3 Outline 사용되는 주요 API 엔드포인트
- **`POST /api/collections.documents`**: 컬렉션 전체 하위 문서 트리 구조를 조회하여 과제별 문서를 동적으로 발굴합니다.
- **`POST /api/documents.info`**: 특정 문서 UUID의 마크다운 원문(`text`), 제목(`title`), URL(`url`), 수정일(`updatedAt`)을 가져옵니다.
- **`POST /api/documents.search`**: 키워드 기반으로 위키 문서를 전문 검색합니다.
- **`GET /api/attachments.redirect?id={UUID}`**: 문서 내 첨부된 아키텍처 다이어그램 이미지를 `Authorization: Bearer {OUTLINE_API_KEY}` 헤더로 조회하여 온보딩 포털(`/api/onboarding/attachment/{id}`)로 프록시 서빙합니다.

---

## 💬 3. Slack API 연동 및 슬랙 데이터 다운로드 파이프라인

메인 에이전트가 과거 장애 대응 이력, 권한/방화벽/프록시 설정 사례, 최근 수행 작업을 답변할 수 있는 핵심 원천은 **사내 운영 슬랙 채널의 스레드 히스토리**입니다.

### 3.1 Slack App 생성 및 권한(Bot Token Scopes) 설정
1. [Slack API 관리 콘솔](https://api.slack.com/apps)에 접속하여 **[Create New App]** → **From scratch**를 선택합니다.
2. **OAuth & Permissions** 메뉴의 **Scopes (Bot Token Scopes)** 섹션에서 아래 권한을 추가합니다:
   - `channels:read` (퍼블릭 채널 목록 조회)
   - `channels:history` (퍼블릭 채널 메시지 및 스레드 댓글 읽기)
   - `groups:read` (프라이빗 운영 채널 목록 조회)
   - `groups:history` (프라이빗 운영 채널 메시지 및 스레드 댓글 읽기)
   - `users:read` (작성자 User ID `<@U...>`를 실제 이름으로 매핑)
3. 워크스페이스에 앱을 설치(**Install to Workspace**)하고 **`xoxb-...` 형태의 Bot User OAuth Token**을 발급받습니다.
4. 데이터를 수집할 대상 채널에 해당 Slack 봇을 초대합니다 (`/invite @봇이름`).

### 3.2 과제별 수집 대상 핵심 슬랙 채널 (`PROJECT_OPS_CHANNELS`)
| 과제 구분 | 수집 대상 슬랙 채널명 | 주요 용도 |
| :--- | :--- | :--- |
| **DQA** | `cloit-in-dqa`, `dqa_bespin_ops`, `dqa-정규잡-운영`, `dqa-ingest-ops`, `dqa-mits`, `cloit-in-dqa-monitor`, `dqa-gcp-alarm` | DQA TA/DE 운영 요청, 고객사 협업, 정규 배치/수집 이슈, 보안점검 |
| **DHS** | `dhs-op`, `dhs-jira-noti`, `dhs-data-ops`, `scouter-service-alert`, `cloit-in-devops` | DHS 운영 문의, Jira 티켓 알림, 데이터/인프라 작업 논의 |
| **SCOUTER** | `dhs-op`, `dhs-jira-noti`, `scouter-service-alert`, `cloit-in-devops`, `cloit-in-all` | Scouter(DIR) 서비스 알람, 배포/인프라 변경, 장애 대응 |
| **BDA 공통** | `cloit-in-sa`, `cloit-in-devops`, `sadmin`, `sa-ops`, `sa-service-ops`, `cloit-in-bda-ta` | 공통 데브옵스(Grafana, ArgoCD, Jenkins), 전사 보안취약점 대응 |

### 3.3 슬랙 채널 메시지 및 스레드 댓글 다운로드 스크립트 (`download_slack_threads.py`)
`FirestoreClient`가 스레드 문맥과 댓글 시각(`• [YYYY-MM-DD HH:MM:SS 작성자]: ...`)을 정확히 파싱할 수 있도록, 루트 메시지와 대댓글(`conversations.replies`)을 하나의 스레드 문서로 병합하여 JSONL로 저장하는 표준 수집 코드입니다.

```python
import os
import json
import time
import datetime
import httpx

SLACK_BOT_TOKEN = os.getenv("SLACK_BOT_TOKEN", "xoxb-your-slack-bot-token")
TARGET_CHANNELS = [
    "cloit-in-dqa", "dqa_bespin_ops", "dqa-정규잡-운영", "dqa-ingest-ops", "dqa-mits",
    "dhs-op", "dhs-jira-noti", "dhs-data-ops", "scouter-service-alert",
    "cloit-in-devops", "sadmin", "cloit-in-sa", "sa-ops"
]
HEADERS = {"Authorization": f"Bearer {SLACK_BOT_TOKEN}"}


def ts_to_kst_str(ts_val: str) -> str:
    dt = datetime.datetime.fromtimestamp(float(ts_val), tz=datetime.timezone(datetime.timedelta(hours=9)))
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def fetch_user_map(client: httpx.Client) -> dict:
    users = {}
    cursor = None
    while True:
        params = {"limit": 200}
        if cursor:
            params["cursor"] = cursor
        r = client.get("https://slack.com/api/users.list", headers=HEADERS, params=params).json()
        for m in r.get("members", []):
            uid = m.get("id")
            profile = m.get("profile", {})
            users[uid] = profile.get("real_name") or profile.get("display_name") or m.get("name") or uid
        cursor = r.get("response_metadata", {}).get("next_cursor")
        if not cursor:
            break
    return users


def fetch_channel_id_map(client: httpx.Client) -> dict:
    ch_map = {}
    cursor = None
    while True:
        params = {"types": "public_channel,private_channel", "limit": 200}
        if cursor:
            params["cursor"] = cursor
        r = client.get("https://slack.com/api/conversations.list", headers=HEADERS, params=params).json()
        for ch in r.get("channels", []):
            ch_map[ch["name"]] = ch["id"]
        cursor = r.get("response_metadata", {}).get("next_cursor")
        if not cursor:
            break
    return ch_map


def download_channel_threads(output_jsonl: str = "slack_threads_export.jsonl"):
    with httpx.Client(timeout=20.0) as client, open(output_jsonl, "w", encoding="utf-8") as out_f:
        user_map = fetch_user_map(client)
        ch_map = fetch_channel_id_map(client)

        for ch_name in TARGET_CHANNELS:
            ch_id = ch_map.get(ch_name)
            if not ch_id:
                print(f"[SKIP] 채널을 찾을 수 없음: {ch_name}")
                continue

            print(f"[COLLECT] #{ch_name} ({ch_id}) 수집 시작...")
            cursor = None
            while True:
                params = {"channel": ch_id, "limit": 100}
                if cursor:
                    params["cursor"] = cursor
                res = client.get("https://slack.com/api/conversations.history", headers=HEADERS, params=params).json()
                messages = res.get("messages", [])

                for msg in messages:
                    # 스레드 댓글이면서 루트가 아닌 메시지는 건너뜀 (루트에서 replies로 일괄 수집)
                    thread_ts = msg.get("thread_ts")
                    ts = msg.get("ts")
                    if thread_ts and thread_ts != ts:
                        continue

                    author = user_map.get(msg.get("user", ""), msg.get("username", "담당자"))
                    created_at = ts_to_kst_str(ts)
                    root_text = (msg.get("text") or "").strip()
                    reply_count = int(msg.get("reply_count") or 0)

                    full_text = f"[{created_at}] {author} (#{ch_name}):\n{root_text}"

                    # 스레드 댓글이 존재하면 conversations.replies 호출하여 병합
                    if reply_count > 0:
                        time.sleep(0.6)  # Slack API Tier 3 Rate Limit 준수
                        rep_res = client.get(
                            "https://slack.com/api/conversations.replies",
                            headers=HEADERS,
                            params={"channel": ch_id, "ts": ts, "limit": 100},
                        ).json()
                        replies = rep_res.get("messages", [])[1:]  # 첫 번째(루트) 제외
                        if replies:
                            reply_lines = [f"\n\n--- 스레드 댓글 ({len(replies)}건) ---"]
                            for rep in replies:
                                r_author = user_map.get(rep.get("user", ""), rep.get("username", "담당자"))
                                r_time = ts_to_kst_str(rep.get("ts", ts))
                                r_text = (rep.get("text") or "").strip()
                                reply_lines.append(f"• [{r_time} {r_author}]: {r_text}")
                            full_text += "\n".join(reply_lines)

                    doc_record = {
                        "id": f"{ch_name}_{ts.replace('.', '_')}",
                        "channel": ch_name,
                        "author": author,
                        "created_at": created_at,
                        "thread_ts": ts,
                        "reply_count": reply_count,
                        "summary": root_text.split("\n")[0][:160],
                        "text": full_text,
                    }
                    out_f.write(json.dumps(doc_record, ensure_ascii=False) + "\n")

                cursor = res.get("response_metadata", {}).get("next_cursor")
                if not cursor:
                    break
                time.sleep(0.5)


if __name__ == "__main__":
    download_channel_threads()
```

---

## 🧠 4. 텍스트 임베딩 생성 및 Firestore 적재 · 벡터 인덱스 구축

수집된 슬랙 스레드 JSONL 데이터를 **Vertex AI `text-embedding-004` (768차원)** 모델로 임베딩하여 Google Cloud Firestore(`slack_embeddings` 컬렉션)에 적재합니다.

### 4.1 Firestore `slack_embeddings` 컬렉션 문서 스키마
[`firestore_client.py`](file:///c:/workspace/work_projects/bda_doc_agent_app/main_agent_service/backend/firestore_client.py)에서 조회하는 필수 필드 구조는 다음과 같습니다.

| 필드명 | 타입 | 설명 및 예시 |
| :--- | :--- | :--- |
| `channel` | `string` | 슬랙 채널명 (예: `"cloit-in-dqa"`, `"dhs-op"`, `"sadmin"`) — 채널 필터링 인덱스 대상 |
| `author` | `string` | 루트 메시지 작성자명 (예: `"홍길동"`) |
| `created_at` | `string` | 루트 메시지 작성 시각 KST (예: `"2026-10-25 14:22:10"`) |
| `thread_ts` | `string` | 슬랙 원본 타임스탬프 (예: `"1729833730.123456"`) |
| `reply_count` | `number` | 스레드 댓글 수 (예: `5`) |
| `summary` | `string` | 스레드 첫 줄 요약 텍스트 (최대 160자, 중복 알람 제거 및 제목 표시용) |
| `text` | `string` | 루트 본문 + `--- 스레드 댓글 (N건) ---` + `• [YYYY-MM-DD HH:MM:SS 작성자]: ...` 통합 원문 |
| `embedding` | `Vector(768)` | `google.cloud.firestore_v1.vector.Vector` 타입으로 저장된 768차원 실수 배열 |

### 4.2 Vertex AI 임베딩 생성 및 Firestore 일괄 적재 스크립트 (`embed_and_upload_firestore.py`)

```python
import os
import json
import time
import httpx
import google.auth
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.cloud import firestore
from google.cloud.firestore_v1.vector import Vector

PROJECT_ID = os.getenv("FIRESTORE_PROJECT_ID", "turing-outrider-509407-d7")
COLLECTION_NAME = os.getenv("FIRESTORE_COLLECTION", "slack_embeddings")
EMBEDDING_MODEL = "text-embedding-004"


def get_access_token() -> str:
    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    if not creds.valid:
        creds.refresh(GoogleAuthRequest())
    return creds.token


def generate_embeddings_batch(texts: list[str], token: str) -> list[list[float]]:
    url = (
        f"https://aiplatform.googleapis.com/v1/projects/{PROJECT_ID}"
        f"/locations/global/publishers/google/models/{EMBEDDING_MODEL}:predict"
    )
    instances = [{"content": (t or "")[:2000]} for t in texts]
    resp = httpx.post(
        url,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"instances": instances},
        timeout=30.0,
    )
    resp.raise_for_status()
    preds = resp.json().get("predictions", [])
    return [p["embeddings"]["values"] for p in preds]


def upload_jsonl_to_firestore(input_jsonl: str = "slack_threads_export.jsonl"):
    db = firestore.Client(project=PROJECT_ID)
    col_ref = db.collection(COLLECTION_NAME)
    token = get_access_token()

    records = []
    with open(input_jsonl, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                records.append(json.loads(line))

    batch_size = 50
    for i in range(0, len(records), batch_size):
        chunk = records[i : i + batch_size]
        texts_for_embed = [f"[{r['channel']}] {r['summary']}\n{r['text'][:1500]}" for r in chunk]
        vectors = generate_embeddings_batch(texts_for_embed, token)

        batch = db.batch()
        for rec, vec in zip(chunk, vectors):
            doc_ref = col_ref.document(rec["id"])
            payload = {
                "channel": rec["channel"],
                "author": rec["author"],
                "created_at": rec["created_at"],
                "thread_ts": rec["thread_ts"],
                "reply_count": rec["reply_count"],
                "summary": rec["summary"],
                "text": rec["text"],
                "embedding": Vector(vec),  # 반드시 Firestore Vector 타입으로 래핑하여 저장
            }
            batch.set(doc_ref, payload, merge=True)
        batch.commit()
        print(f"[UPLOADED] {i + len(chunk)} / {len(records)} 완료")
        time.sleep(0.2)


if __name__ == "__main__":
    upload_jsonl_to_firestore()
```

### 4.3 Firestore 768차원 벡터 인덱스 생성 명령어
Firestore에서 `find_nearest(vector_field="embedding", distance_measure=DistanceMeasure.COSINE)` 쿼리를 수행하려면 대상 GCP 프로젝트에서 아래 `gcloud` 명령어로 벡터 인덱스를 생성해야 합니다.

```bash
gcloud firestore indexes composite create \
  --project=NEW_PROJECT_ID \
  --collection-group=slack_embeddings \
  --query-scope=COLLECTION \
  --field-config=field-path=embedding,vector-config='{"dimension":"768","flat": "{}"}'
```
> **참고**: 벡터 인덱스 빌드가 진행 중(`currently building`)이거나 아직 생성되지 않은 상태에서도, [`FirestoreClient`](file:///c:/workspace/work_projects/bda_doc_agent_app/main_agent_service/backend/firestore_client.py#L296-L299)는 자동으로 `firestore_channel_hybrid`(운영 채널 인메모리 캐시 + 고신호 기술 키워드/스레드 가중치 검색) 모드로 무중단 전환되어 정상 답변을 제공합니다.

---

## 🚀 5. 타 GCP 프로젝트로의 전체 이관(Migration) 단계별 가이드

새로운 GCP 프로젝트(예: `NEW_PROJECT_ID`)로 본 시스템을 이관할 때 아래 5단계를 순서대로 수행합니다.

### Step 1: 신규 GCP 프로젝트 필수 API 활성화
```bash
gcloud config set project NEW_PROJECT_ID

gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  firestore.googleapis.com \
  aiplatform.googleapis.com
```

### Step 2: Firestore 데이터베이스 생성 및 기존 슬랙 임베딩 데이터 이관
기존 프로젝트(`turing-outrider-509407-d7`)의 `slack_embeddings` 데이터를 신규 프로젝트로 그대로 복제하려면 GCS 버킷을 경유하여 Export / Import를 수행합니다(또는 3~4장의 스크립트로 신규 적재).

```bash
# 1. 신규 프로젝트에 Firestore Native 모드 데이터베이스 생성 (서울 리전)
gcloud firestore databases create --location=asia-northeast3 --type=firestore-native --project=NEW_PROJECT_ID

# 2. 기존 프로젝트에서 GCS 버킷으로 백업 추출
gcloud firestore export gs://YOUR_MIGRATION_BUCKET/firestore_export \
  --collection-ids=slack_embeddings \
  --project=turing-outrider-509407-d7

# 3. 신규 프로젝트의 Firestore로 데이터 임포트
gcloud firestore import gs://YOUR_MIGRATION_BUCKET/firestore_export \
  --project=NEW_PROJECT_ID

# 4. 신규 프로젝트에 768차원 벡터 인덱스 생성
gcloud firestore indexes composite create \
  --project=NEW_PROJECT_ID \
  --collection-group=slack_embeddings \
  --query-scope=COLLECTION \
  --field-config=field-path=embedding,vector-config='{"dimension":"768","flat": "{}"}'
```

### Step 3: Cloud Run 기본 서비스 계정에 권한(IAM) 부여
Cloud Run 컨테이너가 별도 JSON 키 파일 없이 ADC(Application Default Credentials)로 Firestore 조회 및 Vertex AI 임베딩 호출을 수행할 수 있도록 런타임 서비스 계정에 권한을 부여합니다.

```bash
# 프로젝트 번호 조회
PROJECT_NUM=$(gcloud projects describe NEW_PROJECT_ID --format="value(projectNumber)")
SA_EMAIL="${PROJECT_NUM}-compute@developer.gserviceaccount.com"

# Firestore 읽기/쓰기 및 Vertex AI 호출 권한 부여
gcloud projects add-iam-policy-binding NEW_PROJECT_ID \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/datastore.user"

gcloud projects add-iam-policy-binding NEW_PROJECT_ID \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/aiplatform.user"
```

### Step 4: 환경변수 및 배포 스크립트의 프로젝트 ID 변경
1. [`main_agent_service/.env`](file:///c:/workspace/work_projects/bda_doc_agent_app/main_agent_service/.env):
   ```ini
   OUTLINE_API_KEY=ol_api_...
   OUTLINE_API_URL=https://docs.opsman.kr/api
   OUTLINE_VERIFY_SSL=true
   OUTLINE_READ_ONLY=true
   FIRESTORE_PROJECT_ID=NEW_PROJECT_ID
   FIRESTORE_COLLECTION=slack_embeddings
   VERTEX_GEMINI_API_KEY=AQ.Ab8...
   ```
2. [`main_agent_service/deploy_cloudrun.bat`](file:///c:/workspace/work_projects/bda_doc_agent_app/main_agent_service/deploy_cloudrun.bat) 및 [`onboarding_service/deploy_cloudrun.bat`](file:///c:/workspace/work_projects/bda_doc_agent_app/onboarding_service/deploy_cloudrun.bat) 상단의 `set PROJECT_ID=NEW_PROJECT_ID` 값을 신규 프로젝트 ID로 변경합니다.

### Step 5: Cloud Run 배포 실행 및 동작 확인
루트 폴더에서 통합 배포 스크립트를 실행하면 `main_agent_service`(`bda-doc-agent`) 배포 후 생성된 URL을 자동으로 조회하여 `onboarding_service`(`bda-onboarding-portal`)의 `MAIN_AGENT_URL` 환경변수로 주입해 배포합니다.

```powershell
.\deploy_cloudrun.bat
```

---

## 🧹 6. 빌드/리비전 히스토리 관리 (최근 2개만 유지)

Cloud Run 리비전 및 Artifact Registry(`cloud-run-source-deploy`) 컨테이너 이미지가 무한정 누적되어 스토리지 비용이 발생하는 것을 방지하기 위해, 각 서비스의 [`deploy_cloudrun.bat`](file:///c:/workspace/work_projects/bda_doc_agent_app/main_agent_service/deploy_cloudrun.bat) 배포 완료 시점에 자동으로 **최신 2개 리비전 및 최신 2개 컨테이너 이미지만 남기고 이전 빌드를 삭제**하도록 구성되어 있습니다.

수동으로 정리할 때의 명령어는 다음과 같습니다:
```powershell
# 1. Cloud Run 리비전 최근 2개만 남기고 삭제 (예: bda-doc-agent)
for /f "skip=2 delims=" %r in ('gcloud run revisions list --service=bda-doc-agent --region=asia-northeast3 --project=turing-outrider-509407-d7 --sort-by="~metadata.creationTimestamp" --format="value(metadata.name)"') do gcloud run revisions delete %r --region=asia-northeast3 --project=turing-outrider-509407-d7 --quiet

# 2. Artifact Registry 이미지 최근 2개만 남기고 삭제
for /f "skip=2 tokens=1,2" %a in ('gcloud artifacts docker images list asia-northeast3-docker.pkg.dev/turing-outrider-509407-d7/cloud-run-source-deploy/bda-doc-agent --sort-by="~UPDATE_TIME" --format="value(PACKAGE,DIGEST)"') do gcloud artifacts docker images delete "%a@%b" --delete-tags --quiet
```

---

## 🔧 7. 주요 트러블슈팅 가이드

| 증상 | 원인 | 해결 방법 |
| :--- | :--- | :--- |
| Cloud Run 배포 시 `Container import failed` 발생 | Windows 환경에서 `backend/generated_docs/` 내 한글 파일명(`.xlsx`)이 소스 압축에 포함될 때 인코딩 충돌 발생 | `main_agent_service/.gcloudignore` 및 `.dockerignore`에 `backend/generated_docs/`와 `data/`가 포함되어 있는지 확인 |
| 온보딩 포털에서 질문 시 `403 PERMISSION_DENIED` 발생 | `AQ.`로 시작하는 Vertex AI Express/Agent Platform API 키를 `aistudio` 엔드포인트(`generativelanguage.googleapis.com`)로 호출 | `gemini_client.py`가 `AQ.` 접두사를 자동 감지하여 `aiplatform.googleapis.com`으로 라우팅함. 메인 Agent 화면 우측 상단 `[AI 모델 설정]`에서 `Vertex AI` 선택 후 키 저장 |
| 온보딩 포털에서 아키텍처 다이어그램 이미지가 깨짐 | Outline의 `/api/attachments.redirect?id=...`는 Outline 인증 토큰이 필요함 | 백엔드 `/api/onboarding/attachment/{id}` 프록시 엔드포인트가 서버의 `OUTLINE_API_KEY`로 이미지를 대신 가져와 반환하므로 `OUTLINE_API_KEY` 유효성 확인 |
| 신규 프로젝트 이관 후 Firestore 검색 결과가 비어 있음 | 신규 프로젝트에 `slack_embeddings` 컬렉션이 없거나 Cloud Run 서비스 계정에 `roles/datastore.user` 권한 누락 | 5장 Step 2(Firestore Import) 및 Step 3(IAM 권한 바인딩) 수행 후 `/api/health` 응답의 `firestore_project` 확인 |
