import os
import math
import datetime
import unicodedata
import openpyxl
from copy import copy
from typing import Dict, Any, List, Tuple

TEMPLATE_PATH = os.path.join(os.path.dirname(__file__), "..", "templates", "standard_work_plan_template.xlsx")
GENERATED_DIR = os.path.join(os.path.dirname(__file__), "generated_docs")
os.makedirs(GENERATED_DIR, exist_ok=True)


def _visual_text_width(text: str) -> float:
    """
    10pt 폰트 기준 문자열의 시각적 폭(Excel 열 너비 단위)을 계산합니다.
    - 한글/한자/전각 문자(W, F): 약 1.85 단위
    - 탭(\t): 4.0 단위
    - 영문 대문자/광폭 기호: 1.15 단위
    - 일반 영문/숫자/공백: 1.0 단위
    """
    width = 0.0
    for ch in text:
        if ch == "\t":
            width += 4.0
        elif unicodedata.east_asian_width(ch) in ("W", "F"):
            width += 1.85
        elif ch.isupper() or ch in ("@", "%", "&", "W", "M"):
            width += 1.15
        else:
            width += 1.0
    return width


def _normalize_cell_text(val: Any) -> str:
    """
    셀에 입력될 텍스트에서 LLM JSON 이중 이스케이프(\\n, \\r\\n, \\t)나 HTML 줄바꿈(<br>)을
    실제 엑셀 줄바꿈 문자(\n, ASCII 10)로 완벽하게 변환합니다.
    """
    if val is None:
        return ""
    if isinstance(val, list):
        text = "\n".join(str(x).strip() for x in val if str(x).strip())
    else:
        text = str(val)

    # 이중 이스케이프된 \\r\\n, \\n, \\r 및 HTML <br> 태그를 실제 개행 문자(\n)로 치환
    while "\\r\\n" in text or "\\n" in text or "\\r" in text:
        text = text.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\r", "\n")
    text = text.replace("\\t", "    ")
    text = text.replace("<br/>", "\n").replace("<br>", "\n").replace("<BR>", "\n")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.strip()


def _estimate_visual_lines(text: str, usable_col_width: float) -> int:
    """
    셀(또는 병합된 셀 영역)의 유효 가로 폭(usable_col_width)과 줄바꿈(\n),
    그리고 단어 단위 줄바꿈(Word Wrap) 여백(0.88 계수)을 고려하여
    실제 엑셀 화면에 표시될 총 줄(Line) 수를 정밀 계산합니다.
    """
    normalized = _normalize_cell_text(text)
    if not normalized:
        return 1
    paragraphs = normalized.split("\n")
    total_lines = 0
    # 긴 영문 경로(gs://..., 인스턴스명 등)의 단어 단위 줄바꿈(Word-wrap)으로 인한 조기 개행 반영
    safe_width = max(10.0, usable_col_width * 0.88)

    for para in paragraphs:
        if not para.strip():
            total_lines += 1
        else:
            vis_w = _visual_text_width(para)
            wrapped = max(1, math.ceil(vis_w / safe_width))
            total_lines += wrapped

    return max(1, total_lines)


def _ensure_wrap_and_alignment(ws, cell_addr: str, force_left_if_multiline: bool = False) -> None:
    """
    셀 값의 리터럴 \\n을 실제 줄바꿈(\n)으로 정규화하고,
    원본 셀 및 병합된 전체 셀 영역에 자동 줄바꿈(wrap_text=True)과 정렬을 일관되게 적용합니다.
    """
    cell = ws[cell_addr]
    if cell.value is not None:
        cell.value = _normalize_cell_text(cell.value)

    prev_align = cell.alignment
    val_str = str(cell.value or "")
    is_multiline = "\n" in val_str or len(val_str) > 45

    horiz = prev_align.horizontal if prev_align else None
    if force_left_if_multiline and is_multiline:
        horiz = "left"

    vert = (prev_align.vertical if prev_align and prev_align.vertical else "center")
    new_align = openpyxl.styles.Alignment(
        horizontal=horiz,
        vertical=vert,
        wrap_text=True,
    )
    cell.alignment = new_align

    # 병합된 셀(Merged Cell)인 경우 병합 범위 내 모든 하위 셀에도 동일하게 wrap_text=True 적용
    for merged_range in ws.merged_cells.ranges:
        if cell.coordinate in merged_range:
            for row in ws[merged_range.coord]:
                for m_cell in row:
                    m_cell.alignment = copy(new_align)
            break


def _auto_adjust_workplan_row_heights(ws) -> None:
    """
    사내 표준 작업계획서 템플릿의 열 너비 및 병합 셀(Merged Cells) 구조를 반영하여
    각 행(Row)의 내용 분량에 맞게 행 높이(Height)를 자동으로 최적화합니다.
    (엑셀은 병합된 셀에 대해 기본 자동 행 높이 맞춤이 동작하지 않으므로 직접 계산하여 부여합니다.)
    """
    # 열 너비 추출 (기본값: A=18.3, B=31.9, C=17.4, D=33.4)
    col_a = ws.column_dimensions["A"].width or 18.33
    col_b = ws.column_dimensions["B"].width or 31.89
    col_c = ws.column_dimensions["C"].width or 17.44
    col_d = ws.column_dimensions["D"].width or 33.44

    # 셀/병합 영역별 유효 텍스트 가로 폭 (여백 약 3~5 단위 차감)
    width_b_single = max(15.0, col_b - 3.0)
    width_d_single = max(15.0, col_d - 3.0)
    width_b_to_d_merged = max(35.0, (col_b + col_c + col_d) - 5.0)
    width_a_to_d_merged = max(45.0, (col_a + col_b + col_c + col_d) - 6.0)

    # (행 번호, [(셀 주소, 유효 가로폭, 멀티라인 시 좌측정렬 여부)], 최소 높이(pt), 줄당 높이(pt), 상하 여백(pt))
    row_specs: List[Tuple[int, List[Tuple[str, float, bool]], float, float, float]] = [
        (2, [("B2", width_b_single, False), ("D2", width_d_single, False)], 28.0, 17.0, 10.0),
        (3, [("B3", width_b_single, False), ("D3", width_d_single, False)], 28.0, 17.0, 10.0),
        (4, [("B4", width_b_to_d_merged, True)], 28.0, 17.5, 12.0),
        (5, [("B5", width_b_to_d_merged, True)], 36.0, 17.5, 14.0),
        (7, [("A7", width_a_to_d_merged, True)], 75.0, 17.5, 20.0),
        (9, [("B9", width_b_single, False), ("D9", width_d_single, False)], 28.0, 17.0, 10.0),
        (10, [("B10", width_b_single, False), ("D10", width_d_single, False)], 28.0, 17.5, 12.0),
        (11, [("B11", width_b_to_d_merged, True)], 40.0, 17.5, 16.0),
        (12, [("B12", width_b_to_d_merged, True)], 100.0, 17.5, 22.0),
        (13, [("B13", width_b_to_d_merged, True)], 90.0, 17.5, 20.0),
    ]

    # 엑셀 단일 행 최대 높이 한계(409.5pt) 보호
    EXCEL_MAX_ROW_HEIGHT = 409.0

    for row_idx, cell_configs, min_h, line_h, pad_h in row_specs:
        max_lines_in_row = 1
        for cell_addr, usable_w, force_left in cell_configs:
            _ensure_wrap_and_alignment(ws, cell_addr, force_left_if_multiline=force_left)
            cell = ws[cell_addr]
            lines = _estimate_visual_lines(str(cell.value or ""), usable_w)
            if lines > max_lines_in_row:
                max_lines_in_row = lines

        computed_height = (max_lines_in_row * line_h) + pad_h
        final_height = min(EXCEL_MAX_ROW_HEIGHT, max(min_h, round(computed_height, 1)))
        ws.row_dimensions[row_idx].height = final_height


def generate_work_plan_from_template(plan_data: Dict[str, Any]) -> str:
    """
    사내 실제 작업계획서 원본 엑셀 서식(standard_work_plan_template.xlsx)을 로드하여
    AI가 작성한 데이터로 셀을 채우고, 텍스트 분량에 맞춰 Row 높이를 자동 조정한 뒤 저장합니다.
    """
    if not os.path.exists(TEMPLATE_PATH):
        raise FileNotFoundError(f"원본 작업계획서 템플릿을 찾을 수 없습니다: {TEMPLATE_PATH}")

    wb = openpyxl.load_workbook(TEMPLATE_PATH)
    try:
        ws = wb.active

        # 파일명 생성 (동일 일자/대상 중복 덮어쓰기 방지)
        now = datetime.datetime.now()
        today_str = now.strftime("%Y%m%d")
        time_str = now.strftime("%H%M%S")
        target_name = _normalize_cell_text(plan_data.get("target_name", "인프라작업"))
        clean_target = "".join(c for c in target_name if c.isalnum() or c in "-_") or "인프라작업"
        filename = f"작업계획서_{today_str}_{clean_target}_{time_str}.xlsx"
        filepath = os.path.join(GENERATED_DIR, filename)
        counter = 1
        while os.path.exists(filepath):
            filename = f"작업계획서_{today_str}_{clean_target}_{time_str}_{counter}.xlsx"
            filepath = os.path.join(GENERATED_DIR, filename)
            counter += 1

        # 1. 요청 개요 영역
        ticket_id = _normalize_cell_text(plan_data.get("ticket_id", "BDP - 발급예정"))
        requester = _normalize_cell_text(plan_data.get("requester", "요청자 (삼성전자)"))
        assignee = _normalize_cell_text(plan_data.get("assignee", "운영 담당자 (클라우드운영)"))
        title = _normalize_cell_text(plan_data.get("title", f"{target_name} 작업계획서"))
        impact = _normalize_cell_text(plan_data.get("impact", "영향 범위 : 무중단(None) / 복구 방안 : 즉시 롤백 스크립트 실행"))

        ws["B2"] = ticket_id
        ws["B3"] = requester
        ws["D3"] = assignee
        ws["B4"] = title
        ws["B5"] = impact

        # 2. 요청 내용 상세
        request_detail = _normalize_cell_text(plan_data.get("request_detail", f"{title}에 대한 표준 작업 신청 건입니다."))
        ws["A7"] = request_detail

        # 3. 작업 계획 영역
        env_cloud = _normalize_cell_text(plan_data.get("env_cloud", "GCP"))
        project_account = _normalize_cell_text(plan_data.get("project_account", target_name))
        work_target = _normalize_cell_text(plan_data.get("work_target", "IAM / 인프라"))
        work_time = _normalize_cell_text(plan_data.get("work_time", (now + datetime.timedelta(days=1)).strftime("%Y/%m/%d 14:00 ~")))
        pre_work = _normalize_cell_text(plan_data.get("pre_work", "1. 현재 상태 및 기존 구성원/설정 백업 조회"))
        work_steps = _normalize_cell_text(plan_data.get("work_steps", "1. 본 작업 실행\n2. 상태 반영 검증"))
        rollback_plan = _normalize_cell_text(plan_data.get("rollback_plan", "1. 비정상 발생 시 즉시 원복 명령어 실행"))

        ws["B9"] = env_cloud
        ws["D9"] = project_account
        ws["B10"] = work_target
        ws["D10"] = work_time
        ws["B11"] = pre_work
        ws["B12"] = work_steps
        ws["B13"] = rollback_plan

        # 4. 입력된 텍스트 줄 수 및 병합 셀 폭에 맞춰 각 행(Row) 높이 자동 조정
        _auto_adjust_workplan_row_heights(ws)

        wb.save(filepath)
        return filename
    finally:
        wb.close()
