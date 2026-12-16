import io
import re
from datetime import date, datetime
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

from academy.models import Group, Student, Attendance, SessionSchedule
from finance.models import Invoice, Payment, PaymentExemption
from core.i18n import FRENCH_MONTHS, ARABIC_MONTHS


# Couleurs et styles cohérents avec la charte GCA
NAVY_DARK = "0A192F"
NAVY_MID = "1E3A8A"
SUBHEADER_BG = "E2E8F0"
GROUP_BANNER_BG = "EFF6FF"
BORDER_COLOR = "94A3B8"
BORDER_LIGHT = "CBD5E1"

FILL_NAVY = PatternFill(start_color=NAVY_DARK, end_color=NAVY_DARK, fill_type="solid")
FILL_NAVY_MID = PatternFill(start_color=NAVY_MID, end_color=NAVY_MID, fill_type="solid")
FILL_SUBHEADER = PatternFill(start_color=SUBHEADER_BG, end_color=SUBHEADER_BG, fill_type="solid")
FILL_GROUP_BANNER = PatternFill(start_color=GROUP_BANNER_BG, end_color=GROUP_BANNER_BG, fill_type="solid")
FILL_ZEBRA = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")

# Couleurs par Trimestre
FILL_TRIM_1 = PatternFill(start_color="1D4ED8", end_color="1D4ED8", fill_type="solid")  # Bleu Roi
FILL_TRIM_2 = PatternFill(start_color="047857", end_color="047857", fill_type="solid")  # Émeraude
FILL_TRIM_3 = PatternFill(start_color="6D28D9", end_color="6D28D9", fill_type="solid")  # Violet
FILL_SECTION_HEADER = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")

# Couleurs présences
FILL_PRESENT = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
FONT_PRESENT = Font(name="Calibri", size=10, bold=True, color="166534")

FILL_ABSENT = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
FONT_ABSENT = Font(name="Calibri", size=10, bold=True, color="991B1B")

FILL_LATE = PatternFill(start_color="FFEDD5", end_color="FFEDD5", fill_type="solid")
FONT_LATE = Font(name="Calibri", size=10, bold=True, color="9A3412")

FILL_JUSTIFIED = PatternFill(start_color="E0E7FF", end_color="E0E7FF", fill_type="solid")
FONT_JUSTIFIED = Font(name="Calibri", size=10, bold=True, color="3730A3")

# Couleurs paiements
FILL_PAID = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
FONT_PAID = Font(name="Calibri", size=9, bold=True, color="166534")

FILL_UNPAID = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
FONT_UNPAID = Font(name="Calibri", size=9, bold=True, color="991B1B")

FILL_PARTIAL = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
FONT_PARTIAL = Font(name="Calibri", size=9, bold=True, color="92400E")

FILL_EXEMPT = PatternFill(start_color="E0F2FE", end_color="E0F2FE", fill_type="solid")
FONT_EXEMPT = Font(name="Calibri", size=8, bold=True, color="0369A1")

# Bordures
THIN_SIDE = Side(style="thin", color=BORDER_LIGHT)
MED_NAVY_SIDE = Side(style="medium", color=NAVY_DARK)
DOUBLE_BOTTOM_SIDE = Side(style="double", color=NAVY_DARK)

CELL_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)
HEADER_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=MED_NAVY_SIDE, bottom=THIN_SIDE)
MONTH_END_BORDER = Border(left=THIN_SIDE, right=MED_NAVY_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)
TOTAL_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=MED_NAVY_SIDE, bottom=DOUBLE_BOTTOM_SIDE)
TOTAL_MONTH_END_BORDER = Border(left=THIN_SIDE, right=MED_NAVY_SIDE, top=MED_NAVY_SIDE, bottom=DOUBLE_BOTTOM_SIDE)

TOTAL_ROW_BG = PatternFill(start_color="DBEAFE", end_color="DBEAFE", fill_type="solid")
GRAND_TOTAL_BG = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")


def _safe_sheet_title(raw_title, existing_titles):
    """Nettoie un nom d'onglet Excel (<= 31 caractères, sans caractères interdits, unique)."""
    cleaned = re.sub(r'[\\/*?:\[\]]', '-', str(raw_title or 'Onglet')).strip()
    if not cleaned:
        cleaned = "Onglet"
    base = cleaned[:31]
    candidate = base
    idx = 2
    while candidate in existing_titles:
        suffix = f" ({idx})"
        candidate = f"{base[:31 - len(suffix)]}{suffix}"
        idx += 1
    existing_titles.add(candidate)
    return candidate


def _get_academic_months(academic_start_year):
    """Retourne la liste des (month, year) de Septembre Y à Juin Y+1."""
    return [
        (9, academic_start_year),
        (10, academic_start_year),
        (11, academic_start_year),
        (12, academic_start_year),
        (1, academic_start_year + 1),
        (2, academic_start_year + 1),
        (3, academic_start_year + 1),
        (4, academic_start_year + 1),
        (5, academic_start_year + 1),
        (6, academic_start_year + 1),
    ]


def _get_academic_trimesters(academic_start_year, lang="fr"):
    """
    Retourne le découpage officiel des 3 trimestres de l'année académique :
    - Trimestre 1 : Septembre à Décembre
    - Trimestre 2 : Janvier à Mars
    - Trimestre 3 : Avril à Juin
    """
    if lang == "ar":
        return [
            {
                'code': 'T1',
                'short_title': 'الأسدس/الدورة 1 (شتنبر-دجنبر)',
                'banner_title': f'الدورة الأولى (Trimestre 1 : شتنبر — دجنبر {academic_start_year})',
                'fill': FILL_TRIM_1,
                'months': [(9, academic_start_year), (10, academic_start_year), (11, academic_start_year), (12, academic_start_year)],
            },
            {
                'code': 'T2',
                'short_title': 'الدورة 2 (يناير-مارس)',
                'banner_title': f'الدورة الثانية (Trimestre 2 : يناير — مارس {academic_start_year + 1})',
                'fill': FILL_TRIM_2,
                'months': [(1, academic_start_year + 1), (2, academic_start_year + 1), (3, academic_start_year + 1)],
            },
            {
                'code': 'T3',
                'short_title': 'الدورة 3 (أبريل-يونيو)',
                'banner_title': f'الدورة الثالثة (Trimestre 3 : أبريل — يونيو {academic_start_year + 1})',
                'fill': FILL_TRIM_3,
                'months': [(4, academic_start_year + 1), (5, academic_start_year + 1), (6, academic_start_year + 1)],
            },
        ]
    return [
        {
            'code': 'T1',
            'short_title': 'Trimestre 1 (Sep-Déc)',
            'banner_title': f'TRIMESTRE 1 (Septembre — Décembre {academic_start_year})',
            'fill': FILL_TRIM_1,
            'months': [(9, academic_start_year), (10, academic_start_year), (11, academic_start_year), (12, academic_start_year)],
        },
        {
            'code': 'T2',
            'short_title': 'Trimestre 2 (Jan-Mar)',
            'banner_title': f'TRIMESTRE 2 (Janvier — Mars {academic_start_year + 1})',
            'fill': FILL_TRIM_2,
            'months': [(1, academic_start_year + 1), (2, academic_start_year + 1), (3, academic_start_year + 1)],
        },
        {
            'code': 'T3',
            'short_title': 'Trimestre 3 (Avr-Juin)',
            'banner_title': f'TRIMESTRE 3 (Avril — Juin {academic_start_year + 1})',
            'fill': FILL_TRIM_3,
            'months': [(4, academic_start_year + 1), (5, academic_start_year + 1), (6, academic_start_year + 1)],
        },
    ]


def _trimester_info_for_month(m_num, lang="fr"):
    """Retourne le libellé et la couleur du trimestre auquel appartient un mois donné."""
    if m_num in (9, 10, 11, 12):
        return ("TRIMESTRE 1 (Sep–Déc)" if lang != "ar" else "الدورة 1 (شتنبر–دجنبر)"), FILL_TRIM_1
    if m_num in (1, 2, 3):
        return ("TRIMESTRE 2 (Jan–Mar)" if lang != "ar" else "الدورة 2 (يناير–مارس)"), FILL_TRIM_2
    return ("TRIMESTRE 3 (Avr–Juin)" if lang != "ar" else "الدورة 3 (أبريل–يونيو)"), FILL_TRIM_3


def _attendance_code(status):
    return {
        'present': 'P',
        'absent': 'A',
        'late': 'R',
        'justified': 'J',
    }.get(status, '')


def _apply_attendance_style(cell, code):
    if not code:
        return
    primary = code.split('/')[0].strip()
    if primary == 'P':
        cell.fill = FILL_PRESENT
        cell.font = FONT_PRESENT
    elif primary == 'A':
        cell.fill = FILL_ABSENT
        cell.font = FONT_ABSENT
    elif primary == 'R':
        cell.fill = FILL_LATE
        cell.font = FONT_LATE
    elif primary == 'J':
        cell.fill = FILL_JUSTIFIED
        cell.font = FONT_JUSTIFIED


def _resolve_payment_state(student_id, group_id, year, month, today,
                           exemptions_set, inv_by_stu_grp, inv_by_stu, payments_set):
    """
    Détermine l'état de paiement d'un élève pour un mois donné.
    Retourne un tuple (col_target, label, fill, font) où col_target vaut 'oui', 'non' ou None.
    """
    if (student_id, year, month) in exemptions_set:
        return 'oui', 'EXONÉRÉ', FILL_EXEMPT, FONT_EXEMPT

    inv = None
    if group_id is not None:
        inv = inv_by_stu_grp.get((student_id, group_id, year, month))
    if inv is None:
        inv = inv_by_stu.get((student_id, year, month))

    if inv is not None:
        if inv.is_exempt or inv.status == 'exempt':
            return 'oui', 'EXONÉRÉ', FILL_EXEMPT, FONT_EXEMPT
        if inv.status == 'paid':
            return 'oui', 'OUI', FILL_PAID, FONT_PAID
        if inv.status == 'partial':
            return 'oui', 'PARTIEL', FILL_PARTIAL, FONT_PARTIAL
        return 'non', 'NON', FILL_UNPAID, FONT_UNPAID

    if (student_id, year, month) in payments_set:
        return 'oui', 'OUI', FILL_PAID, FONT_PAID

    if (year, month) <= (today.year, today.month):
        return 'non', 'NON', FILL_UNPAID, FONT_UNPAID
    return None, '', None, None


def _render_blocks_section(ws, curr_row, blocks, months_list, today, preloaded_data, lang="fr", section_banner=None):
    """
    Écrit dans la feuille `ws` à partir de `curr_row` une section de blocs de groupes
    pour la liste de mois `months_list`, avec :
    - Bandeau de section optionnel (ex: Trimestre 1 / Trimestre 2 / Trimestre 3 / Annuel)
    - Ligne d'en-tête des Trimestres au-dessus des Mois
    - Ligne des Mois, ligne S1..S4 + Payé, ligne présence + OUI/NON
    - Lignes d'élèves + ligne TOTAL PAYANTS par groupe
    - Ligne TOTAL GÉNÉRAL de la section si plusieurs groupes
    Retourne le nouveau `curr_row`.
    """
    total_cols = 2 + len(months_list) * 6

    group_month_dates = preloaded_data['group_month_dates']
    att_map = preloaded_data['att_map']
    exemptions_set = preloaded_data['exemptions_set']
    inv_by_stu_grp = preloaded_data['inv_by_stu_grp']
    inv_by_stu = preloaded_data['inv_by_stu']
    payments_set = preloaded_data['payments_set']

    month_dict = ARABIC_MONTHS if lang == "ar" else FRENCH_MONTHS

    if section_banner:
        ws.merge_cells(start_row=curr_row, start_column=1, end_row=curr_row, end_column=total_cols)
        sec_cell = ws.cell(row=curr_row, column=1, value=section_banner['title'])
        sec_cell.font = Font(name="Calibri", size=12, bold=True, color="FFFFFF")
        sec_fill = section_banner.get('fill', FILL_SECTION_HEADER)
        sec_cell.fill = sec_fill
        sec_cell.alignment = Alignment(horizontal="center", vertical="center")
        for c_i in range(1, total_cols + 1):
            ws.cell(row=curr_row, column=c_i).fill = sec_fill
            ws.cell(row=curr_row, column=c_i).border = HEADER_BORDER
        ws.row_dimensions[curr_row].height = 26
        curr_row += 1

    sheet_paid_totals = [0] * len(months_list)
    sheet_exempt_totals = [0] * len(months_list)
    sheet_unpaid_totals = [0] * len(months_list)

    for block in blocks:
        group = block['group']
        subject_name = block['subject_name']
        group_name = block['group_name']
        trainers_str = block['trainers']
        students = block['students']

        # 1. Bandeau Matière / Professeur / Groupe
        ws.merge_cells(start_row=curr_row, start_column=1, end_row=curr_row, end_column=total_cols)
        banner_cell = ws.cell(row=curr_row, column=1)
        banner_cell.value = (
            f"ACTIVITÉ / MATIÈRE : {subject_name}    |    PROFESSEUR : {trainers_str}    |    GROUPE : {group_name}    ({len(students)} élève(s))"
        )
        banner_cell.font = Font(name="Calibri", size=11, bold=True, color="0A192F")
        banner_cell.fill = FILL_GROUP_BANNER
        banner_cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
        for col_i in range(1, total_cols + 1):
            ws.cell(row=curr_row, column=col_i).border = HEADER_BORDER
            ws.cell(row=curr_row, column=col_i).fill = FILL_GROUP_BANNER
        ws.row_dimensions[curr_row].height = 24
        curr_row += 1

        # 2. Lignes d'en-tête du tableau (4 lignes : Trimestre / Mois / S1..S4+Payé / Présence+OUI/NON)
        row_trims = curr_row
        row_months = curr_row + 1
        row_subs = curr_row + 2
        row_labels = curr_row + 3

        ws.row_dimensions[row_trims].height = 20
        ws.row_dimensions[row_months].height = 22
        ws.row_dimensions[row_subs].height = 20
        ws.row_dimensions[row_labels].height = 20

        # Colonnes fixes A & B fusionnées verticalement sur les 4 lignes d'en-tête
        ws.merge_cells(start_row=row_trims, start_column=1, end_row=row_labels, end_column=1)
        c_no = ws.cell(row=row_trims, column=1, value="N°")
        c_no.font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
        c_no.fill = FILL_NAVY
        c_no.alignment = Alignment(horizontal="center", vertical="center")

        ws.merge_cells(start_row=row_trims, start_column=2, end_row=row_labels, end_column=2)
        c_name = ws.cell(row=row_trims, column=2, value="NOM ET PRENOM" if lang != "ar" else "الاسم الكامل")
        c_name.font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
        c_name.fill = FILL_NAVY
        c_name.alignment = Alignment(horizontal="center", vertical="center")

        for r_i in range(row_trims, row_labels + 1):
            ws.cell(row=r_i, column=1).border = CELL_BORDER
            ws.cell(row=r_i, column=2).border = CELL_BORDER

        # Regrouper les mois consécutifs appartenant au même trimestre pour fusionner l'en-tête de Trimestre
        trim_spans = []
        for m_idx, (m_num, _y_num) in enumerate(months_list):
            t_label, t_fill = _trimester_info_for_month(m_num, lang=lang)
            if trim_spans and trim_spans[-1]['label'] == t_label:
                trim_spans[-1]['end_idx'] = m_idx
            else:
                trim_spans.append({
                    'label': t_label,
                    'fill': t_fill,
                    'start_idx': m_idx,
                    'end_idx': m_idx,
                })

        for sp in trim_spans:
            c_start = 3 + sp['start_idx'] * 6
            c_end = 3 + sp['end_idx'] * 6 + 5
            ws.merge_cells(start_row=row_trims, start_column=c_start, end_row=row_trims, end_column=c_end)
            ct = ws.cell(row=row_trims, column=c_start, value=sp['label'])
            ct.font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
            ct.fill = sp['fill']
            ct.alignment = Alignment(horizontal="center", vertical="center")
            for col_c in range(c_start, c_end + 1):
                cell_t = ws.cell(row=row_trims, column=col_c)
                cell_t.fill = sp['fill']
                cell_t.border = MONTH_END_BORDER if col_c == c_end else CELL_BORDER

        # En-têtes pour chaque mois
        for m_idx, (m_num, y_num) in enumerate(months_list):
            base_col = 3 + m_idx * 6
            m_label = f"{month_dict.get(m_num, str(m_num)).capitalize()} {y_num}"

            # Ligne Mois (fusionnée sur 6 colonnes)
            ws.merge_cells(start_row=row_months, start_column=base_col, end_row=row_months, end_column=base_col + 5)
            cm = ws.cell(row=row_months, column=base_col, value=m_label)
            cm.font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
            cm.fill = FILL_NAVY_MID if m_idx % 2 == 0 else FILL_NAVY
            cm.alignment = Alignment(horizontal="center", vertical="center")
            for c_off in range(6):
                cell_m = ws.cell(row=row_months, column=base_col + c_off)
                cell_m.fill = FILL_NAVY_MID if m_idx % 2 == 0 else FILL_NAVY
                cell_m.border = MONTH_END_BORDER if c_off == 5 else CELL_BORDER

            # Ligne S1..S4 + Payé
            for s_off in range(4):
                cs = ws.cell(row=row_subs, column=base_col + s_off, value=f"S{s_off + 1}")
                cs.font = Font(name="Calibri", size=9, bold=True, color="0A192F")
                cs.fill = FILL_SUBHEADER
                cs.alignment = Alignment(horizontal="center", vertical="center")
                cs.border = CELL_BORDER

            ws.merge_cells(start_row=row_subs, start_column=base_col + 4, end_row=row_subs, end_column=base_col + 5)
            cp = ws.cell(row=row_subs, column=base_col + 4, value="Payé" if lang != "ar" else "الأداء")
            cp.font = Font(name="Calibri", size=9, bold=True, color="0A192F")
            cp.fill = FILL_SUBHEADER
            cp.alignment = Alignment(horizontal="center", vertical="center")
            ws.cell(row=row_subs, column=base_col + 4).border = CELL_BORDER
            ws.cell(row=row_subs, column=base_col + 5).fill = FILL_SUBHEADER
            ws.cell(row=row_subs, column=base_col + 5).border = MONTH_END_BORDER

            # Ligne Présence (fusionnée sur S1..S4) + OUI / NON
            ws.merge_cells(start_row=row_labels, start_column=base_col, end_row=row_labels, end_column=base_col + 3)
            cpr = ws.cell(row=row_labels, column=base_col, value="présence" if lang != "ar" else "الحضور")
            cpr.font = Font(name="Calibri", size=9, italic=True, bold=True, color="334155")
            cpr.fill = FILL_GROUP_BANNER
            cpr.alignment = Alignment(horizontal="center", vertical="center")
            for c_off in range(4):
                ws.cell(row=row_labels, column=base_col + c_off).fill = FILL_GROUP_BANNER
                ws.cell(row=row_labels, column=base_col + c_off).border = CELL_BORDER

            co = ws.cell(row=row_labels, column=base_col + 4, value="OUI")
            co.font = Font(name="Calibri", size=8, bold=True, color="166534")
            co.fill = FILL_PAID
            co.alignment = Alignment(horizontal="center", vertical="center")
            co.border = CELL_BORDER

            cn = ws.cell(row=row_labels, column=base_col + 5, value="NON")
            cn.font = Font(name="Calibri", size=8, bold=True, color="991B1B")
            cn.fill = FILL_UNPAID
            cn.alignment = Alignment(horizontal="center", vertical="center")
            cn.border = MONTH_END_BORDER

        curr_row += 4

        # 3. Lignes des élèves du groupe
        if not students:
            ws.merge_cells(start_row=curr_row, start_column=1, end_row=curr_row, end_column=total_cols)
            empty_cell = ws.cell(row=curr_row, column=1, value="Aucun élève inscrit dans ce groupe.")
            empty_cell.font = Font(name="Calibri", size=10, italic=True, color="64748B")
            empty_cell.alignment = Alignment(horizontal="center", vertical="center")
            ws.row_dimensions[curr_row].height = 20
            curr_row += 2
            continue

        group_id = group.id if group else None

        grp_paid_counts = [0] * len(months_list)
        grp_exempt_counts = [0] * len(months_list)
        grp_unpaid_counts = [0] * len(months_list)

        for idx, st in enumerate(students, start=1):
            ws.row_dimensions[curr_row].height = 20
            is_zebra = (idx % 2 == 0)

            c_idx = ws.cell(row=curr_row, column=1, value=idx)
            c_idx.font = Font(name="Calibri", size=10, bold=True, color="475569")
            c_idx.alignment = Alignment(horizontal="center", vertical="center")
            c_idx.border = CELL_BORDER
            if is_zebra:
                c_idx.fill = FILL_ZEBRA

            st_name = st.get_full_name("ar" if lang == "ar" else "fr")
            c_st = ws.cell(row=curr_row, column=2, value=st_name)
            c_st.font = Font(name="Calibri", size=10, bold=True, color="0F172A")
            c_st.alignment = Alignment(horizontal="right" if lang == "ar" else "left", vertical="center")
            c_st.border = CELL_BORDER
            if is_zebra:
                c_st.fill = FILL_ZEBRA

            for m_idx, (m_num, y_num) in enumerate(months_list):
                base_col = 3 + m_idx * 6

                dates_in_month = group_month_dates.get((group_id, y_num, m_num), []) if group_id else []
                for s_off in range(4):
                    cell_s = ws.cell(row=curr_row, column=base_col + s_off)
                    cell_s.alignment = Alignment(horizontal="center", vertical="center")
                    cell_s.border = CELL_BORDER
                    if is_zebra:
                        cell_s.fill = FILL_ZEBRA

                    val = ""
                    if s_off < len(dates_in_month):
                        if s_off == 3 and len(dates_in_month) > 4:
                            codes = [att_map.get((st.id, group_id, d), '') for d in dates_in_month[3:]]
                            codes = [c for c in codes if c]
                            val = "/".join(codes)
                        else:
                            val = att_map.get((st.id, group_id, dates_in_month[s_off]), '')

                    if val:
                        cell_s.value = val
                        _apply_attendance_style(cell_s, val)

                cell_oui = ws.cell(row=curr_row, column=base_col + 4)
                cell_non = ws.cell(row=curr_row, column=base_col + 5)
                cell_oui.alignment = Alignment(horizontal="center", vertical="center")
                cell_non.alignment = Alignment(horizontal="center", vertical="center")
                cell_oui.border = CELL_BORDER
                cell_non.border = MONTH_END_BORDER
                if is_zebra:
                    cell_oui.fill = FILL_ZEBRA
                    cell_non.fill = FILL_ZEBRA

                target, pay_label, pay_fill, pay_font = _resolve_payment_state(
                    st.id, group_id, y_num, m_num, today,
                    exemptions_set, inv_by_stu_grp, inv_by_stu, payments_set
                )
                if target == 'oui':
                    cell_oui.value = pay_label
                    cell_oui.fill = pay_fill
                    cell_oui.font = pay_font
                    if pay_label == 'EXONÉRÉ':
                        grp_exempt_counts[m_idx] += 1
                        sheet_exempt_totals[m_idx] += 1
                    else:
                        grp_paid_counts[m_idx] += 1
                        sheet_paid_totals[m_idx] += 1
                elif target == 'non':
                    cell_non.value = pay_label
                    cell_non.fill = pay_fill
                    cell_non.font = pay_font
                    grp_unpaid_counts[m_idx] += 1
                    sheet_unpaid_totals[m_idx] += 1

            curr_row += 1

        # 4. Ligne de TOTAL DES PAYANTS du groupe pour chaque mois
        ws.row_dimensions[curr_row].height = 23
        ws.merge_cells(start_row=curr_row, start_column=1, end_row=curr_row, end_column=2)
        c_tot_lbl = ws.cell(
            row=curr_row,
            column=1,
            value=(
                f"TOTAL PAYANTS ({group_name})"
                if lang != "ar" else
                f"مجموع المؤدين ({group_name})"
            ),
        )
        c_tot_lbl.font = Font(name="Calibri", size=10, bold=True, color=NAVY_DARK)
        c_tot_lbl.fill = TOTAL_ROW_BG
        c_tot_lbl.alignment = Alignment(horizontal="right" if lang == "ar" else "left", vertical="center", indent=1)
        ws.cell(row=curr_row, column=1).border = TOTAL_BORDER
        ws.cell(row=curr_row, column=2).fill = TOTAL_ROW_BG
        ws.cell(row=curr_row, column=2).border = TOTAL_BORDER

        for m_idx, (m_num, y_num) in enumerate(months_list):
            base_col = 3 + m_idx * 6
            paid_n = grp_paid_counts[m_idx]
            ex_n = grp_exempt_counts[m_idx]
            unpaid_n = grp_unpaid_counts[m_idx]

            ws.merge_cells(start_row=curr_row, start_column=base_col, end_row=curr_row, end_column=base_col + 3)
            c_summary = ws.cell(row=curr_row, column=base_col)
            if paid_n > 0 or ex_n > 0 or unpaid_n > 0 or (y_num, m_num) <= (today.year, today.month):
                if ex_n > 0:
                    c_summary.value = f"Payants: {paid_n} (+{ex_n} Exon.)" if lang != "ar" else f"مؤدون: {paid_n} (+{ex_n} معفى)"
                else:
                    c_summary.value = f"Payants : {paid_n}/{len(students)}" if lang != "ar" else f"المؤدون : {paid_n}/{len(students)}"
            c_summary.font = Font(name="Calibri", size=8, bold=True, color=NAVY_DARK)
            c_summary.alignment = Alignment(horizontal="center", vertical="center")
            for c_off in range(4):
                cell_m_tot = ws.cell(row=curr_row, column=base_col + c_off)
                cell_m_tot.fill = TOTAL_ROW_BG
                cell_m_tot.border = TOTAL_BORDER

            c_tot_oui = ws.cell(row=curr_row, column=base_col + 4, value=paid_n)
            c_tot_oui.font = Font(name="Calibri", size=10, bold=True, color="166534")
            c_tot_oui.fill = FILL_PAID
            c_tot_oui.alignment = Alignment(horizontal="center", vertical="center")
            c_tot_oui.border = TOTAL_BORDER

            c_tot_non = ws.cell(
                row=curr_row,
                column=base_col + 5,
                value=unpaid_n if (unpaid_n > 0 or (y_num, m_num) <= (today.year, today.month)) else 0,
            )
            c_tot_non.font = Font(name="Calibri", size=10, bold=True, color="991B1B")
            c_tot_non.fill = FILL_UNPAID
            c_tot_non.alignment = Alignment(horizontal="center", vertical="center")
            c_tot_non.border = TOTAL_MONTH_END_BORDER

        curr_row += 1

        # Ligne vide de séparation entre deux groupes
        ws.row_dimensions[curr_row].height = 14
        curr_row += 1

    # 5. Ligne de TOTAL GÉNÉRAL de la section par mois
    if blocks:
        ws.row_dimensions[curr_row].height = 26
        ws.merge_cells(start_row=curr_row, start_column=1, end_row=curr_row, end_column=2)
        c_grand = ws.cell(
            row=curr_row,
            column=1,
            value=(
                "TOTAL GÉNÉRAL PAYANTS (TOUS GROUPES)"
                if lang != "ar" else
                "المجموع العام للمؤدين (جميع الأفواج)"
            ),
        )
        c_grand.font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
        c_grand.fill = GRAND_TOTAL_BG
        c_grand.alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(row=curr_row, column=1).border = TOTAL_BORDER
        ws.cell(row=curr_row, column=2).fill = GRAND_TOTAL_BG
        ws.cell(row=curr_row, column=2).border = TOTAL_BORDER

        for m_idx, (m_num, y_num) in enumerate(months_list):
            base_col = 3 + m_idx * 6
            g_paid = sheet_paid_totals[m_idx]
            g_ex = sheet_exempt_totals[m_idx]
            g_unpaid = sheet_unpaid_totals[m_idx]

            ws.merge_cells(start_row=curr_row, start_column=base_col, end_row=curr_row, end_column=base_col + 3)
            c_g_sum = ws.cell(
                row=curr_row,
                column=base_col,
                value=(
                    f"Total Payants : {g_paid}" + (f" (+{g_ex} Exon.)" if g_ex else "")
                    if lang != "ar" else
                    f"مجموع المؤدين : {g_paid}" + (f" (+{g_ex} معفى)" if g_ex else "")
                ),
            )
            c_g_sum.font = Font(name="Calibri", size=9, bold=True, color="FFFFFF")
            c_g_sum.alignment = Alignment(horizontal="center", vertical="center")
            for c_off in range(4):
                cell_gm = ws.cell(row=curr_row, column=base_col + c_off)
                cell_gm.fill = GRAND_TOTAL_BG
                cell_gm.border = TOTAL_BORDER

            c_g_oui = ws.cell(row=curr_row, column=base_col + 4, value=g_paid)
            c_g_oui.font = Font(name="Calibri", size=11, bold=True, color="166534")
            c_g_oui.fill = FILL_PAID
            c_g_oui.alignment = Alignment(horizontal="center", vertical="center")
            c_g_oui.border = TOTAL_BORDER

            c_g_non = ws.cell(row=curr_row, column=base_col + 5, value=g_unpaid)
            c_g_non.font = Font(name="Calibri", size=11, bold=True, color="991B1B")
            c_g_non.fill = FILL_UNPAID
            c_g_non.alignment = Alignment(horizontal="center", vertical="center")
            c_g_non.border = TOTAL_MONTH_END_BORDER

        curr_row += 2

    return curr_row


def _setup_sheet_header_and_cols(ws, max_months_count, title_text, lang="fr"):
    """Configure les colonnes, la bannière de titre et le gel des volets d'une feuille."""
    ws.views.sheetView[0].showGridLines = True
    if lang == "ar":
        ws.sheet_view.rightToLeft = True

    total_cols = 2 + max_months_count * 6
    last_col_letter = get_column_letter(total_cols)

    ws.column_dimensions['A'].width = 4.5
    ws.column_dimensions['B'].width = 24
    for m_idx in range(max_months_count):
        base_col = 3 + m_idx * 6
        for s_off in range(4):
            ws.column_dimensions[get_column_letter(base_col + s_off)].width = 3.8
        ws.column_dimensions[get_column_letter(base_col + 4)].width = 7.5
        ws.column_dimensions[get_column_letter(base_col + 5)].width = 4.5

    ws.merge_cells(f"A1:{last_col_letter}1")
    c_title = ws["A1"]
    c_title.value = title_text
    c_title.font = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
    c_title.fill = FILL_NAVY
    c_title.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 30

    ws.merge_cells(f"A2:{last_col_letter}2")
    c_sub = ws["A2"]
    c_sub.value = (
        f"Légende Présence : P = Présent | A = Absent | R = Retard | J = Justifié  •  "
        f"Paiement : OUI / NON / PARTIEL / EXONÉRÉ  •  Généré le {datetime.now().strftime('%d/%m/%Y à %H:%M')}"
    )
    c_sub.font = Font(name="Calibri", size=10, italic=True, color="0A192F")
    c_sub.fill = FILL_SUBHEADER
    c_sub.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[2].height = 20

    ws.freeze_panes = "C3"


def _autofit_name_column(ws):
    """Ajuste exactement la largeur de la colonne B (Nom & Prénom) au contenu non fusionné."""
    merged_rows_b = set()
    for m_range in ws.merged_cells.ranges:
        if m_range.min_col <= 2 <= m_range.max_col:
            for r_m in range(m_range.min_row, m_range.max_row + 1):
                merged_rows_b.add(r_m)
    max_len = 14
    for r in range(3, ws.max_row + 1):
        if r in merged_rows_b:
            continue
        val = ws.cell(row=r, column=2).value
        if val:
            max_len = max(max_len, len(str(val).strip()))
    ws.column_dimensions['B'].width = min(max_len + 2, 34)


def _build_sheet_for_groups(ws, blocks, months_list, today, preloaded_data, lang="fr", academic_start_year=2026, custom_title=None):
    """
    Construit une feuille Excel complète pour une liste de mois donnée (`months_list`).
    """
    title_text = custom_title or (
        f"GENIUS CHESS ACADEMY — SUIVI ANNUEL PRÉSENCES & PAIEMENTS ({academic_start_year}-{academic_start_year + 1})"
        if lang != "ar" else
        f"جمعية الشطرنج القاسمي — التتبع السنوي للحضور والأداءات ({academic_start_year}-{academic_start_year + 1})"
    )
    _setup_sheet_header_and_cols(ws, len(months_list), title_text, lang=lang)
    _render_blocks_section(ws, 4, blocks, months_list, today, preloaded_data, lang=lang)
    _autofit_name_column(ws)


def _build_all_trimesters_and_annual_sheet(ws, blocks, trimesters, all_months_list, today, preloaded_data, lang="fr", title_text=""):
    """
    Construit une feuille complète (pour une Activité ou un Groupe) présentant :
    1. Le détail du Trimestre 1 (Septembre - Décembre) + Totaux Payants T1
    2. Le détail du Trimestre 2 (Janvier - Mars) + Totaux Payants T2
    3. Le détail du Trimestre 3 (Avril - Juin) + Totaux Payants T3
    4. Le Bilan Annuel Consolidé (T1 + T2 + T3 côte à côte) + Totaux Annuels
    """
    _setup_sheet_header_and_cols(ws, len(all_months_list), title_text, lang=lang)
    curr_row = 4

    # 1. Tableaux détaillés pour chacun des 3 Trimestres
    for trim in trimesters:
        curr_row = _render_blocks_section(
            ws,
            curr_row,
            blocks,
            trim['months'],
            today,
            preloaded_data,
            lang=lang,
            section_banner={
                'title': f"📅 {trim['banner_title']}",
                'fill': trim['fill'],
            },
        )
        curr_row += 1

    # 2. Tableau Récapitulatif Annuel Complet (Tous les Trimestres T1 + T2 + T3)
    annual_banner_title = (
        "📊 RÉCAPITULATIF ANNUEL COMPLET — TOUS LES TRIMESTRES (T1 + T2 + T3)"
        if lang != "ar" else
        "📊 الملخص السنوي الشامل — جميع الدورات (T1 + T2 + T3)"
    )
    _render_blocks_section(
        ws,
        curr_row,
        blocks,
        all_months_list,
        today,
        preloaded_data,
        lang=lang,
        section_banner={
            'title': annual_banner_title,
            'fill': FILL_NAVY,
        },
    )
    _autofit_name_column(ws)


def generate_annual_tracking_excel(groups_queryset=None, academic_start_year=None, lang="fr", include_unassigned=True):
    """
    Génère un classeur Excel (.xlsx) complet contenant :
    - Onglet 'Suivi Global' : Tous les élèves classés par Activités et Groupes sur toute l'année (T1, T2, T3)
    - Onglets par Trimestre : 'Trimestre 1 (Sep-Déc)', 'Trimestre 2 (Jan-Mar)', 'Trimestre 3 (Avr-Juin)'
    - Onglets pour CHAQUE Activité (avec détail T1, T2, T3 + Bilan Annuel)
    - Onglets pour CHAQUE Groupe (avec détail T1, T2, T3 + Bilan Annuel)
    """
    today = date.today()
    if academic_start_year is None:
        academic_start_year = today.year if today.month >= 9 else today.year - 1

    months_list = _get_academic_months(academic_start_year)
    trimesters = _get_academic_trimesters(academic_start_year, lang=lang)
    start_date = date(academic_start_year, 9, 1)
    end_date = date(academic_start_year + 1, 6, 30)

    if groups_queryset is None:
        groups_qs = Group.objects.select_related('subject', 'level').prefetch_related(
            'schedules', 'students'
        ).order_by('subject__name_fr', 'name_fr')
    else:
        groups_qs = groups_queryset.select_related('subject', 'level').prefetch_related(
            'schedules', 'students'
        ).order_by('subject__name_fr', 'name_fr')

    groups_list = list(groups_qs)

    # Précharger toutes les présences de l'année académique en une seule requête
    att_qs = Attendance.objects.filter(
        date__gte=start_date,
        date__lte=end_date,
    ).select_related('session').order_by('date', 'id')

    group_month_dates_set = {}
    att_map = {}
    for att in att_qs:
        g_id = att.session.group_id
        d = att.date
        key_gm = (g_id, d.year, d.month)
        if key_gm not in group_month_dates_set:
            group_month_dates_set[key_gm] = set()
        group_month_dates_set[key_gm].add(d)

        code = _attendance_code(att.status)
        if code:
            att_map[(att.student_id, g_id, d)] = code

    group_month_dates = {k: sorted(v) for k, v in group_month_dates_set.items()}

    # Précharger les exonérations, factures et paiements pour l'année académique
    years_in_scope = {academic_start_year, academic_start_year + 1}

    exemptions_set = set(
        PaymentExemption.objects.filter(period_year__in=years_in_scope)
        .values_list('student_id', 'period_year', 'period_month')
    )

    inv_by_stu_grp = {}
    inv_by_stu = {}
    for inv in Invoice.objects.filter(period_year__in=years_in_scope).order_by('id'):
        inv_by_stu_grp[(inv.student_id, inv.group_id, inv.period_year, inv.period_month)] = inv
        existing = inv_by_stu.get((inv.student_id, inv.period_year, inv.period_month))
        if existing is None or inv.status in ('paid', 'exempt'):
            inv_by_stu[(inv.student_id, inv.period_year, inv.period_month)] = inv

    payments_set = set()
    for pay in Payment.objects.filter(period_year__in=years_in_scope, amount__gt=0).select_related('invoice'):
        pm = pay.period_month or (pay.invoice.period_month if pay.invoice else None)
        py = pay.period_year or (pay.invoice.period_year if pay.invoice else None)
        if pm and py:
            payments_set.add((pay.student_id, py, pm))

    preloaded_data = {
        'group_month_dates': group_month_dates,
        'att_map': att_map,
        'exemptions_set': exemptions_set,
        'inv_by_stu_grp': inv_by_stu_grp,
        'inv_by_stu': inv_by_stu,
        'payments_set': payments_set,
    }

    # Construire les blocs par groupe
    blocks = []
    assigned_student_ids = set()

    for grp in groups_list:
        trainers = []
        seen_t = set()
        for sch in grp.schedules.all():
            t_name = sch.get_trainer_name("ar" if lang == "ar" else "fr")
            if t_name and t_name not in seen_t:
                seen_t.add(t_name)
                trainers.append(t_name)
        trainers_str = ", ".join(trainers) if trainers else ("Non assigné" if lang != "ar" else "غير محدد")

        students_in_grp = [s for s in grp.students.all() if s.active]
        students_in_grp.sort(key=lambda s: (s.last_name_fr.casefold(), s.first_name_fr.casefold()))
        for s in students_in_grp:
            assigned_student_ids.add(s.id)

        subject_name = grp.subject.get_name("ar" if lang == "ar" else "fr") if grp.subject else "-"
        group_name = grp.get_name("ar" if lang == "ar" else "fr")

        blocks.append({
            'group': grp,
            'subject_id': grp.subject_id,
            'subject_name': subject_name,
            'group_name': group_name,
            'trainers': trainers_str,
            'students': students_in_grp,
        })

    # Ajouter les élèves actifs sans groupe si demandé
    if include_unassigned:
        unassigned = list(
            Student.objects.filter(active=True)
            .exclude(id__in=assigned_student_ids)
            .order_by('last_name_fr', 'first_name_fr')
        )
        if unassigned:
            blocks.append({
                'group': None,
                'subject_id': None,
                'subject_name': "Non affecté" if lang != "ar" else "بدون مجموعة",
                'group_name': "Élèves sans groupe" if lang != "ar" else "تلاميذ بدون فوج",
                'trainers': "-",
                'students': unassigned,
            })

    wb = Workbook()
    existing_titles = set()

    # 1. Onglet Principal : Suivi Global (Annuel Complet T1 + T2 + T3)
    ws_global = wb.active
    ws_global.title = _safe_sheet_title(
        "Suivi Global" if lang != "ar" else "التتبع الشامل",
        existing_titles
    )
    _build_sheet_for_groups(
        ws_global, blocks, months_list, today, preloaded_data,
        lang=lang, academic_start_year=academic_start_year
    )

    # 2. Onglets Globaux par Trimestre (Trimestre 1, Trimestre 2, Trimestre 3)
    for trim in trimesters:
        ws_trim = wb.create_sheet(title=_safe_sheet_title(trim['short_title'], existing_titles))
        trim_title = (
            f"GENIUS CHESS ACADEMY — {trim['banner_title']}"
            if lang != "ar" else
            f"جمعية الشطرنج القاسمي — {trim['banner_title']}"
        )
        _build_sheet_for_groups(
            ws_trim, blocks, trim['months'], today, preloaded_data,
            lang=lang, academic_start_year=academic_start_year, custom_title=trim_title
        )

    # 3. Onglets pour CHAQUE Activité (avec T1, T2, T3 + Récapitulatif Annuel)
    blocks_by_subject = {}
    for b in blocks:
        s_key = b['subject_name']
        if s_key not in blocks_by_subject:
            blocks_by_subject[s_key] = []
        blocks_by_subject[s_key].append(b)

    for subj_name, subj_blocks in blocks_by_subject.items():
        ws_subj = wb.create_sheet(title=_safe_sheet_title(subj_name, existing_titles))
        subj_title = (
            f"ACTIVITÉ : {subj_name.upper()} — SUIVI PAR TRIMESTRE (T1, T2, T3) & ANNUEL ({academic_start_year}-{academic_start_year + 1})"
            if lang != "ar" else
            f"النشاط : {subj_name} — التتبع حسب الدورات (T1, T2, T3) والسنوي ({academic_start_year}-{academic_start_year + 1})"
        )
        _build_all_trimesters_and_annual_sheet(
            ws_subj, subj_blocks, trimesters, months_list, today, preloaded_data,
            lang=lang, title_text=subj_title
        )

    # 4. Onglets pour CHAQUE Groupe (avec T1, T2, T3 + Récapitulatif Annuel)
    for b in blocks:
        if b['group'] is None:
            continue
        grp_sheet_raw = f"Grp - {b['group_name']}" if lang != "ar" else f"فوج - {b['group_name']}"
        ws_grp = wb.create_sheet(title=_safe_sheet_title(grp_sheet_raw, existing_titles))
        grp_title = (
            f"GROUPE : {b['group_name']} ({b['subject_name']}) — PROF : {b['trainers']} — TRIMESTRES T1, T2, T3 & ANNUEL"
            if lang != "ar" else
            f"الفوج : {b['group_name']} ({b['subject_name']}) — المدرب : {b['trainers']} — الدورات T1, T2, T3 والسنوي"
        )
        _build_all_trimesters_and_annual_sheet(
            ws_grp, [b], trimesters, months_list, today, preloaded_data,
            lang=lang, title_text=grp_title
        )

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return output.getvalue()
