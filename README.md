# BDA 사내 작업계획서 자동 작성 & 운영 Q&A Document Agent (`bda_doc_agent_app`)

사내 **Outline 위키(`https://docs.opsman.kr`)**의 최신 작업계획서·런북과 **Google Cloud Firestore(`slack_embeddings`, 52,700+ 사내 슬랙 운영 스레드)**를 과제별(`DQA`, `SCOUTER`, `DHS`, `BDA` 등)로 실시간 하이브리드 검색(Dual RAG)하여:
1. **클라우드 인프라 기술/운영 질의응답(Q&A)**을 수행하고,
2. **사내 표준 원본 서식 엑셀(`.xlsx`) 양식을 100% 보존**하여 작업계획서를 자동 생성하는 **React + FastAPI 풀스택 애플리케이션**입니다.

---

## 📁 프로젝트 폴더 구조

```text
bda_doc_agent_app/
├── .env                       # Outline API 및 Firestore 연동 환경변수 설정
├── .env.example               # 환경변수 설정 템플릿
├── requirements.txt           # 파이썬 의존성 패키지 목록
├── run.py                     # 🚀 원클릭 서버 실행기 (브라우저 자동 오픈)
├── data/                      # 📊 사내 티켓 엑셀 DB 및 세션 대화 내역 저장소
│   ├── chat_sessions.json     # 세션별 대화 목록 영구 저장 파일
│   └── BDA_DQA_SCOUTER_작업계획서_및_개선과제_상세_202609_수정.xlsx
├── templates/                 # 📑 사내 실제 표준 엑셀 원본 서식
│   └── standard_work_plan_template.xlsx
├── backend/
│   ├── main.py                # FastAPI 웹 서버 & REST API (/api/chat, /api/sessions, /api/download 등)
│   ├── agent.py               # 🎯 Supervisor 오케스트레이터 에이전트 (DocumentGenAgent)
│   ├── session_store.py       # 💾 세션 상태, 슬롯 추출 및 대화 내역 파일 영구 저장소 (SessionStore)
│   ├── subagents/             # 🤖 기능별 전문 서브 에이전트 패키지
│   │   ├── __init__.py
│   │   ├── intent_router.py   # 의도 분류기(IntentRouter) 및 마크다운 표/문맥 쿼리 파서
│   │   ├── history_subagent.py# [SubAgent 1] 과제별 최근 작업계획서 목록/이력 조회 (WorkPlanHistorySubAgent)
│   │   ├── qa_subagent.py     # [SubAgent 2] 기술/운영 Q&A 및 멀티턴 Dual-RAG 답변 (TechSupportQASubAgent)
│   │   └── workplan_subagent.py# [SubAgent 3] 작업계획서 필수 슬롯 수집 및 엑셀 생성 (WorkPlanGeneratorSubAgent)
│   ├── outline_client.py      # 실시간 Outline 위키 API 검색 및 최신 작업계획서 조회 클라이언트
│   ├── firestore_client.py    # 🔥 Firestore(slack_embeddings) 768차원 벡터 + 운영 채널 하이브리드 검색 엔진
│   ├── gemini_client.py       # Google AI Studio & Vertex AI 통합 Gemini 호출 엔진
│   ├── ticket_repository.py   # 로컬 엑셀 티켓 저장소 (Outline 오프라인 시 Fallback)
│   ├── excel_generator.py     # 사내 표준 엑셀 작업계획서 동적 빌더 (openpyxl)
│   └── generated_docs/        # 생성된 작업계획서 엑셀 파일 저장소
└── frontend/
    └── index.html             # ⚛️ React 18 + Tailwind CSS 모던 채팅 SPA 웹앱 (세션 목록 사이드바 포함)
```

---

## 🚀 로컬 실행 방법

터미널(PowerShell 또는 VS Code 터미널)에서 프로젝트 루트 경로로 이동한 뒤 아래 두 가지 방법 중 하나로 실행할 수 있습니다.

### 방법 1. Uvicorn 서버 실행 (코드 수정 시 자동 리로드 권장)
```powershell
cd C:\workspace\work_projects\bda_doc_agent_app
python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000 --reload
```

### 방법 2. 원클릭 실행 스크립트 (`run.py` - 브라우저 자동 오픈)
```powershell
cd C:\workspace\work_projects\bda_doc_agent_app
python run.py
```

- 서버 기동 후 웹 브라우저에서 아래 주소로 접속합니다:
  👉 **`http://localhost:8000`**

---

## ⚙️ 환경변수 설정 (`.env`)

```ini
# Outline API 설정 (사내 위키 실시간 검색 및 최신 작업계획서 조회)
OUTLINE_API_KEY=ol_api_...
OUTLINE_API_URL=https://docs.opsman.kr/api
OUTLINE_VERIFY_SSL=true
OUTLINE_READ_ONLY=true

# Firestore 컨텍스트 연동 설정 (사내 슬랙 52,700+ 운영 스레드 RAG)
FIRESTORE_PROJECT_ID=turing-outrider-509407-d7
FIRESTORE_COLLECTION=slack_embeddings

# 서버 설정
HOST=0.0.0.0
PORT=8000
```

> **참고 (Firestore & Vertex AI 인증)**:
> 로컬에서 `gcloud auth login`이 완료되어 있으면 `FirestoreClient`가 활성 `gcloud` 인증 토큰을 자동으로 획득하여 `turing-outrider-509407-d7` 프로젝트의 `slack_embeddings` 컬렉션 및 Vertex AI `text-embedding-004` 임베딩 API를 호출합니다.

---

## 🔄 에이전트 요청 처리 아키텍처 (Dual RAG & 의도 기반 라우팅)

사용자의 채팅 입력은 **`DocumentGenAgent.process_message`** 에서 의도(Intent)를 먼저 분석하여 3가지 경로로 지능적으로 분기합니다:

### 1. 사내 최근 작업계획서 목록 조회
- **예시 질문**: `"DQA 최근 작업계획서 목록 확인해줘"`, `"SCOUTER 최근 작업 목록 보여줘"`
- **처리 방식**:
  - `OutlineClient.get_recent_work_plans`가 사내 Outline 위키의 **과제별 26년 작업계획서 폴더**(`DQA 26년`, `SCOUTER 26년` 등)를 실시간 조회하여 최신순(예: 10월 최신 티켓 포함)으로 정렬해 반환합니다.
  - 각 작업계획서의 실제 Outline 문서 URL과 원문(`content`)을 세션에 캐싱하여, 이후 *"2번 작업과 유사하게 작성해줘"*와 같은 후속 참조 요청을 즉시 처리합니다.

### 2. 클라우드 인프라 기술/운영 질의응답 (Q&A)
- **예시 질문**:
  - `"BigQuery 권한 부여 작업은 어떻게 해야되나요?"`
  - `"BigQuery 권한 부여 시 VPC SC 작업은 필요없나요?"`
  - `"cloud run에서 play.google.com으로 연결이 안되는데 어떻게 해야되나요?"`
- **처리 방식 (`_handle_question_or_inquiry`)**:
  1. **의도 감지**: 질문형 어미(`?`, `어떻게`, `나요`, `안되는데`, `필요없나요` 등)이고 명시적인 작업계획서 생성 요청이 아닌 경우 Q&A 핸들러로 즉시 라우팅합니다 (진행 중인 세션 상태를 깨뜨리지 않음).
  2. **키워드 및 도메인 추출**: 한국어 조사/어미를 제거하고 핵심 키워드 및 도메인 토큰(예: `play.google.com`)을 추출합니다.
  3. **Outline + Firestore 병렬 검색 (`asyncio.gather`)**:
     - **Outline 위키**: 관련 작업계획서(`BDP-xxxxx`) 및 표준 런북 문서를 실시간 검색합니다.
     - **Firestore (`slack_embeddings`)**:
       - Vertex AI `text-embedding-004` (768차원) 코사인 유사도 벡터 검색(`find_nearest`)과 과제별 핵심 운영 채널(`#dqa_bespin_ops`, `#cloit-in-dqa`, `#dqa-ingest-ops`, `#dhs-op`, `#cloit-in-devops`, `#sadmin` 등) 키워드/도메인 가중치 검색을 결합합니다.
       - 댓글이 많은 긴 슬랙 스레드(예: 40개 이상의 댓글)에서는 질문 키워드가 실제 논의된 핵심 댓글 구간과 해결 조치 명령어를 자동 발췌(`extract_thread_excerpt`)합니다.
  4. **답변 및 근거 카드 렌더링**:
     - Gemini AI(또는 구조화 요약 Fallback)가 Outline 표준 작업 절차와 Firestore 실제 운영 조치 이력을 종합하여 답변합니다.
     - 채팅 말풍선 하단에 **`📚 참조한 사내 Outline 위키`** 링크 카드와 **`🔥 참조한 Firestore 컨텍스트 (사내 슬랙/운영 히스토리)`** 원문 펼침 카드를 함께 표시합니다.

### 3. 사내 표준 작업계획서(`.xlsx`) 자동 생성
- **예시 요청**:
  1. `"DQA BigQuery 권한 부여 작업계획서 작성해줘"` ➔ Outline 런북 및 Firestore 운영 이력을 조회하여 필수 입력 항목 4가지(대상 그룹/프로젝트, 계정 이메일, 부여 권한, 작업 일시)를 안내 (`AWAITING_INFO` 상태)
  2. `"dqa-data-srph-dev, gildong.hong@samsung.com, BigQuery Data Viewer, 2026-10-16 15:00"` 입력 ➔ 사내 실제 표준 양식(`templates/standard_work_plan_template.xlsx`)에 요청 개요, 영향 범위, 사전 점검, Step 1~3 CLI 절차, 롤백 절차를 채워 `.xlsx` 파일 생성 (`COMPLETED` 상태)
  3. 채팅창의 **`[📥 원본 엑셀 다운로드]`** 버튼 클릭 시 한글 파일명 인코딩(`RFC 5987`) 및 Blob 다운로드 처리를 통해 원본 서식 그대로 즉시 다운로드됩니다.
