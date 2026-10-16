import asyncio
from typing import Dict, Any, Optional
from ..outline_client import OutlineClient
from ..ticket_repository import TicketRepository
from ..session_store import SessionStore


class WorkPlanHistorySubAgent:
    """과제별 최근 작업계획서 목록/이력 조회를 전담하는 서브 에이전트입니다."""

    SUBAGENT_NAME = "WorkPlanHistorySubAgent"
    SUBAGENT_LABEL = "📋 이력 조회 서브 에이전트 (WorkPlanHistorySubAgent)"

    def __init__(self, outline: OutlineClient):
        self.outline = outline

    async def handle(
        self,
        session: Dict[str, Any],
        msg_clean: str,
        detected_project: Optional[str] = None
    ) -> Dict[str, Any]:
        if detected_project:
            session["project_scope"] = detected_project
        current_project = session.get("project_scope") or "DQA"

        SessionStore.init_live_status(
            session=session,
            subagent=self.SUBAGENT_NAME,
            subagent_label=self.SUBAGENT_LABEL,
            current_step=f"Outline 위키 '{current_project} 26년' 작업계획서 컬렉션 실시간 조회 중...",
            initial_steps=[
                {"step": f"🧭 Supervisor · IntentRouter: 목록 조회 의도 감지 ({current_project}) → {self.SUBAGENT_NAME} 라우팅", "status": "done"},
                {"step": f"📚 OutlineClient: 사내 위키 '{current_project} 26년' 폴더 최신 작업계획서 조회", "status": "running"},
                {"step": "📋 최신순 정렬 및 참조 문서 캐싱", "status": "pending"}
            ]
        )

        # 1순위: 사내 Outline 위키 실시간 조회 (운영업무 > 2. DevOps > 작업계획서 > 26년 폴더)
        outline_plans = await self.outline.get_recent_work_plans(current_project, limit=8)
        if outline_plans:
            tickets = outline_plans
            source_desc = f"사내 Outline 위키 (`작업계획서 > {current_project} 26년`)에서 실시간 조회된 최신 작업계획서 내역입니다:"
            ref_docs = outline_plans[:5]
            session["last_listed_plans"] = outline_plans
            SessionStore.update_live_status(
                session=session,
                current_step=f"조회된 {len(tickets)}건의 최신 작업계획서 목록 포맷팅 중...",
                steps=[
                    {"step": f"🧭 Supervisor · IntentRouter: 목록 조회 의도 감지 ({current_project}) → {self.SUBAGENT_NAME} 라우팅", "status": "done"},
                    {"step": f"📚 OutlineClient: '{current_project} 26년' 최신 작업계획서 {len(tickets)}건 실시간 조회 완료", "status": "done"},
                    {"step": "📋 최신순 정렬 및 후속 참조용 세션 캐싱 완료", "status": "running"}
                ]
            )
        else:
            # 2순위 폴백: 로컬 티켓 분석 엑셀 DB 조회
            tickets = await asyncio.to_thread(TicketRepository.get_recent_tickets, current_project, 8)
            source_desc = "사내 작업계획서 로컬 데이터베이스에서 조회된 최근 작업 내역입니다:"
            ref_docs = []
            SessionStore.update_live_status(
                session=session,
                current_step=f"로컬 티켓 DB에서 {len(tickets)}건 조회 완료...",
                steps=[
                    {"step": f"🧭 Supervisor · IntentRouter: 목록 조회 의도 감지 ({current_project}) → {self.SUBAGENT_NAME} 라우팅", "status": "done"},
                    {"step": f"🗄️ TicketRepository: 로컬 작업계획서 DB에서 {len(tickets)}건 조회 완료", "status": "done"},
                    {"step": "📋 최신순 목록 포맷팅 완료", "status": "running"}
                ]
            )

        if tickets:
            ticket_rows = "\n".join([
                f"{idx+1}. **`[{t['ticket_id']}]`** {t['title']}\n   • **일자**: `{t['date']}` | **대상 과제**: `{current_project}`"
                for idx, t in enumerate(tickets)
            ])
            reply = (
                f"📋 **[{current_project} 과제 최근 작업계획서 목록 (최신순 {len(tickets)}건)]**\n\n"
                f"{source_desc}\n\n"
                f"{ticket_rows}\n\n"
                f"---\n"
                f"💡 **안내**: 위 작업 중 궁금한 항목을 질문하시거나 참고하여 새 작업계획서를 작성하실 수 있습니다.\n"
                f"예: *'2번 작업과 유사하게 작업계획서 작성해줘'* 또는 *'BigQuery 권한 부여 작업은 어떻게 해야 해?'*"
            )
        else:
            reply = f"현재 `{current_project}` 과제에 등록된 최근 작업계획서 내역을 찾지 못했습니다. 신규 작업계획서 작성을 도와드릴까요?"

        final_steps = SessionStore.finish_live_status(session)
        session["history"].append({"role": "user", "text": msg_clean})
        session["history"].append({"role": "agent", "text": reply})
        return {
            "reply": reply,
            "state": session["state"],
            "project_scope": current_project,
            "references": ref_docs,
            "subagent": self.SUBAGENT_NAME,
            "subagent_label": self.SUBAGENT_LABEL,
            "execution_steps": final_steps
        }
