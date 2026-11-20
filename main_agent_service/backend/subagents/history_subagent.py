import asyncio
import logging
from typing import Dict, Any, Optional, List
from ..outline_client import OutlineClient, detect_all_project_scopes
from ..firestore_client import FirestoreClient
from ..gemini_client import GeminiClient
from ..ticket_repository import TicketRepository
from ..session_store import SessionStore
from .intent_router import IntentRouter

logger = logging.getLogger(__name__)


class WorkPlanHistorySubAgent:
    """과제별 최근 작업계획서 목록/이력 조회 및 기간별·다중 과제(Outline + Firestore 슬랙) 작업 내역 요약을 전담하는 서브 에이전트입니다."""

    SUBAGENT_NAME = "WorkPlanHistorySubAgent"
    SUBAGENT_LABEL = "📋 이력 조회 및 작업 요약 서브 에이전트 (WorkPlanHistorySubAgent)"

    def __init__(self, outline: OutlineClient, firestore: Optional[FirestoreClient] = None):
        self.outline = outline
        self.firestore = firestore

    async def handle(
        self,
        session: Dict[str, Any],
        msg_clean: str,
        detected_project: Optional[str] = None,
        ai_config: Optional[Dict[str, Any]] = None,
        intent_info: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        analyzed_projects = (intent_info or {}).get("target_projects") or []
        target_projects = analyzed_projects or detect_all_project_scopes(msg_clean)
        if not target_projects:
            fallback_proj = detected_project or session.get("project_scope") or "DQA"
            target_projects = [fallback_proj]

        current_project = target_projects[0]
        session["project_scope"] = current_project

        period_info = IntentRouter.parse_period_filter(msg_clean)
        is_summary_mode = (
            period_info.get("is_summary_request", False)
            or len(target_projects) > 1
            or any(k in msg_clean for k in ["요약", "정리", "현황", "이번주", "이번 주", "금주", "지난주", "이번달", "오늘"])
        )

        intent_reason = (intent_info or {}).get("reason") or ""
        # 1. 기간별 / 다중 과제 작업 내역 통합 요약 모드 (Outline 작업계획서 + Firestore 슬랙 운영 채널 통합)
        if is_summary_mode and self.firestore is not None:
            proj_label_str = ", ".join(target_projects)
            period_label = period_info["label"]
            start_date = period_info["start_date"]
            fallback_start = period_info["fallback_start_date"]
            end_date = period_info["end_date"]

            step1_text = f"🧠 질문 의도 분석: [기간별 작업 내역 요약] · 과제: {proj_label_str} · 기간: {period_label}"
            if intent_reason:
                step1_text += f" ({intent_reason})"
            step1_text += f" → {self.SUBAGENT_NAME}"

            SessionStore.init_live_status(
                session=session,
                subagent=self.SUBAGENT_NAME,
                subagent_label=self.SUBAGENT_LABEL,
                current_step=f"[{proj_label_str}] {period_label} Outline 작업계획서 및 Firestore 슬랙 운영 이력 통합 조회 중...",
                initial_steps=[
                    {"step": step1_text, "status": "done"},
                    {"step": f"📚 OutlineClient & 🔥 FirestoreClient: [{proj_label_str}] 작업계획서 및 슬랙 운영 스레드 병렬 조회", "status": "running"},
                    {"step": "📊 과제별 주요 작업·티켓·취약점 조치 내역 분류 및 요약 리포트 생성", "status": "pending"}
                ]
            )

            async def fetch_project_bundle(proj: str) -> Dict[str, Any]:
                outline_task = self.outline.get_recent_work_plans(proj, limit=12)
                fs_task = self.firestore.get_recent_project_activities(
                    proj, start_date=start_date, end_date=end_date, limit=8
                )
                raw_plans, fs_items = await asyncio.gather(outline_task, fs_task)

                # 해당 기간(start_date ~ end_date) 내 Outline 작업계획서 우선 선별, 부족 시 최근 7일(fallback_start) 보충
                strict_plans = [
                    p for p in raw_plans
                    if start_date <= str(p.get("date") or "") <= end_date
                ]
                recent_supp_plans = [
                    p for p in raw_plans
                    if fallback_start <= str(p.get("date") or "") < start_date
                ]
                selected_plans = strict_plans + (recent_supp_plans[:3] if len(strict_plans) < 2 else [])

                # 슬랙 활동도 주초(월/화 오전 등)라 건수가 적으면 최근 7일 내역으로 보충
                if len(fs_items) < 2 and fallback_start < start_date:
                    supp_fs = await self.firestore.get_recent_project_activities(
                        proj, start_date=fallback_start, end_date=end_date, limit=6
                    )
                    seen_fs_ids = {x.get("id") for x in fs_items}
                    for sf in supp_fs:
                        if sf.get("id") not in seen_fs_ids:
                            fs_items.append(sf)
                            seen_fs_ids.add(sf.get("id"))

                return {
                    "project": proj,
                    "strict_plans": strict_plans,
                    "supp_plans": recent_supp_plans[:3] if len(strict_plans) < 2 else [],
                    "selected_plans": selected_plans[:6],
                    "fs_items": fs_items[:7],
                }

            bundles = await asyncio.gather(*(fetch_project_bundle(p) for p in target_projects))

            all_ref_docs: List[Dict[str, Any]] = []
            all_fs_docs: List[Dict[str, Any]] = []
            for b in bundles:
                all_ref_docs.extend(b["selected_plans"][:4])
                all_fs_docs.extend(b["fs_items"][:4])

            session["last_listed_plans"] = all_ref_docs
            session["referenced_docs"] = all_ref_docs
            session["firestore_docs"] = all_fs_docs

            api_key = (ai_config or {}).get("apiKey", "").strip()
            model = (ai_config or {}).get("model", "gemini-4-hydrogen")
            key_kind = (ai_config or {}).get("activeKeyKind", "agentplatform")
            project_id = (ai_config or {}).get("projectId", "")
            effective_key = GeminiClient.resolve_api_key(api_key)

            SessionStore.update_live_status(
                session=session,
                current_step=f"[{proj_label_str}] 조회된 슬랙 스레드 {len(all_fs_docs)}건 · Outline 문서 {len(all_ref_docs)}건 요약 중...",
                steps=[
                    {"step": f"🧭 Supervisor · IntentRouter: 기간별 작업 내역 요약 감지 ({proj_label_str} · {period_label})", "status": "done"},
                    {"step": f"📚 Outline({len(all_ref_docs)}건) & 🔥 Firestore 슬랙({len(all_fs_docs)}건) 데이터 수집 완료", "status": "done"},
                    {"step": f"✨ {'Gemini (' + model + ')' if effective_key else '구조화 요약 엔진'}: 과제별 작업 내역 요약 리포트 생성", "status": "running"}
                ]
            )

            structured_report = self._build_structured_period_summary(
                bundles=bundles,
                period_info=period_info,
                target_projects=target_projects,
            )

            reply = structured_report
            if effective_key and (all_ref_docs or all_fs_docs):
                sys_prompt = (
                    "당신은 클라우드 인프라 및 빅데이터 플랫폼(DQA, DHS, SCOUTER, BDA) 운영 총괄 AI 어시스턴트입니다.\n"
                    "사용자가 특정 기간 및 과제의 작업 내역 요약을 요청했습니다.\n"
                    "제공된 [사내 Outline 작업계획서] 및 [Firestore 슬랙 운영 채널 논의 이력] 데이터만을 사실 근거로 삼아,\n"
                    "과제별(예: [DQA], [DHS])로 구분하여 (1) 핵심 완료/진행 작업 요약, (2) 보안 취약점/인프라 조치 사항(티켓 번호·일시·채널 명시), (3) 최근 작업계획서 등재 현황을 한눈에 파악하기 쉽게 마크다운으로 요약해 주세요."
                )
                usr_prompt = (
                    f"[사용자 요청]\n\"{msg_clean}\"\n\n"
                    f"[수집된 사내 실데이터 요약 원본]\n{structured_report}\n\n"
                    "위 실데이터를 바탕으로 과제별 핵심 작업 내역을 명확하고 체계적으로 요약해 주세요. (실제 존재하는 티켓 번호 BDP-..., 날짜, 슬랙 채널명을 정확히 유지하세요.)"
                )
                try:
                    ai_summary = await GeminiClient.generate_content(
                        prompt=usr_prompt,
                        api_key=effective_key,
                        model=model,
                        key_kind=key_kind,
                        project_id=project_id,
                        system_instruction=sys_prompt,
                    )
                    if ai_summary and len(ai_summary.strip()) > 80:
                        reply = ai_summary.strip()
                except Exception as e:
                    logger.warning("작업 내역 Gemini 요약 호출 실패 (구조화 리포트로 대체): %s", e)

            final_steps = SessionStore.finish_live_status(session)
            session["history"].append({"role": "user", "text": msg_clean})
            session["history"].append({"role": "agent", "text": reply})
            return {
                "reply": reply,
                "state": session["state"],
                "project_scope": current_project,
                "references": all_ref_docs,
                "firestore_references": all_fs_docs,
                "subagent": self.SUBAGENT_NAME,
                "subagent_label": self.SUBAGENT_LABEL,
                "execution_steps": final_steps
            }

        # 2. 기본 단일 과제 최근 작업계획서 목록 조회 모드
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

    @staticmethod
    def _build_structured_period_summary(
        bundles: List[Dict[str, Any]],
        period_info: Dict[str, Any],
        target_projects: List[str],
    ) -> str:
        proj_str = ", ".join(target_projects)
        period_label = period_info["label"]
        start_date = period_info["start_date"]

        lines: List[str] = [
            f"📊 **[{proj_str} 과제 · {period_label} 작업 내역 통합 요약]**\n",
            "사내 **Firestore 슬랙 운영 채널** 및 **Outline 위키 작업계획서**에서 실시간 집계한 과제별 주요 작업 및 이슈 내역입니다."
        ]

        for b in bundles:
            proj = b["project"]
            fs_items = b["fs_items"]
            strict_plans = b["strict_plans"]
            supp_plans = b["supp_plans"]

            lines.append(f"\n---\n### 🔹 [{proj} 과제] 주요 작업 및 운영 내역")

            # 1) 슬랙 운영 채널 & Jira 티켓 활동
            if fs_items:
                lines.append(f"#### 💬 1. 슬랙 운영 채널 및 Jira 티켓 진행 내역 ({len(fs_items)}건)")
                for idx, fd in enumerate(fs_items, start=1):
                    ch = fd.get("channel", "")
                    dt = fd.get("date", "")
                    replies = fd.get("reply_count", 0)
                    summary = fd.get("summary", "").replace("\n", " ").strip()
                    reply_tag = f" (댓글 {replies}개)" if replies > 0 else ""
                    lines.append(f"{idx}. **`[{dt}]` `#{ch}`** — {summary}{reply_tag}")

                    excerpt = (fd.get("matched_excerpt") or "").strip()
                    if excerpt and "• [" in excerpt:
                        bullet_lines = [ln.strip() for ln in excerpt.splitlines() if ln.strip().startswith("• [")]
                        for bl in bullet_lines[-4:]:
                            short_bl = bl[:240] + ("..." if len(bl) > 240 else "")
                            lines.append(f"   └ {short_bl}")
            else:
                lines.append(f"#### 💬 1. 슬랙 운영 채널 진행 내역\n• 해당 기간(`{start_date}` 이후)에 신규 등록된 주요 작업 스레드가 없습니다.")

            # 2) Outline 작업계획서 등재 내역
            if strict_plans:
                lines.append(f"\n#### 📄 2. Outline 작업계획서 등재 내역 ({period_label}, {len(strict_plans)}건)")
                for pl in strict_plans:
                    lines.append(f"• **`[{pl['date']}]` `{pl['ticket_id']}`** [{pl['title']}]({pl['url']})")
            elif supp_plans:
                lines.append(f"\n#### 📄 2. 최근 Outline 작업계획서 참고 내역 (최근 등재 {len(supp_plans)}건)")
                for pl in supp_plans:
                    lines.append(f"• **`[{pl['date']}]` `{pl['ticket_id']}`** [{pl['title']}]({pl['url']})")

        lines.append(
            "\n---\n"
            "💡 **후속 작업 안내**: 위 내역 중 특정 티켓이나 작업의 상세 절차가 궁금하시면 질문해 주시고, "
            "유사한 양식으로 신규 작업계획서(Excel) 생성이 필요하시면 **`[작업명] 작업계획서 작성해줘`**라고 말씀해 주세요."
        )
        return "\n".join(lines)
