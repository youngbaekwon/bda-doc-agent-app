import re
import datetime
from typing import Dict, Any, Optional, List
from ..outline_client import detect_project_scope, extract_search_keywords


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
        return (
            any(k in msg for k in ["목록", "리스트", "최근", "내역", "이력", "조회"])
            and not any(k in msg for k in ["작성", "만들어", "생성", "써줘", "바탕으로", "설명"])
        )

    @staticmethod
    def is_work_plan_request(msg: str) -> bool:
        """사용자가 명시적으로 작업계획서(엑셀) 작성/생성을 요청했는지 판별합니다."""
        has_plan_noun = any(k in msg for k in ["작업계획서", "작업 계획서", "계획서", "엑셀"])
        has_create_verb = any(k in msg for k in ["작성", "만들어", "생성", "써줘", "초안", "부탁", "바탕으로"])
        if has_plan_noun and has_create_verb:
            if msg.count("\n") < 3 and any(q in msg for q in ["필요없나요", "필요한가요", "어떤 정보", "무엇인가요", "뭔가요", "어떻게 작업"]):
                return False
            return True
        if any(k in msg for k in ["유사하게 작성", "비슷하게 작성", "참고해서 작성", "작업계획서 작성", "작업 계획서 작성"]):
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
        """작업 방법('어떻게 작업하는지 설명해줘'), 절차 문의, 제품 설명 또는 일반 자연어 질문인지 판별합니다."""
        if cls.is_work_plan_request(msg) or cls.has_detailed_workplan_spec(msg):
            return False

        question_markers = [
            "?", "어떻게", "방법", "절차", "설명해줘", "설명해주세요", "설명해", "알려줘", "알려주세요",
            "알려", "필요없나요", "필요한가요", "필요한지", "필요해", "뭔가요", "무엇인가요", "무엇인지",
            "인가요", "건가요", "나요", "까요", "할까요", "될까요", "맞나요", "있나요", "없나요",
            "왜", "차이", "뭐야", "뭔지", "어떤 정보", "해야되는지", "해야되나요", "해야하나요", "하는지",
            "에러", "오류", "안되는데", "안됩니다", "연결이 안", "이유", "원인", "가이드"
        ]
        return any(m in msg for m in question_markers)

    @staticmethod
    def has_email(msg: str) -> bool:
        return bool(re.search(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+', msg))

    @staticmethod
    def is_conversational_or_transform_request(msg: str) -> bool:
        """
        외부 위키/구글 검색 없이 현재 대화 맥락을 요약·변환·검토하거나 일상/메타 대화를 요청하는 경우인지 판별합니다.
        (예: '위 내용을 표로 정리해줘', '슬랙 공지문 양식으로 바꿔줘', '이 스크립트 검토해줘', '안녕 너는 뭘 할 수 있어?')
        """
        meta_markers = [
            "요약해", "정리해", "번역해", "공지문", "메일 양식", "슬랙 공지", "표로 만", "표로 정",
            "검토해", "리뷰해", "다듬어", "바꿔줘", "수정해줘", "줄여줘", "늘려줘",
            "안녕", "누구야", "뭘 할 수", "어떤 기능", "도와줄 수"
        ]
        if any(m in msg for m in meta_markers) and not any(p in msg for p in ["작업계획서", "작업 계획서", "엑셀"]):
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
            or (session and session.get("project_scope"))
            or re.search(r'(?:프로젝트|Project|과제)[^\S\r\n]*[:\t|]?[^\S\r\n]*([a-zA-Z0-9_-]{3,})', combined_text, re.I)
            or re.search(r'\b[a-z0-9]+-(?:stg|prd|dev|prod|common|host|an3[ab])\b', combined_text, re.I)
        )
        if has_project:
            provided.append("대상 프로젝트/과제")
        else:
            missing.append("대상 GCP/클라우드 프로젝트 ID (예: `analytics-stg`, `sec-dqa-host-stg` 등)")

        has_target = bool(
            cls.has_email(combined_text)
            or slots.get("user_email")
            or slots.get("group_name")
            or re.search(r'(?:Target|작업\s*대상|대상\s*리소스|대상\s*인스턴스|버킷|데이터셋|테이블|노트북|그룹|계정)[^\S\r\n]*[:\t|]?[^\S\r\n]*([^\n\r]+)', combined_text, re.I)
            or re.search(r'(?:s-data-notebook|gs://|bigquery|cloud\s*run|gke|iam)', combined_text, re.I)
        )
        if has_target:
            provided.append("작업 대상 리소스/계정")
        else:
            missing.append("구체적인 작업 대상 리소스명 또는 계정/그룹명 (예: 대상 인스턴스명, 버킷명, IAM 그룹/이메일 등)")

        spec_markers = [
            "단계", "절차", "사전", "이관", "검증", "롤백", "복구", "명령어", "gsutil", "gcloud", "bq ",
            "권한", "역할", "role", "viewer", "editor", "admin", "member", "매핑", "변경", "증설", "생성", "삭제"
        ]
        marker_hits = sum(1 for m in spec_markers if m in combined_text.lower())
        non_empty_lines = [ln.strip() for ln in stripped_body.splitlines() if ln.strip()]

        has_action_detail = bool(
            len(non_empty_lines) >= 4
            or marker_hits >= 2
            or slots.get("role")
            or (cls.has_email(combined_text) and slots.get("group_name"))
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
        eval_res = cls.evaluate_workplan_completeness(msg, session)
        if eval_res["level"] == "SUFFICIENT":
            if not cls.is_work_plan_request(msg) and msg.count("\n") < 3 and not cls.has_email(msg):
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

        is_plan_req = cls.is_work_plan_request(msg_clean)
        completeness = cls.evaluate_workplan_completeness(msg_clean, session)

        # 1. 작업계획서(Excel) 작성/수정/재생성 액션인 경우 (충분성에 따라 3단계 동적 처리)
        if is_plan_req or (completeness["level"] == "SUFFICIENT" and msg_clean.count("\n") >= 3):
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

        # 3. 열린 자연어 어시스턴트 라우팅 (질문 유형을 제한하지 않고 지식 소스 필요 여부만 동적 태깅)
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

    @staticmethod
    def build_contextual_query(session: Dict[str, Any], msg_clean: str) -> str:
        """
        이전 질문/답변에 이어서 후속 질문(예: '그럼 DNS 설정은 어떻게 해?', '거기서 NAT IP는 뭐야?')을 할 때,
        직전 대화의 핵심 주제어(도메인, 클라우드 서비스명 등)를 결합하여 검색 정확도를 유지합니다.
        """
        prev_query = session.get("last_qa_query") or session.get("task_topic") or ""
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

        if is_explicit_followup or len(curr_kws) <= 3:
            prev_domains = [m.group(0) for m in re.finditer(r'[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+', prev_query)]
            prev_kws = extract_search_keywords(prev_query)
            context_tokens = []
            for tok in prev_domains + prev_kws[:4]:
                if tok.lower() not in msg_clean.lower() and tok not in context_tokens:
                    context_tokens.append(tok)
            if context_tokens:
                return f"{' '.join(context_tokens)} {msg_clean}"

        return msg_clean

    @staticmethod
    def extract_outline_table_fields(markdown_text: str) -> Dict[str, str]:
        """Outline 작업계획서 마크다운 표에서 주요 필드(목적, 작업 환경, Project, 작업 절차 등)를 추출합니다."""
        if not markdown_text:
            return {}

        def clean_cell(val: str) -> str:
            val = re.sub(r'<br\s*/?>', '\n', val, flags=re.I)
            val = val.replace("\\.", ".").replace("\\~", "~").replace("\xa0", " ")
            return val.strip()

        fields: Dict[str, str] = {}
        lines = [line.strip() for line in markdown_text.splitlines() if line.strip().startswith("|")]

        i = 0
        while i < len(lines):
            cells = [clean_cell(c) for c in lines[i].strip("|").split("|")]
            cells = [c for c in cells if c != "" and not re.match(r'^[-:]+$', c)]

            if len(cells) == 1 and cells[0] in ("요청 내용", "작업 계획", "요청 개요"):
                if cells[0] == "요청 내용" and i + 1 < len(lines):
                    next_cells = [clean_cell(c) for c in lines[i + 1].strip("|").split("|") if clean_cell(c)]
                    if next_cells:
                        fields["요청 내용"] = next_cells[0]
                        i += 2
                        continue
            elif len(cells) == 2:
                fields[cells[0]] = cells[1]
            elif len(cells) >= 4:
                fields[cells[0]] = cells[1]
                fields[cells[2]] = cells[3]
            i += 1

        return fields

    @staticmethod
    def parse_user_workplan_spec(text: str, fallback_project: Optional[str] = None) -> Dict[str, str]:
        """
        사용자가 직접 붙여넣은 상세 작업계획서 초안/명세 텍스트에서
        표준 작업계획서(Excel)의 각 항목(프로젝트, 작업명, 작업대상, 사전작업, 작업절차, 롤백계획 등)을 구조화하여 추출합니다.
        """
        lines = [ln.strip() for ln in text.splitlines()]
        non_empty = [ln for ln in lines if ln]

        # 1. 프로젝트 추출 (예: '프로젝트\tanalytics-stg' 또는 '프로젝트: analytics-stg')
        proj_match = re.search(r'(?:프로젝트|Project(?:\(Account\))?)[^\S\r\n]*[:\t|]?[^\S\r\n]*([a-zA-Z0-9_-]{3,})', text, re.I)
        extracted_project = proj_match.group(1).strip() if proj_match else (fallback_project or "GCP-Common")
        if extracted_project in ("항목", "내용", "명", "ID"):
            extracted_project = fallback_project or "GCP-Common"

        # 2. 작업명(title) 추출
        title_match = re.search(r'(?:작업명|작업\s*제목|제목)[^\S\r\n]*[:\t|][^\S\r\n]*([^\n\r|]+)', text)
        headline = ""
        for ln in non_empty[:4]:
            if any(k in ln for k in ["아래 내용", "바탕으로", "작성해줘", "만들어줘", "생성해줘"]) and len(ln) < 50:
                continue
            headline = re.sub(r'^[#*\-\s]+', '', ln).strip()
            break

        if title_match:
            raw_title = title_match.group(1).strip()
            if headline and headline not in raw_title and len(headline) < 40:
                title = f"[{extracted_project}] {headline} ({raw_title})"
            else:
                title = f"[{extracted_project}] {raw_title}"
        elif headline:
            title = f"[{extracted_project}] {headline}"
        else:
            title = f"[{extracted_project}] 클라우드 인프라 작업계획서"

        # 3. 작업 대상(Target) 추출
        target_match = re.search(r'(?:Target|작업\s*대상|대상\s*인스턴스|대상\s*리소스)[^\S\r\n]*[:\t|][^\S\r\n]*([^\n\r|]+)', text, re.I)
        work_target = target_match.group(1).strip() if target_match else extracted_project
        source_Matches = re.findall(r'(s-data-notebook-[a-zA-Z0-9-]+)', text)
        unique_sources = []
        for s in source_Matches:
            if s != work_target and s not in unique_sources:
                unique_sources.append(s)
        if unique_sources:
            work_target = f"Target: {work_target} (Source: {', '.join(unique_sources[:5])})"

        # 4. 섹션별 본문 분리 (개요/범위, 사전조사/준비, 본 작업/이관/검증, 일정, 리스크/롤백)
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

        request_detail = "\n".join(overview_lines).strip() or text[:600].strip()
        pre_work = "\n".join(pre_work_lines).strip()
        work_steps = "\n".join(work_step_lines).strip()
        rollback_plan = "\n".join(rollback_lines).strip()

        if not work_steps:
            work_steps = text.strip()
        if not pre_work:
            pre_work = "1. 작업 대상 리소스 현황/용량 확인 및 사전 백업(스냅샷/GCS) 수행\n2. 작업 시간대 공지 및 권한/환경 사전 점검"
        if not rollback_plan:
            rollback_plan = "1. 작업 또는 검증 중 이상 발생 시 사전 백업(스냅샷/원본 리소스)을 기반으로 즉시 원복 수행"

        if schedule_lines:
            work_time = " / ".join([s.replace("\t", ": ") for s in schedule_lines[1:5] if s not in ("일정\t작업", "일정 작업")])
            if not work_time:
                work_time = (datetime.datetime.now() + datetime.timedelta(days=1)).strftime("%Y/%m/%d 14:00 ~")
        else:
            dt_match = re.search(r'(\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:\s+\d{1,2}:\d{2})?)', text)
            work_time = dt_match.group(1) if dt_match else (datetime.datetime.now() + datetime.timedelta(days=1)).strftime("%Y/%m/%d 14:00 ~")

        if impact_lines:
            impact_summary = " / ".join([s.replace("\t", " → ") for s in impact_lines[1:4] if "리스크" not in s])
            impact = f"영향 범위 : 이관 시간대 대상 리소스 쓰기 중단 (타 서비스 무중단) / 대응 : {impact_summary[:140]}"
        else:
            impact = "영향 범위 : 작업 시간대 대상 리소스 일시 작업 제한 (원본 유지 및 백업 후 진행) / 복구 방안 : 이슈 발생 시 즉시 롤백"

        env_cloud = "AWS" if "aws" in text.lower() and "gcp" not in text.lower() else "GCP"
        short_target = re.sub(r'[^a-zA-Z0-9가-힣_-]', '_', extracted_project)[:30]

        return {
            "target_name": short_target,
            "title": title,
            "ticket_id": f"BDP - [{extracted_project}] 발급예정",
            "requester": f"요청 담당자 ({extracted_project})",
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
        }
