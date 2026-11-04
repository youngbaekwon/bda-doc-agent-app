import re
import asyncio
import logging
import datetime
from typing import Dict, Any, Optional, List
from ..outline_client import OutlineClient, PROJECT_DEFAULTS, detect_project_scope, extract_search_keywords
from ..firestore_client import FirestoreClient
from ..gemini_client import GeminiClient
from ..excel_generator import generate_work_plan_from_template, _normalize_cell_text
from ..session_store import SessionStore
from .intent_router import IntentRouter

logger = logging.getLogger(__name__)


class WorkPlanGeneratorSubAgent:
    """
    사내 작업계획서(Excel) 작성을 전담하는 서브 에이전트입니다.
    1. WORKPLAN_UNDERSPECIFIED : 정보 없이 작업계획서 작성 요청 시 -> 필수 입력 정보 안내 및 요청
    2. WORKPLAN_PARTIAL_CONTENT: 일부 내용만 제공된 경우 -> 제공된 내용을 먼저 반영·요약하고 부족한 항목만 추가 요청
    3. WORKPLAN_SUFFICIENT_CONTENT: 상세 작업 명세가 충분하거나 추가 정보 입력 완료 시 -> 즉시 사내 표준 엑셀(.xlsx) 생성
    """

    SUBAGENT_NAME = "WorkPlanGeneratorSubAgent"
    SUBAGENT_LABEL = "📊 작업계획서 생성 서브 에이전트 (WorkPlanGeneratorSubAgent)"

    def __init__(self, outline: OutlineClient, firestore: FirestoreClient):
        self.outline = outline
        self.firestore = firestore

    @staticmethod
    def _filter_relevant_outline_docs(query_text: str, docs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """사용자의 요청 주제어(및 한/영 기술 동의어)와 부합하는 Outline 문서를 선별합니다."""
        if not docs:
            return []
        first_lines = "\n".join(query_text.splitlines()[:8])
        kws = [k.lower() for k in extract_search_keywords(first_lines) if len(k) >= 2]
        stop_kws = {"아래", "내용", "바탕", "작업", "계획서", "작성", "요청", "개요", "항목", "프로젝트", "작성해줘", "만들어줘", "대상", "작업일시"}
        core_kws = [k for k in kws if k not in stop_kws]

        # 한/영 기술 동의어 추가 (예: 사용자가 'proxy'라고 입력해도 Outline의 '프록시 egress 설정' 문서가 필터링되지 않도록 보장)
        q_lower = first_lines.lower()
        if any(w in q_lower for w in ["proxy", "프록시", "nginx", "timeout", "타임아웃", "egress", "ce-web"]):
            for syn in ["프록시", "proxy", "egress", "nginx", "timeout", "타임아웃", "ce-web"]:
                if syn not in core_kws:
                    core_kws.append(syn)
        if any(w in q_lower for w in ["firewall", "방화벽", "포트", "port"]):
            for syn in ["방화벽", "firewall"]:
                if syn not in core_kws:
                    core_kws.append(syn)
        if any(w in q_lower for w in ["ssl", "tls", "cert", "인증서"]):
            for syn in ["인증서", "ssl"]:
                if syn not in core_kws:
                    core_kws.append(syn)

        if not core_kws:
            return docs[:3]

        relevant = []
        for d in docs:
            hay = ((d.get("title") or "") + " " + (d.get("content") or "")[:1200]).lower()
            if any(k in hay for k in core_kws):
                relevant.append(d)
        return relevant[:4] if relevant else docs[:2]

    async def handle_partial_content_request(
        self,
        session: Dict[str, Any],
        msg_clean: str,
        completeness: Dict[str, Any],
        api_key: str,
        model: str,
        key_kind: str,
        project_id: str,
    ) -> Dict[str, Any]:
        """
        사용자가 '아래 내용을 바탕으로 작업계획서 작성해줘' 등으로 일부 내용을 입력했으나
        엑셀 작업계획서를 완성하기에 핵심 정보(대상 리소스, 프로젝트, 상세 작업 절차 등)가 부족한 경우,
        입력된 내용을 먼저 반영·보존하고 부족한 항목만 정중히 추가 요청합니다.
        """
        combined_text = completeness.get("combined_text") or msg_clean
        session["user_draft_text"] = combined_text
        parsed_partial = IntentRouter.parse_user_workplan_spec(combined_text, session.get("project_scope"))
        missing_items = completeness.get("missing_items") or []
        provided_items = completeness.get("provided_items") or []

        step1_desc = "🧭 Supervisor · IntentRouter: 사용자 초안 내용 감지 (일부 핵심 정보 보완 필요) → 초안 보존 및 추가 정보 확인"
        SessionStore.init_live_status(
            session=session,
            subagent=self.SUBAGENT_NAME,
            subagent_label=self.SUBAGENT_LABEL,
            current_step="사용자 입력 내용을 분석하고 부족한 필수 항목을 점검 중...",
            initial_steps=[
                {"step": step1_desc, "status": "done"},
                {"step": f"📝 입력된 작업 초안 반영 완료 ({', '.join(provided_items) or '기본 개요'})", "status": "running"},
                {"step": "❓ 누락된 필수 항목 안내 메시지 생성", "status": "pending"}
            ]
        )

        short_search_query = " ".join([ln.strip() for ln in combined_text.splitlines()[:4] if ln.strip()])[:120]
        canonical_scope = detect_project_scope(combined_text) or detect_project_scope(session.get("project_scope") or "")
        outline_task = self.outline.search_documents(short_search_query, project_scope=canonical_scope, strict_project_filter=False)
        firestore_task = self.firestore.search_context(short_search_query, project_scope=canonical_scope, limit=3)
        search_res, fs_res = await asyncio.gather(outline_task, firestore_task)

        relevant_docs = self._filter_relevant_outline_docs(combined_text, search_res.get("documents", []))
        firestore_docs = fs_res.get("documents", [])
        session["referenced_docs"] = relevant_docs
        session["firestore_docs"] = firestore_docs

        SessionStore.update_live_status(
            session=session,
            current_step="입력된 초안 요약 및 부족한 항목 안내 작성 중...",
            steps=[
                {"step": step1_desc, "status": "done"},
                {"step": f"📝 입력된 작업 초안 반영 완료 ({', '.join(provided_items) or '기본 개요'})", "status": "done"},
                {"step": "❓ 누락된 필수 항목 안내 메시지 생성 중...", "status": "running"}
            ]
        )

        effective_key = GeminiClient.resolve_api_key(api_key)
        if effective_key:
            system_prompt = (
                "당신은 사내 클라우드 인프라 작업계획서 작성 전문 AI 에이전트입니다.\n"
                "사용자가 작업계획서 작성을 위해 초안 내용을 보내주었으나, 사내 표준 엑셀 양식을 완성하기에 일부 정보가 부족합니다.\n"
                "절대 사용자가 작성한 내용을 무시하거나 무관한 사내 문서를 인용하지 마세요.\n"
                "반드시 다음 순서로 답변하세요:\n"
                "1. [확인된 사용자 입력 내용 요약]: 사용자가 보내준 내용에서 파악된 항목(프로젝트, 작업 개요, 대상 등)을 먼저 정리해 보여줍니다.\n"
                "2. [추가 확인이 필요한 항목]: 부족한 핵심 항목만 간결하게 번호 매겨 요청합니다.\n"
                "3. [즉시 생성 안내]: 만약 추가 정보 없이 현재 내용과 표준 기본값으로 바로 엑셀을 생성하고 싶다면 '이대로 바로 작성해줘'라고 입력하면 된다고 안내하세요."
            )
            user_prompt = (
                f"[사용자가 입력한 작업 내용 (누적 초안)]\n{combined_text}\n\n"
                f"[현재 파악된 항목]\n{provided_items}\n\n"
                f"[보완이 필요한 항목]\n{missing_items}\n\n"
                "위 내용을 바탕으로 사용자 입력 내용을 먼저 존중하여 요약한 뒤, 부족한 항목만 확인 요청해 주세요."
            )
            try:
                ai_reply = await GeminiClient.generate_content(
                    prompt=user_prompt,
                    api_key=effective_key,
                    model=model,
                    key_kind=key_kind,
                    project_id=project_id,
                    system_instruction=system_prompt,
                )
                if ai_reply:
                    final_steps = SessionStore.finish_live_status(session)
                    session["state"] = "AWAITING_INFO"
                    session["history"].append({"role": "agent", "text": ai_reply})
                    return {
                        "reply": ai_reply,
                        "state": "AWAITING_INFO",
                        "project_scope": session.get("project_scope"),
                        "references": relevant_docs,
                        "firestore_references": firestore_docs,
                        "model_used": model,
                        "subagent": self.SUBAGENT_NAME,
                        "subagent_label": self.SUBAGENT_LABEL,
                        "execution_steps": final_steps
                    }
            except Exception as e:
                logger.warning("부분 명세 안내 Gemini 호출 실패 (Fallback 안내로 대체): %s", e)

        missing_bullets = "\n".join([f"{i+1}. **{m}**" for i, m in enumerate(missing_items)]) or "1. **상세 작업 절차 및 대상 리소스명**"
        reply = (
            f"📝 **[입력해 주신 작업 내용을 확인했습니다]**\n\n"
            f"작성해 주신 내용을 바탕으로 작업계획서 초안을 구성 중입니다:\n"
            f"• **파악된 작업 명칭**: `{parsed_partial.get('title')}`\n"
            f"• **파악된 프로젝트/대상**: `{parsed_partial.get('project_account')}` / `{parsed_partial.get('work_target')}`\n"
            f"• **반영 완료 항목**: {', '.join(provided_items) if provided_items else '기본 작업 개요'}\n\n"
            f"---\n"
            f"### ❓ 사내 표준 작업계획서(Excel) 완성을 위해 아래 부족한 정보를 추가로 알려주세요:\n"
            f"{missing_bullets}\n\n"
            f"💡 *위 부족한 항목만 이어서 입력해 주시면 먼저 보내주신 내용과 합쳐서 엑셀 파일을 생성해 드립니다. (현재 내용만으로 바로 생성하시려면 **`이대로 작성해줘`**라고 입력해 주세요!)*"
        )
        final_steps = SessionStore.finish_live_status(session)
        session["state"] = "AWAITING_INFO"
        session["history"].append({"role": "agent", "text": reply})
        return {
            "reply": reply,
            "state": "AWAITING_INFO",
            "project_scope": session.get("project_scope"),
            "references": relevant_docs,
            "firestore_references": firestore_docs,
            "subagent": self.SUBAGENT_NAME,
            "subagent_label": self.SUBAGENT_LABEL,
            "execution_steps": final_steps
        }

    async def handle_direct_spec_generate(
        self,
        session: Dict[str, Any],
        msg_clean: str,
        api_key: str,
        model: str,
        key_kind: str,
        project_id: str,
    ) -> Dict[str, Any]:
        """
        사용자가 작업 개요, 대상, 단계별 절차 등이 포함된 구체적인 작업 내용을 직접 입력했거나,
        이전 초안(user_draft_text)에 부족한 정보를 추가로 입력하여 내용이 충분해진 경우,
        Outline 과거 유사 작업계획서 및 Firestore 운영 이력을 조회·합성하여 구체적인 실행 절차(CLI 포함)가 담긴 엑셀(.xlsx)을 생성합니다.
        """
        prev_draft = session.get("user_draft_text", "").strip()
        full_spec_text = f"{prev_draft}\n{msg_clean}".strip() if (prev_draft and prev_draft not in msg_clean) else msg_clean

        canonical_scope = detect_project_scope(full_spec_text) or detect_project_scope(session.get("project_scope") or "") or "DQA"
        parsed_spec = IntentRouter.parse_user_workplan_spec(full_spec_text, canonical_scope)
        target_project = parsed_spec.get("project_account") or canonical_scope
        session["project_scope"] = canonical_scope
        session["task_topic"] = parsed_spec.get("title") or full_spec_text[:80]
        session["user_draft_text"] = ""  # 생성 완료 시 누적 초안 초기화

        step1_desc = (
            f"🧭 Supervisor · IntentRouter: 작업 명세 확인 완료 (과제: {canonical_scope}, 프로젝트: {target_project}) → 과거 작업계획서 검색 및 엑셀 생성"
        )
        SessionStore.init_live_status(
            session=session,
            subagent=self.SUBAGENT_NAME,
            subagent_label=self.SUBAGENT_LABEL,
            current_step=f"[{canonical_scope}] 관련 사내 Outline 과거 작업계획서 및 Firestore 운영 이력 조회 중...",
            initial_steps=[
                {"step": step1_desc, "status": "done"},
                {"step": "📚 Outline 과거 유사 작업계획서 & 🔥 Firestore 운영 이력 검색 및 상세 작업절차 합성", "status": "running"},
                {"step": "📊 ExcelGenerator: 사내 원본 서식(standard_work_plan_template.xlsx) 엑셀 파일 빌드", "status": "pending"}
            ]
        )

        short_search_query = " ".join([ln.strip() for ln in full_spec_text.splitlines()[:6] if ln.strip()])[:160]
        outline_task = self.outline.search_documents(short_search_query, project_scope=canonical_scope, strict_project_filter=False)
        firestore_task = self.firestore.search_context(short_search_query, project_scope=canonical_scope, limit=3)
        search_res, fs_res = await asyncio.gather(outline_task, firestore_task)

        relevant_outline_docs = self._filter_relevant_outline_docs(full_spec_text, search_res.get("documents", []))
        firestore_docs = fs_res.get("documents", [])
        session["referenced_docs"] = relevant_outline_docs
        session["firestore_docs"] = firestore_docs

        # 검색된 Outline 작업계획서 및 Firestore 운영 컨텍스트를 반영하여 구체적인 기술 절차(사전작업·본작업·롤백) 합성
        parsed_spec = IntentRouter.synthesize_technical_workplan(
            full_spec_text,
            parsed_spec,
            relevant_outline_docs,
            firestore_docs,
        )

        outline_context = ""
        for d in relevant_outline_docs:
            outline_context += f"### [Outline 참조 작업계획서: {d.get('title')}]\nURL: {d.get('url')}\n내용:\n{d.get('content', '')[:2500]}\n\n"
        session["outline_context"] = outline_context

        firestore_context = ""
        for fd in firestore_docs:
            firestore_context += (
                f"### [Firestore 슬랙/운영 이력] 채널: #{fd.get('channel')} | 일시: {fd.get('created_at')}\n"
                f"내용:\n{fd.get('content', '')[:1200]}\n\n"
            )
        session["firestore_context"] = firestore_context

        SessionStore.update_live_status(
            session=session,
            current_step="사내 Outline 참조 작업계획서 기반 상세 실행 절차 구성 및 엑셀(.xlsx) 빌드 중...",
            steps=[
                {"step": step1_desc, "status": "done"},
                {"step": f"📚 Outline 참조 문서 {len(relevant_outline_docs)}건 · 🔥 Firestore 이력 {len(firestore_docs)}건 기반 상세 절차 구성 완료", "status": "done"},
                {"step": "📊 ExcelGenerator: 사내 원본 서식(.xlsx) 엑셀 파일 빌드 중...", "status": "running"}
            ]
        )

        parsed_spec.pop("_user_provided_steps", None)
        plan_data = dict(parsed_spec)
        effective_key = GeminiClient.resolve_api_key(api_key)

        if effective_key:
            system_prompt = (
                "당신은 사내 클라우드 인프라 작업계획서 전문 작성 에이전트입니다.\n"
                "사용자의 작업 요청 내용과 [검색된 사내 Outline 과거 작업계획서], [검색된 Firestore 운영 이력], 그리고 [1차 기술 절차 합성 초안]을 바탕으로 실제 엔지니어가 즉시 보고 작업할 수 있는 구체적이고 정확한 사내 표준 작업계획서 엑셀용 JSON을 작성하세요.\n"
                "핵심 작성 원칙:\n"
                "1. 사용자가 짧은 작업 요청이나 슬롯 값(예: 대상, 프로젝트, 작업, 작업일시)만 입력한 경우, 절대 사용자의 입력 문장을 그대로 'work_steps'에 복사해 넣지 마세요!\n"
                "2. 반드시 [검색된 사내 Outline 과거 작업계획서] 및 [1차 기술 절차 합성 초안]의 실제 사내 작업 절차 형식을 최우선으로 준수하세요:\n"
                "   - 특히 DQA 등 사내 프록시(dqa-p-service-ce-web-an3a-001) Nginx timeout 변경 작업인 경우, 사내 실제 설정 파일 경로(/etc/nginx/conf.d/proxy.conf), 백업 방식(sudo cp proxy.conf proxy.conf.YYYYMMDD), 지시어(proxy_connect_read_timeout 120s -> 180s 으로 수정 -> 저장), 검증 및 반영 명령어(sudo nginx -t -> 문법 검사, sudo systemctl reload nginx -> reload 반영, sudo nginx -T 2>&1 | grep -i \"proxy_connect_read_timeout\" -> 180s 으로 변경 확인), 그리고 복구 절차(1. proxy.conf.YYYYMMDD 백업 파일로 원복 및 reload)를 그대로 유지하세요.\n"
                "3. 만약 사용자가 이미 단계 1~6 등 상세 런북 원문을 직접 붙여넣은 경우에는 해당 원문의 모든 단계와 명령어를 빠짐없이 보존하세요.\n"
                "반드시 순수한 JSON 문자열만 출력하세요.\n"
                "JSON 스키마:\n"
                "{\n"
                '  "target_name": "대상 리소스 또는 프로젝트 요약",\n'
                '  "title": "목적 / 작업 명칭 (예: nginx proxy 설정)",\n'
                '  "ticket_id": "Jira Ticket 번호 (예: BDP - 190997)",\n'
                '  "requester": "요청자(확인자) (예: 구희재 (삼성전자))",\n'
                '  "assignee": "처리담당자 (예: 유재현/이동훈 (클로잇))",\n'
                '  "impact": "영향 범위 : None\\n복구 방안 : nginx 설정 원복",\n'
                '  "request_detail": "요청 내용 전문",\n'
                '  "env_cloud": "GCP",\n'
                '  "project_account": "대상 GCP 프로젝트 ID (예: bigdata-dqa-service)",\n'
                '  "work_target": "구체적인 작업 대상 VM/리소스명 (예: dqa-p-service-ce-web-an3a-001)",\n'
                '  "work_time": "작업 예정 일시 (예: 2026-10-27 14:00 ~ 14:30)",\n'
                '  "pre_work": "사전 테스트 및 선행 작업 확인 필요시 작성합니다.",\n'
                '  "work_steps": "사내 Outline 표준 작업 절차 (예: 1. nginx conf 수정\\ndqa-p-service-ce-web-an3a-001 접속\\ncd /etc/nginx/conf.d/\\nsudo cp proxy.conf proxy.conf.YYYYMMDD\\nsudo vi proxy.conf\\nproxy_connect_read_timeout 120s -> 180s 으로 수정 -> 저장\\nsudo nginx -t -> 문법 검사\\nsudo systemctl reload nginx -> reload 반영\\nsudo nginx -T 2>&1 | grep -i \\"proxy_connect_read_timeout\\" -> 180s 으로 변경 확인)",\n'
                '  "rollback_plan": "복구 절차 (예: 1. proxy.conf.YYYYMMDD 백업 파일로 원복 및 reload)"\n'
                "}"
            )
            user_prompt = (
                f"[사용자가 입력한 작업 요청 원문]\n{full_spec_text}\n\n"
                f"[1차 기술 절차 합성 초안 (사내 Outline 표준 작업계획서 기반)]\n{parsed_spec}\n\n"
                f"[검색된 사내 Outline 과거 작업계획서 컨텍스트]\n{outline_context or '(직접 일치 문서 없음)'}\n\n"
                f"[검색된 Firestore 사내 슬랙/운영 이력 컨텍스트]\n{firestore_context or '(관련 슬랙 이력 없음)'}\n\n"
                "위 [검색된 사내 Outline 과거 작업계획서 컨텍스트]와 [1차 기술 절차 합성 초안]의 실제 명령어·경로·양식을 그대로 반영하여 작업계획서 JSON을 작성하세요."
            )
            try:
                ai_json_str = await GeminiClient.generate_content(
                    prompt=user_prompt,
                    api_key=effective_key,
                    model=model,
                    key_kind=key_kind,
                    project_id=project_id,
                    system_instruction=system_prompt,
                    temperature=0.1,
                    response_mime_type="application/json"
                )
                ai_plan = GeminiClient.extract_json_dict(ai_json_str)
                if isinstance(ai_plan, dict):
                    for k, v in ai_plan.items():
                        if v and str(v).strip():
                            val_str = str(v).strip()
                            if k == "work_steps" and (val_str == full_spec_text.strip() or len(val_str) < 30):
                                continue
                            plan_data[k] = val_str
            except Exception as e:
                logger.warning("상세 명세 기반 Gemini JSON 생성 실패 (합성된 기술 절차 파서 결과로 엑셀 생성): %s", e)

        prev_plan_data = session.get("last_plan_data") or {}
        for key, val in parsed_spec.items():
            if not plan_data.get(key) or len(str(plan_data.get(key)).strip()) < 2:
                plan_data[key] = prev_plan_data.get(key) or val

        for k, v in list(plan_data.items()):
            plan_data[k] = _normalize_cell_text(v)

        filename = await asyncio.to_thread(generate_work_plan_from_template, plan_data)
        final_steps = SessionStore.finish_live_status(session)
        session["state"] = "COMPLETED"
        session["last_plan_data"] = dict(plan_data)
        download_url = f"/api/download/{filename}"

        ref_titles_str = (
            "\n".join([f"  - 📄 `{d.get('title')}`" for d in relevant_outline_docs[:3]])
            if relevant_outline_docs
            else "  - 📄 사내 표준 인프라 작업계획서 런북"
        )

        reply = (
            f"🎉 **[사내 Outline 작업계획서 & 운영 이력 기반 표준 작업계획서(Excel) 생성 완료!]**\n\n"
            f"요청하신 **`{plan_data.get('title')}`** 작업을 위해 사내 Outline의 과거 유사 작업계획서 및 Firestore 운영 히스토리를 조회하여 구체적인 **사전 점검 · 설정 백업 · 본 작업(CLI/파라미터 변경) · 무중단 반영 · 롤백 절차**를 포함한 엑셀 파일을 생성했습니다.\n\n"
            f"---\n"
            f"### 📋 작업계획서 반영 요약\n"
            f"• **과제 / 프로젝트 (`Project/Account`)**: `{canonical_scope}` / `{plan_data.get('project_account')}` ({plan_data.get('env_cloud', 'GCP')})\n"
            f"• **작업 명칭**: {plan_data.get('title')}\n"
            f"• **작업 대상 (`Target`)**: `{plan_data.get('work_target')}`\n"
            f"• **작업 일정**: `{plan_data.get('work_time')}`\n"
            f"• **영향도 및 복구 방안**: {plan_data.get('impact')}\n"
            f"• **참조한 사내 Outline 문서**:\n{ref_titles_str}\n\n"
            f"#### 1️⃣ 요청 내용 (배경 · 대상 리소스 · 변경 파라미터)\n"
            f"```text\n{plan_data.get('request_detail', '')[:700]}\n```\n\n"
            f"#### 2️⃣ 사전 작업 (접속 · 현행 설정 점검 · 백업 CLI)\n"
            f"```text\n{plan_data.get('pre_work', '')[:800]}\n```\n\n"
            f"#### 3️⃣ 본 작업 절차 (파라미터 수정 · 문법 검증 · 무중단 Reload · 사후 검증)\n"
            f"```text\n{plan_data.get('work_steps', '')[:1100]}\n```\n\n"
            f"#### 4️⃣ 롤백 계획 (백업본 원복 및 재검증 절차)\n"
            f"```text\n{plan_data.get('rollback_plan', '')[:600]}\n```\n\n"
            f"---\n"
            f"아래 **`📥 원본 엑셀 다운로드`** 버튼을 클릭하여 생성된 작업계획서(`.xlsx`) 파일을 확인하세요!"
        )

        session["history"].append({"role": "agent", "text": reply})
        return {
            "reply": reply,
            "state": "COMPLETED",
            "download_url": download_url,
            "filename": filename,
            "project_scope": canonical_scope,
            "plan_data": plan_data,
            "references": relevant_outline_docs,
            "firestore_references": firestore_docs,
            "subagent": self.SUBAGENT_NAME,
            "subagent_label": self.SUBAGENT_LABEL,
            "execution_steps": final_steps
        }

    async def handle_idle_request(
        self,
        session: Dict[str, Any],
        msg_clean: str,
        api_key: str,
        model: str,
        key_kind: str,
        project_id: str,
    ) -> Dict[str, Any]:
        """작업계획서 작성 초기 요청(구체적 정보 미입력) 시 참조 문서를 확인하고 필수 입력 정보(슬롯)를 요청합니다."""
        completeness = IntentRouter.evaluate_workplan_completeness(msg_clean, session)
        if completeness["level"] == "SUFFICIENT":
            return await self.handle_direct_spec_generate(
                session=session,
                msg_clean=msg_clean,
                api_key=api_key,
                model=model,
                key_kind=key_kind,
                project_id=project_id,
            )
        if completeness["level"] == "PARTIAL":
            return await self.handle_partial_content_request(
                session=session,
                msg_clean=msg_clean,
                completeness=completeness,
                api_key=api_key,
                model=model,
                key_kind=key_kind,
                project_id=project_id,
            )

        current_project = detect_project_scope(msg_clean) or detect_project_scope(session.get("project_scope") or "")
        session["task_topic"] = msg_clean
        session["user_draft_text"] = msg_clean

        step1_desc = f"🧭 Supervisor · IntentRouter: 작업계획서 작성 요청 감지 (필수 정보 미입력) → {self.SUBAGENT_NAME} 라우팅"
        SessionStore.init_live_status(
            session=session,
            subagent=self.SUBAGENT_NAME,
            subagent_label=self.SUBAGENT_LABEL,
            current_step=f"[{current_project or '공통'}] 표준 작업계획서 양식 및 참조 컨텍스트 확인 중...",
            initial_steps=[
                {"step": step1_desc, "status": "done"},
                {"step": "📚 OutlineClient & 🔥 FirestoreClient: 관련 표준 작업계획서/런북 검색", "status": "running"},
                {"step": "📝 작업계획서 작성을 위한 필수 입력 정보(대상 리소스/계정/작업 상세/일시) 안내", "status": "pending"}
            ]
        )

        num_match = re.search(r'(\d+)\s*번', msg_clean)
        matched_from_list = None
        if num_match and session.get("last_listed_plans"):
            idx = int(num_match.group(1)) - 1
            if 0 <= idx < len(session["last_listed_plans"]):
                matched_from_list = session["last_listed_plans"][idx]

        outline_task = self.outline.search_documents(msg_clean, project_scope=current_project)
        firestore_task = self.firestore.search_context(msg_clean, project_scope=current_project, limit=3)
        search_res, fs_res = await asyncio.gather(outline_task, firestore_task)

        searched_docs = search_res.get("documents", [])
        firestore_docs = fs_res.get("documents", [])
        session["firestore_docs"] = firestore_docs

        if matched_from_list:
            session["referenced_docs"] = [matched_from_list] + [
                d for d in searched_docs if d.get("id") != matched_from_list.get("id")
            ]
        else:
            # 사용자가 특정 작업 키워드를 넣었을 때 무관한 문서가 인용되지 않도록 필터링하되, 단순 "DQA 작업계획서 작성해줘"인 경우만 기본 문서 유지
            filtered = self._filter_relevant_outline_docs(msg_clean, searched_docs)
            session["referenced_docs"] = filtered if filtered else (searched_docs[:2] if current_project else [])

        step2_done = f"📚 Outline 참조 문서 {len(session['referenced_docs'])}건 · 🔥 Firestore 이력 {len(firestore_docs)}건 확인 완료"
        SessionStore.update_live_status(
            session=session,
            current_step="작업계획서 작성을 위한 필수 입력 항목 안내 생성 중...",
            steps=[
                {"step": step1_desc, "status": "done"},
                {"step": step2_done, "status": "done"},
                {"step": "📝 필수 입력 정보(프로젝트/대상, 작업 내용, 일정 등) 요청 메시지 생성", "status": "running"}
            ]
        )

        doc_context = ""
        for d in session["referenced_docs"]:
            doc_context += f"### [과제: {d.get('project', '공통')}] 문서명: {d.get('title')}\n본문 요약:\n{d.get('content', '')}\n\n"
        session["outline_context"] = doc_context

        firestore_context = ""
        for fd in firestore_docs:
            firestore_context += (
                f"### [Firestore 슬랙/운영 이력] 채널: #{fd.get('channel')} | 일시: {fd.get('created_at')} | 작성자: {fd.get('author')} (댓글 {fd.get('reply_count', 0)}개)\n"
                f"내용:\n{fd.get('content', '')}\n\n"
            )
        session["firestore_context"] = firestore_context

        effective_key = GeminiClient.resolve_api_key(api_key)
        if effective_key:
            system_prompt = (
                "당신은 사내 클라우드 인프라 작업계획서 전문 AI 에이전트입니다.\n"
                "사용자가 구체적인 작업 내용 없이 작업계획서 작성을 요청했습니다.\n"
                "사용자의 요청 주제에 맞춰 작업계획서(Excel) 작성에 필요한 필수 입력 정보(1. 대상 프로젝트/환경, 2. 작업 대상 리소스 또는 계정/그룹, 3. 주요 작업 내용/절차 또는 부여할 권한, 4. 작업 예정 일시)를 친절하고 간결하게 요청하세요.\n"
                "주의: 검색된 Outline 문서가 사용자의 요청 주제와 직접 일치할 때만 참고 문서로 언급하고, 주제가 다른 문서라면 절대 언급하지 마세요."
            )
            user_prompt = (
                f"[검색된 사내 Outline 문서 컨텍스트]\n{doc_context or '(직접 일치하는 특정 런북 없음)'}\n\n"
                f"[검색된 Firestore 사내 슬랙/운영 컨텍스트]\n{firestore_context or '(관련 슬랙 이력 없음)'}\n\n"
                f"[사용자 작업 요청]\n\"{msg_clean}\"\n\n"
                "위 작업계획서를 작성하기 위해 사용자에게 확인해야 할 필수 항목을 안내해 주세요."
            )
            try:
                ai_reply = await GeminiClient.generate_content(
                    prompt=user_prompt,
                    api_key=effective_key,
                    model=model,
                    key_kind=key_kind,
                    project_id=project_id,
                    system_instruction=system_prompt
                )
                if ai_reply:
                    final_steps = SessionStore.finish_live_status(session)
                    session["state"] = "AWAITING_INFO"
                    session["history"].append({"role": "agent", "text": ai_reply})
                    return {
                        "reply": ai_reply,
                        "state": "AWAITING_INFO",
                        "project_scope": current_project,
                        "references": session["referenced_docs"],
                        "firestore_references": session["firestore_docs"],
                        "model_used": model,
                        "subagent": self.SUBAGENT_NAME,
                        "subagent_label": self.SUBAGENT_LABEL,
                        "execution_steps": final_steps
                    }
            except Exception as e:
                logger.warning("IDLE 단계 Gemini 호출 실패 (Fallback 안내로 대체): %s", e)

        ref_doc = session["referenced_docs"][0] if session["referenced_docs"] else {}
        ref_title = ref_doc.get("title")
        fields = IntentRouter.extract_outline_table_fields(ref_doc.get("content", "")) if ref_doc else {}
        default_group = ref_doc.get("default_group", f"{current_project.lower() if current_project else 'bda'}-engineers")
        default_role = ref_doc.get("default_role", "BigQuery Data Viewer / Member")
        target_proj_id = fields.get("Project(Account)") or ref_doc.get("default_project", "sec-dqa-host-stg")

        project_prefix = f"**[{current_project} 과제]** " if current_project else ""
        ref_line = f"사내 Outline 위키의 **`{ref_title}`** 양식을 참조하여 준비했습니다.\n\n" if ref_title else ""

        reply = (
            f"🤖 {project_prefix}**[작업계획서 생성 Agent — 필수 정보 입력 안내]**\n\n"
            f"{ref_line}"
            f"사내 표준 작업계획서(Excel) 작성을 위해 아래 **필수 정보**를 알려주세요:\n\n"
            f"1. **대상 프로젝트 ID / 과제명** (예: `{target_proj_id}`, `analytics-stg` 등)\n"
            f"2. **작업 대상 리소스 또는 계정/그룹명** (예: 인스턴스명, 버킷명, 또는 `{default_group}` / `gildong.hong@samsung.com`)\n"
            f"3. **상세 작업 내용 / 절차 (또는 부여할 권한)** (예: `{default_role}` 권한 부여, 노트북 통합 및 데이터 이관 등)\n"
            f"4. **작업 예정 일시** (예: `2026-10-16 14:00`)\n\n"
            f"💡 *위 항목을 입력해 주시거나, 이미 정리해 두신 **작업 계획 초안(개요·단계·명령어 등)을 그대로 붙여넣어 주시면** 즉시 엑셀 파일을 생성해 드립니다!*"
        )
        final_steps = SessionStore.finish_live_status(session)
        session["state"] = "AWAITING_INFO"
        session["history"].append({"role": "agent", "text": reply})
        return {
            "reply": reply,
            "state": "AWAITING_INFO",
            "project_scope": current_project,
            "references": session["referenced_docs"],
            "firestore_references": session["firestore_docs"],
            "subagent": self.SUBAGENT_NAME,
            "subagent_label": self.SUBAGENT_LABEL,
            "execution_steps": final_steps
        }

    async def handle_slot_and_generate(
        self,
        session: Dict[str, Any],
        api_key: str,
        model: str,
        key_kind: str,
        project_id: str,
        latest_user_msg: Optional[str] = None,
    ) -> Dict[str, Any]:
        """수집된 슬롯 또는 누적된 사용자 초안을 바탕으로 사내 표준 서식 엑셀(.xlsx)을 생성합니다."""
        # 이메일 기반 IAM 계정 추가 작업이 아닌 일반 인프라 작업이거나 누적 초안이 있는 경우 direct_spec_generate로 라우팅
        has_iam_email = IntentRouter.has_email(latest_user_msg or "") or bool(session.get("slots", {}).get("user_email"))
        if not has_iam_email or session.get("user_draft_text"):
            return await self.handle_direct_spec_generate(
                session=session,
                msg_clean=latest_user_msg or "",
                api_key=api_key,
                model=model,
                key_kind=key_kind,
                project_id=project_id,
            )

        current_project = session.get("project_scope") or "BDA"
        ref_doc = next(
            (d for d in session["referenced_docs"] if d.get("project") == current_project),
            session["referenced_docs"][0] if session["referenced_docs"] else {}
        )
        slots = session["slots"]

        step1_desc = f"🧭 Supervisor · SessionStore: 입력 슬롯 파싱 완료 (계정: {slots.get('user_email') or '기본값'}, 그룹: {slots.get('group_name') or '기본값'})"
        SessionStore.init_live_status(
            session=session,
            subagent=self.SUBAGENT_NAME,
            subagent_label=self.SUBAGENT_LABEL,
            current_step=f"[{current_project}] 작업계획서 상세 CLI 절차(Step 1~3) 및 롤백 스크립트 구성 중...",
            initial_steps=[
                {"step": step1_desc, "status": "done"},
                {"step": "⚙️ 작업계획서 구조화 데이터(사전점검 · 실행절차 · 긴급복구 CLI) 생성", "status": "running"},
                {"step": "📊 ExcelGenerator: 사내 원본 서식(standard_work_plan_template.xlsx) 엑셀 파일 빌드", "status": "pending"}
            ]
        )

        plan_data = None
        if api_key:
            system_prompt = (
                "당신은 사내 클라우드 인프라 작업계획서 전문 작성자입니다.\n"
                f"사용자의 대화 내역(최우선)과 해당 과제({current_project})의 Outline 문서, Firestore 슬랙/운영 컨텍스트를 바탕으로 실제 사내 엑셀 양식에 들어갈 JSON을 작성하세요.\n"
                "반드시 오직 순수한 JSON 문자열만 출력하세요.\n"
                "JSON 스키마:\n"
                "{\n"
                '  "target_name": "과제명 및 대상 그룹명",\n'
                '  "title": "작업 명칭 (과제명 포함)",\n'
                '  "ticket_id": "BDP - 발급예정",\n'
                '  "requester": "요청자 이름 및 부서",\n'
                '  "assignee": "운영 담당자 (클라우드운영파트)",\n'
                '  "impact": "영향 범위 : 무중단(Zero Downtime) / 복구 방안 : 롤백 스크립트 실행",\n'
                '  "request_detail": "신청 상세 사유 및 배경",\n'
                '  "env_cloud": "GCP",\n'
                '  "project_account": "해당 과제의 실제 GCP 프로젝트 ID",\n'
                '  "work_target": "IAM Group 또는 작업 대상",\n'
                '  "work_time": "2026/10/15 14:00 ~",\n'
                '  "pre_work": "사전 점검 및 백업 CLI",\n'
                '  "work_steps": "상세 실행 절차 CLI Step 1~3",\n'
                '  "rollback_plan": "긴급 롤백 CLI"\n'
                "}"
            )
            user_prompt = (
                f"[대화 내역 (사용자 요구사항 최우선 반영)]\n" + "\n".join([f"{h['role']}: {h['text']}" for h in session["history"][-6:]]) + "\n\n"
                f"[{current_project} Outline 문서 컨텍스트]\n{session.get('outline_context', '')}\n\n"
                f"[{current_project} Firestore 슬랙/운영 컨텍스트]\n{session.get('firestore_context', '')}\n\n"
                f"위 내용을 기반으로 {current_project} 과제 전용 작업계획서 JSON을 작성하세요."
            )
            try:
                ai_json_str = await GeminiClient.generate_content(
                    prompt=user_prompt,
                    api_key=api_key,
                    model=model,
                    key_kind=key_kind,
                    project_id=project_id,
                    system_instruction=system_prompt,
                    temperature=0.1,
                    response_mime_type="application/json"
                )
                plan_data = GeminiClient.extract_json_dict(ai_json_str)
            except Exception as e:
                logger.warning("AWAITING_INFO 단계 Gemini JSON 생성/파싱 실패 (Fallback 생성으로 대체): %s", e)
                plan_data = None

        if not plan_data:
            proj_def = PROJECT_DEFAULTS.get(current_project, {})
            same_proj = ref_doc.get("project") == current_project

            fields = IntentRouter.extract_outline_table_fields(ref_doc.get("content", "")) if same_proj else {}
            user_email = slots.get("user_email") or "gildong.hong@samsung.com"
            default_g = (
                ref_doc.get("default_group") if same_proj and ref_doc.get("default_group")
                else proj_def.get("default_group", f"{current_project.lower()}-engineers")
            )
            group_name = slots.get("group_name") or default_g

            gcp_project = (
                ref_doc.get("default_project") if same_proj and ref_doc.get("default_project")
                else proj_def.get("default_project", f"sec-{current_project.lower()}-host-stg")
            )
            role_name = (
                slots.get("role")
                or (ref_doc.get("default_role") if same_proj else None)
                or proj_def.get("default_role", "Member")
            )
            work_time = (
                slots.get("work_datetime")
                or (datetime.datetime.now() + datetime.timedelta(days=1)).strftime("%Y/%m/%d 14:00 ~")
            )

            task_topic = session.get("task_topic") or ""
            if "bigquery" in task_topic.lower() or "bigquery" in (ref_doc.get("title") or "").lower() and "사용자 추가" not in task_topic:
                title_str = f"[{current_project}] {group_name} 그룹({user_email}) BigQuery 권한({role_name}) 부여 작업"
            else:
                title_str = f"[{current_project}] {group_name} 그룹 신규 사용자({user_email}) 등록 작업"

            plan_data = {
                "target_name": f"{current_project}_{group_name}",
                "title": title_str,
                "ticket_id": f"BDP - [{current_project}] 발급예정",
                "requester": fields.get("요청자(확인자)") or f"{user_email.split('@')[0]} ({current_project} 담당)",
                "assignee": fields.get("처리담당자") or "운영 담당자 (클라우드운영)",
                "impact": "영향 범위 : 무중단(None) / 복구 방안 : 그룹 멤버 즉시 제외",
                "request_detail": f"[{current_project} 과제] 신규 담당자 투입에 따른 {group_name} 그룹({user_email}) 등록 및 {role_name} 권한 부여 요청의 건입니다.",
                "env_cloud": ref_doc.get("env_cloud", "GCP"),
                "project_account": gcp_project,
                "work_target": f"IAM Group ({group_name})",
                "work_time": work_time,
                "pre_work": f"1. {current_project} 그룹 기존 구성원 확인 및 백업\ngcloud identity groups memberships list --group-email={group_name}@samsung.com > backup_{current_project}_{group_name}.txt",
                "work_steps": f"1. {current_project} 신규 멤버 등록 실행\ngcloud identity groups memberships add --group-email={group_name}@samsung.com --member-email={user_email} --roles=MEMBER\n\n2. {current_project} 리소스 접근 권한({role_name}) 검증\ngcloud identity groups memberships check-transitive-membership --group-email={group_name}@samsung.com --member-email={user_email}",
                "rollback_plan": f"1. 비정상 발생 시 즉시 원복 실행\ngcloud identity groups memberships delete --group-email={group_name}@samsung.com --member-email={user_email} --quiet"
            }

        SessionStore.update_live_status(
            session=session,
            current_step="사내 표준 엑셀 서식(standard_work_plan_template.xlsx)에 데이터 매핑 및 파일 생성 중...",
            steps=[
                {"step": step1_desc, "status": "done"},
                {"step": "⚙️ 작업계획서 구조화 데이터(사전점검 · 실행절차 · 긴급복구 CLI) 생성 완료", "status": "done"},
                {"step": "📊 ExcelGenerator: 사내 원본 서식(.xlsx) 엑셀 파일 빌드 중...", "status": "running"}
            ]
        )

        for k, v in list(plan_data.items()):
            plan_data[k] = _normalize_cell_text(v)

        filename = await asyncio.to_thread(generate_work_plan_from_template, plan_data)
        final_steps = SessionStore.finish_live_status(session)
        session["state"] = "COMPLETED"
        session["last_plan_data"] = dict(plan_data)
        download_url = f"/api/download/{filename}"

        reply = (
            f"🎉 **[{current_project} 과제 전용 사내 원본 서식 작업계획서 엑셀 생성 완료!]**\n\n"
            f"사내 실제 표준 엑셀 양식(`standard_work_plan_template.xlsx`)에 **{current_project} 과제 런북 및 Firestore 운영 컨텍스트**를 반영하여 작성을 마쳤습니다.\n\n"
            f"• **과제명**: `{current_project}`\n"
            f"• **작업 명칭**: {plan_data.get('title')}\n"
            f"• **적용 대상 GCP 환경**: `{plan_data.get('project_account')}`\n"
            f"• **대상 그룹 및 사용자**: `{plan_data.get('work_target')}`\n"
            f"• **영향도 및 복구**: `{plan_data.get('impact')}`\n\n"
            f"아래 버튼을 눌러 결재 및 Jira 등록용 원본 서식 엑셀 파일을 다운로드하세요!"
        )

        session["history"].append({"role": "agent", "text": reply})
        return {
            "reply": reply,
            "state": "COMPLETED",
            "download_url": download_url,
            "filename": filename,
            "project_scope": current_project,
            "plan_data": plan_data,
            "references": session.get("referenced_docs", []),
            "firestore_references": session.get("firestore_docs", []),
            "subagent": self.SUBAGENT_NAME,
            "subagent_label": self.SUBAGENT_LABEL,
            "execution_steps": final_steps
        }
