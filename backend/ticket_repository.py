import os
import glob
import logging
import openpyxl
from typing import List, Dict, Any

logger = logging.getLogger(__name__)

APP_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DATA_DIR = os.path.join(APP_ROOT, "data")

class TicketRepository:
    """사내 실제 티켓 분석 엑셀 데이터베이스에서 과제별 작업계획서 목록을 조회합니다."""
    
    _cache: Dict[str, List[Dict[str, Any]]] = {}

    @classmethod
    def load_tickets(cls) -> Dict[str, List[Dict[str, Any]]]:
        if cls._cache:
            return cls._cache

        # 1. 앱 내부 data/ 디렉터리 1순위 검색
        files = glob.glob(os.path.join(DATA_DIR, "*작업계획서*.xlsx"))
        if not files:
            # 2. 부모 디렉터리 폴백 검색
            files = glob.glob(os.path.join(APP_ROOT, "..", "*작업계획서*.xlsx"))
        if not files:
            return {}

        target_file = files[0]
        wb = None
        try:
            wb = openpyxl.load_workbook(target_file, data_only=True, read_only=True)
            if "전체 티켓 분석" not in wb.sheetnames:
                return {}
            
            ws = wb["전체 티켓 분석"]
            tickets_by_proj: Dict[str, List[Dict[str, Any]]] = {"DQA": [], "SCOUTER": [], "DHS": [], "BDA": []}
            
            for row in ws.iter_rows(min_row=2, max_col=5, values_only=True):
                if not row or len(row) < 5:
                    continue
                div = str(row[1] or "").upper()
                date_str = str(row[2] or "")[:10]
                ticket = str(row[3] or "").strip()
                title = str(row[4] or "").strip()
                
                if not ticket or not title:
                    continue

                item = {
                    "date": date_str,
                    "ticket_id": ticket,
                    "title": title
                }

                if "DQA" in div or "DQA" in title.upper():
                    tickets_by_proj["DQA"].append(item)
                elif "SCOUTER" in div or "SCOUTER" in title.upper():
                    tickets_by_proj["SCOUTER"].append(item)
                elif "DHS" in div or "DHS" in title.upper():
                    tickets_by_proj["DHS"].append(item)
                else:
                    tickets_by_proj["BDA"].append(item)

            # 최신 날짜순 정렬
            for proj in tickets_by_proj:
                tickets_by_proj[proj].sort(key=lambda x: x["date"], reverse=True)

            cls._cache = tickets_by_proj
            return cls._cache
        except Exception as e:
            logger.warning("티켓 엑셀 파일 로드 실패 (%s): %s", target_file, e)
            return {}
        finally:
            if wb is not None:
                wb.close()

    @classmethod
    def get_recent_tickets(cls, project: str = "DQA", limit: int = 5) -> List[Dict[str, Any]]:
        all_data = cls.load_tickets()
        proj_key = project.upper() if project else "DQA"
        return all_data.get(proj_key, [])[:limit]
