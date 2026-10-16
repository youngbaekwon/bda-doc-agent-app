# 📘 BDA Document Agent 운영 및 사용 런북 (Runbook)

본 문서는 **BDA 사내 작업계획서 자동 작성 Agent (`bda_doc_agent_app`)**의 프로젝트 개요, 시스템 아키텍처, 환경 구성, 기동 방법, 대화형 시나리오 및 트러블슈팅 가이드를 제공합니다.

---

## 📌 1. 프로젝트 개요 (Overview)

### 1.1 배경 및 목적
- **사내 인프라 변경 작업의 표준화**: DQA, SCOUTER, DHS, BDA 등 다양한 과제의 인프라 변경(사용자/그룹 권한 추가, 방화벽 오픈, 서비스 계정 발급 등) 시 사내 결재 및 Jira 등록을 위해 표준 작업계획서 작성이 필수적입니다.
- **수작업 비효율 해소**: 매번 사내 위키(Outline) 런북을 일일이 찾아 CLI 명령어를 복사하고 엑셀 서식을 맞추는 번거로움을 해결합니다.
- **AI 기반 지능형 작성**: 대화형 Agent(Gemini)가 Outline 위키 런북을 읽고 필수 파라미터를 질문(Slot-Filling)한 뒤, **사내 실제 표준 엑셀 원본 서식(`.xlsx`)을 100% 유지한 채 완성된 파일을 1초 만에 자동 생성**합니다.

### 1.2 주요 기능
1. **🎯 과제별 한정 런북 검색 (Project Scope Filter)**:
   - "DQA 사용자 추가 작업계획서 작성해줘"와 같이 과제명을 명시하면 타 과제 문서를 완전 배제하고 **해당 과제 전용 Outline 런북만 엄격하게 검색**합니다.
2. **📑 사내 실제 원본 엑셀 서식 100% 보존**:
   - 사내에서 실제 사용하는 표준 엑셀 파일(`Row 1 ~ Row 13`)을 템플릿으로 사용하여, 셀 병합, 테두리 색상, 폰트 스타일을 보존한 상태에서 데이터(사전영향도, Step 1~3 CLI, 긴급 원복 절차)만 동적으로 채워 넣습니다.
3. **📋 최근 작업계획서 이력 목록 조회 (Intent Routing)**:
   - "DQA 최근 작업계획서 목록 확인해줘" 질의 시, 사내 티켓 데이터베이스(216건+)에서 최신순 작업 내역(티켓 ID, 작업 일자, 작업 내용)을 즉시 리스트업합니다.
4. **⚙️ AI 모델 및 Key 듀얼 슬롯 지원 (`mock-exam-app` 아키텍처)**:
   - **Google AI Studio 키**: 무료 티어 및 쿼터 최적화 (`gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`)
   - **Vertex AI / Agent Platform 키**: GCP 프로젝트 ID 지원 및 고성능 플래그십 모델 전용 (`gemini-3.8-flash`, `gemini-3.7-flash`, `gemini-3.6-flash`)
   - 모달 내 **실시간 1토큰 연결 테스트(Ping)** 및 브라우저 **LocalStorage 영구 보관** 지원.
5. **⚛️ Single-Port 모던 웹 UI (React 18 + Tailwind CSS)**:
   - 복잡한 프론트엔드 빌드 과정 없이, FastAPI가 단일 포트(`8000`)에서 React 18 SPA를 직접 서빙합니다.

---

## 🏗️ 2. 시스템 아키텍처 및 폴더 구조

```text
C:\workspace\work_projects\bda_doc_agent_app\
├── .env                       # Outline API 및 서버 환경 변수
├── requirements.txt           # 파이썬 의존성 패키지 목록
├── run.py                     # 🚀 원클릭 서버 실행기 (브라우저 자동 오픈)
├── runbook.md                 # 📘 프로젝트 운영 및 실행 런북 (본 문서)
├── README.md                  # 프로젝트 안내서
│
├── data/                      # 📊 사내 실제 티켓 분석 엑셀 DB (자체 내장)
│   └── BDA_DQA_SCOUTER_작업계획서_및_개선과제_상세_202609_수정.xlsx
│
├── templates/                 # 📑 사내 실제 표준 엑셀 원본 서식 (자체 내장)
│   └── standard_work_plan_template.xlsx
│
├── backend/
│   ├── main.py                # FastAPI 메인 웹서버 및 정적 라우팅
│   ├── agent.py               # 대화형 상태 머신 문서 생성 Agent (DocumentGenAgent)
│   ├── outline_client.py      # Outline API 클라이언트 (과제별 한정 검색 지원)
│   ├── gemini_client.py       # AI Studio & Vertex AI 통합 Gemini 호출 엔진
│   ├── ticket_repository.py   # 자체 data/ 경로 기반 최근 작업계획서 조회 엔진
│   ├── excel_generator.py     # 사내 표준 엑셀 동적 빌더 (openpyxl)
│   └── generated_docs/        # 실제 생성된 엑셀 파일 다운로드 저장소
│
├── frontend/
│   └── index.html             # ⚛️ React 18 + Tailwind CSS 웹 채팅 SPA
│
└── tests/
    ├── test_flow.py           # 기본 2-Turn 대화 및 엑셀 생성 검증
    ├── test_project_scope.py  # 과제별 런북 필터링 및 전용 엑셀 생성 검증
    └── test_list_query.py     # 최근 작업계획서 티켓 목록 조회 검증
```

---

## ⚙️ 3. 환경 구성 및 사전 요구사항

### 3.1 필수 요구사항
- **Python**: 3.10 이상 (Python 3.11 / 3.12 / 3.13 완벽 호환)
- **웹 브라우저**: Chrome, Edge, Whale 등 최신 모던 브라우저

### 3.2 패키지 설치
터미널을 열고 프로젝트 디렉터리로 이동한 뒤 패키지를 설치합니다:

```bash
cd C:\workspace\work_projects\bda_doc_agent_app
pip install -r requirements.txt
```

### 3.3 환경 변수 설정 (`.env`)
프로젝트 루트의 `.env` 파일 설정 내역입니다:

```ini
# 사내 Outline 위키 API 연동
OUTLINE_API_KEY=ol_api_hT59gdzGKOfZuPVnHHgdHX9eS8l2eRPlDs7oDt
OUTLINE_API_URL=https://docs.opsman.kr/api
OUTLINE_VERIFY_SSL=true
OUTLINE_READ_ONLY=true

# 서버 바인딩 설정
HOST=0.0.0.0
PORT=8000
```
> **참고**: Outline API 키가 만료되었거나 오프라인 환경인 경우에도, 시스템 내부의 **사내 표준 런북 지식베이스(Fallback)**가 자동 작동하여 중단 없이 정상 사용할 수 있습니다.

---

## 🚀 4. 서버 기동 및 접속 방법

### 4.1 원클릭 기동 (권장)
터미널(PowerShell 또는 CMD)에서 아래 명령어를 실행합니다:

```bash
cd C:\workspace\work_projects\bda_doc_agent_app
python run.py
```

- 실행 시 콘솔에 시작 배너가 출력되고, **1.5초 후 기본 웹 브라우저가 자동으로 실행**되어 웹 화면이 열립니다.
- 접속 URL: **`http://localhost:8000`**

### 4.2 개발자 수동 기동 (Uvicorn Reload)
코드 수정 시 즉각적인 핫 리로드를 원할 경우:

```bash
uvicorn backend.main:app --host 0.0.0.0 --port 8000 --reload
```

---

## 💬 5. 사용 가이드 및 주요 시나리오

### 시나리오 1: 과제별 신규 작업계획서 자동 작성
1. **채팅창에 과제명과 함께 작업 요청**:
   > *"DQA 사용자 추가 작업계획서 작성해줘"*
   - Agent가 DQA 과제 스코프를 인식하고, Outline 위키에서 `[DQA] DQA 플랫폼 및 데이터 파이프라인 사용자 추가 표준 런북`만 검색합니다.
   - DQA 환경에 맞추어 필수 정보(대상 그룹명, 추가 계정, 권한, 일시)를 질문합니다.
2. **필수 파라미터 답변**:
   > *"그룹은 dqa-core-engineers 이고, 사용자는 gildong.hong@samsung.com, 역할은 Data Viewer, 일시는 내일 14시야"*
   - Agent가 정보를 종합하여 `standard_work_plan_template.xlsx` 서식의 각 셀에 자동 매핑합니다.
   - 대상 GCP 프로젝트(`sec-dqa-host-stg`), 사전점검 CLI, 등록 CLI, 긴급 롤백 스크립트를 작성합니다.
3. **엑셀 다운로드**:
   - 생성 완료 카드에서 **`[📥 원본 엑셀 다운로드]`** 버튼을 클릭하면 사내 결재 제출용 `.xlsx` 파일이 다운로드됩니다.

### 시나리오 2: 최근 작업계획서 이력 목록 조회
1. **채팅창에 조회 요청**:
   > *"DQA 최근 작업계획서 목록 확인해줘"* (또는 *"SCOUTER 최근 작업 내역 보여줘"*)
2. **Agent의 실시간 조회 결과 확인**:
   - 사내 티켓 데이터베이스에서 해당 과제의 최신 6건(티켓 번호, 일자, 작업 제목)을 마크다운 표로 깔끔하게 정리하여 즉시 답변합니다.
3. **후속 작업 연계**:
   - *"위 1번 작업과 유사하게 작업계획서 써줘"*라고 이어서 요청할 수 있습니다.

### 시나리오 3: AI 설정 모달 (AI Studio vs Vertex AI)
1. 웹 화면 우측 상단의 **`[⚙️ AI 모델/키 설정]`** 버튼 클릭.
2. **키 종류 선택**:
   - `Google AI Studio`: 무료 티어 이용 시 선택 (`gemini-3.5-flash-lite` 추천)
   - `Vertex AI / Agent Platform`: 엔터프라이즈 키 이용 시 선택 (`gemini-3.8-flash` 최신 플래그십 사용 가능)
3. **`[🔄 연결 테스트]` 버튼**:
   - 키와 모델이 정상 통신하는지 1토큰 핑 테스트 수행 후 초록색 체크 확인.
4. **`[설정 저장]`**:
   - 브라우저 로컬 스토리지에 안전하게 보관되어 새로고침 후에도 유지됩니다.

---

## 🧪 6. 자체 검증 및 테스트 (Verification)

프로젝트 루트에서 제공되는 3종의 단위 테스트 스크립트를 통해 언제든 무결성을 점검할 수 있습니다:

```bash
# 1. 2-Turn 대화 및 엑셀 생성 검증
python test_flow.py

# 2. 과제별(DQA, SCOUTER) 한정 Outline 검색 및 전용 엑셀 매핑 검증
python test_project_scope.py

# 3. 사내 티켓 DB 기반 최근 작업계획서 목록 조회 검증
python test_list_query.py
```

모든 테스트 통과 시 `Exit Code 0`과 함께 터미널에 상세 검증 결과가 출력됩니다.

---

## 🔧 7. 트러블슈팅 및 FAQ

### Q1. 포트 8000이 이미 사용 중이라는 오류가 발생합니다.
- **해결책**: `.env` 파일에서 `PORT=8080`과 같이 포트를 변경한 후 `python run.py`를 다시 실행하세요.

### Q2. Outline API 연결 시 401 Unauthorized 오류가 발생합니다.
- **해결책**: 본 앱은 **무중단 Fallback 런북 메커니즘**이 내장되어 있습니다. Outline 키가 만료되더라도 내장된 사내 표준 런북(DQA, SCOUTER, DHS 등)이 즉시 대체 동작하므로 작업계획서 생성에는 전혀 지장이 없습니다. 신규 키 발급 시 `.env`의 `OUTLINE_API_KEY`를 갱신하시면 Live 검색으로 자동 전환됩니다.

### Q3. API 키 없이도 동작하나요?
- **해결책**: 네, 가능합니다. Gemini API 키가 입력되지 않은 상태에서는 지능형 룰 기반 Fallback 엔진이 동작하여 표준 템플릿 기반으로 엑셀을 생성합니다. Gemini API 키를 등록하시면 실시간 LLM 추론(런북 분석 및 맞춤형 CLI 생성)이 활성화됩니다.
