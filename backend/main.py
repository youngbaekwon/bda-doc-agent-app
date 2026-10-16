import os
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel
from typing import Optional, Dict, Any

from .agent import DocumentGenAgent
from .excel_generator import GENERATED_DIR
from .gemini_client import GeminiClient

load_dotenv()

app = FastAPI(title="BDA Document Generation Agent", version="2.0.0")

cors_origins_env = os.getenv("CORS_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000,http://localhost:3000")
allowed_origins = [o.strip() for o in cors_origins_env.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

agent = DocumentGenAgent()

class ChatRequest(BaseModel):
    session_id: Optional[str] = "default_session"
    message: str
    ai_config: Optional[Dict[str, Any]] = None

@app.post("/api/chat")
async def chat_endpoint(req: ChatRequest):
    try:
        response = await agent.process_message(req.session_id, req.message, req.ai_config)
        return response
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/sessions")
async def list_sessions_endpoint():
    return {"sessions": agent.list_sessions()}

@app.get("/api/sessions/{session_id}")
async def get_session_endpoint(session_id: str):
    return agent.get_session_detail(session_id)

@app.get("/api/sessions/{session_id}/status")
async def get_session_status_endpoint(session_id: str):
    return agent.get_live_status(session_id)

@app.delete("/api/sessions/{session_id}")
async def delete_session_endpoint(session_id: str):
    deleted = agent.delete_session(session_id)
    return {"deleted": deleted, "sessions": agent.list_sessions()}

class ProbeRequest(BaseModel):
    apiKey: str
    keyKind: str = "aistudio"
    model: str = "gemini-3.5-flash-lite"
    projectId: Optional[str] = ""

@app.post("/api/probe-key")
async def probe_key_endpoint(req: ProbeRequest):
    """API Key 및 모델 연결 상태를 테스트합니다."""
    try:
        await GeminiClient.generate_content(
            prompt='Reply "OK" in JSON: {"status": "OK"}',
            api_key=req.apiKey,
            model=req.model,
            key_kind=req.keyKind,
            project_id=req.projectId or "",
            temperature=0.1
        )
        return {"success": True, "message": f"연결 성공! [{req.keyKind} · {req.model}] 정상 작동 확인"}
    except Exception as e:
        return {"success": False, "message": str(e)}

from urllib.parse import unquote, quote

@app.get("/api/download/{filename}")
async def download_file(filename: str):
    safe_filename = os.path.basename(unquote(filename))
    generated_root = os.path.abspath(GENERATED_DIR)
    file_path = os.path.abspath(os.path.join(generated_root, safe_filename))

    if not file_path.startswith(generated_root + os.sep) or not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail="요청한 엑셀 파일을 찾을 수 없습니다.")

    encoded_name = quote(safe_filename)
    return FileResponse(
        path=file_path,
        filename=safe_filename,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f"attachment; filename=\"{encoded_name}\"; filename*=UTF-8''{encoded_name}"
        }
    )

@app.get("/api/health")
async def health_check():
    return {
        "status": "healthy",
        "service": "BDA Document Agent with Gemini AI (Outline + Firestore RAG)",
        "firestore_project": agent.firestore.project_id,
        "firestore_collection": agent.firestore.collection_name,
        "supported_models": [
            "gemini-3.8-flash",
            "gemini-3.7-flash",
            "gemini-3.6-flash",
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite"
        ]
    }

FRONTEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "frontend"))

@app.get("/", response_class=HTMLResponse)
async def serve_frontend():
    index_path = os.path.join(FRONTEND_DIR, "index.html")
    if os.path.exists(index_path):
        with open(index_path, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read())
    return HTMLResponse("<h3>Frontend not found</h3>", status_code=404)
