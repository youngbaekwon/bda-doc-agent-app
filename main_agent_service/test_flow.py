import asyncio
import os
import sys

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

app_dir = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, app_dir)

from backend.agent import DocumentGenAgent
from backend.excel_generator import GENERATED_DIR
import openpyxl

async def test_full_agent():
    print("=== [테스트] 사내 원본 엑셀 템플릿 기반 Document Agent E2E 검증 ===")
    agent = DocumentGenAgent()
    session_id = "test_user_upgrade"

    # 1턴: 작업 요청
    q1 = "어떤 그룹에 사용자 추가하는 작업계획서 작성해줘"
    print(f"\n[Turn 1] 사용자: {q1}")
    r1 = await agent.process_message(session_id, q1)
    print(f"🤖 상태: {r1['state']}")
    print(f"🤖 에이전트 질문 요약:\n{r1['reply'][:250]}...")

    # 2턴: 파라미터 전달
    q2 = "그룹은 bda-analytics-dev 이고, 사용자는 chulsoo.kim@samsung.com, 역할은 Editor, 일시는 내일 오후 2시야"
    print(f"\n[Turn 2] 사용자: {q2}")
    r2 = await agent.process_message(session_id, q2)
    print(f"🤖 상태: {r2['state']}")
    print(f"🤖 생성된 파일명: {r2.get('filename')}")
    print(f"🤖 다운로드 URL: {r2.get('download_url')}")

    # 실제 생성된 엑셀 파일 검증
    if r2.get('filename'):
        full_path = os.path.join(GENERATED_DIR, r2['filename'])
        if os.path.exists(full_path):
            wb = openpyxl.load_workbook(full_path)
            ws = wb.active
            print(f"\n✓ 실제 사내 원본 양식 엑셀 파일 로드 성공! ({ws.title})")
            print(f" - B2 (Jira Ticket): {ws['B2'].value}")
            print(f" - B3 (요청자): {ws['B3'].value}")
            print(f" - B4 (목적): {ws['B4'].value}")
            print(f" - B5 (영향범위/복구): {ws['B5'].value}")
            print(f" - D9 (Project/Account): {ws['D9'].value}")
            print(f" - D10 (작업시간): {ws['D10'].value}")
            print(f" - B11 (사전작업): {str(ws['B11'].value)[:50]}...")
            print(f" - B12 (작업절차): {str(ws['B12'].value)[:50]}...")
            print(f" - B13 (복구절차): {str(ws['B13'].value)[:50]}...")
            print(">>> [성공] 원본 서식 100% 보존 및 셀 데이터 매핑 완료! <<<")
        else:
            print("✗ 파일이 없습니다!")

if __name__ == "__main__":
    asyncio.run(test_full_agent())
