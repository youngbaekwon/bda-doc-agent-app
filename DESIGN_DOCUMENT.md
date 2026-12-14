# 🏛️ BDA 통합 운영 에이전트(`bda-doc-agent`) & 신규 인력 온보딩 포털(`bda-onboarding-portal`) 상세 설계서

> **문서 버전:** v2.5 (2026-12-14 최신 코드·인프라 기준)  
> **대상 시스템:**  
> 1. **메인 BDA 통합 운영 에이전트 (`main_agent_service` / Cloud Run: `bda-doc-agent`)**  
> 2. **신규 인력 온보딩 포털 (`onboarding_service` / Cloud Run: `bda-onboarding-portal`)**

---

## 1. 개요 (Overview)

### 1.1 시스템 구축 목적
사내 클라우드·빅데이터 플랫폼(**DQA**, **DHS**, **SCOUTER**, **BDA/SA**) 운영 조직의 지식이 **사내 Outline 위키 문서**와 **수만 건의 운영 슬랙(Slack) 스레드·댓글**에 분산되어 있어 발생하는 문제를 해결하기 위해 구축된 **Dual-RAG 기반 멀티 서브에이전트 시스템**입니다.

1. **기술/운영 질의응답 자동화 (`TechSupportQASubAgent`)**: 과거 장애·보안 취약점(CVE) 조치 내역, 권한 부여 이력, 아키텍처, 트러블슈팅 사례를 슬랙과 위키에서 실시간 검색·합성하여 근거 기반 답변 제공
2. **사내 표준 작업계획서(`.xlsx`) 자동 생성 (`WorkPlanGeneratorSubAgent`)**: 자연어 작업 요청과 과거 유사 작업계획서를 결합하여 사내 표준 엑셀 서식(`standard_work_plan_template.xlsx`)으로 즉시 빌드
3. **작업계획서 이력 조회 및 기간별 운영 요약 (`WorkPlanHistorySubAgent`)**: 과제별 최신 작업계획서 목록 조회 및 주간/월간/일간 슬랙·위키 통합 작업 리포트 생성
4. **신규 투입 인력 온보딩 포털 (`onboarding_service` + `OnboardingSubAgent`)**: 신규 인력이 별도 API 키나 환경 설정 없이 웹 URL 접속만으로 Day-1 환경 세팅, 과제별 아키텍처·다이어그램 열람, AI 멘토 질의응답을 수행할 수 있는 전용 포털 제공

---

## 2. 전체 시스템 아키텍처 (System Architecture)

### 2.1 2-Tier 서비스 분리 및 상호 동작 구조
보안성(API 키·DB 권한 격리)과 사용자 경험(운영 엔지니어용 워크스페이스 vs 신규 인력용 가이드북 UI)을 분리하기 위해 **2개의 독립된 FastAPI 마이크로서비스**로 설계되었습니다.

```mermaid
flowchart TB
    subgraph ClientLayer["클라이언트 계층"]
        U_ENG["👨‍💻 운영 엔지니어 / 관리자<br/>(작업계획서 생성 · 기술 Q&A · AI 모델 설정)"]
        U_NEW["🎓 신규 투입 인력 (다중 사용자)<br/>(과제별 온보딩 가이드북 · 원문 뷰어 · AI 멘토)"]
    end

    subgraph OnboardingSvc["서비스 2: 온보딩 포털 (onboarding_service / Port 8001)"]
        OB_SPA["React 18 온보딩 포털 SPA<br/>(과제 탭 · 문서 트리 · 다이어그램 모달 · 채팅)"]
        OB_BFF["FastAPI BFF 프록시 서버 (main.py)<br/>Zero-Credential 설계 (MAIN_AGENT_URL 위임)"]
        OB_SPA --> OB_BFF
    end

    subgraph MainAgentSvc["서비스 1: 메인 BDA 에이전트 (main_agent_service / Port 8000)"]
        MA_SPA["React 18 메인 에이전트 SPA<br/>(멀티세션 채팅 · 실시간 단계 로그 · AI 연결 설정)"]
        MA_API["FastAPI 서버 (backend/main.py)"]
        SUP["Supervisor 오케스트레이터<br/>(DocumentGenAgent · backend/agent.py)"]
        ROUTER["하이브리드 질문 의도·맥락 분석기<br/>(IntentRouter · Fast-Path + gemini-3.5-flash-lite)"]

        subgraph SubAgents["4대 전문 SubAgents (backend/subagents/)"]
            SA_QA["💬 TechSupportQASubAgent<br/>(기술/운영 Q&A · Dual RAG + 웹 검색)"]
            SA_WP["📊 WorkPlanGeneratorSubAgent<br/>(충분성 평가 · 2단계 검증 · 엑셀 생성)"]
            SA_HIS["📋 WorkPlanHistorySubAgent<br/>(작업계획서 목록 · 기간별 통합 요약)"]
            SA_OB["🎓 OnboardingSubAgent<br/>(5대 테마별 과제 전반 온보딩 브리핑)"]
        end

        EXCEL["openpyxl 표준 엑셀 빌더<br/>(excel_generator.py)"]
        SESS["세션 & 실시간 상태 저장소<br/>(session_store.py)"]

        MA_SPA --> MA_API
        MA_API --> SUP
        SUP --> SESS
        SUP --> ROUTER
        ROUTER --> SA_QA & SA_WP & SA_HIS & SA_OB
        SA_WP --> EXCEL
    end

    subgraph KnowledgeAndAI["외부 지식베이스 & GCP AI 인프라"]
        OUTLINE["📚 사내 Outline 위키 API<br/>(https://docs.opsman.kr/api)"]
        FIRESTORE["🔥 Google Cloud Firestore (Native)<br/>(slack_embeddings 컬렉션 · 57,137건 · 768차원 벡터)"]
        VERTEX["✨ Vertex AI (locations/global) / AI Studio<br/>• Gemini 4 (Hydrogen / Argon / Carbon)<br/>• Gemini 3.5 Flash Lite (고속 의도 분석)<br/>• text-embedding-004 (768차원 임베딩)"]
    end

    U_ENG --> MA_SPA
    U_NEW --> OB_SPA
    OB_BFF == "HTTP REST 프록시 연동<br/>(/api/onboarding/*, /api/chat, /api/download/*)" ==> MA_API
    ROUTER --> VERTEX
    SA_QA & SA_WP & SA_HIS & SA_OB --> OUTLINE
    SA_QA & SA_WP & SA_HIS & SA_OB --> FIRESTORE
    SA_QA & SA_WP & SA_HIS & SA_OB --> VERTEX
```

### 2.2 요청 처리 시퀀스 다이어그램 (Sequence Diagram)

```mermaid
sequenceDiagram
    autonumber
    actor User as 사용자 (메인 UI / 온보딩 포털)
    participant BFF as onboarding_service<br/>(온보딩 경유 시)
    participant API as main_agent_service<br/>(DocumentGenAgent)
    participant IR as IntentRouter<br/>(Hybrid Analyzer)
    participant RAG as OutlineClient &<br/>FirestoreClient
    participant LLM as Vertex AI Gemini<br/>(locations/global)

    User->>BFF: 질문 입력 (열람 중인 문서 ID · 과제 탭 포함)
    BFF->>API: POST /api/chat (onboarding_context 포함)
    API->>API: 열람 문서 Pinning & 세션 슬롯 업데이트
    API->>IR: analyze_intent_hybrid(msg, session)
    alt 명확한 Fast-Path (초기화 / 런북 붙여넣기 / 목록 명시 / 제안 수락)
        IR-->>API: 0ms 규칙 즉시 판별 결과 반환
    else 자연어 질문 · 복합 맥락 · 후속 질문
        IR->>LLM: gemini-3.5-flash-lite JSON 구조화 분석 호출 (~1.2s)
        LLM-->>IR: intent, question_type, user_goal, answer_direction,<br/>target_projects, search_keywords, semantic_queries, resolved_query
        IR-->>API: 정규화된 의도·맥락 분석 결과 반환
    end
    API->>RAG: 서브에이전트 라우팅 & 병렬 검색 (asyncio.gather)
    par Outline 병렬 검색
        RAG->>RAG: search_documents(resolved_query, semantic_queries)<br/>(Semaphore(6) 병렬 API + 다중 과제/최신성/다양성 스코어링)
    and Firestore 하이브리드 검색
        RAG->>LLM: text-embedding-004 질의 임베딩 (768차원)
        RAG->>RAG: find_nearest 벡터 검색 + 운영 채널 캐시 키워드/의미확장 매칭
    end
    RAG-->>API: 연관성 검증 필터링된 Outline 문서(최대 6건) + Slack 스레드(최대 8건)
    API->>LLM: Gemini 4 (Hydrogen/Argon) 최종 응답 또는 작업계획서 JSON 합성
    LLM-->>API: 생성된 응답 (또는 .xlsx 파일 빌드 완료)
    API-->>BFF: 응답 텍스트 + 참조 위키/슬랙 목록 + 실행 단계 로그(execution_steps)
    BFF-->>User: 화면 렌더링 및 근거 카드 표시
```

---

## 3. 서비스 1 상세 설계: 메인 BDA 에이전트 (`main_agent_service`)

### 3.1 컴포넌트 및 파일별 책임

| 파일 경로 | 핵심 클래스 / 함수 | 주요 책임 및 설계 특징 |
| :--- | :--- | :--- |
| `backend/main.py` | FastAPI `app` | REST API 라우팅, CORS, 헬스 체크(`/api/health`), AI 설정 조회/저장(`/api/ai-config`), API 키 종류 자동 프로브(`/api/probe-key`), 엑셀 다운로드 서빙 |
| `backend/agent.py` | `DocumentGenAgent` | Supervisor 오케스트레이터. 중앙 AI 설정(`server_ai_config.json`) 관리, 온보딩 컨텍스트(열람 문서 Pinning) 병합, `IntentRouter` 호출 및 4대 서브에이전트 디스패치 |
| `backend/subagents/intent_router.py` | `IntentRouter` | **2단계 하이브리드 의도·맥락 분석기**. Fast-Path 규칙 분기 + `gemini-3.5-flash-lite` 기반 의미·목적(`user_goal`)·답변방향(`answer_direction`)·상황유형(`question_type`)·의미확장(`semantic_queries`) 추출 + 전 도메인 동의어 확장 |
| `backend/subagents/qa_subagent.py` | `TechSupportQASubAgent` | 기술/운영 Q&A 처리. Dual RAG 병렬 검색, 앵커 키워드/회수율 확장 분리 필터링(`_filter_relevant_internal_docs`), 상황 유형별 맞춤형 시스템 프롬프트 주입, 필요시 Google Search Grounding 결합 |
| `backend/subagents/workplan_subagent.py` | `WorkPlanGeneratorSubAgent` | 작업계획서(`.xlsx`) 생성 전담. 입력 충분성 3단계(`UNDERSPECIFIED` / `PARTIAL` / `SUFFICIENT`) 처리, 2-Pass LLM 생성(초안 생성 → 사내 런북 대조 검증), `openpyxl` 엑셀 생성 호출 |
| `backend/subagents/history_subagent.py` | `WorkPlanHistorySubAgent` | 과제별 최신 작업계획서 목록 조회 및 기간 필터(`오늘`, `어제`, `이번주`, `지난주`, `이번달`, `최근 N일`) 기반 Outline + Firestore 통합 운영 요약 리포트 생성 |
| `backend/subagents/onboarding_subagent.py` | `OnboardingSubAgent` | 신규 인력 온보딩 브리핑 전담. 5대 테마(`ENV_SETUP`, `ARCH_INFRA`, `MONITORING_OPS`, `IAM_CHANNELS`, `FULL_BRIEFING`) 판별 및 과제 전체 문서 트리 + 슬랙 활동 종합 안내 |
| `backend/outline_client.py` | `OutlineClient` | 사내 Outline 위키 연동. 과제 자동 감지(`detect_all_project_scopes`, 한글 조사/접미사 대응, `[SA]`→`BDA` 매핑), 6-동시성 병렬 문서 검색, 마크다운 표 파싱, 첨부 이미지 인증 프록시 |
| `backend/firestore_client.py` | `FirestoreClient` | Firestore `slack_embeddings` 검색. 768차원 Cosine 벡터 검색(`find_nearest`) + 과제별 운영 채널(`PROJECT_OPS_CHANNELS`) 10개 단위 분할 조회 및 10분 인메모리 캐싱, 스레드 핵심 댓글 발췌(`extract_thread_excerpt`) |
| `backend/gemini_client.py` | `GeminiClient` | AI Studio 및 Vertex AI(`locations/global`) 통합 클라이언트. 3단계 인증 해석(클라이언트 키 → 환경변수 → 서버 ADC OAuth 토큰 `__VERTEX_ADC__`), 모델별 `thinkingConfig` 자동화, 400/429/503 자동 폴백 |
| `backend/excel_generator.py` | `generate_work_plan_from_template` | `templates/standard_work_plan_template.xlsx` 원본 양식 로드, 병합 셀 스타일 유지, 한글/영문 시각적 폭 계산 기반 동적 행 높이 자동 조정 |
| `backend/session_store.py` | `SessionStore` | 멀티턴 세션 영속화(`data/chat_sessions.json`), 작업 슬롯(`slots`) 추출, 실시간 진행 단계(`live_status` / `execution_steps`) 상태 관리 |
| `backend/ticket_repository.py` | `TicketRepository` | 로컬 티켓 분석 엑셀 DB 폴백 조회기 |

---

### 3.2 하이브리드 질문 의도·맥락 분석기 설계 (`IntentRouter`)

단순 키워드/정규식 매칭의 한계(부정어 `"목록 말고..."` 오분류, 생략형 후속 질문 문맥 단절, 표면 단어 불일치로 인한 검색 누락)를 해결하기 위해 **3계층 하이브리드 분석 파이프라인**으로 설계되었습니다.

#### 1) Stage 1: Deterministic Fast-Path (`0.00s`)
명확한 정형 입력은 LLM 호출 지연 없이 즉시 분기합니다.
* 세션 초기화 명령(`새 작업`, `초기화`, `reset`) → `RESET`
* 다단계 런북/작업 명세 직접 붙여넣기(4줄 이상 + 런북 섹션 또는 이메일 포함) → `WORKPLAN_*`
* 직전 턴 작업계획서 제안(`pending_workplan_offer=True`)에 대한 짧은 수락(`네`, `좋아요`, `작성해주세요`) → `WORKPLAN_*`
* `AWAITING_INFO` 상태에서 이메일/계정 슬롯 입력 → `WORKPLAN_SUFFICIENT_CONTENT`
* 부정어(`말고`, `아닌`, `제외`)가 없는 명시적 `"작업계획서 목록/리스트"` 요청 → `HISTORY_LIST`

#### 2) Stage 2: 경량 고속 LLM 의미·맥락·방향 분석 (`gemini-3.5-flash-lite`, `~1.2s`)
최근 6개 대화 턴과 현재 발화를 입력받아 JSON 스키마로 다음을 추출합니다:
* **`intent` (6종)**: `HOWTO_TECH_QA`, `PRODUCT_GENERAL_QA`, `HISTORY_LIST`, `WORKPLAN_CREATE`, `ONBOARDING_GUIDE`, `CONVERSATIONAL_ASSIST`
* **`question_type` (상황 유형 5종)**:
  * `OPERATIONAL_REQUEST`: 권한 요청·긴급 점검·현황 파악 요청 등 실무 요청문 전달형 → **사내 기존 파악 현황·유사 처리 이력(담당자/티켓/확인 버전)을 1순위로 제시하고 추가 필요 정보/점검 명령어를 2순위로 안내**
  * `STATUS_DIGEST`: 최근 이슈·조치 내역 종합 정리 → **전사 과제별(DQA/DHS/SCOUTER/BDA) 최신 이력을 균형 있게 시간·주제순 정리**
  * `TECH_INQUIRY`: 특정 기술 사용 여부, 교차 접근 가능 여부, 원인/트러블슈팅
  * `PROCEDURE_GUIDE`: 설정/작업 방법 및 표준 런북 절차 안내
  * `CONCEPT_COMPARISON`: 클라우드/솔루션 개념 및 아키텍처 비교
* **`user_goal` & `answer_direction`**: 표면 단어가 아닌 사용자의 궁극적 목적과 답변 구성 전략
* **`target_projects`**: `["DQA", "DHS", "SCOUTER", "BDA"]` 중 해당 과제 배열 (대명사 `"거기는"` 문맥 복원 포함)
* **`search_keywords` & `semantic_queries`**: 메타 표현(`슬랙`, `위키`, `검색해줘`, `현황` 등)을 제거한 1차 핵심 기술어와, 사내 문서에 다른 용어로 기록되어 있을 **도메인별 의미 확장 검색어** (예: `"취약점"` 질문 시 `보안 패치`, `CVE`, `정보보호`, `보안점검`, `원격코드`, `커널 업데이트` 자동 확장)
* **`resolved_query`**: 생략된 주어·과제·이슈를 복원한 완결형 검색 질의

#### 3) Stage 3: 무중단 규칙 폴백 (`rule_fallback`)
API 키/ADC 미설정 또는 5.5초 타임아웃 발생 시 `_build_rule_intent_result()` 및 `_expand_semantic_concepts()`(보안/Java/네트워크/방화벽/인증서/IAM/GKE/DB/CI-CD/장애 전 도메인 규칙 확장)로 자동 전환됩니다.

---

### 3.3 Dual RAG 하이브리드 검색 및 스코어링 설계

#### 1) Firestore 슬랙 운영 이력 검색 (`FirestoreClient.search_context`)
* **데이터 원천**: Firestore Native 모드 `slack_embeddings` 컬렉션 (**57,137건**, 768차원 `text-embedding-004` 벡터 + 스레드 원문/댓글 통합 텍스트).
* **병렬 조회**:
  1. `get_query_embedding()`: 질의 + 대상 과제 + 핵심/의미확장 키워드를 결합해 Vertex AI `text-embedding-004` 768차원 벡터 생성 후 `find_nearest(distance_measure=COSINE)` 실행
  2. `_fetch_channels_sync()`: 대상 과제들의 운영 채널(`PROJECT_OPS_CHANNELS`) 및 보안/공통 채널을 Firestore `in` 필터 한도(10개 단위 분할 루프)로 조회 후 10분간 인메모리 캐싱
* **하이브리드 스코어링 (`_compute_doc_signal`)**:
  * **키워드 정합성 우선**: 도메인/티켓(`BDP-...`)/리소스 식별자(`+1.35`), 고신호 영문 기술어(`+1.00~1.25`), 순수 한글 주제어(`+0.75~0.95`), 의미 확장 개념(`+0.35~0.50`), 복수 키워드 매칭 보너스(`+0.25`)
  * **벡터 유사도 보조 가중치**: 키워드 미매칭 문서가 상위 슬롯을 독점하지 못하도록 벡터 순위 기본 점수를 `0.15 ~ 0.45`(대상 채널 `+0.10`)로 제한
  * **과제 정합성 & 최신성 & 댓글 가산점**: 지목 과제 일치(`+0.15~0.30`), `2026-11` 최신 스레드(`+0.80`), `2026` 스레드(`+0.45`), 댓글 활발도(`최대 +0.35`), 0댓글 일일 모니터링 봇 다이제스트 감점(`-0.50`)
  * **전사 질의 시 채널 다양성 균형**: 특정 과제를 지정하지 않은 질의(`target_projects == []`)에서는 단일 채널이 상위 결과를 독점하지 않도록 1차 패스에서 채널당 최대 2건씩 균형 선발
* **긴 스레드 핵심 댓글 발췌 (`extract_thread_excerpt`)**: 댓글이 수십~100여 개인 긴 스레드에서 질문 핵심 키워드 및 의미 확장어가 집중 등장하는 댓글 블록과 후속 해결 댓글(최대 4개 블록)을 정밀 발췌하여 LLM 컨텍스트에 제공

#### 2) Outline 위키 문서 검색 (`OutlineClient.search_documents`)
* **병렬 후보 쿼리**: 리소스 ID, 고신호 기술 키워드, 과제 조합 쿼리(`DQA 취약점`, `DHS 취약점`), 도메인 동의어 쿼리(`proxy.conf`, `CVE`, `Java 원격코드` 등), 의미 확장 쿼리(`semantic_queries`) 최대 18개를 `asyncio.Semaphore(6)`으로 병렬 호출
* **과제 오인 방지 및 정밀 스코어링**:
  * 한글 조사가 결합된 과제명(`scouter에는`, `dqa랑`) 및 `[SA]`/`Samsung Analytics`(`BDA` 매핑)를 정확히 식별하고, 문서 본래의 과제 태그(`doc_proj`)를 보존
  * 요청 과제 일치(`+12.0`), 타 과제 문서 감점(`-10.0`), 제목/본문 고신호 키워드 매칭, 최신 문서(`2026-11` `+3.0`), 전사 질의 시 과제별 최대 2건 다양성 균형 적용

#### 3) 앵커 키워드 & 회수율 확장 분리 필터 (`TechSupportQASubAgent._filter_relevant_internal_docs`)
* 질문에 구체적인 영문 솔루션/라이브러리/특정 CVE 번호(`nginx`, `brotli`, `cve-2026-114938`)나 특정 인프라 명사(`방화벽`, `인증서`, `프록시`, `커널`)가 있을 때만 필수 매칭 앵커(`anchor_kws`)로 지정하고,
* 의미 확장 검색어(`semantic_kws`)는 앵커를 좁히지 않고 **회수율 확장(OR 조건)**에만 사용하여 연관 보안·점검·운영 문서가 누락되지 않도록 설계되었습니다.

---

### 3.4 사내 표준 작업계획서(`.xlsx`) 생성 설계 (`WorkPlanGeneratorSubAgent` & `excel_generator.py`)

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> AWAITING_INFO: 작업계획서 요청 (정보 부족 / 일부 초안)<br/>초안 보존 & 누락 항목 안내
    IDLE --> COMPLETED: 상세 명세 충분 (WORKPLAN_SUFFICIENT_CONTENT)<br/>2-Pass LLM 생성 + .xlsx 즉시 빌드
    AWAITING_INFO --> AWAITING_INFO: 일반 기술 질문 (중단 없이 Q&A 답변 후 대기 유지)
    AWAITING_INFO --> COMPLETED: 이메일/슬롯 보충 완료 또는 "이대로 작성해줘"
    COMPLETED --> IDLE: 새 작업 요청 시 슬롯 자동 리셋
```

* **2-Pass LLM 생성 및 검증**:
  1. **1차 Pass (`_generate_workplan_json_with_llm`)**: 사용자 입력 명세 + 사내 Outline 유사 작업계획서 표 구조 + Firestore 슬랙 논의 내역을 바탕으로 표준 작업계획서 JSON(작업명, 목적, 대상, 일시, 사전 작업, 본 작업 단계별 상세 절차·명령어, 검증, 롤백 계획) 생성
  2. **2차 Pass (`_verify_and_refine_workplan_json`)**: 생성된 초안에서 리터럴 `\n` 오타, 대상 리소스명 누락, 롤백 명령어 정합성을 자체 검수·보정
* **원본 템플릿 서식 보존 엑셀 렌더링 (`excel_generator.py`)**:
  * `templates/standard_work_plan_template.xlsx`의 병합 셀, 배경색, 폰트, 테두리를 그대로 유지한 채 셀 값을 매핑
  * 엑셀은 병합된 셀(Merged Cell)의 자동 행 높이 조절을 지원하지 않으므로, 한글(1.85 폭)·영문 대문자(1.15 폭)·일반 문자(1.0 폭) 시각적 너비와 줄바꿈 수를 직접 계산해 행 높이(`row_dimensions[row].height`)를 동적으로 최적화

---

## 4. 서비스 2 상세 설계: 신규 인력 온보딩 포털 (`onboarding_service`)

### 4.1 Zero-Credential BFF 프록시 설계 (`onboarding_service/main.py`)
* **보안 격리**: `onboarding_service` 컨테이너에는 `OUTLINE_API_KEY`, `VERTEX_GEMINI_API_KEY`, Firestore 접근 권한을 일절 부여하지 않으며, 오직 환경변수 `MAIN_AGENT_URL`을 통해 메인 BDA Agent(`main_agent_service`)의 REST API만 호출합니다.
* **중앙 AI 설정 공유**: 관리자가 메인 Agent UI에서 설정·저장한 AI 모델(`gemini-4-hydrogen` 등)과 API 키/ADC 설정을 온보딩 포털의 모든 신규 인력이 별도 설정 없이 즉시 공유합니다.
* **열람 문서 컨텍스트 자동 주입 (`onboarding_context`)**:
  * 신규 인력이 온보딩 포털에서 특정 위키 문서(예: `DQA Architecture`)를 열어둔 상태로 우측 채팅창에 질문하면, 프론트엔드가 `active_project_tab`, `viewing_doc_id`, `viewing_doc_title`을 함께 전송합니다.
  * 메인 Agent(`DocumentGenAgent.process_message`)는 `viewing_doc_id`의 원문을 Outline에서 즉시 조회하여 `session["referenced_docs"]` 최상단에 **고정(Pinning)**함으로써, 현재 보고 있는 문서를 기준으로 정확한 답변을 제공합니다.
* **Outline 첨부 다이어그램 이미지 프록시 (`/api/onboarding/attachment/{attachment_id}`)**:
  * Outline 문서 내부의 이미지 링크(`/api/attachments.redirect?id={UUID}`)는 브라우저에서 직접 호출 시 Outline 로그인 세션/토큰이 없어 깨집니다.
  * 온보딩 UI 렌더러가 해당 마크다운 이미지 경로를 `/api/onboarding/attachment/{UUID}`로 자동 치환하고, `onboarding_service` → `main_agent_service` → Outline API(`Authorization: Bearer {OUTLINE_API_KEY}`) 순으로 바이너리 스트림을 프록시 반환(`Cache-Control: public, max-age=3600`)합니다.

---

## 5. REST API 명세 (API Specification)

### 5.1 `main_agent_service` (Port `8000` / Cloud Run `bda-doc-agent`)

| Method | Endpoint | 설명 | 주요 요청 파라미터 / 바디 | 주요 응답 필드 |
| :--- | :--- | :--- | :--- | :--- |
| `GET` | `/api/health` | 서비스 상태, Firestore 프로젝트, AI 설정, 지원 모델 확인 | 없음 | `status`, `service`, `firestore_project`, `ai_config`, `supported_models` |
| `GET` | `/api/ai-config` | 서버 중앙 저장 AI 모델·키 상태 조회 (비밀키 마스킹) | 없음 | `activeKeyKind`, `model`, `projectId`, `hasServerApiKey` |
| `POST` | `/api/ai-config` | 서버 중앙 AI 설정 갱신 (`data/server_ai_config.json`) | `{activeKeyKind, aiStudioKey, agentPlatformKey, model, projectId, useWebSearch}` | 마스킹된 최신 설정 상태 |
| `POST` | `/api/probe-key` | 입력된 API 키가 `aistudio`인지 `agentplatform`인지 실시간 검증 | `{apiKey, projectId}` | `{valid, kind, message}` |
| `POST` | `/api/models-catalog` | 사용 가능한 Gemini 4 / 3.x 모델 카탈로그 조회 | `{apiKey, keyKind}` | `{models: [{id, name, description, badge}]}` |
| `POST` | `/api/chat` | 메인 대화·질의응답·작업계획서 생성 엔드포인트 | `{session_id, message, ai_config?, onboarding_context?}` | `{reply, state, project_scope, download_url?, filename?, references, firestore_references, subagent, subagent_label, execution_steps}` |
| `GET` | `/api/sessions/{id}/status` | 처리 중인 서브에이전트 실시간 작업 단계 폴링 | `session_id` (Path) | `{active, subagent, subagent_label, current_step, steps}` |
| `GET` | `/api/onboarding/{scope}` | 과제별(`DQA`/`DHS`/`SCOUTER`/`COMMON`/`ALL`) 온보딩 프로필·핵심문서·위키트리 조회 | `project_scope` (Path) | `{profiles, core_documents, discovered_tree_docs, recent_workplans}` |
| `GET` | `/api/onboarding/document/{id}` | 특정 Outline 문서 UUID의 마크다운 원문 상세 조회 | `doc_id` (Path) | `{success, id, title, url, updatedAt, text}` |
| `GET` | `/api/onboarding/attachment/{id}` | Outline 문서 내 첨부 이미지 바이너리 프록시 | `attachment_id` (Path) | 이미지 바이너리 (`image/png` 등) |
| `GET` | `/api/download/{filename}` | 생성된 작업계획서(`.xlsx`) 파일 다운로드 | `filename` (Path) | `.xlsx` 파일 스트림 |

### 5.2 `onboarding_service` (Port `8001` / Cloud Run `bda-onboarding-portal`)

| Method | Endpoint | 설명 | 프록시 대상 (`MAIN_AGENT_URL`) |
| :--- | :--- | :--- | :--- |
| `GET` | `/` | 신규 인력 온보딩 포털 SPA HTML 반환 | 자체 서빙 (`frontend/index.html`) |
| `GET` | `/api/health` | 온보딩 포털 자체 헬스 체크 | 자체 응답 (`{status: "ok", main_agent_url}`) |
| `GET` | `/api/agent-status` | 메인 BDA Agent 연결 상태 확인 | `GET {MAIN_AGENT_URL}/api/health` |
| `GET` | `/api/onboarding/data/{scope}` | 과제별 온보딩 커리큘럼 및 위키 트리 로드 | `GET {MAIN_AGENT_URL}/api/onboarding/{scope}` |
| `GET` | `/api/onboarding/document/{id}` | 위키 문서 원문 모달 조회 | `GET {MAIN_AGENT_URL}/api/onboarding/document/{id}` |
| `GET` | `/api/onboarding/attachment/{id}` | 위키 문서 내 아키텍처 이미지 프록시 | `GET {MAIN_AGENT_URL}/api/onboarding/attachment/{id}` |
| `POST` | `/api/onboarding/chat` | 온보딩 멘토 Q&A 및 실습 채팅 (`onboarding_context` 자동 주입) | `POST {MAIN_AGENT_URL}/api/chat` |
| `GET` | `/api/onboarding/sessions/{id}/status` | 서브에이전트 진행 단계 실시간 폴링 | `GET {MAIN_AGENT_URL}/api/sessions/{id}/status` |
| `GET` | `/api/download/{filename}` | 온보딩 실습 중 생성한 작업계획서 엑셀 스트리밍 다운로드 | `GET {MAIN_AGENT_URL}/api/download/{filename}` |

---

## 6. 데이터 모델 및 저장소 설계 (Data & Storage Design)

### 6.1 Google Cloud Firestore (`slack_embeddings` 컬렉션)
* **데이터베이스 모드 / 리전**: Firestore Native 모드 / `asia-northeast3` (서울)
* **문서 건수**: 57,137건 (과제별 운영 슬랙 루트 메시지 + 스레드 댓글 병합 문서)
* **문서 ID 규칙**: `{channel}_{thread_ts_with_underscore}` (예: `dqa_bespin_ops_1763352422_123456`)

| 필드명 | 데이터 타입 | 인덱스 여부 | 설명 |
| :--- | :--- | :--- | :--- |
| `channel` | `String` | 단일 필드 인덱스 (기본) | 슬랙 채널명 (`cloit-in-dqa`, `dqa_bespin_ops`, `dhs-op`, `sadmin` 등) |
| `author` | `String` | 기본 | 루트 메시지 작성자 실명 또는 표시명 |
| `created_at` | `String` | 기본 | KST 기준 작성 일시 (`YYYY-MM-DD HH:MM:SS`) |
| `updated_at` | `Timestamp` | 기본 | Firestore 적재/갱신 시각 |
| `thread_ts` | `String` | 기본 | 슬랙 원본 타임스탬프 |
| `reply_count` | `Integer` | 기본 | 스레드 댓글 수 |
| `summary` | `String` | 기본 | 루트 메시지 첫 줄 요약 (최대 160자) |
| `text` | `String` | 제외 가능 (대용량 본문) | 루트 본문 + `--- 스레드 댓글 (N개) ---` + `• [YYYY-MM-DD HH:MM:SS 작성자]: ...` |
| `embedding` | `Vector(768)` | **768차원 Flat Vector Index** | Vertex AI `text-embedding-004` 임베딩 벡터 (`DistanceMeasure.COSINE`) |
| `dimension` | `Integer` | 기본 | 벡터 차원 수 (`768`) |

---

## 7. 인프라 · 보안 · 배포 설계 (Cloud Run & IAM)

### 7.1 컨테이너 리소스 및 런타임 사양
| 구분 | `bda-doc-agent` (`main_agent_service`) | `bda-onboarding-portal` (`onboarding_service`) |
| :--- | :--- | :--- |
| **Base Image** | `python:3.11-slim` | `python:3.11-slim` |
| **CPU / Memory** | `1 vCPU` / `1 GiB` | `1 vCPU` / `512 MiB` |
| **Request Timeout** | `300초` | `300초` |
| **필수 환경변수** | `GOOGLE_CLOUD_PROJECT`, `FIRESTORE_PROJECT_ID`, `FIRESTORE_COLLECTION`, `OUTLINE_API_URL`, `OUTLINE_API_KEY`, `OUTLINE_VERIFY_SSL`, `OUTLINE_READ_ONLY`, `VERTEX_GEMINI_API_KEY`(선택) | `MAIN_AGENT_URL`, `MAIN_AGENT_PUBLIC_URL` |

### 7.2 IAM 최소 권한 모델 (Least Privilege)
* **Cloud Run 런타임 서비스 계정**:
  * `roles/datastore.viewer`: Firestore `slack_embeddings` 읽기 및 벡터 검색 전용 최소 권한
  * `roles/aiplatform.user`: Vertex AI `locations/global` Gemini 4 / 3.5 Flash Lite 및 `text-embedding-004` 무키(ADC) 호출 권한
* **빌드 히스토리 자동 정리**: 배포 스크립트(`deploy_cloudrun.bat`)가 배포 직후 최신 2개 Cloud Run 리비전과 최신 2개 Artifact Registry 이미지만 남기고 구 버전을 자동 삭제하여 스토리지 비용 누적을 방지합니다.
