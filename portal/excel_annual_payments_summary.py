import io
from datetime import date
from decimal import Decimal
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

from core.i18n import FRENCH_MONTHS, ARABIC_MONTHS
from academy.models import Student
from finance.models import Payment, Invoice, PaymentExemption
from portal.excel_export import sanitize_excel_cell


NAVY_FILL = PatternFill(start_color="001B57", end_color="001B57", fill_type="solid")
SUBHEADER_FILL = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
OUI_HEADER_FILL = PatternFill(start_color="047857", end_color="047857", fill_type="solid")
NON_HEADER_FILL = PatternFill(start_color="B91C1C", end_color="B91C1C", fill_type="solid")
OUI_CELL_FILL = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
NON_CELL_FILL = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
ZEBRA_FILL = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
PROF_TOTAL_FILL = PatternFill(start_color="EFF6FF", end_color="EFF6FF", fill_type="solid")
CENTRE_TOTAL_FILL = PatternFill(start_color="FFFBEB", end_color="FFFBEB", fill_type="solid")
GRAND_TOTAL_FILL = PatternFill(start_color="ECFDF5", end_color="ECFDF5", fill_type="solid")
COUNT_ROW_FILL = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")

THIN_SIDE = Side(style="thin", color="CBD5E1")
MED_NAVY = Side(style="medium", color="001B57")
CELL_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)
MONTH_HEADER_BORDER = Border(left=MED_NAVY, right=MED_NAVY, top=MED_NAVY, bottom=THIN_SIDE)


def _get_school_year_months(start_year=2026):
    """Retourne les 10 mois de Septembre start_year à Juin start_year+1."""
    return [
        (9, start_year),
        (10, start_year),
        (11, start_year),
        (12, start_year),
        (1, start_year + 1),
        (2, start_year + 1),
        (3, start_year + 1),
        (4, start_year + 1),
        (5, start_year + 1),
        (6, start_year + 1),
    ]


def generate_annual_payments_oui_non_excel(academic_start_year=2026, lang="fr"):
    """
    Génère un fichier Excel unique contenant :
    - Colonne 1 : Nom et Prénom de tous les élèves actifs (1 ligne par élève)
    - Colonne 2 : Activité(s) suivie(s)
    - Colonnes mensuelles : Septembre 2026 à Juin 2027, chacune divisée en 2 sous-colonnes (OUI / NON)
    - En bas de chaque mois :
      * Effectif OUI / NON
      * Somme reçue par le Prof (coach_share)
      * Somme reçue par le Centre (centre_share)
      * Total encaissé du mois
    """
    months = _get_school_year_months(academic_start_year)
    month_names_map = ARABIC_MONTHS if lang == "ar" else FRENCH_MONTHS

    wb = Workbook()
    ws = wb.active
    ws.title = f"Paiements {academic_start_year}-{academic_start_year + 1}" if lang == "fr" else f"الأداءات {academic_start_year}-{academic_start_year + 1}"
    if lang == "ar":
        ws.views.sheetView[0].rightToLeft = True

    total_cols = 2 + len(months) * 2
    last_col_letter = get_column_letter(total_cols)

    # Titre principal
    ws.merge_cells(f"A1:{last_col_letter}1")
    title_cell = ws["A1"]
    title_cell.value = (
        f"GENIUS CHESS ACADEMY — Tableau Récapitulatif des Paiements (Septembre {academic_start_year} - Juin {academic_start_year + 1})"
        if lang == "fr" else
        f"أكاديمية جينيوس للشطرنج — الجدول السنوي للأداءات (شتنبر {academic_start_year} - يونيو {academic_start_year + 1})"
    )
    title_cell.font = Font(name="Segoe UI", size=14, bold=True, color="001B57")
    title_cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 28

    ws.merge_cells(f"A2:{last_col_letter}2")
    sub_cell = ws["A2"]
    sub_cell.value = (
        "Chaque élève figure une seule fois • Statut mensuel OUI / NON et parts Professeur / Centre en bas de chaque mois"
        if lang == "fr" else
        "كل تلميذ يظهر مرة واحدة • حالة الأداء الشهرية (نعم / لا) ومجموع حصة المدرب والمركز أسفل كل شهر"
    )
    sub_cell.font = Font(name="Segoe UI", size=10, italic=True, color="475569")
    sub_cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[2].height = 20

    # En-têtes (Lignes 3 & 4)
    ws.merge_cells("A3:A4")
    ws.merge_cells("B3:B4")
    h_name = ws["A3"]
    h_name.value = "Nom et Prénom" if lang == "fr" else "الاسم والنسب"
    h_act = ws["B3"]
    h_act.value = "Activité(s)" if lang == "fr" else "النشاط"

    for cell in (h_name, h_act, ws["A4"], ws["B4"]):
        cell.fill = NAVY_FILL
        cell.font = Font(name="Segoe UI", size=10, bold=True, color="FFFFFF")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = CELL_BORDER

    oui_lbl = "OUI" if lang == "fr" else "نعم"
    non_lbl = "NON" if lang == "fr" else "لا"

    for idx, (m, y) in enumerate(months):
        c_oui = 3 + idx * 2
        c_non = c_oui + 1
        ws.merge_cells(start_row=3, start_column=c_oui, end_row=3, end_column=c_non)
        m_label = str(month_names_map.get(m, m))
        if lang == "fr":
            m_label = m_label.capitalize()
        m_cell = ws.cell(row=3, column=c_oui, value=f"{m_label} {y}")
        m_cell.fill = SUBHEADER_FILL
        m_cell.font = Font(name="Segoe UI", size=10, bold=True, color="FFFFFF")
        m_cell.alignment = Alignment(horizontal="center", vertical="center")
        m_cell.border = MONTH_HEADER_BORDER
        ws.cell(row=3, column=c_non).border = MONTH_HEADER_BORDER

        c_oui_cell = ws.cell(row=4, column=c_oui, value=oui_lbl)
        c_oui_cell.fill = OUI_HEADER_FILL
        c_oui_cell.font = Font(name="Segoe UI", size=9, bold=True, color="FFFFFF")
        c_oui_cell.alignment = Alignment(horizontal="center", vertical="center")
        c_oui_cell.border = CELL_BORDER

        c_non_cell = ws.cell(row=4, column=c_non, value=non_lbl)
        c_non_cell.fill = NON_HEADER_FILL
        c_non_cell.font = Font(name="Segoe UI", size=9, bold=True, color="FFFFFF")
        c_non_cell.alignment = Alignment(horizontal="center", vertical="center")
        c_non_cell.border = CELL_BORDER

    ws.row_dimensions[3].height = 24
    ws.row_dimensions[4].height = 20

    # Préchargement optimisé des statuts de paiement et des parts Prof / Centre
    paid_set = set()
    coach_totals = {(m, y): Decimal("0.00") for (m, y) in months}
    centre_totals = {(m, y): Decimal("0.00") for (m, y) in months}
    months_set = set(months)

    for ex in PaymentExemption.objects.all():
        if (ex.period_month, ex.period_year) in months_set:
            paid_set.add((ex.student_id, ex.period_month, ex.period_year))

    for inv in Invoice.objects.filter(status__in=("paid", "exempt")):
        if (inv.period_month, inv.period_year) in months_set:
            paid_set.add((inv.student_id, inv.period_month, inv.period_year))

    payments_qs = Payment.objects.select_related("invoice", "student").prefetch_related("student__groups")
    for p in payments_qs:
        pm = p.period_month or (p.invoice.period_month if p.invoice else (p.payment_date.month if p.payment_date else None))
        py = p.period_year or (p.invoice.period_year if p.invoice else (p.payment_date.year if p.payment_date else None))
        if (pm, py) in months_set and p.amount and p.amount > 0:
            paid_set.add((p.student_id, pm, py))
            coach_totals[(pm, py)] += p.coach_share
            centre_totals[(pm, py)] += p.centre_share

    students = list(
        Student.objects.filter(active=True)
        .prefetch_related("groups__subject")
        .order_by("last_name_fr", "first_name_fr", "id")
    )

    oui_counts = {(m, y): 0 for (m, y) in months}
    non_counts = {(m, y): 0 for (m, y) in months}

    row_idx = 5
    for st_idx, st in enumerate(students):
        full_name = st.get_full_name(lang) or st.get_full_name("fr")
        act_names = []
        seen_acts = set()
        for grp in st.groups.all():
            subj = grp.subject
            if subj and subj.id not in seen_acts:
                seen_acts.add(subj.id)
                act_names.append(subj.name_ar if lang == "ar" and subj.name_ar else subj.name_fr)
        act_text = ", ".join(act_names) if act_names else "—"

        c1 = ws.cell(row=row_idx, column=1, value=sanitize_excel_cell(full_name))
        c1.font = Font(name="Segoe UI", size=10, bold=True, color="0F172A")
        c1.alignment = Alignment(horizontal="right" if lang == "ar" else "left", vertical="center")
        c1.border = CELL_BORDER

        c2 = ws.cell(row=row_idx, column=2, value=sanitize_excel_cell(act_text))
        c2.font = Font(name="Segoe UI", size=9, color="334155")
        c2.alignment = Alignment(horizontal="right" if lang == "ar" else "left", vertical="center")
        c2.border = CELL_BORDER

        if st_idx % 2 == 1:
            c1.fill = ZEBRA_FILL
            c2.fill = ZEBRA_FILL

        for m_idx, (m, y) in enumerate(months):
            c_oui = 3 + m_idx * 2
            c_non = c_oui + 1
            is_paid = (st.id, m, y) in paid_set

            cell_oui = ws.cell(row=row_idx, column=c_oui)
            cell_non = ws.cell(row=row_idx, column=c_non)
            cell_oui.border = CELL_BORDER
            cell_non.border = CELL_BORDER
            cell_oui.alignment = Alignment(horizontal="center", vertical="center")
            cell_non.alignment = Alignment(horizontal="center", vertical="center")

            if is_paid:
                cell_oui.value = oui_lbl
                cell_oui.fill = OUI_CELL_FILL
                cell_oui.font = Font(name="Segoe UI", size=9, bold=True, color="166534")
                cell_non.value = ""
                oui_counts[(m, y)] += 1
            else:
                cell_oui.value = ""
                cell_non.value = ""
                non_counts[(m, y)] += 1

        ws.row_dimensions[row_idx].height = 20
        row_idx += 1

    # Ligne effectif OUI / NON
    ws.merge_cells(start_row=row_idx, start_column=1, end_row=row_idx, end_column=2)
    lbl_cnt = ws.cell(
        row=row_idx,
        column=1,
        value="Nombre d'élèves (OUI / NON)" if lang == "fr" else "عدد التلاميذ (نعم / لا)",
    )
    lbl_cnt.font = Font(name="Segoe UI", size=10, bold=True, color="0F172A")
    lbl_cnt.fill = COUNT_ROW_FILL
    lbl_cnt.alignment = Alignment(horizontal="center", vertical="center")
    lbl_cnt.border = CELL_BORDER
    ws.cell(row=row_idx, column=2).border = CELL_BORDER
    ws.cell(row=row_idx, column=2).fill = COUNT_ROW_FILL

    for m_idx, (m, y) in enumerate(months):
        c_oui = 3 + m_idx * 2
        c_non = c_oui + 1
        co = ws.cell(row=row_idx, column=c_oui, value=oui_counts[(m, y)])
        cn = ws.cell(row=row_idx, column=c_non, value=non_counts[(m, y)])
        for c, col_hex in ((co, "166534"), (cn, "991B1B")):
            c.fill = COUNT_ROW_FILL
            c.font = Font(name="Segoe UI", size=10, bold=True, color=col_hex)
            c.alignment = Alignment(horizontal="center", vertical="center")
            c.border = CELL_BORDER
    ws.row_dimensions[row_idx].height = 22
    row_idx += 1

    # Lignes Somme Prof / Somme Centre / Total Mois en bas de chaque mois
    summary_specs = [
        (
            "Somme reçue par le Prof (DH)" if lang == "fr" else "مجموع حصة المدرب (درهم)",
            coach_totals,
            PROF_TOTAL_FILL,
            "1D4ED8",
        ),
        (
            "Somme reçue par le Centre (DH)" if lang == "fr" else "مجموع حصة المركز (درهم)",
            centre_totals,
            CENTRE_TOTAL_FILL,
            "B45309",
        ),
        (
            "Total encaissé du mois (DH)" if lang == "fr" else "المجموع المحصل للشهر (درهم)",
            {k: coach_totals[k] + centre_totals[k] for k in months},
            GRAND_TOTAL_FILL,
            "047857",
        ),
    ]

    today = date.today()
    current_ym = (today.year, today.month)

    for label, totals_dict, fill, text_hex in summary_specs:
        ws.merge_cells(start_row=row_idx, start_column=1, end_row=row_idx, end_column=2)
        lbl_cell = ws.cell(row=row_idx, column=1, value=label)
        lbl_cell.font = Font(name="Segoe UI", size=10, bold=True, color=text_hex)
        lbl_cell.fill = fill
        lbl_cell.alignment = Alignment(horizontal="center", vertical="center")
        lbl_cell.border = CELL_BORDER
        ws.cell(row=row_idx, column=2).fill = fill
        ws.cell(row=row_idx, column=2).border = CELL_BORDER

        for m_idx, (m, y) in enumerate(months):
            c_oui = 3 + m_idx * 2
            c_non = c_oui + 1
            ws.merge_cells(start_row=row_idx, start_column=c_oui, end_row=row_idx, end_column=c_non)
            is_future_month = (y, m) > current_ym
            val_cell = ws.cell(
                row=row_idx,
                column=c_oui,
                value=None if is_future_month else float(totals_dict[(m, y)]),
            )
            if not is_future_month:
                val_cell.number_format = '#,##0.00 "DH"'
            val_cell.font = Font(name="Segoe UI", size=10, bold=True, color=text_hex)
            val_cell.fill = fill
            val_cell.alignment = Alignment(horizontal="center", vertical="center")
            val_cell.border = CELL_BORDER
            ws.cell(row=row_idx, column=c_non).fill = fill
            ws.cell(row=row_idx, column=c_non).border = CELL_BORDER

        ws.row_dimensions[row_idx].height = 24
        row_idx += 1

    # Largeurs de colonnes ajustées
    max_name_len = max([len(st.get_full_name(lang) or st.get_full_name("fr")) for st in students] + [18])
    ws.column_dimensions["A"].width = min(38, max(22, max_name_len + 4))
    ws.column_dimensions["B"].width = 24
    for col_i in range(3, total_cols + 1):
        ws.column_dimensions[get_column_letter(col_i)].width = 8.5

    ws.freeze_panes = "C5"
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return output.getvalue()
