import os
import re
import json
import time
import logging
import datetime
from typing import Dict, Any, List

logger = logging.getLogger(__name__)

MAX_SESSIONS = 200
SESSION_TTL_SECONDS = 60 * 60 * 24 * 30  # 30일 보관
SESSIONS_FILE = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data", "chat_sessions.json"))

WELCOME_TEXT = (
    "안녕하세요! **BDA 사내 작업계획서 자동 작성 & 기술 지원 Agent**입니다.\n\n"
    "사내 **Outline 위키(docs.opsman.kr)**와 **Firestore(사내 슬랙 운영 히스토리)**를 실시간으로 검색하여 "
    "기술/운영 문의에 답변하고, 사내 실제 **원본 서식 엑셀(.xlsx)** 작업계획서를 자동으로 작성해 드립니다.\n\n"
    "궁금한 점을 질문하시거나 작업계획서 작성을 요청해 주세요!"
)


class SessionStore:
    """세션별 대화 내역(ui_messages), 멀티턴 컨텍스트, 슬롯 상태를 관리하고 파일(chat_sessions.json)에 영구 저장합니다."""

    def __init__(self, sessions_file: str = SESSIONS_FILE):
        self.sessions_file = sessions_file
        self.sessions: Dict[str, Dict[str, Any]] = {}
        self.load()

    @staticmethod
    def create_empty_session(session_id: str = "") -> Dict[str, Any]:
        now_ts = time.time()
        now_hm = datetime.datetime.now().strftime("%H:%M")
        now_dt = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        return {
            "session_id": session_id,
            "title": "새 대화",
            "created_at": now_dt,
            "state": "IDLE",
            "intent": None,
            "project_scope": None,
            "task_topic": None,
            "last_qa_query": None,
            "history": [],
            "ui_messages": [
                {
                    "id": int(now_ts * 1000),
                    "sender": "bot",
                    "text": WELCOME_TEXT,
                    "time": now_hm,
                    "references": [],
                    "firestore_references": []
                }
            ],
            "referenced_docs": [],
            "firestore_docs": [],
            "last_listed_plans": [],
            "outline_context": "",
            "firestore_context": "",
            "updated_at": now_ts,
            "slots": {
                "group_name": None,
                "user_email": None,
                "role": None,
                "work_datetime": None,
                "reason": None
            }
        }

    @staticmethod
    def reset_task_slots(session: Dict[str, Any]) -> None:
        """대화 내역(ui_messages, history)은 유지한 채 작업계획서 슬롯과 진행 상태만 초기화합니다."""
        session["state"] = "IDLE"
        session["task_topic"] = None
        session["user_draft_text"] = ""
        session["slots"] = {
            "group_name": None,
            "user_email": None,
            "role": None,
            "work_datetime": None,
            "reason": None
        }

    def load(self) -> None:
        try:
            if os.path.isfile(self.sessions_file):
                with open(self.sessions_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    self.sessions = data
        except Exception as e:
            logger.warning("세션 저장 파일 로드 실패: %s", e)

    def save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.sessions_file), exist_ok=True)
            with open(self.sessions_file, "w", encoding="utf-8") as f:
                json.dump(self.sessions, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.warning("세션 저장 파일 기록 실패: %s", e)

    def prune(self) -> None:
        now = time.time()
        expired = [
            sid for sid, s in self.sessions.items()
            if now - s.get("updated_at", now) > SESSION_TTL_SECONDS
        ]
        for sid in expired:
            self.sessions.pop(sid, None)

        while len(self.sessions) > MAX_SESSIONS:
            oldest_sid = min(
                self.sessions.keys(),
                key=lambda k: self.sessions[k].get("updated_at", 0)
            )
            self.sessions.pop(oldest_sid, None)

    def get(self, session_id: str) -> Dict[str, Any]:
        self.prune()
        if session_id not in self.sessions:
            self.sessions[session_id] = self.create_empty_session(session_id)
        else:
            s = self.sessions[session_id]
            s.setdefault("session_id", session_id)
            s.setdefault("title", "새 대화")
            s.setdefault("created_at", datetime.datetime.now().strftime("%Y-%m-%d %H:%M"))
            if "ui_messages" not in s:
                s["ui_messages"] = [
                    {
                        "id": int(time.time() * 1000),
                        "sender": "bot",
                        "text": WELCOME_TEXT,
                        "time": datetime.datetime.now().strftime("%H:%M"),
                        "references": [],
                        "firestore_references": []
                    }
                ]
        self.sessions[session_id]["updated_at"] = time.time()
        return self.sessions[session_id]

    def reset(self, session_id: str, reset_reply: str) -> Dict[str, Any]:
        now_hm = datetime.datetime.now().strftime("%H:%M")
        self.sessions[session_id] = self.create_empty_session(session_id)
        self.sessions[session_id]["ui_messages"] = [
            {
                "id": int(time.time() * 1000),
                "sender": "bot",
                "text": reset_reply,
                "time": now_hm,
                "references": [],
                "firestore_references": []
            }
        ]
        self.save()
        return self.sessions[session_id]

    def list_sessions(self) -> List[Dict[str, Any]]:
        self.prune()
        items: List[Dict[str, Any]] = []
        for sid, s in self.sessions.items():
            ui_msgs = s.get("ui_messages") or []
            user_msgs = [m for m in ui_msgs if m.get("sender") == "user"]
            searchable_text = " ".join(
                (m.get("text") or "")[:300] for m in ui_msgs if m.get("sender") in ("user", "bot")
            )
            updated_ts = s.get("updated_at", time.time())
            updated_str = datetime.datetime.fromtimestamp(updated_ts).strftime("%m-%d %H:%M")
            items.append({
                "session_id": sid,
                "title": s.get("title") or "새 대화",
                "project_scope": s.get("project_scope"),
                "state": s.get("state", "IDLE"),
                "created_at": s.get("created_at", ""),
                "updated_at": updated_ts,
                "updated_str": updated_str,
                "user_message_count": len(user_msgs),
                "message_count": len(ui_msgs),
                "searchable_text": searchable_text[:1500]
            })
        items.sort(key=lambda x: x["updated_at"], reverse=True)
        return items

    def get_detail(self, session_id: str) -> Dict[str, Any]:
        s = self.get(session_id)
        self.save()
        return {
            "session_id": session_id,
            "title": s.get("title") or "새 대화",
            "project_scope": s.get("project_scope"),
            "state": s.get("state", "IDLE"),
            "created_at": s.get("created_at", ""),
            "updated_at": s.get("updated_at", time.time()),
            "ui_messages": s.get("ui_messages", [])
        }

    def delete(self, session_id: str) -> bool:
        removed = self.sessions.pop(session_id, None) is not None
        if removed:
            self.save()
        return removed

    @staticmethod
    def update_slots(session: Dict[str, Any], text: str) -> Dict[str, Any]:
        """메시지에서 추출된 슬롯(이메일, 그룹명, 역할, 작업일시)을 세션에 반영하고 추출된 항목을 반환합니다."""
        slots = session["slots"]
        extracted: Dict[str, Any] = {}

        email_match = re.search(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+', text)
        if email_match:
            slots["user_email"] = email_match.group(0)
            extracted["user_email"] = email_match.group(0)

        group_match = re.search(
            r'([a-zA-Z0-9_-]+(?:group|dev|prd|stg|analytics|engineers|team|dqa|scouter|dhs|srph|analyst)[a-zA-Z0-9_-]*)',
            text,
            re.I
        )
        if group_match:
            slots["group_name"] = group_match.group(0)
            extracted["group_name"] = group_match.group(0)

        role_match = re.search(
            r'(?:권한|역할)[^\S\r\n]*(?:은|는|:)?[^\S\r\n]*([a-zA-Z0-9가-힣_\- &/]+?)(?:,|이고|이며|이고요|야|입니다|로\s*부여|\r|\n|$)',
            text
        )
        if role_match and role_match.group(1).strip():
            candidate_role = role_match.group(1).strip()
            if not any(q in candidate_role for q in ["필요", "어떻게", "뭔가요", "무엇", "있나요", "없나요", "?"]):
                slots["role"] = candidate_role
                extracted["role"] = candidate_role

        dt_match = re.search(
            r'(\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:\s+\d{1,2}:\d{2})?|(?:오늘|내일|모레)\s*(?:오전|오후)?\s*\d{1,2}시(?:\s*\d{1,2}분)?)',
            text
        )
        if dt_match:
            slots["work_datetime"] = dt_match.group(1).strip()
            extracted["work_datetime"] = dt_match.group(1).strip()

        return extracted

    @staticmethod
    def init_live_status(
        session: Dict[str, Any],
        subagent: str,
        subagent_label: str,
        current_step: str,
        initial_steps: List[Dict[str, str]]
    ) -> None:
        """서브 에이전트 실행 시작 시 실시간 진행 상태(live_status)를 초기화합니다."""
        session["live_status"] = {
            "active": True,
            "subagent": subagent,
            "subagent_label": subagent_label,
            "current_step": current_step,
            "steps": initial_steps,
            "updated_at": time.time()
        }

    @staticmethod
    def update_live_status(
        session: Dict[str, Any],
        current_step: str,
        steps: List[Dict[str, str]]
    ) -> None:
        """서브 에이전트 단계 전환 시 현재 진행 단계와 체크리스트를 실시간 업데이트합니다."""
        live = session.get("live_status") or {}
        live["active"] = True
        live["current_step"] = current_step
        live["steps"] = steps
        live["updated_at"] = time.time()
        session["live_status"] = live

    @staticmethod
    def finish_live_status(session: Dict[str, Any]) -> List[Dict[str, str]]:
        """서브 에이전트 작업 완료 시 모든 단계를 done 처리하고 최종 수행 단계 로그를 반환합니다."""
        live = session.get("live_status") or {}
        steps = live.get("steps") or []
        for s in steps:
            if s.get("status") == "running":
                s["status"] = "done"
        live["active"] = False
        live["current_step"] = "응답 생성 완료"
        live["updated_at"] = time.time()
        session["live_status"] = live
        return steps

    def get_live_status(self, session_id: str) -> Dict[str, Any]:
        """프론트엔드 폴링용: 특정 세션의 현재 실행 중인 에이전트 및 세부 작업 단계를 반환합니다."""
        s = self.sessions.get(session_id)
        if not s or "live_status" not in s:
            return {
                "active": False,
                "subagent": "Supervisor",
                "subagent_label": "🎯 Supervisor 오케스트레이터",
                "current_step": "대기 중",
                "steps": []
            }
        return s["live_status"]

