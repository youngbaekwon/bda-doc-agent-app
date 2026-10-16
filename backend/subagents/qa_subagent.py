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
            "제품", "서비스", "솔루션", "대해서", "대해", "무엇", "무엇인가요", "뭔가요", "뭐야",
            "방법", "절차", "가이드", "문의", "질문", "관련", "내용", "확인", "필요", "경우",
            "사용", "설정", "구성", "진행", "처리", "요청", "방식", "차이", "비교", "특징"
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
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        검색된 사내 Outline 문서 및 Firestore 슬랙 스레드가 실제 사용자의 질문 키워드와 연관이 있는지 검증합니다.
        질문과 전혀 무관한 기본(Fallback) 문서가 섞여 들어가 엉뚱한 답변을 생성하는 것을 방지합니다.
        """
        core_kws = cls._extract_core_topic_keywords(query_text, current_project)
        if not core_kws:
            return outline_docs[:3], firestore_docs[:3]

        filtered_outline = []
        for d in outline_docs:
            hay = ((d.get("title") or "") + " " + (d.get("content") or "")).lower()
            if any(k in hay for k in core_kws):
                filtered_outline.append(d)

        filtered_fs = []
        for fd in firestore_docs:
            hay = ((fd.get("title") or "") + " " + (fd.get("summary") or "") + " " + (fd.get("content") or "")).lower()
            if any(k in hay for k in core_kws):
                filtered_fs.append(fd)
            elif is_followup and fd.get("score", 0) >= 0.72:
                filtered_fs.append(fd)

        return filtered_outline[:4], filtered_fs[:3]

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
    ) -> Dict[str, Any]:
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
                    {"step": f"✨ {'Gemini (' + model + ')' if api_key else '내장 어시스턴트'}: 사용자 요청 맞춤형 응답 생성", "status": "running"}
                ]
            )
            if api_key:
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
                        api_key=api_key,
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

        intent_badge = "제품/개념 설명" if intent_type == "PRODUCT_GENERAL_QA" else "작업 방법/기술 Q&A"
        step1_desc = (
            f"🧭 Supervisor · IntentRouter: [{intent_badge}] 의도 감지 → {self.SUBAGENT_NAME} 라우팅"
            + (f" (문맥 확장: '{contextual_query[:40]}')" if is_followup else "")
        )
        SessionStore.init_live_status(
            session=session,
            subagent=self.SUBAGENT_NAME,
            subagent_label=self.SUBAGENT_LABEL,
            current_step="사내 데이터(Outline 위키 · Firestore 슬랙 이력) 우선 검색 중...",
            initial_steps=[
                {"step": step1_desc, "status": "done"},
                {"step": "📚 OutlineClient & 🔥 FirestoreClient: 사내 위키 및 슬랙 운영 히스토리 검색", "status": "running"},
                {"step": "🌐 사내 데이터 적합성 검증 및 필요시 Google 검색(Grounding) 연동 답변 생성", "status": "pending"}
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
            limit=3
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
            firestore_docs = raw_fs_docs[:2]
        else:
            docs, firestore_docs = self._filter_relevant_internal_docs(
                contextual_query,
                candidate_outline_docs,
                raw_fs_docs,
                current_project=current_project,
                is_followup=is_followup,
            )

        if curr_kw_list:
            for fd in firestore_docs:
                raw_content = fd.get("content", "")
                new_excerpt = self.firestore.extract_thread_excerpt(raw_content, curr_kw_list, max_len=2000)
                if new_excerpt:
                    fd["matched_excerpt"] = new_excerpt

        has_internal_data = bool(docs or firestore_docs)
        needs_google_search = (
            not has_internal_data
            or intent_type == "PRODUCT_GENERAL_QA"
            or len(docs) + len(firestore_docs) <= 1
        )

        if has_internal_data:
            step2_done = (
                f"📚 사내 데이터 매칭 완료 (Outline {len(docs)}건 · Firestore {len(firestore_docs)}건)"
                + (" + 🌐 Google 검색 보충 활성화" if needs_google_search else "")
            )
            step3_running = (
                f"✨ Gemini ({model}) + 🌐 Google Search Grounding: 사내 데이터 및 외부 기술 지식 결합 중..."
                if (api_key and needs_google_search)
                else f"✨ {'Gemini (' + model + ')' if api_key else 'RAG 구조화 요약 엔진'}: 사내 컨텍스트 기반 답변 작성 중..."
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
        if api_key:
            if has_internal_data:
                system_prompt = (
                    "당신은 사내 클라우드 인프라 및 빅데이터 플랫폼(GCP, AWS, DQA, SCOUTER, DHS, BDA) 기술 지원 전문 AI 에이전트입니다.\n"
                    "사용자가 작업 방법('어떻게 작업하는지'), 제품/기술 개념, 또는 아키텍처/트러블슈팅에 대해 질문했습니다.\n"
                    "1순위: 검색된 [사내 Outline 위키 문서]와 [Firestore 사내 슬랙/운영 히스토리]의 실제 운영 기준과 사례를 우선 근거로 설명하세요.\n"
                    "2순위: 만약 사내 문서에 구체적인 명령어, 제품 개념, 또는 일반적인 클라우드 표준 절차가 부족하다면, Google 검색 및 공식 클라우드 기술 문서를 적극 활용하여 부족한 내용을 풍부하고 정확하게 보충 설명하세요.\n"
                    "주의: 사용자가 질문/설명을 요청한 것이므로 작업계획서 필수 입력 항목(1~7번 질문)을 요구하지 말고, 질문 자체에 대해 완결성 높은 기술 답변을 제공하세요."
                )
            else:
                system_prompt = (
                    "당신은 클라우드 인프라(GCP, AWS) 및 데이터/AI 플랫폼 기술 지원 전문 AI 에이전트입니다.\n"
                    "현재 사용자의 질문 주제와 직접 일치하는 사내 위키(Outline)나 슬랙 이력(Firestore) 문서는 검색되지 않았습니다.\n"
                    "따라서 무관한 사내 문서를 억지로 인용하지 말고, 답변 서두에 '📌 사내 위키(Outline) 및 슬랙 이력에 해당 주제의 전용 문서는 없으며, Google 검색 및 공식 클라우드 기술 가이드를 바탕으로 안내해 드립니다.'라고 밝힌 뒤,\n"
                    "사용자가 물어본 작업 방법/절차(CLI 명령어, 콘솔 단계, 사전 점검, 주의사항) 또는 제품/서비스 개념(핵심 기능, 아키텍처, 주요 특징, 사용 사례)을 체계적이고 상세하게 설명하세요.\n"
                    "절대 작업계획서 작성을 위한 질문 목록만 던지지 말고 사용자가 궁금해하는 내용을 바로 설명하세요."
                )

            user_prompt = (
                f"[검색된 사내 Outline 위키 문서]\n{doc_context or '(일치하는 사내 Outline 문서 없음)'}\n\n"
                f"[검색된 Firestore 사내 슬랙/운영 히스토리 컨텍스트]\n{firestore_context or '(일치하는 사내 슬랙 이력 없음)'}\n\n"
                f"[이전 대화 내역]\n" + "\n".join([f"{h['role']}: {h['text'][:600]}" for h in session["history"][-6:]]) + "\n\n"
                f"[현재 사용자 질문]\n\"{msg_clean}\"\n\n"
                "위 질문의 의도(작업 방법 설명, 제품/개념 소개, 트러블슈팅 등)에 맞춰 정확하고 실무에 바로 활용 가능한 답변을 작성해 주세요."
            )
            try:
                ai_reply, web_sources = await GeminiClient.generate_content_with_sources(
                    prompt=user_prompt,
                    api_key=api_key,
                    model=model,
                    key_kind=key_kind,
                    project_id=project_id,
                    system_instruction=system_prompt,
                    use_google_search=needs_google_search,
                )
                if ai_reply:
                    # 만약 사내 데이터가 없고 Grounding chunk가 비어있다면 공개 Google 웹 검색 링크도 보조로 조회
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

        # 6. API 키 미설정 또는 호출 실패 시: 사내 데이터가 있으면 사내 데이터 요약, 없으면 Google 웹 검색 + 클라우드 기술 가이드 제공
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
        top_doc = docs[0] if docs else {}
        top_title = top_doc.get("title", "관련 작업계획서 문서")
        fields = IntentRouter.extract_outline_table_fields(top_doc.get("content", ""))

        reply_parts = ["💡 **질문하신 내용에 대한 사내 Outline 위키 & Firestore 운영 컨텍스트 확인 결과입니다.**\n"]

        if any(k in msg_clean.lower() for k in ["vpc", "sc", "vpc-sc", "서비스 제어", "인그레스", "이그레스", "egress", "ingress"]):
            has_vpc_in_docs = any(
                "vpc" in (d.get("title", "") + d.get("content", "")).lower()
                for d in docs
            )
            if "bigquery" in (top_title + msg_clean + (session.get("task_topic") or "")).lower() and not has_vpc_in_docs:
                reply_parts.append(
                    "📌 **VPC-SC(서비스 제어) 작업 필요 여부**\n"
                    f"• 사내 Outline에 등록된 `{top_title}` 등 표준 BigQuery 권한 부여 작업계획서 기준, **동일 프로젝트 내 사내 사용자/그룹(IAM) 권한 부여 시에는 별도의 VPC-SC(인그레스/이그레스 정책) 변경 작업이 포함되지 않으며 IAM 역할(Role) 바인딩만으로 진행**됩니다.\n"
                    "• 단, **외부 프로젝트(타 과제 GCP 프로젝트)의 리소스나 외부 네트워크에서 VPC 서비스 제어 경계(Perimeter) 내부의 BigQuery 데이터셋을 교차 참조/적재**해야 하는 아키텍처인 경우에만 VPC-SC 인그레스/이그레스 규칙 추가 작업이 필요합니다."
                )

        if top_doc:
            reply_parts.append(f"📄 **참조 문서**: `{top_title}` ({top_doc.get('date') or top_doc.get('project') or '사내 위키'})")
            if fields:
                summary_lines = []
                if fields.get("목적"):
                    summary_lines.append(f"• **작업 목적**: {fields['목적']}")
                if fields.get("작업 환경") or fields.get("Project(Account)"):
                    summary_lines.append(
                        f"• **대상 환경 / 프로젝트**: `{fields.get('작업 환경', 'GCP')}` / `{fields.get('Project(Account)', '-')}`"
                    )
                if fields.get("작업 대상"):
                    summary_lines.append(f"• **작업 대상**: `{fields['작업 대상']}`")
                if fields.get("영향도"):
                    summary_lines.append(f"• **영향도**: {fields['영향도']}")
                if fields.get("사전 작업"):
                    summary_lines.append(f"• **사전 작업**:\n  {fields['사전 작업']}")
                if fields.get("작업 절차"):
                    summary_lines.append(f"• **표준 작업 절차**:\n  {fields['작업 절차']}")
                if fields.get("예외처리 방안"):
                    summary_lines.append(f"• **예외처리 / 원복 방안**:\n  {fields['예외처리 방안']}")
                if summary_lines:
                    reply_parts.append("\n".join(summary_lines))
            elif top_doc.get("content"):
                snippet = top_doc["content"].strip()[:600]
                reply_parts.append(f"**[문서 핵심 내용 요약]**\n{snippet}")

        if firestore_docs:
            fs_lines = ["💬 **[Firestore 사내 슬랙/운영 히스토리 관련 논의]**"]
            for idx, fd in enumerate(firestore_docs[:3]):
                ch = fd.get("channel", "")
                dt = fd.get("date", "")
                author = fd.get("author", "담당자")
                replies = fd.get("reply_count", 0)
                summary = fd.get("summary", "")
                fs_lines.append(f"• **`#{ch}`** (`{dt}`, 작성: `{author}`, 스레드 댓글 {replies}개)\n  └ {summary}")
                excerpt = fd.get("matched_excerpt", "")
                if idx == 0 and excerpt and "• [" in excerpt:
                    fs_lines.append(f"  📌 **[스레드 내 핵심 조치/논의 발췌]**\n{excerpt[:1800]}")
            reply_parts.append("\n".join(fs_lines))

        reply_parts.append(
            "---\n"
            "💡 **추가 문의 또는 작업계획서(Excel) 작성 안내**:\n"
            "• 이어서 궁금한 점을 질문하시거나, 위 내용을 바탕으로 **`작업계획서 작성해줘`**라고 요청하시면 사내 표준 엑셀(`.xlsx`) 양식으로 생성해 드립니다."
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
