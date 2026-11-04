import glob, openpyxl, sys

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")

files = glob.glob(r"c:\workspace\work_projects\bda_impr_scan_project\*작업계획서*.xlsx")
for f in files:
    wb = openpyxl.load_workbook(f, data_only=True)
    if "전체 티켓 분석" in wb.sheetnames:
        ws = wb["전체 티켓 분석"]
        scouter_items = []
        for r in range(2, ws.max_row + 1):
            div = str(ws.cell(r, 2).value or "")
            if "SCOUTER" in div:
                date = str(ws.cell(r, 3).value or "")[:10]
                ticket = str(ws.cell(r, 4).value or "")
                title = str(ws.cell(r, 5).value or "").strip()
                scouter_items.append((date, ticket, title))
        
        print(f"Total SCOUTER tickets: {len(scouter_items)}")
        print("Recent 5 SCOUTER tickets:")
        for it in sorted(scouter_items, key=lambda x: x[0], reverse=True)[:5]:
            print(f" - [{it[0]}] {it[1]}: {it[2]}")
