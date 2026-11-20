import os
import re
import json
import time
import datetime
from typing import Dict, Any, Optional, List

from .outline_client import OutlineClient, detect_project_scope
from .firestore_client import FirestoreClient
from .gemini_client import GeminiClient, DEFAULT_GCP_PROJECT
from .session_store import SessionStore
from .subagents import (
    IntentRouter,
    WorkPlanHistorySubAgent,
    TechSupportQASubAgent,
    WorkPlanGeneratorSubAgent,
    OnboardingSubAgent,
)

AI_CONFIG_FILE = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "data", "server_ai_config.json")
)


class DocumentGenAgent:
    """
    Supervisor Orchestrator Agent:
    사용자 입력의 의도를 분석(IntentRouter)하고 세션 상태(SessionStore)를 관리하며,
    기능별 전문 서브 에이전트(이력 조회 / 신규 인력 온보딩 / 기술지원 Q&A / 작업계획서 생성)로 작업을 위임합니다.
    또한 메인 Agent 서버 차원에서 AI 모델 및 API Key 설정을 중앙 관리하여,
    별도로 동작하는 온보딩 서비스(Port 8001)의 다중 사용자들이 별도 키 설정 없이 URL만으로 즉시 이용할 수 있게 지원합니다.
    """

    def __init__(self):
        self.outline = OutlineClient()
        self.firestore = FirestoreClient()
        self.session_store = SessionStore()
        self.server_ai_config = self._load_server_ai_config()

        # 기능별 전문 서브 에이전트 초기화
        self.history_subagent = WorkPlanHistorySubAgent(self.outline, self.firestore)
        self.onboarding_subagent = OnboardingSubAgent(self.outline, self.firestore)
        self.qa_subagent = TechSupportQASubAgent(self.outline, self.firestore)
        self.workplan_subagent = WorkPlanGeneratorSubAgent(self.outline, self.firestore)

    def _load_server_ai_config(self) -> Dict[str, Any]:
        default_key = (
            os.getenv("GEMINI_API_KEY")
            or os.getenv("GOOGLE_API_KEY")
            or os.getenv("VERTEX_GEMINI_API_KEY")
            or os.getenv("VERTEX_API_KEY")
            or ""
        ).strip()
        default_kind = os.getenv(
            "GEMINI_KEY_KIND",
            "aistudio" if default_key.startswith("AIza") else "agentplatform"
        )
        default_cfg = {
            "activeKeyKind": default_kind,
            "aiStudioKey": default_key if default_kind == "aistudio" else "",
            "agentPlatformKey": default_key if default_kind == "agentplatform" else "",
            "model": os.getenv("GEMINI_MODEL", "gemini-4-hydrogen"),
            "projectId": os.getenv("GOOGLE_CLOUD_PROJECT", os.getenv("FIRESTORE_PROJECT_ID", DEFAULT_GCP_PROJECT)),
            "useWebSearch": False,
        }
        try:
            if os.path.isfile(AI_CONFIG_FILE):
                with open(AI_CONFIG_FILE, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                if isinstance(saved, dict):
                    return {**default_cfg, **saved}
        except Exception:
            pass
        return default_cfg

    def save_server_ai_config(self, cfg: Dict[str, Any]) -> Dict[str, Any]:
        """메인 Agent에서 설정한 AI 모델/API 키를 서버 중앙 설정으로 저장합니다."""
        merged = {**self.server_ai_config, **(cfg or {})}
        self.server_ai_config = merged
        try:
            os.makedirs(os.path.dirname(AI_CONFIG_FILE), exist_ok=True)
            with open(AI_CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(merged, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        return self.get_public_ai_config()

    def get_public_ai_config(self) -> Dict[str, Any]:
        """메인 Agent 상태 표시용 요약 정보를 반환합니다."""
        cfg = self.server_ai_config or {}
        kind = cfg.get("activeKeyKind", "agentplatform")
        active_key = cfg.get("agentPlatformKey") if kind == "agentplatform" else cfg.get("aiStudioKey")
        if not active_key:
            active_key = GeminiClient.resolve_api_key("")
        return {
            "activeKeyKind": kind,
            "model": cfg.get("model", "gemini-4-hydrogen"),
            "projectId": cfg.get("projectId", DEFAULT_GCP_PROJECT),
            "useWebSearch": bool(cfg.get("useWebSearch", False)),
            "hasServerApiKey": bool(active_key),
        }

    def resolve_effective_ai_config(self, client_cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """
        요청에 포함된 ai_config가 있으면 우선 사용하고(단, 메인 Agent에서 새 키를 보낸 경우 서버 중앙 설정도 자동 갱신),
        온보딩 서비스 등 외부 다중 사용자 요청처럼 ai_config가 비어 있으면 메인 Agent의 서버 중앙 설정을 자동 적용합니다.
        """
        srv = self.server_ai_config or {}
        c_cfg = client_cfg or {}

        client_key = (c_cfg.get("apiKey") or "").strip()
        if client_key:
            kind = c_cfg.get("activeKeyKind") or srv.get("activeKeyKind", "agentplatform")
            updated = {
                "activeKeyKind": kind,
                "aiStudioKey": client_key if kind == "aistudio" else srv.get("aiStudioKey", ""),
                "agentPlatformKey": client_key if kind == "agentplatform" else srv.get("agentPlatformKey", ""),
                "model": c_cfg.get("model") or srv.get("model", "gemini-4-hydrogen"),
                "projectId": c_cfg.get("projectId") or srv.get("projectId", DEFAULT_GCP_PROJECT),
                "useWebSearch": bool(c_cfg.get("useWebSearch", srv.get("useWebSearch", False))),
            }
            if updated != srv:
                self.save_server_ai_config(updated)
            return {
                "apiKey": client_key,
                "model": updated["model"],
                "activeKeyKind": kind,
                "projectId": updated["projectId"],
                "useWebSearch": updated["useWebSearch"],
            }

        kind = c_cfg.get("activeKeyKind") or srv.get("activeKeyKind", "agentplatform")
        srv_key = (
            srv.get("agentPlatformKey")
            if kind == "agentplatform"
            else srv.get("aiStudioKey")
        ) or ""
        return {
            "apiKey": srv_key.strip(),
            "model": c_cfg.get("model") or srv.get("model", "gemini-4-hydrogen"),
            "activeKeyKind": kind,
            "projectId": c_cfg.get("projectId") or srv.get("projectId", DEFAULT_GCP_PROJECT),
            "useWebSearch": bool(c_cfg.get("useWebSearch", srv.get("useWebSearch", False))),
        }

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
        ai_config: Optional[Dict[str, Any]] = None,
        onboarding_context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        session = self.get_session(session_id)
        msg_clean = message.strip()
        now_hm = datetime.datetime.now().strftime("%H:%M")

        # 온보딩 서비스(Port 8001)로부터 인입된 요청인 경우 세션 메타데이터 및 컨텍스트 동기화
        if onboarding_context and isinstance(onboarding_context, dict):
            session["source_service"] = onboarding_context.get("source", "onboarding_service")
            ctx_proj = (onboarding_context.get("project_scope") or "").upper()
            if ctx_proj in ("DQA", "DHS", "SCOUTER") and not detect_project_scope(msg_clean):
                session["project_scope"] = ctx_proj
            viewing_doc_id = (onboarding_context.get("viewing_doc_id") or "").strip()
            if viewing_doc_id:
                doc_detail = await self.outline.get_document_detail(viewing_doc_id)
                if doc_detail.get("success") and doc_detail.get("text"):
                    pinned_doc = {
                        "id": doc_detail["id"],
                        "project": ctx_proj if ctx_proj in ("DQA", "DHS", "SCOUTER") else "COMMON",
                        "title": doc_detail["title"],
                        "url": doc_detail["url"],
                        "content": doc_detail["text"][:3500],
                        "source": f"온보딩 화면 열람 문서 ({doc_detail['title']})",
                    }
                    existing_refs = session.get("referenced_docs") or []
                    session["referenced_docs"] = [pinned_doc] + [
                        r for r in existing_refs if r.get("id") != pinned_doc["id"]
                    ][:4]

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

        # 첫 질문인 경우 세션 제목 자동 설정 (온보딩 서비스 연동 질문은 [🎓온보딩] 접두어 부여)
        if not session.get("title") or session.get("title") == "새 대화":
            short_title = re.sub(r'\s+', ' ', msg_clean).strip()
            prefix = "[🎓온보딩] " if session.get("source_service") == "onboarding_service" else ""
            session["title"] = prefix + short_title[:30] + ("..." if len(short_title) > 30 else "")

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
        effective_cfg = self.resolve_effective_ai_config(ai_config)
        api_key = (effective_cfg.get("apiKey") or "").strip()
        model = effective_cfg.get("model") or "gemini-4-hydrogen"
        key_kind = effective_cfg.get("activeKeyKind") or "agentplatform"
        project_id = effective_cfg.get("projectId") or DEFAULT_GCP_PROJECT
        use_web_search = bool(effective_cfg.get("useWebSearch", False))
        has_email_in_msg = IntentRouter.has_email(msg_clean)

        SessionStore.init_live_status(
            session=session,
            subagent="Supervisor",
            subagent_label="🧠 질문 의도 분석 및 서브 에이전트 라우팅 (Supervisor)",
            current_step="질문 의도, 대상 과제, 핵심 검색 키워드를 분석하는 중...",
            initial_steps=[
                {"step": "🧠 Supervisor · IntentRouter: 질문 의도·대상 과제·핵심 검색어 분석 중...", "status": "running"}
            ],
        )

        # 통합 하이브리드 의도 분석 (Fast-Path 규칙 + Gemini LLM 의미 분석 + 규칙 폴백)
        SessionStore.update_slots(session, msg_clean)
        intent_info = await IntentRouter.analyze_intent_hybrid(
            msg=msg_clean,
            session=session,
            api_key=api_key,
            model=model,
            key_kind=key_kind,
            project_id=project_id,
        )
        intent = intent_info.get("intent", "HOWTO_TECH_QA")
        completeness = intent_info.get("completeness") or {}
        target_projects = intent_info.get("target_projects") or []
        detected_project = target_projects[0] if target_projects else detect_project_scope(msg_clean)
        is_plan_req = intent.startswith("WORKPLAN_")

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
        session["last_intent_analysis"] = intent_info

        # Route 1: 작업계획서 목록/이력 조회 및 기간별 작업 내역 요약 -> WorkPlanHistorySubAgent
        if intent == "HISTORY_LIST":
            return await self.history_subagent.handle(
                session,
                msg_clean,
                detected_project,
                ai_config=effective_cfg,
                intent_info=intent_info,
            )

        # Route 2-A: 신규 투입 인력 온보딩 / 과제 전반(DQA · DHS · SCOUTER · 공통) 브리핑 -> OnboardingSubAgent
        if intent == "ONBOARDING_GUIDE":
            return await self.onboarding_subagent.handle(
                session=session,
                msg_clean=msg_clean,
                current_project=session.get("project_scope"),
                api_key=api_key,
                model=model,
                key_kind=key_kind,
                project_id=project_id,
            )

        # Route 2-B: 열린 자연어 어시스턴트 (작업 방법 설명 / 제품·개념 설명 / 대화 맥락 요약·공지문·코드리뷰 등 모든 자연어 요청)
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
                use_web_search=use_web_search,
                intent_info=intent_info,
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
