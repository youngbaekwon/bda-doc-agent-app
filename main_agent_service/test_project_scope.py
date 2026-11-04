import asyncio
import os
import sys

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

app_dir = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, app_dir)

from backend.agent import DocumentGenAgent
from backend.outline_client import OutlineClient
from backend.excel_generator import GENERATED_DIR
import openpyxl

async def test_project_scoped_search():
    print("=" * 60)
    print("🧪 [테스트] 과제별 한정 Outline 검색 및 작업계획서 작성 검증")
    print("=" * 60)

    agent = DocumentGenAgent()

    # 1. DQA 과제 요청 테스트
    q_dqa = "DQA 사용자 추가 작업계획서 작성해줘"
    print(f"\n[시나리오 1: DQA 과제] 사용자: '{q_dqa}'")
    r_dqa = await agent.process_message("sess_dqa", q_dqa)
    
    docs_dqa = r_dqa.get("references", [])
    print(f"✓ 검색된 런북 문서 수: {len(docs_dqa)}")
    for d in docs_dqa:
        print(f" - [{d.get('project')}] {d.get('title')}")
    assert all(d.get("project") == "DQA" for d in docs_dqa), "DQA 이외의 과제 문서가 검색되었습니다!"
    print("🎯 [성공] DQA 과제 전용 런북만 100% 필터링되어 검색됨!")

    # 2. SCOUTER 과제 요청 테스트
    q_scouter = "SCOUTER 사용자 추가 작업계획서 작성해줘"
    print(f"\n[시나리오 2: SCOUTER 과제] 사용자: '{q_scouter}'")
    r_scouter = await agent.process_message("sess_scouter", q_scouter)
    
    docs_scouter = r_scouter.get("references", [])
    print(f"✓ 검색된 런북 문서 수: {len(docs_scouter)}")
    for d in docs_scouter:
        print(f" - [{d.get('project')}] {d.get('title')}")
    assert all(d.get("project") == "SCOUTER" for d in docs_scouter), "SCOUTER 이외의 과제 문서가 검색되었습니다!"
    print("🎯 [성공] SCOUTER 과제 전용 런북만 100% 필터링되어 검색됨!")

    # 3. DQA 작업계획서 엑셀 생성 검증
    q_reply = "사용자는 minsu.kim@samsung.com 이고 권한은 Data Viewer 야"
    print(f"\n[시나리오 3: DQA 엑셀 생성] 사용자: '{q_reply}'")
    r_excel = await agent.process_message("sess_dqa", q_reply)
    
    filename = r_excel.get("filename")
    print(f"✓ 생성된 엑셀 파일명: {filename}")
    full_path = os.path.join(GENERATED_DIR, filename)
    
    wb = openpyxl.load_workbook(full_path)
    ws = wb.active
    print(f" - B2 (티켓): {ws['B2'].value}")
    print(f" - B4 (목적): {ws['B4'].value}")
    print(f" - D9 (GCP 환경): {ws['D9'].value}")
    print(f" - B10 (작업대상): {ws['B10'].value}")
    print(f" - B12 (작업절차 요약): {str(ws['B12'].value)[:60]}...")
    
    assert "DQA" in ws["B4"].value, "작업 목적에 DQA 과제명이 포함되지 않았습니다!"
    assert "sec-dqa-host-stg" in ws["D9"].value, "DQA 프로젝트 ID가 설정되지 않았습니다!"
    print("\n🎉 [검증 완료] 과제 지정 시 해당 과제 문서만 검색되고, 해당 과제 전용 원본 엑셀이 완벽히 생성됩니다!")

if __name__ == "__main__":
    asyncio.run(test_project_scoped_search())
