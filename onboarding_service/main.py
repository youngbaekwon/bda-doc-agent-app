import os
import logging
from typing import Optional, Dict, Any
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, StreamingResponse, Response
from pydantic import BaseModel

load_dotenv()
logger = logging.getLogger(__name__)

# 메인 BDA Agent 서비스 주소 (로컬 기본값: http://127.0.0.1:8000, Cloud Run 배포 시 환경변수로 주입)
MAIN_AGENT_URL = os.getenv("MAIN_AGENT_URL", "http://127.0.0.1:8000").rstrip("/")
MAIN_AGENT_PUBLIC_URL = os.getenv("MAIN_AGENT_PUBLIC_URL", "http://localhost:8000").rstrip("/")

app = FastAPI(
    title="BDA Onboarding Portal Service (BFF)",
    version="2.0.0",
    description="신규 투입 인력 온보딩 전용 서비스 (메인 BDA Agent와 실시간 상호 동작)",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class OnboardingChatRequest(BaseModel):
    session_id: Optional[str] = "onboarding_default_session"
    message: str
    active_project_tab: Optional[str] = "DQA"
    viewing_doc_id: Optional[str] = None
    viewing_doc_title: Optional[str] = None
    ai_config: Optional[Dict[str, Any]] = None


@app.get("/api/health")
async def health_check():
    """온보딩 포털 서비스 자체 헬스체크"""
    return {
        "status": "ok",
        "service": "bda-onboarding-portal",
        "main_agent_url": MAIN_AGENT_URL,
    }


@app.get("/api/agent-status")
async def check_main_agent_status():
    """메인 BDA Agent 서버(Port 8000)와의 실시간 연결 상태를 확인합니다."""
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(f"{MAIN_AGENT_URL}/api/health")
            if resp.status_code == 200:
                data = resp.json()
                return {
                    "connected": True,
                    "main_agent_url": MAIN_AGENT_PUBLIC_URL,
                    "details": data,
                }
    except Exception as e:
        logger.debug("메인 Agent 헬스체크 연결 대기 중: %s", e)

    return {
        "connected": False,
        "main_agent_url": MAIN_AGENT_PUBLIC_URL,
        "details": {"message": "메인 Agent 서버(Port 8000) 연결 대기 중"},
    }


@app.get("/api/onboarding/data/{project_scope}")
async def get_onboarding_portal_data(project_scope: str = "ALL"):
    """
    메인 Agent 서버로부터 Outline 과제 전반(0. 프로젝트 관리, Onboarding, 1. Service, 2. DevOps, 91. 인수인계)
    온보딩 데이터와 문서 트리를 가져옵니다.
    """
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.get(f"{MAIN_AGENT_URL}/api/onboarding/{project_scope}")
            if resp.status_code == 200:
                data = resp.json()
                data["main_agent_connected"] = True
                data["main_agent_url"] = MAIN_AGENT_PUBLIC_URL
                return data
    except Exception as e:
        logger.warning("메인 Agent 온보딩 데이터 호출 실패: %s", e)

    raise HTTPException(
        status_code=502,
        detail=f"메인 BDA Agent 서버({MAIN_AGENT_URL})에서 온보딩 데이터를 불러오지 못했습니다.",
    )


@app.get("/api/onboarding/document/{doc_id}")
async def get_onboarding_document_preview(doc_id: str):
    """온보딩 화면에서 선택한 Outline 문서의 원문 상세를 메인 Agent를 통해 조회합니다."""
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(f"{MAIN_AGENT_URL}/api/onboarding/document/{doc_id}")
            if resp.status_code == 200:
                return resp.json()
    except Exception as e:
        logger.warning("메인 Agent 문서 상세 조회 실패: %s", e)
    raise HTTPException(status_code=502, detail="메인 Agent를 통해 Outline 문서를 불러오지 못했습니다.")


@app.get("/api/onboarding/attachment/{attachment_id}")
async def get_onboarding_attachment_preview(attachment_id: str):
    """Outline 문서 내 아키텍처 다이어그램 등 첨부 이미지를 메인 Agent를 통해 프록시 반환합니다."""
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.get(f"{MAIN_AGENT_URL}/api/onboarding/attachment/{attachment_id}")
            if resp.status_code == 200 and resp.content:
                return Response(
                    content=resp.content,
                    media_type=resp.headers.get("content-type", "image/png"),
                    headers={"Cache-Control": "public, max-age=3600"},
                )
    except Exception as e:
        logger.warning("메인 Agent 첨부파일 프록시 실패: %s", e)

    raise HTTPException(status_code=404, detail="첨부 이미지를 찾을 수 없습니다.")


@app.post("/api/onboarding/chat")
async def onboarding_chat_proxy(req: OnboardingChatRequest):
    """
    온보딩 서비스 내 채팅창에서 사용자가 질문하면,
    현재 보고 있는 과제 탭(DQA / DHS / SCOUTER / COMMON) 및 열람 문서 컨텍스트를 담아
    메인 BDA Agent(Port 8000)의 /api/chat으로 전달하고 AI + Outline + Firestore 답변을 반환합니다.
    """
    payload = {
        "session_id": req.session_id,
        "message": req.message,
        "ai_config": req.ai_config,
        "onboarding_context": {
            "source": "onboarding_service",
            "project_scope": req.active_project_tab or "ALL",
            "viewing_doc_id": req.viewing_doc_id,
            "viewing_doc_title": req.viewing_doc_title,
        },
    }
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            resp = await client.post(f"{MAIN_AGENT_URL}/api/chat", json=payload)
            if resp.status_code != 200:
                raise HTTPException(
                    status_code=resp.status_code,
                    detail=f"메인 Agent 응답 오류 ({resp.status_code}): {resp.text}",
                )
            return resp.json()
    except httpx.RequestError as e:
        raise HTTPException(
            status_code=503,
            detail=(
                f"메인 BDA Agent 서버({MAIN_AGENT_URL})에 연결할 수 없습니다. "
                f"메인 Agent가 실행 중인지 확인해 주세요. ({e})"
            ),
        )


@app.get("/api/onboarding/sessions/{session_id}/status")
async def proxy_session_live_status(session_id: str):
    """질문 처리 중 메인 Agent의 서브 에이전트 실시간 진행 단계를 프록시 폴링합니다."""
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(f"{MAIN_AGENT_URL}/api/sessions/{session_id}/status")
            if resp.status_code == 200:
                return resp.json()
    except Exception:
        pass
    return {"active": False, "steps": []}


@app.get("/api/download/{filename}")
async def proxy_excel_download(filename: str):
    """온보딩 채팅 중 작업계획서 엑셀을 생성한 경우 메인 Agent로부터 파일을 스트리밍 다운로드합니다."""
    try:
        client = httpx.AsyncClient(timeout=30.0)
        req = client.build_request("GET", f"{MAIN_AGENT_URL}/api/download/{filename}")
        resp = await client.send(req, stream=True)
        if resp.status_code != 200:
            await resp.aclose()
            await client.aclose()
            raise HTTPException(status_code=resp.status_code, detail="엑셀 파일을 찾을 수 없습니다.")
        return StreamingResponse(
            resp.aiter_raw(),
            media_type=resp.headers.get(
                "content-type",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ),
            headers={
                "Content-Disposition": resp.headers.get(
                    "content-disposition", f'attachment; filename="{filename}"'
                )
            },
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"메인 Agent 파일 다운로드 연동 실패: {e}")


FRONTEND_FILE = os.path.join(os.path.dirname(__file__), "frontend", "index.html")


@app.get("/")
async def serve_onboarding_portal():
    if os.path.exists(FRONTEND_FILE):
        with open(FRONTEND_FILE, "r", encoding="utf-8") as f:
            content = f.read()
        return HTMLResponse(
            content=content,
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )
    return HTMLResponse(content="<h1>Onboarding Portal HTML Not Found</h1>", status_code=404)
