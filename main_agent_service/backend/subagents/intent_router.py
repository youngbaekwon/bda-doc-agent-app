import re
import json
import asyncio
import logging
import datetime
from typing import Dict, Any, Optional, List
from ..outline_client import (
    detect_project_scope,
    detect_all_project_scopes,
    infer_gcp_project_from_text,
    extract_search_keywords,
    SEARCH_STOP_WORDS,
)
from ..gemini_client import GeminiClient

logger = logging.getLogger(__name__)


class IntentRouter:
    """
    사용자 메시지의 의도를 정밀하게 판별하고 작업계획서 입력 내용의 충분성(Completeness)을 평가합니다.

    [지원 의도 유형 (Intent Types)]
    1. RESET                        : 세션/작업 초기화 요청
    2. HISTORY_LIST                 : 최근 작업계획서 목록/이력 조회
    3. HOWTO_TECH_QA                : "어떻게 작업하는지 설명해줘", 트러블슈팅, 작업 절차/방법 문의 (사내 데이터 우선 + 필요시 Google 검색)
    4. PRODUCT_GENERAL_QA           : "제품에 대해서 설명해줘", 클라우드 개념/비교/기능 문의 및 일반 자연어 질문 (사내 데이터 + Google 검색 적극 활용)
    5. WORKPLAN_UNDERSPECIFIED      : "작업 계획서 작성해줘" (구체적 내용 없이 요청 -> 필수 입력 정보 안내 및 요청)
    6. WORKPLAN_PARTIAL_CONTENT     : "아래 내용을 바탕으로 작업 계획서 작성해줘" (일부 내용만 있고 핵심 정보가 부족 -> 입력 내용 반영 후 부족한 항목만 요청)
    7. WORKPLAN_SUFFICIENT_CONTENT  : 상세 작업 명세가 충분하거나 필수 슬롯이 모두 채워진 상태 -> 즉시 사내 표준 엑셀(.xlsx) 생성
    """

    @staticmethod
    def is_reset_command(msg: str) -> bool:
        return any(k in msg.lower() for k in ["새 작업", "새로", "초기화", "reset", "처음부터"])

    @staticmethod
    def is_list_query(msg: str) -> bool:
        if msg.count("\n") >= 3 or len(msg) >= 120:
            return False
        if any(k in msg for k in ["작성", "만들어", "생성", "써줘", "바탕으로", "설명", "온보딩", "인수인계", "아키텍처", "업무 파악", "신규 인력"]):
            return False

        msg_l = msg.lower()
        has_explicit_list_noun = any(k in msg for k in ["목록", "리스트"])
        # '작업계획서 목록 말고 사례 알려줘' 등 부정 표현이 결합된 경우 목록 조회에서 제외
        if re.search(r'(?:목록|리스트|계획서)\s*(?:이\s*)?(?:말고|아닌|아니고|제외)', msg):
            return False

        # 기술/제품 사용 여부 확인('nginx 사용이력이 있는지 확인해줘요'), 원인/방법 질문은 목록 조회가 아닌 Q&A로 라우팅
        qa_verification_markers = [
            "있는지", "없는지", "있나요", "없나요", "인가요", "되나요", "되는지",
            "가능한지", "가능한가요", "사용이력", "사용 이력", "사용내역", "사용 내역",
            "사용여부", "사용 여부", "사용중", "사용 중", "이유", "원인", "왜",
            "에러", "오류", "장애", "어떻게", "방법", "절차",
        ]
        if not has_explicit_list_noun and any(m in msg_l for m in qa_verification_markers):
            return False

        has_period_work_summary = (
            any(p in msg for p in ["이번주", "이번 주", "금주", "지난주", "지난 주", "전주", "이번달", "이번 달", "당월", "오늘", "금일", "어제"])
            and any(w in msg for w in ["작업", "내역", "이력", "현황", "요약", "정리", "업무", "진행"])
        )

        # '이력', '내역', '최근', '조회'는 작업계획서/티켓/작업이력 조회 맥락일 때만 목록 조회로 인식
        has_workplan_history_req = (
            any(k in msg for k in ["최근", "내역", "이력", "조회"])
            and any(t in msg for t in ["작업계획서", "작업 계획서", "계획서", "티켓", "작업 내역", "작업내역", "작업 이력", "작업이력", "운영 이력", "운영이력", "운영 내역", "운영내역", "작업 건"])
        )

        return has_explicit_list_noun or has_period_work_summary or has_workplan_history_req

    @classmethod
    def is_onboarding_query(cls, msg: str) -> bool:
        """
        신규 투입 인력 온보딩, 인수인계, 과제 전반(DQA, DHS, SCOUTER) 업무 파악,
        Day-1 환경 세팅 체크리스트, 과제별 아키텍처/프로젝트 맵/모니터링/IAM 그룹/슬랙 채널 종합 안내 요청인지 판별합니다.
        """
        if cls.is_work_plan_request(msg):
            return False
        msg_l = msg.lower()
        explicit_onboarding_kws = [
            "온보딩", "onboarding", "인수인계", "신규 인력", "신규 투입", "신입", "업무 파악", "업무파악",
            "환경 세팅", "환경세팅", "초기 세팅", "체크리스트", "check list", "온보딩 브리핑", "과제 브리핑",
            "과제 전반", "전체 문서 기반", "한눈에",
        ]
        if any(k in msg_l for k in explicit_onboarding_kws):
            return True

        # 특정 과제(DQA/DHS/SCOUTER)와 함께 아키텍처·모니터링·그룹·채널·네이밍·프로젝트 구성을 종합적으로 물어보는 경우
        has_proj = bool(detect_project_scope(msg))
        broad_project_guide_kws = [
            "아키텍처", "architecture", "gcp 프로젝트", "프로젝트 구성", "네이밍 규칙", "naming",
            "일일 모니터링", "모니터링 가이드", "장애시 점검", "점검 가이드", "iam 그룹", "권한 그룹",
            "슬랙 채널", "주요 채널", "slo", "sli", "담당 업무", "어떤 과제", "무슨 과제",
        ]
        if has_proj and any(gk in msg_l for gk in broad_project_guide_kws):
            return True

        return False

    @staticmethod
    def parse_period_filter(msg: str) -> Dict[str, Any]:
        """
        질문에서 기간 표현('이번주', '지난주', '이번달', '오늘', '최근 N일' 등)을 분석하여
        조회 시작일(start_date), 보조 시작일(fallback_start_date), 종료일(end_date), 표시 라벨을 반환합니다.
        """
        today = datetime.date.today()
        today_str = today.strftime("%Y-%m-%d")

        days_m = re.search(r'최근\s*(\d+)\s*일|(\d+)\s*일\s*간', msg)
        if days_m:
            n_days = max(1, min(60, int(days_m.group(1) or days_m.group(2))))
            start_dt = today - datetime.timedelta(days=n_days)
            return {
                "mode": "days",
                "label": f"최근 {n_days}일 ({start_dt.strftime('%Y-%m-%d')} ~ {today_str})",
                "start_date": start_dt.strftime("%Y-%m-%d"),
                "fallback_start_date": start_dt.strftime("%Y-%m-%d"),
                "end_date": today_str,
                "is_summary_request": True,
            }

        if any(k in msg for k in ["오늘", "금일"]):
            yest = (today - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
            return {
                "mode": "today",
                "label": f"오늘 ({today_str})",
                "start_date": today_str,
                "fallback_start_date": yest,
                "end_date": today_str,
                "is_summary_request": True,
            }

        if any(k in msg for k in ["어제", "전일"]):
            yest_dt = today - datetime.timedelta(days=1)
            yest_str = yest_dt.strftime("%Y-%m-%d")
            return {
                "mode": "yesterday",
                "label": f"어제 ({yest_str})",
                "start_date": yest_str,
                "fallback_start_date": (today - datetime.timedelta(days=3)).strftime("%Y-%m-%d"),
                "end_date": yest_str,
                "is_summary_request": True,
            }

        if any(k in msg for k in ["이번주", "이번 주", "금주"]):
            monday = today - datetime.timedelta(days=today.weekday())
            monday_str = monday.strftime("%Y-%m-%d")
            recent_7d_str = (today - datetime.timedelta(days=7)).strftime("%Y-%m-%d")
            return {
                "mode": "this_week",
                "label": f"이번 주 ({monday_str} ~ {today_str})",
                "start_date": monday_str,
                "fallback_start_date": recent_7d_str,
                "end_date": today_str,
                "is_summary_request": True,
            }

        if any(k in msg for k in ["지난주", "지난 주", "전주"]):
            this_monday = today - datetime.timedelta(days=today.weekday())
            last_monday = this_monday - datetime.timedelta(days=7)
            last_sunday = this_monday - datetime.timedelta(days=1)
            return {
                "mode": "last_week",
                "label": f"지난주 ({last_monday.strftime('%Y-%m-%d')} ~ {last_sunday.strftime('%Y-%m-%d')})",
                "start_date": last_monday.strftime("%Y-%m-%d"),
                "fallback_start_date": last_monday.strftime("%Y-%m-%d"),
                "end_date": last_sunday.strftime("%Y-%m-%d"),
                "is_summary_request": True,
            }

        if any(k in msg for k in ["이번달", "이번 달", "당월"]):
            first_day = today.replace(day=1).strftime("%Y-%m-%d")
            recent_14d = (today - datetime.timedelta(days=14)).strftime("%Y-%m-%d")
            return {
                "mode": "this_month",
                "label": f"이번 달 ({first_day} ~ {today_str})",
                "start_date": first_day,
                "fallback_start_date": min(first_day, recent_14d),
                "end_date": today_str,
                "is_summary_request": True,
            }

        recent_14d_str = (today - datetime.timedelta(days=14)).strftime("%Y-%m-%d")
        return {
            "mode": "recent",
            "label": "최근",
            "start_date": recent_14d_str,
            "fallback_start_date": (today - datetime.timedelta(days=30)).strftime("%Y-%m-%d"),
            "end_date": today_str,
            "is_summary_request": any(k in msg for k in ["요약", "정리", "현황"]),
        }

    @classmethod
    def is_work_plan_request(cls, msg: str, session: Optional[Dict[str, Any]] = None) -> bool:
        """사용자가 명시적으로 작업계획서(엑셀) 작성/생성을 요청했는지 판별합니다."""
        msg_s = msg.strip()
        has_plan_noun = any(k in msg_s for k in ["작업계획서", "작업 계획서", "계획서", "엑셀"])
        has_create_verb = any(k in msg_s for k in ["작성", "만들어", "생성", "써줘", "초안", "부탁", "바탕으로", "뽑아", "내려"])
        if has_plan_noun and has_create_verb:
            if msg_s.count("\n") < 3 and any(q in msg_s for q in ["필요없나요", "필요한가요", "필요할까요", "어떤 정보", "무엇인가요", "뭔가요", "어떻게 작업"]):
                return False
            return True
        if any(k in msg_s for k in ["유사하게 작성", "비슷하게 작성", "참고해서 작성", "작업계획서 작성", "작업 계획서 작성", "계획서로 만들어", "엑셀로 만들어"]):
            return True

        # 직전 턴에서 에이전트가 기술 질문에 답변한 뒤 "작업계획서 작성이 필요하신가요?"라고 제안했고(pending_workplan_offer),
        # 사용자가 "네", "네 작성해주세요", "작성해줘", "만들어줘" 등으로 수락한 경우
        # (주의: '네트워크', '예를 들어', '확인해줘요' 등 다른 질문/키워드에 포함된 부분일치는 제외)
        if session and session.get("pending_workplan_offer") and len(msg_s) <= 50:
            is_short_yes = bool(re.match(r'^(?:네|예|응|좋아요|좋습니다|그래요?)(?:[\s,.!]|$)', msg_s))
            has_create_intent = any(k in msg_s for k in ["작성해", "만들어", "생성해", "뽑아줘", "부탁해", "부탁드"])
            negative_markers = ["아니", "아뇨", "괜찮", "필요없", "필요 없", "됐어", "나중에"]
            if (is_short_yes or has_create_intent) and not any(n in msg_s for n in negative_markers):
                if "?" not in msg_s and not cls.is_howto_or_question(msg_s):
                    return True

        return False

    @staticmethod
    def is_product_or_concept_query(msg: str) -> bool:
        """제품/서비스/기술 개념에 대한 설명 요청인지 판별합니다."""
        product_markers = [
            "제품", "서비스", "솔루션", "무엇인가요", "뭔가요", "뭐야", "개념", "특징", "장단점",
            "차이점", "차이가", "비교", "아키텍처", "기능", "소개가", "대해서 설명", "대해 설명",
            "에 대해 알려", "에 대해서 알려", "이란", "란 무엇"
        ]
        return any(m in msg for m in product_markers)

    @classmethod
    def is_howto_or_question(cls, msg: str) -> bool:
        """작업 방법('어떻게 작업하는지 설명해줘'), 절차 문의, 가능 여부 확인, 제품 설명 또는 일반 자연어 질문인지 판별합니다."""
        if cls.is_work_plan_request(msg):
            return False

        question_markers = [
            "?", "어떻게", "방법", "절차", "설명해줘", "설명해주세요", "설명해", "알려줘", "알려주세요",
            "알려", "필요없나요", "필요한가요", "필요한지", "필요해", "뭔가요", "무엇인가요", "무엇인지",
            "인가요", "건가요", "나요", "까요", "할까요", "될까요", "맞나요", "있나요", "없나요", "있는지", "없는지",
            "왜", "차이", "뭐야", "뭔지", "어떤 정보", "해야되는지", "해야되나요", "해야하나요", "하는지",
            "에러", "오류", "안되는데", "안됩니다", "연결이 안", "이유", "원인", "가이드",
            "궁금합니다", "궁금해요", "궁금하네요", "궁금", "가능한지", "가능할지", "가능한가요", "가능할까요",
            "가능여부", "가능 여부", "되나요", "되는지", "될지", "문의", "질문", "알고 싶", "확인 부탁", "확인해", "혹시",
            "사용이력", "사용 이력", "사용여부", "사용 여부",
        ]
        return any(m in msg for m in question_markers)

    @classmethod
    def is_explicit_runbook_paste(cls, msg: str) -> bool:
        """
        사용자가 질문/문의가 아니라 실제 다단계 런북/작업계획서 초안(단계 1, 사전 작업, 작업 절차, 롤백 등)을
        직접 붙여넣은 경우인지 엄격하게 판별합니다.
        """
        if cls.is_howto_or_question(msg):
            return False
        if msg.count("\n") < 6:
            return False
        runbook_section_markers = ["사전 작업", "사전 준비", "사전 조사", "작업 절차", "실행 절차", "복구 방안", "롤백", "단계 1", "단계 2"]
        hits = sum(1 for m in runbook_section_markers if m in msg)
        return hits >= 2

    @staticmethod
    def has_email(msg: str) -> bool:
        return bool(re.search(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+', msg))

    @classmethod
    def is_conversational_or_transform_request(cls, msg: str) -> bool:
        """
        외부 위키/구글 검색 없이 현재 대화 맥락을 요약·변환·검토하거나 일상/메타 대화를 요청하는 경우인지 판별합니다.
        (예: '위 내용을 표로 정리해줘', '슬랙 공지문 양식으로 바꿔줘', '이 스크립트 검토해줘', '안녕 너는 뭘 할 수 있어?')
        """
        if cls.is_list_query(msg) or any(p in msg for p in ["작업계획서", "작업 계획서", "엑셀"]):
            return False

        greeting_or_transform_markers = [
            "번역해", "공지문", "메일 양식", "슬랙 공지", "표로 만", "표로 정",
            "검토해", "리뷰해", "다듬어", "바꿔줘", "수정해줘", "줄여줘", "늘려줘",
            "안녕", "누구야", "뭘 할 수", "어떤 기능", "도와줄 수"
        ]
        if any(m in msg for m in greeting_or_transform_markers):
            return True

        if any(m in msg for m in ["요약해", "정리해"]):
            has_chat_ref = any(r in msg for r in ["위 ", "위의", "방금", "아까", "앞에서", "이 내용", "지금까지", "대화"])
            has_new_project_or_period = bool(
                detect_project_scope(msg)
                or any(t in msg for t in ["이번주", "이번 주", "지난주", "이번달", "최근", "내역", "이력", "현황", "취약점", "장애"])
            )
            if has_chat_ref or not has_new_project_or_period:
                return True

        return False

    @classmethod
    def evaluate_workplan_completeness(
        cls,
        msg: str,
        session: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        작업계획서 작성 요청 시 현재 메시지뿐만 아니라 [이전 대화 내역 / 누적 초안 / 직전 생성된 작업계획서]까지
        함께 참조하여 정보의 충분성(NONE / PARTIAL / SUFFICIENT)을 동적으로 평가합니다.
        """
        prev_draft = (session or {}).get("user_draft_text", "").strip()
        last_plan_data = (session or {}).get("last_plan_data") or {}
        slots = (session or {}).get("slots", {})

        # 사용자가 "방금/위에서 설명한 내용으로 작업계획서 만들어줘" 또는 "아까 만든 엑셀에서 ~만 바꿔서 다시 만들어줘"라고 한 경우
        refer_prev_context = any(
            k in msg for k in ["위 내용", "방금", "아까", "앞에서", "설명해준", "논의한", "이 내용", "거기서", "여기서", "다시 만", "다시 작성", "수정해서"]
        )
        history_context = ""
        if refer_prev_context and session and session.get("history"):
            # 직전 대화 턴들의 텍스트(사용자 질문 + 에이전트 답변)를 결합하여 작업계획서 재료로 활용
            recent_texts = [
                h.get("text", "") for h in session["history"][-4:]
                if h.get("text") and h.get("text") != msg
            ]
            history_context = "\n".join(recent_texts).strip()

        parts = [p for p in [prev_draft, history_context, msg.strip()] if p]
        combined_text = "\n".join(parts).strip()

        # 직전 생성된 작업계획서(last_plan_data)가 있고 부분 수정/재생성을 요청한 경우 즉시 SUFFICIENT 처리
        if last_plan_data and refer_prev_context:
            return {
                "level": "SUFFICIENT",
                "provided_items": ["직전 생성 작업계획서 컨텍스트", "사용자 수정/재생성 요청"],
                "missing_items": [],
                "combined_text": combined_text,
                "is_revision": True,
            }

        stripped_body = re.sub(
            r'(?:아래\s*내용을?\s*바탕으로|위\s*내용을?\s*바탕으로|방금\s*내용으로|이\s*내용으로|참고해서|기반으로)?\s*(?:사내\s*표준)?\s*(?:작업\s*계획서|계획서|엑셀)\s*(?:를|을)?\s*(?:작성해\s*줘요?|작성해\s*주세요|만들어\s*줘요?|생성해\s*줘요?|부탁해\s*요?|작성|생성)\.?$',
            '',
            combined_text.strip(),
            flags=re.I | re.M
        ).strip()

        is_force_confirm = any(
            k in msg for k in ["기본값으로", "그냥 작성", "그냥 만들어", "이대로 작성", "이대로 생성", "바로 생성해줘", "바로 만들어줘"]
        )
        if is_force_confirm and (prev_draft or history_context or any(slots.values()) or len(stripped_body) > 10):
            return {
                "level": "SUFFICIENT",
                "provided_items": ["사용자 즉시 생성 확정"],
                "missing_items": [],
                "combined_text": combined_text,
            }

        provided = []
        missing = []

        has_project = bool(
            detect_project_scope(combined_text)
            or infer_gcp_project_from_text(combined_text)
            or (session and session.get("project_scope"))
            or re.search(r'(?:프로젝트|Project|과제)[^\S\r\n]*[:\t|]?[^\S\r\n]*([a-zA-Z0-9_-]{3,})', combined_text, re.I)
            or re.search(r'\b[a-z0-9]+-(?:stg|prd|dev|prod|common|host|service|ingest|data|an3[ab])\b', combined_text, re.I)
        )
        if has_project:
            provided.append("대상 프로젝트/과제")
        else:
            missing.append("대상 GCP/클라우드 프로젝트 ID (예: `bigdata-dqa-service`, `sec-dqa-host-stg`, `analytics-stg` 등)")

        has_target = bool(
            cls.has_email(combined_text)
            or slots.get("user_email")
            or slots.get("group_name")
            or re.search(r'\b(?:dqa|sa|scouter|dhs)-[psd]-[a-z0-9-]+-[a-z0-9-]+\b', combined_text, re.I)
            or re.search(r'(?:Target|작업\s*대상|대상\s*리소스|대상\s*인스턴스|대상\s*서버|대상|버킷|데이터셋|테이블|노트북|그룹|계정)[^\S\r\n]*[:\t|][^\S\r\n]*([^\n\r]+)', combined_text, re.I)
            or re.search(r'(?:s-data-notebook|gs://|bigquery|cloud\s*run|gke|iam|nginx|proxy|프록시|alloydb|cloud\s*sql|방화벽|firewall|인증서|secret\s*manager)', combined_text, re.I)
        )
        if has_target:
            provided.append("작업 대상 리소스/계정")
        else:
            missing.append("구체적인 작업 대상 리소스명 또는 계정/그룹명 (예: 대상 인스턴스명, 버킷명, IAM 그룹/이메일 등)")

        spec_markers = [
            "단계", "절차", "사전", "이관", "검증", "롤백", "복구", "명령어", "gsutil", "gcloud", "bq ",
            "권한", "역할", "role", "viewer", "editor", "admin", "member", "매핑", "변경", "증설", "생성", "삭제",
            "timeout", "타임아웃", "egress", "프록시", "proxy", "nginx", "방화벽", "firewall", "인증서", "설정", "적용"
        ]
        marker_hits = sum(1 for m in spec_markers if m in combined_text.lower())
        non_empty_lines = [ln.strip() for ln in stripped_body.splitlines() if ln.strip()]

        has_action_detail = bool(
            len(non_empty_lines) >= 4
            or marker_hits >= 2
            or slots.get("role")
            or (cls.has_email(combined_text) and slots.get("group_name"))
            or re.search(r'(?:작업|작업\s*내용|변경\s*내용)[^\S\r\n]*[:\t|][^\S\r\n]*([^\n\r]+)', combined_text)
        )
        if has_action_detail:
            provided.append("작업 상세 내용/절차")
        else:
            missing.append("구체적인 작업 범위 및 실행 절차 (또는 부여할 권한/역할 상세)")

        has_schedule = bool(
            slots.get("work_datetime")
            or re.search(r'(\d{4}[-/]\d{1,2}[-/]\d{1,2}|D-Day|D-\d|오늘|내일|모레|\d{1,2}시|\d{1,2}:\d{2}|일정)', combined_text)
        )
        if has_schedule:
            provided.append("작업 일정/일시")
        else:
            missing.append("작업 예정 일시 (미입력 시 내일 14:00 기준으로 자동 설정 가능)")

        if (
            (len(non_empty_lines) >= 5 and marker_hits >= 3)
            or (has_project and has_target and has_action_detail)
            or (cls.has_email(combined_text) and (slots.get("group_name") or has_project))
        ):
            return {
                "level": "SUFFICIENT",
                "provided_items": provided,
                "missing_items": [],
                "combined_text": combined_text,
            }

        if len(stripped_body) >= 18 or "바탕으로" in msg or len(non_empty_lines) >= 2:
            return {
                "level": "PARTIAL",
                "provided_items": provided,
                "missing_items": missing,
                "combined_text": combined_text,
            }

        return {
            "level": "NONE",
            "provided_items": provided,
            "missing_items": missing,
            "combined_text": combined_text,
        }

    @classmethod
    def has_detailed_workplan_spec(cls, msg: str, session: Optional[Dict[str, Any]] = None) -> bool:
        """사용자가 입력한 내용이 즉시 엑셀 작업계획서를 생성하기에 충분한지 여부를 반환합니다."""
        if cls.is_howto_or_question(msg):
            return False
        eval_res = cls.evaluate_workplan_completeness(msg, session)
        if eval_res["level"] == "SUFFICIENT":
            if not cls.is_work_plan_request(msg, session) and not cls.is_explicit_runbook_paste(msg):
                return False
            return True
        return False

    @classmethod
    def is_question_or_inquiry(cls, msg: str) -> bool:
        return cls.is_howto_or_question(msg)

    @classmethod
    def classify_intent(cls, msg: str, session: Dict[str, Any]) -> Dict[str, Any]:
        """
        고정된 5개 카테고리에 가두지 않고,
        (1) 산출물 액션(이력 조회 vs 엑셀 작업계획서 빌드 vs 열린 자연어 응답)과
        (2) 필요한 지식 소스(대화 맥락 단독 vs 사내 RAG vs 실시간 Google 검색)를 동적으로 판별합니다.
        """
        msg_clean = msg.strip()

        if cls.is_reset_command(msg_clean):
            return {"intent": "RESET", "reason": "세션 초기화 명령어 감지"}

        if cls.is_list_query(msg_clean):
            return {"intent": "HISTORY_LIST", "reason": "작업계획서 이력/목록 조회 요청 감지"}

        is_plan_req = cls.is_work_plan_request(msg_clean, session)
        is_runbook_paste = cls.is_explicit_runbook_paste(msg_clean)
        completeness = cls.evaluate_workplan_completeness(msg_clean, session)

        # 1. 사용자가 명시적으로 작업계획서(Excel) 작성/수정을 요청했거나 다단계 런북 초안을 직접 붙여넣은 경우에만 작업계획서 서브에이전트로 라우팅
        if is_plan_req or is_runbook_paste:
            session["pending_workplan_offer"] = False
            if completeness["level"] == "SUFFICIENT":
                return {
                    "intent": "WORKPLAN_SUFFICIENT_CONTENT",
                    "completeness": completeness,
                    "reason": "충분한 작업 명세(또는 이전 대화 맥락) 확인 → 즉시 엑셀 생성"
                }
            elif completeness["level"] == "PARTIAL":
                return {
                    "intent": "WORKPLAN_PARTIAL_CONTENT",
                    "completeness": completeness,
                    "reason": "사용자 초안 내용 확인됨 → 내용 반영 후 부족한 항목만 추가 요청"
                }
            else:
                return {
                    "intent": "WORKPLAN_UNDERSPECIFIED",
                    "completeness": completeness,
                    "reason": "작업계획서 작성 요청(입력 정보 없음) → 필수 정보 입력 안내"
                }

        # 2. AWAITING_INFO 상태에서 추가 정보 입력 vs 열린 자연어 질문/요청 구분
        if session.get("state") == "AWAITING_INFO":
            if (cls.is_howto_or_question(msg_clean) or cls.is_conversational_or_transform_request(msg_clean)) and not cls.has_email(msg_clean):
                pass  # 아래 열린 자연어 어시스턴트(OPEN_NATURAL_QA)로 라우팅
            elif completeness["level"] == "SUFFICIENT" or cls.has_email(msg_clean) or any(session.get("slots", {}).values()):
                return {
                    "intent": "WORKPLAN_SUFFICIENT_CONTENT",
                    "completeness": completeness,
                    "reason": "대기 중이던 작업계획서 추가 정보 입력 완료 → 엑셀 생성"
                }
            else:
                return {
                    "intent": "WORKPLAN_PARTIAL_CONTENT",
                    "completeness": completeness,
                    "reason": "작업계획서 보충 정보가 아직 일부 부족함 → 추가 안내"
                }

        # 질문/문의 메시지에 구체적인 대상 프로젝트/리소스/권한 명세가 함께 포함되어 있다면
        # 먼저 질문에 답변한 뒤 사용자가 '네 작업계획서 작성해줘'라고 할 때 즉시 활용할 수 있도록 초안 컨텍스트에 보관
        session["pending_workplan_offer"] = False
        if completeness["level"] in ("SUFFICIENT", "PARTIAL") and len(completeness.get("provided_items", [])) >= 2:
            session["user_draft_text"] = msg_clean
            session["pending_workplan_offer"] = True

        # 3. 신규 투입 인력 온보딩 / 과제 전반(DQA, DHS, SCOUTER) 브리핑 및 인수인계 가이드 라우팅
        if cls.is_onboarding_query(msg_clean):
            return {
                "intent": "ONBOARDING_GUIDE",
                "needs_internal_search": True,
                "needs_google_search": False,
                "reason": "신규 인력 온보딩 및 과제 전반(Outline 전체 문서 + 슬랙 이력) 가이드 요청 감지"
            }

        # 4. 열린 자연어 어시스턴트 라우팅 (질문 유형을 제한하지 않고 지식 소스 필요 여부만 동적 태깅)
        if cls.is_conversational_or_transform_request(msg_clean):
            return {
                "intent": "CONVERSATIONAL_ASSIST",
                "needs_internal_search": False,
                "needs_google_search": False,
                "reason": "대화 맥락 요약·변환·검토 또는 일반 대화 요청 (불필요한 문서 검색 생략)"
            }

        if cls.is_product_or_concept_query(msg_clean):
            return {
                "intent": "PRODUCT_GENERAL_QA",
                "needs_internal_search": True,
                "needs_google_search": True,
                "reason": "제품/기술/개념 설명 요청 (사내 데이터 확인 + Google 검색 Grounding 결합)"
            }

        return {
            "intent": "HOWTO_TECH_QA",
            "needs_internal_search": True,
            "needs_google_search": True,
            "reason": "열린 자연어 기술/운영 질의응답 (사내 데이터 우선 검색 + 부족 시 Google 검색 자동 연동)"
        }

    INTENT_LABELS: Dict[str, str] = {
        "RESET": "세션 초기화",
        "HISTORY_LIST": "작업계획서 목록 / 기간별 이력 요약",
        "ONBOARDING_GUIDE": "신규 인력 온보딩 / 과제 종합 가이드",
        "CONVERSATIONAL_ASSIST": "대화 맥락 정리 / 변환 · 일반 대화",
        "PRODUCT_GENERAL_QA": "제품 / 기술 개념 설명",
        "HOWTO_TECH_QA": "사내 운영 이력 · 기술 질의응답",
        "WORKPLAN_UNDERSPECIFIED": "작업계획서 생성 (필수 정보 확인 필요)",
        "WORKPLAN_PARTIAL_CONTENT": "작업계획서 생성 (보충 정보 확인 필요)",
        "WORKPLAN_SUFFICIENT_CONTENT": "작업계획서 즉시 생성 (Excel)",
    }

    @staticmethod
    def _parse_analyzer_json(raw_text: str) -> Optional[Dict[str, Any]]:
        """의도 분석 LLM 응답에서 JSON 객체를 리스트 구조 손실 없이 파싱합니다."""
        cleaned = re.sub(r'^```(?:json)?\s*|\s*```$', '', (raw_text or "").strip(), flags=re.IGNORECASE)
        for cand in (cleaned, re.sub(r',\s*([}\]])', r'\1', cleaned)):
            try:
                parsed = json.loads(cand)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
        match = re.search(r'\{[\s\S]*\}', cleaned)
        if match:
            raw_obj = match.group(0)
            for cand in (raw_obj, re.sub(r',\s*([}\]])', r'\1', raw_obj)):
                try:
                    parsed = json.loads(cand)
                    if isinstance(parsed, dict):
                        return parsed
                except json.JSONDecodeError:
                    pass
        return None

    @staticmethod
    def _expand_semantic_concepts(text: str, keywords: List[str]) -> List[str]:
        """질문 단어에 갇히지 않고 사내 슬랙·위키에서 함께 쓰이는 의미적 연관 개념(보안/네트워크/권한 등)을 확장합니다."""
        combined = f"{text} {' '.join(keywords)}".lower()
        expanded: List[str] = []

        def add_terms(terms: List[str]) -> None:
            for t in terms:
                if t not in expanded:
                    expanded.append(t)

        if any(k in combined for k in ["취약점", "보안", "cve", "패치", "정보보호", "모의해킹", "원격코드", "waf", "armor"]):
            add_terms(["보안", "보안 패치", "보안 조치", "보안점검", "CVE", "정보보호", "원격코드", "커널"])
        if any(k in combined for k in ["java", "자바", "jdk", "jre", "openjdk", "런타임"]):
            add_terms(["Java", "OpenJDK", "JDK", "원격코드", "Jenkins"])
        if any(k in combined for k in ["nginx", "프록시", "proxy", "웹서버", "http/2", "timeout", "타임아웃"]):
            add_terms(["proxy.conf", "nginx", "프록시", "egress", "방화벽"])
        if any(k in combined for k in ["방화벽", "firewall", "포트", "port", "ip", "egress", "ingress"]):
            add_terms(["방화벽", "firewall", "포트", "egress", "ingress"])
        if any(k in combined for k in ["인증서", "ssl", "tls", "https", "만료"]):
            add_terms(["인증서", "SSL", "TLS", "HTTPS"])
        if any(k in combined for k in ["권한", "iam", "bigquery", "bq", "데이터셋", "dataset", "dataeditor", "dataviewer", "jobuser", "grafana", "그라파나"]):
            add_terms(["IAM", "권한", "서비스 계정", "Service Account", "BigQuery", "VPC-SC", "데이터셋"])
        if any(k in combined for k in ["gke", "kubernetes", "k8s", "pod", "파드", "클러스터", "노드", "커널", "재부팅"]):
            add_terms(["GKE", "Pod", "클러스터", "노드", "커널", "업데이트"])
        if any(k in combined for k in ["cloudsql", "alloydb", "postgres", "redis", "mysql", "db", "데이터베이스"]):
            add_terms(["CloudSQL", "AlloyDB", "Redis", "버전업", "백업"])
        if any(k in combined for k in ["jenkins", "argocd", "배포", "ci/cd", "파이프라인", "플러그인"]):
            add_terms(["Jenkins", "ArgoCD", "배포", "플러그인", "업데이트"])
        if any(k in combined for k in ["장애", "에러", "오류", "oom", "메모리", "알람", "모니터링", "지연"]):
            add_terms(["장애", "OOM", "메모리", "알람", "모니터링", "로그"])
        return expanded

    @staticmethod
    def _infer_question_type_rule(msg: str) -> str:
        if any(k in msg for k in ["요청드립", "부탁드립", "부탁합니다", "필요합니다", "긴급조치", "현황 파악"]):
            return "OPERATIONAL_REQUEST"
        if any(k in msg for k in ["최근", "내역 정리", "이력 정리", "현황 정리", "요약해"]):
            return "STATUS_DIGEST"
        if any(k in msg for k in ["어떻게", "절차", "방법", "명령어", "가이드"]):
            return "PROCEDURE_GUIDE"
        if any(k in msg for k in ["제품", "개념", "차이", "장단점", "비교", "무엇인가요"]):
            return "CONCEPT_COMPARISON"
        return "TECH_INQUIRY"

    @classmethod
    def _build_rule_intent_result(
        cls,
        msg_clean: str,
        session: Dict[str, Any],
        analysis_mode: str = "rule_fallback",
    ) -> Dict[str, Any]:
        """규칙 기반 IntentRouter 판별 결과를 표준 의도 분석 스키마로 정규화합니다."""
        rule_res = cls.classify_intent(msg_clean, session)
        intent = rule_res.get("intent", "HOWTO_TECH_QA")
        explicit_projects = detect_all_project_scopes(msg_clean)
        contextual_q = cls.build_contextual_query(session, msg_clean)
        raw_kws = extract_search_keywords(contextual_q)
        semantic_queries = cls._expand_semantic_concepts(contextual_q, raw_kws)
        proj_str = ", ".join(explicit_projects) if explicit_projects else (session.get("project_scope") or "사내 플랫폼")
        intent_label = cls.INTENT_LABELS.get(intent, intent)
        return {
            **rule_res,
            "intent_label": intent_label,
            "question_type": cls._infer_question_type_rule(msg_clean),
            "target_projects": explicit_projects,
            "search_keywords": raw_kws[:6],
            "semantic_queries": semantic_queries[:8],
            "resolved_query": contextual_q,
            "user_goal": f"{proj_str} 관련 '{msg_clean[:50]}' 요청 목적 달성 및 실무 근거 확인",
            "answer_direction": f"단순 일반론 대신 사내 슬랙/위키의 {proj_str} 실제 이력과 연관 개념({', '.join(semantic_queries[:4]) or '핵심 주제'})을 중심으로 구체적으로 정리",
            "is_followup": contextual_q != msg_clean,
            "analysis_mode": analysis_mode,
        }

    @classmethod
    async def analyze_intent_hybrid(
        cls,
        msg: str,
        session: Dict[str, Any],
        api_key: str = "",
        model: str = "gemini-4-hydrogen",
        key_kind: str = "agentplatform",
        project_id: str = "",
    ) -> Dict[str, Any]:
        """
        규칙 기반 Fast-Path와 경량 LLM(Gemini) 의미·맥락 분석을 결합한 하이브리드 의도 분석기입니다.
        질문의 표면 단어만 추출하지 않고, 대화 전체 맥락·사용자 궁극적 목적(user_goal)·답변 방향(answer_direction)·
        동의어/연관 개념(semantic_queries)까지 함께 분석합니다.
        """
        msg_clean = (msg or "").strip()
        explicit_projects = detect_all_project_scopes(msg_clean)

        # 1. 명확한 Fast-Path 분기 (지연 없이 즉시 판별)
        if cls.is_reset_command(msg_clean):
            return cls._build_rule_intent_result(msg_clean, session, analysis_mode="rule_fast_path")

        if msg_clean.count("\n") >= 4 and (cls.is_explicit_runbook_paste(msg_clean) or cls.has_email(msg_clean)):
            return cls._build_rule_intent_result(msg_clean, session, analysis_mode="rule_fast_path")

        if session.get("pending_workplan_offer") and len(msg_clean) <= 20:
            if re.match(r'^(?:네|예|응|좋아요|좋습니다|그래요?)(?:[\s,.!]|$)', msg_clean):
                return cls._build_rule_intent_result(msg_clean, session, analysis_mode="rule_fast_path")

        if session.get("state") == "AWAITING_INFO" and cls.has_email(msg_clean):
            return cls._build_rule_intent_result(msg_clean, session, analysis_mode="rule_fast_path")

        if any(k in msg_clean for k in ["목록", "리스트"]) and any(k in msg_clean for k in ["작업계획서", "작업 계획서", "계획서"]):
            if not any(neg in msg_clean for neg in ["말고", "아닌", "아니고", "제외"]):
                return cls._build_rule_intent_result(msg_clean, session, analysis_mode="rule_fast_path")

        # 2. Gemini LLM 기반 전체 맥락·방향성·의미 확장 의도 분석
        effective_key = GeminiClient.resolve_api_key(api_key)
        if not effective_key:
            return cls._build_rule_intent_result(msg_clean, session, analysis_mode="rule_fallback")

        recent_turns = []
        for h in (session.get("history") or [])[-6:]:
            role = h.get("role", "user")
            txt = re.sub(r'\s+', ' ', str(h.get("text") or "")).strip()[:450]
            if txt:
                recent_turns.append(f"- {role}: {txt}")
        history_str = "\n".join(recent_turns) if recent_turns else "(없음)"

        system_instruction = (
            "당신은 사내 클라우드·빅데이터 플랫폼(DQA, DHS, SCOUTER, BDA/SA) AI 에이전트의 '심층 질문 의도·맥락 분석기'입니다.\n"
            "*중요*: DQA, DHS, SCOUTER, BDA/SA는 모두 사내 운영 서비스/플랫폼 과제명입니다(예: DQA는 DAST가 아니며 사내 데이터 품질/분석 플랫폼이고, DHS는 사내 서비스 과제명입니다).\n"
            "표면 단어만 기계적으로 쪼개지 말고, **대화 전체 맥락과 사용자가 실질적으로 원하는 목표·답변 방향성**, 그리고 **사내 슬랙/위키에 다른 표현으로 기록되어 있을 연관 개념**까지 종합 분석해 JSON으로만 출력하세요.\n\n"
            "[의도 카테고리 (intent)]\n"
            "1. HOWTO_TECH_QA: 사내 슬랙/위키 운영 이력·보안·취약점 조치 내역 확인, 특정 기술/서비스 사용 여부('~있는지'), 트러블슈팅, 원인/방법/절차 문의.\n"
            "   *주의*: '사용이력', '조치 내역', '확인해줘', '목록 말고 사례 알려줘', '보안 관련 내용 찾아줘' 등은 HISTORY_LIST가 아니라 반드시 HOWTO_TECH_QA입니다.\n"
            "2. PRODUCT_GENERAL_QA: 제품/솔루션/클라우드 서비스의 개념, 특징, 장단점, 비교 설명 요청.\n"
            "3. HISTORY_LIST: 과거 '작업계획서 목록/리스트' 조회 또는 '이번주/지난주/오늘 등 특정 기간의 전반적인 작업 요약' 요청.\n"
            "4. WORKPLAN_CREATE: 작업계획서(Excel) '작성/생성/수정'을 요청하거나, 직전 제안('작업계획서 작성이 필요하신가요?')을 수락한 경우.\n"
            "   *주의*: '작업계획서 작성할 건 아니고...', '작성에 필요한 정보는 뭔가요?'는 WORKPLAN_CREATE가 아닙니다.\n"
            "5. ONBOARDING_GUIDE: 신규 투입 인력 온보딩, 인수인계, 과제 전반 브리핑, Day-1 환경 세팅, 아키텍처/모니터링/IAM 그룹/슬랙 채널 종합 안내 요청.\n"
            "6. CONVERSATIONAL_ASSIST: 외부/사내 재검색 없이 직전 대화 내용만 표 정리/공지문 변환/번역/코드 리뷰하거나 단순 인사·기능 문의할 때.\n\n"
            "[JSON 출력 스키마]\n"
            "{\n"
            '  "intent": "HOWTO_TECH_QA | PRODUCT_GENERAL_QA | HISTORY_LIST | WORKPLAN_CREATE | ONBOARDING_GUIDE | CONVERSATIONAL_ASSIST",\n'
            '  "question_type": "OPERATIONAL_REQUEST(권한 요청·긴급 점검·현황 파악 요청 등 실무 요청 전달형) | STATUS_DIGEST(최근 이슈·조치 내역 종합 정리) | TECH_INQUIRY(가능/사용 여부·원인·트러블슈팅) | PROCEDURE_GUIDE(설정/작업 방법·절차) | CONCEPT_COMPARISON(제품/개념 비교 설명)",\n'
            '  "user_goal": "이전 대화 맥락과 발화를 종합했을 때 사용자가 실제로 해결·파악하려는 궁극적 목적 1문장",\n'
            '  "answer_direction": "질문 의도와 question_type에 부합하는 최적의 답변 전략 1~2문장 (예: OPERATIONAL_REQUEST면 사내 기존 파악 현황·유사 처리 사례·담당자/티켓을 최우선 보고한 뒤 추가 필요 정보와 실행 점검 방법을 안내 / STATUS_DIGEST면 전사 과제별 최신 이력을 시간/주제순으로 균형 정리)",\n'
            '  "target_projects": ["DQA", "DHS", "SCOUTER", "BDA 중 해당 과제만, 없으면 []"],\n'
            '  "search_keywords": ["1차 핵심 기술/주제 검색어 2~4개. \'슬랙\', \'위키\', \'검색\', \'확인\', \'현황\', \'이력\', \'목록\', \'알려줘\' 등 메타 표현 제외"],\n'
            '  "semantic_queries": ["표면 단어와 달라도 사내 문서/슬랙에 함께 등장하는 도메인별 의미 확장 검색어 3~6개 (보안: 보안 패치/CVE/정보보호, Java: OpenJDK/JDK/Jenkins, 권한: BigQuery/IAM/서비스계정/VPC-SC, 네트워크: proxy.conf/nginx/egress/방화벽, 인프라: GKE/Pod/커널 등)"],\n'
            '  "resolved_query": "대명사/생략어와 맥락을 온전히 복원한 검색용 자연어 질의",\n'
            '  "is_followup": true 또는 false,\n'
            '  "needs_web_search": true 또는 false,\n'
            '  "reason": "전체 맥락 기반 의도 판단 근거 한국어 1문장"\n'
            "}"
        )

        user_prompt = (
            f"[현재 세션 상태]\n"
            f"- state: {session.get('state', 'IDLE')}\n"
            f"- session_project_scope: {session.get('project_scope') or '미지정'}\n"
            f"- pending_workplan_offer: {bool(session.get('pending_workplan_offer'))}\n"
            f"- 최근 대화 맥락:\n{history_str}\n\n"
            f"[현재 사용자 질문]\n\"{msg_clean}\""
        )

        # 의도 분석은 빠른 응답(1초 내외)을 위해 경량 고속 모델 사용 (gemini-4-*는 thinking 오버헤드로 20~30초 소요)
        is_aistudio = (key_kind == "aistudio" and effective_key != "__VERTEX_ADC__")
        if is_aistudio:
            analyzer_model = model if "lite" in (model or "").lower() else "gemini-2.5-flash"
        else:
            analyzer_model = "gemini-3.5-flash-lite"

        try:
            raw_json = await asyncio.wait_for(
                GeminiClient.generate_content(
                    prompt=user_prompt,
                    api_key=effective_key,
                    model=analyzer_model,
                    key_kind=key_kind,
                    project_id=project_id,
                    system_instruction=system_instruction,
                    temperature=0.0,
                    response_mime_type="application/json",
                    use_google_search=False,
                ),
                timeout=5.5,
            )
            parsed = cls._parse_analyzer_json(raw_json)
            if not parsed or not isinstance(parsed.get("intent"), str):
                return cls._build_rule_intent_result(msg_clean, session, analysis_mode="rule_fallback")

            raw_intent = parsed["intent"].strip().upper()
            valid_projects = {"DQA", "DHS", "SCOUTER", "BDA"}
            llm_projects = [
                str(p).strip().upper()
                for p in (parsed.get("target_projects") or [])
                if str(p).strip().upper() in valid_projects
            ]
            # 메시지에 명시된 과제 태그는 누락되지 않도록 우선 보존
            target_projects: List[str] = list(explicit_projects)
            for lp in llm_projects:
                if lp not in target_projects:
                    target_projects.append(lp)

            raw_llm_kws = parsed.get("search_keywords") or []
            if isinstance(raw_llm_kws, str):
                raw_llm_kws = [x.strip() for x in raw_llm_kws.split(",") if x.strip()]
            clean_kws: List[str] = []
            for k in raw_llm_kws:
                ks = str(k).strip()
                if len(ks) >= 2 and ks not in SEARCH_STOP_WORDS and ks.upper() not in valid_projects and ks not in clean_kws:
                    clean_kws.append(ks)
            for rk in extract_search_keywords(msg_clean):
                # LLM이 이미 순수 검색어를 추출했다면, 영숫자 기술 식별자(예: nginx, CVE-..., BDP-...)만 보강하여 불필요한 한국어 잡음 유입 방지
                if (not clean_kws or re.search(r'[A-Za-z0-9._-]', rk)) and rk not in clean_kws:
                    clean_kws.append(rk)

            raw_sem_kws = parsed.get("semantic_queries") or []
            if isinstance(raw_sem_kws, str):
                raw_sem_kws = [x.strip() for x in raw_sem_kws.split(",") if x.strip()]
            semantic_queries: List[str] = []
            for sk in raw_sem_kws:
                sks = str(sk).strip()
                if len(sks) >= 2 and sks not in SEARCH_STOP_WORDS and sks not in semantic_queries:
                    semantic_queries.append(sks)
            for rule_sk in cls._expand_semantic_concepts(msg_clean, clean_kws):
                if rule_sk not in semantic_queries:
                    semantic_queries.append(rule_sk)

            resolved_query = str(parsed.get("resolved_query") or "").strip() or msg_clean
            user_goal = str(parsed.get("user_goal") or "").strip()
            answer_direction = str(parsed.get("answer_direction") or "").strip()
            raw_qtype = str(parsed.get("question_type") or "").strip().upper().split("(")[0].strip()
            valid_qtypes = {"OPERATIONAL_REQUEST", "STATUS_DIGEST", "TECH_INQUIRY", "PROCEDURE_GUIDE", "CONCEPT_COMPARISON"}
            question_type = raw_qtype if raw_qtype in valid_qtypes else cls._infer_question_type_rule(msg_clean)
            is_followup = bool(parsed.get("is_followup", False))
            reason = str(parsed.get("reason") or "").strip() or "LLM 전체 맥락 기반 질문 의도 분석 완료"

            # 명시적 작업계획서 생성/조회 안전 보정: LLM이 WORKPLAN_CREATE로 분류했을 때 충분성 평가 수행
            if raw_intent == "WORKPLAN_CREATE":
                session["pending_workplan_offer"] = False
                completeness = cls.evaluate_workplan_completeness(msg_clean, session)
                if completeness["level"] == "SUFFICIENT":
                    mapped_intent = "WORKPLAN_SUFFICIENT_CONTENT"
                elif completeness["level"] == "PARTIAL":
                    mapped_intent = "WORKPLAN_PARTIAL_CONTENT"
                else:
                    mapped_intent = "WORKPLAN_UNDERSPECIFIED"
                return {
                    "intent": mapped_intent,
                    "intent_label": cls.INTENT_LABELS.get(mapped_intent, mapped_intent),
                    "completeness": completeness,
                    "target_projects": target_projects,
                    "search_keywords": clean_kws[:6],
                    "semantic_queries": semantic_queries[:8],
                    "resolved_query": resolved_query,
                    "user_goal": user_goal,
                    "answer_direction": answer_direction,
                    "is_followup": is_followup,
                    "needs_internal_search": False,
                    "needs_google_search": False,
                    "reason": reason,
                    "analysis_mode": "llm_hybrid",
                }

            # AWAITING_INFO 상태에서 이메일 또는 필수 슬롯 입력 시 규칙 엔진 우선 존중
            if session.get("state") == "AWAITING_INFO" and cls.has_email(msg_clean):
                return cls._build_rule_intent_result(msg_clean, session, analysis_mode="rule_fast_path")

            allowed_intents = {
                "HISTORY_LIST",
                "ONBOARDING_GUIDE",
                "CONVERSATIONAL_ASSIST",
                "PRODUCT_GENERAL_QA",
                "HOWTO_TECH_QA",
            }
            mapped_intent = raw_intent if raw_intent in allowed_intents else "HOWTO_TECH_QA"

            # 새로운 Q&A/이력/대화 전환 시 이전 턴의 작업계획서 제안 플래그 정리
            session["pending_workplan_offer"] = False
            if mapped_intent in ("HOWTO_TECH_QA", "PRODUCT_GENERAL_QA"):
                completeness = cls.evaluate_workplan_completeness(msg_clean, session)
                if completeness["level"] in ("SUFFICIENT", "PARTIAL") and len(completeness.get("provided_items", [])) >= 2:
                    session["user_draft_text"] = msg_clean
                    session["pending_workplan_offer"] = True

            return {
                "intent": mapped_intent,
                "intent_label": cls.INTENT_LABELS.get(mapped_intent, mapped_intent),
                "question_type": question_type,
                "target_projects": target_projects,
                "search_keywords": clean_kws[:6],
                "semantic_queries": semantic_queries[:8],
                "resolved_query": resolved_query,
                "user_goal": user_goal,
                "answer_direction": answer_direction,
                "is_followup": is_followup,
                "needs_internal_search": mapped_intent not in ("CONVERSATIONAL_ASSIST",),
                "needs_google_search": bool(parsed.get("needs_web_search", mapped_intent == "PRODUCT_GENERAL_QA")),
                "reason": reason,
                "analysis_mode": "llm_hybrid",
            }
        except Exception as e:
            logger.debug("LLM 하이브리드 의도 분석 실패 (규칙 기반 폴백): %s", e)
            return cls._build_rule_intent_result(msg_clean, session, analysis_mode="rule_fallback")

    @staticmethod
    def build_contextual_query(session: Dict[str, Any], msg_clean: str) -> str:
        """
        이전 질문/답변에 이어서 명시적인 후속 질문(예: '그럼 DNS 설정은 어떻게 해?', '거기서 NAT IP는 뭐야?')을 할 때만,
        직전 대화의 핵심 주제어를 보조 컨텍스트로 결합합니다.
        새로운 기술 주제(예: 'brotli 보안취약점 조치 방법 알려줘요', 'nodejs 취약점 조치 어떻게 하나요?')는
        이전 대화 키워드(예: BigQuery 등)로 오염되지 않도록 독립 쿼리로 유지합니다.
        """
        prev_query = session.get("last_raw_qa_query") or session.get("last_qa_query") or session.get("task_topic") or ""
        if not prev_query or prev_query == msg_clean:
            return msg_clean

        followup_markers = [
            "그럼", "그러면", "거기서", "그때", "그럴", "이 경우", "이경우", "해당", "위에서", "방금",
            "여기서", "추가로", "그리고", "만약", "그 작업", "그건", "이건", "관련해서", "이어서", "아까"
        ]
        is_explicit_followup = any(m in msg_clean for m in followup_markers)
        curr_kws = extract_search_keywords(msg_clean)

        new_proj = detect_project_scope(msg_clean)
        old_proj = session.get("project_scope")
        if new_proj and old_proj and new_proj != old_proj:
            return msg_clean

        # 고유 기술/솔루션/취약점 키워드가 없고 일반 운영 단어 1개 이하로만 물어본 생략형 후속 질문인지 판별
        generic_followup_kws = {
            "권한", "역할", "설정", "방화벽", "포트", "롤백", "복구", "절차", "명령어", "스크립트",
            "비용", "영향", "시간", "일정", "담당자", "계정", "그룹", "적용", "확인", "테스트",
        }
        has_distinct_new_topic = any(
            k.lower() not in generic_followup_kws and (re.search(r'[a-zA-Z]{3,}', k) or "취약점" in k or "보안" in k)
            for k in curr_kws
        )

        if is_explicit_followup or (len(curr_kws) <= 1 and not has_distinct_new_topic):
            prev_domains = [m.group(0) for m in re.finditer(r'[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+', prev_query)]
            prev_kws = extract_search_keywords(prev_query)
            context_tokens = []
            for tok in prev_domains + prev_kws[:3]:
                if tok.lower() not in msg_clean.lower() and tok not in context_tokens:
                    context_tokens.append(tok)
            if context_tokens:
                # 현재 질문(msg_clean)을 최우선 앞단에 배치하여 핵심 키워드가 밀리지 않도록 보장
                return f"{msg_clean} {' '.join(context_tokens)}"

        return msg_clean

    @staticmethod
    def extract_outline_table_fields(markdown_text: str) -> Dict[str, str]:
        """Outline 작업계획서 마크다운 표에서 주요 필드(목적, 작업 환경, Project, 작업 절차, 복구 절차 등)를 추출합니다."""
        if not markdown_text:
            return {}

        def clean_cell(val: str) -> str:
            val = re.sub(r'<br\s*/?>', '\n', val, flags=re.I)
            val = val.replace("\\|", "|").replace("\\.", ".").replace("\\~", "~").replace("\xa0", " ")
            return val.strip()

        fields: Dict[str, str] = {}
        lines = [line.strip() for line in markdown_text.splitlines() if line.strip().startswith("|")]

        i = 0
        while i < len(lines):
            raw_inner = lines[i].strip()
            if raw_inner.startswith("|"):
                raw_inner = raw_inner[1:]
            if raw_inner.endswith("|") and not raw_inner.endswith("\\|"):
                raw_inner = raw_inner[:-1]

            cells = [clean_cell(c) for c in re.split(r'(?<!\\)\|', raw_inner)]
            cells = [c for c in cells if c != "" and not re.match(r'^[-:]+$', c)]

            if len(cells) == 1 and cells[0] in ("요청 내용", "작업 계획", "요청 개요"):
                if cells[0] == "요청 내용" and i + 1 < len(lines):
                    next_inner = lines[i + 1].strip().strip("|")
                    next_cells = [clean_cell(c) for c in re.split(r'(?<!\\)\|', next_inner) if clean_cell(c)]
                    if next_cells:
                        fields["요청 내용"] = next_cells[0]
                        i += 2
                        continue
            elif len(cells) == 2:
                fields[cells[0]] = cells[1]
            elif len(cells) == 3:
                fields[cells[0]] = f"{cells[1]} | {cells[2]}"
            elif len(cells) >= 4:
                fields[cells[0]] = cells[1]
                fields[cells[2]] = cells[3]
            i += 1

        return fields

    @classmethod
    def parse_user_workplan_spec(cls, text: str, fallback_project: Optional[str] = None) -> Dict[str, str]:
        """
        사용자가 입력한 작업계획서 요청/초안/슬롯 응답 텍스트에서
        표준 작업계획서(Excel)의 각 항목(프로젝트, 작업명, 작업대상, 작업일시, 사전작업, 작업절차, 롤백계획 등)을 구조화하여 추출합니다.
        """
        lines = [ln.strip() for ln in text.splitlines()]
        non_empty = [ln for ln in lines if ln]

        # 1. 프로젝트 ID 및 과제명(DQA/SCOUTER/DHS/BDA) 추출
        proj_match = re.search(r'(?:프로젝트|Project(?:\(Account\))?)[^\S\r\n]*[:\t|][^\S\r\n]*([a-zA-Z0-9_-]{3,})', text, re.I)
        inferred_gcp_proj = infer_gcp_project_from_text(text)
        scope_tag = detect_project_scope(text) or detect_project_scope(fallback_project or "")

        if proj_match and proj_match.group(1).strip() not in ("항목", "내용", "명", "ID"):
            extracted_project = proj_match.group(1).strip()
        elif inferred_gcp_proj:
            extracted_project = inferred_gcp_proj
        elif fallback_project and fallback_project.upper() not in ("DQA", "SCOUTER", "DHS", "BDA"):
            extracted_project = fallback_project
        elif scope_tag == "DQA":
            extracted_project = "bigdata-dqa-service" if "service" in text.lower() else "sec-dqa-host-stg"
        else:
            extracted_project = fallback_project or "GCP-Common"

        header_tag = scope_tag or extracted_project

        # 2. 구체적 리소스/인스턴스 식별자 추출 (예: dqa-p-service-ce-web-an3a-001)
        vm_matches = re.findall(r'\b((?:dqa|sa|scouter|dhs)-[psd]-[a-z0-9-]+-[a-z0-9-]+)\b', text, re.I)
        unique_vms: List[str] = []
        for v in vm_matches:
            if v not in unique_vms:
                unique_vms.append(v)

        # 3. 작업명(title) 및 작업 내용 요약 추출
        title_match = re.search(r'(?:작업명|작업\s*제목|제목)[^\S\r\n]*[:\t|][^\S\r\n]*([^\n\r|]+)', text)
        action_slot_match = re.search(r'^(?:작업|작업\s*내용|변경\s*내용)[^\S\r\n]*[:\t|][^\S\r\n]*([^\n\r|]+)', text, re.M)

        def clean_conversational_title(raw_line: str) -> str:
            s = re.sub(r'^[#*\-\s]+', '', raw_line).strip()
            s = re.sub(
                r'\s*(?:하는|위한|관련)?\s*(?:사내\s*표준\s*)?(?:작업\s*계획서|계획서|엑셀)(?:를|을)?\s*(?:작성해\s*줘요?|작성해\s*주세요|만들어\s*줘요?|생성해\s*줘요?|작성|생성).*$',
                '',
                s,
                flags=re.I
            ).strip()
            s = re.sub(r'(?:을|를)\s*변경$', ' 변경 작업', s).strip()
            if s and not s.endswith(("작업", "요청", "건", "변경", "설정", "증설", "구축", "이관")):
                s = f"{s} 작업"
            return s

        headline = ""
        for ln in non_empty[:4]:
            if any(k in ln for k in ["아래 내용", "바탕으로"]) and len(ln) < 50:
                continue
            if re.match(r'^(?:대상|프로젝트|작업일시|일시)[^\S\r\n]*[:\t|]', ln):
                continue
            cleaned_ln = clean_conversational_title(ln)
            if cleaned_ln:
                headline = cleaned_ln
                break

        if title_match:
            raw_title = clean_conversational_title(title_match.group(1).strip())
            title = f"[{header_tag}] {raw_title}"
        elif headline:
            title = f"[{header_tag}] {headline}" if not headline.startswith("[") else headline
        elif action_slot_match:
            act_str = clean_conversational_title(action_slot_match.group(1).strip())
            vm_prefix = f"{unique_vms[0]} " if unique_vms else ""
            title = f"[{header_tag}] {vm_prefix}{act_str}"
        else:
            title = f"[{header_tag}] 클라우드 인프라 작업계획서"

        # 4. 작업 대상(work_target) 추출 (단순 'DQA'나 프로젝트명이 실제 VM명을 덮어쓰지 않도록 보호)
        target_match = re.search(r'(?:Target|작업\s*대상|대상\s*인스턴스|대상\s*리소스|대상\s*서버|대상)[^\S\r\n]*[:\t|][^\S\r\n]*([^\n\r|]+)', text, re.I)
        raw_target_slot = target_match.group(1).strip() if target_match else ""

        if unique_vms:
            vm_str = ", ".join(unique_vms[:3])
            if any(k in text.lower() for k in ["nginx", "proxy", "프록시"]):
                work_target = f"{vm_str} (Nginx Proxy Server)"
            elif raw_target_slot and raw_target_slot.upper() not in ("DQA", "SCOUTER", "DHS", "BDA") and raw_target_slot not in vm_str:
                work_target = f"{vm_str} ({raw_target_slot})"
            else:
                work_target = vm_str
        elif raw_target_slot and raw_target_slot.upper() not in ("DQA", "SCOUTER", "DHS", "BDA"):
            work_target = raw_target_slot
        else:
            work_target = extracted_project

        source_matches = re.findall(r'(s-data-notebook-[a-zA-Z0-9-]+)', text)
        unique_sources = []
        for s in source_matches:
            if s != work_target and s not in unique_sources:
                unique_sources.append(s)
        if unique_sources:
            work_target = f"Target: {work_target} (Source: {', '.join(unique_sources[:5])})"

        # 5. 작업 일시(work_time) 정밀 추출 ('내일 14:00', '오늘 15시', '2026-10-28 14:00' 모두 지원)
        # 슬랙 메시지 타임스탬프(예: '[오후 7:31]', '[오전 10:15]')는 작업 예정 시각에서 제외
        text_without_slack_ts = re.sub(r'\[\s*(?:오전|오후|AM|PM)?\s*\d{1,2}\s*:\s*\d{2}\s*\]', ' ', text, flags=re.I)
        now = datetime.datetime.now()
        time_hm_match = re.search(r'(\d{1,2})\s*:\s*(\d{2})|(\d{1,2})\s*시(?:\s*(\d{1,2})\s*분)?', text_without_slack_ts)
        if time_hm_match:
            hh = int(time_hm_match.group(1) or time_hm_match.group(3) or 14)
            mm = int(time_hm_match.group(2) or time_hm_match.group(4) or 0)
            time_part = f"{hh:02d}:{mm:02d} ~ {min(hh + 1, 23):02d}:{mm:02d}"
        else:
            time_part = "14:00 ~ 15:00"

        explicit_date_match = re.search(r'(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})', text)
        if explicit_date_match:
            y, m, d = int(explicit_date_match.group(1)), int(explicit_date_match.group(2)), int(explicit_date_match.group(3))
            work_time = f"{y:04d}/{m:02d}/{d:02d} {time_part}"
        elif "모레" in text:
            target_dt = now + datetime.timedelta(days=2)
            work_time = f"{target_dt.strftime('%Y/%m/%d')} {time_part}"
        elif "오늘" in text or "금일" in text:
            work_time = f"{now.strftime('%Y/%m/%d')} {time_part}"
        else:
            target_dt = now + datetime.timedelta(days=1)
            work_time = f"{target_dt.strftime('%Y/%m/%d')} {time_part}"

        # 6. 섹션별 본문 분리 (상세 런북을 직접 붙여넣은 경우에만 버킷 분리 사용)
        overview_lines = []
        pre_work_lines = []
        work_step_lines = []
        schedule_lines = []
        rollback_lines = []
        impact_lines = []

        current_bucket = "overview"
        for ln in non_empty:
            if any(k in ln for k in ["아래 내용을 바탕으로", "작업 계획서 작성해줘", "작업계획서 작성해줘"]):
                continue
            low = ln.lower()
            if re.match(r'^(?:\d+\.\s*)?(?:개요|작업\s*범위)', ln) or "source → target" in low:
                current_bucket = "overview"
            elif re.match(r'^(?:단계\s*[12]|3\.\s*단계별|사전\s*(?:조사|준비|작업|점검))', ln):
                current_bucket = "pre_work"
            elif re.match(r'^(?:단계\s*[3456]|데이터\s*이관|이관\s*후|검증|전환\s*및\s*정리|작업\s*절차|실행\s*절차)', ln):
                current_bucket = "work_steps"
            elif re.match(r'^(?:\d+\.\s*)?일정', ln):
                current_bucket = "schedule"
            elif re.match(r'^(?:\d+\.\s*)?(?:리스크|위험|영향)', ln):
                current_bucket = "impact"
            elif re.match(r'^(?:\d+\.\s*)?(?:롤백|원복|예외처리|복구|[78]\.\s*확인)', ln):
                current_bucket = "rollback"

            if current_bucket == "overview":
                overview_lines.append(ln)
            elif current_bucket == "pre_work":
                pre_work_lines.append(ln)
            elif current_bucket == "work_steps":
                work_step_lines.append(ln)
            elif current_bucket == "schedule":
                schedule_lines.append(ln)
            elif current_bucket == "impact":
                impact_lines.append(ln)
                rollback_lines.append(ln)
            elif current_bucket == "rollback":
                rollback_lines.append(ln)

        if schedule_lines:
            sched_str = " / ".join([s.replace("\t", ": ") for s in schedule_lines[1:5] if s not in ("일정\t작업", "일정 작업")])
            if sched_str:
                work_time = sched_str

        request_detail = "\n".join(overview_lines).strip() or text[:600].strip()
        pre_work = "\n".join(pre_work_lines).strip()
        work_steps = "\n".join(work_step_lines).strip()
        rollback_plan = "\n".join(rollback_lines).strip()

        if impact_lines:
            impact_summary = " / ".join([s.replace("\t", " → ") for s in impact_lines[1:4] if "리스크" not in s])
            impact = f"영향 범위 : 이관 시간대 대상 리소스 쓰기 중단 (타 서비스 무중단) / 대응 : {impact_summary[:140]}"
        else:
            impact = "영향 범위 : 무중단(Graceful Reload / 기존 세션 유지) / 복구 방안 : 이슈 발생 시 사전 백업본으로 즉시 원복"

        env_cloud = "AWS" if "aws" in text.lower() and "gcp" not in text.lower() else "GCP"
        short_target = re.sub(r'[^a-zA-Z0-9가-힣_-]', '_', unique_vms[0] if unique_vms else extracted_project)[:30]

        user_provided_steps = bool(
            work_steps
            and work_steps != text.strip()
            and len(work_step_lines) >= 4
            and any(m in work_steps for m in ["단계", "Step", "gsutil", "gcloud", "systemctl", "nginx -t"])
        )

        base_spec = {
            "target_name": short_target,
            "title": title,
            "ticket_id": f"BDP - [{header_tag}] 발급예정",
            "requester": f"요청 담당자 ({header_tag})",
            "assignee": "클라우드운영파트 (DevOps 엔지니어)",
            "impact": impact,
            "request_detail": request_detail,
            "env_cloud": env_cloud,
            "project_account": extracted_project,
            "work_target": work_target,
            "work_time": work_time,
            "pre_work": pre_work,
            "work_steps": work_steps,
            "rollback_plan": rollback_plan,
            "_user_provided_steps": user_provided_steps,
        }

        # 만약 사용자가 이미 다단계 런북(pre_work + work_steps)을 직접 붙여넣지 않았다면,
        # 절대 사용자의 짧은 요청 문장을 그대로 work_steps에 넣지 않고 기술적 작업 절차를 즉시 합성합니다.
        if not user_provided_steps:
            base_spec = cls.synthesize_technical_workplan(text, base_spec, [], [])

        return base_spec

    @classmethod
    def synthesize_technical_workplan(
        cls,
        text: str,
        parsed_spec: Dict[str, Any],
        outline_docs: Optional[List[Dict[str, Any]]] = None,
        firestore_docs: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        사용자가 짧은 작업 요청이나 필수 슬롯 값(대상, 프로젝트, 작업, 일시)만 입력한 경우,
        검색된 Outline 과거 작업계획서(예: BDP-190997, BDP-188306 등)와
        Firestore 운영 히스토리를 결합하여 사내 표준 작업 절차(요청내용, 사전작업, 작업절차, 복구절차)를 생성합니다.
        """
        spec = dict(parsed_spec)
        outline_docs = outline_docs or []
        firestore_docs = firestore_docs or []

        # 이미 사용자가 상세 다단계 런북(단계 1~6 등)을 직접 붙여넣은 경우는 원문 보존
        if spec.get("_user_provided_steps"):
            return spec

        text_lower = text.lower()
        project_account = spec.get("project_account") or "bigdata-dqa-service"
        scope_tag = detect_project_scope(text) or detect_project_scope(project_account) or "DQA"

        vm_matches = re.findall(r'\b((?:dqa|sa|scouter|dhs)-[psd]-[a-z0-9-]+-[a-z0-9-]+)\b', text, re.I)
        vm_name = vm_matches[0] if vm_matches else (
            spec.get("work_target", "").split()[0]
            if spec.get("work_target") and spec.get("work_target") != project_account
            else f"{scope_tag.lower()}-p-service-ce-web-an3a-001"
        )

        # 리전/존 추론 (an3a -> asia-northeast3-a, an3b -> asia-northeast3-b)
        if "-an3b" in vm_name.lower():
            zone = "asia-northeast3-b"
        elif "-an3c" in vm_name.lower():
            zone = "asia-northeast3-c"
        else:
            zone = "asia-northeast3-a"

        # 참조된 Outline 문서에서 작업계획서 표 필드(사전 작업, 작업 절차, 복구 절차, 요청자 등) 추출
        outline_ref_titles: List[str] = []
        outline_fields: Dict[str, str] = {}
        for od in outline_docs[:3]:
            t = (od.get("title") or "").strip()
            if t:
                outline_ref_titles.append(t)
            extracted = cls.extract_outline_table_fields(od.get("content", ""))
            for k, v in extracted.items():
                if v and k not in outline_fields:
                    outline_fields[k] = v

        if outline_fields.get("Jira Ticket") and "발급예정" in spec.get("ticket_id", ""):
            spec["ticket_id"] = outline_fields["Jira Ticket"]
        if outline_fields.get("요청자(확인자)") and "요청 담당자" in spec.get("requester", ""):
            spec["requester"] = outline_fields["요청자(확인자)"]
        if outline_fields.get("처리담당자"):
            spec["assignee"] = outline_fields["처리담당자"]

        ref_doc_summary = (
            f" (참조 사내 문서: {', '.join(outline_ref_titles[:2])})"
            if outline_ref_titles
            else ""
        )

        # 작업 예정일(YYYYMMDD) 추출 (백업 파일 접미사 proxy.conf.YYYYMMDD 등에 활용)
        wt_str = spec.get("work_time", "")
        wt_date_m = re.search(r'(\d{4})[-/.](\d{2})[-/.](\d{2})', wt_str)
        if wt_date_m:
            date_compact = f"{wt_date_m.group(1)}{wt_date_m.group(2)}{wt_date_m.group(3)}"
        else:
            date_compact = datetime.datetime.now().strftime("%Y%m%d")

        # Case 1: Nginx / Proxy 서버 설정 변경 (Outline BDP-190997, BDP-188306 표준 절차 반영)
        if any(k in text_lower for k in ["nginx", "proxy", "프록시", "timeout", "타임아웃", "egress", "ce-web"]):
            sec_match = re.search(r'(\d+)\s*(?:초|s|sec)', text_lower)
            timeout_sec = sec_match.group(1) if sec_match else "180"

            if "timeout" in text_lower or "타임아웃" in text_lower or sec_match:
                spec["title"] = outline_fields.get("목적") or "nginx proxy 설정"
                spec["work_target"] = vm_name
                spec["impact"] = outline_fields.get("영향범위 및 복구 방안") or (
                    "영향 범위 : None\n복구 방안 : nginx 설정 원복"
                )
                if outline_fields.get("요청 내용") and f"{timeout_sec}" in outline_fields.get("요청 내용", ""):
                    spec["request_detail"] = outline_fields["요청 내용"]
                else:
                    spec["request_detail"] = (
                        f"안녕하세요.\n\n"
                        f"외부/내부 연동 데이터를 가져오는데 시간이 소요되어 데이터 처리를 위해\n"
                        f"프록시 ({vm_name}) nginx 의 timeout {timeout_sec}초로 변경하고자 합니다.\n"
                        f"설정 부탁드립니다.\n\n"
                        f"감사합니다."
                    )
                spec["pre_work"] = outline_fields.get("사전 작업") or "사전 테스트 및 선행 작업 확인 필요시 작성합니다."
                spec["work_steps"] = (
                    f"1. nginx conf 수정\n"
                    f"{vm_name} 접속\n"
                    f"cd /etc/nginx/conf.d/\n"
                    f"sudo cp proxy.conf proxy.conf.{date_compact}\n"
                    f"sudo vi proxy.conf\n"
                    f"proxy_connect_read_timeout 120s -> {timeout_sec}s 으로 수정 -> 저장\n"
                    f"sudo nginx -t -> 문법 검사\n"
                    f"sudo systemctl reload nginx -> reload 반영\n"
                    f"sudo nginx -T 2>&1 | grep -i \"proxy_connect_read_timeout\" -> {timeout_sec}s 으로 변경 확인"
                )
                spec["rollback_plan"] = (
                    f"1. proxy.conf.{date_compact} 백업 파일로 원복 및 reload"
                )
                return spec

            # 일반 프록시 egress / 도메인 허용 작업인 경우 (Outline BDP-188423, BDP-188306 양식 반영)
            spec["request_detail"] = outline_fields.get("요청 내용") or (
                f"1. 작업 배경 및 목적 : {scope_tag} 환경({project_account}) 프록시 서버({vm_name}) 설정 변경 및 외부/내부 연동 정책 반영{ref_doc_summary}\n"
                f"2. 작업 대상 : {vm_name} (Project: {project_account}, Zone: {zone})\n"
                f"3. 요청 상세 : {text.strip()}"
            )
            spec["pre_work"] = outline_fields.get("사전 작업") or "사전 테스트 및 선행 작업 확인 필요시 작성합니다."
            spec["work_steps"] = outline_fields.get("작업 절차") or (
                f"1. nginx conf 수정\n"
                f"{vm_name} 접속\n"
                f"cd /etc/nginx/conf.d/\n"
                f"sudo cp proxy.conf proxy.conf.{date_compact}\n"
                f"sudo vi proxy.conf\n"
                f"sudo nginx -t -> 문법 검사\n"
                f"sudo systemctl reload nginx -> reload 반영"
            )
            spec["rollback_plan"] = outline_fields.get("복구 절차") or outline_fields.get("롤백 계획") or (
                f"1. proxy.conf.{date_compact} 백업 파일로 원복 및 reload"
            )
            return spec

        # Case 1-B: BigQuery 데이터셋 / 프로젝트 IAM 권한 부여 (예: sec-dqa-analytics-dev.dqa_service_logs roles/bigquery.jobUser + roles/bigquery.dataViewer)
        if any(k in text_lower for k in ["bigquery", "bq", "데이터셋", "dataset", "jobuser", "dataviewer"]):
            ds_match = re.search(r'\b([a-z0-9]+_[a-z0-9_]+)\b', text_lower)
            dataset_name = ds_match.group(1) if ds_match else "dqa_service_logs"
            roles_found = re.findall(r'(roles/[a-zA-Z0-9._-]+)', text)
            roles_str = ", ".join(dict.fromkeys(roles_found)) if roles_found else "roles/bigquery.jobUser, roles/bigquery.dataViewer"
            principal_hint = "Grafana PRD 서비스 계정(sa-service-grafana@...)" if "grafana" in text_lower else "요청 대상 서비스 계정 / 그룹"

            spec["title"] = f"[{scope_tag}] {project_account} ({dataset_name}) BigQuery 접근 권한 부여"
            spec["work_target"] = f"{project_account}.{dataset_name} ({roles_str})"
            spec["impact"] = (
                "영향 범위 : None (신규 읽기/쿼리 IAM 권한 부여 작업으로 기존 운영 워크로드 무중단)\n"
                "복구 방안 : 이슈 발생 시 부여한 프로젝트/데이터셋 IAM 바인딩 즉시 회수"
            )
            spec["request_detail"] = (
                f"1. 작업 배경 및 목적 : {project_account} 프로젝트 내 {dataset_name} 데이터셋 조회/쿼리를 위한 IAM 권한 부여{ref_doc_summary}\n"
                f"2. 권한 부여 대상(Principal) : {principal_hint}\n"
                f"3. 대상 리소스 및 필요 권한 :\n"
                f"   - 대상 프로젝트/데이터셋 : {project_account} / {dataset_name}\n"
                f"   - 부여 권한(Roles) : {roles_str}"
            )
            spec["pre_work"] = (
                f"1. 대상 프로젝트({project_account}) 및 데이터셋({dataset_name}) 현행 IAM 정책 백업 및 사전 확인\n"
                f"   $ gcloud projects get-iam-policy {project_account} --format=json > iam_{project_account}_{date_compact}.json\n"
                f"   $ bq show --format=prettyjson {project_account}:{dataset_name} > bq_{dataset_name}_{date_compact}.json\n"
                f"2. 프로젝트 간 교차 접근 시 VPC-SC(서비스 제어) 경계 분리 여부 및 대상 서비스 계정({principal_hint}) 식별자 확인"
            )
            spec["work_steps"] = (
                f"1. 쿼리 Job 실행을 위한 프로젝트 레벨 권한(roles/bigquery.jobUser) 부여\n"
                f"   $ gcloud projects add-iam-policy-binding {project_account} \\\n"
                f"       --member=\"serviceAccount:<TARGET_SERVICE_ACCOUNT>\" \\\n"
                f"       --role=\"roles/bigquery.jobUser\"\n"
                f"2. 대상 데이터셋({project_account}:{dataset_name}) 조회 권한(roles/bigquery.dataViewer) 부여\n"
                f"   - GCP 콘솔 > BigQuery > {project_account} > {dataset_name} > [공유(권한)] > 주체 추가 (<TARGET_SERVICE_ACCOUNT>) > 역할: BigQuery 데이터 뷰어(roles/bigquery.dataViewer) 저장\n"
                f"   - 또는 CLI 반영 후 정책 확인:\n"
                f"   $ bq show --format=prettyjson {project_account}:{dataset_name}\n"
                f"3. 연동 클라이언트(Grafana BigQuery Datasource 등)에서 교차 프로젝트 쿼리 조회 정상 동작 검증 (Processing Location: asia-northeast3 확인)"
            )
            spec["rollback_plan"] = (
                f"1. 이슈 발생 시 사전 백업한 IAM/Dataset ACL 정책 파일(iam_{project_account}_{date_compact}.json, bq_{dataset_name}_{date_compact}.json) 기반으로 추가한 권한 바인딩 즉시 제거\n"
                f"   $ gcloud projects remove-iam-policy-binding {project_account} \\\n"
                f"       --member=\"serviceAccount:<TARGET_SERVICE_ACCOUNT>\" \\\n"
                f"       --role=\"roles/bigquery.jobUser\""
            )
            return spec

        # Case 2: Outline에서 검색된 유사 작업계획서의 표(사전 작업 / 작업 절차 / 복구 절차)가 존재하는 경우 적극 활용
        if outline_fields.get("작업 절차"):
            spec["request_detail"] = outline_fields.get("요청 내용") or (
                f"1. 작업 배경 및 목적 : {outline_fields.get('목적') or title if (title := spec.get('title')) else text.strip()}{ref_doc_summary}\n"
                f"2. 대상 프로젝트 / 리소스 : {project_account} / {spec.get('work_target')}\n"
                f"3. 상세 요청 내용 :\n{text.strip()}"
            )
            if outline_fields.get("영향범위 및 복구 방안"):
                spec["impact"] = outline_fields["영향범위 및 복구 방안"]
            spec["pre_work"] = outline_fields.get("사전 작업") or "사전 테스트 및 선행 작업 확인 필요시 작성합니다."
            spec["work_steps"] = outline_fields["작업 절차"]
            spec["rollback_plan"] = outline_fields.get("복구 절차") or outline_fields.get("롤백 계획") or (
                "1. 작업 후 이상 징후 발생 시 사전 백업 설정을 기반으로 즉시 변경 전 상태로 원복 수행"
            )
            return spec

        # Case 3: 일반 GCE VM / GCP 인프라 설정 변경 기본 템플릿 (절대 사용자 입력 원문을 그대로 복붙하지 않음)
        spec["request_detail"] = (
            f"1. 작업 배경 및 목적 : {spec.get('title')} 수행을 통한 서비스 안정성 확보{ref_doc_summary}\n"
            f"2. 작업 대상 환경 : GCP ({project_account}) / 대상 리소스: {spec.get('work_target')}\n"
            f"3. 요청 요약 : {text.strip()}"
        )
        spec["pre_work"] = (
            f"[단계 1] 작업 대상 리소스({spec.get('work_target')}) 현행 상태 및 설정 점검\n"
            f"1. GCP 콘솔 및 CLI를 통한 대상 리소스({spec.get('work_target')}) 현재 상태/구성 확인\n"
            f"   $ gcloud config set project {project_account}\n"
            f"[단계 2] 작업 전 설정/데이터 백업 수행\n"
            f"1. 변경 대상 리소스의 현재 설정값 export 백업 또는 스냅샷 생성"
        )
        spec["work_steps"] = (
            f"[단계 1] 대상 리소스({spec.get('work_target')}) 설정 변경 적용\n"
            f"1. 프로젝트({project_account}) 내 대상 리소스({spec.get('work_target')})에 요청된 변경사항 적용\n"
            f"[단계 2] 변경 사항 문법/정책 검증 및 서비스 반영\n"
            f"1. 설정 유효성 확인 후 서비스 반영(Reload/적용)\n"
            f"[단계 3] 사후 정상 동작 및 모니터링 검증\n"
            f"1. 변경 설정 정상 반영 여부 확인 및 애플리케이션/시스템 에러 로그 모니터링"
        )
        spec["rollback_plan"] = (
            f"[단계 1] 이상 발생 시 사전 백업본 기반 즉시 원복\n"
            f"1. 사전 백업해 둔 설정 파일 또는 스냅샷을 사용하여 변경 전 상태로 즉시 복원\n"
            f"2. 서비스 상태 재점검 및 정상 동작 최종 확인"
        )
        return spec
