import os
import sys
import webbrowser
import threading
import time
import uvicorn

# UTF-8 출력 보장
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

def open_browser():
    time.sleep(1.5)
    url = "http://localhost:8000"
    print(f"\n🌐 브라우저를 자동으로 엽니다: {url}")
    webbrowser.open(url)

if __name__ == "__main__":
    print("=" * 65)
    print("🚀 BDA Document Agent (React + FastAPI) 서버 시작")
    print("• 웹 UI 접속 주소 : http://localhost:8000")
    print("• Outline API 연동 : https://docs.opsman.kr/api")
    print("• 문서 생성 대상 : 사내 표준 인프라 작업계획서 (.xlsx)")
    print("=" * 65)

    # 백그라운드 브라우저 오픈 스레드
    threading.Thread(target=open_browser, daemon=True).start()

    # FastAPI 서버 실행
    uvicorn.run(
        "backend.main:app",
        host="0.0.0.0",
        port=8000,
        reload=False
    )
