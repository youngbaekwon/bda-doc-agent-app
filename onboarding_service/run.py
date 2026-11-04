import os
import sys
import socket
import webbrowser
import threading
import time
import uvicorn

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")


def open_browser(port: int = 8001):
    url = f"http://localhost:{port}"
    for _ in range(30):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                break
        except OSError:
            time.sleep(0.5)
    print(f"\n🎓 온보딩 포털 서버 준비 완료! 브라우저를 자동으로 엽니다: {url}")
    webbrowser.open(url)


if __name__ == "__main__":
    port = int(os.getenv("ONBOARDING_PORT", os.getenv("PORT", "8001")))
    main_agent_url = os.getenv("MAIN_AGENT_URL", "http://127.0.0.1:8000")
    is_cloud_run = bool(os.getenv("K_SERVICE"))

    print("=" * 68)
    print("🎓 BDA Onboarding Portal Service (독립 서비스 · Port 8001) 시작")
    print(f"• 온보딩 웹 UI 접속 주소 : http://localhost:{port}")
    print(f"• 연동 메인 Agent 주소   : {main_agent_url}")
    print("• 담당 온보딩 과제       : DQA · DHS · SCOUTER · Day-1 공통 환경 세팅")
    print("=" * 68)

    if not is_cloud_run and os.getenv("DISABLE_BROWSER", "").lower() != "true":
        threading.Thread(target=open_browser, args=(port,), daemon=True).start()

    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=port,
        reload=False,
    )
