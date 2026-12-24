import os
from datetime import date, datetime
from decimal import Decimal
from portal.forms import StudentForm, ParentForm, SubjectForm, GroupForm, SessionScheduleForm, PaymentForm, GroupMessageForm
from django.conf import settings
from django.shortcuts import render, redirect, get_object_or_404
from django.http import HttpResponse, JsonResponse
from django.contrib import messages
from django.db.models import Sum, Count, Q
from django.views.decorators.http import require_POST

from core.i18n import (
    SUPPORTED_LANGUAGES, DEFAULT_LANGUAGE, normalize_text_for_search,
    get_translation, format_currency, FRENCH_MONTHS, ARABIC_MONTHS
)
from academy.models import (
    Student, Parent, Group, Subject, Room, SessionSchedule,
    Attendance, Notification, User, ParentVisitLog, GroupMessage
)
from finance.models import Payment, Invoice
from finance.receipt_pdf import generate_receipt_pdf
from finance.reminders import generate_monthly_reminders
from portal.excel_export import export_students_to_excel, export_paid_payments_to_excel, export_unpaid_invoices_to_excel
from portal.planning_pdf import generate_master_planning_pdf
from django.contrib.auth import authenticate, login as auth_login, logout as auth_logout
from portal.decorators import admin_required, trainer_or_admin_required


def _get_safe_redirect_url(request, candidate_url, fallback='/'):
    """Valide qu'une URL de redirection reste sur le même hôte (anti Open Redirect)."""
    from django.utils.http import url_has_allowed_host_and_scheme
    url = (candidate_url or '').strip()
    if url and url_has_allowed_host_and_scheme(
        url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return url
    return fallback


def set_language(request, lang):
    """
    Immediately switches application language and persists across:
    1. Authenticated User model
    2. Request Session
    3. Long-lived Cookie
    """
    if lang in SUPPORTED_LANGUAGES:
        request.session['gca_language'] = lang
        if request.user.is_authenticated:
            request.user.preferred_language = lang
            request.user.save(update_fields=['preferred_language'])

    next_url = _get_safe_redirect_url(request, request.META.get('HTTP_REFERER'), '/')
    response = redirect(next_url)
    if lang in SUPPORTED_LANGUAGES:
        response.set_cookie('gca_language', lang, max_age=365*24*60*60, samesite='Lax')
    return response


def set_device_mode(request, mode):
    """
    Sets the active device display mode: 'pc', 'mobile', or 'auto'.
    Saves in session and cookie, then redirects back to the previous page.
    """
    if mode not in ('pc', 'mobile', 'auto'):
        mode = 'auto'
    
    request.session['gca_device_mode'] = mode
    next_url = _get_safe_redirect_url(request, request.META.get('HTTP_REFERER'), '/')
    response = redirect(next_url)
    response.set_cookie('gca_device_mode', mode, max_age=365*24*60*60, samesite='Lax')
    return response


def sync_invoices_with_actual_attendances():
    """
    Garantit une synchronisation 100% automatique et continue entre les présences, conventions et impayés :
    1. Si un élève a au moins une présence 'present' ce mois-ci et n'a pas encore de facture, elle est créée automatiquement
       en appliquant ses réductions de convention ou son statut d'exonération mensuelle.
    2. Si un élève sans aucun paiement n'a plus aucune présence 'present', sa facture impayée est automatiquement retirée
       (sauf si elle a été expressément marquée comme exonérée).
    3. Les paiements orphelins sont automatiquement rattachés.
    """
    import datetime
    from decimal import Decimal
    today = datetime.date.today()
    month = today.month
    year = today.year
    due_date = datetime.date(year, month, 15)

    # 1. Rattachement des paiements orphelins et réalignement sur le mois de la facture
    for p in Payment.objects.filter(invoice__isnull=True).select_related('student'):
        target_inv = Invoice.objects.filter(
            student=p.student,
            period_month=p.period_month or (p.payment_date.month if p.payment_date else month),
            period_year=p.period_year or (p.payment_date.year if p.payment_date else year)
        ).first()
        if target_inv:
            p.invoice = target_inv
            p.period_month = target_inv.period_month
            p.period_year = target_inv.period_year
            p.save()
        else:
            p.save()

    # Réalignement strict de period_month/year sur la facture pour tous les paiements liés
    for p in Payment.objects.filter(invoice__isnull=False).select_related('invoice'):
        if p.period_month != p.invoice.period_month or p.period_year != p.invoice.period_year:
            p.period_month = p.invoice.period_month
            p.period_year = p.invoice.period_year
            p.save(update_fields=['period_month', 'period_year'])
            p.invoice.update_totals()

def is_period_overdue(year, month, today=None):
    """
    Règle GCA : Les impayés d'un mois ne sont calculés qu'à partir du 10 de ce mois.
    - Mois antérieurs (ex: Septembre en Octobre) : échus (le 10 est déjà passé).
    - Mois en cours : échu UNIQUEMENT si today.day >= 10.
    - Mois futurs : jamais échus.
    """
    import datetime
    if today is None:
        today = datetime.date.today()
    if year < today.year:
        return True
    if year > today.year:
        return False
    if month < today.month:
        return True
    if month == today.month:
        return today.day >= 10
    return False


def sync_invoices_with_actual_attendances():
    """
    Rapprochement financier des règlements :
    1. Réalignement strict des paiements orphelins et de leurs factures.
    2. Mise à jour automatique des totaux et statuts des factures.
    Aucune facture n'est supprimée automatiquement (la comptabilité reste souveraine).
    """
    import datetime
    from decimal import Decimal
    from django.db.models import Q
    today = datetime.date.today()
    month = today.month
    year = today.year

    # 1. Rattachement des paiements orphelins et réalignement sur le mois de la facture
    for p in Payment.objects.filter(invoice__isnull=True).select_related('student'):
        target_inv = Invoice.objects.filter(
            student=p.student,
            period_month=p.period_month or (p.payment_date.month if p.payment_date else month),
            period_year=p.period_year or (p.payment_date.year if p.payment_date else year)
        ).first()
        if target_inv:
            p.invoice = target_inv
            p.period_month = target_inv.period_month
            p.period_year = target_inv.period_year
            p.save()
        else:
            p.save()

    # 2. Pour chaque mois ayant des présences effectives, créer ou synchroniser la facture de l'élève
    for py, pm in Attendance.objects.filter(status='present').values_list('date__year', 'date__month').distinct():
        if not (py and pm):
            continue
        p_due_date = datetime.date(py, pm, 15)
        attended_students = Student.objects.filter(
            active=True,
            attendances__status='present',
            attendances__date__year=py,
            attendances__date__month=pm
        ).distinct()

        for st in attended_students:
            is_exempt, ex_reason = st.is_exempt_for_period(pm, py)
            base_fee, discount, final_fee = st.calculate_monthly_fee()
            inv = Invoice.objects.filter(student=st, period_month=pm, period_year=py).first()

            if not inv:
                groups = st.groups.all()
                if groups.exists():
                    first_grp = groups.first()
                    if is_exempt:
                        Invoice.objects.create(
                            student=st,
                            group=first_grp,
                            period_month=pm,
                            period_year=py,
                            original_amount=base_fee,
                            discount_amount=base_fee,
                            amount_due=Decimal('0.00'),
                            amount_paid=Decimal('0.00'),
                            status='exempt',
                            is_exempt=True,
                            exemption_reason=ex_reason or "Exonération accordée",
                            due_date=p_due_date
                        )
                    else:
                        new_inv = Invoice.objects.create(
                            student=st,
                            group=first_grp,
                            period_month=pm,
                            period_year=py,
                            original_amount=base_fee,
                            discount_amount=discount,
                            amount_due=final_fee,
                            amount_paid=Decimal('0.00'),
                            status='unpaid',
                            is_exempt=False,
                            exemption_reason='',
                            due_date=p_due_date
                        )
                        new_inv.update_totals()
            else:
                if is_exempt and not inv.is_exempt and inv.amount_paid == Decimal('0.00'):
                    inv.is_exempt = True
                    inv.status = 'exempt'
                    inv.original_amount = base_fee
                    inv.discount_amount = base_fee
                    inv.amount_due = Decimal('0.00')
                    inv.exemption_reason = ex_reason or "Exonération accordée"
                    inv.save()
                elif not is_exempt and inv.is_exempt and inv.amount_paid == Decimal('0.00'):
                    inv.is_exempt = False
                    inv.original_amount = base_fee
                    inv.discount_amount = discount
                    inv.amount_due = final_fee
                    inv.exemption_reason = ''
                    inv.update_totals()
                elif not inv.is_exempt and inv.status in ['unpaid', 'partial']:
                    if inv.amount_paid == Decimal('0.00') and (inv.amount_due != final_fee or inv.discount_amount != discount or inv.original_amount != base_fee):
                        inv.original_amount = base_fee
                        inv.discount_amount = discount
                        inv.amount_due = final_fee
                        inv.save()
                    inv.update_totals()

    # 3. Synchronisation globale des conventions & remises pour TOUS les élèves actifs
    for st_conv in Student.objects.filter(active=True, has_convention=True).prefetch_related('groups'):
        base_fee, discount, final_fee = st_conv.calculate_monthly_fee()
        for inv_c in Invoice.objects.filter(student=st_conv, status__in=['unpaid', 'partial'], is_exempt=False):
            if inv_c.amount_paid == Decimal('0.00'):
                if inv_c.discount_amount != discount or inv_c.amount_due != final_fee or inv_c.original_amount != base_fee:
                    inv_c.original_amount = base_fee
                    inv_c.discount_amount = discount
                    inv_c.amount_due = final_fee
                    inv_c.save()
                    inv_c.update_totals()
            elif inv_c.amount_paid > Decimal('0.00') and inv_c.amount_paid < final_fee:
                if inv_c.discount_amount != discount or inv_c.original_amount != base_fee:
                    inv_c.original_amount = base_fee
                    inv_c.discount_amount = discount
                    inv_c.amount_due = final_fee
                    inv_c.save()
                    inv_c.update_totals()


def get_billable_unpaid_invoices_qs():
    """
    Retourne fidèlement toutes les factures impayées ou partielles échues :
    - Règle stricte GCA : les impayés d'un mois ne sont calculés qu'à partir du 10 de ce mois.
      Avant le 10 du mois en cours, les cotisations du mois ne sont pas comptabilisées en impayés.
    - Seuls les élèves actifs ayant des factures non soldées sont listés.
    - Exclut rigoureusement les factures exonérées et les élèves inactifs.
    - Ne dépend d'aucun pointage de présence aléatoire : la facture fait foi.
    """
    import datetime
    from django.db.models import Q
    sync_invoices_with_actual_attendances()
    today = datetime.date.today()

    qs = Invoice.objects.filter(
        status__in=['unpaid', 'partial'],
        is_exempt=False,
        student__active=True
    )

    # Règle du 10 du mois :
    if today.day < 10:
        # Exclure le mois en cours et les mois futurs (avant le 10, le mois en cours n'est pas en retard)
        qs = qs.filter(
            Q(period_year__lt=today.year) |
            Q(period_year=today.year, period_month__lt=today.month)
        )
    else:
        # Exclure uniquement les mois futurs
        qs = qs.filter(
            Q(period_year__lt=today.year) |
            Q(period_year=today.year, period_month__lte=today.month)
        )

    return qs.distinct()

@admin_required
def dashboard_view(request):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    sync_invoices_with_actual_attendances()
    today = date.today()

    # Gestion du mois et année d'observation :
    # Si on est avant le 10 du mois courant, basculer par défaut sur le mois précédent (ex: Septembre)
    if 'month' in request.GET:
        try:
            selected_month = int(request.GET.get('month'))
        except (ValueError, TypeError):
            selected_month = today.month
    else:
        selected_month = today.month
        current_has_payments = Payment.objects.filter(
            Q(invoice__period_month=today.month, invoice__period_year=today.year) |
            Q(invoice__isnull=True, period_month=today.month, period_year=today.year)
        ).exists()
        if today.day < 10 or not current_has_payments:
            last_pay = Payment.objects.select_related('invoice').order_by('-period_year', '-period_month', '-id').first()
            if last_pay:
                p_m = (last_pay.invoice.period_month if last_pay.invoice else None) or last_pay.period_month
                p_y = (last_pay.invoice.period_year if last_pay.invoice else None) or last_pay.period_year
                if p_m and p_y:
                    selected_month = p_m
                    selected_year = p_y

    if 'year' in request.GET:
        try:
            selected_year = int(request.GET.get('year'))
        except (ValueError, TypeError):
            selected_year = today.year
    elif 'selected_year' not in locals():
        selected_year = today.year

    total_students = Student.objects.filter(active=True).count()
    active_groups = Group.objects.count()

    # 1. Recette DU MOIS SÉLECTIONNÉ SEULE (Strictement basée sur le mois concerné par les cotisations, NON sur la date de versement)
    month_payments = Payment.objects.filter(
        Q(invoice__period_month=selected_month, invoice__period_year=selected_year) |
        Q(invoice__isnull=True, period_month=selected_month, period_year=selected_year)
    ).select_related('student', 'invoice__group').prefetch_related('student__groups')
    month_revenue = month_payments.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')

    # Répartition officielle : 35 DH par activité pour le centre, le reste pour le coach
    month_centre_share = sum((p.centre_share for p in month_payments), Decimal('0.00'))
    month_coach_share = sum((p.coach_share for p in month_payments), Decimal('0.00'))

    # Impayés du mois sélectionné seul (comptabilisés uniquement si le 10 du mois est atteint/passé)
    all_billable_invoices = get_billable_unpaid_invoices_qs()
    month_invoices = all_billable_invoices.filter(period_month=selected_month, period_year=selected_year)
    if is_period_overdue(selected_year, selected_month, today):
        month_unpaid = sum((inv.get_balance() for inv in month_invoices), Decimal('0.00'))
    else:
        month_unpaid = Decimal('0.00')

    # Totaux globaux (toutes périodes confondues) pour information
    all_payments = Payment.objects.select_related('student', 'invoice__group').prefetch_related('student__groups')
    total_all_revenue = Payment.objects.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
    total_all_centre = sum((p.centre_share for p in all_payments), Decimal('0.00'))
    total_all_coach = sum((p.coach_share for p in all_payments), Decimal('0.00'))
    total_all_unpaid = sum((inv.get_balance() for inv in all_billable_invoices), Decimal('0.00'))

    # Libellé du mois sélectionné
    month_name_fr = FRENCH_MONTHS.get(selected_month, str(selected_month)).capitalize()
    month_name_ar = ARABIC_MONTHS.get(selected_month, str(selected_month))
    if lang == 'ar':
        period_label = f"{month_name_ar} {selected_year}"
    elif lang == 'bilingual':
        period_label = f"{month_name_fr} {selected_year} / {month_name_ar} {selected_year}"
    else:
        period_label = f"{month_name_fr} {selected_year}"

    # Contrôle de cohérence comptable & détection automatique des doublons
    accounting_alerts = []
    seen_students_in_month = {}
    for p in month_payments:
        st_id = p.student_id
        if st_id in seen_students_in_month:
            prev_p = seen_students_in_month[st_id]
            accounting_alerts.append({
                'type': 'duplicate',
                'student_name': p.student.get_full_name(lang),
                'registration_number': p.student.registration_number,
                'receipt_1': prev_p.receipt_number,
                'amount_1': prev_p.amount,
                'receipt_2': p.receipt_number,
                'amount_2': p.amount,
                'payment_id_to_delete': p.id,
            })
        else:
            seen_students_in_month[st_id] = p

    # 2. Recette de CHAQUE MOIS affichée seule (détail mensuel distinct)
    base_year = selected_year if selected_month >= 9 else (selected_year - 1)
    school_months_tuples = [
        (9, base_year),
        (10, base_year),
        (11, base_year),
        (12, base_year),
        (1, base_year + 1),
        (2, base_year + 1),
        (3, base_year + 1),
        (4, base_year + 1),
        (5, base_year + 1),
        (6, base_year + 1),
        (7, base_year + 1),
    ]

    recorded_tuples = Payment.objects.values_list('period_month', 'period_year').distinct()
    for pm, py in recorded_tuples:
        if pm and py and (pm, py) not in school_months_tuples:
            school_months_tuples.append((pm, py))

    monthly_breakdown = []
    for m_num, y_num in school_months_tuples:
        m_pays = Payment.objects.filter(
            Q(invoice__period_month=m_num, invoice__period_year=y_num) |
            Q(invoice__isnull=True, period_month=m_num, period_year=y_num)
        ).select_related('student', 'invoice__group').prefetch_related('student__groups')
        m_rev = m_pays.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
        m_cnt = m_pays.count()
        m_centre = sum((p.centre_share for p in m_pays), Decimal('0.00'))
        m_coach = sum((p.coach_share for p in m_pays), Decimal('0.00'))

        m_invs = all_billable_invoices.filter(period_month=m_num, period_year=y_num)
        if is_period_overdue(y_num, m_num, today):
            m_unp = sum((inv.get_balance() for inv in m_invs), Decimal('0.00'))
        else:
            m_unp = Decimal('0.00')

        m_expected = m_rev + m_unp
        m_rate = round(float((m_rev / m_expected) * 100), 1) if m_expected > Decimal('0.00') else (100.0 if m_rev > Decimal('0.00') else 0.0)

        is_selected = (m_num == selected_month and y_num == selected_year)
        has_activity = (m_rev > Decimal('0.00') or m_unp > Decimal('0.00') or (m_num == today.month and y_num == today.year) or is_selected)

        if has_activity:
            m_l_fr = f"{FRENCH_MONTHS.get(m_num, str(m_num)).capitalize()} {y_num}"
            m_l_ar = f"{ARABIC_MONTHS.get(m_num, str(m_num))} {y_num}"
            monthly_breakdown.append({
                'month': m_num,
                'year': y_num,
                'label_fr': m_l_fr,
                'label_ar': m_l_ar,
                'label': m_l_ar if lang == 'ar' else m_l_fr,
                'revenue': m_rev,
                'centre_share': m_centre,
                'coach_share': m_coach,
                'unpaid': m_unp,
                'total_expected': m_expected,
                'rate': m_rate,
                'payment_count': m_cnt,
                'is_selected': is_selected,
            })

    def month_sort_key(item):
        m = item['month']
        y = item['year']
        return (y, m if m >= 9 else m + 12)

    monthly_breakdown.sort(key=month_sort_key)

    months_list = [
        {'num': i, 'name_fr': FRENCH_MONTHS.get(i, '').capitalize(), 'name_ar': ARABIC_MONTHS.get(i, '')}
        for i in range(1, 13)
    ]
    years_list = sorted(list(set([today.year - 1, today.year, today.year + 1, selected_year])))

    # Attendance Rate
    total_att = Attendance.objects.count()
    present_att = Attendance.objects.filter(status='present').count()
    att_rate = int((present_att / total_att * 100)) if total_att > 0 else 94

    # Today's sessions
    today_weekday = today.weekday()
    today_sessions = SessionSchedule.objects.filter(day_of_week=today_weekday).select_related('group', 'room')

    recent_payments = Payment.objects.select_related('student', 'invoice').order_by('-payment_date', '-id')[:6]
    dashboard_payments = list(month_payments)
    recent_parent_visits = ParentVisitLog.objects.select_related('parent', 'student').order_by('-timestamp')[:8]
    activities = Subject.objects.all()

    import json
    from academy.models import WhatsAppDispatchLog
    wa_logs_today = list(WhatsAppDispatchLog.objects.filter(target_date=today).values_list('status', flat=True))
    wa_today_total = len(wa_logs_today)
    wa_today_sent = sum(1 for st in wa_logs_today if st == 'sent')

    total_expected_selected = month_revenue + month_unpaid
    selected_month_rate = int((month_revenue / total_expected_selected) * 100) if total_expected_selected > 0 else 100

    # Données graphiques (ordre chronologique pour lecture gauche -> droite)
    mb_chrono = list(reversed(monthly_breakdown)) if monthly_breakdown else []
    act_labels, act_counts, act_colors = [], [], []
    for act in activities:
        st_cnt = Student.objects.filter(active=True, groups__subject=act).distinct().count()
        act_labels.append(act.name_ar if lang == 'ar' else act.name_fr)
        act_counts.append(st_cnt)
        act_colors.append(getattr(act, 'color', '#2563EB') or '#2563EB')

    chart_payload = {
        'months_labels': [m['label'] for m in mb_chrono],
        'revenue_data': [float(m['revenue']) for m in mb_chrono],
        'unpaid_data': [float(m['unpaid']) for m in mb_chrono],
        'act_labels': act_labels,
        'act_counts': act_counts,
        'act_colors': act_colors,
    }

    context = {
        'total_students': total_students,
        'active_groups': active_groups,
        'month_revenue': month_revenue,
        'month_centre_share': month_centre_share,
        'month_coach_share': month_coach_share,
        'month_unpaid': month_unpaid,
        'selected_month_rate': selected_month_rate,
        'total_revenue': total_all_revenue,
        'total_centre_share': total_all_centre,
        'total_coach_share': total_all_coach,
        'total_unpaid': total_all_unpaid,
        'selected_month': selected_month,
        'selected_year': selected_year,
        'period_label': period_label,
        'months_list': months_list,
        'years_list': years_list,
        'monthly_breakdown': monthly_breakdown,
        'attendance_rate': att_rate,
        'today_sessions': today_sessions,
        'today_sessions_count': today_sessions.count(),
        'wa_today_sent': wa_today_sent,
        'wa_today_total': wa_today_total,
        'chart_payload': chart_payload,
        'recent_payments': recent_payments,
        'dashboard_payments': dashboard_payments,
        'dashboard_payments_count': len(dashboard_payments),
        'recent_parent_visits': recent_parent_visits,
        'activities': activities,
        'accounting_alerts': accounting_alerts,
    }
    return render(request, 'portal/dashboard.html', context)


@admin_required
def students_list_view(request):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    query = request.GET.get('q', '').strip()
    activity_id = request.GET.get('activity')

    students = Student.objects.filter(active=True).select_related('parent').prefetch_related('groups__subject')

    if activity_id:
        students = students.filter(groups__subject_id=activity_id)

    if query:
        norm_query = normalize_text_for_search(query)
        # Search across both FR and AR first name and last name
        all_students = list(students)
        matched_ids = []
        for st in all_students:
            haystack = " ".join([
                st.registration_number,
                st.first_name_fr, st.last_name_fr,
                st.first_name_ar, st.last_name_ar,
                st.parent.full_name_fr if st.parent else "",
                st.parent.full_name_ar if st.parent else "",
                st.parent.phone if st.parent else ""
            ])
            if norm_query in normalize_text_for_search(haystack):
                matched_ids.append(st.id)
        students = Student.objects.filter(id__in=matched_ids).select_related('parent').prefetch_related('groups__subject')

    activities = Subject.objects.all()
    context = {
        'students': students,
        'activities': activities,
        'query': query,
        'selected_activity': int(activity_id) if activity_id and activity_id.isdigit() else None,
    }
    return render(request, 'portal/students.html', context)


@admin_required
def export_students_excel_view(request):
    """Export the complete list of all students (active & inactive) to Excel."""
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    students = Student.objects.all().select_related('parent').prefetch_related('groups__subject').distinct().order_by('last_name_fr', 'first_name_fr')
    excel_data = export_students_to_excel(students, lang=lang)

    filename = f"GCA_Tous_Eleves_{lang}.xlsx"
    response = HttpResponse(
        excel_data,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@admin_required
def export_annual_tracking_excel_view(request):
    """
    Exporte la matrice annuelle complète des élèves classés par Activités et Groupes,
    avec les mois, les séances S1..S4 (présences) et l'état de paiement (OUI/NON/EXONÉRÉ).
    """
    from portal.excel_annual_matrix import generate_annual_tracking_excel
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)

    req_year = request.GET.get('year')
    academic_start_year = int(req_year) if req_year and req_year.isdigit() else None

    groups_qs = Group.objects.select_related('subject', 'level').all()
    subject_id = request.GET.get('subject') or request.GET.get('activity')
    group_id = request.GET.get('group')
    include_unassigned = True

    if subject_id and subject_id.isdigit():
        groups_qs = groups_qs.filter(subject_id=int(subject_id))
        include_unassigned = False
    if group_id and group_id.isdigit():
        groups_qs = groups_qs.filter(id=int(group_id))
        include_unassigned = False

    excel_data = generate_annual_tracking_excel(
        groups_queryset=groups_qs,
        academic_start_year=academic_start_year,
        lang=lang,
        include_unassigned=include_unassigned,
    )

    today = date.today()
    yr = academic_start_year or (today.year if today.month >= 9 else today.year - 1)
    filename = f"GCA_Suivi_Presences_Paiements_{yr}_{yr + 1}_{lang}.xlsx"
    response = HttpResponse(
        excel_data,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@admin_required
def export_annual_oui_non_excel_view(request):
    """
    Exporte le tableau annuel unique (Septembre 2026 -> Juin 2027) avec :
    Nom & Prénom, Activité(s), sous-colonnes OUI/NON par mois,
    et totaux Prof / Centre en bas de chaque mois.
    """
    from portal.excel_annual_payments_summary import generate_annual_payments_oui_non_excel
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    req_year = request.GET.get('year')
    start_year = int(req_year) if req_year and req_year.isdigit() else 2026

    excel_data = generate_annual_payments_oui_non_excel(academic_start_year=start_year, lang=lang)
    filename = f"GCA_Tableau_Paiements_OUI_NON_{start_year}_{start_year + 1}_{lang}.xlsx"
    response = HttpResponse(
        excel_data,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@admin_required
def download_planning_pdf_view(request):
    """Export the official master timetable of the academy to a Landscape A4 PDF."""
    lang = request.GET.get('lang')
    if not lang:
        if request.user.is_authenticated and getattr(request.user, 'preferred_language', None):
            lang = request.user.preferred_language
        else:
            lang = request.session.get('gca_language') or getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    room_id = request.GET.get('room')
    room = None
    schedules = SessionSchedule.objects.select_related('group', 'group__subject', 'room').all()
    if room_id and room_id.isdigit():
        schedules = schedules.filter(room_id=int(room_id))
        room = Room.objects.filter(id=int(room_id)).first()

    pdf_data = generate_master_planning_pdf(schedules, lang=lang, room=room)
    filename = f"GCA_Planning_Officiel_{lang}.pdf"
    response = HttpResponse(pdf_data, content_type='application/pdf')
    response['Content-Disposition'] = f'inline; filename="{filename}"'
    response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
    response['Pragma'] = 'no-cache'
    response['Expires'] = '0'
    return response


@admin_required
def export_paid_payments_excel_view(request):
    """Export the consolidated payments & unpaid statement to an official Excel workbook."""
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    req_month = request.GET.get('month')
    req_year = request.GET.get('year')
    req_subject = request.GET.get('subject')
    req_group = request.GET.get('group')

    payments = Payment.objects.select_related(
        'student', 'student__parent', 'invoice', 'invoice__group', 'invoice__group__subject'
    ).prefetch_related('student__groups__subject').distinct().order_by('-payment_date', '-id')

    unpaid_invoices = get_billable_unpaid_invoices_qs().select_related(
        'student', 'student__parent', 'group', 'group__subject'
    ).prefetch_related('student__groups__subject').distinct().order_by('-period_year', '-period_month', 'student__last_name_fr')

    if req_month and req_month.isdigit():
        m_val = int(req_month)
        y_val = int(req_year) if req_year and req_year.isdigit() else date.today().year
        payments = payments.filter(
            Q(invoice__period_month=m_val, invoice__period_year=y_val) |
            Q(invoice__isnull=True, period_month=m_val, period_year=y_val)
        ).distinct()
        unpaid_invoices = unpaid_invoices.filter(period_month=m_val, period_year=y_val).distinct()
        filename = f"GCA_Etat_Paiements_{m_val:02d}_{y_val}_{lang}.xlsx"
    else:
        filename = f"GCA_Etat_Paiements_Consolide_{lang}.xlsx"

    if req_group and req_group.isdigit():
        g_id = int(req_group)
        payments = payments.filter(
            Q(invoice__group_id=g_id) | Q(student__groups__id=g_id)
        ).distinct()
        unpaid_invoices = unpaid_invoices.filter(
            Q(group_id=g_id) | Q(student__groups__id=g_id)
        ).distinct()
        filename = filename.replace('.xlsx', f'_Grp{g_id}.xlsx')
    elif req_subject and req_subject.isdigit():
        s_id = int(req_subject)
        payments = payments.filter(
            Q(invoice__group__subject_id=s_id) | Q(student__groups__subject_id=s_id)
        ).distinct()
        unpaid_invoices = unpaid_invoices.filter(
            Q(group__subject_id=s_id) | Q(student__groups__subject_id=s_id)
        ).distinct()
        filename = filename.replace('.xlsx', f'_Act{s_id}.xlsx')

    excel_data = export_paid_payments_to_excel(payments, unpaid_invoices_queryset=unpaid_invoices, lang=lang)
    response = HttpResponse(
        excel_data,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@admin_required
def export_unpaid_invoices_excel_view(request):
    """Export the list of unpaid/partially paid students (Impayés) to an official Excel workbook."""
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    req_month = request.GET.get('month')
    req_year = request.GET.get('year')
    req_subject = request.GET.get('subject')
    req_group = request.GET.get('group')

    unpaid_invoices = get_billable_unpaid_invoices_qs().select_related(
        'student', 'student__parent', 'group', 'group__subject'
    ).prefetch_related('student__groups__subject').distinct().order_by('-period_year', '-period_month', 'student__last_name_fr')

    if req_month and req_month.isdigit():
        m_val = int(req_month)
        y_val = int(req_year) if req_year and req_year.isdigit() else date.today().year
        unpaid_invoices = unpaid_invoices.filter(period_month=m_val, period_year=y_val).distinct()
        filename = f"GCA_Liste_Impayes_{m_val:02d}_{y_val}_{lang}.xlsx"
    else:
        filename = f"GCA_Liste_Impayes_{lang}.xlsx"

    if req_group and req_group.isdigit():
        g_id = int(req_group)
        unpaid_invoices = unpaid_invoices.filter(
            Q(group_id=g_id) | Q(student__groups__id=g_id)
        ).distinct()
        filename = filename.replace('.xlsx', f'_Grp{g_id}.xlsx')
    elif req_subject and req_subject.isdigit():
        s_id = int(req_subject)
        unpaid_invoices = unpaid_invoices.filter(
            Q(group__subject_id=s_id) | Q(student__groups__subject_id=s_id)
        ).distinct()
        filename = filename.replace('.xlsx', f'_Act{s_id}.xlsx')

    excel_data = export_unpaid_invoices_to_excel(unpaid_invoices, lang=lang)
    response = HttpResponse(
        excel_data,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@admin_required
def planning_view(request):
    import calendar
    from datetime import date, datetime, time, timedelta
    from core.i18n import FRENCH_DAYS, ARABIC_DAYS, FRENCH_MONTHS, ARABIC_MONTHS

    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    current_view = request.GET.get('view', 'monthly')
    if current_view not in ('daily', 'monthly', 'annual'):
        current_view = 'monthly'

    room_id = request.GET.get('room')
    schedules = SessionSchedule.objects.select_related('group', 'group__subject', 'room').order_by('day_of_week', 'start_time')
    if room_id and room_id.isdigit():
        schedules = schedules.filter(room_id=int(room_id))

    rooms = Room.objects.all()
    days_dict = ARABIC_DAYS if lang == 'ar' else FRENCH_DAYS
    months_dict = ARABIC_MONTHS if lang == 'ar' else FRENCH_MONTHS

    # Today dynamic
    today = date.today()
    all_groups = Group.objects.select_related('subject').all()

    context = {
        'current_view': current_view,
        'rooms': rooms,
        'selected_room': int(room_id) if room_id and room_id.isdigit() else None,
        'today': today,
        'all_groups': all_groups,
    }

    if current_view == 'daily':
        # --- DAILY VIEW ---
        date_param = request.GET.get('date')
        if date_param:
            try:
                sel_date = datetime.strptime(date_param, '%Y-%m-%d').date()
            except ValueError:
                sel_date = today
        else:
            sel_date = today

        day_of_week = sel_date.weekday()
        day_sessions = list(schedules.filter(day_of_week=day_of_week))
        
        hourly_timeline = []
        for hour in range(8, 20):
            matching = [s for s in day_sessions if s.start_time.hour == hour]
            hourly_timeline.append({
                'hour': f"{hour:02d}:00",
                'sessions': matching
            })

        context.update({
            'sel_date': sel_date,
            'day_name': days_dict.get(day_of_week, ''),
            'prev_date': (sel_date - timedelta(days=1)).strftime('%Y-%m-%d'),
            'next_date': (sel_date + timedelta(days=1)).strftime('%Y-%m-%d'),
            'day_sessions': day_sessions,
            'hourly_timeline': hourly_timeline,
            'is_today': sel_date == today,
        })

    elif current_view == 'monthly':
        # --- MONTHLY VIEW ---
        try:
            year = int(request.GET.get('year', today.year))
            month = int(request.GET.get('month', today.month))
        except (ValueError, TypeError):
            year, month = today.year, today.month

        if month < 1:
            month = 1
        elif month > 12:
            month = 12

        cal = calendar.Calendar(firstweekday=0)
        month_weeks = []
        for week in cal.monthdatescalendar(year, month):
            week_days = []
            for d in week:
                d_dow = d.weekday()
                d_sessions = [s for s in schedules if s.day_of_week == d_dow]
                week_days.append({
                    'date': d,
                    'date_str': d.strftime('%Y-%m-%d'),
                    'day_num': d.day,
                    'is_current_month': d.month == month,
                    'is_today': d == today,
                    'day_of_week': d_dow,
                    'sessions': d_sessions,
                })
            month_weeks.append(week_days)

        if month == 1:
            prev_m, prev_y = 12, year - 1
        else:
            prev_m, prev_y = month - 1, year

        if month == 12:
            next_m, next_y = 1, year + 1
        else:
            next_m, next_y = month + 1, year

        weekdays_header = [days_dict.get(i, '') for i in range(7)]

        context.update({
            'year': year,
            'month': month,
            'month_name': months_dict.get(month, '').capitalize(),
            'month_weeks': month_weeks,
            'weekdays_header': weekdays_header,
            'prev_month': prev_m,
            'prev_year': prev_y,
            'next_month': next_m,
            'next_year': next_y,
        })

    elif current_view == 'annual':
        # --- ANNUAL VIEW ---
        try:
            year = int(request.GET.get('year', today.year))
        except (ValueError, TypeError):
            year = today.year

        annual_months = []
        cal = calendar.Calendar(firstweekday=0)
        total_year_sessions = 0
        subjects = Subject.objects.all()

        for m in range(1, 13):
            m_cal_days = [d for d in cal.itermonthdates(year, m) if d.month == m]
            m_total_sessions = 0
            m_subject_counts = {subj.id: {'subj': subj, 'count': 0} for subj in subjects}
            
            for d in m_cal_days:
                d_dow = d.weekday()
                for s in schedules:
                    if s.day_of_week == d_dow:
                        m_total_sessions += 1
                        if s.group.subject_id in m_subject_counts:
                            m_subject_counts[s.group.subject_id]['count'] += 1

            total_year_sessions += m_total_sessions
            annual_months.append({
                'month_num': m,
                'month_name': months_dict.get(m, '').capitalize(),
                'year': year,
                'total_sessions': m_total_sessions,
                'subject_counts': [v for v in m_subject_counts.values() if v['count'] > 0],
                'is_current_month': (m == today.month and year == today.year),
            })

        context.update({
            'year': year,
            'prev_year': year - 1,
            'next_year': year + 1,
            'annual_months': annual_months,
            'total_year_sessions': total_year_sessions,
        })

    return render(request, 'portal/planning.html', context)


@admin_required
def payments_list_view(request):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    sync_invoices_with_actual_attendances()
    today = date.today()

    payments = Payment.objects.select_related('student', 'invoice', 'invoice__group').prefetch_related('student__groups__subject').order_by('-payment_date', '-id')
    unpaid_invoices = get_billable_unpaid_invoices_qs().select_related('student', 'group')
    exempted_invoices = Invoice.objects.filter(
        Q(is_exempt=True) | Q(status='exempt')
    ).select_related('student', 'group', 'student__parent').order_by('-period_year', '-period_month', 'student__last_name_fr')

    # Bilan de Réconciliation (Total Élèves = Payés + Impayés + Exonérés)
    # Par défaut Septembre si avant le 10 octobre
    try:
        reconcile_month = int(request.GET.get('reconcile_month', 9 if (today.month == 10 and today.day < 10) else (today.month if today.day >= 10 else (today.month - 1 if today.month > 1 else 12))))
    except (ValueError, TypeError):
        reconcile_month = 9
    try:
        reconcile_year = int(request.GET.get('reconcile_year', today.year if not (today.month == 1 and today.day < 10) else today.year - 1))
    except (ValueError, TypeError):
        reconcile_year = today.year

    from core.i18n import FRENCH_MONTHS, ARABIC_MONTHS
    reconcile_month_label = FRENCH_MONTHS.get(reconcile_month, str(reconcile_month)).capitalize()
    reconcile_month_label_ar = ARABIC_MONTHS.get(reconcile_month, str(reconcile_month))

    total_active_students_count = Student.objects.filter(active=True).count()
    month_invs = Invoice.objects.filter(period_month=reconcile_month, period_year=reconcile_year, student__active=True)

    reconcile_paid_count = month_invs.filter(status='paid', is_exempt=False).values('student').distinct().count()
    reconcile_unpaid_count = month_invs.filter(status__in=['unpaid', 'partial'], is_exempt=False).values('student').distinct().count()
    reconcile_exempt_count = month_invs.filter(Q(is_exempt=True) | Q(status='exempt')).values('student').distinct().count()

    reconcile_sum = reconcile_paid_count + reconcile_unpaid_count + reconcile_exempt_count
    reconcile_is_perfect = (reconcile_sum == total_active_students_count)
    
    export_subjects = Subject.objects.all().order_by('name_fr')
    export_groups = Group.objects.select_related('subject').order_by('subject__name_fr', 'name_fr')
    export_months = [
        {'num': m, 'name': (ARABIC_MONTHS[m] if lang == 'ar' else FRENCH_MONTHS[m].capitalize())}
        for m in [9, 10, 11, 12, 1, 2, 3, 4, 5, 6]
    ]
    export_years = [2025, 2026, 2027]

    context = {
        'payments': payments,
        'unpaid_invoices': unpaid_invoices,
        'exempted_invoices': exempted_invoices,
        'reconcile_month': reconcile_month,
        'reconcile_year': reconcile_year,
        'reconcile_month_label': reconcile_month_label_ar if lang == 'ar' else reconcile_month_label,
        'total_active_students_count': total_active_students_count,
        'reconcile_paid_count': reconcile_paid_count,
        'reconcile_unpaid_count': reconcile_unpaid_count,
        'reconcile_exempt_count': reconcile_exempt_count,
        'reconcile_sum': reconcile_sum,
        'reconcile_is_perfect': reconcile_is_perfect,
        'export_subjects': export_subjects,
        'export_groups': export_groups,
        'export_months': export_months,
        'export_years': export_years,
    }
    return render(request, 'portal/payments.html', context)


@admin_required
@require_POST
def invoice_exempt_view(request, invoice_id):
    """
    Exonère une facture spécifique pour un élève (Mois offert, Bourse d'excellence, cas social, etc.).
    Enregistre automatiquement l'exonération mensuelle dans PaymentExemption.
    """
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    inv = get_object_or_404(Invoice.objects.select_related('student'), id=invoice_id)
    if request.method == 'POST':
        reason = request.POST.get('reason', '').strip() or "Exonération accordée par la direction"
        from finance.models import PaymentExemption
        PaymentExemption.objects.update_or_create(
            student=inv.student,
            period_month=inv.period_month,
            period_year=inv.period_year,
            defaults={'reason': reason}
        )
        base_fee, discount, _ = inv.student.calculate_monthly_fee()
        inv.is_exempt = True
        inv.status = 'exempt'
        inv.original_amount = base_fee
        inv.discount_amount = base_fee
        inv.amount_due = Decimal('0.00')
        inv.exemption_reason = reason
        inv.save()
        
        msg = (
            f"✓ L'élève {inv.student.get_full_name('fr')} a été exonéré(e) de paiement pour {inv.get_period_label('fr')} (Motif: {reason})."
            if lang == 'fr' else
            f"✓ تم إعفاء التلميذ(ة) {inv.student.get_full_name('ar')} من أداء شهر {inv.get_period_label('ar')} (السبب: {reason})."
        )
        messages.success(request, msg)
    return redirect('portal:payments')


@admin_required
@require_POST
def invoice_unexempt_view(request, invoice_id):
    """
    Annule l'exonération d'une facture et rétablit le montant dû selon les tarifs et conventions applicables.
    """
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    inv = get_object_or_404(Invoice.objects.select_related('student'), id=invoice_id)
    if request.method == 'POST':
        from finance.models import PaymentExemption
        PaymentExemption.objects.filter(
            student=inv.student,
            period_month=inv.period_month,
            period_year=inv.period_year
        ).delete()
        
        base_fee, discount, final_fee = inv.student.calculate_monthly_fee()
        inv.is_exempt = False
        inv.original_amount = base_fee
        inv.discount_amount = discount
        inv.amount_due = final_fee
        inv.exemption_reason = ''
        inv.update_totals()
        
        msg = (
            f"✓ L'exonération a été annulée. La facture de {inv.student.get_full_name('fr')} pour {inv.get_period_label('fr')} a été rétablie ({final_fee} DH)."
            if lang == 'fr' else
            f"✓ تم إلغاء الإعفاء واسترجاع مستحقات التلميذ(ة) {inv.student.get_full_name('ar')} لشهر {inv.get_period_label('ar')} ({final_fee} درهم)."
        )
        messages.success(request, msg)
    return redirect('portal:payments')



def download_receipt_pdf_view(request, payment_id):
    lang = request.GET.get('lang')
    if not lang:
        if request.user.is_authenticated and getattr(request.user, 'preferred_language', None):
            lang = request.user.preferred_language
        else:
            lang = request.session.get('gca_language') or getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
        
    payment = get_object_or_404(Payment.objects.select_related('student__parent', 'invoice'), id=payment_id)
    
    # Check permissions: Admin or Parent of this student
    is_admin = request.user.is_authenticated and (request.user.is_admin_role() or request.user.is_superuser)
    is_owner_parent = request.user.is_authenticated and hasattr(request.user, 'parent_profile') and payment.student.parent == request.user.parent_profile
    if not (is_admin or is_owner_parent):
        if not request.user.is_authenticated:
            return redirect(f'/login/?next={request.path}')
        messages.error(request, get_translation('errors.permission_denied', lang=lang))
        return redirect('portal:parent_space')

    pdf_bytes = generate_receipt_pdf(payment, lang=lang)
    
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    filename = f"Recu_{payment.receipt_number}_{lang}.pdf"
    response['Content-Disposition'] = f'inline; filename="{filename}"'
    return response


def download_timetable_pdf_view(request, student_id):
    from portal.timetable_pdf import generate_timetable_pdf
    lang = request.GET.get('lang')
    if not lang:
        if request.user.is_authenticated and getattr(request.user, 'preferred_language', None):
            lang = request.user.preferred_language
        else:
            lang = request.session.get('gca_language') or getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
        
    student = get_object_or_404(Student.objects.select_related('parent').prefetch_related('groups__subject', 'groups__schedules__room'), id=student_id)
    
    # Check permissions: Admin or Parent of this student
    is_admin = request.user.is_authenticated and (request.user.is_admin_role() or request.user.is_superuser)
    is_owner_parent = request.user.is_authenticated and hasattr(request.user, 'parent_profile') and student.parent == request.user.parent_profile
    if not (is_admin or is_owner_parent):
        if not request.user.is_authenticated:
            return redirect(f'/login/?next={request.path}')
        messages.error(request, get_translation('errors.permission_denied', lang=lang))
        return redirect('portal:parent_space')

    pdf_bytes = generate_timetable_pdf(student, lang=lang)
    filename = f"Emploi_Du_Temps_{student.registration_number}_{lang}.pdf"
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'inline; filename="{filename}"'
    response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
    response['Pragma'] = 'no-cache'
    response['Expires'] = '0'
    return response


@admin_required
def run_reminders_view(request):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    return redirect('portal:unpaid_reminders')


@admin_required
def unpaid_reminders_console_view(request):
    """
    Console d'autorisation des relances WhatsApp d'impayés :
    Permet à l'administrateur de prévisualiser, sélectionner les parents (cocher/décocher)
    et autoriser l'envoi WhatsApp en respectant l'échéance du 15 du mois max.
    """
    from datetime import date
    from finance.models import Invoice
    from finance.whatsapp_payment_reminders import (
        build_unpaid_reminder_message,
        get_unpaid_reminder_chat_url,
        get_last_reminder_info
    )
    from core.i18n import format_currency

    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    today = date.today()

    # Règle du 15 de chaque mois
    current_day = today.day
    if current_day <= 9:
        period_15_status = 'normal'
    elif current_day <= 15:
        period_15_status = 'due_soon'
    else:
        period_15_status = 'overdue'

    try:
        selected_month = int(request.GET.get('month', today.month))
        selected_year = int(request.GET.get('year', today.year))
    except (ValueError, TypeError):
        selected_month = today.month
        selected_year = today.year

    filter_all_periods = request.GET.get('all_periods') == '1'
    q = request.GET.get('q', '').strip()

    qs = get_billable_unpaid_invoices_qs().select_related(
        'student',
        'student__parent',
        'student__parent__user',
        'group',
        'group__subject'
    ).order_by('student__last_name_fr', 'student__first_name_fr')

    if not filter_all_periods:
        qs = qs.filter(period_month=selected_month, period_year=selected_year)

    if q:
        qs = qs.filter(
            Q(student__first_name_fr__icontains=q) |
            Q(student__last_name_fr__icontains=q) |
            Q(student__first_name_ar__icontains=q) |
            Q(student__last_name_ar__icontains=q) |
            Q(student__registration_number__icontains=q) |
            Q(student__parent__full_name_fr__icontains=q) |
            Q(student__parent__full_name_ar__icontains=q)
        )

    invoices_list = []
    total_due_sum = Decimal('0.00')
    unnotified_count = 0
    already_notified_count = 0

    for inv in qs:
        bal = inv.get_balance()
        if bal <= Decimal('0.00'):
            continue
        total_due_sum += bal

        parent = inv.student.parent
        parent_lang = getattr(parent, 'preferred_language', 'fr') or 'fr'
        already_sent, sent_date = get_last_reminder_info(inv)
        if already_sent:
            already_notified_count += 1
        else:
            unnotified_count += 1

        msg_preview = build_unpaid_reminder_message(inv, lang=parent_lang)
        chat_url = get_unpaid_reminder_chat_url(inv, lang=parent_lang)

        invoices_list.append({
            'invoice': inv,
            'balance': bal,
            'balance_formatted': format_currency(bal, lang=lang),
            'parent': parent,
            'parent_lang': parent_lang,
            'phone': parent.phone if parent else '',
            'already_sent': already_sent,
            'sent_date': sent_date,
            'msg_preview': msg_preview,
            'chat_url': chat_url,
        })

    context = {
        'invoices_list': invoices_list,
        'total_due_sum': total_due_sum,
        'total_due_formatted': format_currency(total_due_sum, lang=lang),
        'total_count': len(invoices_list),
        'unnotified_count': unnotified_count,
        'already_notified_count': already_notified_count,
        'selected_month': selected_month,
        'selected_year': selected_year,
        'filter_all_periods': filter_all_periods,
        'q': q,
        'today': today,
        'current_day': current_day,
        'period_15_status': period_15_status,
        'available_years': range(today.year - 1, today.year + 2),
    }
    return render(request, 'portal/unpaid_reminders.html', context)


@admin_required
@require_POST
def unpaid_reminders_send_bulk_view(request):
    """
    Exécute l'envoi groupé des relances WhatsApp autorisées par l'administrateur.
    """
    from finance.whatsapp_payment_reminders import send_bulk_authorized_reminders
    invoice_ids = request.POST.getlist('selected_invoices')
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)

    if not invoice_ids:
        messages.warning(request, "Veuillez cocher au moins un parent à relancer." if lang == 'fr' else "يرجى تحديد ولي أمر واحد على الأقل لإرسال التذكير.")
        return redirect('portal:unpaid_reminders')

    res = send_bulk_authorized_reminders(invoice_ids)
    sent_cnt = res['sent_count']

    if sent_cnt > 0:
        msg = (
            f"✓ {sent_cnt} relance(s) WhatsApp autorisée(s) et envoyée(s) avec succès !"
            if lang == 'fr' else
            f"✓ تم إرسال {sent_cnt} تذكير عبر واتساب بنجاح بعد الموافقة !"
        )
        messages.success(request, msg)
    else:
        messages.error(request, "Échec de l'envoi des relances. Vérifiez la passerelle WhatsApp." if lang == 'fr' else "فشل إرسال التذكيرات. يرجى التحقق من بوابة واتساب.")

    redirect_url = _get_safe_redirect_url(request, request.POST.get('next_url'), '/payments/unpaid-reminders/')
    return redirect(redirect_url)


@admin_required
@require_POST
def unpaid_reminders_send_single_view(request, invoice_id):
    """
    Envoie la relance WhatsApp autorisée pour une seule facture spécifique.
    """
    from finance.models import Invoice
    from finance.whatsapp_payment_reminders import send_single_unpaid_whatsapp_reminder

    invoice = get_object_or_404(Invoice, id=invoice_id)
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)

    res = send_single_unpaid_whatsapp_reminder(invoice, force=True)
    if res.get('success'):
        msg = (
            f"✓ Relance WhatsApp envoyée avec succès pour l'élève {invoice.student.get_full_name('fr')} !"
            if lang == 'fr' else
            f"✓ تم إرسال التذكير عبر واتساب بنجاح للتلميذ(ة) {invoice.student.get_full_name('ar')} !"
        )
        messages.success(request, msg)
    else:
        messages.error(request, f"Erreur : {res.get('error')}")

    redirect_url = _get_safe_redirect_url(request, request.POST.get('next_url'), '/payments/unpaid-reminders/')
    return redirect(redirect_url)


def parent_space_view(request):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    
    # 1. Require Authentication: Anonymous users cannot access parent space!
    if not request.user.is_authenticated:
        return redirect(f'/login/?next=/parent/')

    all_parents = []
    parent = None
    
    # 2. If user is a Parent:
    if request.user.is_parent_role():
        if hasattr(request.user, 'parent_profile'):
            parent = request.user.parent_profile
        else:
            parent = Parent.objects.filter(user=request.user).first()
        # Strictly empty: a parent NEVER has access to any other family list!
        all_parents = []
    
    # 3. If user is Admin / Superuser (for preview purposes only)
    elif request.user.is_admin_role() or request.user.is_superuser:
        all_parents = list(Parent.objects.all().order_by('id'))
        family_id = request.GET.get('family_id')
        if family_id and family_id.isdigit():
            parent = Parent.objects.filter(id=int(family_id)).first()
        if not parent and all_parents:
            parent = all_parents[0]
    else:
        return redirect('portal:login')

    if not parent:
        messages.warning(request, "Aucun profil parent associé à ce compte." if lang == 'fr' else "لا يوجد ملف ولي أمر مرتبط بهذا الحساب.")
        return redirect('portal:login')

    # 4. Get all children belonging STRICTLY to this parent
    all_children = list(parent.students.filter(active=True).prefetch_related(
        'groups__subject', 'groups__level', 'groups__schedules__room', 'groups__messages__author'
    ))

    # Process all children metrics
    for ch in all_children:
        child_schedules = []
        child_groups_info = []
        for g in ch.groups.all():
            for sch in g.schedules.all():
                child_schedules.append({
                    'group': g,
                    'subject': g.subject,
                    'room': sch.room,
                    'schedule': sch,
                    'day_of_week': sch.day_of_week,
                    'day_name_fr': sch.get_day_name('fr'),
                    'day_name_ar': sch.get_day_name('ar'),
                    'start_time': sch.start_time,
                    'end_time': sch.end_time,
                    'trainer_fr': sch.get_trainer_name('fr'),
                    'trainer_ar': sch.get_trainer_name('ar'),
                })
            g_messages = list(g.messages.select_related('author').order_by('-created_at')[:8])
            child_groups_info.append({
                'group': g,
                'subject': g.subject,
                'level': g.level,
                'messages': g_messages,
                'messages_count': len(g_messages),
            })
        child_schedules.sort(key=lambda x: (x['day_of_week'], x['start_time']))
        ch.child_schedules = child_schedules
        ch.child_groups_info = child_groups_info

        child_att = list(Attendance.objects.filter(student=ch).select_related('session__group__subject').order_by('-date'))
        ch.child_attendances = child_att
        ch.total_sessions = len(child_att)
        ch.present_count = len([a for a in child_att if a.status == 'present'])
        ch.justified_count = len([a for a in child_att if a.status == 'justified'])
        ch.absent_count = len([a for a in child_att if a.status == 'absent'])
        ch.late_count = len([a for a in child_att if a.status == 'late'])
        ch.attendance_rate = round((ch.present_count / ch.total_sessions) * 100) if ch.total_sessions > 0 else 100

    # 5. Child filtering (navigation between the parent's OWN children)
    child_id_param = request.GET.get('child_id')
    selected_child_id = None
    if child_id_param and child_id_param.isdigit():
        target_id = int(child_id_param)
        # Verify strictly that target_id is among THIS parent's children!
        if any(c.id == target_id for c in all_children):
            selected_child_id = target_id
            children = [c for c in all_children if c.id == target_id]
        else:
            children = all_children
    else:
        children = all_children

    # Invoices & Payments strictly for the selected / all children of THIS parent
    visible_child_ids = [c.id for c in children]
    invoices = Invoice.objects.filter(student_id__in=visible_child_ids).select_related('student', 'group').order_by('-due_date')
    payments = Payment.objects.filter(student_id__in=visible_child_ids).select_related('student', 'invoice').order_by('-payment_date')
    
    user_notifications = Notification.objects.filter(recipient=parent.user).order_by('-created_at')[:8] if parent and parent.user else []

    # Enregistrement de la visite parent pour le suivi admin (avec anti-spam de 5 min)
    if request.user.is_parent_role() and parent:
        import datetime
        from django.utils import timezone
        now = timezone.now()
        client_ip = request.META.get('HTTP_X_FORWARDED_FOR', request.META.get('REMOTE_ADDR', ''))
        if client_ip and ',' in client_ip:
            client_ip = client_ip.split(',')[0].strip()

        # Enregistrer pour l'enfant visualisé spécifiquement ou le premier enfant
        target_student = children[0] if children else None
        if target_student:
            recent_visit = ParentVisitLog.objects.filter(
                parent=parent,
                student=target_student,
                timestamp__gte=now - datetime.timedelta(minutes=5)
            ).first()
            if not recent_visit:
                ParentVisitLog.objects.create(
                    parent=parent,
                    student=target_student,
                    ip_address=client_ip or ''
                )

    context = {
        'parent': parent,
        'all_parents': all_parents,
        'all_children': all_children,
        'children': children,
        'selected_child_id': selected_child_id,
        'invoices': invoices,
        'payments': payments,
        'notifications': user_notifications,
    }
    return render(request, 'portal/parent_space.html', context)


def trainer_space_view(request):
    """
    Espace Formateur dédié :
    - Consultation du planning hebdomadaire de cours
    - Séances du jour avec bouton direct vers la feuille d'appel numérique
    - Liste des groupes et élèves (coordonnées parents pour urgence pédagogique)
    - Strictement aucun accès aux finances, factures ou salaires.
    - Prévisualisation pour les administrateurs avec sélecteur de formateur.
    """
    from datetime import date
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)

    # 1. Vérification de l'authentification
    if not request.user.is_authenticated:
        return redirect('/login/?next=/trainer/')

    # 2. Vérification des droits (Formateur ou Administrateur)
    is_admin = request.user.is_admin_role() or request.user.is_superuser
    if not (is_admin or request.user.is_trainer_role()):
        msg = get_translation('errors.permission_denied', lang=lang)
        messages.error(request, msg)
        return redirect('portal:parent_space' if request.user.is_parent_role() else 'portal:login')

    # 3. Liste de tous les formateurs enregistrés dans les plannings
    trainers_qs = (
        SessionSchedule.objects.values('trainer_name_fr', 'trainer_name_ar')
        .distinct()
        .order_by('trainer_name_fr')
    )
    all_trainers = list(trainers_qs)

    # Si aucun formateur n'est encore configuré dans le planning
    if not all_trainers:
        all_trainers = [{'trainer_name_fr': 'Formateur GCA', 'trainer_name_ar': 'مدرب الأكاديمية'}]

    selected_trainer = None

    if is_admin:
        trainer_req = request.GET.get('trainer')
        if trainer_req:
            for t in all_trainers:
                if t['trainer_name_fr'] == trainer_req or t['trainer_name_ar'] == trainer_req:
                    selected_trainer = t
                    break
        if not selected_trainer and all_trainers:
            selected_trainer = all_trainers[0]
    else:
        # Formateur connecté : détection intelligente basée sur prénom, nom ou username
        user_fn = (request.user.first_name or '').strip().lower()
        user_ln = (request.user.last_name or '').strip().lower()
        user_un = (request.user.username or '').replace('trainer_', '').replace('coach_', '').strip().lower()

        for t in all_trainers:
            t_fr = t['trainer_name_fr'].lower()
            t_ar = t['trainer_name_ar'].lower()
            if (user_fn and (user_fn in t_fr or user_fn in t_ar)) or \
               (user_ln and (user_ln in t_fr or user_ln in t_ar)) or \
               (user_un and (user_un in t_fr or user_un in t_ar)):
                selected_trainer = t
                break

        if not selected_trainer and all_trainers:
            selected_trainer = all_trainers[0]

    current_trainer_fr = selected_trainer['trainer_name_fr']
    current_trainer_ar = selected_trainer['trainer_name_ar']
    current_trainer_display = current_trainer_ar if lang == 'ar' and current_trainer_ar else current_trainer_fr

    # 4. Séances du formateur
    schedules = (
        SessionSchedule.objects.filter(
            Q(trainer_name_fr=current_trainer_fr) | Q(trainer_name_ar=current_trainer_ar)
        )
        .select_related('group', 'group__subject', 'group__level', 'room')
        .order_by('day_of_week', 'start_time')
    )

    # Attacher day_name pour chaque séance pour l'affichage template sans filtre supplémentaire
    for s in schedules:
        s.day_name = s.get_day_name(lang)

    # 5. Séances du jour
    today = date.today()
    today_weekday = today.weekday()  # 0: Lundi, 6: Dimanche
    today_sessions_info = []

    for s in schedules:
        if s.day_of_week == today_weekday:
            att_qs = Attendance.objects.filter(session=s, date=today)
            total_students_group = s.group.students.filter(active=True).count()
            present_count = att_qs.filter(status='present').count()
            absent_count = att_qs.filter(status='absent').count()
            late_count = att_qs.filter(status='late').count()
            justified_count = att_qs.filter(status='justified').count()
            marked_count = att_qs.count()

            today_sessions_info.append({
                'schedule': s,
                'total_students': total_students_group,
                'marked_count': marked_count,
                'present_count': present_count,
                'absent_count': absent_count,
                'late_count': late_count,
                'justified_count': justified_count,
                'is_completed': marked_count >= total_students_group and total_students_group > 0,
            })

    # 6. Groupes et élèves
    group_ids = schedules.values_list('group_id', flat=True).distinct()
    groups = Group.objects.filter(id__in=group_ids).select_related('subject', 'level')

    students = (
        Student.objects.filter(groups__in=groups, active=True)
        .distinct()
        .prefetch_related('groups')
        .select_related('parent')
        .order_by('last_name_fr', 'first_name_fr')
    )

    # 7. Données pour chaque groupe (avec ses élèves rattachés)
    groups_data = []
    for g in groups:
        g_students = [st for st in students if g in st.groups.all()]
        groups_data.append({
            'group': g,
            'students': g_students,
            'students_count': len(g_students),
        })

    # Notifications pour le formateur
    trainer_notifications = Notification.objects.filter(
        recipient=request.user
    ).order_by('-created_at')[:5]

    context = {
        'all_trainers': all_trainers,
        'selected_trainer': selected_trainer,
        'current_trainer_fr': current_trainer_fr,
        'current_trainer_ar': current_trainer_ar,
        'current_trainer_display': current_trainer_display,
        'schedules': schedules,
        'today_sessions_info': today_sessions_info,
        'today_date': today,
        'today_weekday': today_weekday,
        'groups_data': groups_data,
        'total_sessions_week': schedules.count(),
        'total_sessions_today': len(today_sessions_info),
        'total_students': students.count(),
        'total_groups': groups.count(),
        'notifications': trainer_notifications,
        'is_admin': is_admin,
    }
    return render(request, 'portal/trainer_space.html', context)



def _get_client_ip(request):
    xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if xff:
        return xff.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR', '0.0.0.0')


_AUTH_MAX_ATTEMPTS = 5
_AUTH_LOCKOUT_SECONDS = 300


def login_view(request):
    import re
    import time
    from django.core.cache import cache
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    next_url = _get_safe_redirect_url(request, request.GET.get('next') or request.POST.get('next'), '/')

    if request.user.is_authenticated:
        if request.user.is_parent_role():
            return redirect('portal:parent_space')
        elif request.user.is_trainer_role():
            return redirect('portal:trainer_space')
        elif request.user.is_admin_role() or request.user.is_superuser:
            return redirect(next_url if next_url != '/login/' else '/')

    error_msg = None
    http_status = 200
    entered_username = request.GET.get('u', '')

    if request.method == 'POST':
        client_ip = _get_client_ip(request)
        fail_key = f"gca_login_fail:{client_ip}"
        lock_key = f"gca_login_lock:{client_ip}"
        now_ts = time.time()
        is_locked = bool(cache.get(lock_key)) or (request.session.get('login_lock_until', 0) > now_ts)

        raw_identifier = request.POST.get('username', '').strip()
        password = request.POST.get('password', '').strip()
        entered_username = raw_identifier

        if is_locked:
            http_status = 429
            error_msg = (
                "Trop de tentatives échouées. Veuillez patienter 5 minutes avant de réessayer."
                if lang == 'fr' else
                "تم تجاوز الحد الأقصى لمحاولات الدخول الفاشلة. يرجى الانتظار 5 دقائق قبل المحاولة مجدداً."
            )
            context = {
                'error_msg': error_msg,
                'next_url': next_url,
                'entered_username': entered_username,
            }
            response = render(request, 'portal/login.html', context, status=http_status)
            response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
            response['Pragma'] = 'no-cache'
            response['Expires'] = '0'
            return response

        user = None

        # 1. Standard Django authenticate by exact username
        if raw_identifier:
            user = authenticate(request, username=raw_identifier, password=password)

        # 2. Normalized username (replace spaces with underscores, lowercase)
        if user is None and raw_identifier:
            slug_username = re.sub(r'[\s\-]+', '_', raw_identifier.strip().lower())
            user = authenticate(request, username=slug_username, password=password)

        norm_input = normalize_text_for_search(raw_identifier)

        # 3. Look up Parent by Parent Name (French or Arabic) - exact normalized match only
        if user is None and norm_input:
            for p in Parent.objects.select_related('user').all():
                p_norm_fr = normalize_text_for_search(p.full_name_fr)
                p_norm_ar = normalize_text_for_search(p.full_name_ar)
                if (norm_input == p_norm_fr and p_norm_fr) or (norm_input == p_norm_ar and p_norm_ar):
                    if p.user and p.user.is_active and p.user.check_password(password):
                        user = p.user
                        break

        # 4. Look up Parent by Student / Child Name (French or Arabic) or Registration Number
        if user is None and norm_input:
            # Check registration number (matricule)
            st_mat = Student.objects.filter(registration_number__iexact=raw_identifier).select_related('parent__user').first()
            if st_mat and st_mat.parent and st_mat.parent.user and st_mat.parent.user.is_active and st_mat.parent.user.check_password(password):
                user = st_mat.parent.user

            if user is None:
                # Search students by exact normalized full/first/last name
                for st in Student.objects.select_related('parent__user').all():
                    fr_full = normalize_text_for_search(f"{st.first_name_fr} {st.last_name_fr}")
                    ar_full = normalize_text_for_search(f"{st.first_name_ar} {st.last_name_ar}")
                    st_fn_fr = normalize_text_for_search(st.first_name_fr)
                    st_ln_fr = normalize_text_for_search(st.last_name_fr)
                    st_fn_ar = normalize_text_for_search(st.first_name_ar)
                    st_ln_ar = normalize_text_for_search(st.last_name_ar)

                    if norm_input in (fr_full, ar_full, st_fn_fr, st_ln_fr, st_fn_ar, st_ln_ar):
                        if st.parent and st.parent.user and st.parent.user.is_active and st.parent.user.check_password(password):
                            user = st.parent.user
                            break

        # 5. Look up Parent by Phone Number, CIN or Email
        if user is None and raw_identifier:
            cleaned_phone = re.sub(r'[^0-9]', '', raw_identifier)
            phone_queries = Q(phone__icontains=raw_identifier)
            if cleaned_phone:
                phone_queries |= Q(phone__icontains=cleaned_phone)
                if cleaned_phone.startswith('0'):
                    phone_queries |= Q(phone__icontains=cleaned_phone[1:])
                    phone_queries |= Q(phone__icontains='212' + cleaned_phone[1:])
                elif cleaned_phone.startswith('212'):
                    phone_queries |= Q(phone__icontains=cleaned_phone[3:])
            parent_contact = Parent.objects.filter(
                phone_queries |
                Q(cin__iexact=raw_identifier) |
                Q(email__iexact=raw_identifier)
            ).select_related('user').first()
            if parent_contact and parent_contact.user and parent_contact.user.is_active and parent_contact.user.check_password(password):
                user = parent_contact.user

        if user is not None and user.is_active:
            cache.delete(fail_key)
            cache.delete(lock_key)
            request.session.pop('login_fail_count', None)
            request.session.pop('login_lock_until', None)
            auth_login(request, user)
            # Sync language
            if user.preferred_language:
                request.session['gca_language'] = user.preferred_language
            if user.is_parent_role():
                return redirect('portal:parent_space')
            elif user.is_trainer_role():
                return redirect('portal:trainer_space')
            return redirect(next_url if next_url != '/login/' else '/')
        else:
            ip_fails = (cache.get(fail_key) or 0) + 1
            sess_fails = int(request.session.get('login_fail_count', 0)) + 1
            cache.set(fail_key, ip_fails, _AUTH_LOCKOUT_SECONDS)
            request.session['login_fail_count'] = sess_fails
            if ip_fails >= _AUTH_MAX_ATTEMPTS or sess_fails >= _AUTH_MAX_ATTEMPTS:
                cache.set(lock_key, 1, _AUTH_LOCKOUT_SECONDS)
                request.session['login_lock_until'] = now_ts + _AUTH_LOCKOUT_SECONDS
                http_status = 429
                error_msg = (
                    "Trop de tentatives échouées. Compte temporairement bloqué pour 5 minutes."
                    if lang == 'fr' else
                    "تم تجاوز الحد الأقصى للمحاولات الفاشلة. تم تجميد المحاولة لمدة 5 دقائق."
                )
            else:
                error_msg = get_translation('auth.invalid_credentials', lang=lang)

    context = {
        'error_msg': error_msg,
        'next_url': next_url,
        'entered_username': entered_username,
    }
    response = render(request, 'portal/login.html', context, status=http_status)
    response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
    response['Pragma'] = 'no-cache'
    response['Expires'] = '0'
    return response

def logout_view(request):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    auth_logout(request)
    try:
        request.session.flush()
    except Exception:
        pass
    msg = get_translation('auth.logged_out', lang=lang)
    messages.info(request, msg)
    response = redirect('portal:login')
    session_cookie_name = getattr(settings, 'SESSION_COOKIE_NAME', 'sessionid')
    response.delete_cookie(session_cookie_name, path='/')
    response['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
    response['Pragma'] = 'no-cache'
    response['Expires'] = '0'
    return response


def csrf_failure_view(request, reason=""):
    """Graceful bilingual error page for expired CSRF tokens."""
    return render(request, 'portal/csrf_failure.html', status=403)


# ==========================================
# 1. ÉLÈVES CRUD (MULTI-ACTIVITÉS)
# ==========================================

@admin_required
def check_duplicate_student_ajax_view(request):
    """
    Contrôle automatique et instantané des risques de double inscription d'un élève (AJAX) :
    Vérifie en temps réel lors de la saisie si un élève existe déjà avec le même nom/prénom
    (français ou arabe), même parent, même date de naissance ou même matricule.
    Renvoie les données complètes pour l'affichage de l'infobulle interactive anti-doublon.
    """
    from datetime import datetime
    from django.urls import reverse

    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    fn_fr = (request.GET.get('first_name_fr') or '').strip()
    ln_fr = (request.GET.get('last_name_fr') or '').strip()
    fn_ar = (request.GET.get('first_name_ar') or '').strip()
    ln_ar = (request.GET.get('last_name_ar') or '').strip()
    bdate_str = (request.GET.get('birth_date') or '').strip()
    parent_id = (request.GET.get('parent') or '').strip()
    reg_num = (request.GET.get('registration_number') or '').strip()
    student_id = (request.GET.get('student_id') or '').strip()

    # Si rien de suffisant n'est saisi, retourner immédiatement
    has_fr = len(fn_fr) >= 2 and len(ln_fr) >= 2
    has_ar = len(fn_ar) >= 2 and len(ln_ar) >= 2
    has_reg = len(reg_num) >= 4

    if not has_fr and not has_ar and not has_reg:
        return JsonResponse({'is_duplicate': False, 'existing_students': []})

    qs = Student.objects.all().select_related('parent').prefetch_related('groups')
    if student_id and str(student_id).isdigit():
        qs = qs.exclude(id=int(student_id))

    target_bdate = None
    if bdate_str:
        try:
            target_bdate = datetime.strptime(bdate_str, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            pass

    target_parent_id = int(parent_id) if parent_id and str(parent_id).isdigit() else None

    exact_students = []
    similar_students = []

    # 1. Vérification par matricule
    if has_reg:
        reg_matches = qs.filter(registration_number__iexact=reg_num)
        for rm in reg_matches:
            exact_students.append(rm)

    # 2. Recherche par nom/prénom
    q_filter = Q()
    if has_fr:
        q_filter |= (Q(first_name_fr__iexact=fn_fr) & Q(last_name_fr__iexact=ln_fr))
    if has_ar:
        q_filter |= (Q(first_name_ar__iexact=fn_ar) & Q(last_name_ar__iexact=ln_ar))

    if q_filter:
        matches = list(qs.filter(q_filter).exclude(id__in=[s.id for s in exact_students])[:10])
        for st in matches:
            is_exact = False
            if target_parent_id and st.parent_id == target_parent_id:
                is_exact = True
            elif target_bdate and st.birth_date and st.birth_date == target_bdate:
                is_exact = True

            if is_exact:
                exact_students.append(st)
            else:
                similar_students.append(st)

    all_found = exact_students + similar_students
    if not all_found:
        return JsonResponse({'is_duplicate': False, 'existing_students': []})

    match_type = 'exact' if exact_students else 'similar'
    first_match = all_found[0]

    existing_students = []
    for s in all_found[:5]:
        groups_list = [g.get_name(lang) for g in s.groups.all()]
        existing_students.append({
            'id': s.id,
            'registration_number': s.registration_number,
            'full_name_fr': f"{s.first_name_fr} {s.last_name_fr}".strip(),
            'full_name_ar': f"{s.first_name_ar} {s.last_name_ar}".strip(),
            'birth_date': s.birth_date.strftime('%d/%m/%Y') if s.birth_date else '',
            'parent_name': s.parent.get_name(lang) if s.parent else '',
            'parent_phone': s.parent.phone if s.parent else '',
            'groups': groups_list,
            'active': s.active,
            'edit_url': reverse('portal:student_edit', args=[s.id]),
            'is_exact': s in exact_students,
        })

    if match_type == 'exact':
        status_badge_fr = "Doublon Détecté (Élève déjà inscrit)"
        status_badge_ar = "تلميذ مسجل مسبقاً (احتمال تكرار التسجيل)"
        warning_title_fr = "🛑 Attention : Cet élève est déjà inscrit !"
        warning_title_ar = "🛑 تنبيه : هذا التلميذ مسجل بالفعل مسبقاً !"
        parent_name = first_match.parent.get_name('fr') if first_match.parent else "Parent"
        warning_msg_fr = (
            f"Un élève avec la même identité ({first_match.get_bilingual_full_name()}) est DÉJÀ inscrit "
            f"sous le matricule [{first_match.registration_number}] (Parent : {parent_name}). "
            "Pour éviter de créer une double inscription inutile, vous pouvez ouvrir et modifier directement sa fiche existante."
        )
        parent_name_ar = first_match.parent.get_name('ar') if first_match.parent else "ولي الأمر"
        warning_msg_ar = (
            f"تلميذ بنفس البيانات ({first_match.get_bilingual_full_name()}) مسجل بالفعل "
            f"برقم التسجيل [{first_match.registration_number}] (ولي الأمر : {parent_name_ar}). "
            "لتفادي تكرار التسجيل بدون قصد، يمكنك فتح وتعديل ملفه الحالي مباشرة."
        )
    else:
        status_badge_fr = f"Homonyme Détecté ({len(similar_students)} élève(s))"
        status_badge_ar = f"تشابه في الأسماء ({len(similar_students)} تلميذ)"
        warning_title_fr = "⚠️ Information : Homonyme(s) existant(s)"
        warning_title_ar = "⚠️ معلومة : تم العثور على تلميذ بنفس الاسم"
        warning_msg_fr = (
            f"Il existe déjà un ou plusieurs élèves portant le nom '{first_match.get_bilingual_full_name()}' au sein de l'académie. "
            "Veuillez vérifier les fiches existantes ci-dessous pour confirmer s'il s'agit d'un doublon ou d'un homonyme distinct."
        )
        warning_msg_ar = (
            f"يوجد تلميذ أو أكثر بنفس الاسم '{first_match.get_bilingual_full_name()}' في الأكاديمية. "
            "يرجى مراجعة الملفات أدناه للتأكد مما إذا كان نفس التلميذ أو حالة تشابه أسماء."
        )

    return JsonResponse({
        'is_duplicate': True,
        'match_type': match_type,
        'warning_title_fr': warning_title_fr,
        'warning_title_ar': warning_title_ar,
        'status_badge_fr': status_badge_fr,
        'status_badge_ar': status_badge_ar,
        'warning_msg_fr': warning_msg_fr,
        'warning_msg_ar': warning_msg_ar,
        'existing_students': existing_students,
    })


@admin_required
def student_create_view(request):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    if request.method == 'POST':
        form = StudentForm(request.POST)
        if form.is_valid():
            student = form.save()
            msg = get_translation('crud.created_success', lang=lang)
            messages.success(request, f"✓ {msg} ({student.get_bilingual_full_name()})")
            return redirect('portal:students')
    else:
        form = StudentForm()

    context = {
        'form': form,
        'is_edit': False,
        'title': get_translation('student_crud.add_title', lang=lang),
    }
    return render(request, 'portal/student_form.html', context)


@admin_required
def student_edit_view(request, student_id):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    student = get_object_or_404(Student, id=student_id)
    if request.method == 'POST':
        form = StudentForm(request.POST, instance=student)
        if form.is_valid():
            student = form.save()
            msg = get_translation('crud.updated_success', lang=lang)
            messages.success(request, f"✓ {msg}")
            return redirect('portal:students')
    else:
        form = StudentForm(instance=student)

    context = {
        'form': form,
        'student': student,
        'is_edit': True,
        'title': get_translation('student_crud.edit_title', lang=lang),
    }
    return render(request, 'portal/student_form.html', context)


@admin_required
def student_delete_view(request, student_id):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    student = get_object_or_404(Student, id=student_id)
    if request.method == 'POST':
        name = student.get_bilingual_full_name()
        student.delete()
        msg = get_translation('crud.deleted_success', lang=lang)
        messages.success(request, f"✓ {msg} ({name})")
        return redirect('portal:students')

    context = {
        'item_name': student.get_bilingual_full_name(),
        'item_type': 'Élève / تلميذ',
        'cancel_url': '/students/',
    }
    return render(request, 'portal/confirm_delete.html', context)


# ==========================================
# 2. PARENTS CRUD
# ==========================================

@admin_required
def parents_list_view(request):
    parents = Parent.objects.annotate(children_count=Count('students')).order_by('-id')
    context = {
        'parents': parents,
    }
    return render(request, 'portal/parents_list.html', context)


@admin_required
def parent_create_view(request):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    if request.method == 'POST':
        form = ParentForm(request.POST)
        if form.is_valid():
            parent = form.save()
            msg = get_translation('crud.created_success', lang=lang)
            gen_pwd = getattr(parent, '_generated_password', None)
            pwd_info = (
                (f" — Mot de passe généré : {gen_pwd}" if lang == 'fr' else f" — كلمة المرور المؤقتة : {gen_pwd}")
                if gen_pwd else ""
            )
            messages.success(request, f"✓ {msg} ({parent.full_name_fr} / {parent.full_name_ar}){pwd_info}")
            return redirect('portal:parents_list')
    else:
        form = ParentForm()

    context = {
        'form': form,
        'is_edit': False,
        'title': get_translation('parent_crud.add_title', lang=lang),
    }
    return render(request, 'portal/parent_form.html', context)


@admin_required
def parent_edit_view(request, parent_id):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    parent = get_object_or_404(Parent, id=parent_id)
    if request.method == 'POST':
        form = ParentForm(request.POST, instance=parent)
        if form.is_valid():
            form.save()
            msg = get_translation('crud.updated_success', lang=lang)
            messages.success(request, f"✓ {msg}")
            return redirect('portal:parents_list')
    else:
        form = ParentForm(instance=parent)

    context = {
        'form': form,
        'parent': parent,
        'is_edit': True,
        'title': get_translation('parent_crud.edit_title', lang=lang),
    }
    return render(request, 'portal/parent_form.html', context)


@admin_required
def parent_delete_view(request, parent_id):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    parent = get_object_or_404(Parent, id=parent_id)
    if request.method == 'POST':
        name = f"{parent.full_name_fr} / {parent.full_name_ar}"
        # Also clean up associated user if any
        if parent.user:
            parent.user.delete()
        parent.delete()
        msg = get_translation('crud.deleted_success', lang=lang)
        messages.success(request, f"✓ {msg} ({name})")
        return redirect('portal:parents_list')

    context = {
        'item_name': f"{parent.full_name_fr} / {parent.full_name_ar}",
        'item_type': 'Parent / ولي أمر',
        'cancel_url': '/parents/',
    }
    return render(request, 'portal/confirm_delete.html', context)


@admin_required
@require_POST
def parent_reset_password_view(request, parent_id):
    """Génère un nouveau mot de passe aléatoire pour le compte Espace Parent et l'affiche à l'admin."""
    import re
    from django.utils.crypto import get_random_string
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    parent = get_object_or_404(Parent.objects.select_related('user'), id=parent_id)
    new_pwd = get_random_string(10, allowed_chars='abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789')

    if parent.user:
        parent.user.set_password(new_pwd)
        parent.user.save(update_fields=['password'])
    else:
        clean_name = re.sub(r'[^a-zA-Z0-9]+', '_', parent.full_name_fr.strip().lower()).strip('_')
        username = f"parent_{clean_name}"[:25]
        if User.objects.filter(username=username).exists():
            username = f"{username}_{User.objects.count()}"[:30]
        user = User.objects.create_user(
            username=username,
            email=parent.email or f"{username}@gca.ma",
            password=new_pwd,
            role="parent",
            preferred_language=parent.preferred_language or "fr",
        )
        parent.user = user
        parent.save(update_fields=['user'])

    messages.success(
        request,
        f"🔑 Nouveau mot de passe pour {parent.full_name_fr} : {new_pwd}"
        if lang == 'fr' else
        f"🔑 كلمة المرور الجديدة لولي الأمر {parent.full_name_ar} : {new_pwd}"
    )
    return redirect('portal:parents_list')


# ==========================================
# 3. ACTIVITÉS & GROUPES CRUD
# ==========================================

@admin_required
def activities_list_view(request):
    subjects = Subject.objects.prefetch_related('groups__students', 'groups__level').all()
    context = {
        'subjects': subjects,
    }
    return render(request, 'portal/activities_list.html', context)


@admin_required
def activity_create_view(request):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    if request.method == 'POST':
        form = SubjectForm(request.POST)
        if form.is_valid():
            subj = form.save()
            msg = get_translation('crud.created_success', lang=lang)
            messages.success(request, f"✓ {msg} ({subj.get_bilingual_name()})")
            return redirect('portal:activities_list')
    else:
        form = SubjectForm()

    context = {
        'form': form,
        'is_edit': False,
        'title': get_translation('activity_crud.add_activity', lang=lang),
    }
    return render(request, 'portal/activity_form.html', context)


@admin_required
def activity_edit_view(request, subject_id):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    subject = get_object_or_404(Subject, id=subject_id)
    if request.method == 'POST':
        form = SubjectForm(request.POST, instance=subject)
        if form.is_valid():
            subj = form.save()
            msg = get_translation('crud.updated_success', lang=lang)
            messages.success(request, f"✓ {msg} ({subj.get_bilingual_name()})")
            return redirect('portal:activities_list')
    else:
        form = SubjectForm(instance=subject)

    context = {
        'form': form,
        'is_edit': True,
        'subject': subject,
        'title': get_translation('activity_crud.edit_activity', lang=lang),
    }
    return render(request, 'portal/activity_form.html', context)


@admin_required
def activity_delete_view(request, subject_id):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    subject = get_object_or_404(Subject, id=subject_id)
    if request.method == 'POST':
        name = subject.get_bilingual_name()
        subject.delete()
        msg = get_translation('crud.deleted_success', lang=lang)
        messages.success(request, f"✓ {msg} ({name})")
        return redirect('portal:activities_list')

    context = {
        'item_name': subject.get_bilingual_name(),
        'item_type': 'Activité / نشاط',
        'cancel_url': '/activities/',
    }
    return render(request, 'portal/confirm_delete.html', context)


@admin_required
def group_create_view(request):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    if request.method == 'POST':
        form = GroupForm(request.POST)
        if form.is_valid():
            group = form.save()
            msg = get_translation('crud.created_success', lang=lang)
            messages.success(request, f"✓ {msg} ({group.name_fr})")
            return redirect('portal:activities_list')
    else:
        form = GroupForm()

    context = {
        'form': form,
        'is_edit': False,
        'title': get_translation('activity_crud.add_group', lang=lang),
    }
    return render(request, 'portal/group_form.html', context)


@admin_required
def group_edit_view(request, group_id):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    group = get_object_or_404(Group, id=group_id)
    if request.method == 'POST':
        form = GroupForm(request.POST, instance=group)
        if form.is_valid():
            grp = form.save()
            msg = get_translation('crud.updated_success', lang=lang)
            messages.success(request, f"✓ {msg} ({grp.name_fr})")
            return redirect('portal:activities_list')
    else:
        form = GroupForm(instance=group)

    context = {
        'form': form,
        'is_edit': True,
        'group': group,
        'title': get_translation('activity_crud.edit_group', lang=lang),
    }
    return render(request, 'portal/group_form.html', context)


@admin_required
def group_delete_view(request, group_id):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    group = get_object_or_404(Group, id=group_id)
    if request.method == 'POST':
        name = group.name_fr
        group.delete()
        msg = get_translation('crud.deleted_success', lang=lang)
        messages.success(request, f"✓ {msg} ({name})")
        return redirect('portal:activities_list')

    context = {
        'item_name': group.name_fr,
        'item_type': 'Groupe / مجموعة',
        'cancel_url': '/activities/',
    }
    return render(request, 'portal/confirm_delete.html', context)


def dispatch_group_message_whatsapp(group, msg_obj):
    """
    Expédie un message de groupe aux parents des élèves actifs du groupe via WhatsApp (WAHA).
    Retourne (sent_count, total_count, errors_list)
    """
    from academy.whatsapp_reminders import format_phone_for_whatsapp, send_whatsapp_via_gateway
    from academy.models import WhatsAppDispatchLog
    from django.utils import timezone
    from datetime import date

    type_badges = {
        'info': ('📢 Information', '📢 إشعار'),
        'reminder': ('⏰ Rappel', '⏰ تذكير'),
        'pedagogy': ('📚 Pédagogie', '📚 تربوي'),
        'event': ('🏆 Événement', '🏆 حدث'),
        'urgent': ('🚨 URGENT', '🚨 عاجل'),
    }
    badge_fr, badge_ar = type_badges.get(msg_obj.message_type, ('📢 Annonce', '📢 إعلان'))
    title_line = f"📌 *{msg_obj.title.strip()}*\n" if msg_obj.title and msg_obj.title.strip() else ""

    sent_count = 0
    contacted_phones = set()
    errors = []

    active_students = list(group.students.filter(active=True).select_related('parent'))
    for st in active_students:
        parent = st.parent
        if not parent or not parent.phone:
            continue

        wa_phone = format_phone_for_whatsapp(parent.phone)
        if not wa_phone or wa_phone in contacted_phones:
            continue
        contacted_phones.add(wa_phone)

        parent_name = parent.get_name('fr')

        msg_text = (
            f"📢 *GENIUS CHESS ACADEMY*\n"
            f"👥 *Groupe :* {group.name_fr} ({group.name_ar})\n"
            f"🏷️ *{badge_fr}*\n"
            f"{title_line}\n"
            f"Bonjour cher(e) {parent_name},\n\n"
            f"{msg_obj.content.strip()}\n\n"
            f"--------------------------------\n"
            f"🏢 _Message officiel diffusé aux parents du groupe {group.name_fr}._"
        )

        res = send_whatsapp_via_gateway(wa_phone, msg_text)
        is_success = bool(res and res.get('success'))

        WhatsAppDispatchLog.objects.create(
            student=st,
            parent=parent,
            phone=wa_phone,
            message_type='custom',
            target_date=date.today(),
            message_text=msg_text,
            status='sent' if is_success else 'failed',
            attempt_count=1,
            last_error='' if is_success else str(res.get('error') or 'Échec passerelle'),
            sent_at=timezone.now() if is_success else None,
        )

        if is_success:
            sent_count += 1
        else:
            errors.append(f"{parent_name} ({wa_phone}): {res.get('error')}")

    return sent_count, len(contacted_phones), errors


@admin_required
def group_messages_view(request, group_id):
    """
    Espace Messages et Annonces d'un Groupe (selon l'activité et le niveau) :
    Permet à l'administrateur de consulter l'historique et de rédiger des messages
    diffusés aux parents d'élèves de ce groupe (sur l'Espace Web et par WhatsApp).
    """
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    group = get_object_or_404(
        Group.objects.select_related('subject', 'level').prefetch_related('students__parent__user'),
        id=group_id
    )

    if request.method == 'POST':
        form = GroupMessageForm(request.POST)
        if form.is_valid():
            msg_obj = form.save(commit=False)
            msg_obj.group = group
            msg_obj.author = request.user
            msg_obj.save()

            notify_parents = form.cleaned_data.get('notify_parents', False)
            if notify_parents:
                parent_users = set()
                for st in group.students.filter(active=True):
                    if st.parent and st.parent.user:
                        parent_users.add(st.parent.user)

                type_label = dict(GroupMessage.MESSAGE_TYPES).get(msg_obj.message_type, 'Annonce')
                for p_user in parent_users:
                    Notification.objects.create(
                        recipient=p_user,
                        title_fr=f"[{group.name_fr}] {msg_obj.title or type_label}",
                        title_ar=f"[{group.name_ar}] {msg_obj.title or type_label}",
                        message_fr=msg_obj.content,
                        message_ar=msg_obj.content,
                        notification_type=msg_obj.message_type
                    )

            send_whatsapp = form.cleaned_data.get('send_whatsapp', False)
            wa_sent = 0
            if send_whatsapp:
                wa_sent, wa_total, wa_errs = dispatch_group_message_whatsapp(group, msg_obj)

            if wa_sent > 0:
                messages.success(
                    request,
                    f"✓ Message publié et expédié par WhatsApp avec succès à {wa_sent} parent(s) du groupe !"
                    if lang == 'fr' else
                    f"✓ تم نشر الإعلان وإرساله عبر واتساب بنجاح إلى {wa_sent} من أولياء أمور المجموعة !"
                )
            elif send_whatsapp:
                messages.warning(
                    request,
                    f"✓ Message publié sur le site, mais l'envoi WhatsApp a échoué (vérifiez la passerelle WAHA)."
                    if lang == 'fr' else
                    f"✓ تم نشر الإعلان بالموقع، لكن تعذر إرسال الواتساب (يرجى التحقق من اتصال بوابة WAHA)."
                )
            else:
                messages.success(
                    request,
                    f"✓ Message publié avec succès dans le groupe « {group.name_fr} »."
                    if lang == 'fr' else
                    f"✓ تم نشر الإعلان بنجاح في مجموعة « {group.name_ar} »."
                )

            return redirect('portal:group_messages', group_id=group.id)
    else:
        form = GroupMessageForm()

    group_messages = group.messages.select_related('author').order_by('-created_at')
    enrolled_students = group.students.filter(active=True).select_related('parent').order_by('last_name_fr', 'first_name_fr')

    context = {
        'group': group,
        'form': form,
        'group_messages': group_messages,
        'enrolled_students': enrolled_students,
        'students_count': enrolled_students.count(),
    }
    return render(request, 'portal/group_messages.html', context)


@admin_required
@require_POST
def group_message_resend_whatsapp_view(request, group_id, message_id):
    """
    Renvoyer un message de groupe existant par WhatsApp aux parents des élèves de ce groupe.
    """
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    group = get_object_or_404(Group, id=group_id)
    msg_obj = get_object_or_404(GroupMessage, id=message_id, group=group)

    wa_sent, wa_total, wa_errs = dispatch_group_message_whatsapp(group, msg_obj)
    if wa_sent > 0:
        messages.success(
            request,
            f"✓ Message WhatsApp renvoyé avec succès à {wa_sent} parent(s) du groupe !"
            if lang == 'fr' else
            f"✓ تم إعادة إرسال رسالة واتساب بنجاح إلى {wa_sent} من أولياء المجموعة !"
        )
    else:
        messages.error(
            request,
            f"Échec de l'envoi WhatsApp. Vérifiez la passerelle WAHA."
            if lang == 'fr' else
            f"فشل إرسال رسالة واتساب. يرجى التحقق من بوابة WAHA."
        )
    return redirect('portal:group_messages', group_id=group.id)


@admin_required
@require_POST
def group_message_delete_view(request, group_id, message_id):
    """
    Supprime une annonce / un message d'un groupe.
    """
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    group = get_object_or_404(Group, id=group_id)
    msg_obj = get_object_or_404(GroupMessage, id=message_id, group=group)
    msg_obj.delete()

    messages.info(
        request,
        "✓ Message supprimé avec succès." if lang == 'fr' else "✓ تم حذف الرسالة بنجاح."
    )
    return redirect('portal:group_messages', group_id=group.id)



# ==========================================
# 4. PLANNING & CRÉNEAUX CRUD
# ==========================================

@admin_required
def session_create_view(request):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    if request.method == 'POST':
        form = SessionScheduleForm(request.POST)
        if form.is_valid():
            session = form.save()
            msg = get_translation('crud.created_success', lang=lang)
            messages.success(request, f"✓ {msg}")
            return redirect('portal:planning')
    else:
        form = SessionScheduleForm()

    context = {
        'form': form,
        'is_edit': False,
        'title': get_translation('planning_crud.add_session', lang=lang),
    }
    return render(request, 'portal/session_form.html', context)


@admin_required
def session_edit_view(request, session_id):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    session = get_object_or_404(SessionSchedule, id=session_id)
    if request.method == 'POST':
        form = SessionScheduleForm(request.POST, instance=session)
        if form.is_valid():
            form.save()
            msg = get_translation('crud.updated_success', lang=lang)
            messages.success(request, f"✓ {msg}")
            return redirect('portal:planning')
    else:
        form = SessionScheduleForm(instance=session)

    context = {
        'form': form,
        'session': session,
        'is_edit': True,
        'title': get_translation('planning_crud.edit_session', lang=lang),
    }
    return render(request, 'portal/session_form.html', context)


@admin_required
def session_delete_view(request, session_id):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    session = get_object_or_404(SessionSchedule, id=session_id)
    if request.method == 'POST':
        session.delete()
        msg = get_translation('crud.deleted_success', lang=lang)
        messages.success(request, f"✓ {msg}")
        return redirect('portal:planning')

    context = {
        'item_name': str(session),
        'item_type': 'Créneau de cours / حصة دراسية',
        'cancel_url': '/planning/',
    }
    return render(request, 'portal/confirm_delete.html', context)


def register_view(request):
    """
    Public family registration portal.
    Parents can self-register their family and one or more children.
    """
    import re
    import datetime
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    error_msg = None

    if request.method == 'POST':
        from django.core.cache import cache
        if request.POST.get('website_url', '').strip():
            return render(request, 'portal/register.html', {
                'error_msg': "Soumission invalide." if lang == 'fr' else "إرسال غير صالح.",
                'CURRENT_LANG': lang,
            }, status=400)

        reg_ip = _get_client_ip(request)
        reg_key = f"gca_reg_ip:{reg_ip}"
        reg_count = int(cache.get(reg_key) or 0)
        if reg_count >= 10:
            return render(request, 'portal/register.html', {
                'error_msg': (
                    "Trop d'inscriptions depuis cette adresse. Veuillez réessayer plus tard."
                    if lang == 'fr' else
                    "تم تجاوز عدد التسجيلات المسموح به. يرجى المحاولة لاحقاً."
                ),
                'CURRENT_LANG': lang,
            }, status=429)
        cache.set(reg_key, reg_count + 1, 3600)

        parent_name_fr = request.POST.get('parent_name_fr', '').strip()
        parent_name_ar = request.POST.get('parent_name_ar', '').strip()
        parent_phone = request.POST.get('parent_phone', '').strip()
        parent_email = request.POST.get('parent_email', '').strip()
        parent_address = request.POST.get('parent_address', '').strip()

        # Nettoyage
        parent_name_fr = re.sub(r'[\u064B-\u0652\u0670]', '', parent_name_fr)
        parent_name_fr = re.sub(r'\s+', ' ', parent_name_fr).strip()
        parent_name_ar = re.sub(r'\s+', ' ', parent_name_ar).strip()

        # 1. Validation des champs obligatoires du tuteur
        clean_phone_digits = re.sub(r'[^0-9]', '', parent_phone)
        if not parent_name_fr or not parent_name_ar or not parent_phone:
            error_msg = (
                "Veuillez renseigner le nom complet du tuteur (FR et AR) ainsi que le numéro de téléphone."
                if lang == 'fr' else
                "يرجى ملء الاسم الكامل لولي الأمر (بالعربية والفرنسية) ورقم الهاتف الإلزامي."
            )
        elif len(clean_phone_digits) < 9:
            error_msg = (
                "Le numéro de téléphone WhatsApp doit comporter au moins 9 à 10 chiffres valides (ex: 06 61 23 45 67)."
                if lang == 'fr' else
                "يرجى إدخال رقم هاتف واتساب صحيح مكون من 9 إلى 10 أرقام على الأقل (مثال: 0661112233)."
            )
        else:
            # 2. Validation des enfants
            children_names_fr = request.POST.getlist('child_name_fr[]')
            children_names_ar = request.POST.getlist('child_name_ar[]')
            children_birth_dates = request.POST.getlist('child_birth_date[]')
            children_schools = request.POST.getlist('child_school[]')
            children_grades = request.POST.getlist('child_grade_level[]')

            valid_children = []
            for i in range(len(children_names_fr)):
                cfr = children_names_fr[i].strip() if i < len(children_names_fr) else ''
                car = children_names_ar[i].strip() if i < len(children_names_ar) else ''
                cbd = children_birth_dates[i].strip() if i < len(children_birth_dates) else ''
                csc = children_schools[i].strip() if i < len(children_schools) else ''
                cgr = children_grades[i].strip() if i < len(children_grades) else ''

                if cfr or car or cbd or csc or cgr:
                    if not cfr or not car or not cbd:
                        error_msg = (
                            "Pour chaque enfant, le nom en français, le nom en arabe et la date de naissance sont obligatoires."
                            if lang == 'fr' else
                            "بالنسبة لكل طفل، الاسم بالفرنسية والاسم بالعربية وتاريخ الازدياد إلزامي."
                        )
                        break
                    valid_children.append({
                        'name_fr': cfr,
                        'name_ar': car,
                        'birth_date': cbd,
                        'school': csc,
                        'grade_level': cgr,
                    })

            if not error_msg and not valid_children:
                error_msg = (
                    "Veuillez inscrire au moins un enfant (fils ou fille)."
                    if lang == 'fr' else
                    "يرجى تسجيل طفل واحد على الأقل (ابن أو ابنة)."
                )

            if not error_msg:
                # 3. Vérifier si un parent avec ce téléphone existe déjà
                clean_phone = re.sub(r'[^0-9+]', '', parent_phone)
                phone_suffix = clean_phone[-9:] if len(clean_phone) >= 9 else clean_phone
                existing_parent = Parent.objects.filter(phone__icontains=phone_suffix).first() if phone_suffix else None

                if existing_parent and normalize_text_for_search(parent_name_fr) != normalize_text_for_search(existing_parent.full_name_fr):
                    error_msg = (
                        "Ce numéro de téléphone est déjà associé à un compte parent. Veuillez vous connecter à votre Espace Parents ou contacter l'administration."
                        if lang == 'fr' else
                        "رقم الهاتف هذا مسجل مسبقاً لدى حساب ولي أمر. يرجى تسجيل الدخول إلى فضاء الأولياء أو التواصل مع الإدارة."
                    )
                else:
                    if existing_parent:
                        parent = existing_parent
                    else:
                        parent = Parent.objects.create(
                            full_name_fr=parent_name_fr,
                            full_name_ar=parent_name_ar,
                            phone=parent_phone,
                            email=parent_email,
                            address=parent_address,
                            preferred_language=lang
                        )

                    # Création automatique du compte Espace Parent si inexistant
                    generated_password = None
                    if not parent.user:
                        from django.utils.crypto import get_random_string
                        clean_name = re.sub(r'[^a-zA-Z0-9]+', '_', parent.full_name_fr.strip().lower()).strip('_')
                        username = f"parent_{clean_name}"[:25]
                        if User.objects.filter(username=username).exists():
                            username = f"{username}_{User.objects.count()}"[:30]

                        generated_password = get_random_string(10, allowed_chars='abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789')
                        user = User.objects.create_user(
                            username=username,
                            email=parent.email or f"{username}@gca.ma",
                            password=generated_password,
                            role="parent",
                            preferred_language=lang
                        )
                        parent.user = user
                        parent.save(update_fields=['user'])

                    # 4. Création des élèves
                    created_students = []
                    for ch in valid_children:
                        parts_fr = ch['name_fr'].split()
                        first_name_fr = parts_fr[0] if parts_fr else ch['name_fr']
                        last_name_fr = " ".join(parts_fr[1:]) if len(parts_fr) > 1 else ""

                        parts_ar = ch['name_ar'].split()
                        first_name_ar = parts_ar[0] if parts_ar else ch['name_ar']
                        last_name_ar = " ".join(parts_ar[1:]) if len(parts_ar) > 1 else ""

                        count = Student.objects.count() + 1
                        reg = f"GCA-2026-{count:03d}"
                        while Student.objects.filter(registration_number=reg).exists():
                            count += 1
                            reg = f"GCA-2026-{count:03d}"

                        try:
                            bdate = datetime.datetime.strptime(ch['birth_date'], '%Y-%m-%d').date()
                        except (ValueError, TypeError):
                            bdate = None

                        # Contrôle anti-doublon d'inscription pour l'enfant
                        existing_st = Student.objects.filter(
                            parent=parent,
                            first_name_fr__iexact=first_name_fr,
                            last_name_fr__iexact=last_name_fr
                        ).first()
                        if not existing_st and bdate:
                            existing_st = Student.objects.filter(
                                parent=parent,
                                birth_date=bdate
                            ).filter(
                                Q(first_name_fr__iexact=first_name_fr) | Q(first_name_ar__iexact=first_name_ar)
                            ).first()

                        if existing_st:
                            updated = False
                            if ch.get('school') and not existing_st.school:
                                existing_st.school = ch['school']
                                updated = True
                            if ch.get('grade_level') and not existing_st.grade_level:
                                existing_st.grade_level = ch['grade_level']
                                updated = True
                            if updated:
                                existing_st.save()
                            created_students.append(existing_st)
                        else:
                            count = Student.objects.count() + 1
                            reg = f"GCA-2026-{count:03d}"
                            while Student.objects.filter(registration_number=reg).exists():
                                count += 1
                                reg = f"GCA-2026-{count:03d}"

                            st = Student.objects.create(
                                registration_number=reg,
                                first_name_fr=first_name_fr,
                                last_name_fr=last_name_fr,
                                first_name_ar=first_name_ar,
                                last_name_ar=last_name_ar,
                                birth_date=bdate,
                                school=ch['school'],
                                grade_level=ch['grade_level'],
                                parent=parent,
                                active=True
                            )
                            created_students.append(st)

                    return render(request, 'portal/register_success.html', {
                        'parent': parent,
                        'students': created_students,
                        'generated_password': generated_password,
                        'CURRENT_LANG': lang,
                    })

    return render(request, 'portal/register.html', {
        'error_msg': error_msg,
        'CURRENT_LANG': lang,
    })


@admin_required
def check_duplicate_payment_ajax_view(request):
    """
    Contrôle automatique et instantané des risques de paiements doublons (AJAX) :
    Vérifie en temps réel lors de la saisie si l'élève a déjà un versement pour la même période,
    ou si la facture est déjà entièrement réglée, ou s'il est exonéré de paiement.
    Renvoie les données complètes pour l'affichage de l'infobulle interactive.
    """
    from datetime import datetime, date
    from django.http import JsonResponse
    from core.i18n import FRENCH_MONTHS, ARABIC_MONTHS

    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    student_id = request.GET.get('student')
    invoice_id = request.GET.get('invoice')
    date_str = request.GET.get('date')

    if not student_id or not str(student_id).isdigit():
        return JsonResponse({'is_duplicate_risk': False, 'existing_payments': []})

    student = Student.objects.filter(id=int(student_id)).first()
    if not student:
        return JsonResponse({'is_duplicate_risk': False, 'existing_payments': []})

    month_param = request.GET.get('period_month')
    year_param = request.GET.get('period_year')

    target_date = date.today()
    if date_str:
        try:
            target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            pass

    target_month = target_date.month
    target_year = target_date.year

    if month_param and str(month_param).isdigit():
        target_month = int(month_param)
        target_year = int(year_param) if year_param and str(year_param).isdigit() else target_date.year
    elif invoice_id and str(invoice_id).isdigit():
        inv = Invoice.objects.filter(id=int(invoice_id)).first()
        if inv:
            target_month = inv.period_month
            target_year = inv.period_year

    # 1. Vérifier si l'élève est officiellement exonéré pour ce mois
    is_exempt, ex_reason = student.is_exempt_for_period(target_month, target_year)

    # 2. Chercher les paiements existants pour ce même mois / facture
    payments_qs = Payment.objects.filter(student=student).select_related('invoice')

    month_payments = payments_qs.filter(
        Q(period_month=target_month, period_year=target_year) |
        Q(period_month__isnull=True, invoice__period_month=target_month, invoice__period_year=target_year)
    ).distinct()

    existing_payments = []
    total_already_paid = Decimal('0.00')

    for p in month_payments.order_by('-payment_date', '-id'):
        total_already_paid += p.amount
        existing_payments.append({
            'id': p.id,
            'receipt_number': p.receipt_number,
            'amount': f"{p.amount:.2f}",
            'payment_date': p.payment_date.strftime('%d/%m/%Y'),
            'payment_method': p.get_method_label(lang),
            'invoice_status': p.invoice.get_status_label(lang) if p.invoice else None,
        })

    month_name_fr = FRENCH_MONTHS.get(target_month, str(target_month)).capitalize()
    month_name_ar = ARABIC_MONTHS.get(target_month, str(target_month))
    period_label_fr = f"{month_name_fr} {target_year}"
    period_label_ar = f"{month_name_ar} {target_year}"

    # Récupérer la facture pour comparer le montant dû
    inv = Invoice.objects.filter(student=student, period_month=target_month, period_year=target_year).first()
    base_fee, discount, final_fee = student.calculate_monthly_fee()
    amount_due = inv.amount_due if inv else final_fee
    balance = max(Decimal('0.00'), amount_due - total_already_paid)

    is_duplicate_risk = (len(existing_payments) > 0) or is_exempt

    # Construction des libellés bilingues
    warning_title_fr = "⚠️ Attention : Risque de Paiement Doublé !"
    warning_title_ar = "⚠️ تنبيه : احتمال تكرار الأداء !"

    if is_exempt:
        status_badge_fr = "Élève Exonéré (0 DH)"
        status_badge_ar = "تلميذ معفى (0 درهم)"
        warning_msg_fr = f"L'élève {student.get_full_name('fr')} est officiellement exonéré(e) de paiement pour {period_label_fr} (Motif : {ex_reason or 'Exonération accordée'}). Aucun montant n'est dû."
        warning_msg_ar = f"التلميذ(ة) {student.get_full_name('ar')} معفى رسمياً من الأداء لشهر {period_label_ar} (السبب : {ex_reason or 'إعفاء رسمي'}). لا يوجد أي مبلغ مستحق."
    elif existing_payments:
        last_pay = existing_payments[0]
        if balance == Decimal('0.00'):
            status_badge_fr = "Cotisation Déjà Réglée à 100%"
            status_badge_ar = "المستحقات مؤداة بالكامل 100%"
            warning_msg_fr = f"Attention : Cet élève a DÉJÀ réglé la totalité de sa cotisation pour {period_label_fr} ({total_already_paid:.2f} DH versés via le reçu #{last_pay['receipt_number']} le {last_pay['payment_date']}). Risque de double encaissement !"
            warning_msg_ar = f"تنبيه : هذا التلميذ أدى بالفعل كامل مستحقات شهر {period_label_ar} ({total_already_paid:.2f} درهم عبر الوصل #{last_pay['receipt_number']} بتاريخ {last_pay['payment_date']}). احتمال تكرار القبض !"
        else:
            status_badge_fr = f"Paiement Partiel Existant (Reste : {balance:.2f} DH)"
            status_badge_ar = f"أداء جزئي سابق (المتبقي : {balance:.2f} درهم)"
            warning_msg_fr = f"Cet élève a déjà un versement partiel enregistré pour {period_label_fr} ({total_already_paid:.2f} DH déjà versés via le reçu #{last_pay['receipt_number']}). Le reliquat restant dû est de {balance:.2f} DH."
            warning_msg_ar = f"هذا التلميذ لديه بالفعل دفعة مسجلة لشهر {period_label_ar} (تم دفع {total_already_paid:.2f} درهم عبر الوصل #{last_pay['receipt_number']}). المبلغ المتبقي المستحق هو {balance:.2f} درهم."
    else:
        status_badge_fr = ""
        status_badge_ar = ""
        warning_msg_fr = ""
        warning_msg_ar = ""

    return JsonResponse({
        'is_duplicate_risk': is_duplicate_risk,
        'is_exempt': is_exempt,
        'exemption_reason': ex_reason if is_exempt else '',
        'has_convention': getattr(student, 'has_convention', False),
        'convention_name': getattr(student, 'convention_name', '') or '',
        'discount_type': getattr(student, 'discount_type', 'custom_fee'),
        'discount_amount': f"{discount:.2f}",
        'base_fee': f"{base_fee:.2f}",
        'final_fee': f"{final_fee:.2f}",
        'period_label_fr': period_label_fr,
        'period_label_ar': period_label_ar,
        'total_already_paid': f"{total_already_paid:.2f}",
        'amount_due': f"{amount_due:.2f}",
        'balance_remaining': f"{balance:.2f}",
        'existing_payments': existing_payments,
        'warning_title_fr': warning_title_fr,
        'warning_title_ar': warning_title_ar,
        'status_badge_fr': status_badge_fr,
        'status_badge_ar': status_badge_ar,
        'warning_msg_fr': warning_msg_fr,
        'warning_msg_ar': warning_msg_ar,
    })


def check_financial_auth(request, entered_code=None):
    """
    Vérifie l'autorisation pour les opérations financières (Paiements) avec protection anti-bruteforce.
    - Code attendu : ADMIN_FINANCIAL_SECURITY_CODE (par défaut '8081')
    - Si la session financière est déjà déverrouillée, l'opération est autorisée immédiatement.
    - Limite à 5 essais erronés puis blocage de 5 minutes.
    """
    import time
    expected_code = str(getattr(settings, 'ADMIN_FINANCIAL_SECURITY_CODE', '8081'))
    session = getattr(request, 'session', None)
    if session is not None and session.get('financial_session_unlocked', False) is True:
        return True, None

    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    now_ts = time.time()
    if session is not None and session.get('fin_lock_until', 0) > now_ts:
        lock_msg = (
            "Trop de tentatives de code financier. Veuillez patienter 5 minutes."
            if lang == 'fr' else
            "محاولات كثيرة خاطئة للرمز المالي. يرجى الانتظار 5 دقائق."
        )
        return False, lock_msg

    code = (entered_code or '').strip()
    if code == expected_code:
        if session is not None:
            session.pop('fin_fail_count', None)
            session.pop('fin_lock_until', None)
            session['financial_session_unlocked'] = True
        return True, None

    if session is not None and code:
        fails = int(session.get('fin_fail_count', 0)) + 1
        session['fin_fail_count'] = fails
        if fails >= _AUTH_MAX_ATTEMPTS:
            session['fin_lock_until'] = now_ts + _AUTH_LOCKOUT_SECONDS
            lock_msg = (
                "Trop de tentatives de code financier. Veuillez patienter 5 minutes."
                if lang == 'fr' else
                "محاولات كثيرة خاطئة للرمز المالي. يرجى الانتظار 5 دقائق."
            )
            return False, lock_msg

    error_msg = (
        "Code d'autorisation incorrect ! Opération non autorisée."
        if lang == 'fr' else
        "الرمز السري المالي غير صحيح ! العملية غير مسموح بها."
    )
    return False, error_msg


@admin_required
def financial_lock_session_view(request):
    """
    Permet à l'administrateur de reverrouiller manuellement la session financière.
    """
    request.session['financial_session_unlocked'] = False
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    msg = (
        "Session financière reverrouillée avec succès."
        if lang == 'fr' else
        "تم قفل الجلسة المالية بنجاح."
    )
    messages.info(request, msg)
    next_target = request.GET.get('next')
    if next_target == 'dashboard':
        return redirect('portal:dashboard')
    if next_target == 'payments':
        return redirect('portal:payments')
    referer = _get_safe_redirect_url(request, request.META.get('HTTP_REFERER'), '')
    if referer and 'lock-session' not in referer:
        return redirect(referer)
    return redirect('portal:payments')


@admin_required
def payment_create_view(request):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    error_msg = None

    if request.method == 'POST':
        form = PaymentForm(request.POST)
        entered_code = request.POST.get('security_code', '').strip()
        authorized, error_msg = check_financial_auth(request, entered_code)
        if authorized:
            if form.is_valid():
                p = form.save(commit=False)
                if not p.payment_date:
                    from datetime import date
                    p.payment_date = date.today()

                is_exemption = form.cleaned_data.get('is_exemption')
                ex_reason = form.cleaned_data.get('exemption_reason', '').strip() or "Exonération accordée"
                apply_discount = form.cleaned_data.get('apply_discount')
                disc_amount = form.cleaned_data.get('discount_amount') or Decimal('0.00')
                conv_name = form.cleaned_data.get('convention_name', '').strip()
                coverage = form.cleaned_data.get('payment_coverage') or 'monthly'

                # Gestion des règlements multi-mois : Année Scolaire Complète (10 mois) ou Trimestre (T1 / T2 / T3)
                if coverage in ('annual', 't1', 't2', 't3'):
                    from datetime import date
                    from finance.models import PaymentExemption

                    req_year = int(form.cleaned_data.get('period_year') or 2026)
                    req_month = int(form.cleaned_data.get('period_month') or 9)
                    acad_start = req_year if req_month >= 9 else (req_year if req_year == 2026 else req_year - 1)

                    if coverage == 'annual':
                        target_periods = [
                            (9, acad_start), (10, acad_start), (11, acad_start), (12, acad_start),
                            (1, acad_start + 1), (2, acad_start + 1), (3, acad_start + 1),
                            (4, acad_start + 1), (5, acad_start + 1), (6, acad_start + 1),
                        ]
                        cov_label = f"Année Scolaire {acad_start}/{acad_start + 1} (Septembre à Juin)"
                    elif coverage == 't1':
                        target_periods = [(9, acad_start), (10, acad_start), (11, acad_start), (12, acad_start)]
                        cov_label = f"Trimestre 1 (Sep–Déc {acad_start})"
                    elif coverage == 't2':
                        target_periods = [(1, acad_start + 1), (2, acad_start + 1), (3, acad_start + 1)]
                        cov_label = f"Trimestre 2 (Jan–Mar {acad_start + 1})"
                    else:
                        target_periods = [(4, acad_start + 1), (5, acad_start + 1), (6, acad_start + 1)]
                        cov_label = f"Trimestre 3 (Avr–Juin {acad_start + 1})"

                    if apply_discount and disc_amount > Decimal('0.00') and conv_name:
                        p.student.has_convention = True
                        p.student.convention_name = conv_name
                        p.student.discount_type = 'fixed_discount'
                        p.student.discount_value = disc_amount
                        p.student.save()

                    base_fee, default_disc, final_fee = p.student.calculate_monthly_fee()
                    if apply_discount and disc_amount > Decimal('0.00'):
                        final_fee = max(Decimal('0.00'), base_fee - disc_amount)

                    grp = p.student.groups.first()

                    if is_exemption:
                        for m, y in target_periods:
                            PaymentExemption.objects.update_or_create(
                                student=p.student,
                                period_month=m,
                                period_year=y,
                                defaults={'reason': ex_reason},
                            )
                            inv = Invoice.objects.filter(student=p.student, period_month=m, period_year=y).first()
                            if not inv and grp:
                                inv = Invoice.objects.create(
                                    student=p.student,
                                    group=grp,
                                    period_month=m,
                                    period_year=y,
                                    original_amount=base_fee,
                                    discount_amount=base_fee,
                                    amount_due=Decimal('0.00'),
                                    amount_paid=Decimal('0.00'),
                                    status='exempt',
                                    is_exempt=True,
                                    exemption_reason=ex_reason,
                                    due_date=date(y, m, 15),
                                )
                            elif inv:
                                inv.is_exempt = True
                                inv.status = 'exempt'
                                inv.original_amount = base_fee
                                inv.discount_amount = base_fee
                                inv.amount_due = Decimal('0.00')
                                inv.exemption_reason = ex_reason
                                inv.save()

                        messages.success(
                            request,
                            f"✓ L'élève {p.student.get_full_name('fr')} a été exonéré(e) sur toute la période : {cov_label} ({len(target_periods)} mois)."
                        )
                        return redirect('portal:payment_add')

                    # Filtrer les mois non encore soldés ni exonérés
                    unpaid_periods = []
                    for m, y in target_periods:
                        inv = Invoice.objects.filter(student=p.student, period_month=m, period_year=y).first()
                        if inv and (inv.status in ('paid', 'exempt') or inv.is_exempt or inv.get_balance() <= Decimal('0.00')):
                            continue
                        unpaid_periods.append((m, y, inv))

                    if not unpaid_periods:
                        error_msg = (
                            f"Contrôle anti-erreur : Tous les mois de la période « {cov_label} » sont DÉJÀ soldés ou exonérés pour {p.student.get_full_name('fr')}."
                        )
                        context = {
                            'form': form,
                            'error_msg': error_msg,
                            'is_financial_session_unlocked': True,
                            'title': get_translation('payments.add', lang=lang),
                        }
                        return render(request, 'portal/payment_form.html', context)

                    entered_amt = p.amount or final_fee or Decimal('300.00')
                    nb_unpaid = len(unpaid_periods)
                    # Si le montant saisi correspond au tarif total multi-mois (> 1.5x tarif mensuel), on le répartit sur les mois restants
                    if final_fee > Decimal('0.00') and entered_amt > final_fee * Decimal('1.5'):
                        per_month_base = (entered_amt / Decimal(nb_unpaid)).quantize(Decimal('0.01'))
                        is_lump_sum = True
                    elif final_fee == Decimal('0.00') and nb_unpaid > 1 and entered_amt >= Decimal('600.00'):
                        per_month_base = (entered_amt / Decimal(nb_unpaid)).quantize(Decimal('0.01'))
                        is_lump_sum = True
                    else:
                        per_month_base = entered_amt
                        is_lump_sum = False

                    created_receipts = []
                    count = Payment.objects.count() + 1

                    for idx_m, (m, y, inv) in enumerate(unpaid_periods):
                        if is_lump_sum and idx_m == nb_unpaid - 1:
                            m_amt = entered_amt - (per_month_base * Decimal(nb_unpaid - 1))
                        else:
                            m_amt = per_month_base

                        if not inv and grp:
                            orig = base_fee if base_fee >= m_amt else m_amt
                            disc_m = max(Decimal('0.00'), orig - m_amt)
                            inv = Invoice.objects.create(
                                student=p.student,
                                group=grp,
                                period_month=m,
                                period_year=y,
                                original_amount=orig,
                                discount_amount=disc_m,
                                amount_due=m_amt,
                                amount_paid=Decimal('0.00'),
                                status='unpaid',
                                due_date=date(y, m, 15),
                            )
                        elif inv:
                            # Ajuster le reste à payer de la facture pour que le mois soit 100% soldé (statut 'paid')
                            target_due = inv.amount_paid + m_amt
                            if inv.original_amount < target_due:
                                inv.original_amount = target_due
                            inv.discount_amount = max(Decimal('0.00'), inv.original_amount - target_due)
                            inv.amount_due = target_due
                            inv.save()

                        rec_no = f"REC-2026-{count:04d}"
                        while Payment.objects.filter(receipt_number=rec_no).exists():
                            count += 1
                            rec_no = f"REC-2026-{count:04d}"

                        note_prefix = f"[{cov_label}]"
                        full_notes = f"{note_prefix} {p.notes}".strip() if p.notes else note_prefix

                        Payment.objects.create(
                            student=p.student,
                            invoice=inv,
                            period_month=m,
                            period_year=y,
                            amount=m_amt,
                            payment_date=p.payment_date,
                            payment_method=p.payment_method,
                            reference=p.reference,
                            notes=full_notes,
                            receipt_number=rec_no,
                            created_by=request.user,
                        )
                        created_receipts.append(rec_no)
                        count += 1

                    messages.success(
                        request,
                        f"✓ Paiement multi-mois enregistré avec succès pour {p.student.get_full_name('fr')} — {cov_label} ({len(created_receipts)} mois soldés : #{created_receipts[0]} à #{created_receipts[-1]})."
                    )
                    return redirect('portal:payment_add')

                # Si une facture est sélectionnée, le mois concerné est OBLIGATOIREMENT celui de la facture
                if p.invoice:
                    p.period_month = p.invoice.period_month
                    p.period_year = p.invoice.period_year
                else:
                    req_month = form.cleaned_data.get('period_month')
                    req_year = form.cleaned_data.get('period_year')
                    if req_month:
                        p.period_month = int(req_month)
                    else:
                        p.period_month = p.payment_date.month if p.payment_date else date.today().month

                    if req_year:
                        p.period_year = int(req_year)
                    else:
                        p.period_year = p.payment_date.year if p.payment_date else date.today().year

                month = p.period_month
                year = p.period_year

                # Lier ou créer la facture du mois concerné si non spécifiée
                if not p.invoice:
                    from datetime import date
                    inv = Invoice.objects.filter(student=p.student, period_month=month, period_year=year).first()
                    if not inv and p.student.groups.exists():
                        grp = p.student.groups.first()
                        base_fee, disc, final_fee = p.student.calculate_monthly_fee()
                        inv = Invoice.objects.create(
                            student=p.student,
                            group=grp,
                            period_month=month,
                            period_year=year,
                            original_amount=base_fee,
                            discount_amount=disc,
                            amount_due=final_fee,
                            amount_paid=Decimal('0.00'),
                            status='unpaid',
                            due_date=date(year, month, 15)
                        )
                    if inv:
                        p.invoice = inv

                if is_exemption:
                    from finance.models import PaymentExemption
                    PaymentExemption.objects.update_or_create(
                        student=p.student,
                        period_month=month,
                        period_year=year,
                        defaults={'reason': ex_reason}
                    )

                    base_fee, _, _ = p.student.calculate_monthly_fee()
                    if p.invoice:
                        p.invoice.is_exempt = True
                        p.invoice.status = 'exempt'
                        p.invoice.original_amount = base_fee
                        p.invoice.discount_amount = base_fee
                        p.invoice.amount_due = Decimal('0.00')
                        p.invoice.exemption_reason = ex_reason
                        p.invoice.save()

                    msg = (
                        f"✓ L'élève {p.student.get_full_name('fr')} a été enregistré(e) comme exonéré(e) de paiement pour {month}/{year} (0 DH dû)."
                        if lang == 'fr' else
                        f"✓ تم إعفاء التلميذ(ة) {p.student.get_full_name('ar')} من أداء شهر {month}/{year} (0 درهم مستحق)."
                    )
                    messages.success(request, msg)
                    return redirect('portal:payment_add')

                # Si une réduction manuelle / convention a été demandée sur ce paiement
                if apply_discount and disc_amount > Decimal('0.00'):
                    if p.invoice:
                        p.invoice.discount_amount = disc_amount
                        p.invoice.amount_due = max(Decimal('0.00'), p.invoice.original_amount - disc_amount)
                        p.invoice.save()
                        # Si le montant saisi correspond au montant d'origine sans déduction de la remise,
                        # appliquer automatiquement la remise pour que le reçu reflète le tarif net réel !
                        if p.amount == p.invoice.original_amount:
                            p.amount = p.invoice.amount_due
                    else:
                        base_fee, _, _ = p.student.calculate_monthly_fee()
                        if p.amount == base_fee:
                            p.amount = max(Decimal('0.00'), base_fee - disc_amount)

                    if conv_name:
                        p.student.has_convention = True
                        p.student.convention_name = conv_name
                        p.student.discount_type = 'fixed_discount'
                        p.student.discount_value = disc_amount
                        p.student.save()

                # VÉRIFICATION DE CONTRÔLE COMPTABLE ANTI-DOUBLON
                if p.invoice:
                    remaining_balance = p.invoice.get_balance()
                    if remaining_balance <= Decimal('0.00'):
                        existing_p = p.invoice.payments.first()
                        rec_txt = f"(Reçu #{existing_p.receipt_number} de {existing_p.amount} DH)" if existing_p else ""
                        error_msg = (
                            f"Contrôle anti-erreur : La facture de {p.student.get_full_name('fr')} pour le mois {month}/{year} est DÉJÀ soldée à 100% {rec_txt}. L'enregistrement d'un second paiement en double a été bloqué pour protéger vos calculs."
                            if lang == 'fr' else
                            f"مراقبة الحسابات : وصل التلميذ(ة) {p.student.get_full_name('ar')} لشهر {month}/{year} مؤدى مسبقاً بالكامل {rec_txt}. تم حظر تسجيل أداء مكرر لحماية دقة الحسابات."
                        )
                        context = {
                            'form': form,
                            'error_msg': error_msg,
                            'is_financial_session_unlocked': True,
                            'title': get_translation('payments.add', lang=lang),
                        }
                        return render(request, 'portal/payment_form.html', context)

                count = Payment.objects.count() + 1
                rec_no = f"REC-2026-{count:04d}"
                while Payment.objects.filter(receipt_number=rec_no).exists():
                    count += 1
                    rec_no = f"REC-2026-{count:04d}"
                p.receipt_number = rec_no
                p.created_by = request.user
                p.save()

                msg = get_translation('crud.created_success', lang=lang)
                messages.success(request, f"✓ {msg} (#{rec_no}) — Prêt pour le paiement suivant.")
                return redirect('portal:payment_add')
    else:
        import datetime
        initial_data = {'payment_date': datetime.date.today(), 'security_code': ''}
        st_id = request.GET.get('student')
        if st_id:
            initial_data['student'] = st_id
            try:
                st_obj = Student.objects.get(id=st_id)
                if st_obj.has_convention:
                    base_fee, discount, final_fee = st_obj.calculate_monthly_fee()
                    initial_data['apply_discount'] = True
                    initial_data['convention_name'] = st_obj.convention_name
                    initial_data['discount_amount'] = discount
                    if not request.GET.get('amount'):
                        initial_data['amount'] = final_fee
            except (Student.DoesNotExist, ValueError):
                pass

        if request.GET.get('invoice'):
            inv_id = request.GET.get('invoice')
            initial_data['invoice'] = inv_id
            try:
                inv_obj = Invoice.objects.get(id=int(inv_id))
                initial_data['period_month'] = inv_obj.period_month
                initial_data['period_year'] = inv_obj.period_year
            except (Invoice.DoesNotExist, ValueError):
                pass
        if request.GET.get('month'):
            try:
                initial_data['period_month'] = int(request.GET.get('month'))
            except ValueError:
                pass
        if request.GET.get('year'):
            try:
                initial_data['period_year'] = int(request.GET.get('year'))
            except ValueError:
                pass

        if request.GET.get('amount') and 'amount' not in initial_data:
            initial_data['amount'] = request.GET.get('amount')
        form = PaymentForm(initial=initial_data)

    context = {
        'form': form,
        'error_msg': error_msg,
        'is_edit': False,
        'is_financial_session_unlocked': request.session.get('financial_session_unlocked', False) is True,
        'title': "Enregistrer un Paiement / تسجيل أداء جديد",
    }
    return render(request, 'portal/payment_form.html', context)


@admin_required
def payment_edit_view(request, payment_id):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    payment = get_object_or_404(Payment.objects.select_related('student', 'invoice'), id=payment_id)
    error_msg = None

    if request.method == 'POST':
        form = PaymentForm(request.POST, instance=payment)
        entered_code = request.POST.get('security_code', '').strip()
        authorized, error_msg = check_financial_auth(request, entered_code)
        if authorized:
            if form.is_valid():
                old_inv = payment.invoice
                updated_payment = form.save(commit=False)

                req_month = form.cleaned_data.get('period_month')
                req_year = form.cleaned_data.get('period_year')

                # Si l'utilisateur a modifié le mois, l'année ou l'élève alors que l'ancienne facture était encore sélectionnée
                if (
                    old_inv
                    and updated_payment.invoice_id == old_inv.id
                    and (
                        (req_month and int(req_month) != old_inv.period_month)
                        or (req_year and int(req_year) != old_inv.period_year)
                        or (updated_payment.student_id != old_inv.student_id)
                    )
                ):
                    updated_payment.invoice = None

                if updated_payment.invoice:
                    updated_payment.period_month = updated_payment.invoice.period_month
                    updated_payment.period_year = updated_payment.invoice.period_year
                else:
                    if req_month:
                        updated_payment.period_month = int(req_month)
                    if req_year:
                        updated_payment.period_year = int(req_year)

                is_ex = form.cleaned_data.get('is_exemption')
                ex_reason = form.cleaned_data.get('exemption_reason', '').strip()
                apply_disc = form.cleaned_data.get('apply_discount')
                disc_amount = form.cleaned_data.get('discount_amount') or Decimal('0.00')
                conv_name = form.cleaned_data.get('convention_name', '').strip()

                if updated_payment.invoice:
                    if is_ex:
                        updated_payment.invoice.is_exempt = True
                        updated_payment.invoice.exemption_reason = ex_reason or "Exonération accordée"
                        updated_payment.invoice.amount_due = Decimal('0.00')
                        updated_payment.invoice.save()
                    elif apply_disc and disc_amount > Decimal('0.00'):
                        updated_payment.invoice.discount_amount = disc_amount
                        updated_payment.invoice.amount_due = max(Decimal('0.00'), updated_payment.invoice.original_amount - disc_amount)
                        updated_payment.invoice.save()

                if conv_name and not updated_payment.student.has_convention:
                    updated_payment.student.has_convention = True
                    updated_payment.student.convention_name = conv_name
                    updated_payment.student.discount_type = 'fixed_discount'
                    updated_payment.student.discount_value = disc_amount
                    updated_payment.student.save()

                updated_payment.save()
                
                # Recalcul de l'ancienne facture si elle a changé
                if old_inv and old_inv.id != (updated_payment.invoice.id if updated_payment.invoice else None):
                    old_inv.update_totals()

                # Mise à jour de la facture associée si présente
                if updated_payment.invoice:
                    updated_payment.invoice.update_totals()

                msg = (
                    f"✓ Reçu #{updated_payment.receipt_number} modifié avec succès."
                    if lang == 'fr' else
                    f"✓ تم تعديل الوصل #{updated_payment.receipt_number} بنجاح."
                )
                messages.success(request, msg)
                return redirect('portal:payments')
    else:
        form = PaymentForm(instance=payment, initial={'security_code': ''})

    context = {
        'form': form,
        'payment': payment,
        'error_msg': error_msg,
        'is_edit': True,
        'is_financial_session_unlocked': request.session.get('financial_session_unlocked', False) is True,
        'title': f"Modifier Reçu #{payment.receipt_number}",
    }
    return render(request, 'portal/payment_form.html', context)


@admin_required
def payment_delete_view(request, payment_id):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    payment = get_object_or_404(Payment.objects.select_related('student', 'invoice'), id=payment_id)
    error_msg = None

    if request.method == 'POST':
        entered_code = request.POST.get('security_code', '').strip()
        authorized, error_msg = check_financial_auth(request, entered_code)
        if authorized:
            invoice = payment.invoice
            rec_no = payment.receipt_number
            payment.delete()

            if invoice:
                total_paid = invoice.payments.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
                invoice.amount_paid = total_paid
                if invoice.amount_paid >= invoice.amount_due:
                    invoice.status = 'paid'
                elif invoice.amount_paid > Decimal('0.00'):
                    invoice.status = 'partial'
                else:
                    invoice.status = 'unpaid'
                invoice.save()

            msg = (
                f"✓ Le paiement #{rec_no} a été supprimé/annulé avec succès."
                if lang == 'fr' else
                f"✓ تم إلغاء وحذف الأداء #{rec_no} بنجاح."
            )
            messages.success(request, msg)
            return redirect('portal:payments')

    context = {
        'payment': payment,
        'error_msg': error_msg,
        'is_financial_session_unlocked': request.session.get('financial_session_unlocked', False) is True,
        'cancel_url': '/payments/',
    }
    return render(request, 'portal/payment_confirm_delete.html', context)


@admin_required
def whatsapp_reminders_view(request):
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    from datetime import date, datetime
    from academy.whatsapp_reminders import (
        get_daily_sessions_reminders, dispatch_daily_whatsapp_reminders,
        is_day_cancelled, is_schedule_cancelled, cancel_day, restore_day,
        cancel_schedule, restore_schedule, send_whatsapp_via_gateway
    )
    from academy.models import SessionSchedule
    from core.i18n import FRENCH_DAYS, ARABIC_DAYS

    date_param = request.GET.get('date')
    if date_param:
        try:
            target_date = datetime.strptime(date_param, '%Y-%m-%d').date()
        except ValueError:
            target_date = date.today()
    else:
        target_date = date.today()

    has_gateway = bool(getattr(settings, 'WHATSAPP_GATEWAY_URL', '') or getattr(settings, 'WHATSAPP_TOKEN', ''))

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'dispatch_all':
            res = dispatch_daily_whatsapp_reminders(target_date)
            if res.get('day_cancelled'):
                messages.warning(
                    request,
                    "⚠️ Cette journée a été marquée comme annulée. Aucun rappel n'a été envoyé."
                    if lang == 'fr' else
                    "⚠️ تم تحديد هذا اليوم كملغى. لم يتم إرسال أي تذكيرات."
                )
            elif res.get('whatsapp_sent_via_api', 0) > 0:
                msg = (
                    f"✓ {res['whatsapp_sent_via_api']} message(s) WhatsApp envoyé(s) directement via l'API pour le {target_date.strftime('%d/%m/%Y')}."
                    if lang == 'fr' else
                    f"✓ تم إرسال {res['whatsapp_sent_via_api']} رسالة واتساب بنجاح عبر بوابة API ليوم {target_date.strftime('%d/%m/%Y')}."
                )
                messages.success(request, msg)
            else:
                msg = (
                    f"✓ {res['notifications_created']} notification(s) de rappel enregistrée(s) pour le {target_date.strftime('%d/%m/%Y')}."
                    if lang == 'fr' else
                    f"✓ تم تسجيل {res['notifications_created']} إشعار تذكير بنجاح ليوم {target_date.strftime('%d/%m/%Y')}."
                )
                messages.success(request, msg)
            return redirect(f"{request.path}?date={target_date.strftime('%Y-%m-%d')}")

        elif action == 'run_watchdog':
            from academy.whatsapp_watchdog import run_reminders_watchdog_loop
            res = run_reminders_watchdog_loop(target_date)
            w_status = res['waha_initial_health'].get('status', 'OK') if res['waha_initial_health'] else 'OK'
            msg = (
                f"🛡️ Contrôle Watchdog exécuté : {res['newly_sent']} nouveau(x) envoi(s), "
                f"{res['already_delivered']} déjà livré(s), Passerelle WAHA : {w_status}."
                if lang == 'fr' else
                f"🛡️ تم تشغيل المراقبة التلقائية : تم إرسال {res['newly_sent']} رسالة جديدة، "
                f"و {res['already_delivered']} تم تسليمها مسبقاً (حالة الواتساب: {w_status})."
            )
            messages.info(request, msg)
            return redirect(f"{request.path}?date={target_date.strftime('%Y-%m-%d')}")

        elif action == 'cancel_day':
            cancel_day(target_date)
            messages.warning(
                request,
                f"⛔ Toutes les séances du {target_date.strftime('%d/%m/%Y')} sont désormais ANNULÉES. Aucun rappel automatique ne partira ce jour-là."
                if lang == 'fr' else
                f"⛔ تم إلغاء جميع حصص يوم {target_date.strftime('%d/%m/%Y')}. لن يتم إرسال أي تذكير تلقائي في هذا اليوم."
            )
            return redirect(f"{request.path}?date={target_date.strftime('%Y-%m-%d')}")

        elif action == 'restore_day':
            restore_day(target_date)
            messages.success(
                request,
                f"✅ La journée du {target_date.strftime('%d/%m/%Y')} est RÉACTIVÉE. Les rappels partiront normalement à 13h00."
                if lang == 'fr' else
                f"✅ تم إعادة تفعيل يوم {target_date.strftime('%d/%m/%Y')}. سيتم إرسال التذكيرات بشكل طبيعي في الساعة 13:00."
            )
            return redirect(f"{request.path}?date={target_date.strftime('%Y-%m-%d')}")

        elif action == 'cancel_schedule':
            sch_id = request.POST.get('schedule_id')
            if sch_id:
                try:
                    sch = SessionSchedule.objects.get(id=sch_id)
                    cancel_schedule(sch, target_date)
                    messages.warning(
                        request,
                        f"⛔ La séance « {sch.group.name_fr} » ({sch.start_time.strftime('%H:%M')}) est ANNULÉE pour le {target_date.strftime('%d/%m/%Y')}."
                        if lang == 'fr' else
                        f"⛔ تم إلغاء حصة « {sch.group.name_ar} » ليوم {target_date.strftime('%d/%m/%Y')}."
                    )
                except SessionSchedule.DoesNotExist:
                    pass
            return redirect(f"{request.path}?date={target_date.strftime('%Y-%m-%d')}")

        elif action == 'restore_schedule':
            sch_id = request.POST.get('schedule_id')
            if sch_id:
                try:
                    sch = SessionSchedule.objects.get(id=sch_id)
                    restore_schedule(sch, target_date)
                    messages.success(
                        request,
                        f"✅ La séance « {sch.group.name_fr} » est RÉTABLIE pour le {target_date.strftime('%d/%m/%Y')}."
                        if lang == 'fr' else
                        f"✅ تمت استعادة حصة « {sch.group.name_ar} » ليوم {target_date.strftime('%d/%m/%Y')}."
                    )
                except SessionSchedule.DoesNotExist:
                    pass
            return redirect(f"{request.path}?date={target_date.strftime('%Y-%m-%d')}")

        elif action == 'notify_cancellation_all':
            # Send cancellation notification to all parents of cancelled sessions for this day via Gateway
            reminders = get_daily_sessions_reminders(target_date)
            cancelled_items = [r for r in reminders if r.get('is_cancelled')]
            sent_count = 0
            for item in cancelled_items:
                res = send_whatsapp_via_gateway(item['whatsapp_phone'], item['cancellation_text'])
                if res.get('success'):
                    sent_count += 1
            messages.info(
                request,
                f"📢 Avis d'annulation WhatsApp expédié à {sent_count} parent(s)."
                if lang == 'fr' else
                f"📢 تم إرسال إشعار الإلغاء عبر واتساب إلى {sent_count} من أولياء الأمور."
            )
            return redirect(f"{request.path}?date={target_date.strftime('%Y-%m-%d')}")

        elif action == 'retry_failed':
            from academy.models import WhatsAppDispatchLog
            from academy.whatsapp_watchdog import run_reminders_watchdog_loop
            WhatsAppDispatchLog.objects.filter(
                target_date=target_date,
                status='failed',
            ).update(status='retrying', attempt_count=0)
            res = run_reminders_watchdog_loop(target_date)
            w_status = res['waha_initial_health'].get('status', 'OK') if res['waha_initial_health'] else 'OK'
            messages.info(
                request,
                f"♻️ Ré-essai exécuté : {res['newly_sent']} envoyé(s), {res['failed_attempts']} en attente, Passerelle : {w_status}."
                if lang == 'fr' else
                f"♻️ تمت إعادة المحاولة: تم إرسال {res['newly_sent']} رسالة، بوابة الواتساب: {w_status}."
            )
            return redirect(f"{request.path}?date={target_date.strftime('%Y-%m-%d')}")

    reminders = get_daily_sessions_reminders(target_date)
    day_name = ARABIC_DAYS.get(target_date.weekday(), '') if lang == 'ar' else FRENCH_DAYS.get(target_date.weekday(), '')
    day_cancelled = is_day_cancelled(target_date)

    waha_health = None
    if has_gateway:
        try:
            from academy.whatsapp_watchdog import check_waha_health
            waha_health = check_waha_health()
        except Exception:
            waha_health = None

    from academy.models import WhatsAppDispatchLog
    dispatch_logs = list(
        WhatsAppDispatchLog.objects.filter(target_date=target_date)
        .select_related('student', 'parent', 'session_schedule__group')
        .order_by('-updated_at', '-created_at')
    )
    log_sent_count = sum(1 for lg in dispatch_logs if lg.status == 'sent')
    log_retrying_count = sum(1 for lg in dispatch_logs if lg.status in ('retrying', 'pending'))
    log_failed_count = sum(1 for lg in dispatch_logs if lg.status == 'failed')

    context = {
        'target_date': target_date,
        'day_name': day_name,
        'reminders': reminders,
        'total_count': len(reminders),
        'active_count': len([r for r in reminders if not r.get('is_cancelled')]),
        'cancelled_count': len([r for r in reminders if r.get('is_cancelled')]),
        'is_today': target_date == date.today(),
        'has_gateway': has_gateway,
        'waha_health': waha_health,
        'day_cancelled': day_cancelled,
        'dispatch_logs': dispatch_logs,
        'log_sent_count': log_sent_count,
        'log_retrying_count': log_retrying_count,
        'log_failed_count': log_failed_count,
        'log_total_count': len(dispatch_logs),
    }
    return render(request, 'portal/whatsapp_reminders.html', context)


# ==============================================================================
# GESTION INTELLIGENTE DES PRÉSENCES & BADGES QR CODE
# ==============================================================================

@admin_required
def attendance_list_view(request):
    """
    Vue principale de gestion des présences : liste des séances du jour sélectionné
    avec indicateurs d'émargement et accès à la feuille d'appel interactive.
    """
    from datetime import date, datetime
    from academy.whatsapp_reminders import is_day_cancelled, is_schedule_cancelled
    from core.i18n import FRENCH_DAYS, ARABIC_DAYS

    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    date_param = request.GET.get('date')
    if date_param:
        try:
            target_date = datetime.strptime(date_param, '%Y-%m-%d').date()
        except ValueError:
            target_date = date.today()
    else:
        target_date = date.today()

    day_of_week = target_date.weekday()
    schedules = SessionSchedule.objects.filter(day_of_week=day_of_week).select_related(
        'group', 'group__subject', 'room'
    ).order_by('start_time')

    day_cancelled = is_day_cancelled(target_date)
    sessions_data = []

    for sch in schedules:
        total_enrolled = sch.group.students.filter(active=True).count()
        attendances = Attendance.objects.filter(session=sch, date=target_date)
        present_count = attendances.filter(status='present').count()
        absent_count = attendances.filter(status='absent').count()
        late_count = attendances.filter(status='late').count()
        justified_count = attendances.filter(status='justified').count()
        total_marked = attendances.count()

        sch_cancelled = day_cancelled or is_schedule_cancelled(sch, target_date)

        sessions_data.append({
            'schedule': sch,
            'total_enrolled': total_enrolled,
            'present_count': present_count,
            'absent_count': absent_count,
            'late_count': late_count,
            'justified_count': justified_count,
            'total_marked': total_marked,
            'is_completed': total_enrolled > 0 and total_marked >= total_enrolled,
            'is_cancelled': sch_cancelled,
        })

    day_name = ARABIC_DAYS.get(target_date.weekday(), '') if lang == 'ar' else FRENCH_DAYS.get(target_date.weekday(), '')

    context = {
        'target_date': target_date,
        'day_name': day_name,
        'is_today': target_date == date.today(),
        'sessions_data': sessions_data,
        'day_cancelled': day_cancelled,
        'groups': Group.objects.select_related('subject').all(),
    }
    return render(request, 'portal/attendance_list.html', context)


@trainer_or_admin_required
def attendance_sheet_view(request, session_id):
    """
    Feuille d'appel numérique pour une séance et date précises :
    supporte le scan caméra QR Code et le pointage / correction manuelle par clic.
    """
    from datetime import date, datetime
    from academy.whatsapp_reminders import is_day_cancelled, is_schedule_cancelled
    from core.i18n import FRENCH_DAYS, ARABIC_DAYS

    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    schedule = get_object_or_404(
        SessionSchedule.objects.select_related('group', 'group__subject', 'room'),
        id=session_id
    )

    date_param = request.GET.get('date')
    if date_param:
        try:
            target_date = datetime.strptime(date_param, '%Y-%m-%d').date()
        except ValueError:
            target_date = date.today()
    else:
        target_date = date.today()

    students = schedule.group.students.filter(active=True).select_related('parent', 'parent__user').order_by('last_name_fr', 'first_name_fr')

    # Traitement POST d'actions en masse (Tout marquer présent / Réinitialiser)
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'mark_all_present':
            now_t = datetime.now().time()
            for st in students:
                Attendance.objects.update_or_create(
                    student=st, session=schedule, date=target_date,
                    defaults={'status': 'present', 'scanned_at': now_t}
                )
            messages.success(
                request,
                "✓ Tous les élèves de la séance ont été marqués Présents."
                if lang == 'fr' else
                "✓ تم تسجيل جميع تلاميذ الحصة كحاضرين بنجاح."
            )
            return redirect(f"{request.path}?date={target_date.strftime('%Y-%m-%d')}")
        elif action == 'reset_all':
            Attendance.objects.filter(session=schedule, date=target_date).delete()
            messages.info(
                request,
                "✓ La feuille de présence a été réinitialisée."
                if lang == 'fr' else
                "✓ تمت إعادة ضبط ورقة الحضور."
            )
            return redirect(f"{request.path}?date={target_date.strftime('%Y-%m-%d')}")

    # Récupérer les statuts existants
    att_map = {
        att.student_id: att
        for att in Attendance.objects.filter(session=schedule, date=target_date)
    }

    from academy.whatsapp_absence import get_whatsapp_absence_chat_url

    students_data = []
    present_cnt = 0
    absent_cnt = 0
    late_cnt = 0
    justified_cnt = 0
    unnotified_absents_count = 0

    for st in students:
        att = att_map.get(st.id)
        status = att.status if att else None
        if status == 'present':
            present_cnt += 1
        elif status == 'absent':
            absent_cnt += 1
        elif status == 'late':
            late_cnt += 1
        elif status == 'justified':
            justified_cnt += 1

        alert_sent = "Alerte WhatsApp envoyée" in (att.notes or "") if att else False
        if status == 'absent' and not alert_sent:
            unnotified_absents_count += 1

        parent_lang = st.parent.preferred_language if (st.parent and st.parent.preferred_language) else lang
        wa_url = get_whatsapp_absence_chat_url(schedule, st, target_date=target_date, lang=parent_lang) if status == 'absent' else ""

        students_data.append({
            'student': st,
            'attendance': att,
            'status': status,
            'scanned_at': att.scanned_at if att else None,
            'notes': att.notes if att else '',
            'alert_sent': alert_sent,
            'whatsapp_url': wa_url,
        })

    day_name = ARABIC_DAYS.get(target_date.weekday(), '') if lang == 'ar' else FRENCH_DAYS.get(target_date.weekday(), '')
    is_cancelled = is_day_cancelled(target_date) or is_schedule_cancelled(schedule, target_date)

    context = {
        'schedule': schedule,
        'target_date': target_date,
        'day_name': day_name,
        'is_today': target_date == date.today(),
        'students_data': students_data,
        'total_enrolled': len(students),
        'present_cnt': present_cnt,
        'absent_cnt': absent_cnt,
        'late_cnt': late_cnt,
        'justified_cnt': justified_cnt,
        'unmarked_cnt': len(students) - (present_cnt + absent_cnt + late_cnt + justified_cnt),
        'unnotified_absents_count': unnotified_absents_count,
        'is_cancelled': is_cancelled,
    }
    return render(request, 'portal/attendance_sheet.html', context)


@trainer_or_admin_required
@require_POST
def attendance_scan_ajax_view(request, session_id):
    """
    API de pointage direct pour le scanner QR Code et le clic manuel :
    Reçoit un code QR, un matricule ou un ID d'élève, met à jour la présence et renvoie JSON.
    """
    import json
    from datetime import date, datetime

    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    schedule = get_object_or_404(SessionSchedule, id=session_id)

    # Récupérer les données depuis JSON ou POST
    try:
        data = json.loads(request.body.decode('utf-8'))
    except Exception:
        data = request.POST

    code = str(data.get('code', '')).strip()
    status = str(data.get('status', 'present')).strip()
    notes = str(data.get('notes', '')).strip()
    date_str = str(data.get('date', '')).strip()

    if date_str:
        try:
            target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
        except ValueError:
            target_date = date.today()
    else:
        target_date = date.today()

    if not code:
        return JsonResponse({'success': False, 'error': 'Code manquant / رمز مفقود'}, status=400)

    # Normaliser le code (retirer préfixe éventuel GCA:STU:)
    clean_code = code
    if clean_code.upper().startswith('GCA:STU:'):
        clean_code = clean_code[8:].strip()

    # Trouver l'élève par matricule ou id
    student = None
    if clean_code.isdigit():
        student = Student.objects.filter(id=int(clean_code)).first()
    if not student:
        student = Student.objects.filter(registration_number__iexact=clean_code).first()

    if not student:
        return JsonResponse({
            'success': False,
            'error': f"Élève introuvable pour le code « {clean_code} »" if lang == 'fr' else f"لم يتم العثور على التلميذ للرمز « {clean_code} »"
        }, status=404)

    # Vérifier s'il est inscrit dans ce groupe
    in_group = student.groups.filter(id=schedule.group.id).exists()

    # Enregistrement de la présence avec horodatage exact (Axe 3)
    now_dt = datetime.now()
    now_time = now_dt.strftime('%H:%M')
    scanned_at_time = now_dt.time() if status in ('present', 'late') else None

    defaults_dict = {
        'status': status,
        'notes': notes,
    }
    if scanned_at_time:
        defaults_dict['scanned_at'] = scanned_at_time

    att, created = Attendance.objects.update_or_create(
        student=student,
        session=schedule,
        date=target_date,
        defaults=defaults_dict
    )
    status_label = att.get_status_label(lang)
    wa_result = None

    # Déclencher automatiquement la notification WhatsApp de présence au parent
    if status == 'present':
        from academy.whatsapp_absence import send_presence_notification_to_parent
        wa_result = send_presence_notification_to_parent(att)

    wa_sent = bool(wa_result and wa_result.get('success'))
    wa_tag = " (📲 WhatsApp envoyé)" if wa_sent else ""

    msg = (
        f"✓ {student.get_full_name('fr')} pointé : {status_label} à {now_time}{wa_tag}"
        if lang == 'fr' else
        f"✓ تم تسجيل {student.get_full_name('ar')} : {status_label} في {now_time}{wa_tag}"
    )

    return JsonResponse({
        'success': True,
        'student_id': student.id,
        'student_name': student.get_bilingual_full_name(),
        'registration_number': student.registration_number,
        'status': status,
        'status_label': status_label,
        'time': now_time,
        'scanned_at': now_time,
        'in_group': in_group,
        'whatsapp_sent': wa_sent,
        'whatsapp_result': wa_result,
        'message': msg,
    })


@trainer_or_admin_required
def quick_scan_view(request):
    """
    Vue de Scan Rapide Universel :
    Permet de scanner en continu les badges QR Code des élèves.
    Détecte automatiquement la séance de l'élève pour la journée en cours
    ou permet au coach de verrouiller une séance spécifique.
    """
    from datetime import date, datetime
    from core.i18n import FRENCH_DAYS, ARABIC_DAYS
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    today = date.today()
    current_weekday = today.weekday()
    now_time = datetime.now().time()

    # Récupérer toutes les séances du jour
    today_sessions = SessionSchedule.objects.filter(
        day_of_week=current_weekday
    ).select_related('group', 'group__subject', 'room').order_by('start_time')

    # Séance pré-sélectionnée passée en paramètre GET ou séance en cours
    selected_session_id = request.GET.get('session')
    active_session = None
    if selected_session_id:
        try:
            active_session = today_sessions.filter(id=int(selected_session_id)).first()
        except (ValueError, TypeError):
            active_session = None

    if not active_session and today_sessions.exists():
        # Trouver la séance dont l'horaire est le plus proche de maintenant
        for s in today_sessions:
            if s.start_time <= now_time <= s.end_time:
                active_session = s
                break
        if not active_session:
            active_session = today_sessions.first()

    context = {
        'today': today,
        'today_sessions': today_sessions,
        'active_session': active_session,
        'day_name': FRENCH_DAYS.get(current_weekday) if lang != 'ar' else ARABIC_DAYS.get(current_weekday),
    }
    return render(request, 'portal/quick_scan.html', context)


@trainer_or_admin_required
def quick_scan_ajax_view(request):
    """
    Pointage AJAX pour le Scan Rapide Universel :
    Supporte :
    1. Scan avec séance spécifiée
    2. Scan universel avec détection automatique de la séance du jour de l'élève
    """
    import json
    from datetime import date, datetime

    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    today = date.today()

    try:
        data = json.loads(request.body.decode('utf-8'))
    except Exception:
        data = request.POST

    code = str(data.get('code', '')).strip()
    session_id = data.get('session_id')
    status = str(data.get('status', 'present')).strip()
    date_str = str(data.get('date', '')).strip()

    if date_str:
        try:
            target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
        except ValueError:
            target_date = today
    else:
        target_date = today

    if not code:
        return JsonResponse({'success': False, 'error': 'Code manquant / رمز مفقود'}, status=400)

    # Nettoyage du préfixe GCA:STU:
    clean_code = code
    if clean_code.upper().startswith('GCA:STU:'):
        clean_code = clean_code[8:].strip()

    # Recherche de l'élève
    student = None
    if clean_code.isdigit():
        student = Student.objects.filter(id=int(clean_code)).first()
    if not student:
        student = Student.objects.filter(registration_number__iexact=clean_code).first()

    if not student:
        return JsonResponse({
            'success': False,
            'error': f"Élève introuvable pour le code « {clean_code} »" if lang == 'fr' else f"لم يتم العثور على التلميذ للرمز « {clean_code} »"
        }, status=404)

    # Résolution de la séance
    schedule = None
    if session_id and str(session_id) not in ('', 'auto', 'null', 'None'):
        try:
            schedule = SessionSchedule.objects.filter(id=int(session_id)).first()
        except (ValueError, TypeError):
            schedule = None

    if not schedule:
        # Détection intelligente : chercher la séance de l'élève pour le jour concerné
        student_day_schedules = SessionSchedule.objects.filter(
            day_of_week=target_date.weekday(),
            group__students=student
        ).select_related('group', 'room').order_by('start_time')

        if student_day_schedules.exists():
            now_t = datetime.now().time()
            for s in student_day_schedules:
                if s.start_time <= now_t <= s.end_time:
                    schedule = s
                    break
            if not schedule:
                schedule = student_day_schedules.first()
        else:
            today_any = SessionSchedule.objects.filter(day_of_week=target_date.weekday()).first()
            if today_any:
                schedule = today_any
            else:
                student_groups = ", ".join([g.name_fr for g in student.groups.all()]) or "Aucun groupe"
                return JsonResponse({
                    'success': False,
                    'student_name': student.get_bilingual_full_name(),
                    'error': f"⚠️ {student.get_full_name('fr')} n'a aucun cours programmé ce jour ({student_groups})."
                }, status=400)

    # Enregistrement de la présence avec horodatage exact (Axe 3)
    now_dt = datetime.now()
    now_time = now_dt.strftime('%H:%M')
    scanned_at_time = now_dt.time() if status in ('present', 'late') else None

    defaults_dict = {
        'status': status,
    }
    if scanned_at_time:
        defaults_dict['scanned_at'] = scanned_at_time

    in_group = student.groups.filter(id=schedule.group.id).exists()

    att, created = Attendance.objects.update_or_create(
        student=student,
        session=schedule,
        date=target_date,
        defaults=defaults_dict
    )

    status_label = att.get_status_label(lang)

    # Notification WhatsApp de présence si Présent
    wa_result = None
    if status == 'present':
        from academy.whatsapp_absence import send_presence_notification_to_parent
        wa_result = send_presence_notification_to_parent(att)

    wa_sent = bool(wa_result and wa_result.get('success'))
    wa_tag = " (📲 WhatsApp envoyé)" if wa_sent else ""

    grp_label = schedule.group.name_ar if lang == 'ar' else schedule.group.name_fr
    msg = (
        f"✓ {student.get_full_name('fr')} — {grp_label} : {status_label} à {now_time}{wa_tag}"
        if lang == 'fr' else
        f"✓ تم تسجيل {student.get_full_name('ar')} — {grp_label} : {status_label} في {now_time}{wa_tag}"
    )

    return JsonResponse({
        'success': True,
        'student_id': student.id,
        'student_name': student.get_bilingual_full_name(),
        'student_name_fr': student.get_full_name('fr'),
        'student_name_ar': student.get_full_name('ar'),
        'registration_number': student.registration_number,
        'session_id': schedule.id,
        'group_name': schedule.group.name_fr,
        'group_name_ar': schedule.group.name_ar,
        'group_color': schedule.group.get_color(),
        'time_str': f"{schedule.start_time.strftime('%H:%M')} - {schedule.end_time.strftime('%H:%M')}",
        'status': status,
        'status_label': status_label,
        'time': now_time,
        'scanned_at': now_time,
        'in_group': in_group,
        'whatsapp_sent': wa_sent,
        'message': msg,
    })


@trainer_or_admin_required
@require_POST
def attendance_notify_absents_view(request, session_id):
    """
    Déclenche l'envoi groupé des alertes WhatsApp d'absence aux parents des élèves absents.
    """
    from datetime import datetime, date
    from academy.whatsapp_absence import send_bulk_absence_alerts_for_session
    schedule = get_object_or_404(SessionSchedule, id=session_id)

    date_str = request.POST.get('date', request.GET.get('date', ''))
    if date_str:
        try:
            target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
        except ValueError:
            target_date = date.today()
    else:
        target_date = date.today()

    res = send_bulk_absence_alerts_for_session(schedule, target_date=target_date)
    sent_cnt = res['sent_count']
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)

    if sent_cnt > 0:
        msg = (
            f"✓ {sent_cnt} alerte(s) WhatsApp d'absence envoyée(s) avec succès aux parents !"
            if lang == 'fr' else
            f"✓ تم إرسال {sent_cnt} إشعار غياب بنجاح إلى أولياء الأمور عبر واتساب !"
        )
        messages.success(request, msg)
    elif res['skipped_count'] > 0:
        msg = (
            "ℹ️ Tous les parents des élèves absents ont déjà reçu leur alerte pour cette séance."
            if lang == 'fr' else
            "ℹ️ تم إرسال الإشعارات مسبقاً لجميع أولياء أمور التلاميذ الغائبين في هذه الحصة."
        )
        messages.info(request, msg)
    else:
        msg = (
            "Aucun élève absent à notifier pour cette séance."
            if lang == 'fr' else
            "لا يوجد أي تلميذ غائب لإرسال إشعار له في هذه الحصة."
        )
        messages.warning(request, msg)

    return redirect(f"/attendance/{session_id}/?date={target_date.strftime('%Y-%m-%d')}")


@trainer_or_admin_required
@require_POST
def attendance_notify_single_absent_view(request, session_id, student_id):
    """
    Envoie l'alerte WhatsApp d'absence pour un élève spécifique.
    """
    from datetime import datetime, date
    from academy.whatsapp_absence import send_absence_alert_to_parent
    schedule = get_object_or_404(SessionSchedule, id=session_id)
    student = get_object_or_404(Student, id=student_id)

    date_str = request.POST.get('date', request.GET.get('date', ''))
    if date_str:
        try:
            target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
        except ValueError:
            target_date = date.today()
    else:
        target_date = date.today()

    att = Attendance.objects.filter(session=schedule, student=student, date=target_date).first()
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)

    if not att or att.status != 'absent':
        messages.error(request, "Cet élève n'est pas marqué absent." if lang == 'fr' else "التلميذ غير مسجل كغائب.")
        return redirect(f"/attendance/{session_id}/?date={target_date.strftime('%Y-%m-%d')}")

    res = send_absence_alert_to_parent(att, force=True)
    if res.get('success'):
        msg = (
            f"✓ Alerte d'absence envoyée avec succès au parent de {student.get_full_name('fr')} !"
            if lang == 'fr' else
            f"✓ تم إرسال إشعار الغياب بنجاح إلى ولي أمر {student.get_full_name('ar')} !"
        )
        messages.success(request, msg)
    else:
        messages.error(request, f"Erreur : {res.get('error')}")

    return redirect(f"/attendance/{session_id}/?date={target_date.strftime('%Y-%m-%d')}")


@admin_required
def student_card_pdf_view(request, student_id):
    """Téléchargement du badge individuel d'un élève avec son QR Code officiel."""
    from portal.student_card import generate_single_student_card_pdf

    student = get_object_or_404(Student, id=student_id)
    pdf_bytes = generate_single_student_card_pdf(student)

    filename = f"Carte_Etudiant_{student.registration_number}.pdf"
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'inline; filename="{filename}"'
    return response


@admin_required
def students_cards_sheet_pdf_view(request):
    """Téléchargement d'une planche A4 de badges d'élèves avec QR Codes (8 cartes par page).
    Permet d'imprimer :
    - Soit une sélection personnalisée d'élèves choisis (?ids=1,2,3... ou POST selected_students)
    - Soit tous les élèves d'un groupe (?group=ID)
    - Soit tous les élèves actifs de l'académie.
    """
    from portal.student_card import generate_student_cards_sheet_pdf

    ids_raw = request.GET.get('ids')
    post_ids = request.POST.getlist('selected_students') or request.GET.getlist('students')
    group_id = request.GET.get('group')

    selected_ids = []
    if ids_raw:
        selected_ids = [int(x.strip()) for x in ids_raw.split(',') if x.strip().isdigit()]
    elif post_ids:
        selected_ids = [int(x) for x in post_ids if str(x).isdigit()]

    if selected_ids:
        students = list(Student.objects.filter(id__in=selected_ids).order_by('last_name_fr', 'first_name_fr'))
        filename = f"Planche_Cartes_Selection_{len(students)}_Eleves.pdf"
    elif group_id:
        group = get_object_or_404(Group, id=group_id)
        students = list(group.students.filter(active=True).order_by('last_name_fr', 'first_name_fr'))
        filename = f"Planche_Cartes_{group.name_fr.replace(' ', '_')}.pdf"
    else:
        students = list(Student.objects.filter(active=True).order_by('last_name_fr', 'first_name_fr'))
        filename = "Planche_Cartes_Tous_Eleves_GCA.pdf"

    if not students:
        messages.warning(request, "Aucun élève trouvé pour générer les cartes.")
        return redirect('portal:students')

    pdf_bytes = generate_student_cards_sheet_pdf(students)
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'inline; filename="{filename}"'
    return response


def _get_recap_data(request):
    import calendar
    from datetime import date, datetime, timedelta
    from collections import OrderedDict
    from core.i18n import FRENCH_DAYS, ARABIC_DAYS, FRENCH_MONTHS, ARABIC_MONTHS

    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    period = request.GET.get('period', 'week')
    today = date.today()

    # 1. Calcul des dates selon la granularité
    if period == 'day':
        date_str = request.GET.get('date', today.strftime('%Y-%m-%d'))
        try:
            target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
        except ValueError:
            target_date = today
        start_date = target_date
        end_date = target_date
        day_n = ARABIC_DAYS.get(target_date.weekday(), '') if lang == 'ar' else FRENCH_DAYS.get(target_date.weekday(), '')
        period_label = f"{day_n} {target_date.strftime('%d/%m/%Y')}"
    elif period == 'week':
        date_str = request.GET.get('date', today.strftime('%Y-%m-%d'))
        try:
            target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
        except ValueError:
            target_date = today
        start_date = target_date - timedelta(days=target_date.weekday())
        end_date = start_date + timedelta(days=6)
        period_label = (
            f"Semaine du {start_date.strftime('%d/%m')} au {end_date.strftime('%d/%m/%Y')}"
            if lang == 'fr' else
            f"أسبوع من {start_date.strftime('%d/%m')} إلى {end_date.strftime('%d/%m/%Y')}"
        )
    elif period == 'month':
        try:
            month = int(request.GET.get('month', today.month))
            year = int(request.GET.get('year', today.year))
        except (ValueError, TypeError):
            month = today.month
            year = today.year
        start_date = date(year, month, 1)
        last_day = calendar.monthrange(year, month)[1]
        end_date = date(year, month, last_day)
        m_name = ARABIC_MONTHS.get(month, '') if lang == 'ar' else FRENCH_MONTHS.get(month, '')
        period_label = f"{m_name} {year}"
    elif period == 'year':
        try:
            year = int(request.GET.get('year', today.year))
        except (ValueError, TypeError):
            year = today.year
        start_date = date(year, 1, 1)
        end_date = date(year, 12, 31)
        period_label = f"Année {year}" if lang == 'fr' else f"سنة {year}"
    else:
        period = 'week'
        start_date = today - timedelta(days=today.weekday())
        end_date = start_date + timedelta(days=6)
        period_label = f"Semaine du {start_date.strftime('%d/%m')} au {end_date.strftime('%d/%m/%Y')}"

    # 2. Filtres
    subject_id = request.GET.get('subject', '')
    group_id = request.GET.get('group', '')
    status_filter = request.GET.get('status', '')
    q = request.GET.get('q', '').strip()

    qs = Attendance.objects.filter(
        date__gte=start_date,
        date__lte=end_date
    ).select_related(
        'student',
        'student__parent',
        'session',
        'session__group',
        'session__group__subject',
        'session__room'
    ).order_by(
        'session__group__subject__name_fr',
        'session__group__name_fr',
        'date',
        'session__start_time',
        'student__last_name_fr',
        'student__first_name_fr'
    )

    if subject_id:
        qs = qs.filter(session__group__subject_id=subject_id)
    if group_id:
        qs = qs.filter(session__group_id=group_id)
    if status_filter:
        qs = qs.filter(status=status_filter)
    if q:
        qs = qs.filter(
            Q(student__first_name_fr__icontains=q) |
            Q(student__last_name_fr__icontains=q) |
            Q(student__first_name_ar__icontains=q) |
            Q(student__last_name_ar__icontains=q) |
            Q(student__registration_number__icontains=q)
        )

    attendances_list = list(qs)

    # 3. Calculs KPI
    total_records = len(attendances_list)
    present_cnt = sum(1 for a in attendances_list if a.status == 'present')
    absent_cnt = sum(1 for a in attendances_list if a.status == 'absent')
    late_cnt = sum(1 for a in attendances_list if a.status == 'late')
    justified_cnt = sum(1 for a in attendances_list if a.status == 'justified')
    global_rate = round((present_cnt + justified_cnt + late_cnt * 0.5) / total_records * 100, 1) if total_records > 0 else 0

    # 4. Groupement Hiérarchique : Activité > Groupe > Séance (date + horaire)
    subjects_tree = OrderedDict()
    for att in attendances_list:
        grp = att.session.group
        subj = grp.subject if grp else None
        subj_id = subj.id if subj else 0
        subj_name = subj.get_name(lang) if subj else ("Échecs" if lang == 'fr' else "شطرنج")

        if subj_id not in subjects_tree:
            subjects_tree[subj_id] = {
                'subject': subj,
                'name': subj_name,
                'groups': OrderedDict()
            }

        grp_id = grp.id if grp else 0
        grp_name = grp.get_name(lang) if grp else ("Groupe" if lang == 'fr' else "فوج")
        if grp_id not in subjects_tree[subj_id]['groups']:
            subjects_tree[subj_id]['groups'][grp_id] = {
                'group': grp,
                'name': grp_name,
                'color': grp.get_color() if grp else "#0A192F",
                'sessions': OrderedDict()
            }

        sess_key = (att.session_id, att.date)
        if sess_key not in subjects_tree[subj_id]['groups'][grp_id]['sessions']:
            d_name = ARABIC_DAYS.get(att.date.weekday(), '') if lang == 'ar' else FRENCH_DAYS.get(att.date.weekday(), '')
            subjects_tree[subj_id]['groups'][grp_id]['sessions'][sess_key] = {
                'session': att.session,
                'date': att.date,
                'day_name': d_name,
                'trainer_name': att.session.get_trainer_name(lang),
                'room_name': att.session.room.get_name(lang) if att.session.room else '',
                'attendances': [],
                'present': 0,
                'absent': 0,
                'late': 0,
                'justified': 0,
            }

        s_entry = subjects_tree[subj_id]['groups'][grp_id]['sessions'][sess_key]
        s_entry['attendances'].append(att)
        if att.status == 'present':
            s_entry['present'] += 1
        elif att.status == 'absent':
            s_entry['absent'] += 1
        elif att.status == 'late':
            s_entry['late'] += 1
        elif att.status == 'justified':
            s_entry['justified'] += 1

    # 5. Synthèse par élève
    student_stats = {}
    for att in attendances_list:
        st = att.student
        if st.id not in student_stats:
            student_stats[st.id] = {
                'student': st,
                'total': 0,
                'present': 0,
                'absent': 0,
                'late': 0,
                'justified': 0,
            }
        student_stats[st.id]['total'] += 1
        if att.status == 'present':
            student_stats[st.id]['present'] += 1
        elif att.status == 'absent':
            student_stats[st.id]['absent'] += 1
        elif att.status == 'late':
            student_stats[st.id]['late'] += 1
        elif att.status == 'justified':
            student_stats[st.id]['justified'] += 1

    student_summaries = []
    for st_id, s in student_stats.items():
        s_tot = s['total']
        s_rate = round((s['present'] + s['justified'] + s['late'] * 0.5) / s_tot * 100, 1) if s_tot > 0 else 0
        s['rate'] = s_rate
        student_summaries.append(s)
    student_summaries.sort(key=lambda x: (x['student'].last_name_fr, x['student'].first_name_fr))

    total_sessions_count = sum(len(g['sessions']) for subj in subjects_tree.values() for g in subj['groups'].values())

    return {
        'period': period,
        'period_label': period_label,
        'start_date': start_date,
        'end_date': end_date,
        'today': today,
        'subject_id': subject_id,
        'group_id': group_id,
        'status_filter': status_filter,
        'q': q,
        'attendances_list': attendances_list,
        'total_records': total_records,
        'total_sessions_count': total_sessions_count,
        'present_cnt': present_cnt,
        'absent_cnt': absent_cnt,
        'late_cnt': late_cnt,
        'justified_cnt': justified_cnt,
        'global_rate': global_rate,
        'subjects_tree': subjects_tree,
        'student_summaries': student_summaries,
        'all_subjects': Subject.objects.all(),
        'all_groups': Group.objects.select_related('subject').all(),
        'available_years': range(today.year - 2, today.year + 2),
    }


@admin_required
def attendance_recap_view(request):
    """
    Feuille et Registre Récapitulatif Global des Présences :
    Classé par Activité > Groupe > Date & Heure,
    Filtrable par Journée, Semaine, Mois, Année.
    """
    data = _get_recap_data(request)
    return render(request, 'portal/attendance_recap.html', data)


@admin_required
def attendance_recap_excel_view(request):
    """Exportation du registre complet des présences au format Excel (.xlsx)."""
    from portal.excel_attendance import generate_attendance_excel
    from datetime import datetime
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    data = _get_recap_data(request)
    excel_bytes = generate_attendance_excel(
        data['attendances_list'],
        data['student_summaries'],
        data['period_label'],
        lang=lang
    )
    filename = f"Registre_Presences_{data['period']}_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
    response = HttpResponse(
        excel_bytes,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@admin_required
def financial_forecast_view(request):
    """
    Tableau de bord prévisionnel financier et taux de recouvrement du 15 du mois.
    """
    from finance.forecast import get_monthly_financial_forecast
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    month = request.GET.get('month')
    year = request.GET.get('year')

    forecast_data = get_monthly_financial_forecast(month=month, year=year, lang=lang)
    return render(request, 'portal/financial_forecast.html', forecast_data)


def pwa_manifest_view(request):
    """Sert le fichier de configuration PWA Manifest officiel."""
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    manifest_path = os.path.join(base_dir, 'static', 'manifest.webmanifest')
    if not os.path.exists(manifest_path):
        manifest_path = os.path.join(base_dir, 'staticfiles', 'manifest.webmanifest')
    if os.path.exists(manifest_path):
        with open(manifest_path, 'r', encoding='utf-8') as f:
            content = f.read()
    else:
        content = '{}'
    response = HttpResponse(content, content_type='application/manifest+json; charset=utf-8')
    response['Access-Control-Allow-Origin'] = '*'
    response['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return response


def pwa_service_worker_view(request):
    """Sert le service worker PWA avec l'autorisation de portée globale (Scope: /)."""
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sw_path = os.path.join(base_dir, 'static', 'js', 'service-worker.js')
    if not os.path.exists(sw_path):
        sw_path = os.path.join(base_dir, 'staticfiles', 'js', 'service-worker.js')
    if os.path.exists(sw_path):
        with open(sw_path, 'r', encoding='utf-8') as f:
            content = f.read()
    else:
        content = '/* Service Worker fallback */'
    response = HttpResponse(content, content_type='application/javascript; charset=utf-8')
    response['Service-Worker-Allowed'] = '/'
    response['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return response


# ==============================================================================
# CARNET DE SUIVI PÉDAGOGIQUE (SÉANCES RÉALISÉES & ÉTOILES 1-5 + COMMENTAIRES)
# ==============================================================================

def _get_logbook_groups_for_user(user):
    """Retourne les groupes accessibles pour le carnet de suivi (tous pour admin, assignés uniquement pour formateur)."""
    qs = Group.objects.select_related('subject', 'level').order_by('subject__name_fr', 'name_fr')
    if user.is_admin_role() or user.is_superuser:
        return qs
    trainer_name = (user.get_full_name() or user.username or '').strip()
    if trainer_name:
        return qs.filter(
            Q(schedules__trainer_name_fr__icontains=trainer_name) |
            Q(schedules__trainer_name_ar__icontains=trainer_name)
        ).distinct()
    return qs.none()


def _get_logbook_redirect_url(request, group_id):
    """Retourne l'URL de redirection sûre dans /logbook/ ou /logbook/notes/ après une action."""
    next_url = (request.POST.get('next') or request.GET.get('next') or '').strip()
    if next_url.startswith('/logbook'):
        return next_url
    return f"/logbook/?group={group_id}"


def _build_logbook_context(request, eval_limit=50):
    """Construit le contexte partagé pour le Carnet de Suivi et le Carnet de Notes."""
    from academy.models import SessionLog, StudentEvaluation
    groups = _get_logbook_groups_for_user(request.user)

    group_id = request.GET.get('group')
    selected_group = None
    if group_id and group_id.isdigit():
        selected_group = groups.filter(id=int(group_id)).first()
    if not selected_group:
        selected_group = groups.first()

    session_logs = []
    students_rows = []
    recent_evaluations = []
    group_avg_stars = None

    if selected_group:
        session_logs = list(
            SessionLog.objects.filter(group=selected_group)
            .select_related('schedule', 'created_by')
            .order_by('-date', '-created_at')[:30]
        )
        all_group_evals = list(
            StudentEvaluation.objects.filter(group=selected_group)
            .select_related('student', 'session_log', 'created_by')
            .order_by('-date', '-created_at')
        )
        recent_evaluations = all_group_evals[:eval_limit] if eval_limit else all_group_evals
        if all_group_evals:
            group_avg_stars = round(sum(e.stars for e in all_group_evals) / len(all_group_evals), 1)

        group_students = list(
            selected_group.students.filter(active=True).order_by('last_name_fr', 'first_name_fr')
        )
        evals_by_student = {}
        for ev in all_group_evals:
            evals_by_student.setdefault(ev.student_id, []).append(ev)

        for st in group_students:
            st_evals = evals_by_student.get(st.id, [])
            avg_stars = round(sum(e.stars for e in st_evals) / len(st_evals), 1) if st_evals else None
            students_rows.append({
                'student': st,
                'eval_count': len(st_evals),
                'avg_stars': avg_stars,
                'last_eval': st_evals[0] if st_evals else None,
            })

    return {
        'groups': groups,
        'selected_group': selected_group,
        'session_logs': session_logs,
        'students_rows': students_rows,
        'recent_evaluations': recent_evaluations,
        'group_avg_stars': group_avg_stars,
        'today': date.today(),
        'session_type_choices': SessionLog.SESSION_TYPE_CHOICES,
        'eval_type_choices': StudentEvaluation.EVAL_TYPE_CHOICES,
        'default_trainer': request.user.get_full_name() or request.user.username,
    }


@trainer_or_admin_required
def logbook_view(request):
    context = _build_logbook_context(request, eval_limit=50)
    return render(request, 'portal/logbook.html', context)


@trainer_or_admin_required
def logbook_notes_view(request):
    """Interface dédiée uniquement au Carnet de Notes (étoiles 1-5 ★ & commentaires)."""
    context = _build_logbook_context(request, eval_limit=200)
    return render(request, 'portal/logbook_notes.html', context)


@trainer_or_admin_required
@require_POST
def logbook_session_add_view(request):
    from academy.models import SessionLog
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    groups = _get_logbook_groups_for_user(request.user)

    group_id = request.POST.get('group_id')
    group = get_object_or_404(groups, id=group_id)

    topic = (request.POST.get('topic') or '').strip()
    if not topic:
        messages.error(request, "Veuillez saisir le thème / la leçon du jour." if lang == 'fr' else "يرجى إدخال موضوع الحصة.")
        return redirect(f"/logbook/?group={group.id}")

    date_str = request.POST.get('date')
    try:
        log_date = datetime.strptime(date_str, '%Y-%m-%d').date() if date_str else date.today()
    except ValueError:
        log_date = date.today()

    session_type = request.POST.get('session_type', 'normal')
    if session_type not in dict(SessionLog.SESSION_TYPE_CHOICES):
        session_type = 'normal'

    from academy.models import SessionLog, SessionSchedule
    matching_schedule = (
        SessionSchedule.objects.filter(group=group, day_of_week=log_date.weekday())
        .order_by('start_time')
        .first()
    )

    session_log = SessionLog.objects.create(
        group=group,
        schedule=matching_schedule,
        date=log_date,
        session_type=session_type,
        topic=topic,
        content=(request.POST.get('content') or '').strip(),
        homework=(request.POST.get('homework') or '').strip(),
        trainer_name=(request.POST.get('trainer_name') or request.user.get_full_name() or request.user.username).strip(),
        created_by=request.user,
    )

    notify_parents = request.POST.get('notify_parents') == '1'
    if notify_parents:
        import sys
        import threading
        from academy.whatsapp_session_summary import dispatch_session_summary_for_log

        if 'pytest' in sys.modules or 'test' in sys.argv:
            dispatch_session_summary_for_log(session_log, schedule=matching_schedule, delay_seconds=0)
        else:
            def _bg_dispatch(log_id, sch_id):
                from django.db import close_old_connections
                close_old_connections()
                try:
                    lg = SessionLog.objects.select_related('group', 'group__subject', 'schedule').get(id=log_id)
                    sch = SessionSchedule.objects.filter(id=sch_id).first() if sch_id else None
                    dispatch_session_summary_for_log(lg, schedule=sch)
                finally:
                    close_old_connections()

            threading.Thread(
                target=_bg_dispatch,
                args=(session_log.id, matching_schedule.id if matching_schedule else None),
                daemon=True,
            ).start()

    messages.success(
        request,
        f"✓ Séance réalisée enregistrée pour {group.name_fr} ({log_date.strftime('%d/%m/%Y')})"
        + (" — Compte-rendu envoyé aux parents." if notify_parents else ".")
        if lang == 'fr' else
        f"✓ تم تسجيل الحصة المنجزة لمجموعة {group.name_ar}"
        + (" — تم إرسال الملخص لأولياء الأمور." if notify_parents else ".")
    )
    return redirect(f"/logbook/?group={group.id}")


@trainer_or_admin_required
@require_POST
def logbook_session_edit_view(request, log_id):
    from academy.models import SessionLog
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    groups = _get_logbook_groups_for_user(request.user)
    log = get_object_or_404(SessionLog, id=log_id, group__in=groups)

    topic = (request.POST.get('topic') or '').strip()
    if not topic:
        messages.error(request, "Veuillez saisir le thème / la leçon du jour." if lang == 'fr' else "يرجى إدخال موضوع الحصة.")
        return redirect(f"/logbook/?group={log.group_id}")

    date_str = request.POST.get('date')
    try:
        log.date = datetime.strptime(date_str, '%Y-%m-%d').date() if date_str else log.date
    except ValueError:
        pass

    session_type = request.POST.get('session_type', log.session_type)
    if session_type in dict(SessionLog.SESSION_TYPE_CHOICES):
        log.session_type = session_type

    log.topic = topic
    log.content = (request.POST.get('content') or '').strip()
    log.homework = (request.POST.get('homework') or '').strip()
    log.trainer_name = (request.POST.get('trainer_name') or '').strip()
    log.save()

    messages.success(
        request,
        f"✓ Séance mise à jour ({log.date.strftime('%d/%m/%Y')})."
        if lang == 'fr' else
        f"✓ تم تحديث الحصة المنجزة ({log.date.strftime('%d/%m/%Y')})."
    )
    return redirect(f"/logbook/?group={log.group_id}")


@trainer_or_admin_required
@require_POST
def logbook_session_delete_view(request, log_id):
    from academy.models import SessionLog
    groups = _get_logbook_groups_for_user(request.user)
    log = get_object_or_404(SessionLog, id=log_id, group__in=groups)
    grp_id = log.group_id
    log.delete()
    messages.info(request, "✓ Séance supprimée du cahier.")
    return redirect(f"/logbook/?group={grp_id}")


@trainer_or_admin_required
@require_POST
def logbook_evaluations_save_view(request):
    from academy.models import SessionLog, StudentEvaluation
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    groups = _get_logbook_groups_for_user(request.user)

    group_id = request.POST.get('group_id')
    group = get_object_or_404(groups, id=group_id)

    date_str = request.POST.get('date')
    try:
        eval_date = datetime.strptime(date_str, '%Y-%m-%d').date() if date_str else date.today()
    except ValueError:
        eval_date = date.today()

    eval_type = request.POST.get('eval_type', 'session')
    if eval_type not in dict(StudentEvaluation.EVAL_TYPE_CHOICES):
        eval_type = 'session'

    session_log_id = request.POST.get('session_log_id')
    session_log = None
    if session_log_id and session_log_id.isdigit():
        session_log = SessionLog.objects.filter(id=int(session_log_id), group=group).first()

    saved_count = 0
    for st in group.students.filter(active=True):
        stars_raw = request.POST.get(f"stars_{st.id}", "").strip()
        comment_raw = (request.POST.get(f"comment_{st.id}") or "").strip()
        if not stars_raw and not comment_raw:
            continue
        try:
            stars_val = max(1, min(5, int(stars_raw))) if stars_raw else 4
        except ValueError:
            stars_val = 4

        StudentEvaluation.objects.create(
            student=st,
            group=group,
            session_log=session_log,
            date=eval_date,
            eval_type=eval_type,
            stars=stars_val,
            comment=comment_raw,
            created_by=request.user,
        )
        saved_count += 1

    if saved_count > 0:
        messages.success(
            request,
            f"✓ {saved_count} évaluation(s) (étoiles & commentaires) enregistrée(s) pour {group.name_fr}."
            if lang == 'fr' else
            f"✓ تم تسجيل {saved_count} تقييم(ات) لمجموعة {group.name_ar}."
        )
    else:
        messages.warning(
            request,
            "⚠️ Aucune note ou commentaire saisi : sélectionnez des étoiles (1 à 5 ★) pour au moins un élève."
            if lang == 'fr' else
            "⚠️ لم يتم إدخال أي تقييم أو ملاحظة."
        )
    return redirect(_get_logbook_redirect_url(request, group.id))


@trainer_or_admin_required
@require_POST
def logbook_evaluation_edit_view(request, eval_id):
    from academy.models import SessionLog, StudentEvaluation
    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    groups = _get_logbook_groups_for_user(request.user)
    ev = get_object_or_404(StudentEvaluation, id=eval_id, group__in=groups)

    date_str = request.POST.get('date')
    try:
        ev.date = datetime.strptime(date_str, '%Y-%m-%d').date() if date_str else ev.date
    except ValueError:
        pass

    eval_type = request.POST.get('eval_type', ev.eval_type)
    if eval_type in dict(StudentEvaluation.EVAL_TYPE_CHOICES):
        ev.eval_type = eval_type

    session_log_id = (request.POST.get('session_log_id') or '').strip()
    if session_log_id.isdigit():
        ev.session_log = SessionLog.objects.filter(id=int(session_log_id), group=ev.group).first()
    else:
        ev.session_log = None

    stars_raw = (request.POST.get('stars') or '').strip()
    try:
        ev.stars = max(1, min(5, int(stars_raw))) if stars_raw else ev.stars
    except ValueError:
        pass

    ev.comment = (request.POST.get('comment') or '').strip()
    ev.save()

    messages.success(
        request,
        f"✓ Évaluation de {ev.student.get_full_name('fr')} mise à jour."
        if lang == 'fr' else
        f"✓ تم تحديث تقييم {ev.student.get_full_name('ar')}."
    )
    return redirect(_get_logbook_redirect_url(request, ev.group_id))


@trainer_or_admin_required
@require_POST
def logbook_evaluation_delete_view(request, eval_id):
    from academy.models import StudentEvaluation
    groups = _get_logbook_groups_for_user(request.user)
    ev = get_object_or_404(StudentEvaluation, id=eval_id, group__in=groups)
    grp_id = ev.group_id
    ev.delete()
    messages.info(request, "✓ Évaluation supprimée.")
    return redirect(_get_logbook_redirect_url(request, grp_id))


@trainer_or_admin_required
def logbook_export_excel_view(request):
    """Exporte en Excel (.xlsx) la liste des leçons (séances) ou des notes (étoiles & commentaires)."""
    from academy.models import SessionLog, StudentEvaluation
    from portal.excel_logbook import export_logbook_lessons_to_excel, export_logbook_notes_to_excel

    lang = getattr(request, 'LANGUAGE_CODE', DEFAULT_LANGUAGE)
    groups = _get_logbook_groups_for_user(request.user)
    mode = request.GET.get('mode', 'notes')
    group_id = request.GET.get('group')

    selected_group = None
    if group_id and group_id.isdigit():
        selected_group = groups.filter(id=int(group_id)).first()

    if mode == 'lessons':
        qs = SessionLog.objects.filter(group=selected_group) if selected_group else SessionLog.objects.filter(group__in=groups)
        qs = qs.select_related('group', 'group__subject').order_by('-date', '-created_at')
        excel_bytes = export_logbook_lessons_to_excel(qs, group=selected_group, lang=lang)
        filename = f"GCA_Lecons_Seances_{selected_group.id if selected_group else 'Tous'}_{lang}.xlsx"
    else:
        qs = StudentEvaluation.objects.filter(group=selected_group) if selected_group else StudentEvaluation.objects.filter(group__in=groups)
        qs = qs.select_related('student', 'group', 'group__subject', 'session_log').order_by('-date', '-created_at')
        excel_bytes = export_logbook_notes_to_excel(qs, group=selected_group, lang=lang)
        filename = f"GCA_Notes_Etoiles_{selected_group.id if selected_group else 'Tous'}_{lang}.xlsx"

    response = HttpResponse(
        excel_bytes,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response
