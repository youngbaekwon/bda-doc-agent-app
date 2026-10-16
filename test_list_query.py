import asyncio
import os
import sys

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

app_dir = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, app_dir)

from backend.agent import DocumentGenAgent

async def test_list_intent():
    print("=" * 60)
    print("🧪 [테스트] 'DQA 최근 작업계획서 목록 확인해줘' 질의 테스트")
    print("=" * 60)

    agent = DocumentGenAgent()
    query = "DQA 최근 작업계획서 목록 확인해줘"
    print(f"\n[사용자 질의]: '{query}'")

    resp = await agent.process_message("test_list_sess", query)
    print("\n[🤖 에이전트 응답]:")
    print(resp["reply"])

if __name__ == "__main__":
    asyncio.run(test_list_intent())
