import os
import re
import time
import asyncio
import logging
import httpx
from typing import List, Dict, Any, Optional, Tuple
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)

OUTLINE_API_KEY = os.getenv("OUTLINE_API_KEY", "ol_api_hT59gdzGKOfZuPVnHHgdHX9eS8l2eRPlDs7oDt")
OUTLINE_API_URL = os.getenv("OUTLINE_API_URL", "https://docs.opsman.kr/api").rstrip("/")
OUTLINE_VERIFY_SSL = os.getenv("OUTLINE_VERIFY_SSL", "true").lower() == "true"

PROJECT_DEFAULTS = {
    "DQA": {
        "default_project": "sec-dqa-host-stg",
        "default_group": "dqa-core-engineers",
        "default_role": "BigQuery Data Viewer & Storage Admin",
    },
    "SCOUTER": {
        "default_project": "scouter-prd-host",
        "default_group": "scouter-ops-team",
        "default_role": "Monitoring Editor & Metric Viewer",
    },
    "DHS": {
        "default_project": "dhs-analytics-prd",
        "default_group": "dhs-operator-group",
        "default_role": "Data Engineer",
    },
    "BDA": {
        "default_project": "bda-analytics-dev",
        "default_group": "bda-dev-group",
        "default_role": "Member",
    },
}

# 사내 과제별 표준 런북 데이터베이스 (DQA, SCOUTER, DHS, BDA 등 - 실제 Outline 문서 URL 연동)
PROJECT_KNOWLEDGE_BASE = [
    {
        "id": "doc_dqa_user_add",
        "project": "DQA",
        "title": "2026-10-08 BDP-189824 [DQA] BigQuery 권한 부여 요청 (DQA 표준 런북)",
        "collection": "DQA-인프라운영",
        "url": "https://docs.opsman.kr/doc/2026-10-08-bdp-189824-dqa-bigquery-m7udZPTmL4",
        "env_cloud": "GCP",
        "default_project": "sec-dqa-host-stg",
        "default_group": "dqa-core-engineers",
        "default_role": "BigQuery Data Viewer & Storage Admin",
        "content": """
# [DQA 과제 전용] DQA 플랫폼 사용자 추가 및 권한 부여 표준 작업 절차서

## 1. DQA 과제 개요
본 문서는 DQA(Data Quality Assurance) 프로젝트(sec-dqa-host-stg, bigdata-dqa-data)의 IAM 및 접근 통제를 위한 표준 절차서입니다.
DQA 환경은 데이터 검증 및 파이프라인 무중단 유지가 최우선이므로, 전용 그룹(dqa-core-engineers, dqa-data-srph-dev, dqa-analytics)을 통해서만 권한을 부여합니다.

## 2. DQA 작업계획서 필수 요구 항목
1. **DQA 대상 그룹명**: dqa-core-engineers (엔지니어), dqa-data-srph-dev 또는 dqa-analytics (분석가)
2. **추가할 사용자 계정**: 사내 정규 이메일 (예: gildong.hong@samsung.com)
3. **부여할 DQA 역할**: BigQuery Data Viewer, Composer User 등
4. **작업 예정 일시**: 정기 작업시간 (평일 14:00~16:00 권장)

## 3. DQA 표준 실행 절차 (CLI)
- Step 1: DQA 그룹 기존 멤버 조회
  `gcloud identity groups memberships list --group-email=dqa-core-engineers@samsung.com`
- Step 2: DQA 그룹 멤버 추가 실행
  `gcloud identity groups memberships add --group-email=dqa-core-engineers@samsung.com --member-email={USER_EMAIL} --roles=MEMBER`
- Step 3: DQA BigQuery 및 인스턴스 접근 권한 반영 확인
  `gcloud projects get-iam-policy sec-dqa-host-stg --flatten="bindings[].members" --format='table(bindings.role)' --filter="bindings.members:{USER_EMAIL}"`

## 4. DQA 긴급 롤백(Rollback) 절차
- 오류 발생 시 즉시 DQA 그룹에서 멤버 제외:
  `gcloud identity groups memberships delete --group-email=dqa-core-engineers@samsung.com --member-email={USER_EMAIL} --quiet`
"""
    },
    {
        "id": "doc_scouter_user_add",
        "project": "SCOUTER",
        "title": "2026-07-10 작업계획서_BDP-184425_Scouter_유저그룹_인원추가 (SCOUTER 표준 런북)",
        "collection": "SCOUTER-운영",
        "url": "https://docs.opsman.kr/doc/2026-07-10-_bdp-184425_scouter__-KeY3zvJexe",
        "env_cloud": "GCP",
        "default_project": "scouter-prd-host",
        "default_group": "scouter-ops-team",
        "default_role": "Monitoring Editor & Metric Viewer",
        "content": """
# [SCOUTER 과제 전용] SCOUTER 모니터링 사용자 추가 표준 런북

## 1. SCOUTER 과제 개요
SCOUTER APM 및 인프라 매트릭 수집 서버(scouter-prd-host)의 관제 권한을 제어하는 표준 절차서입니다.
운영 그룹은 scouter-ops-team을 사용합니다.

## 2. 작업계획서 필수 요구 항목
1. 대상 그룹: scouter-ops-team
2. 사용자 계정: 담당자 사내 이메일
3. 작업 일시: 운영 점검 시간

## 3. 표준 실행 절차
- Step 1: `gcloud identity groups memberships list --group-email=scouter-ops-team@samsung.com`
- Step 2: `gcloud identity groups memberships add --group-email=scouter-ops-team@samsung.com --member-email={USER_EMAIL}`
- Step 3: SCOUTER 웹 콘솔 로그인 및 대시보드 열람 확인
"""
    },
    {
        "id": "doc_dhs_user_add",
        "project": "DHS",
        "title": "2026-10-02 BDP-189518 [DHS] Bastion 호스트 및 사용자 권한 표준 절차서",
        "collection": "DHS-플랫폼",
        "url": "https://docs.opsman.kr/doc/2026-10-02-bdp-189518-dhs-bastion-19L6X58Emm",
        "env_cloud": "GCP",
        "default_project": "dhs-analytics-prd",
        "default_group": "dhs-operator-group",
        "default_role": "Data Engineer",
        "content": """
# [DHS 과제 전용] DHS 사용자 등록 절차서
DHS(Data Hub Service) 전용 dhs-operator-group 사용자 추가 표준 절차.
"""
    },
    {
        "id": "doc_bda_common_user_add",
        "project": "BDA",
        "title": "[BDA] 공용계정 사용자 추가 및 BDA 빅데이터 공통 플랫폼 IAM 가이드",
        "collection": "BDA-클라우드운영",
        "url": "https://docs.opsman.kr/doc/6ro17jqp6roe7kcvioycroyaqeyekcdstptqsia-DNxSbO9h9i",
        "env_cloud": "GCP",
        "default_project": "bda-analytics-dev",
        "default_group": "bda-dev-group",
        "default_role": "Member",
        "content": """
# [BDA 과제] 빅데이터 분석 플랫폼 공통 사용자 추가 가이드
대상 그룹: bda-analytics-dev, bda-core-team
"""
    }
]

def detect_all_project_scopes(text: str) -> List[str]:
    """텍스트에서 언급된 모든 과제명(DQA, SCOUTER, DHS, BDA)을 등장 순서대로 추출합니다."""
    if not text:
        return []
    text_upper = text.upper()
    # 파이썬 3 정규식에서 \b는 한글 음절도 단어 문자(\w)로 간주하므로
    # 'scouter에는', 'dqa에서'처럼 뒤에 한글 조사가 바로 붙어도 인식되도록 영숫자 경계 lookaround 사용
    patterns = [
        ("DQA", r'(?<![A-Z0-9])DQA(?![A-Z0-9])|디큐에이|BIGDATA-DQA|SEC-DQA'),
        ("SCOUTER", r'(?<![A-Z0-9])SCOUTER(?![A-Z0-9])|스카우터'),
        ("DHS", r'(?<![A-Z0-9])DHS(?![A-Z0-9])|디에이치에스'),
        ("BDA", r'(?<![A-Z0-9])BDA(?![A-Z0-9])|비디에이|BIGDATA-SA|(?<![A-Z0-9])SA-[DPS]-|\[SA\]|SAMSUNG\s*ANALYTICS'),
    ]
    found_with_pos = []
    for proj_name, pat in patterns:
        m = re.search(pat, text_upper)
        if m:
            found_with_pos.append((m.start(), proj_name))
    found_with_pos.sort(key=lambda x: x[0])
    return [p for _, p in found_with_pos]


def detect_project_scope(text: str) -> Optional[str]:
    """텍스트에서 사용자가 명시한 첫 번째 과제명(DQA, SCOUTER, DHS, BDA 등)을 추출합니다."""
    scopes = detect_all_project_scopes(text)
    return scopes[0] if scopes else None


def infer_gcp_project_from_text(text: str, default_scope: Optional[str] = None) -> Optional[str]:
    """리소스명(예: dqa-p-service-ce-web-an3a-001)이나 본문에서 실제 GCP 프로젝트 ID를 추론합니다."""
    if not text:
        return None
    # 1. 명시적 GCP 프로젝트 ID 패턴 매칭
    explicit_match = re.search(
        r'\b((?:bigdata-dqa|sec-dqa|bigdata-sa|scouter|dhs|bda-analytics|analytics)-[a-z0-9-]+)\b',
        text,
        re.IGNORECASE,
    )
    if explicit_match:
        return explicit_match.group(1).lower()

    # 2. GCE VM / 리소스 명명 규칙 기반 추론 (예: dqa-p-service-ce-web-an3a-001 -> bigdata-dqa-service)
    res_match = re.search(r'\b(dqa|sa)-([psd])-(service|ingest|data|common|host|ops)-', text, re.IGNORECASE)
    if res_match:
        proj_prefix = res_match.group(1).lower()
        env_char = res_match.group(2).lower()
        domain_part = res_match.group(3).lower()
        if proj_prefix == "dqa":
            if env_char == "p":
                return f"bigdata-dqa-{domain_part}"
            elif env_char == "s":
                return f"sec-dqa-{domain_part}-stg"
            elif env_char == "d":
                return f"sec-dqa-{domain_part}-dev"
        elif proj_prefix == "sa":
            env_map = {"p": "prod", "s": "stg", "d": "dev"}
            return f"bigdata-sa-{domain_part}-{env_map.get(env_char, 'prod')}"

    return None


SEARCH_STOP_WORDS = {
    "작업계획서", "작업", "계획서", "작성해줘", "작성해줘요", "작성해주세요", "작성", "만들어줘", "만들어줘요",
    "만들어주세요", "만들어", "생성해줘", "생성해줘요", "생성해주세요", "생성", "써줘", "써줘요", "알려줘",
    "알려줘요", "알려주세요", "확인해줘", "확인해줘요", "확인해주세요", "확인", "변경해줘", "변경해줘요",
    "변경하", "변경하는", "변경", "바꿔줘", "바꿔줘요", "수정해줘", "수정해줘요", "추가해줘", "추가해줘요",
    "어떻게", "해야되나요", "해야되는지", "해야하나요", "해야하는지", "해야", "되나요", "되는지", "하나요", "하는지",
    "필요없나요", "필요한가요", "필요한지", "필요해", "필요", "있나요", "없나요", "있는지", "없는지", "인가요", "건가요", "까요", "나요",
    "무엇인가요", "뭔가요", "무슨", "어떤", "정보가", "정보", "해줘", "해줘요", "해주세요", "요청", "관련", "대해", "대한",
    "사용이력", "이력", "사용내역", "내역", "사용여부", "사용중", "사용", "여부",
    "할", "때", "시", "경우", "문의", "질문", "설명해줘", "설명", "방법", "절차", "가이드", "런북", "문서",
    "유사하게", "비슷하게", "참고해서", "참고하여", "기반으로", "바탕으로", "아래", "내용", "위", "중", "에서", "그리고", "그", "이", "저",
    "대상", "프로젝트", "프로젝트간", "프로젝트는", "프로젝트인데요", "작업일시", "일시", "일정", "내일", "오늘", "모레", "시간",
    "오전", "오후", "추가로", "추가", "수준", "가능한지", "가능할지", "가능한가요", "가능할까요", "가능여부", "가능",
    "궁금합니다", "궁금해요", "궁금하네요", "궁금", "부탁드립니다", "부탁", "감사합니다", "안녕하세요",
    "검색해줘", "검색해줘요", "검색해주세요", "검색해", "검색", "찾아줘", "찾아줘요", "찾아주세요", "찾아",
    "조회해줘", "조회해줘요", "조회해주세요", "조회해", "조회", "슬랙", "위키", "사내", "채널", "자료",
    "현황", "상황", "상태", "결과", "최근", "지금", "현재", "기존", "이전", "과거", "전반", "전체",
    "정리해줘", "정리해줘요", "정리", "요약해줘", "요약해줘요", "요약", "보여줘", "보여줘요", "보여주세요", "말해줘",
    "내용들", "것", "많이", "많은", "많은데", "많던데", "목록", "리스트",
    "관련된", "어땠나요", "됐나요", "되었나요", "있던데", "말고", "아닌", "아니고", "제외", "사례",
    "DQA", "SCOUTER", "DHS", "BDA", "스카우터", "디큐에이", "디에이치에스", "비디에이",
}


def extract_search_keywords(text: str) -> List[str]:
    """자연어 질문/요청 문장에서 Outline 검색용 핵심 기술/도메인 키워드만 추출합니다."""
    raw_tokens = re.findall(r'[A-Za-z0-9가-힣_-]+', text)
    keywords: List[str] = []

    for tok in raw_tokens:
        if tok.isdigit():
            continue
        if tok.upper() in SEARCH_STOP_WORDS or tok in SEARCH_STOP_WORDS:
            continue

        # 한글 조사/어미 제거
        cleaned = tok
        for suffix in ("인데요", "인데", "에서는", "에서도", "으로는", "에는", "에도", "에서", "으로", "에게", "이랑", "하고", "하는", "할", "은", "는", "이", "가", "을", "를", "의", "에", "로", "와", "과", "도", "만", "랑"):
            if len(cleaned) > len(suffix) + 1 and cleaned.endswith(suffix):
                cleaned = cleaned[:-len(suffix)]
                break

        if cleaned.isdigit() or cleaned.upper() in SEARCH_STOP_WORDS or cleaned in SEARCH_STOP_WORDS:
            continue
        if len(cleaned) < 2 and not cleaned.isalnum():
            continue
        if cleaned not in keywords:
            keywords.append(cleaned)

    return keywords


# Outline '[삼성전자] BigData Analytics' 컬렉션 ID 및 과제별 전체 루트 폴더 ID
BDA_COLLECTION_ID = "48c972c5-c475-46c4-8b61-474d7fc6f204"

PROJECT_ROOT_FOLDER_IDS = {
    "COMMON": [
        "3366ec94-07d7-4e30-937a-edff28a1f667",  # 0. 프로젝트 관리 (접속 시스템, 담당자, 티켓 처리 등)
        "c5ba49d1-e4df-41b3-8318-07225bcfeeb7",  # Onboarding (삼성전자 환경 세팅 Check List 등)
        "9832f4db-8c8a-4fe8-99c1-130e13075077",  # 2. DevOps > Cloud(Infra) (Naming Rule 등)
    ],
    "DQA": [
        "f2b40bb5-c4d4-4872-b4a4-5a8d48edc770",  # 1. Service > 1.5 DQA
        "1d359593-134b-40be-aa34-fe04a76e9e1f",  # 91. 인수인계 > 91-02. DQA (TA/DE 아키텍처, 게이트웨이, IAM 그룹, 모니터링, 장애 점검)
        "933980c9-e939-4e09-91ca-47e791ed2f07",  # Onboarding > Onboarding 정리 문서 - 노지호 (DQA/SA 프로젝트, CL/Regular, Glossary)
    ],
    "DHS": [
        "6cc1058d-aacd-44fd-a9dd-3398f55a1bf9",  # 1. Service > 1.7 DHS
        "416fa36a-9006-4f55-b947-6b117e6921b6",  # 1. Service > 1.6 Scouter (DHS Architecture, DHS Monitoring, 그룹/유저 리스트, 서버 목록 포함)
        "2484da3e-a18e-4f81-8330-9dd38b32114d",  # 91. 인수인계 > 91-05. SCOUTER (인수인계 (DHS) 포함)
    ],
    "SCOUTER": [
        "416fa36a-9006-4f55-b947-6b117e6921b6",  # 1. Service > 1.6 Scouter (Scouter Architecture, Monitoring, 장애 점검, Jenkins, 그룹 리스트)
        "2484da3e-a18e-4f81-8330-9dd38b32114d",  # 91. 인수인계 > 91-05. SCOUTER
    ],
}

# Outline '운영업무 > 2. DevOps > 작업계획서' 하위 과제별 최신(26년) 폴더 문서 ID
WORK_PLAN_FOLDER_IDS = {
    "DQA": ["1c157d71-ecd9-4d1e-b85e-c6c8708d9682"],          # DQA 과제 > DQA 26년
    "SCOUTER": [
        "199ced85-ae23-4f48-8404-19202146a82a",              # DHS / SCOUTER 과제 > DHS/Scouter 26년
        "1c157d71-ecd9-4d1e-b85e-c6c8708d9682",              # DQA 26년 내 오분류된 Scouter 문서 포함
    ],
    "DHS": [
        "199ced85-ae23-4f48-8404-19202146a82a",              # DHS / SCOUTER 과제 > DHS/Scouter 26년
        "1c157d71-ecd9-4d1e-b85e-c6c8708d9682",              # DQA 26년 내 오분류된 DHS 문서 포함
    ],
    "BDA": [
        "1c157d71-ecd9-4d1e-b85e-c6c8708d9682",
        "199ced85-ae23-4f48-8404-19202146a82a",
    ],
}

# Outline 과제 전반에서 발굴된 핵심 문서 카탈로그 (작업계획서 외 아키텍처·인수인계·모니터링·네이밍·운영가이드 총망라)
PROJECT_CORE_OUTLINE_DOCS: Dict[str, List[Dict[str, str]]] = {
    "COMMON": [
        {
            "id": "a466f4b3-2733-4244-ac27-f3cf3a8ef981",
            "title": "0. 삼성 전자 환경 세팅 Check List",
            "category": "env_setup",
            "category_label": "Day-1 환경 세팅 · 계정/방화벽",
            "url": "https://docs.opsman.kr/doc/0-check-list-RLPceifDv9",
            "summary": "AD 계정(.id), Knox, SCOP RBS(RBS-SCOP-1077), MX28 RBS, SBC VDI(secvdi.sbc-cloud.com), GCP 계정(@org.bigdata.samsung.com), IT4U 방화벽, IPA, Jira/Confluence/GitHub 신청 절차",
        },
        {
            "id": "a6ca491c-0900-44f1-9d04-5caeb304890a",
            "title": "운영 업무 접속 시스템",
            "category": "env_setup",
            "category_label": "필수 접속 시스템 URL",
            "url": "https://docs.opsman.kr/doc/7jq07jibioyxheustcdsojhsho0g7iuc7iqk7ywc-UteeKaLIuI",
            "summary": "SCOP(scop.sec.samsung.net), IPA(ipa.samsungsre.com), IT4U(it4u.sec.samsung.net), Niffler(niffler.samsungsre.com), Jira(jira-mx.sec.samsung.net), RBS, SBC 접속 URL 및 용도",
        },
        {
            "id": "e58a893a-bdb0-47aa-b72d-7ec3320baa68",
            "title": "일반 업무(Ticket) 처리 및 배포 원칙",
            "category": "ops_rule",
            "category_label": "티켓 처리 · 배포/결재 수칙",
            "url": "https://docs.opsman.kr/doc/ticket-KeMaDck6gL",
            "summary": "운영계 작업 시 작업계획서 작성 및 Jira 결재 승인번호 필수, 개발계는 방화벽/권한 외 결재 불필요, 배포는 2인 1조 원칙, Jira Label 'cloit' + 소문자 서비스 태그 등록",
        },
        {
            "id": "30baee4e-189b-4678-ab6f-e72bbea45f5d",
            "title": "Resource Naming Convention (리소스 명명 규칙)",
            "category": "infra_naming",
            "category_label": "GCP 리소스 네이밍 규칙",
            "url": "https://docs.opsman.kr/doc/resource-naminng-convention-4BvtlPQOR2",
            "summary": "{과제(dqa/dhs/scouter)}-{환경(p/s/d)}-{도메인(host/data/service/ingest)}-{리소스타입(ce/sql/cs/sec/net)}-{서비스명}-{리전(an3a)}-{순번(001)} 표준 명명 체계",
        },
        {
            "id": "281a6138-8f5b-46fa-83b6-7e8af93dfb93",
            "title": "운영 담당자 및 VDI 연장 담당자 안내",
            "category": "iam_channels",
            "category_label": "담당자 · 커뮤니케이션",
            "url": "https://docs.opsman.kr/doc/7jq07jibioultoulueyeka-AB305tSwRa",
            "summary": "PM/Sub-PM 및 과제별 PL·TA·DE 담당자 현황, VDI 연장 담당자(DQA: 최하민 프로 / Scouter·DHS: 이윤 프로)",
        },
    ],
    "DQA": [
        {
            "id": "a9228716-0476-462a-815b-3c6f28ca5f8c",
            "title": "1.5+DQA (Device Quality Analytics 서비스 개요)",
            "category": "overview_arch",
            "category_label": "과제 개요 · 도메인",
            "url": "https://docs.opsman.kr/doc/15dqa-SyzWoCojFy",
            "summary": "MX 사업부 제품(Mobile/Wearable/NC) 품질 로그 기반 H/W·S/W 시장 품질 현황(AP REST, CP DROP, APP FCNR, POWER AAPP, BATTERY BATE, OVERHEAT HEAT) 분석 및 Dashboard·Trend Report·Market Sensing·Siren 제공",
        },
        {
            "id": "f15ee9dd-8d57-4237-8a74-e4abbe3f25e9",
            "title": "1. 통합 수집 DQA/SA GCP 프로젝트 구성도",
            "category": "env_infra",
            "category_label": "GCP 프로젝트 맵",
            "url": "https://docs.opsman.kr/doc/1-dqasa-gcp-bMkw6B6pCC",
            "summary": "서비스(sec-dqa-service-dev/stg, bigdata-dqa-service), 수집(sec-dqa-ingestion-dev/stg, bigdata-dqa-ingest), 호스트(sec-dqa-host-dev/stg, bigdata-dqa-host), 데이터(sec-dqa-analytics-dev/stg, bigdata-dqa-data) 4대 도메인 구조",
        },
        {
            "id": "c0a805cf-c5cf-4d84-bbed-817255866672",
            "title": "DQA Architecture (TA 전체 인프라 아키텍처)",
            "category": "overview_arch",
            "category_label": "아키텍처",
            "url": "https://docs.opsman.kr/doc/dqa-architecture-58vMtNaX4L",
            "summary": "DQA Host(Shared VPC) 중심 Service·Ingest·Data 프로젝트 연동, LB, GKE, Composer, BigQuery, Cloud SQL 전체 인프라 아키텍처",
        },
        {
            "id": "e65afe48-da10-4763-8b62-de8a691e64cc",
            "title": "1. DQA DE Architecture & 데이터 파이프라인",
            "category": "overview_arch",
            "category_label": "데이터 파이프라인 · DE",
            "url": "https://docs.opsman.kr/doc/1-dqa-de-architecture-Ex4mDrRMAr",
            "summary": "DQA 데이터 엔지니어링 파이프라인(수집 로그 → CL 가공 → Regular 마트/집계 → 서비스 대시보드/Siren) 아키텍처",
        },
        {
            "id": "4e345153-8277-432b-a576-ab320fa8e9c3",
            "title": "0. CL/Regular Overview (데이터 가공 및 정규 배치)",
            "category": "overview_arch",
            "category_label": "데이터 파이프라인 · 배치",
            "url": "https://docs.opsman.kr/doc/0-clregular-overview-s2WaRDjghq",
            "summary": "CL(UDC, DDC, CDC, RDM, EMR, AGR) 로그 수집·파싱 흐름 및 Regular(정규 마트 생성), Siren 알람, Airflow DAG 운영 구조",
        },
        {
            "id": "a16881a7-0481-42bf-92b2-971e8322dec3",
            "title": "DQA_DE_Glossary (테이블 분류 및 약어 사전)",
            "category": "overview_arch",
            "category_label": "용어집 · 스키마 규칙",
            "url": "https://docs.opsman.kr/doc/dqa_de_glossary-wNC0Dh7ppQ",
            "summary": "테이블 분류(ana 분석, bas 기본집계, cd 코드, hst 이력, mst 마스터), 기기(mob, nc, wer), 데이터 원천(agr, cdc, ddc, emr, rdm, udc) 약어 정리",
        },
        {
            "id": "18e506eb-45f4-4057-b5ce-ba68e4dd37c8",
            "title": "DQA 업무사이트 및 Gateway 접속 확인",
            "category": "env_infra",
            "category_label": "Gateway · 접속 정보",
            "url": "https://docs.opsman.kr/doc/dqa-qVR3KNGOsU",
            "summary": "DEV/STG/PRD Gateway(34.64.185.158, 34.64.93.92, 34.64.170.207), BQ Gateway, DB Gateway IP 및 SSH 포트(2022) 접속 정보",
        },
        {
            "id": "a3f701ab-49cd-4024-ae6e-177312a4e284",
            "title": "DQA IAM Group list (권한 그룹 목록)",
            "category": "iam_channels",
            "category_label": "IAM 그룹 · 권한",
            "url": "https://docs.opsman.kr/doc/iam-group-list-Lofr0aT6lr",
            "summary": "dqa-adm, dqa-ta-ops, dqa-data-ops, dqa-ingest-ops, dqa-service-ops, dqa-data-engineer 등 역할별 GCP IAM 그룹 정의",
        },
        {
            "id": "8fe9660f-7fee-4e73-ab12-a2a2e0d25d57",
            "title": "DQA DE Slack Channel (주요 슬랙 채널 안내)",
            "category": "iam_channels",
            "category_label": "슬랙 채널 · 알람",
            "url": "https://docs.opsman.kr/doc/dqa-de-slack-channel-eaZhK2dZVW",
            "summary": "내부(#cloit-in-dqa, #cloit-in-dataops, #cloit-in-emergency) 및 고객 협업(#dqa_bespin_ops, #dqa-cl-alarm, #dqa-gcp-alram, #dqa-정규잡-운영) 채널",
        },
        {
            "id": "c44d42f8-678d-496c-8bb7-9fa3ce894fd8",
            "title": "DQA TA System Daily Monitoring (일일 점검 가이드)",
            "category": "ops_monitoring",
            "category_label": "일일 모니터링 · 점검",
            "url": "https://docs.opsman.kr/doc/dqa-ta-system-daily-monitoring-ARyzAh5xaN",
            "summary": "DQA TA 인프라 일일 상시 모니터링 항목(GKE, Composer, Cloud SQL, LB, VM 리소스 및 알람 확인 절차)",
        },
        {
            "id": "175bc3d3-a56d-44e5-a79d-415a4a694c9b",
            "title": "DQA 장애시 점검 항목",
            "category": "ops_monitoring",
            "category_label": "장애 대응 · 트러블슈팅",
            "url": "https://docs.opsman.kr/doc/dqa-7JXlmEEuUj",
            "summary": "DQA 서비스/수집/데이터 장애 발생 시 단계별 헬스체크 및 긴급 점검 체크리스트",
        },
        {
            "id": "32f768af-f36d-4813-a35c-92778dc934c9",
            "title": "DQA DE 이슈 Case 및 처리 가이드",
            "category": "handover_guides",
            "category_label": "주요 이슈 · 처리 가이드",
            "url": "https://docs.opsman.kr/doc/dqa-de-case-6v22q7Vdhk",
            "summary": "Airflow DAG 실패, BigQuery 슬롯/쿼리 지연, 수집 지연 등 DQA DE 주요 장애/이슈 케이스별 조치 가이드",
        },
        {
            "id": "4ebaa104-982d-4af4-9fcd-13c57427fa48",
            "title": "업무 인수인계 (DQA 종합 인수인계서)",
            "category": "handover_guides",
            "category_label": "인수인계서",
            "url": "https://docs.opsman.kr/doc/7jef66y0ioyduoyimoyduoqzha-LuRvchKhPG",
            "summary": "DQA TA/DE 운영 전반의 정기 업무, 인프라 관리, 권한/방화벽/프록시 변경 및 인수인계 핵심 사항",
        },
    ],
    "DHS": [
        {
            "id": "29979e50-5e6e-4332-8c36-d262043dcb67",
            "title": "DHS-Architecture (Data Hub Service 아키텍처)",
            "category": "overview_arch",
            "category_label": "아키텍처",
            "url": "https://docs.opsman.kr/doc/dhs-architecture-zmKfHeFWim",
            "summary": "DHS(Data Hub Service) Host·Service·Data 프로젝트 아키텍처, 프론트엔드/백엔드 서비스, Cloud SQL, BigQuery 연동 구조",
        },
        {
            "id": "68cf5558-4d0b-44ce-bb6a-504c47178313",
            "title": "SLO / SLI 정리 (DHS · Scouter 서비스 수준 목표)",
            "category": "ops_monitoring",
            "category_label": "SLO / SLI · 가용성 기준",
            "url": "https://docs.opsman.kr/doc/slo-sli-dhs-scouter-h6Pjw18paH",
            "summary": "DHS front(가용성 99.9%, 응답속도 p95 1,000ms 이하), Cloud Armor 보안 정책 차단(denied_by_security_policy)은 4xx 집계이나 장애에서 제외",
        },
        {
            "id": "8774366a-f5f0-4f01-87a0-339c26cb9330",
            "title": "DHS Monitoring (Grafana DIR-alert 관제 체계)",
            "category": "ops_monitoring",
            "category_label": "모니터링 · 알람 정책",
            "url": "https://docs.opsman.kr/doc/dhs-monitoring-DcCd6mL88j",
            "summary": "Grafana(DIR-alert) 기반 Composer DAG/Task fail, LB 4xx/5xx/Armor Block, Memory OOM, GitAction WIF, Instance CPU>80 알람 정책",
        },
        {
            "id": "2f4bae03-4c1e-4b9c-b791-1e6f9f91d3c6",
            "title": "DHS, SCOUTER 그룹 및 유저 리스트",
            "category": "iam_channels",
            "category_label": "IAM 그룹 · 유저 현황",
            "url": "https://docs.opsman.kr/doc/dhs-scouter-h801V7xqbI",
            "summary": "dhs-d-gr-data@org.bigdata.samsung.com, scouter-gr-admin 등 DHS/SCOUTER 환경별 IAM 그룹 및 소속 엔지니어 현황",
        },
        {
            "id": "19b2f5a3-004e-4ede-b25c-ab4ec3bdc1e4",
            "title": "DHS 서버 목록 및 점검 스크립트",
            "category": "env_infra",
            "category_label": "GCE 서버 · Gateway 목록",
            "url": "https://docs.opsman.kr/doc/2026-10-23-eRcK5Ory5g",
            "summary": "dhs-d-data-ce-gateway-an3a-001(34.64.199.18), cli, db-gateway, bq-gateway, dhs-d-service-ce-deploy-an3a-001 등 주요 VM 목록 및 점검 스크립트",
        },
        {
            "id": "2db6d0a6-fef6-41fa-953e-28f26c4fa128",
            "title": "Cloud SQL 8.4 Upgrade (DHS · Scouter DB 현황)",
            "category": "env_infra",
            "category_label": "Cloud SQL · DB 인스턴스",
            "url": "https://docs.opsman.kr/doc/cloud-sql-84-upgrade-TTvkmWGjB3",
            "summary": "DHS(dhs-d-service-sql-meta-an3, dhs-p-service-sql-meta-an3) 및 Scouter Cloud SQL 구성 및 버전 관리 가이드",
        },
        {
            "id": "34ebe84e-c017-41a9-9298-647780d58cc5",
            "title": "인수인계 (DHS 운영 인수인계서)",
            "category": "handover_guides",
            "category_label": "인수인계서",
            "url": "https://docs.opsman.kr/doc/dhs-623ie1Qc0Y",
            "summary": "DHS 과제 인프라 운영, Bastion/Gateway 접근, 배포 지원, 방화벽/권한 처리 및 주요 운영 인수인계 사항",
        },
    ],
    "SCOUTER": [
        {
            "id": "009871bb-5d45-4d6a-8f8c-cd7dcd1733a9",
            "title": "Scouter-Architecture (시스템 아키텍처)",
            "category": "overview_arch",
            "category_label": "아키텍처",
            "url": "https://docs.opsman.kr/doc/scouter-architecture-XxsmAcVKK0",
            "summary": "Scouter(DIR: https://dir.samsungdm.com) Host·Data·Service 프로젝트(bigdata-scouter-host/data/service-dev/prd) 아키텍처 및 데이터 흐름",
        },
        {
            "id": "68cf5558-4d0b-44ce-bb6a-504c47178313",
            "title": "SLO / SLI 정리 (DHS · Scouter 서비스 수준 목표)",
            "category": "ops_monitoring",
            "category_label": "SLO / SLI · 가용성 기준",
            "url": "https://docs.opsman.kr/doc/slo-sli-dhs-scouter-h6Pjw18paH",
            "summary": "Scouter API 가용성 99.9%(월 허용 다운타임 43분 12초), 응답속도 p95 500ms 이하, Cloud Armor 차단 트래픽 예외 기준",
        },
        {
            "id": "0e0eeeba-778c-4b55-91bd-caafaf656486",
            "title": "Scouter Monitoring (Grafana & Niffler 관제)",
            "category": "ops_monitoring",
            "category_label": "모니터링 · 알람 정책",
            "url": "https://docs.opsman.kr/doc/scouter-monitoring-vBpk6RCv0t",
            "summary": "Grafana(DIR-alert) 및 Niffler(scouter-ops-alert: Armor Block, CPU>80, Cert expiration 20d/40d, Container Pending, Disk>92) 관제",
        },
        {
            "id": "ca33afc8-6b43-4e02-83b2-1617ad4eb0fd",
            "title": "Scouter 장애시 점검 항목 (Health Check 런북)",
            "category": "ops_monitoring",
            "category_label": "장애 대응 · 헬스체크",
            "url": "https://docs.opsman.kr/doc/scouter-y7HDecgPha",
            "summary": "Scouter(bigdata-scouter-service-prd, bigdata-scouter-data-prd, https://dir.samsungdm.com) 및 DHS 장애 발생 시 GCP Monitoring 기반 점검 절차",
        },
        {
            "id": "2f4bae03-4c1e-4b9c-b791-1e6f9f91d3c6",
            "title": "DHS, SCOUTER 그룹 및 유저 리스트",
            "category": "iam_channels",
            "category_label": "IAM 그룹 · 유저 현황",
            "url": "https://docs.opsman.kr/doc/dhs-scouter-h801V7xqbI",
            "summary": "scouter-gr-admin, scouter-d-gr-data, scouter-p-gr-data, scouter-d-gr-service, scouter-p-gr-service(@org.bigdata.samsung.com) 권한 그룹 정리",
        },
        {
            "id": "147c3d9a-5a1d-46ca-a235-4c9f810a68ae",
            "title": "Scouter-Jenkins 설정 정보 및 배포 서버",
            "category": "env_infra",
            "category_label": "Jenkins · CI/CD 설정",
            "url": "https://docs.opsman.kr/doc/scouter-jenkins-khayrQdM0j",
            "summary": "Jenkins URL(seoul-scouter-jenkins.samsungdiroute.net, seoul-dir-jenkins-dev/prd.samsungdiroute.net), 계정(dirapp, scouter.sec) 및 홈 디렉토리 경로",
        },
        {
            "id": "2db6d0a6-fef6-41fa-953e-28f26c4fa128",
            "title": "Cloud SQL 8.4 Upgrade (Scouter · DHS DB 현황)",
            "category": "env_infra",
            "category_label": "Cloud SQL · DB 인스턴스",
            "url": "https://docs.opsman.kr/doc/cloud-sql-84-upgrade-TTvkmWGjB3",
            "summary": "Scouter(scouter-p-service-sql-data-an3, scouter-d-service-sql-data-an3) Cloud SQL 인스턴스 구성 및 업그레이드 절차",
        },
    ],
}

# 과제별 구조화된 온보딩 핵심 요약 프로필 (Outline 과제 전반 문서에서 추출된 실제 엔지니어링 데이터)
PROJECT_ONBOARDING_PROFILES: Dict[str, Dict[str, Any]] = {
    "COMMON": {
        "project": "COMMON",
        "name": "공통 온보딩 (Day-1 환경 세팅 & 운영 수칙)",
        "badge": "🧭 Day-1 필수 공통",
        "overview": (
            "삼성전자 빅데이터 센터(MX 사업부) 클라우드 운영 업무(DQA · DHS · SCOUTER)를 수행하기 위해 "
            "신규 투입 인력이 가장 먼저 완료해야 하는 계정/VDI/방화벽 세팅 및 사내 표준 티켓·배포 수칙입니다."
        ),
        "guide_chapters": [
            {
                "badge": "STEP 1 · 환경 세팅 가이드",
                "title": "신규 투입 인력 Day-1 ~ Week-1 필수 계정 · VDI · 방화벽 세팅 순서",
                "description": (
                    "삼성전자 클라우드 운영 업무는 보안 정책상 일반 PC에서 직접 GCP 콘솔이나 운영 서버에 접근할 수 없으며, "
                    "반드시 사내 AD 계정 발급 → RBS 권한 신청 → SBC(VDI 가상데스크톱) 접속 → IT4U 방화벽 오픈 순서로 환경을 준비해야 합니다."
                ),
                "doc_id": "a466f4b3-2733-4244-ac27-f3cf3a8ef981",
                "doc_title": "0. 삼성 전자 환경 세팅 Check List",
                "items": [
                    {
                        "label": "1단계: 삼성전자 AD 계정(.id) & Knox 발급",
                        "body": "사번 발급 후 삼성전자 AD 계정(`.id` 포맷)과 Knox 메일을 활성화합니다. 모든 사내 시스템(RBS, SBC, IT4U, Jira) 로그인의 기본 계정입니다."
                    },
                    {
                        "label": "2단계: RBS 권한 및 SBC(VDI) 신청",
                        "body": "SCOP RBS(`RBS-SCOP-1077`, 그룹장 합의 필수)와 MX28 RBS(`RBS-KOR-MX28`)를 신청한 뒤, SBC 포털(`https://secvdi.sbc-cloud.com`)에서 업무용 VDI를 할당받습니다."
                    },
                    {
                        "label": "3단계: GCP 계정(@org.bigdata.samsung.com) & IAM 그룹 편입",
                        "body": "빅데이터 조직 전용 GCP 계정을 발급받고, 본인이 담당할 과제(DQA / DHS / SCOUTER) 및 역할(TA / DE / Admin)에 맞는 IAM 그룹에 계정을 등록합니다."
                    },
                    {
                        "label": "4단계: IT4U 방화벽 오픈 신청",
                        "body": "본인에게 할당된 VDI 고정 IP에서 각 과제의 Gateway(Bastion) 서버 IP(SSH 2022 포트) 및 내부 웹/Jenkins 포털로 접근할 수 있도록 IT4U(`http://it4u.sec.samsung.net`)에서 방화벽 정책을 신청합니다."
                    },
                ],
            },
            {
                "badge": "STEP 2 · 운영/배포 표준 수칙",
                "title": "사내 표준 Jira 티켓 처리 · 작업계획서 결재 · 2인 1조 배포 원칙",
                "description": (
                    "운영계(PRD)와 개발계(DEV/STG)는 변경 관리 수준이 엄격히 구분됩니다. 모든 인프라/데이터 변경 작업은 아래 원칙을 준수하여 사고를 예방합니다."
                ),
                "doc_id": "e58a893a-bdb0-47aa-b72d-7ec3320baa68",
                "doc_title": "일반 업무(Ticket) 처리 및 배포 원칙",
                "items": [
                    {
                        "label": "운영계(PRD) 작업 원칙 (결재 및 작업계획서 필수)",
                        "body": "운영 환경의 리소스 변경·권한 부여·프록시/방화벽 설정·패치 작업 시 반드시 사내 표준 작업계획서(.xlsx)를 작성하고, Jira 티켓에 첨부하여 사전 결재(승인번호 확보)를 득한 뒤 작업 시간대에 수행합니다."
                    },
                    {
                        "label": "개발계(DEV/STG) 작업 원칙",
                        "body": "개발/검증 환경은 방화벽 및 IAM 권한 변경을 제외한 일반 작업 시 별도 사전 결재는 불필요하나, 작업 이력 추적을 위해 Jira 티켓 기록은 반드시 남겨야 합니다."
                    },
                    {
                        "label": "2인 1조 크로스 체크 & Jira 라벨 규칙",
                        "body": "모든 운영 배포 및 변경 작업은 작업자와 확인자 2인 1조로 명령어·파라미터·롤백 방안을 교차 검증하며 진행합니다. Jira 티켓 생성 시 라벨에 `cloit`(필수)과 대상 서비스 소문자 태그(예: `bigquery`, `iam`, `nginx`, `cloudsql`)를 반드시 기입합니다."
                    },
                ],
            },
            {
                "badge": "STEP 3 · 표준 리소스 명명 규칙",
                "title": "GCP Resource Naming Convention (리소스 이름을 보고 역할 파악하기)",
                "description": (
                    "DQA, DHS, SCOUTER의 모든 GCP 리소스(GCE VM, Cloud SQL, GCS, 보안그룹 등)는 동일한 명명 규칙을 따릅니다. 이름만 보아도 어느 과제의 어떤 환경/도메인 리소스인지 즉시 파악할 수 있습니다."
                ),
                "doc_id": "30baee4e-189b-4678-ab6f-e72bbea45f5d",
                "doc_title": "Resource Naming Convention (리소스 명명 규칙)",
                "items": [
                    {
                        "label": "표준 조합 공식",
                        "body": "`{과제(dqa/dhs/scouter)}-{환경(p:운영/s:검증/d:개발)}-{도메인(host/data/service/ingest)}-{리소스타입(ce:VM/sql:CloudSQL/cs:GCS/net:네트워크)}-{서비스역할}-{리전(an3a:서울a존)}-{순번(001)}`"
                    },
                    {
                        "label": "실제 리소스 해독 예시",
                        "body": "• `dqa-p-service-ce-web-an3a-001` → DQA 과제 · 운영(p) · Service 프로젝트 · GCE VM(ce) · 웹/프록시 서버 · 서울 a존 1호기\n• `dhs-d-data-ce-gateway-an3a-001` → DHS 과제 · 개발(d) · Data 프로젝트 · GCE VM(ce) · 데이터 게이트웨이 1호기\n• `scouter-p-service-sql-data-an3` → Scouter 과제 · 운영(p) · Service 프로젝트 · Cloud SQL(sql) · 메인 데이터 DB"
                    },
                ],
            },
        ],
        "setup_checklist": [
            "1️⃣ **삼성전자 AD 계정(`.id`) & Knox 포털 계정 발급**: 사번 기반 AD 계정 발급 신청",
            "2️⃣ **RBS & SBC(VDI) 신청**: SCOP RBS(`RBS-SCOP-1077`, 그룹장 합의) + MX28 RBS(`RBS-KOR-MX28`) 신청 후 SBC(`https://secvdi.sbc-cloud.com`) 접속 확인",
            "3️⃣ **GCP 계정 발급**: `@org.bigdata.samsung.com` 계정 생성 및 과제별 IAM 그룹 권한 부여 신청",
            "4️⃣ **IT4U 방화벽 신청**: `http://it4u.sec.samsung.net` 에서 VDI 고정 IP → 각 과제 Gateway/Bastion IP(SSH 2022 등) 방화벽 오픈 신청",
            "5️⃣ **운영 시스템 계정 신청**: IPA(`https://ipa.samsungsre.com`), SCOP(`https://scop.sec.samsung.net`), Niffler(`https://niffler.samsungsre.com`), Jira(`https://jira-mx.sec.samsung.net`), GitHub, eCode",
        ],
        "ticket_and_deploy_rules": [
            "📌 **운영계(PRD) 작업 원칙**: 반드시 **작업계획서**를 작성하고 **Jira 티켓 결재(승인번호 입력)** 득한 후 작업 진행",
            "📌 **개발계(DEV/STG) 작업 원칙**: 방화벽 및 권한 작업을 제외하면 별도 결재 불필요 (단, Jira 티켓 기록 필수)",
            "📌 **배포 2인 1조 원칙**: 모든 운영 배포 작업은 작업자·확인자 **2인 1조**로 크로스 체크하며 진행",
            "📌 **Jira Label 규칙**: 모든 티켓에 `cloit` (필수) + 작업 대상 서비스명 소문자(예: `bigquery`, `dataset`, `iam`, `nginx`) 태그 등록",
            "📌 **리소스 네이밍 규칙**: `{과제(dqa/dhs/scouter)}-{환경(p/s/d)}-{도메인(host/data/service/ingest)}-{리소스타입(ce/sql/cs/sec/net)}-{서비스명}-{리전(an3a)}-{순번(001)}`",
        ],
        "contacts": {
            "vdi_extension": "DQA: 최하민 프로 / Scouter · DHS: 이윤 프로 (만료 2주 전 연장 신청)",
            "portal_urls": "SCOP(scop.sec.samsung.net) | IPA(ipa.samsungsre.com) | IT4U(it4u.sec.samsung.net) | Niffler(niffler.samsungsre.com) | Jira(jira-mx.sec.samsung.net)",
        },
    },
    "DQA": {
        "project": "DQA",
        "name": "DQA (Device Quality Analytics)",
        "badge": "🟦 DQA 과제",
        "overview": (
            "MX 사업부에서 개발·판매하는 단말(Mobile / Wearable / NC)의 시장 품질 로그를 수집·가공·분석하여 "
            "H/W 및 S/W 품질 현황(AP REST, CP DROP, APP FCNR, POWER AAPP, BATTERY BATE, OVERHEAT HEAT 등)을 "
            "대시보드, Trend Report, Market Sensing, Siren 알람으로 제공하는 핵심 품질 분석 플랫폼입니다."
        ),
        "guide_chapters": [
            {
                "badge": "CHAPTER 1 · 서비스 개요 & 비즈니스 목적",
                "title": "DQA(Device Quality Analytics)란 무엇인가?",
                "description": (
                    "DQA는 글로벌 시장에서 사용 중인 삼성전자 갤럭시 스마트폰(Mobile), 워치/버즈(Wearable), 노트북(NC) 단말에서 올라오는 "
                    "방대한 진단·품질 로그를 수집하여 하드웨어 및 소프트웨어의 이상 징후를 실시간/배치로 분석하는 플랫폼입니다."
                ),
                "doc_id": "a9228716-0476-462a-815b-3c6f28ca5f8c",
                "doc_title": "1.5+DQA (Device Quality Analytics 서비스 개요)",
                "items": [
                    {
                        "label": "핵심 분석 도메인 (6대 시장 품질 지표)",
                        "body": "• **AP (REST)**: 단말 재부팅/프리징(Reset) 품질 분석\n• **CP (DROP)**: 통화 끊김(Call Drop) 및 모뎀 네트워크 품질 분석\n• **APP (FCNR)**: 앱 강제 종료(Force Close) 및 무응답(ANR) 분석\n• **POWER (AAPP) / BATTERY (BATE) / OVERHEAT (HEAT)**: 이상 소모 전류, 배터리 수명/팽창, 발열 이슈 분석"
                    },
                    {
                        "label": "주요 제공 서비스 화면",
                        "body": "단말 개발팀과 품질팀이 활용하는 **Quality Dashboard**, 모델/소프트웨어 버전별 품질 추이를 비교하는 **Trend Report**, 시장 초기 불량을 조기 감지하는 **Market Sensing**, 임계치 초과 시 즉각 경보를 발송하는 **Siren 알람** 기능을 제공합니다."
                    },
                ],
            },
            {
                "badge": "CHAPTER 2 · 인프라도메인 & 4대 GCP 프로젝트 아키텍처",
                "title": "왜 DQA는 4개의 GCP 프로젝트(Host · Ingest · Data · Service)로 분리되어 있나?",
                "description": (
                    "DQA는 네트워크 통제, 대규모 외부 단말 로그 유입, 페타바이트급 데이터 분석, 사내 웹 포털 서빙의 보안·리소스 경계를 분리하기 위해 환경(DEV/STG/PRD)마다 4개의 GCP 프로젝트를 Shared VPC 구조로 묶어 운영합니다."
                ),
                "doc_id": "c0a805cf-c5cf-4d84-bbed-817255866672",
                "doc_title": "DQA Architecture (TA 전체 인프라 아키텍처)",
                "items": [
                    {
                        "label": "① Host 프로젝트 (sec-dqa-host-dev/stg, bigdata-dqa-host)",
                        "body": "Shared VPC 네트워크의 중앙 허브입니다. 서브넷, 방화벽 정책(Firewall Rules), Cloud NAT, VPN/Interconnect 라우팅 및 공통 모니터링 구성을 중앙 관리하며 나머지 3개 서비스 프로젝트가 이 네트워크를 공유합니다."
                    },
                    {
                        "label": "② Ingest 프로젝트 (sec-dqa-ingestion-dev/stg, bigdata-dqa-ingest)",
                        "body": "단말 원천 로그(UDC, DDC, CDC, RDM, EMR, AGR 등)가 최초로 인입되는 수집 전용 영역입니다. 수집용 GCS 버킷, Pub/Sub, 수집 처리 파이프라인이 동작합니다."
                    },
                    {
                        "label": "③ Data 프로젝트 (sec-dqa-analytics-dev/stg, bigdata-dqa-data)",
                        "body": "데이터 엔지니어링(DE)의 핵심 영역입니다. Cloud Composer(Airflow)가 배치를 스케줄링하며, BigQuery(`dqa_service_logs` 등 원천·기본집계 `bas`·분석마트 `ana`·마스터 `mst` 데이터셋)와 GCS 데이터 레이크가 위치합니다."
                    },
                    {
                        "label": "④ Service 프로젝트 (sec-dqa-service-dev/stg, bigdata-dqa-service)",
                        "body": "사용자가 접속하는 DQA 웹 포털, API 서버(GKE), 웹/아웃바운드 Nginx 프록시(`dqa-p-service-ce-web-an3a-001`), Grafana/시각화 도구 및 서비스 메타 DB(Cloud SQL / AlloyDB)가 운영됩니다.\n※ **교차 프로젝트 접근 팁**: Service 프로젝트(예: PRD Grafana)에서 Data 프로젝트(예: DEV/PRD BigQuery 데이터셋)를 조회할 때는 실행 주체 서비스계정에 `roles/bigquery.jobUser` + 대상 데이터셋 `roles/bigquery.dataViewer` 권한을 부여하여 프로젝트 간 교차 쿼리가 가능합니다."
                    },
                ],
            },
            {
                "badge": "CHAPTER 3 · 데이터 파이프라인 (CL & Regular 배치 해설)",
                "title": "DQA 데이터 엔지니어링(DE) 파이프라인: CL 가공과 Regular 정규 배치",
                "description": (
                    "DQA의 데이터 파이프라인은 크게 원천 로그를 수집·파싱하여 적재하는 'CL(Common Log) 파이프라인'과, 적재된 데이터를 바탕으로 분석 마트 및 품질 지표를 생성하는 'Regular(정규) 배치'로 나뉩니다."
                ),
                "doc_id": "4e345153-8277-432b-a576-ab320fa8e9c3",
                "doc_title": "0. CL/Regular Overview (데이터 가공 및 정규 배치)",
                "items": [
                    {
                        "label": "CL (Common Log) 파이프라인",
                        "body": "UDC, DDC, CDC, RDM, EMR, AGR 등 6대 원천 채널에서 유입된 비정형/반정형 단말 로그를 파싱·정제하여 BigQuery 원천/이력(`hst`) 테이블로 적재합니다. 장애/지연 시 `#dqa-cl-alarm` 채널로 알람이 발송됩니다."
                    },
                    {
                        "label": "Regular (정규 잡) 배치 & Siren",
                        "body": "Cloud Composer(Airflow) DAG를 통해 일/주/월 단위로 기기별(`mob` 모바일, `wer` 웨어러블, `nc` 노트북) 기본 집계(`bas`) 및 분석 마트(`ana`) 테이블을 생성합니다. 집계 완료 후 품질 급증 이슈를 탐지하는 Siren 알람 잡이 연이어 실행됩니다."
                    },
                ],
            },
            {
                "badge": "CHAPTER 4 · 일일 운영(TA/DE) & 장애 대응 매뉴얼",
                "title": "출근 후 일일 점검 루틴 · 빈발 운영 작업 · 트러블슈팅 가이드",
                "description": (
                    "신규 투입 인력이 실무에서 매일 수행하는 인프라/배치 점검 절차와 가장 자주 요청받는 운영 작업 유형입니다."
                ),
                "doc_id": "c44d42f8-678d-496c-8bb7-9fa3ce894fd8",
                "doc_title": "DQA TA System Daily Monitoring (일일 점검 가이드)",
                "items": [
                    {
                        "label": "TA 일일 인프라 점검 (Daily Monitoring)",
                        "body": "매일 오전 GCP Monitoring 및 Grafana 대시보드를 통해 ① GKE 클러스터 Node/Pod 상태(CrashLoopBackOff/Pending 여부), ② Cloud Composer 환경 상태 및 웹서버 응답, ③ Cloud SQL/AlloyDB CPU·Memory·Disk 사용률, ④ Load Balancer 5xx 에러 추이를 점검합니다."
                    },
                    {
                        "label": "DE 배치 모니터링 및 이슈 처리",
                        "body": "`#dqa-cl-alarm`, `#dqa-정규잡-운영` 슬랙 알람을 확인하고, Airflow DAG Task 실패 시 로그 원인을 분석(업스트림 데이터 지연, BigQuery 슬롯 경합, 스키마 변경 등)한 뒤 Clear Task 또는 Backfill 재처리를 수행합니다."
                    },
                    {
                        "label": "대표적인 표준 작업계획서 작성 대상 작업",
                        "body": "1) **BigQuery 데이터셋/테이블 권한 부여**: 신규 분석가 또는 서비스 계정에 `jobUser` + `dataViewer` 부여\n2) **Nginx 프록시 설정 변경**: `dqa-p-service-ce-web-an3a-001` 서버의 외부 연동 도메인 허용 및 `proxy_read_timeout` 조정\n3) **Gateway/Bastion 계정 및 방화벽 오픈**: 환경별 Gateway(포트 2022) 접속 권한 부여"
                    },
                ],
            },
        ],
        "gcp_projects": [
            {"domain": "Host (공유 VPC·방화벽·관제)", "dev": "sec-dqa-host-dev", "stg": "sec-dqa-host-stg", "prd": "bigdata-dqa-host"},
            {"domain": "Service (웹·API·프록시·GKE)", "dev": "sec-dqa-service-dev", "stg": "sec-dqa-service-stg", "prd": "bigdata-dqa-service"},
            {"domain": "Ingest (단말 품질 로그 수집)", "dev": "sec-dqa-ingestion-dev", "stg": "sec-dqa-ingestion-stg", "prd": "bigdata-dqa-ingest"},
            {"domain": "Data (BigQuery·GCS·Composer)", "dev": "sec-dqa-analytics-dev", "stg": "sec-dqa-analytics-stg", "prd": "bigdata-dqa-data"},
        ],
        "gateways_and_infra": [
            "🔹 **DEV Gateway**: `34.64.185.158:2022` | BQ Gateway: `34.64.79.112:2022` | DB Gateway: `34.64.236.91:2022`",
            "🔹 **STG Gateway**: `34.64.93.92:2022` | BQ Gateway: `34.64.205.51:2022` | DB Gateway: `34.64.150.70:2022`",
            "🔹 **PRD Gateway**: `34.64.170.207:2022` | BQ Gateway: `34.64.229.152:2022` | DB Gateway: `34.64.250.207:2022`",
            "🔹 **주요 인프라**: GCE Web/Proxy(`dqa-p-service-ce-web-an3a-001`), Cloud Composer(Airflow), BigQuery(`dqa_service_logs` 등), GKE, AlloyDB/CloudSQL",
        ],
        "iam_groups": [
            "`dqa-adm@org.bigdata.samsung.com` (관리자)",
            "`dqa-ta-ops@org.bigdata.samsung.com` (TA 인프라 운영 그룹)",
            "`dqa-data-ops@org.bigdata.samsung.com` (DE 데이터 운영 그룹)",
            "`dqa-ingest-ops@org.bigdata.samsung.com` (수집 파이프라인 운영)",
            "`dqa-service-ops@org.bigdata.samsung.com` (서비스 운영)",
            "`dqa-data-engineer@org.bigdata.samsung.com` (데이터 엔지니어 그룹)",
        ],
        "slack_channels": [
            "💬 **내부 운영 채널**: `#cloit-in-dqa` (DQA 내부 소통), `#cloit-in-dataops` (DataOps 내부), `#cloit-in-emergency` (긴급 이슈), `#sec-bigdata-ops-dqa`",
            "💬 **고객/협업 및 알람 채널**: `#dqa_bespin_ops` (클라우드 운영 요청), `#dqa-정규잡-운영`, `#dqa-cl-alarm` (CL 배치 알람), `#dqa-gcp-alram` (GCP 인프라 알람), `#dqa-profile-alram`, `#dqa-mits`",
        ],
        "routine_and_ops": [
            "✅ **TA 일일 모니터링**: 매일 아침 GKE 노드/파드 상태, Cloud Composer 환경 헬스, Cloud SQL/AlloyDB CPU·디스크, LB 5xx 응답 확인",
            "✅ **DE 파이프라인 관제**: CL(UDC/DDC/CDC/RDM/EMR/AGR) 수집·가공 배치 및 Regular 정규 마트 DAG 정상 완료 여부 모니터링",
            "✅ **주요 빈발 작업**: BigQuery 데이터셋(`dqa_service_logs` 등) 권한 부여(`jobUser` + `dataViewer`), Nginx 프록시(`dqa-p-service-ce-web-an3a-001`) Egress 도메인 허용 및 Timeout 설정 변경, 방화벽 오픈, Composer DAG 배포",
        ],
    },
    "DHS": {
        "project": "DHS",
        "name": "DHS (Data Hub Service)",
        "badge": "🟩 DHS 과제",
        "overview": (
            "삼성전자 빅데이터 분석 데이터 허브 서비스(Data Hub Service)로, 데이터 카탈로그·메타데이터 관리·데이터 분석 및 공유 환경을 제공합니다. "
            "Outline 위키에서는 `1.7 DHS` 뿐만 아니라 `1.6 Scouter` 및 `91-05. SCOUTER` 폴더 내에 DHS 아키텍처·모니터링·인수인계 문서가 함께 관리됩니다."
        ),
        "guide_chapters": [
            {
                "badge": "CHAPTER 1 · 서비스 개요 & 아키텍처 해설",
                "title": "DHS(Data Hub Service)의 역할과 3대 GCP 프로젝트 구조",
                "description": (
                    "DHS는 사내 빅데이터 자산의 메타데이터를 통합 관리하고 데이터 검색·카탈로그·분석 환경을 제공하는 데이터 허브 플랫폼입니다. "
                    "네트워크(Host), 웹/메타DB 서빙(Service), 데이터 레이크/게이트웨이(Data) 3개 도메인 프로젝트로 구성됩니다."
                ),
                "doc_id": "29979e50-5e6e-4332-8c36-d262043dcb67",
                "doc_title": "DHS-Architecture (Data Hub Service 아키텍처)",
                "items": [
                    {
                        "label": "Host · Service · Data 3계층 구조",
                        "body": "• **Host (`bigdata-dhs-host-dev/prd`)**: Shared VPC, 서브넷, Cloud Armor 및 방화벽 정책 관리\n• **Service (`bigdata-dhs-service-dev/prd`)**: DHS 프론트엔드/백엔드 서비스, 배포 서버(`dhs-*-service-ce-deploy-*`), 메타데이터 저장용 Cloud SQL(`dhs-*-service-sql-meta-an3`)\n• **Data (`bigdata-dhs-data-dev/prd`)**: BigQuery 데이터셋, Composer 배치 및 용도별 게이트웨이 VM(`gateway`, `cli`, `db-gateway`, `bq-gateway`)"
                    },
                    {
                        "label": "주요 게이트웨이 및 배포 서버 역할",
                        "body": "DHS는 용도별로 접속 서버가 세분화되어 있습니다. 일반 접속용 `gateway`, CLI 작업용 `cli`, DB 관리용 `db-gateway`, BigQuery 연동용 `bq-gateway`가 분리되어 있으며, 애플리케이션 배포는 Service 프로젝트의 `deploy` 서버를 통해 수행합니다."
                    },
                ],
            },
            {
                "badge": "CHAPTER 2 · SLO/SLI 목표 및 Grafana 관제 매뉴얼",
                "title": "DHS 서비스 수준 목표(SLO)와 DIR-alert 알람 대응 기준",
                "description": (
                    "DHS는 Scouter와 함께 통합 Grafana(`DIR-alert`) 체계를 통해 24x365 모니터링되며, 명확한 SLI/SLO 가용성 지표를 기준으로 운영됩니다."
                ),
                "doc_id": "68cf5558-4d0b-44ce-bb6a-504c47178313",
                "doc_title": "SLO / SLI 정리 (DHS · Scouter 서비스 수준 목표)",
                "items": [
                    {
                        "label": "SLO / SLI 핵심 수치 (가용성 99.9% · 응답속도 1,000ms)",
                        "body": "• **가용성(Availability)**: **99.9%** 이상 유지 (월간 허용 다운타임 약 43분 12초 이내)\n• **응답 속도(Latency)**: DHS Front 기준 **p95 1,000ms 이하**\n• **예외 기준**: Cloud Armor 보안 정책에 의해 정상 차단된 트래픽(`denied_by_security_policy`, HTTP 4xx)은 서비스 장애 집계에서 제외합니다."
                    },
                    {
                        "label": "Grafana (DIR-alert) 주요 알람 및 조치",
                        "body": "Composer DAG/Task 실패, Load Balancer 4xx/5xx 급증, Cloud Armor 차단 급증, 컨테이너/VM Memory OOM, Instance CPU 80% 초과, GitHub Actions WIF 인증 오류 발생 시 즉시 `#sec-bigdata-ops-dhs` 및 알람 채널로 통보됩니다."
                    },
                ],
            },
            {
                "badge": "CHAPTER 3 · DB 업그레이드 · 보안 패치 · 인수인계 핵심",
                "title": "DHS 주요 인프라 운영 작업 및 인수인계 체크포인트",
                "description": (
                    "DHS 운영에서 자주 수행하는 Cloud SQL 관리, 보안 취약점 조치, Bastion 계정/방화벽 관리 절차입니다."
                ),
                "doc_id": "34ebe84e-c017-41a9-9298-647780d58cc5",
                "doc_title": "인수인계 (DHS 운영 인수인계서)",
                "items": [
                    {
                        "label": "Cloud SQL (MySQL 8.4) 메타 DB 운영",
                        "body": "`dhs-d-service-sql-meta-an3`(개발) 및 `dhs-p-service-sql-meta-an3`(운영) 인스턴스의 백업 스냅샷 확인, 파라미터 튜닝, 마이너/메이저 버전 업그레이드 시 사전 스냅샷 확보 및 다운타임 공지 절차를 준수합니다."
                    },
                    {
                        "label": "오픈소스 보안 취약점 조치 및 접근 통제",
                        "body": "정기 보안 점검에 따른 패키지(OpenJDK, Node.js, Brotli 등) 취약점 패치 작업과 신규 인력 투입 시 Bastion VM OS 계정 생성 및 IAM 그룹(`dhs-d-gr-data`, `scouter-gr-admin`) 권한 부여를 수행합니다."
                    },
                ],
            },
        ],
        "gcp_projects": [
            {"domain": "Host (네트워크·방화벽)", "dev": "bigdata-dhs-host-dev", "stg": "-", "prd": "bigdata-dhs-host-prd"},
            {"domain": "Service (웹·백엔드·CloudSQL)", "dev": "bigdata-dhs-service-dev", "stg": "-", "prd": "bigdata-dhs-service-prd"},
            {"domain": "Data (BigQuery·Composer·Gateway)", "dev": "bigdata-dhs-data-dev", "stg": "-", "prd": "bigdata-dhs-data-prd"},
        ],
        "gateways_and_infra": [
            "🔹 **주요 GCE VM (`bigdata-dhs-data-dev` 등)**: `dhs-d-data-ce-gateway-an3a-001` (`34.64.199.18`), `dhs-d-data-ce-cli-an3a-001`, `dhs-d-data-ce-db-gateway-an3a-001`, `dhs-d-data-ce-bq-gateway-an3a-001`",
            "🔹 **배포 서버**: `dhs-d-service-ce-deploy-an3a-001`",
            "🔹 **Cloud SQL (MySQL 8.4)**: `dhs-d-service-sql-meta-an3` (DEV), `dhs-p-service-sql-meta-an3` (PRD)",
        ],
        "iam_groups": [
            "`dhs-d-gr-data@org.bigdata.samsung.com` (DHS Data 그룹)",
            "`scouter-gr-admin@org.bigdata.samsung.com` (DHS · Scouter 통합 어드민 그룹)",
            "`dhs-operator-group` (운영자 그룹)",
        ],
        "slack_channels": [
            "💬 **주요 운영 채널**: `#sec-bigdata-ops-dhs` (DHS 클라우드/인프라 운영 채널), `Grafana DIR-alert` 연동 슬랙 알람 채널",
        ],
        "routine_and_ops": [
            "✅ **SLO / SLI 기준**: DHS front 가용성 **99.9%** (월 허용 다운타임 43분 12초), 응답속도 **p95 1,000ms 이하** (Cloud Armor 보안 차단 `denied_by_security_policy` 4xx는 장애 제외)",
            "✅ **Grafana(`DIR-alert`) 모니터링**: Composer DAG/Task fail, LB 4xx/5xx/Armor Block, Memory OOM, GitAction WIF, Instance CPU>80 관제",
            "✅ **주요 빈발 작업**: Bastion/Gateway OS 계정 및 SSH 권한 부여, Cloud SQL 패치/업그레이드, 보안 취약점(Brotli/OpenJDK/Node.js) 조치 및 WAF 정책 관리",
        ],
    },
    "SCOUTER": {
        "project": "SCOUTER",
        "name": "SCOUTER (DIR / Data Intelligence Route)",
        "badge": "🟪 SCOUTER 과제",
        "overview": (
            "삼성전자 데이터 인텔리전스 및 글로벌 라우팅/모니터링 서비스(대표 도메인: `https://dir.samsungdm.com`)를 제공하는 과제입니다. "
            "GCP `bigdata-scouter-*` 프로젝트 기반으로 운영되며, Grafana(`DIR-alert`) 및 Niffler(`scouter-ops-alert`)로 이중 관제됩니다."
        ),
        "guide_chapters": [
            {
                "badge": "CHAPTER 1 · 서비스 개요 & 아키텍처 해설",
                "title": "SCOUTER(DIR: Data Intelligence Route) 서비스 구조와 GCP 아키텍처",
                "description": (
                    "SCOUTER는 글로벌 데이터 인텔리전스 라우팅 및 수집/서빙 엔드포인트(`https://dir.samsungdm.com`)를 운영하는 핵심 플랫폼입니다. "
                    "높은 트래픽 처리 성능과 무중단 가용성이 요구되며 Host · Service · Data 3개 프로젝트로 구성됩니다."
                ),
                "doc_id": "009871bb-5d45-4d6a-8f8c-cd7dcd1733a9",
                "doc_title": "Scouter-Architecture (시스템 아키텍처)",
                "items": [
                    {
                        "label": "GCP 프로젝트 3계층 (Host / Service / Data)",
                        "body": "• **Host (`bigdata-scouter-host-dev/prd`)**: 글로벌 Load Balancer 연동, Shared VPC 네트워크 및 Cloud Armor WAF 보안 정책\n• **Service (`bigdata-scouter-service-dev/prd`)**: `dir.samsungdm.com` API/웹 서빙 컨테이너(GKE), Jenkins 배포 파이프라인, Cloud SQL(`scouter-*-service-sql-data-an3`)\n• **Data (`bigdata-scouter-data-dev/prd`)**: BigQuery 분석 데이터셋, Cloud Composer(Airflow) 배치 파이프라인"
                    },
                    {
                        "label": "Jenkins 기반 CI/CD 배포 체계",
                        "body": "Scouter와 DIR 서비스는 전용 Jenkins 서버(`seoul-scouter-jenkins.samsungdiroute.net`, `seoul-dir-jenkins-dev/prd.samsungdiroute.net`)를 통해 빌드·배포되며, 운영 배포 시 반드시 2인 1조 크로스 체크 및 헬스체크를 수행합니다."
                    },
                ],
            },
            {
                "badge": "CHAPTER 2 · 이중 관제(Grafana + Niffler) & SLO/SLI 기준",
                "title": "SCOUTER 이중 모니터링 체계와 엄격한 응답속도(p95 500ms) 관리",
                "description": (
                    "SCOUTER는 외부 단말/클라이언트 요청을 직접 처리하는 라우팅 특성이 있어 DHS보다 더 엄격한 응답 속도 목표(p95 500ms 이하)를 가지며, Grafana와 Niffler로 이중 관제합니다."
                ),
                "doc_id": "0e0eeeba-778c-4b55-91bd-caafaf656486",
                "doc_title": "Scouter Monitoring (Grafana & Niffler 관제)",
                "items": [
                    {
                        "label": "SLO / SLI 목표 기준",
                        "body": "• **가용성(Availability)**: **99.9%** (월 허용 다운타임 43분 12초)\n• **응답 속도(Latency)**: Scouter API **p95 500ms 이하** 유지\n• **예외 처리**: Cloud Armor 보안 정책(`denied_by_security_policy`)에 의한 4xx 차단은 정상 방어 동작이므로 장애 지표에서 제외"
                    },
                    {
                        "label": "Grafana(DIR-alert) + Niffler(scouter-ops-alert) 이중 관제",
                        "body": "• **Grafana (`DIR-alert`)**: Composer DAG/Task 실패, LB 4xx/5xx, Memory OOM, CPU>80% 감시\n• **Niffler (`scouter-ops-alert`)**: SSL 인증서 만료 사전 경보(40일/20일 전), GKE Container Pending, 디스크 사용률 92% 초과, Cloud Armor Block 감시"
                    },
                ],
            },
            {
                "badge": "CHAPTER 3 · 장애 시 점검 항목 (Health Check 런북)",
                "title": "SCOUTER 장애 알람 발생 시 Step-by-Step 점검 매뉴얼",
                "description": (
                    "`#sec-bigdata-ops-scouter` 또는 Niffler/Grafana 알람 발생 시 당황하지 않고 아래 순서대로 상태를 확인합니다."
                ),
                "doc_id": "ca33afc8-6b43-4e02-83b2-1617ad4eb0fd",
                "doc_title": "Scouter 장애시 점검 항목 (Health Check 런북)",
                "items": [
                    {
                        "label": "1단계: 서비스 엔드포인트 & LB 트래픽 확인",
                        "body": "`https://dir.samsungdm.com` 접속 상태 및 GCP Console(`bigdata-scouter-service-prd`)의 Load Balancing 대시보드에서 5xx 에러인지, Cloud Armor에 의한 403/4xx 차단인지 먼저 구분합니다."
                    },
                    {
                        "label": "2단계: GKE 워크로드 & Cloud SQL 부하 점검",
                        "body": "GKE 파드의 Restart/Pending 여부와 Memory OOM 발생 여부를 확인하고, `scouter-p-service-sql-data-an3` Cloud SQL 인스턴스의 CPU·Active Connection 급증 여부를 점검합니다."
                    },
                    {
                        "label": "3단계: 데이터 배치(`bigdata-scouter-data-prd`) 및 최근 배포 대조",
                        "body": "배치 알람인 경우 Cloud Composer DAG 로그를 확인하고, API 장애가 최근 Jenkins 배포 직후 발생했다면 즉시 이전 안정 버전으로 롤백을 검토합니다."
                    },
                ],
            },
        ],
        "gcp_projects": [
            {"domain": "Host (공유 VPC·네트워크)", "dev": "bigdata-scouter-host-dev", "stg": "-", "prd": "bigdata-scouter-host-prd"},
            {"domain": "Service (DIR 웹/API·GKE·SQL)", "dev": "bigdata-scouter-service-dev", "stg": "-", "prd": "bigdata-scouter-service-prd"},
            {"domain": "Data (BigQuery·Composer·수집)", "dev": "bigdata-scouter-data-dev", "stg": "-", "prd": "bigdata-scouter-data-prd"},
        ],
        "gateways_and_infra": [
            "🔹 **서비스 도메인**: `https://dir.samsungdm.com`",
            "🔹 **Jenkins CI/CD 서버**: `https://seoul-scouter-jenkins.samsungdiroute.net/` (계정 `scouter.sec`), `https://seoul-dir-jenkins-dev.samsungdiroute.net/`, `https://seoul-dir-jenkins-prd.samsungdiroute.net/` (계정 `dirapp`)",
            "🔹 **Cloud SQL (MySQL 8.4)**: `scouter-d-service-sql-data-an3` (DEV), `scouter-p-service-sql-data-an3` (PRD)",
        ],
        "iam_groups": [
            "`scouter-gr-admin@org.bigdata.samsung.com` (Scouter 전체 관리자 그룹)",
            "`scouter-p-gr-service@org.bigdata.samsung.com` / `scouter-d-gr-service@org.bigdata.samsung.com` (PRD/DEV 서비스 그룹)",
            "`scouter-p-gr-data@org.bigdata.samsung.com` / `scouter-d-gr-data@org.bigdata.samsung.com` (PRD/DEV 데이터 그룹)",
        ],
        "slack_channels": [
            "💬 **주요 운영 채널**: `#sec-bigdata-ops-scouter` (SCOUTER 운영/작업/알람 채널), Grafana `DIR-alert` & Niffler `scouter-ops-alert` 연동",
        ],
        "routine_and_ops": [
            "✅ **SLO / SLI 기준**: Scouter API 가용성 **99.9%** (월 허용 다운타임 43분 12초), 응답속도 **p95 500ms 이하** (Cloud Armor 차단 제외)",
            "✅ **이중 관제 체계**: ① **Grafana(`DIR-alert`)**: Composer DAG/Task fail, LB 4xx/5xx/Armor Block, Memory OOM, CPU>80 / ② **Niffler(`scouter-ops-alert`)**: Armor Block, Cert expiration(인증서 만료 20d/40d), Container Pending, Disk>92%",
            "✅ **장애 시 헬스체크**: GCP Console → `bigdata-scouter-service-prd` & `bigdata-scouter-data-prd` Monitoring 대시보드 점검 및 `https://dir.samsungdm.com` 접속 확인",
        ],
    },
}


class OutlineClient:
    def __init__(self, api_key: str = OUTLINE_API_KEY, base_url: str = OUTLINE_API_URL):
        self.api_key = api_key
        self.base_url = base_url
        self.headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
        self._onboarding_cache: Dict[str, Dict[str, Any]] = {}
        self._collection_tree_cache: Optional[Dict[str, Any]] = None

    @staticmethod
    def _build_full_url(doc: Dict[str, Any]) -> str:
        doc_url = doc.get("url") or f"/doc/{doc.get('urlId', doc.get('id', ''))}"
        return f"https://docs.opsman.kr{doc_url}" if doc_url.startswith("/") else doc_url

    @classmethod
    def _parse_work_plan_doc(cls, doc: Dict[str, Any], default_project: str) -> Dict[str, Any]:
        raw_title = (doc.get("title") or "").replace("\xa0", " ").strip()

        # 제목 앞단 날짜 추출 (예: 2026-10-08)
        date_match = re.search(r'(\d{4}-\d{1,2}-\d{1,2})', raw_title)
        if date_match:
            parts = date_match.group(1).split("-")
            date_str = f"{parts[0]}-{int(parts[1]):02d}-{int(parts[2]):02d}"
        else:
            date_str = (doc.get("createdAt") or "")[:10]

        # 티켓 번호 추출 (예: BDP-189874, 189874, bdp 189496)
        ticket_match = re.search(r'(?:BDP[-\s_]*)?(\d{6})', raw_title, re.IGNORECASE)
        ticket_id = f"BDP-{ticket_match.group(1)}" if ticket_match else "BDP-미기재"

        defaults = PROJECT_DEFAULTS.get(default_project, PROJECT_DEFAULTS["DQA"])

        return {
            "id": doc.get("id"),
            "project": default_project,
            "date": date_str,
            "ticket_id": ticket_id,
            "title": raw_title,
            "url": cls._build_full_url(doc),
            "env_cloud": "GCP",
            "default_project": defaults["default_project"],
            "default_group": defaults["default_group"],
            "default_role": defaults["default_role"],
            "content": (doc.get("text") or "")[:3500],
            "source": f"Outline Live API ({default_project} 26년 작업계획서)"
        }

    async def get_recent_work_plans(self, project_scope: str = "DQA", limit: int = 8) -> List[Dict[str, Any]]:
        """
        Outline 위키의 '작업계획서 > 과제별 26년' 폴더에서 최신 작업계획서 목록을 실시간 조회합니다.
        """
        proj = detect_project_scope(project_scope or "") or (project_scope or "DQA").upper()
        folder_ids = WORK_PLAN_FOLDER_IDS.get(proj, WORK_PLAN_FOLDER_IDS["DQA"])
        list_url = f"{self.base_url}/documents.list"

        collected: List[Dict[str, Any]] = []
        seen_ids = set()

        try:
            async with httpx.AsyncClient(verify=OUTLINE_VERIFY_SSL, timeout=6.0) as client:
                for folder_id in folder_ids:
                    resp = await client.post(
                        list_url,
                        headers=self.headers,
                        json={"parentDocumentId": folder_id, "limit": 25}
                    )
                    if resp.status_code != 200:
                        continue

                    docs = resp.json().get("data", [])
                    for doc in docs:
                        doc_id = doc.get("id")
                        if not doc_id or doc_id in seen_ids:
                            continue

                        title_upper = (doc.get("title") or "").upper()

                        # 과제별 필터링
                        if proj == "DQA":
                            # DQA 폴더 내 문서는 기본적으로 포함하되, 타 과제(DHS, SCOUTER)로만 명시된 문서는 제외
                            if ("DHS" in title_upper or "SCOUTER" in title_upper) and "DQA" not in title_upper:
                                continue
                        elif proj in ("SCOUTER", "DHS"):
                            if proj not in title_upper:
                                continue

                        seen_ids.add(doc_id)
                        collected.append(self._parse_work_plan_doc(doc, proj))

            if collected:
                collected.sort(key=lambda x: (x.get("date", ""), x.get("ticket_id", "")), reverse=True)
                return collected[:limit]
        except Exception as e:
            logger.warning("Outline 최근 작업계획서 목록 조회 실패: %s", e)

        return []

    async def _fetch_collection_tree(self) -> List[Dict[str, Any]]:
        """
        Outline '[삼성전자] BigData Analytics' 컬렉션 전체 문서 트리를 조회하여 캐싱합니다 (TTL 10분).
        작업계획서 폴더뿐만 아니라 0. 프로젝트 관리, Onboarding, 1. Service(DQA/Scouter/DHS),
        2. DevOps, 91. 인수인계 등 과제 전반의 문서를 빠짐없이 탐색하기 위해 사용합니다.
        """
        now = time.time()
        if self._collection_tree_cache and (now - self._collection_tree_cache.get("ts", 0) < 600):
            return self._collection_tree_cache.get("tree", [])

        try:
            async with httpx.AsyncClient(verify=OUTLINE_VERIFY_SSL, timeout=6.0) as client:
                resp = await client.post(
                    f"{self.base_url}/collections.documents",
                    headers=self.headers,
                    json={"id": BDA_COLLECTION_ID}
                )
                if resp.status_code == 200:
                    tree = resp.json().get("data", [])
                    self._collection_tree_cache = {"ts": now, "tree": tree}
                    return tree
        except Exception as e:
            logger.debug("Outline 컬렉션 트리 조회 실패: %s", e)

        return []

    @classmethod
    def _extract_subtree_docs_from_tree(
        cls,
        tree: List[Dict[str, Any]],
        target_root_ids: List[str],
        project_filter: Optional[str] = None,
    ) -> List[Dict[str, str]]:
        """컬렉션 트리에서 지정된 루트 폴더(1.5 DQA, 91-02 DQA, 1.6 Scouter, 1.7 DHS 등) 하위의 모든 문서를 추출합니다."""
        root_set = set(target_root_ids)
        collected: List[Dict[str, str]] = []
        seen_ids = set()

        def walk(nodes: List[Dict[str, Any]], inside_target: bool, breadcrumb: str) -> None:
            for node in nodes:
                nid = node.get("id", "")
                title = (node.get("title") or "").replace("\xa0", " ").strip()
                url = node.get("url") or f"/doc/{nid}"
                full_url = f"https://docs.opsman.kr{url}" if url.startswith("/") else url
                now_inside = inside_target or (nid in root_set)
                next_crumb = f"{breadcrumb} > {title}" if breadcrumb else title

                if now_inside and nid not in seen_ids:
                    # 작업계획서 연도별 하위 개별 티켓 수백 개는 제외하고 과제 아키텍처/운영/인수인계/가이드 문서 위주로 수집
                    is_ticket_workplan = bool(re.search(r'\bBDP[-\s_]?\d{5,6}\b', title, re.I))
                    if not is_ticket_workplan:
                        title_up = title.upper()
                        include = True
                        if project_filter == "DHS":
                            # 1.6 Scouter 공유 폴더 내에서는 DHS 관련 문서 또는 공통(SLO/그룹/CloudSQL/점검) 문서만 선별
                            if "SCOUTER" in title_up and "DHS" not in title_up and not any(
                                k in title_up for k in ["SLO", "SLI", "그룹", "유저", "CLOUD SQL", "UPGRADE"]
                            ):
                                include = False
                        elif project_filter == "SCOUTER":
                            if "DHS" in title_up and "SCOUTER" not in title_up and not any(
                                k in title_up for k in ["SLO", "SLI", "그룹", "유저", "CLOUD SQL", "UPGRADE"]
                            ):
                                include = False
                        if include:
                            seen_ids.add(nid)
                            collected.append({
                                "id": nid,
                                "title": title,
                                "path": next_crumb,
                                "url": full_url,
                            })

                children = node.get("children") or []
                if children:
                    walk(children, now_inside, next_crumb)

        walk(tree, False, "")
        return collected

    async def get_project_onboarding_context(
        self,
        project_scope: str = "ALL",
        topic: Optional[str] = None,
        fetch_live_content: bool = True,
    ) -> Dict[str, Any]:
        """
        신규 인력 온보딩을 위해 작업계획서뿐만 아니라 Outline 내 해당 과제 전반
        (0. 프로젝트 관리, Onboarding, 1. Service > DQA/Scouter/DHS, 2. DevOps, 91. 인수인계 등)에서
        핵심 문서와 본문, 트리 구조, 최근 작업계획서를 종합 조회하여 반환합니다.
        """
        scope_norm = (detect_project_scope(project_scope or "") or (project_scope or "ALL")).upper()
        if scope_norm not in ("DQA", "DHS", "SCOUTER", "COMMON", "ALL"):
            scope_norm = "ALL"

        cache_key = f"{scope_norm}:{'full' if fetch_live_content else 'meta'}"
        now = time.time()
        if cache_key in self._onboarding_cache and (now - self._onboarding_cache[cache_key].get("ts", 0) < 300):
            return self._onboarding_cache[cache_key]["data"]

        target_projects = ["DQA", "DHS", "SCOUTER"] if scope_norm == "ALL" else ([scope_norm] if scope_norm != "COMMON" else [])
        include_common = True

        # 1. 카탈로그 기반 핵심 문서 목록 구성 (COMMON + 대상 과제)
        core_docs: List[Dict[str, Any]] = []
        seen_doc_ids = set()

        if include_common:
            for d in PROJECT_CORE_OUTLINE_DOCS.get("COMMON", []):
                doc_copy = dict(d, project="COMMON")
                core_docs.append(doc_copy)
                seen_doc_ids.add(d["id"])

        for proj in target_projects:
            for d in PROJECT_CORE_OUTLINE_DOCS.get(proj, []):
                if d["id"] not in seen_doc_ids:
                    doc_copy = dict(d, project=proj)
                    core_docs.append(doc_copy)
                    seen_doc_ids.add(d["id"])

        # 2. Outline 컬렉션 전체 트리에서 해당 과제 폴더(Service, 인수인계, Onboarding 등) 하위 전체 문서 동적 탐색
        tree = await self._fetch_collection_tree()
        discovered_tree_docs: Dict[str, List[Dict[str, str]]] = {}
        if tree:
            if include_common:
                discovered_tree_docs["COMMON"] = self._extract_subtree_docs_from_tree(
                    tree, PROJECT_ROOT_FOLDER_IDS["COMMON"], None
                )[:18]
            for proj in target_projects:
                discovered_tree_docs[proj] = self._extract_subtree_docs_from_tree(
                    tree, PROJECT_ROOT_FOLDER_IDS.get(proj, []), proj
                )[:25]

        # 3. Outline Live API로 핵심 문서 본문(documents.info) 및 최근 작업계획서 병렬 조회
        live_contents: Dict[str, Dict[str, str]] = {}
        recent_workplans: Dict[str, List[Dict[str, Any]]] = {}

        if fetch_live_content:
            # 단일 과제 요청 시 해당 과제 문서 위주로 본문 조회, ALL 요청 시 각 과제 대표 문서 조회
            docs_to_fetch = [d for d in core_docs if d.get("project") in target_projects][:10]
            if scope_norm in ("COMMON", "ALL"):
                docs_to_fetch = PROJECT_CORE_OUTLINE_DOCS["COMMON"][:4] + docs_to_fetch[:8]

            async def _fetch_doc_info(client: httpx.AsyncClient, doc_meta: Dict[str, Any]) -> None:
                did = doc_meta["id"]
                try:
                    r = await client.post(
                        f"{self.base_url}/documents.info",
                        headers=self.headers,
                        json={"id": did}
                    )
                    if r.status_code == 200:
                        d_data = r.json().get("data", {})
                        live_contents[did] = {
                            "title": (d_data.get("title") or doc_meta["title"]).replace("\xa0", " ").strip(),
                            "url": self._build_full_url(d_data) if d_data.get("url") else doc_meta["url"],
                            "text": (d_data.get("text") or "")[:2500],
                            "updatedAt": (d_data.get("updatedAt") or "")[:10],
                        }
                except Exception:
                    pass

            try:
                async with httpx.AsyncClient(verify=OUTLINE_VERIFY_SSL, timeout=5.0) as client:
                    await asyncio.gather(*[_fetch_doc_info(client, dm) for dm in docs_to_fetch])
            except Exception as e:
                logger.debug("온보딩 핵심 문서 Live 본문 조회 일부 실패: %s", e)

        # 각 과제별 최근 작업계획서도 보조 참고자료로 최대 4건씩 함께 조회
        for proj in target_projects:
            try:
                plans = await self.get_recent_work_plans(proj, limit=4)
                recent_workplans[proj] = plans
            except Exception:
                recent_workplans[proj] = []

        # core_docs에 live_contents 병합
        enriched_docs: List[Dict[str, Any]] = []
        for d in core_docs:
            did = d["id"]
            live = live_contents.get(did, {})
            enriched_docs.append({
                "id": did,
                "project": d.get("project", scope_norm),
                "title": live.get("title") or d["title"],
                "category": d.get("category", "overview_arch"),
                "category_label": d.get("category_label", "과제 문서"),
                "url": live.get("url") or d["url"],
                "summary": d.get("summary", ""),
                "content": live.get("text") or d.get("summary", ""),
                "updated_at": live.get("updatedAt", ""),
                "source": f"Outline 과제 전체 문서 ({d.get('project', 'COMMON')} · {d.get('category_label', '')})",
            })

        profiles = {
            "COMMON": PROJECT_ONBOARDING_PROFILES["COMMON"],
            "DQA": PROJECT_ONBOARDING_PROFILES["DQA"],
            "DHS": PROJECT_ONBOARDING_PROFILES["DHS"],
            "SCOUTER": PROJECT_ONBOARDING_PROFILES["SCOUTER"],
        }

        result = {
            "success": True,
            "project_scope": scope_norm,
            "common_profile": PROJECT_ONBOARDING_PROFILES["COMMON"],
            "project_profile": profiles.get(scope_norm) if scope_norm in ("DQA", "DHS", "SCOUTER", "COMMON") else None,
            "all_profiles": profiles,
            "core_documents": enriched_docs,
            "discovered_tree_docs": discovered_tree_docs,
            "recent_workplans": recent_workplans,
        }
        self._onboarding_cache[cache_key] = {"ts": now, "data": result}
        return result

    def _build_supplementary_guide_markdown(self, doc_id: str) -> str:
        """
        아키텍처 구성도 등 Outline 원문이 다이어그램 이미지 위주로만 구성된 문서의 경우,
        다이어그램 하단에 해당 챕터의 핵심 아키텍처/운영 상세 해설을 함께 덧붙여 가독성을 높입니다.
        """
        lines: List[str] = []
        for proj_k, docs_list in PROJECT_CORE_OUTLINE_DOCS.items():
            for dm in docs_list:
                if dm["id"] == doc_id and dm.get("summary"):
                    lines.append(f"### 📌 문서 핵심 요약 ({dm.get('category_label', '핵심 문서')})")
                    lines.append(f"- {dm['summary']}")
                    break

        for proj_k, prof in PROJECT_ONBOARDING_PROFILES.items():
            for ch in prof.get("guide_chapters", []):
                if ch.get("doc_id") == doc_id:
                    lines.append("")
                    lines.append(f"### 📘 {ch.get('title', '')}")
                    if ch.get("description"):
                        lines.append(ch["description"])
                    for item in ch.get("items", []):
                        lines.append(f"- **{item.get('label', '')}**: {item.get('body', '')}")
        return "\n".join(lines).strip()

    @staticmethod
    def _clean_outline_markdown(raw_text: str) -> str:
        """
        Outline 위키(Confluence 이관 문서 포함) 원문에 포함된 리터럴 '\\n', '<br>', '==강조==',
        '<https://...>' 및 줄바꿈 없이 이어붙은 마크다운 링크(')[') 노이즈를 깔끔하게 정제합니다.
        """
        if not raw_text:
            return ""
        text = raw_text.replace("\r\n", "\n").replace("\xa0", " ")
        # 1. 첨부 이미지 상대 경로를 백엔드 프록시 경로로 변환
        text = re.sub(
            r"!\[([^\]]*)\]\((?:https?://docs\.opsman\.kr)?/api/attachments\.redirect\?id=([a-fA-F0-9-]+)\)",
            lambda m: f"![{m.group(1) or 'Outline 아키텍처/본문 이미지'}](/api/onboarding/attachment/{m.group(2)})",
            text,
        )
        # 2. <https://...> 형태의 꺾쇠 URL에서 꺾쇠 제거
        text = re.sub(r"<(https?://[^>\s]+)>", r"\1", text)
        # 3. ==강조== 문법 기호 제거 및 불필요한 마크다운 문장부호 이스케이프(172\.22 등 \., \~ 등) 해제
        text = re.sub(r"==([^=\n]+)==", r"\1", text)
        text = re.sub(r"\\([.~_+\-#!:/])", r"\1", text)

        cleaned_lines: List[str] = []
        for line in text.split("\n"):
            stripped = line.strip()
            # 단독으로 줄에 들어있는 \n, \, <br> 제거
            if re.match(r"^(?:\\n|\\|<br\s*/?>|\s)+$", stripped, flags=re.IGNORECASE):
                cleaned_lines.append("")
                continue
            # 마크다운 표(| ... |) 행인 경우 행이 깨지지 않도록 셀 내부의 \n만 <br>로 통일하고 빈 셀 <br>은 공백으로 정리
            if stripped.startswith("|") and stripped.endswith("|"):
                row_line = line.replace("\\n", "<br>")
                row_line = re.sub(r"\|\s*(?:<br\s*/?>\s*)+\|", "|  |", row_line, flags=re.IGNORECASE)
                cleaned_lines.append(row_line)
            else:
                # DQA DE 등 Confluence 인덱스 문서처럼 한 줄에 [링크1](url1)[링크2](url2) 형태로 줄바꿈 없이 이어붙은 경우 개별 불릿 줄로 분리
                work_line = line
                if re.search(r"\((?:https?://[^\s)]+|/[^\s)]+)\)\s*\[", work_line):
                    work_line = re.sub(
                        r"(\((?:https?://[^\s)]+|/[^\s)]+)\))\s*(?=\[)",
                        r"\1\n- ",
                        work_line,
                    )
                    if work_line.lstrip().startswith("["):
                        work_line = "- " + work_line.lstrip()

                # 일반 텍스트 줄 내부에 포함된 리터럴 \n 및 <br>은 실제 줄바꿈으로 분리
                expanded = re.sub(r"(?:\\n|<br\s*/?>)+", "\n", work_line, flags=re.IGNORECASE)
                for sub in expanded.split("\n"):
                    sub_s = sub.strip()
                    if sub_s in ("\\n", "\\"):
                        cleaned_lines.append("")
                    else:
                        cleaned_lines.append(sub)
        return "\n".join(cleaned_lines)

    async def get_document_detail(self, doc_id: str) -> Dict[str, Any]:
        """특정 Outline 문서 ID의 전체 본문 및 메타데이터를 실시간 조회합니다."""
        try:
            async with httpx.AsyncClient(verify=OUTLINE_VERIFY_SSL, timeout=6.0) as client:
                resp = await client.post(
                    f"{self.base_url}/documents.info",
                    headers=self.headers,
                    json={"id": doc_id}
                )
                if resp.status_code == 200:
                    data = resp.json().get("data", {})
                    raw_text = data.get("text") or ""
                    rewritten_text = self._clean_outline_markdown(raw_text)
                    # 이미지 위주 문서(본문 길이 450자 미만)인 경우 하단에 아키텍처 상세 해설 보강
                    if len(raw_text.strip()) < 450:
                        supp = self._build_supplementary_guide_markdown(doc_id)
                        if supp:
                            rewritten_text = f"{rewritten_text.strip()}\n\n---\n\n{supp}"
                    return {
                        "success": True,
                        "id": data.get("id", doc_id),
                        "title": (data.get("title") or "").replace("\xa0", " ").strip(),
                        "url": self._build_full_url(data),
                        "text": rewritten_text,
                        "updated_at": (data.get("updatedAt") or "")[:10],
                    }
        except Exception as e:
            logger.warning("Outline 문서 상세 조회 실패 (%s): %s", doc_id, e)

        # Fallback: 카탈로그 내 요약 및 챕터 해설 반환
        supp = self._build_supplementary_guide_markdown(doc_id)
        for proj_k, docs_list in PROJECT_CORE_OUTLINE_DOCS.items():
            for dm in docs_list:
                if dm["id"] == doc_id:
                    return {
                        "success": True,
                        "id": doc_id,
                        "title": dm["title"],
                        "url": dm["url"],
                        "text": supp or f"### {dm['title']}\n\n{dm.get('summary', '')}",
                        "updated_at": "",
                    }
        return {"success": False, "id": doc_id, "title": "문서를 불러올 수 없습니다.", "text": ""}

    async def fetch_attachment(self, attachment_id: str) -> Tuple[Optional[bytes], str]:
        """Outline 첨부 이미지(아키텍처 다이어그램 등)를 서버 API Key로 조회하여 바이트와 MIME 타입을 반환합니다."""
        clean_id = re.sub(r"[^a-fA-F0-9-]", "", attachment_id or "")
        if not clean_id:
            return None, "application/octet-stream"
        url = f"{self.base_url}/attachments.redirect?id={clean_id}"
        try:
            async with httpx.AsyncClient(verify=OUTLINE_VERIFY_SSL, follow_redirects=True, timeout=12.0) as client:
                resp = await client.get(
                    url,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
                if resp.status_code == 200 and resp.content:
                    ctype = resp.headers.get("content-type", "image/png")
                    return resp.content, ctype
        except Exception as e:
            logger.warning("Outline 첨부파일 조회 실패 (%s): %s", clean_id, e)
        return None, "application/octet-stream"

    async def search_documents(
        self,
        query: str,
        project_scope: Optional[str] = None,
        strict_project_filter: bool = True,
        semantic_queries: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Outline API로 문서를 검색합니다.
        긴 VM/리소스 식별자(예: dqa-p-service-ce-web-an3a-001)와 핵심 기술 키워드(proxy/프록시, nginx, timeout 등)를
        분리·조합하여 검색함으로써, 리소스 인벤토리 문서만 검색되고 실제 작업계획서(예: 프록시 egress 설정 등)가
        누락되는 문제를 방지합니다.
        """
        mentioned_projects = detect_all_project_scopes(query)
        primary_proj = detect_project_scope(project_scope or "")
        target_projects: List[str] = []
        if primary_proj:
            target_projects.append(primary_proj)
        for p in mentioned_projects:
            if p not in target_projects:
                target_projects.append(p)
        target_project = target_projects[0] if target_projects else None
        keywords = extract_search_keywords(query)
        q_lower = query.lower()

        # 긴 인스턴스/프로젝트 식별자(예: dqa-p-service-ce-web-an3a-001, bigdata-dqa-service)와
        # 고신호 기술 키워드(예: dqa_service_logs, bigquery, Grafana, jobUser, dataViewer) 및 일반 운영 어휘 분리
        low_signal_words = {
            "접근", "권한", "설정", "변경", "연동", "조회", "읽기", "쓰기", "생성", "삭제", "부여",
            "계정", "그룹", "서비스", "데이터", "서버", "환경", "로그", "교차", "쿼리",
            "dev", "stg", "prd", "prod", "gcp", "aws", "roles", "role",
        }
        resource_ids: List[str] = []
        high_signal_kws: List[str] = []
        core_tech_kws: List[str] = []
        for kw in keywords:
            kw_l = kw.lower()
            if (
                re.match(r'^(?:dqa|sa|scouter|dhs)-[psd]-[a-z0-9-]+$', kw_l)
                or re.match(r'^(?:bigdata|sec)-[a-z0-9-]+$', kw_l)
                or (kw_l.count("-") >= 2 and len(kw_l) >= 14)
            ):
                if kw not in resource_ids:
                    resource_ids.append(kw)
            else:
                if kw not in core_tech_kws:
                    core_tech_kws.append(kw)
                if kw_l not in low_signal_words and kw not in high_signal_kws:
                    high_signal_kws.append(kw)

        # 한/영 기술 동의어 확장 (Outline 내 작업계획서는 제목이 '방화벽 생성 요청'이어도 본문에 proxy.conf/nginx 설정이 들어있는 경우가 있음)
        synonym_queries: List[str] = []
        expanded_scoring_kws: List[str] = list(keywords)
        is_proxy_query = any(k in q_lower for k in ["proxy", "프록시", "nginx", "timeout", "타임아웃", "ce-web"])
        if is_proxy_query:
            for syn in ["프록시", "proxy", "nginx", "timeout", "타임아웃", "ce-web", "proxy.conf", "proxy_connect_read_timeout"]:
                if syn not in expanded_scoring_kws:
                    expanded_scoring_kws.append(syn)
            if "egress" in q_lower and "egress" not in expanded_scoring_kws:
                expanded_scoring_kws.append("egress")
            synonym_queries.extend(["proxy.conf", "proxy_connect_read_timeout", "nginx proxy"])
            if target_project:
                synonym_queries.extend([f"{target_project} 프록시", f"{target_project} proxy", "프록시 egress"])
            else:
                synonym_queries.extend(["DQA 프록시", "프록시 egress", "proxy"])

        is_bq_query = any(k in q_lower for k in ["bigquery", "bq", "데이터셋", "dataset", "jobuser", "dataviewer"])
        if is_bq_query:
            for syn in ["bigquery", "dataset", "데이터셋"]:
                if syn not in [x.lower() for x in expanded_scoring_kws]:
                    expanded_scoring_kws.append(syn)
                if syn not in [x.lower() for x in high_signal_kws]:
                    high_signal_kws.append(syn)
            if target_project:
                synonym_queries.extend([f"{target_project} BigQuery 권한", f"{target_project} dataset 접근 권한"])
            else:
                synonym_queries.extend(["BigQuery 권한", "dataset 접근 권한"])

        if "grafana" in q_lower or "그라파나" in q_lower:
            for syn in ["Grafana", "Datasource"]:
                if syn.lower() not in [x.lower() for x in expanded_scoring_kws]:
                    expanded_scoring_kws.append(syn)
                if syn.lower() not in [x.lower() for x in high_signal_kws]:
                    high_signal_kws.append(syn)
            synonym_queries.extend(["Grafana", "Grafana Datasource"])

        if any(k in q_lower for k in ["방화벽", "firewall", "포트", "port", "ingress"]):
            for syn in ["방화벽", "firewall"]:
                if syn not in expanded_scoring_kws:
                    expanded_scoring_kws.append(syn)
            if target_project:
                synonym_queries.append(f"{target_project} 방화벽")

        if any(k in q_lower for k in ["인증서", "ssl", "tls", "cert"]):
            for syn in ["인증서", "SSL"]:
                if syn not in expanded_scoring_kws:
                    expanded_scoring_kws.append(syn)
            if target_project:
                synonym_queries.append(f"{target_project} 인증서")

        # 온보딩 / 아키텍처 / 인수인계 / 모니터링 / 네이밍 / 운영가이드 등 과제 전반 문서 탐색 감지
        is_project_guide_query = any(
            g in q_lower
            for g in [
                "온보딩", "onboarding", "인수인계", "아키텍처", "architecture", "구조", "개요", "overview",
                "모니터링", "monitoring", "일일 점검", "장애시 점검", "점검 항목", "네이밍", "naming",
                "용어", "glossary", "슬랙 채널", "slack channel", "iam group", "유저 리스트",
                "그룹 및 유저", "slo", "sli", "업무사이트", "환경 세팅", "check list", "신규 인력", "업무 파악",
            ]
        )
        if is_project_guide_query:
            proj_tag = target_project or "DQA"
            if any(k in q_lower for k in ["아키텍처", "architecture", "구조", "개요"]):
                synonym_queries.extend([f"{proj_tag} Architecture", f"{proj_tag} GCP 프로젝트", "CL/Regular Overview"])
                expanded_scoring_kws.extend(["architecture", "아키텍처", "overview", "프로젝트"])
            if any(k in q_lower for k in ["모니터링", "monitoring", "알람", "점검", "장애", "slo", "sli"]):
                synonym_queries.extend([f"{proj_tag} Monitoring", f"{proj_tag} 장애시 점검 항목", "SLO / SLI 정리"])
                expanded_scoring_kws.extend(["monitoring", "점검 항목", "slo", "sli", "alert"])
            if any(k in q_lower for k in ["인수인계", "온보딩", "업무 파악", "가이드"]):
                synonym_queries.extend([f"인수인계 ({proj_tag})", f"{proj_tag} Architecture", f"{proj_tag} Monitoring"])
                expanded_scoring_kws.extend(["인수인계", "onboarding", "architecture", "monitoring"])
            if any(k in q_lower for k in ["네이밍", "naming", "명명"]):
                synonym_queries.extend(["Resource Naming Convention", "Naming Rule"])
                expanded_scoring_kws.extend(["naming", "convention", "rule"])
            if any(k in q_lower for k in ["그룹", "유저", "iam", "채널", "slack", "슬랙"]):
                synonym_queries.extend(["IAM Group list", "DHS, SCOUTER 그룹 및 유저 리스트", "DQA DE Slack Channel"])
                expanded_scoring_kws.extend(["group", "그룹", "slack", "channel"])

        sem_combined = f"{q_lower} {' '.join(str(x).lower() for x in (semantic_queries or []))}"
        is_vuln_query = any(
            v in sem_combined
            for v in ["취약점", "보안취약점", "cve", "보안패치", "보안 패치", "보안점검", "보안 점검", "정보보호", "모의해킹", "보안", "커널", "패키지 업데이트", "brotli", "openjdk", "nodejs", "node.js", "node2shell", "waf"]
        )
        if is_vuln_query:
            for syn in ["취약점", "보안", "CVE", "패치", "보안점검", "조치"]:
                if syn.lower() not in [x.lower() for x in expanded_scoring_kws]:
                    expanded_scoring_kws.append(syn)
            synonym_queries.extend(["CVE", "보안 점검", "보안 패치"])
            for tp in target_projects[:2]:
                synonym_queries.append(f"{tp} 보안")
            if "brotli" in q_lower or "node2shell" in q_lower or "cve-2026-111497" in q_lower:
                for syn in ["brotli", "CVE-2026-111497", "Node2Shell", "WAF"]:
                    if syn.lower() not in [x.lower() for x in expanded_scoring_kws]:
                        expanded_scoring_kws.append(syn)
                synonym_queries.extend(["Brotli 취약점", "CVE-2026-111497", "WAF ATTACK ALERT"])
            elif "nodejs" in q_lower or "node.js" in q_lower:
                synonym_queries.extend(["Nodejs 보안 취약점", "라이브러리 취약점 조치"])
            elif "openjdk" in q_lower or "jdk" in q_lower:
                synonym_queries.extend(["Openjdk 보안 취약점", "OpenJDK 취약점"])

        if any(jk in sem_combined for jk in ["java", "자바", "jdk", "jre", "openjdk"]):
            for syn in ["Java", "OpenJDK", "JDK", "CVE-2026-114938"]:
                if syn.lower() not in [x.lower() for x in expanded_scoring_kws]:
                    expanded_scoring_kws.append(syn)
            synonym_queries.extend(["Java 원격코드", "Java 보안 취약점", "OpenJDK 취약점"])

        for sq_extra in (semantic_queries or [])[:4]:
            sq_s = str(sq_extra).strip()
            if len(sq_s) >= 2:
                synonym_queries.append(sq_s)
                if sq_s.lower() not in [x.lower() for x in expanded_scoring_kws]:
                    expanded_scoring_kws.append(sq_s)

        candidate_queries: List[str] = []

        def add_cand(q_str: str) -> None:
            q_clean = q_str.strip()
            if q_clean and q_clean not in candidate_queries:
                candidate_queries.append(q_clean)

        # 1순위: 프록시/Nginx 설정 파일·파라미터 또는 언더스코어(_) 포함 구체적 리소스/데이터셋명 직접 검색
        if is_proxy_query:
            add_cand("proxy.conf")
            add_cand("proxy_connect_read_timeout")

        for hk in high_signal_kws:
            if "_" in hk or "." in hk:
                add_cand(hk)

        # 2순위: 고신호 기술 키워드 개별 및 조합 검색 ('접근', 'dev' 같은 일반어 때문에 검색 후보가 오염되는 현상 방지)
        priority_kws = high_signal_kws if high_signal_kws else core_tech_kws
        for hk in priority_kws[:6]:
            if len(hk) >= 2 and not re.match(r'^\d+[초분시간일]?$', hk):
                # 영문 기술/라이브러리명이나 취약점 키워드는 과제 접두사(예: 'DQA brotli')보다 단독 키워드('brotli')를 먼저 검색하여 전사 공통 문서 누락 방지
                if is_vuln_query or not strict_project_filter or re.match(r'^[a-zA-Z0-9._-]+$', hk):
                    if target_projects and hk.lower() not in ("grafana", "datasource", "brotli", "nodejs", "openjdk"):
                        for tp in target_projects[:2]:
                            add_cand(f"{tp} {hk}")
                    add_cand(hk)
                else:
                    if target_projects and hk.lower() not in ("grafana", "datasource"):
                        for tp in target_projects[:2]:
                            add_cand(f"{tp} {hk}")
                    add_cand(hk)

        # 3순위: 한/영 기술 동의어 쿼리 (예: "Brotli 취약점", "DQA BigQuery 권한", "Grafana", "DQA 프록시")
        for sq in synonym_queries:
            add_cand(sq)

        # 4순위: 리소스/VM 식별자 및 역할 토큰 (예: "dqa-p-service-ce-web-an3a-001", "sec-dqa-analytics-dev")
        for rid in resource_ids[:2]:
            add_cand(rid)
            role_match = re.search(r'-(ce-[a-z0-9]+|alloy[a-z0-9-]*|gke-[a-z0-9]+|cps-[a-z0-9]+)-', rid.lower())
            if role_match:
                role_tok = role_match.group(1)
                if target_project:
                    add_cand(f"{target_project} {role_tok}")
                add_cand(role_tok)

        # 5순위: 핵심 기술 키워드 조합
        if priority_kws:
            tech_str = " ".join(priority_kws[:3])
            if target_project and not is_vuln_query:
                add_cand(f"{target_project} {tech_str}")
            add_cand(tech_str)

        # 외부 도메인 연결/통신/타임아웃/401/403 관련 질문인 경우 프록시/egress 런북 후보 보장
        if any(k in q_lower for k in ["연결", "접속", "통신", "안되", "안돼", "막혀", "401", "timeout", "타임아웃", "외부", "egress", "프록시", "proxy"]) or re.search(r'[a-z0-9-]+\.(com|net|kr|org|io)', q_lower):
            add_cand("프록시 egress")

        search_url = f"{self.base_url}/documents.search"
        defaults = PROJECT_DEFAULTS.get(target_project or "DQA", PROJECT_DEFAULTS["DQA"])
        high_signal_lower_set = {k.lower() for k in (high_signal_kws + resource_ids)}

        # 1. Outline Live API 시도
        try:
            results: List[Dict[str, Any]] = []
            seen_ids = set()

            async with httpx.AsyncClient(verify=OUTLINE_VERIFY_SSL, timeout=6.0) as client:
                sem_limit = asyncio.Semaphore(6)

                async def _fetch_cand(cand_q: str) -> List[Dict[str, Any]]:
                    async with sem_limit:
                        try:
                            resp = await client.post(
                                search_url,
                                headers=self.headers,
                                json={"query": cand_q, "limit": 8},
                            )
                            if resp.status_code == 200:
                                return resp.json().get("data", [])
                        except Exception:
                            pass
                        return []

                cand_batches = await asyncio.gather(*[_fetch_cand(cq) for cq in candidate_queries[:18]])
                for data in cand_batches:
                    for item in data:
                        doc = item.get("document", item)
                        doc_id = doc.get("id")
                        if not doc_id or doc_id in seen_ids:
                            continue

                        title = (doc.get("title") or "").replace("\xa0", " ").strip()
                        content = doc.get("text") or ""
                        doc_scopes = detect_all_project_scopes(title) or detect_all_project_scopes(content[:800])
                        doc_proj = doc_scopes[0] if doc_scopes else (target_project or "공통")
                        doc_defaults = PROJECT_DEFAULTS.get(
                            target_project or (doc_proj if doc_proj in PROJECT_DEFAULTS else "DQA"),
                            defaults
                        )

                        if target_projects and strict_project_filter:
                            if not any(tp.lower() in title.lower() or tp.lower() in content.lower() for tp in target_projects):
                                continue
                            effective_proj = next((s for s in doc_scopes if s in target_projects), target_projects[0])
                        else:
                            # strict_project_filter=False 여도 문서 자체의 실제 과제 태그(doc_proj)를 유지하여
                            # 타 과제(예: DQA, SA/BDA) 문서가 질문 과제로 둔갑하지 않도록 보장
                            effective_proj = next((s for s in doc_scopes if s in target_projects), doc_proj)

                        # 문서 연관도 정밀 스코어링 (고신호 기술 식별자 vs 일반 운영 어휘 차등 가중치)
                        title_lower = title.lower()
                        content_lower = content.lower()
                        rel_score = 0.0
                        matched_high_signal = 0

                        if target_projects:
                            tp_lows = [tp.lower() for tp in target_projects]
                            if any(s in target_projects for s in doc_scopes) or any(tp_l in title_lower for tp_l in tp_lows):
                                rel_score += 12.0
                            elif any(tp_l in content_lower for tp_l in tp_lows):
                                rel_score += 5.0
                            elif doc_proj in ("DQA", "DHS", "SCOUTER", "BDA") and doc_proj not in target_projects:
                                rel_score -= 10.0

                        for kw in expanded_scoring_kws:
                            kw_l = kw.lower()
                            is_high = kw_l in high_signal_lower_set
                            if kw_l in title_lower:
                                if is_high:
                                    rel_score += 11.0 if "_" in kw_l else (7.5 if "-" in kw_l else 5.5)
                                    matched_high_signal += 1
                                else:
                                    rel_score += 1.2
                            elif kw_l in content_lower:
                                if is_high:
                                    rel_score += 10.0 if "_" in kw_l else (5.0 if "-" in kw_l else 2.5)
                                    matched_high_signal += 1
                                else:
                                    rel_score += 0.4

                        # 아키텍처/인수인계/모니터링/온보딩/네이밍 등 과제 전반 가이드 문서 가점 (작업계획서 위주 편향 방지)
                        is_non_workplan_guide = (
                            not re.search(r'BDP[-\s_]?\d{5,6}', title, re.IGNORECASE)
                            and "작업계획서" not in title
                            and any(
                                gm in title_lower
                                for gm in [
                                    "architecture", "아키텍처", "인수인계", "monitoring", "모니터링",
                                    "overview", "glossary", "naming", "점검 항목", "slo", "sli",
                                    "그룹", "group", "slack", "접속", "check list", "이슈 case",
                                    "gcp 프로젝트", "1.5+dqa", "composer", "jenkins",
                                ]
                            )
                        )
                        if is_project_guide_query and is_non_workplan_guide:
                            rel_score += 8.5

                        # 실제 사내 표준 작업계획서 표 양식(| 요청 개요 |, | 작업 계획 |, | 작업 절차 |)을 포함한 문서 가점
                        # 단, 질문의 핵심 기술 키워드(high_signal_kws)가 하나도 매칭되지 않은 무관한 작업계획서나
                        # 온보딩/아키텍처/인수인계 전반 질문일 때는 개별 작업계획서가 상위를 독점하지 않도록 조정
                        has_workplan_table = any(
                            tbl_k in content for tbl_k in ["| 요청 개요 |", "| 작업 계획 |", "| 작업 절차 |", "| 사전 작업 |"]
                        )
                        if has_workplan_table and not is_project_guide_query:
                            if matched_high_signal > 0 or not high_signal_lower_set:
                                rel_score += 4.0
                            else:
                                rel_score += 0.5
                            # 작업계획서 본문에 사용자가 언급한 구체적 VM/리소스 ID가 등장하면 강력 가점
                            for rid in resource_ids:
                                if rid.lower() in content_lower:
                                    rel_score += 5.5
                            # 프록시/타임아웃 요청일 때 실제 proxy.conf / proxy_connect_read_timeout 절차가 있는 작업계획서 최우선 우대
                            if is_proxy_query and ("proxy.conf" in content_lower or "proxy_connect_read_timeout" in content_lower):
                                rel_score += 6.5
                                if ("timeout" in q_lower or "타임아웃" in q_lower) and ("목적 | nginx proxy 설정" in content_lower or "timeout" in content_lower):
                                    rel_score += 3.0

                        if not is_project_guide_query and (matched_high_signal > 0 or not high_signal_lower_set) and (
                            re.search(r'BDP[-\s_]?\d{5,6}', title, re.IGNORECASE) or "작업계획서" in title
                        ):
                            rel_score += 2.0
                        if any(op_w in title_lower for op_w in ["설정", "변경", "권한", "요청", "배포", "egress", "프록시", "proxy", "방화벽", "가이드", "런북"]):
                            rel_score += 1.0

                        # 다른 데이터베이스/솔루션 전용 문서가 일반 단어('접근', '권한', 'dev') 때문에 오매칭되는 현상 방지
                        if is_bq_query and not any(x in q_lower for x in ["alloy", "cloudsql", "postgres", "sftp"]):
                            if any(other_db in title_lower for other_db in ["alloydb", "alloy", "cloudsql", "sftp", "bastion"]) and "bigquery" not in title_lower:
                                rel_score -= 6.0
                            if "bigquery" in title_lower and any(p in title_lower for p in ["권한", "접근", "dataset", "데이터셋"]):
                                rel_score += 5.0

                        if not any(c in q_lower for c in ["정리", "삭제", "해지", "미사용"]) and "리소스 정리" in title_lower:
                            rel_score -= 5.0

                        # 최신 작업계획서 가점 (2026-11 > 2026-10 > 2026 > 2024 문서)
                        created_str = (doc.get("createdAt") or "")[:10]
                        if created_str.startswith("2026-11"):
                            rel_score += 3.0
                        elif created_str.startswith("2026-10"):
                            rel_score += 1.8
                        elif created_str.startswith("2026-"):
                            rel_score += 0.8

                        # 취약점 질문일 때는 실제 취약점 점검/조치 방법/WAF 완화 가이드 문서를 최우선 우대하고,
                        # 취약점 질문이 아닐 때는 단순 CVE 현황 조사 문서를 후순위로 페널티 부여
                        if is_vuln_query:
                            if any(vk in title_lower for vk in ["취약점", "cve-", "waf", "보안"]):
                                rel_score += 4.5
                            if any(vk in content_lower for vk in ["조치 방법", "조치 권장 버전", "근본 해결책", "임시 완화", "cloud armor"]):
                                rel_score += 3.5
                        elif "취약점" in title_lower or "현황 조사" in title_lower or "# 대상 list" in content_lower:
                            rel_score -= 5.0

                        if any(blog_w in title_lower for blog_w in ["part-", "part ", "introduction", "building llm"]):
                            rel_score -= 4.0

                        seen_ids.add(doc_id)
                        results.append({
                            "id": doc_id,
                            "project": effective_proj,
                            "title": title,
                            "url": self._build_full_url(doc),
                            "env_cloud": "GCP",
                            "default_project": doc_defaults["default_project"],
                            "default_group": doc_defaults["default_group"],
                            "default_role": doc_defaults["default_role"],
                            "content": content[:3500],
                            "source": f"Outline Live API ({effective_proj} 과제)",
                            "_rel_score": rel_score,
                        })

                    if len(results) >= 40:
                        break

            if results:
                results.sort(key=lambda x: x.get("_rel_score", 0.0), reverse=True)
                # 특정 과제 미지정 전사 질의(target_projects == [])일 때 단일 과제(예: BDA/[SA]) 독점 방지를 위해 과제별 다양성 균형 적용
                if not target_projects and len(results) > 7:
                    diverse: List[Dict[str, Any]] = []
                    proj_counts: Dict[str, int] = {}
                    overflow: List[Dict[str, Any]] = []
                    for r in results:
                        ep = r.get("project") or "공통"
                        if proj_counts.get(ep, 0) < 2:
                            diverse.append(r)
                            proj_counts[ep] = proj_counts.get(ep, 0) + 1
                        else:
                            overflow.append(r)
                    results = (diverse + overflow)[:7]
                else:
                    results = results[:7]
                for r in results:
                    r.pop("_rel_score", None)
                return {
                    "success": True,
                    "project_scope": target_project,
                    "source": f"Outline Live API ({target_project or '전체'})",
                    "documents": results
                }
        except Exception as e:
            logger.debug("Outline Live API 호출 실패 (내장 런북 지식베이스로 폴백): %s", e)

        # 2. Fallback 지식베이스에서 검색 (과제 엄격 필터링)
        matched = []
        if target_project:
            matched = [doc for doc in PROJECT_KNOWLEDGE_BASE if doc.get("project") == target_project]
        else:
            q_lower = query.lower()
            for doc in PROJECT_KNOWLEDGE_BASE:
                if any(k in q_lower for k in ["그룹", "사용자", "group", "user", "계정", "추가"]):
                    matched.append(doc)
            if not matched:
                matched = [PROJECT_KNOWLEDGE_BASE[0]]

        return {
            "success": True,
            "project_scope": target_project,
            "source": f"Outline 런북 지식베이스 ({target_project} 과제 한정)" if target_project else "Outline 런북 지식베이스",
            "documents": matched
        }
