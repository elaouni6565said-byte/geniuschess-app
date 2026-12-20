import io
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from portal.excel_export import sanitize_excel_cell
from portal.excel_validator import audit_and_correct_worksheet

NAVY_FILL = PatternFill(start_color="001B57", end_color="001B57", fill_type="solid")
GOLD_FILL = PatternFill(start_color="B45309", end_color="B45309", fill_type="solid")
ZEBRA_FILL = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")

HEADER_FONT = Font(name="Segoe UI", size=11, bold=True, color="FFFFFF")
TITLE_FONT = Font(name="Segoe UI", size=13, bold=True, color="001B57")
DATA_FONT = Font(name="Segoe UI", size=10)
BOLD_DATA_FONT = Font(name="Segoe UI", size=10, bold=True)

BORDER_THIN = Border(
    left=Side(style="thin", color="CBD5E1"),
    right=Side(style="thin", color="CBD5E1"),
    top=Side(style="thin", color="CBD5E1"),
    bottom=Side(style="thin", color="CBD5E1"),
)


def export_logbook_lessons_to_excel(session_logs_qs, group=None, lang="fr"):
    """Exporte la liste des séances réalisées / leçons au format Excel (.xlsx)."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Leçons & Séances" if lang != "ar" else "الحصص والدروس"
    if lang == "ar":
        ws.sheet_view.rightToLeft = True

    grp_label = (group.get_name(lang) if group else ("Tous les groupes" if lang != "ar" else "جميع المجموعات"))
    title_text = (
        f"GENIUS CHESS ACADEMY — CAHIER DES SÉANCES & LEÇONS ({grp_label})"
        if lang != "ar" else
        f"جمعية الشطرنج القاسمي — سجل الحصص والدروس المنجزة ({grp_label})"
    )

    headers = (
        ["التاريخ", "المجموعة", "النشاط", "نوع الحصة", "موضوع الحصة / الدرس", "المحتوى والتمارين", "الواجب المنزلي", "المؤطر"]
        if lang == "ar" else
        ["Date", "Groupe", "Activité", "Type", "Thème / Leçon du jour", "Contenu & exercices", "Travail à la maison", "Formateur"]
    )

    last_col = get_column_letter(len(headers))
    ws.merge_cells(f"A1:{last_col}1")
    ws["A1"].value = title_text
    ws["A1"].font = TITLE_FONT
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 30

    ws.row_dimensions[3].height = 26
    for col_num, h in enumerate(headers, 1):
        c = ws.cell(row=3, column=col_num, value=h)
        c.font = HEADER_FONT
        c.fill = NAVY_FILL
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = BORDER_THIN

    align_data = Alignment(horizontal="right" if lang == "ar" else "left", vertical="center", wrap_text=True)
    row_idx = 4
    for idx, lg in enumerate(session_logs_qs):
        ws.row_dimensions[row_idx].height = 24
        grp_name = lg.group.get_name(lang) if lg.group else "-"
        act_name = lg.group.subject.get_name(lang) if (lg.group and lg.group.subject) else "-"
        vals = [
            lg.date.strftime("%d/%m/%Y"),
            grp_name,
            act_name,
            lg.get_session_type_display(),
            lg.topic,
            lg.content or "-",
            lg.homework or "-",
            lg.trainer_name or "-",
        ]
        for col_num, val in enumerate(vals, 1):
            c = ws.cell(row=row_idx, column=col_num, value=sanitize_excel_cell(val))
            c.font = BOLD_DATA_FONT if col_num == 5 else DATA_FONT
            c.border = BORDER_THIN
            c.alignment = Alignment(horizontal="center", vertical="center") if col_num == 1 else align_data
            if idx % 2 == 1:
                c.fill = ZEBRA_FILL
        row_idx += 1

    audit_and_correct_worksheet(ws, candidate_header_row=3)

    buf = io.BytesIO()
    wb.save(buf)
    data = buf.getvalue()
    buf.close()
    return data


def export_logbook_notes_to_excel(evaluations_qs, group=None, lang="fr"):
    """Exporte la liste des évaluations (étoiles 1-5 ★) et commentaires des élèves au format Excel (.xlsx)."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Notes & Évaluations" if lang != "ar" else "التقييمات والملاحظات"
    if lang == "ar":
        ws.sheet_view.rightToLeft = True

    grp_label = (group.get_name(lang) if group else ("Tous les groupes" if lang != "ar" else "جميع المجموعات"))
    title_text = (
        f"GENIUS CHESS ACADEMY — CARNET DE NOTES (ÉTOILES ★ & COMMENTAIRES) ({grp_label})"
        if lang != "ar" else
        f"جمعية الشطرنج القاسمي — سجل تقييم التلاميذ بالنجوم والملاحظات ({grp_label})"
    )

    headers = (
        ["التاريخ", "رقم التسجيل", "التلميذ", "المجموعة", "النشاط", "النوع", "النجوم", "المستوى (★)", "الحصة المرتبطة", "تعليق المؤطر"]
        if lang == "ar" else
        ["Date", "Matricule", "Élève", "Groupe", "Activité", "Type", "Note (1-5)", "Étoiles (★)", "Séance liée", "Commentaire pédagogique"]
    )

    last_col = get_column_letter(len(headers))
    ws.merge_cells(f"A1:{last_col}1")
    ws["A1"].value = title_text
    ws["A1"].font = TITLE_FONT
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 30

    ws.row_dimensions[3].height = 26
    for col_num, h in enumerate(headers, 1):
        c = ws.cell(row=3, column=col_num, value=h)
        c.font = HEADER_FONT
        c.fill = GOLD_FILL
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = BORDER_THIN

    align_data = Alignment(horizontal="right" if lang == "ar" else "left", vertical="center", wrap_text=True)
    row_idx = 4
    for idx, ev in enumerate(evaluations_qs):
        ws.row_dimensions[row_idx].height = 24
        st_name = ev.student.get_full_name("ar" if lang == "ar" else "fr") if ev.student else "-"
        reg_no = ev.student.registration_number if ev.student else "-"
        grp_name = ev.group.get_name(lang) if ev.group else "-"
        act_name = ev.group.subject.get_name(lang) if (ev.group and ev.group.subject) else "-"
        sess_topic = ev.session_log.topic if ev.session_log else "-"
        vals = [
            ev.date.strftime("%d/%m/%Y"),
            reg_no,
            st_name,
            grp_name,
            act_name,
            ev.get_eval_type_display(),
            ev.stars,
            ev.get_stars_display(),
            sess_topic,
            ev.comment or "-",
        ]
        for col_num, val in enumerate(vals, 1):
            c = ws.cell(row=row_idx, column=col_num, value=sanitize_excel_cell(val))
            c.border = BORDER_THIN
            if col_num in (1, 2, 7, 8):
                c.alignment = Alignment(horizontal="center", vertical="center")
                c.font = Font(name="Segoe UI", size=10, bold=True, color="B45309") if col_num in (7, 8) else DATA_FONT
            else:
                c.alignment = align_data
                c.font = BOLD_DATA_FONT if col_num == 3 else DATA_FONT
            if idx % 2 == 1:
                c.fill = ZEBRA_FILL
        row_idx += 1

    audit_and_correct_worksheet(ws, candidate_header_row=3)

    buf = io.BytesIO()
    wb.save(buf)
    data = buf.getvalue()
    buf.close()
    return data
