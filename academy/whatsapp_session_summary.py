import time as pytime
from datetime import date, datetime, time
from django.utils import timezone

from academy.models import (
    Notification,
    SessionLog,
    SessionSchedule,
    WhatsAppDispatchLog,
)
from academy.whatsapp_reminders import (
    format_phone_for_whatsapp,
    get_active_whatsapp_provider,
    is_day_cancelled,
    is_schedule_cancelled,
    send_whatsapp_via_gateway,
)


def build_whatsapp_session_summary_text(session_log, student, schedule=None, lang="fr"):
    """
    Construit le message WhatsApp de fin de séance avec le contenu pédagogique réalisé.
    Respecte la langue préférée du parent (FR ou AR).
    """
    parent = student.parent
    p_name_fr = parent.full_name_fr if parent else "Parent"
    p_name_ar = parent.full_name_ar if parent else "ولي الأمر"
    st_name_fr = student.get_full_name("fr")
    st_name_ar = student.get_full_name("ar")

    group = session_log.group
    grp_fr = group.name_fr if group else "Groupe"
    grp_ar = group.name_ar if group else "الفوج"
    subj_fr = group.subject.name_fr if group and group.subject else "Échecs"
    subj_ar = group.subject.name_ar if group and group.subject else "الشطرنج"

    sch = schedule or session_log.schedule
    time_line_fr = ""
    time_line_ar = ""
    if sch:
        time_str = f"{sch.start_time.strftime('%H:%M')} - {sch.end_time.strftime('%H:%M')}"
        time_line_fr = f"🕒 Horaire : *{time_str}*\n"
        time_line_ar = f"🕒 التوقيت : *{time_str}*\n"

    date_formatted = session_log.date.strftime("%d/%m/%Y")
    coach = (session_log.trainer_name or "").strip()
    if not coach and sch:
        coach = sch.get_trainer_name(lang)
    coach_fr = coach or "Formateur GCA"
    coach_ar = coach or "مدرب الأكاديمية"

    topic = (session_log.topic or "").strip()
    content = (session_log.content or "").strip()
    homework = (session_log.homework or "").strip()

    if lang == "ar":
        details = f"🎯 *موضوع الحصة* : {topic}\n"
        if content:
            details += f"📖 *المحتوى والتمارين المنجزة* :\n{content}\n"
        if homework:
            details += f"🏠 *الواجب المنزلي* : {homework}\n"

        return (
            f"السلام عليكم ورحمة الله السيد(ة) {p_name_ar}،\n\n"
            f"✅ *انتهت الحصة — أكاديمية جينيوس للشطرنج* :\n"
            f"👤 التلميذ(ة) : *{st_name_ar}*\n"
            f"📚 النشاط : *{subj_ar}* ({grp_ar})\n"
            f"📅 التاريخ : *{date_formatted}*\n"
            f"{time_line_ar}"
            f"👨‍🏫 المؤطر(ة) : {coach_ar}\n\n"
            f"{details}\n"
            f"شكراً لثقتكم ومتابعتكم المستمرة ! 🌟\n"
            f"📍 سيدي قاسم / الرباط • الموقع: https://app.geniuschessacademy.ma\n\n"
            f"🤖 _تم إنشاء هذه الرسالة تلقائياً بواسطة منصة أكاديمية جينيوس للشطرنج._"
        )

    details = f"🎯 *Thème réalisé* : {topic}\n"
    if content:
        details += f"📖 *Contenu & exercices* :\n{content}\n"
    if homework:
        details += f"🏠 *Travail à la maison* : {homework}\n"

    return (
        f"Bonjour M./Mme {p_name_fr},\n\n"
        f"✅ *Séance terminée — Genius Chess Academy* :\n"
        f"👤 Élève : *{st_name_fr}*\n"
        f"📚 Activité : *{subj_fr}* ({grp_fr})\n"
        f"📅 Date : *{date_formatted}*\n"
        f"{time_line_fr}"
        f"👨‍🏫 Formateur : {coach_fr}\n\n"
        f"{details}\n"
        f"Merci pour votre confiance et votre suivi ! 🌟\n"
        f"📍 Sidi Kacem / Rabat • Site Web: https://app.geniuschessacademy.ma\n\n"
        f"🤖 _Ce message a été généré automatiquement par la plateforme Genius Chess Academy._"
    )


def _resolve_schedule_for_log(session_log):
    """Retourne le créneau associé à la séance ou le 1er créneau du groupe ce jour-là."""
    if session_log.schedule_id:
        return session_log.schedule
    return (
        SessionSchedule.objects.filter(
            group=session_log.group,
            day_of_week=session_log.date.weekday(),
        )
        .select_related("group", "group__subject")
        .order_by("start_time")
        .first()
    )


def dispatch_session_summary_for_log(session_log, schedule=None, delay_seconds=0.5):
    """
    Envoie le compte-rendu de fin de séance aux parents des élèves actifs du groupe
    (notification interne + WhatsApp via passerelle), avec protection anti-doublon.
    """
    target_date = session_log.date
    sch = schedule or _resolve_schedule_for_log(session_log)

    if is_day_cancelled(target_date):
        return {
            "total_students": 0,
            "notifications_created": 0,
            "whatsapp_sent_via_api": 0,
            "skipped_already_sent": 0,
            "cancelled": True,
        }
    if sch and is_schedule_cancelled(sch, target_date):
        return {
            "total_students": 0,
            "notifications_created": 0,
            "whatsapp_sent_via_api": 0,
            "skipped_already_sent": 0,
            "cancelled": True,
        }

    students = (
        session_log.group.students.filter(active=True)
        .select_related("parent", "parent__user")
        .order_by("last_name_fr", "first_name_fr")
    )

    provider_configured = bool(get_active_whatsapp_provider())
    notifications_created = 0
    whatsapp_sent = 0
    skipped_already_sent = 0

    for st in students:
        parent = st.parent
        if not parent:
            continue

        lang = getattr(parent, "preferred_language", "fr") or "fr"
        msg_fr = build_whatsapp_session_summary_text(session_log, st, schedule=sch, lang="fr")
        msg_ar = build_whatsapp_session_summary_text(session_log, st, schedule=sch, lang="ar")
        msg_pref = msg_ar if lang == "ar" else msg_fr

        # 1. Notification interne dans l'Espace Parent (anti-doublon par élève/date/thème)
        if parent.user:
            notif_exists = Notification.objects.filter(
                recipient=parent.user,
                notification_type="session_summary",
                created_at__date=target_date,
                message_fr__contains=st.get_full_name("fr"),
            ).filter(
                message_fr__contains=session_log.topic
            ).exists()
            if not notif_exists:
                Notification.objects.create(
                    recipient=parent.user,
                    title_fr=f"✅ Séance terminée : {session_log.topic[:150]}",
                    title_ar=f"✅ انتهت الحصة : {session_log.topic[:150]}",
                    message_fr=msg_fr,
                    message_ar=msg_ar,
                    notification_type="session_summary",
                )
                notifications_created += 1

        # 2. Envoi WhatsApp via passerelle + journalisation anti-doublon
        wa_phone = format_phone_for_whatsapp(parent.phone)
        if not wa_phone:
            continue

        already_sent = WhatsAppDispatchLog.objects.filter(
            student=st,
            target_date=target_date,
            message_type="session_summary",
            status="sent",
            session_schedule=sch,
        ).exists()
        if already_sent:
            skipped_already_sent += 1
            continue

        if not provider_configured:
            continue

        res_gateway = send_whatsapp_via_gateway(wa_phone, msg_pref)
        success = res_gateway.get("success", False)
        if success:
            whatsapp_sent += 1

        log_entry, _ = WhatsAppDispatchLog.objects.get_or_create(
            student=st,
            session_schedule=sch,
            target_date=target_date,
            message_type="session_summary",
            defaults={
                "parent": parent,
                "phone": wa_phone,
                "message_text": msg_pref,
                "attempt_count": 0,
            },
        )
        log_entry.attempt_count += 1
        log_entry.message_text = msg_pref
        if success:
            log_entry.status = "sent"
            log_entry.sent_at = timezone.now()
            log_entry.last_error = ""
        else:
            log_entry.status = "retrying"
            log_entry.last_error = str(res_gateway.get("error", "Échec passerelle"))
        log_entry.save()

        if delay_seconds > 0:
            pytime.sleep(delay_seconds)

    return {
        "total_students": students.count(),
        "notifications_created": notifications_created,
        "whatsapp_sent_via_api": whatsapp_sent,
        "skipped_already_sent": skipped_already_sent,
        "cancelled": False,
    }


def dispatch_ended_sessions_summaries(target_date=None, current_time=None, ignore_time=False):
    """
    Exécuté périodiquement par cron : pour chaque créneau du jour dont end_time <= current_time,
    vérifie s'il existe un SessionLog pour ce groupe/date et envoie le compte-rendu aux parents.
    """
    if target_date is None:
        target_date = date.today()

    if isinstance(current_time, str):
        try:
            parts = [int(p) for p in current_time.strip().split(":")]
            current_time = time(parts[0], parts[1])
        except Exception:
            current_time = None

    if current_time is None and not ignore_time:
        current_time = timezone.localtime().time()

    if is_day_cancelled(target_date):
        return {
            "sessions_processed": 0,
            "notifications_created": 0,
            "whatsapp_sent_via_api": 0,
            "date": target_date,
            "day_cancelled": True,
        }

    schedules = (
        SessionSchedule.objects.filter(day_of_week=target_date.weekday())
        .select_related("group", "group__subject")
        .order_by("end_time")
    )

    sessions_processed = 0
    total_notifs = 0
    total_wa = 0

    for sch in schedules:
        if not ignore_time and current_time is not None and sch.end_time > current_time:
            continue
        if is_schedule_cancelled(sch, target_date):
            continue

        session_log = (
            SessionLog.objects.filter(group=sch.group, date=target_date)
            .filter(schedule=sch)
            .order_by("-created_at")
            .first()
        )
        if not session_log:
            session_log = (
                SessionLog.objects.filter(group=sch.group, date=target_date, schedule__isnull=True)
                .order_by("-created_at")
                .first()
            )
        if not session_log:
            continue

        res = dispatch_session_summary_for_log(session_log, schedule=sch)
        sessions_processed += 1
        total_notifs += res["notifications_created"]
        total_wa += res["whatsapp_sent_via_api"]

    return {
        "sessions_processed": sessions_processed,
        "notifications_created": total_notifs,
        "whatsapp_sent_via_api": total_wa,
        "date": target_date,
        "day_cancelled": False,
    }
