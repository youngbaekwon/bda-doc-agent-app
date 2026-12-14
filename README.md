# BDA 사내 작업계획서 자동 작성 에이전트 & 신규 입사자 온보딩 포털 (`bda_doc_agent_app`)

사내 **Outline 위키(`https://docs.opsman.kr`)**의 최신 작업계획서·런북과 **Google Cloud Firestore(`slack_embeddings`, 52,700+ 사내 슬랙 운영 스레드)**를 과제별(`DQA`, `SCOUTER`, `DHS`, `BDA` 등)로 실시간 하이브리드 검색(Dual RAG)하여:
1. **`main_agent_service/` (`bda-doc-agent`, Port `8000`)**: 클라우드 인프라 기술/운영 질의응답(Q&A) 및 사내 표준 원본 서식 엑셀(`.xlsx`) 작업계획서 자동 생성 에이전트
2. **`onboarding_service/` (`bda-onboarding-portal`, Port `8001`)**: 신규 입사자 전용 7단계 실무 온보딩 커리큘럼, Outline 원문 리더 팝업(다이어그램 프록시 포함), 온보딩 멘토 Q&A 및 실전 작업계획서 작성 실습 포털

> 📘 **타 GCP 프로젝트 이관, Slack API 수집, Vertex AI 임베딩 및 Firestore 적재, Cloud Run 배포 상세 가이드**:
> 👉 **[`runbook.md` (운영 및 타 프로젝트 이관 상세 런북)](./runbook.md)** 문서를 참고하세요.
> 🏛️ **두 서비스(`bda-doc-agent` & `bda-onboarding-portal`) 통합 아키텍처 및 상세 설계서**:
> 👉 **[`DESIGN_DOCUMENT.md` (시스템 상세 설계서)](./DESIGN_DOCUMENT.md)** 문서를 참고하세요.

---

## 📁 프로젝트 폴더 구조 (2개 독립 서비스 분리)

```text
bda_doc_agent_app/
├── runbook.md                        # 📘 운영 & 타 GCP 프로젝트 이관 마스터 런북 (Slack/Outline/임베딩/Firestore/Cloud Run)
├── deploy_cloudrun.bat               # 🚀 2개 서비스 통합 Cloud Run 배포 및 빌드 히스토리(최신 2개 유지) 정리 스크립트
│
├── main_agent_service/               # 🤖 [서비스 1] 메인 BDA 작업계획서 & Q&A 에이전트 (Port 8000)
│   ├── Dockerfile                    # Cloud Run 컨테이너 빌드 설정
│   ├── deploy_cloudrun.bat           # 메인 에이전트 단독 배포 + 최신 2개 리비전/이미지 유지 스크립트
│   ├── requirements.txt              # 파이썬 의존성 패키지
│   ├── run.py                        # 로컬 실행 스크립트 (Port 8000)
│   ├── templates/
│   │   └── standard_work_plan_template.xlsx
│   ├── backend/
│   │   ├── main.py                   # FastAPI 서버 & REST API (/api/chat, /api/onboarding/*, /api/ai-config 등)
│   │   ├── agent.py                  # Supervisor 오케스트레이터 (DocumentGenAgent)
│   │   ├── outline_client.py         # 실시간 Outline 위키 API 검색, 본문 정규화 및 첨부 이미지 프록시
│   │   ├── firestore_client.py       # Firestore(slack_embeddings) 768차원 벡터 + 운영 채널 하이브리드 검색
│   │   ├── gemini_client.py          # Google AI Studio & Vertex AI 통합 Gemini 호출 및 서버 공유 설정 관리
│   │   ├── excel_generator.py        # 사내 표준 엑셀 작업계획서 동적 빌더 (openpyxl)
│   │   └── subagents/                # 의도 분류기 및 History / QA / WorkPlan 서브에이전트
│   └── frontend/
│       └── index.html                # 메인 BDA 에이전트 SPA (Port 8000)
│
└── onboarding_service/               # 🎓 [서비스 2] 신규 입사자 온보딩 포털 (Port 8001)
    ├── Dockerfile                    # Cloud Run 컨테이너 빌드 설정
    ├── deploy_cloudrun.bat           # 온보딩 포털 단독 배포 + 최신 2개 리비전/이미지 유지 스크립트
    ├── requirements.txt              # 경량 프록시 의존성 패키지 (FastAPI, httpx 등)
    ├── main.py                       # 온보딩 전용 FastAPI 웹서버 및 메인 에이전트 API 프록시
    ├── run.py                        # 로컬 실행 스크립트 (Port 8001)
    └── frontend/
        └── index.html                # 신규 입사자 온보딩 포털 SPA (원문 리더 모달, 멘토 Q&A, 실습 워크스페이스)
```

---

## 🌐 Cloud Run 배포 주소 (`turing-outrider-509407-d7` / `asia-northeast3`)

- **메인 BDA 작업계획서 & Q&A 에이전트 (`bda-doc-agent`)**:
  👉 https://bda-doc-agent-uaxyhrgyia-du.a.run.app
- **신규 입사자 온보딩 포털 (`bda-onboarding-portal`)**:
  👉 https://bda-onboarding-portal-uaxyhrgyia-du.a.run.app

---

## 🚀 로컬 실행 및 Cloud Run 배포 방법

### 1. 로컬 실행
```powershell
# [터미널 1] 메인 BDA 에이전트 실행 (http://localhost:8000)
cd main_agent_service
python run.py

# [터미널 2] 신규 입사자 온보딩 포털 실행 (http://localhost:8001)
cd onboarding_service
python run.py
```

### 2. Cloud Run 배포 (최신 빌드 2개 자동 유지 포함)
```powershell
# 전체 배포
.\deploy_cloudrun.bat

# 또는 개별 폴더에서 단독 배포
cd main_agent_service && .\deploy_cloudrun.bat
cd onboarding_service && .\deploy_cloudrun.bat
```
