import re
import time
import datetime
from typing import Dict, Any, Optional, List

from .outline_client import OutlineClient, detect_project_scope
from .firestore_client import FirestoreClient
from .session_store import SessionStore
from .subagents import (
    IntentRouter,
    WorkPlanHistorySubAgent,
    TechSupportQASubAgent,
    WorkPlanGeneratorSubAgent,
)


class DocumentGenAgent:
    """
    Supervisor Orchestrator Agent:
    사용자 입력의 의도를 분석(IntentRouter)하고 세션 상태(SessionStore)를 관리하며,
    기능별 전문 서브 에이전트(이력 조회 / 기술지원 Q&A / 작업계획서 생성)로 작업을 위임합니다.
    """

    def __init__(self):
        self.outline = OutlineClient()
        self.firestore = FirestoreClient()
        self.session_store = SessionStore()

        # 기능별 전문 서브 에이전트 초기화
        self.history_subagent = WorkPlanHistorySubAgent(self.outline)
        self.qa_subagent = TechSupportQASubAgent(self.outline, self.firestore)
        self.workplan_subagent = WorkPlanGeneratorSubAgent(self.outline, self.firestore)

    @property
    def sessions(self) -> Dict[str, Dict[str, Any]]:
        return self.session_store.sessions

    def get_session(self, session_id: str) -> Dict[str, Any]:
        return self.session_store.get(session_id)

    def list_sessions(self) -> List[Dict[str, Any]]:
        return self.session_store.list_sessions()

    def get_session_detail(self, session_id: str) -> Dict[str, Any]:
        return self.session_store.get_detail(session_id)

    def get_live_status(self, session_id: str) -> Dict[str, Any]:
        return self.session_store.get_live_status(session_id)

    def delete_session(self, session_id: str) -> bool:
        return self.session_store.delete(session_id)

    async def process_message(
        self,
        session_id: str,
        message: str,
        ai_config: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        session = self.get_session(session_id)
        msg_clean = message.strip()
        now_hm = datetime.datetime.now().strftime("%H:%M")

        # 1. 세션 초기화 명령어 처리
        if IntentRouter.is_reset_command(msg_clean):
            reset_reply = (
                "작업 세션을 초기화했습니다. 궁금한 작업 절차를 질문하시거나, 원하시는 작업계획서 작성을 요청해 주세요!\n"
                "(예: 'BigQuery 권한 부여 작업은 어떻게 해?' 또는 'DQA 사용자 추가 작업계획서 작성해줘')"
            )
            self.session_store.reset(session_id, reset_reply)
            return {
                "reply": reset_reply,
                "state": "IDLE",
                "session_id": session_id,
                "session_title": "새 대화",
                "download_url": None,
                "references": [],
                "firestore_references": []
            }

        # 첫 질문인 경우 세션 제목 자동 설정
        if not session.get("title") or session.get("title") == "새 대화":
            short_title = re.sub(r'\s+', ' ', msg_clean).strip()
            session["title"] = short_title[:34] + ("..." if len(short_title) > 34 else "")

        # UI 메시지 목록에 사용자 메시지 기록
        session.setdefault("ui_messages", []).append({
            "id": int(time.time() * 1000),
            "sender": "user",
            "text": msg_clean,
            "time": now_hm
        })

        # 서브 에이전트 라우팅 및 실행
        res = await self._dispatch_to_subagent(session, msg_clean, ai_config)

        # UI 메시지 목록에 에이전트 응답 기록 및 영구 저장
        session = self.get_session(session_id)
        session.setdefault("ui_messages", []).append({
            "id": int(time.time() * 1000) + 1,
            "sender": "bot",
            "text": res.get("reply", ""),
            "download_url": res.get("download_url"),
            "filename": res.get("filename"),
            "references": res.get("references", []),
            "firestore_references": res.get("firestore_references", []),
            "subagent": res.get("subagent"),
            "subagent_label": res.get("subagent_label"),
            "execution_steps": res.get("execution_steps", []),
            "time": datetime.datetime.now().strftime("%H:%M")
        })
        session["updated_at"] = time.time()
        self.session_store.save()

        res["session_id"] = session_id
        res["session_title"] = session.get("title", "새 대화")
        return res

    async def _dispatch_to_subagent(
        self,
        session: Dict[str, Any],
        msg_clean: str,
        ai_config: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """의도 및 입력 내용 충분성을 판별하여 적절한 서브 에이전트로 라우팅합니다."""
        detected_project = detect_project_scope(msg_clean)

        # Route 1: 작업계획서 목록/이력 조회 -> WorkPlanHistorySubAgent
        if IntentRouter.is_list_query(msg_clean):
            return await self.history_subagent.handle(session, msg_clean, detected_project)

        api_key = (ai_config or {}).get("apiKey", "").strip()
        model = (ai_config or {}).get("model", "gemini-3.5-flash-lite")
        key_kind = (ai_config or {}).get("activeKeyKind", "aistudio")
        project_id = (ai_config or {}).get("projectId", "")

        is_plan_req = IntentRouter.is_work_plan_request(msg_clean)
        has_email_in_msg = IntentRouter.has_email(msg_clean)

        # 완료(COMPLETED) 후 새 요청이거나 다른 과제의 작업계획서 요청 시 작업 슬롯 상태만 리셋
        if session["state"] == "COMPLETED":
            SessionStore.reset_task_slots(session)
        elif (
            session["state"] == "AWAITING_INFO"
            and is_plan_req
            and not has_email_in_msg
            and detected_project
            and detected_project != session.get("project_scope")
        ):
            SessionStore.reset_task_slots(session)

        if detected_project:
            session["project_scope"] = detected_project

        session["history"].append({"role": "user", "text": msg_clean})
        SessionStore.update_slots(session, msg_clean)

        # 통합 의도 및 입력 충분성 분류
        intent_info = IntentRouter.classify_intent(msg_clean, session)
        intent = intent_info.get("intent", "HOWTO_TECH_QA")
        completeness = intent_info.get("completeness") or {}

        # Route 2: 열린 자연어 어시스턴트 (작업 방법 설명 / 제품·개념 설명 / 대화 맥락 요약·공지문·코드리뷰 등 모든 자연어 요청)
        if intent in ("HOWTO_TECH_QA", "PRODUCT_GENERAL_QA", "CONVERSATIONAL_ASSIST"):
            return await self.qa_subagent.handle(
                session=session,
                msg_clean=msg_clean,
                current_project=session.get("project_scope"),
                api_key=api_key,
                model=model,
                key_kind=key_kind,
                project_id=project_id,
                intent_type=intent,
            )

        # Route 3-A: 작업계획서 작성 요청 — 내용 없음(WORKPLAN_UNDERSPECIFIED) -> 필수 정보 입력 요청
        if intent == "WORKPLAN_UNDERSPECIFIED":
            return await self.workplan_subagent.handle_idle_request(
                session=session,
                msg_clean=msg_clean,
                api_key=api_key,
                model=model,
                key_kind=key_kind,
                project_id=project_id,
            )

        # Route 3-B: 아래 내용을 바탕으로 작업계획서 작성 요청 — 내용이 일부 부족(WORKPLAN_PARTIAL_CONTENT) -> 내용 반영 후 부족한 항목만 요청
        if intent == "WORKPLAN_PARTIAL_CONTENT":
            return await self.workplan_subagent.handle_partial_content_request(
                session=session,
                msg_clean=msg_clean,
                completeness=completeness,
                api_key=api_key,
                model=model,
                key_kind=key_kind,
                project_id=project_id,
            )

        # Route 3-C: 충분한 작업 명세 제공, 이전 대화 기반 생성, 또는 슬롯 입력 완료(WORKPLAN_SUFFICIENT_CONTENT) -> 즉시 엑셀 생성
        if intent == "WORKPLAN_SUFFICIENT_CONTENT":
            if has_email_in_msg and not session.get("user_draft_text") and msg_clean.count("\n") < 4:
                return await self.workplan_subagent.handle_slot_and_generate(
                    session=session,
                    api_key=api_key,
                    model=model,
                    key_kind=key_kind,
                    project_id=project_id,
                    latest_user_msg=msg_clean,
                )
            effective_spec = completeness.get("combined_text") or msg_clean
            return await self.workplan_subagent.handle_direct_spec_generate(
                session=session,
                msg_clean=effective_spec,
                api_key=api_key,
                model=model,
                key_kind=key_kind,
                project_id=project_id,
            )

        return await self.qa_subagent.handle(
            session=session,
            msg_clean=msg_clean,
            current_project=session.get("project_scope"),
            api_key=api_key,
            model=model,
            key_kind=key_kind,
            project_id=project_id,
            intent_type="HOWTO_TECH_QA",
        )
