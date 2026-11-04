import openpyxl
import sys

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")

path = r"c:\workspace\work_projects\bda_impr_scan_project\doc_agent_app\templates\standard_work_plan_template.xlsx"
wb = openpyxl.load_workbook(path)
ws = wb.active
print(f"Sheet title: {ws.title}, max_row={ws.max_row}, max_col={ws.max_column}")
for r in range(1, ws.max_row + 1):
    vals = []
    for c in range(1, ws.max_column + 1):
        val = ws.cell(r, c).value
        if val is not None:
            v_str = str(val).strip().replace("\n", " ")
            vals.append(f"{ws.cell(r, c).coordinate}: '{v_str}'")
    if vals:
        print(f"Row {r:02d}: " + " | ".join(vals))
