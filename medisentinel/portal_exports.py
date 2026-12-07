"""Build patient medication exports from already authorized rows."""
import csv
from html import escape
from io import BytesIO, StringIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

FIELDS = ("name", "generic_name", "dose", "frequency", "start_date", "end_date",
          "prescriber", "specialty", "status")
TITLES = ("Medicine", "Generic name", "Dose", "Frequency", "Start date", "End date",
          "Prescriber", "Specialty", "Status")


def medication_csv(rows):
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(TITLES)
    for row in rows:
        values = [str(row.get(field) or "") for field in FIELDS]
        writer.writerow(["'" + value if value.lstrip().startswith(("=", "+", "-", "@"))
                         or value.startswith(("\r", "\n", "\t")) else value for value in values])
    return output.getvalue().encode("utf-8-sig")


def medication_pdf(rows):
    output = BytesIO()
    document = SimpleDocTemplate(output, pagesize=landscape(letter), rightMargin=36, leftMargin=36)
    styles = getSampleStyleSheet()
    table_rows = [list(TITLES)] + [
        [Paragraph(escape(str(row.get(field) or "—")), styles["BodyText"]) for field in FIELDS]
        for row in rows
    ]
    table = LongTable(table_rows, colWidths=[105, 94, 62, 75, 68, 68, 84, 82, 68], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0C2232")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F1F5F7")]),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    document.build([Paragraph("MediSentinel medication list", styles["Title"]),
                    Paragraph("Informational use only. Follow your care team’s instructions.", styles["BodyText"]),
                    Spacer(1, 12), table])
    return output.getvalue()
