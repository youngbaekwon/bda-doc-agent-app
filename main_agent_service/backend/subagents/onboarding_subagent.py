import re
import asyncio
import logging
from typing import Dict, Any, Optional, List
from ..outline_client import (
    OutlineClient,
    detect_project_scope,
    detect_all_project_scopes,
    PROJECT_ONBOARDING_PROFILES,
)
from ..firestore_client import FirestoreClient
from ..gemini_client import GeminiClient
from ..session_store import SessionStore

logger = logging.getLogger(__name__)


class OnboardingSubAgent:
    """
    신규 투입 인력 온보딩 및 과제 전반(DQA · DHS · SCOUTER · 공통 환경 세팅) 업무 파악 전문 서브 에이전트.
    단순 작업계획서 폴더에 국한하지 않고, Outline 위키 내 해당 과제 전체 폴더
    (0. 프로젝트 관리, Onboarding, 1. Service > DQA/Scouter/DHS, 2. DevOps > Cloud(Infra), 91. 인수인계 등)의
    문서와 Firestore 슬랙 운영 히스토리를 종합하여 체계적인 온보딩 가이드를 생성합니다.
    """

    SUBAGENT_NAME = "OnboardingSubAgent"
    SUBAGENT_LABEL = "🎓 신규 인력 온보딩 가이드 서브 에이전트 (OnboardingSubAgent)"

    def __init__(self, outline: OutlineClient, firestore: FirestoreClient):
        self.outline = outline
        self.firestore = firestore

    @staticmethod
    def detect_onboarding_topic(msg: str) -> str:
        """사용자 질문에서 중점 온보딩 테마를 판별합니다."""
        q = msg.lower()
        if any(k in q for k in ["환경 세팅", "환경세팅", "체크리스트", "check list", "day-1", "day1", "vdi", "sbc", "rbs", "it4u", "초기 세팅", "계정 신청"]):
            return "ENV_SETUP"
        if any(k in q for k in ["아키텍처", "architecture", "구조", "네이밍", "naming", "gcp 프로젝트", "프로젝트 구성", "용어", "glossary", "cl/regular"]):
            return "ARCH_INFRA"
        if any(k in q for k in ["모니터링", "monitoring", "알람", "alert", "niffler", "grafana", "slo", "sli", "장애", "점검", "일일 점검", "헬스체크"]):
            return "MONITORING_OPS"
        if any(k in q for k in ["iam", "그룹", "권한 그룹", "유저 리스트", "슬랙", "채널", "slack", "커뮤니케이션", "담당자"]):
            return "IAM_CHANNELS"
        return "FULL_BRIEFING"

    async def handle(
        self,
        session: Dict[str, Any],
        msg_clean: str,
        current_project: Optional[str],
        api_key: str,
        model: str,
        key_kind: str,
        project_id: str,
    ) -> Dict[str, Any]:
        effective_key = GeminiClient.resolve_api_key(api_key)
        mentioned_projects = detect_all_project_scopes(msg_clean)
        target_project = (
            mentioned_projects[0]
            if len(mentioned_projects) == 1
            else ("ALL" if len(mentioned_projects) > 1 else (current_project or "ALL"))
        )
        if any(k in msg_clean.lower() for k in ["공통", "환경 세팅", "환경세팅", "체크리스트", "전체 과제", "3개 과제", "dqa, dhs, scouter"]):
            if len(mentioned_projects) != 1:
                target_project = "ALL"

        topic = self.detect_onboarding_topic(msg_clean)
        scope_display = f"{target_project} 과제" if target_project in ("DQA", "DHS", "SCOUTER") else "전체 과제 (DQA · DHS · SCOUTER · 공통)"

        step1_desc = f"🧭 Supervisor · IntentRouter: [신규 인력 온보딩 / 과제 전반 가이드 ({scope_display})] 감지 → {self.SUBAGENT_NAME} 라우팅"
        SessionStore.init_live_status(
            session=session,
            subagent=self.SUBAGENT_NAME,
            subagent_label=self.SUBAGENT_LABEL,
            current_step=f"Outline 위키 [{scope_display}] 전체 문서 트리(Service · 인수인계 · Onboarding · DevOps) 및 슬랙 이력 탐색 중...",
            initial_steps=[
                {"step": step1_desc, "status": "done"},
                {"step": f"📚 OutlineClient: {scope_display} 전반 문서(아키텍처·인수인계·모니터링·네이밍·작업계획서) 및 Firestore 슬랙 이력 수집", "status": "running"},
                {"step": "🎓 과제 전반 문서 기반 맞춤형 온보딩 브리핑 합성", "status": "pending"},
            ]
        )

        # 1. Outline 과제 전반 컨텍스트 + 키워드 검색 + Firestore 슬랙 최근 운영 스레드 병렬 수집
        onboarding_ctx_task = self.outline.get_project_onboarding_context(
            project_scope=target_project,
            topic=topic,
            fetch_live_content=True,
        )
        search_task = self.outline.search_documents(
            msg_clean,
            project_scope=target_project if target_project in ("DQA", "DHS", "SCOUTER") else None,
            strict_project_filter=False,
        )
        fs_proj = target_project if target_project in ("DQA", "DHS", "SCOUTER") else "DQA"
        fs_task = self.firestore.get_recent_project_activities(
            project_scope=fs_proj,
            start_date="2026-10-01",
            limit=5,
        )

        onboarding_ctx, search_res, fs_list = await asyncio.gather(
            onboarding_ctx_task, search_task, fs_task
        )

        core_docs = onboarding_ctx.get("core_documents", [])
        discovered_tree_docs = onboarding_ctx.get("discovered_tree_docs", {})
        recent_workplans = onboarding_ctx.get("recent_workplans", {})
        searched_docs = search_res.get("documents", [])
        firestore_docs = (fs_list or [])[:4]

        # 참조 문서(references) 통합: Outline 과제 전반 핵심 문서 우선 배치 + 검색 문서 + 대표 작업계획서
        combined_refs: List[Dict[str, Any]] = []
        seen_urls = set()

        # 대상 과제의 핵심 문서를 먼저 배치하고 공통 문서를 이어서 배치
        ordered_core = sorted(
            core_docs,
            key=lambda d: (0 if d.get("project") == target_project else (1 if d.get("project") != "COMMON" else 2))
        )
        for doc in ordered_core + searched_docs:
            u = doc.get("url")
            if u and u not in seen_urls:
                seen_urls.add(u)
                combined_refs.append({
                    "id": doc.get("id"),
                    "project": doc.get("project", target_project),
                    "title": doc.get("title"),
                    "url": u,
                    "source": doc.get("source") or f"Outline ({doc.get('project', '공통')})",
                    "content": (doc.get("content") or doc.get("summary") or "")[:1800],
                })

        for proj_k, plans in recent_workplans.items():
            for p in plans[:2]:
                u = p.get("url")
                if u and u not in seen_urls:
                    seen_urls.add(u)
                    combined_refs.append(p)

        step2_done = (
            f"📚 Outline 과제 전반 핵심 문서 {len(core_docs)}건 · 하위 트리 문서 {sum(len(v) for v in discovered_tree_docs.values())}건 · "
            f"슬랙 운영 이력 {len(firestore_docs)}건 수집 완료"
        )
        step3_running = (
            f"✨ Gemini ({model}): Outline 과제 전체 문서 기반 온보딩 가이드 작성 중..."
            if effective_key
            else "🎓 사내 Outline 과제 전체 지식베이스 기반 구조화 온보딩 가이드 생성 중..."
        )
        SessionStore.update_live_status(
            session=session,
            current_step=step3_running,
            steps=[
                {"step": step1_desc, "status": "done"},
                {"step": step2_done, "status": "done"},
                {"step": step3_running, "status": "running"},
            ]
        )

        session["referenced_docs"] = combined_refs[:10]
        session["firestore_docs"] = firestore_docs

        # 2. Gemini API가 활성화된 경우 LLM 합성 시도 (실패/권한 오류 시 즉시 정밀 구조화 브리핑으로 폴백)
        if effective_key:
            doc_context_str = "\n\n".join([
                f"### [{d.get('project')}] {d.get('title')} ({d.get('category_label', '')})\n"
                f"- URL: {d.get('url')}\n"
                f"- 핵심 요약: {d.get('summary', '')}\n"
                f"- 본문 발췌:\n{(d.get('content') or '')[:1200]}"
                for d in ordered_core[:12]
            ])
            fs_context_str = "\n".join([
                f"- [#{fd.get('channel')}] ({fd.get('created_at')}) {fd.get('summary') or fd.get('title')}"
                for fd in firestore_docs
            ])
            sys_prompt = (
                "당신은 삼성전자 빅데이터 플랫폼(DQA, DHS, SCOUTER) 신규 투입 인력의 빠른 업무 적응을 돕는 온보딩 멘토 AI 에이전트입니다.\n"
                "단순히 작업계획서만 나열하지 말고, Outline 위키의 과제 전반(0. 프로젝트 관리, Onboarding, 1. Service, 2. DevOps, 91. 인수인계)에서 수집된 "
                "아키텍처, GCP 프로젝트 구조, Gateway/서버 정보, IAM 그룹, 슬랙 채널, 일일 모니터링/SLO 기준, 티켓/배포 원칙을 체계적이고 읽기 쉽게 정리해 주세요.\n"
                "문서 제목을 언급할 때는 반드시 마크다운 링크 `[문서명](URL)` 형식으로 바로 클릭해서 원문을 볼 수 있게 제공하세요."
            )
            usr_prompt = (
                f"[Outline 과제 전반 핵심 문서 컨텍스트]\n{doc_context_str}\n\n"
                f"[최근 슬랙 운영 히스토리 요약]\n{fs_context_str or '(최근 슬랙 스레드 없음)'}\n\n"
                f"[사용자 온보딩 요청]\n\"{msg_clean}\"\n\n"
                "신규 투입 인력이 한눈에 업무를 파악할 수 있도록 체계적인 마크다운 온보딩 브리핑을 작성해 주세요."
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
                        "project_scope": target_project if target_project != "ALL" else current_project,
                        "references": combined_refs[:10],
                        "firestore_references": firestore_docs,
                        "model_used": model,
                        "subagent": self.SUBAGENT_NAME,
                        "subagent_label": self.SUBAGENT_LABEL,
                        "execution_steps": final_steps,
                    }
            except Exception as e:
                logger.warning("OnboardingSubAgent Gemini 호출 실패 (내장 구조화 합성기로 폴백): %s", e)

        # 3. Outline 과제 전체 문서 기반 정밀 온보딩 브리핑 합성 (Gemini 미설정/403 시에도 완벽 동작)
        reply = self._build_structured_onboarding_reply(
            target_project=target_project,
            topic=topic,
            onboarding_ctx=onboarding_ctx,
            firestore_docs=firestore_docs,
            msg_clean=msg_clean,
        )
        final_steps = SessionStore.finish_live_status(session)
        session["history"].append({"role": "agent", "text": reply})

        return {
            "reply": reply,
            "state": session["state"],
            "project_scope": target_project if target_project in ("DQA", "DHS", "SCOUTER") else current_project,
            "references": combined_refs[:10],
            "firestore_references": firestore_docs,
            "model_used": "outline-project-wide-onboarding-engine",
            "subagent": self.SUBAGENT_NAME,
            "subagent_label": self.SUBAGENT_LABEL,
            "execution_steps": final_steps,
        }

    def _build_structured_onboarding_reply(
        self,
        target_project: str,
        topic: str,
        onboarding_ctx: Dict[str, Any],
        firestore_docs: List[Dict[str, Any]],
        msg_clean: str,
    ) -> str:
        common_prof = onboarding_ctx.get("common_profile") or PROJECT_ONBOARDING_PROFILES["COMMON"]
        all_profiles = onboarding_ctx.get("all_profiles") or PROJECT_ONBOARDING_PROFILES
        core_docs = onboarding_ctx.get("core_documents") or []
        discovered_tree = onboarding_ctx.get("discovered_tree_docs") or {}
        recent_workplans = onboarding_ctx.get("recent_workplans") or {}

        lines: List[str] = []

        # Case A: 특정 단일 과제 (DQA / DHS / SCOUTER) 집중 온보딩 브리핑
        if target_project in ("DQA", "DHS", "SCOUTER"):
            prof = all_profiles[target_project]
            proj_docs = [d for d in core_docs if d.get("project") == target_project]
            common_docs = [d for d in core_docs if d.get("project") == "COMMON"]
            tree_docs = discovered_tree.get(target_project, [])
            w_plans = recent_workplans.get(target_project, [])

            topic_badge_map = {
                "FULL_BRIEFING": "종합 온보딩 브리핑 (Outline 과제 전체 문서 통합)",
                "ARCH_INFRA": "아키텍처 · GCP 프로젝트 · 인프라 & 네이밍 가이드",
                "MONITORING_OPS": "일일 모니터링 · SLO/SLI · 알람 및 장애 대응 가이드",
                "IAM_CHANNELS": "IAM 권한 그룹 · 슬랙 채널 · 담당자 및 접속 가이드",
                "ENV_SETUP": "Day-1 필수 환경 세팅 · VDI/방화벽 · 티켓/배포 수칙",
            }
            lines.append(f"## 🎓 [{prof['name']}] {topic_badge_map.get(topic, '종합 온보딩 브리핑')}\n")
            lines.append(
                f"> 💡 **작업계획서 폴더뿐만 아니라 Outline 위키 내 `{target_project}` 과제 전체 폴더** "
                f"(`1. Service`, `91. 인수인계`, `Onboarding`, `0. 프로젝트 관리`, `2. DevOps`)의 문서와 슬랙 운영 이력을 종합한 가이드입니다.\n"
            )

            # 1. 과제 개요 및 아키텍처
            lines.append(f"### 1️⃣ 과제 개요 및 핵심 역할")
            lines.append(f"{prof['overview']}\n")

            # 2. 환경별 GCP 프로젝트 맵
            lines.append(f"### 2️⃣ `{target_project}` GCP 프로젝트 구성 (DEV / STG / PRD)")
            lines.append("| 도메인 구분 | 개발계 (`DEV`) | 검증계 (`STG`) | 운영계 (`PRD`) |")
            lines.append("| :--- | :--- | :--- | :--- |")
            for row in prof.get("gcp_projects", []):
                lines.append(f"| **{row['domain']}** | `{row['dev']}` | `{row['stg']}` | `{row['prd']}` |")
            lines.append("")

            # 3. 주요 인프라 / Gateway / 접속 정보
            lines.append(f"### 3️⃣ 주요 Gateway · 서버 · 인프라 현황")
            for item in prof.get("gateways_and_infra", []):
                lines.append(f"- {item}")
            lines.append(
                "- **GCP 리소스 네이밍 규칙**: `{과제}-{환경(p/s/d)}-{도메인(host/data/service/ingest)}-{리소스타입(ce/sql/cs/sec/net)}-{서비스명}-{리전(an3a)}-{순번(001)}`"
            )
            lines.append("")

            # 4. IAM 그룹 및 슬랙 채널
            lines.append(f"### 4️⃣ IAM 권한 그룹 및 필수 슬랙(Slack) 채널")
            lines.append("**🔐 주요 GCP IAM 그룹 (`@org.bigdata.samsung.com`)**")
            for grp in prof.get("iam_groups", []):
                lines.append(f"- {grp}")
            lines.append("\n**💬 주요 슬랙 채널 (업무 요청 · 알람 수신)**")
            for ch in prof.get("slack_channels", []):
                lines.append(f"- {ch}")
            lines.append("")

            # 5. 일일 모니터링 / SLO·SLI / 주요 운영 업무
            lines.append(f"### 5️⃣ 상시 모니터링 · SLO/SLI · 주요 운영 업무")
            for op in prof.get("routine_and_ops", []):
                lines.append(f"- {op}")
            lines.append("")

            # 6. Outline 과제 전반 필독 문서 맵 (클릭 시 바로 이동)
            lines.append(f"### 6️⃣ Outline `{target_project}` 과제 전반 필독 문서 (바로가기)")
            for d in proj_docs:
                lines.append(f"- 📄 **[{d['title']}]({d['url']})** *({d.get('category_label', '과제 문서')})* — {d.get('summary', '')}")

            # 트리에서 추가 발견된 하위 문서 표시
            known_ids = {d["id"] for d in proj_docs}
            extra_tree = [td for td in tree_docs if td["id"] not in known_ids]
            if extra_tree:
                lines.append(f"\n**📂 Outline `{target_project}` 폴더 내 추가 하위 문서 ({len(extra_tree)}건)**")
                for td in extra_tree[:8]:
                    lines.append(f"- 🔗 [{td['title']}]({td['url']}) (`{td.get('path', '')}`)")
            lines.append("")

            # 7. 최근 실제 수행된 작업계획서 & 슬랙 운영 히스토리
            if w_plans:
                lines.append(f"### 7️⃣ 최근 `{target_project}` 실제 작업계획서 샘플 (실무 레퍼런스)")
                for wp in w_plans[:4]:
                    lines.append(f"- 📋 `[{wp.get('date')}]` `[{wp.get('ticket_id')}]` [{wp.get('title')}]({wp.get('url')})")
                lines.append("")

            if firestore_docs:
                lines.append(f"### 8️⃣ 최근 `{target_project}` 슬랙 채널 실무 논의 이력 (Firestore)")
                for fd in firestore_docs[:3]:
                    lines.append(
                        f"- 💬 **`#{fd.get('channel')}`** ({fd.get('created_at')}, 작성자: `{fd.get('author')}`) — "
                        f"{fd.get('summary') or fd.get('title')}"
                    )
                lines.append("")

            # 8. 공통 Day-1 체크리스트 & 티켓 원칙 요약
            lines.append("### 9️⃣ 신규 인력 공통 Day-1 체크리스트 & 티켓/배포 원칙")
            for rule in common_prof.get("ticket_and_deploy_rules", [])[:4]:
                lines.append(f"- {rule}")
            for cd in common_docs[:3]:
                lines.append(f"- 📘 **[{cd['title']}]({cd['url']})** — {cd.get('summary', '')}")

            lines.append(
                "\n---\n"
                f"💡 **다음 단계로 무엇을 확인해 볼까요?**\n"
                f"- 상단의 **`🎓 온보딩 센터`** 버튼을 누르시면 **공통 환경 세팅 / DQA / DHS / SCOUTER** 전체 문서를 탭별로 비교하며 열람하실 수 있습니다.\n"
                f"- `{target_project}` 과제의 세부 주제(예: `\"{target_project} 장애시 점검 항목 상세히 알려줘\"`, `\"{target_project} 최근 작업 내역 요약해줘\"`, `\"{target_project} 권한 신청 절차 알려줘\"`)를 질문해 주세요!"
            )
            return "\n".join(lines)

        # Case B: 전체 과제 (DQA · DHS · SCOUTER) + Day-1 공통 환경 세팅 통합 온보딩 브리핑
        lines.append("## 🎓 신규 투입 인력 종합 온보딩 가이드 (DQA · DHS · SCOUTER · 공통 환경 세팅)\n")
        lines.append(
            "> 💡 **Outline 위키의 작업계획서 폴더뿐만 아니라 과제 전반**(`0. 프로젝트 관리`, `Onboarding`, `1. Service > 1.5 DQA / 1.6 Scouter / 1.7 DHS`, `2. DevOps`, `91. 인수인계`)에서 수집한 신규 입사자 필독 온보딩 브리핑입니다.\n"
        )

        lines.append("### 1️⃣ [Day-1 필수] 삼성전자 빅데이터 운영 환경 세팅 순서")
        for step in common_prof.get("setup_checklist", []):
            lines.append(f"- {step}")
        lines.append(f"- 📞 **VDI 연장 담당자**: {common_prof['contacts']['vdi_extension']}")
        lines.append("")

        lines.append("### 2️⃣ 사내 표준 티켓(Jira) 처리 및 운영 배포 원칙")
        for rule in common_prof.get("ticket_and_deploy_rules", []):
            lines.append(f"- {rule}")
        lines.append("")

        lines.append("### 3️⃣ 3대 담당 과제 (`DQA` · `DHS` · `SCOUTER`) 핵심 비교 요약")
        lines.append("| 구분 | 🟦 **DQA** (Device Quality Analytics) | 🟩 **DHS** (Data Hub Service) | 🟪 **SCOUTER** (DIR / Data Intelligence) |")
        lines.append("| :--- | :--- | :--- | :--- |")
        lines.append("| **서비스 목적** | MX 단말(Mobile/Wearable/NC) H/W·S/W 시장 품질 로그 분석 및 대시보드/Siren | 빅데이터 분석 데이터 허브 · 카탈로그 · 메타 관리 | 글로벌 라우팅/모니터링 (`https://dir.samsungdm.com`) |")
        lines.append("| **PRD GCP 프로젝트** | `bigdata-dqa-host` / `service` / `ingest` / `data` | `bigdata-dhs-host` / `service` / `data-prd` | `bigdata-scouter-host` / `service` / `data-prd` |")
        lines.append("| **DEV GCP 프로젝트** | `sec-dqa-host` / `service` / `ingestion` / `analytics-dev` | `bigdata-dhs-host` / `service` / `data-dev` | `bigdata-scouter-host` / `service` / `data-dev` |")
        lines.append("| **핵심 IAM 그룹** | `dqa-ta-ops`, `dqa-data-ops`, `dqa-ingest-ops`, `dqa-service-ops` | `dhs-d-gr-data`, `scouter-gr-admin` | `scouter-gr-admin`, `scouter-p-gr-service`, `scouter-p-gr-data` |")
        lines.append("| **주요 슬랙 채널** | `#sec-bigdata-ops-dqa`, `#dqa_bespin_ops`, `#dqa-cl-alarm` | `#sec-bigdata-ops-dhs`, `DIR-alert` | `#sec-bigdata-ops-scouter`, `DIR-alert`, `scouter-ops-alert` |")
        lines.append("| **핵심 관제 / SLO** | TA 일일 점검, CL/Regular Airflow DAG 관제 | 가용성 99.9%, p95 1,000ms (Grafana `DIR-alert`) | 가용성 99.9%, p95 500ms (Grafana + Niffler 이중 관제) |")
        lines.append("")

        lines.append("### 4️⃣ 과제별 Outline 핵심 문서 바로가기 (아키텍처 · 인수인계 · 모니터링)")
        for proj_key in ("COMMON", "DQA", "DHS", "SCOUTER"):
            p_docs = [d for d in core_docs if d.get("project") == proj_key]
            if not p_docs:
                continue
            header_label = "🧭 공통 환경 세팅 & 운영 수칙" if proj_key == "COMMON" else f"📌 {all_profiles[proj_key]['name']}"
            lines.append(f"**{header_label}**")
            for d in p_docs[:5]:
                lines.append(f"- [{d['title']}]({d['url']}) *({d.get('category_label', '')})* — {d.get('summary', '')}")
            lines.append("")

        lines.append(
            "---\n"
            "💡 **과제별 상세 온보딩을 바로 시작해 보세요!**\n"
            "- 화면 상단의 **`🟦 DQA` | `🟩 DHS` | `🟪 SCOUTER`** 과제 탭을 클릭하시면 각 과제 맞춤형 온보딩 질문 칩으로 즉시 전환됩니다.\n"
            "- 또는 **`🎓 온보딩 센터`** 버튼을 클릭하여 과제별 전체 문서 맵과 GCP 프로젝트/Gateway/IAM 그룹표를 한눈에 확인해 보세요!"
        )
        return "\n".join(lines)
