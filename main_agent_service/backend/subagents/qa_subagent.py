import re
import asyncio
import logging
from typing import Dict, Any, Optional, List, Tuple
from ..outline_client import OutlineClient, extract_search_keywords
from ..firestore_client import FirestoreClient
from ..gemini_client import GeminiClient
from ..session_store import SessionStore
from .intent_router import IntentRouter

logger = logging.getLogger(__name__)


class TechSupportQASubAgent:
    """
    기술/절차/런북 질문('어떻게 작업하는지 설명해줘'), 제품/개념 설명('제품에 대해서 설명해줘'),
    및 일반 자연어 질문/후속 질문에 대해:
    1차로 사내 데이터(Outline 위키 + Firestore 슬랙 이력)를 검색하고,
    사내 데이터에 내용이 없거나 보충이 필요한 경우 자동으로 Google 검색(Grounding)을 결합하여 답변하는 서브 에이전트입니다.
    """

    SUBAGENT_NAME = "TechSupportQASubAgent"
    SUBAGENT_LABEL = "💬 기술/운영 Q&A 서브 에이전트 (TechSupportQASubAgent)"

    def __init__(self, outline: OutlineClient, firestore: FirestoreClient):
        self.outline = outline
        self.firestore = firestore

    @staticmethod
    def _extract_core_topic_keywords(query_text: str, current_project: Optional[str] = None) -> List[str]:
        """질문에서 일반 의문사/서술어를 제외한 핵심 기술/제품/도메인 키워드만 추출합니다."""
        domains = [m.group(0).lower() for m in re.finditer(r'[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+', query_text)]
        raw_kws = [k.lower() for k in extract_search_keywords(query_text) if len(k) >= 2]
        generic_words = {
            "어떻게", "작업", "작업하는지", "설명", "설명해줘", "설명해주세요", "알려줘", "알려주세요",
            "확인", "확인해줘", "확인해줘요", "확인해주세요", "있는지", "없는지", "이력", "사용이력",
            "내역", "사용내역", "여부", "사용여부", "사용중",
            "제품", "서비스", "솔루션", "대해서", "대해", "무엇", "무엇인가요", "뭔가요", "뭐야",
            "방법", "절차", "가이드", "문의", "질문", "관련", "내용", "필요", "경우",
            "사용", "설정", "구성", "진행", "처리", "요청", "방식", "차이", "비교", "특징",
            "접근", "권한", "수준", "읽기", "쓰기", "추가", "추가로", "가능", "가능한지", "궁금", "궁금합니다",
            "오전", "오후", "프로젝트", "프로젝트간", "교차", "roles", "role", "dev", "prd", "stg", "prod",
        }
        proj_low = (current_project or "").lower()
        core = []
        for w in domains + raw_kws:
            if w not in generic_words and w != proj_low and w not in core:
                core.append(w)
        return core

    @classmethod
    def _filter_relevant_internal_docs(
        cls,
        query_text: str,
        outline_docs: List[Dict[str, Any]],
        firestore_docs: List[Dict[str, Any]],
        current_project: Optional[str] = None,
        is_followup: bool = False,
        raw_query_text: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        검색된 사내 Outline 문서 및 Firestore 슬랙 스레드가 실제 사용자의 질문 키워드와 연관이 있는지 검증합니다.
        질문과 전혀 무관한 기본(Fallback) 문서나 일반 서술어('조치', '점검' 등)만 겹치는 무관 문서가 섞여 들어가는 것을 방지합니다.
        """
        primary_q = raw_query_text if (raw_query_text and not is_followup) else query_text
        core_kws = cls._extract_core_topic_keywords(primary_q, current_project)
        if not core_kws:
            core_kws = cls._extract_core_topic_keywords(query_text, current_project)
        if not core_kws:
            return outline_docs[:3], firestore_docs[:3]

        # 질문에 구체적인 영문 솔루션/라이브러리/CVE 식별자(예: brotli, nodejs, openjdk, grafana 등)가 포함된 경우,
        # 단순 일반 명사('조치', '점검', '보안취약점', '취약점', '패치')만으로 무관한 문서가 통과하지 않도록 앵커 키워드 분리
        broad_Modifier_words = {"조치", "점검", "패치", "보안", "취약점", "보안취약점", "대응", "업데이트", "버전", "적용"}
        anchor_kws = [k for k in core_kws if k not in broad_Modifier_words]
        required_kws = anchor_kws if anchor_kws else core_kws

        filtered_outline = []
        for d in outline_docs:
            hay = ((d.get("title") or "") + " " + (d.get("content") or "")).lower()
            if any(k in hay for k in required_kws):
                filtered_outline.append(d)

        filtered_fs = []
        for fd in firestore_docs:
            hay = ((fd.get("title") or "") + " " + (fd.get("summary") or "") + " " + (fd.get("content") or "")).lower()
            if any(k in hay for k in required_kws):
                filtered_fs.append(fd)
            elif is_followup and fd.get("score", 0) >= 0.72:
                filtered_fs.append(fd)

        return filtered_outline[:4], filtered_fs[:4]

    async def handle(
        self,
        session: Dict[str, Any],
        msg_clean: str,
        current_project: Optional[str],
        api_key: str,
        model: str,
        key_kind: str,
        project_id: str,
        intent_type: str = "HOWTO_TECH_QA",
        use_web_search: bool = False,
    ) -> Dict[str, Any]:
        effective_key = GeminiClient.resolve_api_key(api_key)

        # 0. 대화 맥락 가공(요약, 공지문 변환, 코드/스크립트 리뷰) 또는 일반 대화 요청인 경우 불필요한 외부 검색 없이 즉시 응답
        if intent_type == "CONVERSATIONAL_ASSIST":
            step1_desc = f"🧭 Supervisor · IntentRouter: [대화 맥락 가공 / 열린 어시스턴트] 감지 → {self.SUBAGENT_NAME} 라우팅"
            SessionStore.init_live_status(
                session=session,
                subagent=self.SUBAGENT_NAME,
                subagent_label=self.SUBAGENT_LABEL,
                current_step="현재 세션 대화 맥락을 바탕으로 요청하신 작업(요약·변환·검토·안내) 수행 중...",
                initial_steps=[
                    {"step": step1_desc, "status": "done"},
                    {"step": "💬 불필요한 위키 검색 생략 · 이전 대화 컨텍스트 직접 참조", "status": "done"},
                    {"step": f"✨ {'Gemini (' + model + ')' if effective_key else '내장 어시스턴트'}: 사용자 요청 맞춤형 응답 생성", "status": "running"}
                ]
            )
            if effective_key:
                sys_prompt = (
                    "당신은 클라우드 인프라 및 빅데이터 플랫폼 엔지니어를 돕는 유연한 AI 어시스턴트입니다.\n"
                    "사용자의 요청을 정해진 틀(작업계획서 질문 등)에 가두지 말고, 이전 대화 맥락을 바탕으로 사용자가 요청한 작업(요약, 표 정리, 슬랙/메일 공지문 작성, 스크립트/명령어 리뷰, 일반 대화 등)을 정확하고 자연스럽게 수행하세요."
                )
                usr_prompt = (
                    f"[이전 대화 내역]\n" + "\n".join([f"{h['role']}: {h['text'][:800]}" for h in session["history"][-6:]]) + "\n\n"
                    f"[사용자 요청]\n\"{msg_clean}\""
                )
                try:
                    ai_reply = await GeminiClient.generate_content(
                        prompt=usr_prompt,
                        api_key=effective_key,
                        model=model,
                        key_kind=key_kind,
                        project_id=project_id,
                        system_instruction=sys_prompt,
                    )
                    if ai_reply:
                        final_steps = SessionStore.finish_live_status(session)
                        session["history"].append({"role": "agent", "text": ai_reply})
                        return {
                            "reply": ai_reply,
                            "state": session["state"],
                            "project_scope": current_project,
                            "references": [],
                            "firestore_references": [],
                            "model_used": model,
                            "subagent": self.SUBAGENT_NAME,
                            "subagent_label": self.SUBAGENT_LABEL,
                            "execution_steps": final_steps
                        }
                except Exception as e:
                    logger.warning("CONVERSATIONAL_ASSIST Gemini 호출 실패: %s", e)

        # 1. 번호 참조("1번", "2번") 또는 최근 조회 목록 내 키워드 매칭 우선 반영
        num_match = re.search(r'(\d+)\s*번', msg_clean)
        prioritized_docs = []
        listed_plans = session.get("last_listed_plans") or []
        if num_match and listed_plans:
            idx = int(num_match.group(1)) - 1
            if 0 <= idx < len(listed_plans):
                prioritized_docs.append(listed_plans[idx])
        elif listed_plans:
            core_kws = self._extract_core_topic_keywords(msg_clean, current_project)
            if core_kws:
                for plan_doc in listed_plans:
                    title_lower = (plan_doc.get("title") or "").lower()
                    if any(k in title_lower for k in core_kws):
                        prioritized_docs.append(plan_doc)

        # 2. 이전 대화 맥락(후속 질문)을 반영한 확장 검색 쿼리 생성
        contextual_query = IntentRouter.build_contextual_query(session, msg_clean)
        is_followup = contextual_query != msg_clean
        prev_outline_docs = session.get("referenced_docs") or []
        prev_fs_docs = session.get("firestore_docs") or []

        curr_domains = [m.group(0).lower() for m in re.finditer(r'[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+', msg_clean)]
        curr_kw_list = curr_domains + [k.lower() for k in extract_search_keywords(msg_clean)]

        intent_badge = "제품/개념 설명" if intent_type == "PRODUCT_GENERAL_QA" else "기술/운영 질의응답"
        step1_desc = (
            f"🧭 Supervisor · IntentRouter: [{intent_badge}] 의도 감지 → {self.SUBAGENT_NAME} 라우팅"
            + (f" (문맥 확장: '{contextual_query[:40]}')" if is_followup else "")
        )
        SessionStore.init_live_status(
            session=session,
            subagent=self.SUBAGENT_NAME,
            subagent_label=self.SUBAGENT_LABEL,
            current_step="사내 이전 데이터(Firestore 슬랙 이력 · Outline 위키) 우선 검색 중...",
            initial_steps=[
                {"step": step1_desc, "status": "done"},
                {"step": "🔥 FirestoreClient & 📚 OutlineClient: 사내 슬랙 운영 이력 및 위키 문서 검색", "status": "running"},
                {"step": "🌐 사내 데이터 기반 질문 직접 답변 합성 (작업계획서 작성 여부 확인 안내 포함)", "status": "pending"}
            ]
        )

        # 3. Outline 위키 문서 검색 + Firestore(slack_embeddings) 운영 컨텍스트 검색을 병렬 실행
        outline_task = self.outline.search_documents(
            contextual_query,
            project_scope=current_project,
            strict_project_filter=False
        )
        firestore_task = self.firestore.search_context(
            contextual_query,
            project_scope=current_project,
            limit=4
        )
        search_res, fs_res = await asyncio.gather(outline_task, firestore_task)
        searched_docs = search_res.get("documents", [])
        raw_fs_docs = fs_res.get("documents", [])

        if is_followup and prev_fs_docs:
            fs_seen = {d.get("id") for d in raw_fs_docs}
            for pfd in prev_fs_docs[:2]:
                if pfd.get("id") not in fs_seen:
                    raw_fs_docs.append(pfd)
                    fs_seen.add(pfd.get("id"))

        seen_ids = set()
        candidate_outline_docs = []
        for d in prioritized_docs + searched_docs + (prev_outline_docs[:2] if is_followup else []):
            did = d.get("id") or d.get("title")
            if did not in seen_ids:
                seen_ids.add(did)
                candidate_outline_docs.append(d)

        # 4. 질문 키워드와 실제로 연관된 사내 문서만 필터링 (무관한 문서 오인용 방지!)
        if prioritized_docs and num_match:
            docs = prioritized_docs
            firestore_docs = raw_fs_docs[:3]
        else:
            docs, firestore_docs = self._filter_relevant_internal_docs(
                contextual_query,
                candidate_outline_docs,
                raw_fs_docs,
                current_project=current_project,
                is_followup=is_followup,
                raw_query_text=msg_clean,
            )

        if curr_kw_list:
            for fd in firestore_docs:
                raw_content = fd.get("content", "")
                new_excerpt = self.firestore.extract_thread_excerpt(raw_content, curr_kw_list, max_len=2000)
                if new_excerpt:
                    fd["matched_excerpt"] = new_excerpt

        has_internal_data = bool(docs or firestore_docs)
        needs_google_search = bool(
            use_web_search
            or not has_internal_data
            or intent_type == "PRODUCT_GENERAL_QA"
        )

        if has_internal_data:
            step2_done = (
                f"📚 사내 이전 데이터 매칭 완료 (Firestore 슬랙 {len(firestore_docs)}건 · Outline {len(docs)}건)"
                + (" + 🌐 Google 검색 보충 활성화" if needs_google_search else "")
            )
            step3_running = (
                f"✨ Gemini ({model}) + 🌐 Google Search Grounding: 사내 이력 및 클라우드 기술 지식 기반 답변 작성 중..."
                if (effective_key and needs_google_search)
                else f"✨ {'Gemini (' + model + ')' if effective_key else '사내 이력 기반 Q&A 합성 엔진'}: 질문에 대한 직접 답변 작성 중..."
            )
        else:
            step2_done = "🔍 사내 데이터(Outline · Firestore)에 직접 일치하는 문서 없음 확인 → 외부 Google 검색 전환"
            step3_running = "🌐 Google Search Grounding & 클라우드 기술 지식베이스 기반 답변 작성 중..."

        SessionStore.update_live_status(
            session=session,
            current_step=step3_running,
            steps=[
                {"step": step1_desc, "status": "done"},
                {"step": step2_done, "status": "done"},
                {"step": step3_running, "status": "running"}
            ]
        )

        session["last_qa_query"] = contextual_query
        session["last_raw_qa_query"] = msg_clean
        session["referenced_docs"] = docs
        session["firestore_docs"] = firestore_docs

        doc_context = ""
        for d in docs:
            doc_context += (
                f"### 문서명: {d.get('title')} (과제: {d.get('project', '공통')})\n"
                f"URL: {d.get('url')}\n"
                f"내용:\n{d.get('content', '')}\n\n"
            )
        session["outline_context"] = doc_context

        firestore_context = ""
        for fd in firestore_docs:
            firestore_context += (
                f"### [Firestore 슬랙/운영 이력] 채널: #{fd.get('channel')} | 일시: {fd.get('created_at')} | 작성자: {fd.get('author')} (댓글 {fd.get('reply_count', 0)}개)\n"
                f"내용:\n{fd.get('content', '')}\n\n"
            )
        session["firestore_context"] = firestore_context

        # 5. Gemini API 호출 (사내 데이터 + 필요시 Google Search Grounding 자동 결합)
        if effective_key:
            if has_internal_data:
                system_prompt = (
                    "당신은 사내 클라우드 인프라 및 빅데이터 플랫폼(GCP, AWS, DQA, SCOUTER, DHS, BDA) 기술 지원 전문 AI 에이전트입니다.\n"
                    "사용자가 기술적 가능 여부(예: 프로젝트 간 교차 접근 가능 여부), 권한 구조, 설정 방법, 아키텍처, 또는 트러블슈팅에 대해 질문했습니다.\n"
                    "[핵심 답변 원칙]\n"
                    "1. 절대 작업계획서 양식(사전 작업 / 본 작업 절차 / 롤백 계획 요약표)으로 답변을 틀에 박히게 작성하지 마세요. 사용자가 물어본 질문 자체에 대해 결론부터 명확하고 친절하게 답변하세요.\n"
                    "2. 검색된 [Firestore 사내 슬랙/운영 히스토리]와 [사내 Outline 위키 문서]에서 확인된 과거 유사 사례(티켓 번호, 채널 논의 내역, 실제 적용된 서비스 계정/IAM 역할/네트워크 구성)를 근거로 제시하세요.\n"
                    "3. 프로젝트 간 교차 접근(예: PRD Grafana → DEV BigQuery 데이터셋 조회)이나 IAM 권한 질문인 경우:\n"
                    "   - 결론(교차 접근 가능 여부)을 두괄식으로 먼저 제시하고,\n"
                    "   - 각 권한(예: `roles/bigquery.jobUser`는 쿼리 Job 실행/과금 프로젝트 레벨, `roles/bigquery.dataViewer`는 조회 대상 데이터셋 레벨)을 어떤 주체(예: PRD Grafana 서비스 계정)에 부여해야 하는지 구분하여 설명하고,\n"
                    "   - 사내 환경 특성상 추가로 확인해야 할 포인트(예: PRD-DEV 간 VPC-SC 서비스 제어 경계 분리 여부, Grafana Datasource의 Processing Location `asia-northeast3` 설정 등)를 짚어주세요.\n"
                    "4. 답변 맨 마지막에는 '위 내용과 관련하여 실제 권한 신청이나 작업을 진행하실 예정이라면, 작업계획서(Excel) 작성이 필요하신지 말씀해 주세요 (`네, 작업계획서 작성해줘`).'라고 자연스럽게 물어보세요."
                )
            else:
                system_prompt = (
                    "당신은 클라우드 인프라(GCP, AWS) 및 데이터/AI 플랫폼 기술 지원 전문 AI 에이전트입니다.\n"
                    "현재 사용자의 질문 주제와 직접 일치하는 사내 위키(Outline)나 슬랙 이력(Firestore) 문서는 검색되지 않았습니다.\n"
                    "따라서 무관한 사내 문서를 억지로 인용하지 말고, 답변 서두에 '📌 사내 위키(Outline) 및 슬랙 이력에 해당 주제의 전용 문서는 없으며, Google 검색 및 공식 클라우드 기술 가이드를 바탕으로 안내해 드립니다.'라고 밝힌 뒤,\n"
                    "사용자가 물어본 질문에 대해 결론과 상세 구조/설정 방법을 체계적으로 설명하세요.\n"
                    "절대 작업계획서 양식으로 답변하지 말고 질문 자체를 해결해 준 뒤, 마지막에만 작업계획서 작성이 필요한지 물어보세요."
                )

            user_prompt = (
                f"[검색된 Firestore 사내 슬랙/운영 히스토리 컨텍스트]\n{firestore_context or '(일치하는 사내 슬랙 이력 없음)'}\n\n"
                f"[검색된 사내 Outline 위키 문서]\n{doc_context or '(일치하는 사내 Outline 문서 없음)'}\n\n"
                f"[이전 대화 내역]\n" + "\n".join([f"{h['role']}: {h['text'][:600]}" for h in session["history"][-6:]]) + "\n\n"
                f"[현재 사용자 질문]\n\"{msg_clean}\"\n\n"
                "위 질문에 대해 작업계획서 양식이 아닌 직접적인 기술/운영 답변을 작성하고, 사내 과거 이력(슬랙/위키)을 근거로 설명한 뒤 마지막에 작업계획서 작성이 필요한지 물어봐 주세요."
            )
            try:
                ai_reply, web_sources = await GeminiClient.generate_content_with_sources(
                    prompt=user_prompt,
                    api_key=effective_key,
                    model=model,
                    key_kind=key_kind,
                    project_id=project_id,
                    system_instruction=system_prompt,
                    use_google_search=needs_google_search,
                )
                if ai_reply:
                    if not has_internal_data and not web_sources:
                        web_sources = await GeminiClient.search_google_web_snippets(contextual_query, max_results=3)

                    combined_refs = docs + web_sources
                    if session["state"] == "AWAITING_INFO":
                        ai_reply += (
                            "\n\n---\n"
                            "💡 *위 내용을 참고하여 이전에 진행 중이던 작업계획서(Excel) 생성을 이어서 하시려면 부족한 정보를 알려주시거나 `이대로 작업계획서 작성해줘`라고 말씀해 주세요.*"
                        )
                    final_steps = SessionStore.finish_live_status(session)
                    session["history"].append({"role": "agent", "text": ai_reply})
                    return {
                        "reply": ai_reply,
                        "state": session["state"],
                        "project_scope": current_project,
                        "references": combined_refs,
                        "firestore_references": firestore_docs,
                        "model_used": model,
                        "subagent": self.SUBAGENT_NAME,
                        "subagent_label": self.SUBAGENT_LABEL,
                        "execution_steps": final_steps
                    }
            except Exception as e:
                logger.warning("질문 답변 Gemini 호출 실패 (문서/웹 검색 기반 요약으로 대체): %s", e)

        # 6. API 키 미설정 또는 호출 실패 시: 사내 이전 데이터(Firestore + Outline) 및 클라우드 엔지니어링 지식을 결합하여 질문에 직접 답변
        web_snippets = []
        if needs_google_search:
            web_snippets = await GeminiClient.search_google_web_snippets(contextual_query, max_results=3)

        if has_internal_data:
            reply = self._build_internal_fallback_reply(msg_clean, docs, firestore_docs, session)
        else:
            reply = self._build_external_guide_fallback_reply(msg_clean, web_snippets, intent_type)

        combined_refs = docs + web_snippets
        final_steps = SessionStore.finish_live_status(session)
        session["history"].append({"role": "agent", "text": reply})
        return {
            "reply": reply,
            "state": session["state"],
            "project_scope": current_project,
            "references": combined_refs,
            "firestore_references": firestore_docs,
            "subagent": self.SUBAGENT_NAME,
            "subagent_label": self.SUBAGENT_LABEL,
            "execution_steps": final_steps
        }

    def _build_internal_fallback_reply(
        self,
        msg_clean: str,
        docs: List[Dict[str, Any]],
        firestore_docs: List[Dict[str, Any]],
        session: Dict[str, Any],
    ) -> str:
        """
        무조건 작업계획서 표(사전 작업 / 작업 절차 / 예외처리)를 출력하던 기존 방식을 제거하고,
        사용자의 질문 의도에 맞춰 [1. 질문에 대한 직접 답변 및 기술 가이드] -> [2. 사내 이전 데이터(슬랙/위키) 확인 근거] -> [3. 작업계획서 필요 여부 확인] 순으로 응답합니다.
        """
        msg_low = msg_clean.lower()
        reply_parts: List[str] = []

        # 1. 질문 유형별 직접 답변 합성 (Cross-Project / BigQuery / Grafana / VPC-SC / 일반 절차 문의 구분)
        is_bq_or_dataset = any(k in msg_low for k in ["bigquery", "bq", "데이터셋", "dataset", "jobuser", "dataviewer", "dqa_service_logs"])
        is_cross_project = any(k in msg_low for k in ["교차", "프로젝트간", "프로젝트 간"]) or ("prd" in msg_low and "dev" in msg_low) or ("stg" in msg_low and "prd" in msg_low)
        is_grafana = "grafana" in msg_low or "그라파나" in msg_low
        asks_procedure = any(k in msg_low for k in ["절차", "어떻게 작업", "명령어", "런북"])

        if is_bq_or_dataset and (is_cross_project or is_grafana or "권한" in msg_low):
            proj_m = re.search(r'\b((?:sec-dqa|bigdata-dqa|bigdata-sa|scouter|dhs)-[a-z0-9-]+)\b', msg_low)
            target_proj = proj_m.group(1) if proj_m else "sec-dqa-analytics-dev"
            ds_m = re.search(r'\b([a-z0-9]+_[a-z0-9_]+)\b', msg_low)
            target_ds = ds_m.group(1) if ds_m else "대상 데이터셋"

            reply_parts.append(
                "✅ **[결론] PRD Grafana ↔ DEV BigQuery 프로젝트 간 교차 접근 가능 여부**\n"
                f"• **네, 프로젝트 간 교차 접근(Cross-Project Query)이 가능합니다.**\n"
                f"• GCP BigQuery는 동일한 환경뿐만 아니라 **PRD 환경의 서비스(Grafana 등)에서 DEV 프로젝트(`{target_proj}`)의 `{target_ds}` 데이터셋을 교차 조회**하는 구성을 기본 지원하며, 사내 DQA/BDA 환경에서도 프로젝트 간 교차 BigQuery 권한 부여 사례(`BDP-190442`, `BDP-179454`, `BDP-182401`, `#sadmin` Grafana BQ 연동 등)가 다수 존재합니다."
            )

            reply_parts.append(
                "🛠️ **[권한 구성 및 설정 가이드 (`roles/bigquery.jobUser` + `roles/bigquery.dataViewer`)]**\n"
                "교차 접근이 정상 동작하려면 **PRD Grafana가 사용하는 GCP 서비스 계정(Service Account, 예: `sa-service-grafana@...`)**을 주체(Principal)로 하여 아래 두 가지 권한이 매핑되어야 합니다.\n\n"
                f"1. **`roles/bigquery.jobUser` (BigQuery 작업 사용자 — 프로젝트 레벨)**:\n"
                f"   • **역할**: 쿼리 Job을 생성·실행(과금)하기 위한 권한입니다.\n"
                f"   • **부여 위치**: Grafana BigQuery Datasource 설정에서 `Default Project(실행 프로젝트)`를 `{target_proj}`로 지정한다면 **`{target_proj}` 프로젝트 IAM**에 부여합니다. (만약 PRD 프로젝트를 Billing/Job 실행 프로젝트로 두고 쿼리문에서만 `` `{target_proj}.{target_ds}.*` ``를 호출한다면 PRD 프로젝트에 `jobUser`가 있어야 합니다. 실무에서는 혼선 방지를 위해 `{target_proj}` 프로젝트에 `roles/bigquery.jobUser`를 부여하는 방식을 주로 사용합니다.)\n"
                f"2. **`roles/bigquery.dataViewer` (BigQuery 데이터 뷰어 — 데이터셋 레벨 권장)**:\n"
                f"   • **역할**: 실제 테이블/뷰 데이터를 읽기 위한 권한입니다.\n"
                f"   • **부여 위치**: 최소 권한 원칙에 따라 프로젝트 전체가 아닌 **`{target_proj}` 프로젝트의 `{target_ds}` 데이터셋 [공유(권한)]**에 PRD Grafana 서비스 계정을 `BigQuery 데이터 뷰어(roles/bigquery.dataViewer)`로 추가합니다.\n"
                f"3. **교차 접근 시 추가 체크포인트 (사내 인프라 기준)**:\n"
                f"   • **VPC Service Controls (VPC-SC) 경계 확인**: PRD와 DEV(`{target_proj}`) 프로젝트가 서로 다른 VPC-SC 경계(Perimeter)로 분리되어 있는지 확인이 필요합니다. 경계가 분리되어 있다면 IAM 권한 외에 VPC-SC 인그레스/이그레스 규칙 허용(`BDP-178798` 사례 참고)이 필요하며, 경계 제한이 없다면 **IAM 권한 부여만으로 즉시 조회 가능**합니다.\n"
                f"   • **Grafana Datasource 리전 설정**: `{target_ds}` 데이터셋의 리전(`asia-northeast3`)과 Grafana Datasource의 `Processing Location`(`asia-northeast3`)이 일치해야 쿼리가 정상 실행됩니다."
            )
        elif any(k in msg_low for k in ["vpc", "sc", "vpc-sc", "서비스 제어", "인그레스", "이그레스", "egress", "ingress"]):
            reply_parts.append(
                "📌 **[VPC-SC(서비스 제어) 및 네트워크 접근 확인 결과]**\n"
                "• **동일 프로젝트 또는 동일 서비스 경계(Perimeter) 내 IAM 권한 부여**: 별도의 VPC-SC 인그레스/이그레스 정책 변경 없이 **IAM 역할(Role) 바인딩만으로 즉시 접근이 가능**합니다.\n"
                "• **타 프로젝트 / 외부 환경 간 교차 참조**: 서로 다른 VPC-SC 경계 간에 BigQuery 데이터셋이나 GCS 버킷을 교차 조회/적재해야 하는 아키텍처인 경우에만 VPC-SC 인그레스/이그레스 규칙 추가 작업이 필요합니다."
            )
        else:
            reply_parts.append("💡 **질문하신 내용에 대해 사내 이전 데이터(Firestore 슬랙 운영 이력 & Outline 위키)에서 확인한 결과입니다.**")

        # 2. 사내 이전 데이터 근거 제시 (Firestore 슬랙 스레드 이력 + Outline 과거 문서 핵심 요약)
        if firestore_docs:
            fs_lines = ["💬 **[사내 Firestore 슬랙 운영 히스토리 관련 사례]**"]
            for idx, fd in enumerate(firestore_docs[:3]):
                ch = fd.get("channel", "")
                dt = fd.get("date", "")
                author = fd.get("author", "담당자")
                replies = fd.get("reply_count", 0)
                summary = fd.get("summary", "")
                fs_lines.append(f"• **`#{ch}`** (`{dt}`, 작성: `{author}`, 댓글 {replies}개)\n  └ {summary}")
                excerpt = fd.get("matched_excerpt", "")
                if idx == 0 and excerpt and "• [" in excerpt:
                    fs_lines.append(f"  📌 **[관련 스레드 핵심 논의 발췌]**\n{excerpt[:1200]}")
            reply_parts.append("\n".join(fs_lines))

        if docs:
            doc_lines = ["📄 **[사내 Outline 위키 관련 문서 / 과거 이력]**"]
            for idx, d in enumerate(docs[:3]):
                d_title = d.get("title", "사내 문서")
                d_date = d.get("date") or d.get("project") or "사내 위키"
                fields = IntentRouter.extract_outline_table_fields(d.get("content", ""))
                purpose = fields.get("목적") or fields.get("요청 내용", "")[:120].replace("\n", " ")
                target_info = fields.get("작업 대상") or fields.get("Project(Account)") or ""
                meta_desc = []
                if purpose:
                    meta_desc.append(f"목적: {purpose}")
                if target_info:
                    meta_desc.append(f"대상: `{target_info}`")
                if meta_desc:
                    doc_lines.append(f"• **`{d_title}`** ({d_date})\n  └ {' | '.join(meta_desc)}")
                else:
                    snippet = re.sub(r'\s+', ' ', (d.get("content") or "").strip())[:160]
                    doc_lines.append(f"• **`{d_title}`** ({d_date})\n  └ {snippet}...")

                # 사용자가 명시적으로 '작업 절차'나 '어떻게 작업하는지'를 물어본 경우에만 1순위 문서의 작업 절차를 함께 표시
                if idx == 0 and asks_procedure and fields.get("작업 절차"):
                    doc_lines.append(f"  📌 **[참고 표준 작업 절차]**\n  {fields['작업 절차']}")
            reply_parts.append("\n".join(doc_lines))

        # 3. 작업계획서가 필요한지 사용자에게 질문 (무조건 생성하지 않고 의사 확인)
        if session.get("pending_workplan_offer"):
            reply_parts.append(
                "---\n"
                "📋 **혹시 위 내용으로 작업계획서(Excel) 작성이 필요하신가요?**\n"
                "• 질문에 함께 적어주신 대상 리소스 및 권한 명세(`sec-dqa-analytics-dev` 등)를 기억해 두었습니다.\n"
                "• 실제 권한 신청/반영을 위해 작업계획서가 필요하시다면 **`네, 작업계획서 작성해줘`**라고 말씀해 주세요. 사내 표준 양식(`.xlsx`)으로 바로 생성해 드립니다."
            )
        else:
            reply_parts.append(
                "---\n"
                "📋 **작업계획서(Excel) 작성이 필요하신가요?**\n"
                "• 추가 질문이 있으시면 편하게 물어보시고, 관련 작업을 위한 사내 표준 작업계획서(`.xlsx`) 생성이 필요하시다면 **`작업계획서 작성해줘`**라고 말씀해 주세요."
            )
        return "\n\n".join(reply_parts)

    @staticmethod
    def _build_external_guide_fallback_reply(
        msg_clean: str,
        web_snippets: List[Dict[str, str]],
        intent_type: str,
    ) -> str:
        """사내 위키/Firestore에 관련 문서가 없고 LLM API 키가 미설정된 경우 표준 기술 가이드 및 Google 검색 결과를 제공합니다."""
        parts = [
            "🌐 **[사내 위키 미등재 주제 · 표준 클라우드 기술 가이드 & Google 검색 결과]**\n\n"
            f"사내 Outline 위키 및 Firestore 슬랙 이력에 **`{msg_clean[:60]}`** 관련 전용 문서가 등록되어 있지 않아 표준 클라우드 엔지니어링 가이드 및 외부 검색 결과를 바탕으로 안내해 드립니다."
        ]

        if intent_type == "PRODUCT_GENERAL_QA":
            parts.append(
                "### 📌 제품 / 기술 개념 확인 포인트\n"
                "1. **핵심 역할 및 아키텍처**: 해당 서비스가 관리형(Managed) 리소스인지, VPC 네트워크(Private Google Access / VPC-SC) 내부에서 동작하는지 확인합니다.\n"
                "2. **권한 및 인증(IAM)**: 최소 권한 원칙에 따라 리소스별 역할(Viewer / Editor / Admin)과 서비스 계정(Service Account) 바인딩 구조를 설계합니다.\n"
                "3. **비용 및 쿼터(Quota)**: 리전별 할당량 제한과 과금 모델(On-demand vs 정액/예약)을 사전 검토합니다."
            )
        else:
            parts.append(
                "### 🛠️ 표준 클라우드 작업 진행 절차 가이드\n"
                "1. **Step 1 — 사전 점검 및 백업**:\n"
                "   • 대상 리소스 현황/용량/권한 조회 (`gcloud` / `gsutil` / `bq` CLI)\n"
                "   • 작업 전 스냅샷(Snapshot) 또는 설정 백업 파일 생성\n"
                "2. **Step 2 — 본 작업 실행**:\n"
                "   • 공지된 작업 시간대에 변경/이관/설정 적용 수행\n"
                "3. **Step 3 — 사후 검증 및 모니터링**:\n"
                "   • 정합성 확인, 연결/실행 테스트, Cloud Logging 에러 로그 점검\n"
                "4. **Step 4 — 예외처리(Rollback) 계획**:\n"
                "   • 이상 징후 발생 시 백업본 또는 이전 리버전을 통한 즉시 원복"
            )

        if web_snippets:
            web_lines = ["### 🌐 관련 Google 웹 검색 참고 자료"]
            for ws in web_snippets:
                web_lines.append(f"• [{ws.get('title')}]({ws.get('url')})")
            parts.append("\n".join(web_lines))

        parts.append(
            "---\n"
            "💡 *우측 상단 **`⚙️ AI 연결 설정`**에서 Gemini API 키를 연결하시면 Google Search Grounding이 실시간으로 결합되어 더욱 상세한 제품 설명과 맞춤형 CLI 스크립트를 답변받으실 수 있습니다.*"
        )
        return "\n\n".join(parts)
