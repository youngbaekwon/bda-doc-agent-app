import os
import sys
import socket
import webbrowser
import threading
import time
import uvicorn

# UTF-8 출력 보장
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

def open_browser(port: int = 8000):
    url = f"http://localhost:{port}"
    # 서버 포트가 실제로 열릴 때까지 대기 (최대 15초)
    for _ in range(30):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                break
        except OSError:
            time.sleep(0.5)
    print(f"\n🌐 서버 준비 완료! 브라우저를 자동으로 엽니다: {url}")
    webbrowser.open(url)

if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    is_cloud_run = bool(os.getenv("K_SERVICE"))

    print("=" * 65)
    print("🚀 BDA Document Agent (React + FastAPI) 서버 시작")
    print(f"• 웹 UI 접속 주소 : http://localhost:{port}")
    print("• Outline API 연동 : https://docs.opsman.kr/api")
    print("• 문서 생성 대상 : 사내 표준 인프라 작업계획서 (.xlsx)")
    print("=" * 65)

    # 로컬 실행 시에만 백그라운드 브라우저 자동 오픈
    if not is_cloud_run and os.getenv("DISABLE_BROWSER", "").lower() != "true":
        threading.Thread(target=open_browser, args=(port,), daemon=True).start()

    # FastAPI 서버 실행
    uvicorn.run(
        "backend.main:app",
        host="0.0.0.0",
        port=port,
        reload=False
    )
