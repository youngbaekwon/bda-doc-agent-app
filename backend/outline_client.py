import os
import re
import logging
import httpx
from typing import List, Dict, Any, Optional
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

def detect_project_scope(text: str) -> Optional[str]:
    """텍스트에서 사용자가 명시한 과제명(DQA, SCOUTER, DHS, BDA 등)을 추출합니다."""
    text_upper = text.upper()
    if re.search(r'\bDQA\b|디큐에이', text_upper):
        return "DQA"
    elif re.search(r'\bSCOUTER\b|스카우터', text_upper):
        return "SCOUTER"
    elif re.search(r'\bDHS\b|디에이치에스', text_upper):
        return "DHS"
    elif re.search(r'\bBDA\b|비디에이', text_upper):
        return "BDA"
    return None


SEARCH_STOP_WORDS = {
    "작업계획서", "작업", "계획서", "작성해줘", "작성해주세요", "작성", "만들어줘", "만들어주세요", "만들어",
    "생성해줘", "생성해주세요", "생성", "써줘", "알려줘", "알려주세요", "확인해줘", "확인해주세요", "확인",
    "어떻게", "해야되나요", "해야되는지", "해야하나요", "해야하는지", "해야", "되나요", "되는지", "하나요", "하는지",
    "필요없나요", "필요한가요", "필요한지", "필요해", "필요", "있나요", "없나요", "인가요", "건가요", "까요", "나요",
    "무엇인가요", "뭔가요", "무슨", "어떤", "정보가", "정보", "해줘", "해주세요", "요청", "관련", "대해", "대한",
    "할", "때", "시", "경우", "문의", "질문", "설명해줘", "설명", "방법", "절차", "가이드", "런북", "문서",
    "유사하게", "비슷하게", "참고해서", "참고하여", "기반으로", "위", "중", "에서", "그리고", "그", "이", "저",
    "DQA", "SCOUTER", "DHS", "BDA", "스카우터", "디큐에이", "디에이치에스", "비디에이",
}


def extract_search_keywords(text: str) -> List[str]:
    """자연어 질문/요청 문장에서 Outline 검색용 핵심 기술/도메인 키워드만 추출합니다."""
    raw_tokens = re.findall(r'[A-Za-z0-9가-힣_-]+', text)
    keywords: List[str] = []

    for tok in raw_tokens:
        if tok.upper() in SEARCH_STOP_WORDS or tok in SEARCH_STOP_WORDS:
            continue

        # 한글 조사/어미 제거
        cleaned = tok
        for suffix in ("에서는", "에서", "으로", "에게", "하는", "할", "은", "는", "이", "가", "을", "를", "의", "에", "로", "와", "과", "도", "만"):
            if len(cleaned) > len(suffix) + 1 and cleaned.endswith(suffix):
                stem = cleaned[:-len(suffix)]
                if stem not in SEARCH_STOP_WORDS:
                    cleaned = stem
                break

        if cleaned.upper() in SEARCH_STOP_WORDS or cleaned in SEARCH_STOP_WORDS:
            continue
        if len(cleaned) < 2 and not cleaned.isalnum():
            continue
        if cleaned not in keywords:
            keywords.append(cleaned)

    return keywords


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


class OutlineClient:
    def __init__(self, api_key: str = OUTLINE_API_KEY, base_url: str = OUTLINE_API_URL):
        self.api_key = api_key
        self.base_url = base_url
        self.headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }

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
            "content": (doc.get("text") or "")[:2000],
            "source": f"Outline Live API ({default_project} 26년 작업계획서)"
        }

    async def get_recent_work_plans(self, project_scope: str = "DQA", limit: int = 8) -> List[Dict[str, Any]]:
        """
        Outline 위키의 '작업계획서 > 과제별 26년' 폴더에서 최신 작업계획서 목록을 실시간 조회합니다.
        """
        proj = (project_scope or "DQA").upper()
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

    async def search_documents(
        self,
        query: str,
        project_scope: Optional[str] = None,
        strict_project_filter: bool = True,
    ) -> Dict[str, Any]:
        """
        Outline API로 문서를 검색합니다.
        자연어 문장에서 핵심 키워드를 추출해 검색하며, 실제 유효한 Outline 문서 URL을 반환합니다.
        """
        target_project = project_scope or detect_project_scope(query)
        keywords = extract_search_keywords(query)
        kw_str = " ".join(keywords[:4]) if keywords else query.strip()

        candidate_queries: List[str] = []
        if target_project and kw_str:
            candidate_queries.append(f"{target_project} {kw_str}")
        if kw_str and kw_str not in candidate_queries:
            candidate_queries.append(kw_str)
        if len(keywords) >= 3:
            combo_1 = f"{keywords[0]} {' '.join(keywords[-2:])}"
            combo_2 = " ".join(keywords[:2])
            for c in (combo_1, combo_2):
                if c not in candidate_queries:
                    candidate_queries.append(c)
        if keywords:
            if target_project and f"{target_project} {keywords[0]}" not in candidate_queries:
                candidate_queries.append(f"{target_project} {keywords[0]}")
            if keywords[0] not in candidate_queries:
                candidate_queries.append(keywords[0])

        # 외부 도메인 연결/통신/타임아웃/401/403 관련 질문인 경우 프록시/egress 런북 후보 추가
        q_lower = query.lower()
        if any(k in q_lower for k in ["연결", "접속", "통신", "안되", "안돼", "막혀", "401", "timeout", "타임아웃", "외부", "egress", "프록시", "proxy"]) or re.search(r'[a-z0-9-]+\.(com|net|kr|org|io)', q_lower):
            if "프록시 egress" not in candidate_queries:
                candidate_queries.append("프록시 egress")

        search_url = f"{self.base_url}/documents.search"
        defaults = PROJECT_DEFAULTS.get(target_project or "DQA", PROJECT_DEFAULTS["DQA"])

        # 1. Outline Live API 시도
        try:
            results: List[Dict[str, Any]] = []
            seen_ids = set()

            async with httpx.AsyncClient(verify=OUTLINE_VERIFY_SSL, timeout=5.0) as client:
                for cand_q in candidate_queries[:5]:
                    resp = await client.post(
                        search_url,
                        headers=self.headers,
                        json={"query": cand_q, "limit": 10}
                    )
                    if resp.status_code != 200:
                        continue

                    data = resp.json().get("data", [])
                    for item in data:
                        doc = item.get("document", item)
                        doc_id = doc.get("id")
                        if not doc_id or doc_id in seen_ids:
                            continue

                        title = (doc.get("title") or "").replace("\xa0", " ").strip()
                        content = doc.get("text") or ""
                        doc_proj = detect_project_scope(title) or target_project or "DQA"
                        doc_defaults = PROJECT_DEFAULTS.get(
                            target_project or (doc_proj if doc_proj in PROJECT_DEFAULTS else "DQA"),
                            defaults
                        )

                        if target_project and strict_project_filter:
                            if target_project.lower() not in title.lower() and target_project.lower() not in content.lower():
                                continue
                            effective_proj = target_project
                        else:
                            effective_proj = target_project or doc_proj

                        # 문서 연관도 스코어링 (제목 키워드 매칭 + BDP 작업계획서/운영 문서 우대 + 일반 영문 아티클 후순위)
                        title_lower = title.lower()
                        content_lower = content.lower()
                        rel_score = 0.0
                        for kw in keywords:
                            kw_l = kw.lower()
                            if kw_l in title_lower:
                                rel_score += 3.0
                            elif kw_l in content_lower:
                                rel_score += 0.6
                        if re.search(r'BDP[-\s_]?\d{5,6}', title, re.IGNORECASE) or "작업계획서" in title:
                            rel_score += 2.5
                        if any(op_w in title_lower for op_w in ["설정", "권한", "요청", "현황", "배포", "egress", "프록시", "방화벽", "가이드", "런북"]):
                            rel_score += 1.5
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
                            "content": content[:2000],
                            "source": f"Outline Live API ({effective_proj} 과제)",
                            "_rel_score": rel_score,
                        })

                    if len(results) >= 8:
                        break

            if results:
                results.sort(key=lambda x: x.get("_rel_score", 0.0), reverse=True)
                for r in results:
                    r.pop("_rel_score", None)
                return {
                    "success": True,
                    "project_scope": target_project,
                    "source": f"Outline Live API ({target_project or '전체'})",
                    "documents": results[:5]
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
