import re
import urllib.parse
from datetime import date, datetime, time
from django.conf import settings
from django.db import models
from academy.models import SessionSchedule, Student, Parent, Notification, SessionCancellation
from core.i18n import FRENCH_DAYS, ARABIC_DAYS


def format_phone_for_whatsapp(phone):
    """
    Normalizes a Moroccan phone number to international WhatsApp format.
    E.g.: '0661234567' -> '212661234567'
          '+212 661-234567' -> '212661234567'
          '00212661234567' -> '212661234567'
    """
    if not phone:
        return ""
    clean = re.sub(r'[^\d]', '', str(phone).strip())
    if clean.startswith('00212'):
        clean = clean[2:]
    elif clean.startswith('2120') and len(clean) >= 12:
        clean = '212' + clean[4:]
    elif clean.startswith('0'):
        clean = '212' + clean[1:]
    elif not clean.startswith('212') and len(clean) == 9:
        clean = '212' + clean
    return clean


def build_whatsapp_reminder_text(schedule, student, lang="fr", target_date=None):
    """
    Builds the personalized WhatsApp reminder message for a parent.
    Respects the parent's chosen language (FR or AR).
    Includes the exact date of the session and an automated message notice.
    """
    if target_date is None:
        target_date = date.today()

    parent = student.parent
    p_name_fr = parent.full_name_fr if parent else "Parent"
    p_name_ar = parent.full_name_ar if parent else "ولي الأمر"
    st_name_fr = student.get_full_name("fr")
    st_name_ar = student.get_full_name("ar")

    grp_fr = schedule.group.name_fr
    grp_ar = schedule.group.name_ar
    subj_fr = schedule.group.subject.name_fr
    subj_ar = schedule.group.subject.name_ar

    date_formatted = target_date.strftime('%d/%m/%Y')
    time_str = f"{schedule.start_time.strftime('%H:%M')} - {schedule.end_time.strftime('%H:%M')}"
    room_fr = schedule.room.name_fr if schedule.room else "Salle principale"
    room_ar = schedule.room.name_ar if schedule.room else "القاعة الرئيسية"
    coach_fr = schedule.trainer_name_fr or "L'entraîneur de l'Académie"
    coach_ar = schedule.trainer_name_ar or "مدرب الأكاديمية"

    if lang == "ar":
        message = (
            f"السلام عليكم ورحمة الله السيد(ة) {p_name_ar}،\n\n"
            f"♟️ *تذكير بحصة اليوم — أكاديمية جينيوس للشطرنج* :\n"
            f"👤 التلميذ(ة) : *{st_name_ar}*\n"
            f"📚 النشاط : *{subj_ar}* ({grp_ar})\n"
            f"📅 تاريخ الحصة : *{date_formatted}*\n"
            f"🕒 التوقيت : *{time_str}*\n"
            f"🏛️ القاعة : {room_ar}\n"
            f"👨‍🏫 المؤطر(ة) : {coach_ar}\n\n"
            f"يرجى الحرص على الحضور 5 دقائق قبل الموعد. نتمنى لأبنائنا حصة ممتعة ومفيدة ! 🌟\n"
            f"📍 سيدي قاسم / الرباط • الموقع: https://app.geniuschessacademy.ma\n\n"
            f"🤖 _تم إنشاء هذه الرسالة تلقائياً بواسطة منصة أكاديمية جينيوس للشطرنج._"
        )
    else:
        message = (
            f"Bonjour M./Mme {p_name_fr},\n\n"
            f"♟️ *Rappel de Séance — Genius Chess Academy* :\n"
            f"👤 Élève : *{st_name_fr}*\n"
            f"📚 Activité : *{subj_fr}* ({grp_fr})\n"
            f"📅 Date de la séance : *{date_formatted}*\n"
            f"🕒 Horaire : *{time_str}*\n"
            f"🏛️ Salle : {room_fr}\n"
            f"👨‍🏫 Formateur : {coach_fr}\n\n"
            f"Merci de veiller à la ponctualité de votre enfant (5 min avant le cours). Excellente séance ! 🌟\n"
            f"📍 Sidi Kacem / Rabat • Site Web: https://app.geniuschessacademy.ma\n\n"
            f"🤖 _Ce message a été généré automatiquement par la plateforme Genius Chess Academy._"
        )
    return message


def is_day_cancelled(target_date):
    if target_date is None:
        target_date = date.today()
    return SessionCancellation.objects.filter(date=target_date, cancel_all_day=True).exists()


def is_schedule_cancelled(schedule, target_date):
    if target_date is None:
        target_date = date.today()
    if is_day_cancelled(target_date):
        return True
    return SessionCancellation.objects.filter(schedule=schedule, date=target_date).exists()


def cancel_day(target_date, reason=""):
    if target_date is None:
        target_date = date.today()
    obj, _ = SessionCancellation.objects.get_or_create(
        date=target_date,
        cancel_all_day=True,
        defaults={'reason': reason}
    )
    return obj


def restore_day(target_date):
    if target_date is None:
        target_date = date.today()
    SessionCancellation.objects.filter(date=target_date, cancel_all_day=True).delete()


def cancel_schedule(schedule, target_date, reason=""):
    if target_date is None:
        target_date = date.today()
    obj, _ = SessionCancellation.objects.get_or_create(
        schedule=schedule,
        date=target_date,
        cancel_all_day=False,
        defaults={'reason': reason}
    )
    return obj


def restore_schedule(schedule, target_date):
    if target_date is None:
        target_date = date.today()
    SessionCancellation.objects.filter(schedule=schedule, date=target_date).delete()


def build_whatsapp_cancellation_text(schedule, student, lang="fr", reason=""):
    parent = student.parent
    p_name_fr = parent.full_name_fr if parent else "Parent"
    p_name_ar = parent.full_name_ar if parent else "ولي الأمر"
    st_name_fr = student.get_full_name("fr")
    st_name_ar = student.get_full_name("ar")

    grp_fr = schedule.group.name_fr
    grp_ar = schedule.group.name_ar
    subj_fr = schedule.group.subject.name_fr
    subj_ar = schedule.group.subject.name_ar
    time_str = f"{schedule.start_time.strftime('%H:%M')} - {schedule.end_time.strftime('%H:%M')}"

    reason_fr = f"\nMotif : {reason}" if reason else ""
    reason_ar = f"\nالسبب : {reason}" if reason else ""

    if lang == "ar":
        message = (
            f"السلام عليكم ورحمة الله السيد(ة) {p_name_ar}،\n\n"
            f"⚠️ *إشعار بإلغاء الحصة — أكاديمية جينيوس للشطرنج* :\n"
            f"👤 التلميذ(ة) : *{st_name_ar}*\n"
            f"📚 النشاط : *{subj_ar}* ({grp_ar})\n"
            f"🕒 التوقيت : *{time_str}*\n"
            f"{reason_ar}\n"
            f"نحيطكم علماً بأن هذه الحصة قد تم *إلغاؤها استثنائياً* اليوم. نعتذر عن هذا التغيير ونشكركم على حسن تفهمكم. 🙏\n"
            f"📍 سيدي قاسم / الرباط • الموقع: https://app.geniuschessacademy.ma"
        )
    else:
        message = (
            f"Bonjour M./Mme {p_name_fr},\n\n"
            f"⚠️ *Avis d'Annulation de Séance — Genius Chess Academy* :\n"
            f"👤 Élève : *{st_name_fr}*\n"
            f"📚 Activité : *{subj_fr}* ({grp_fr})\n"
            f"🕒 Horaire initial : *{time_str}*\n"
            f"{reason_fr}\n"
            f"Nous vous informons que cette séance est *exceptionnellement annulée* aujourd'hui. Nous vous prions de nous excuser pour ce désagrément et vous remercions de votre compréhension. 🙏\n"
            f"📍 Sidi Kacem / Rabat • Site Web: https://app.geniuschessacademy.ma"
        )
    return message


def get_daily_sessions_reminders(target_date=None):
    """
    Gathers all sessions scheduled for the given target date (defaults to today)
    and prepares reminder packages for each enrolled student and parent.
    Includes cancellation detection.
    """
    if target_date is None:
        target_date = date.today()

    day_of_week = target_date.weekday()
    schedules = SessionSchedule.objects.filter(day_of_week=day_of_week).select_related(
        'group', 'group__subject', 'room'
    ).order_by('start_time')

    day_cancelled = is_day_cancelled(target_date)
    reminders_data = []

    for sch in schedules:
        group = sch.group
        students = group.students.filter(active=True).select_related('parent', 'parent__user')
        sch_cancelled = day_cancelled or is_schedule_cancelled(sch, target_date)

        for st in students:
            parent = st.parent
            if not parent:
                continue

            lang = getattr(parent, 'preferred_language', 'fr') or 'fr'
            phone = parent.phone
            wa_phone = format_phone_for_whatsapp(phone)
            msg_text = build_whatsapp_reminder_text(sch, st, lang=lang, target_date=target_date)
            encoded_msg = urllib.parse.quote(msg_text)
            # WhatsApp Click to Chat URL (standard format wa.me, works seamlessly on Web and Mobile)
            wa_url = f"https://wa.me/{wa_phone}?text={encoded_msg}" if wa_phone else ""

            # Cancellation text & URL
            cancel_msg_text = build_whatsapp_cancellation_text(sch, st, lang=lang)
            encoded_cancel_msg = urllib.parse.quote(cancel_msg_text)
            cancellation_url = f"https://wa.me/{wa_phone}?text={encoded_cancel_msg}" if wa_phone else ""

            notif_time = sch.get_notification_time() if hasattr(sch, 'get_notification_time') else getattr(sch, 'notification_time', None)
            notif_time_str = notif_time.strftime('%H:%M') if notif_time else ""

            reminders_data.append({
                'id': f"{sch.id}_{st.id}",
                'schedule': sch,
                'student': st,
                'parent': parent,
                'target_date': target_date,
                'time_str': f"{sch.start_time.strftime('%H:%M')} - {sch.end_time.strftime('%H:%M')}",
                'notification_time': notif_time_str,
                'notification_time_obj': notif_time,
                'language': lang,
                'phone_raw': phone,
                'whatsapp_phone': wa_phone,
                'message_text': msg_text,
                'whatsapp_url': wa_url,
                'cancellation_text': cancel_msg_text,
                'cancellation_url': cancellation_url,
                'is_cancelled': sch_cancelled,
                'group_color': group.get_color(),
            })

    return reminders_data


def get_active_whatsapp_provider():
    """
    Détermine le fournisseur WhatsApp actif :
    - 'meta' : WhatsApp Business Cloud API officielle (Meta)
    - 'ultramsg' : Passerelle UltraMsg
    - 'waha' : Passerelle WAHA locale
    - 'webhook' : Webhook générique
    """
    provider = getattr(settings, 'WHATSAPP_PROVIDER', 'auto').strip().lower()
    meta_token = getattr(settings, 'WHATSAPP_META_ACCESS_TOKEN', '').strip()
    meta_phone_id = getattr(settings, 'WHATSAPP_META_PHONE_NUMBER_ID', '').strip()
    gateway_url = getattr(settings, 'WHATSAPP_GATEWAY_URL', '').strip()
    token = getattr(settings, 'WHATSAPP_TOKEN', '').strip()
    instance_id = getattr(settings, 'WHATSAPP_INSTANCE_ID', '').strip()

    if provider == 'meta' or (provider == 'auto' and meta_token and meta_phone_id):
        if meta_token and meta_phone_id:
            return 'meta'
    if provider == 'ultramsg' or (provider == 'auto' and ('ultramsg.com' in gateway_url or instance_id)):
        if token and (instance_id or 'ultramsg.com' in gateway_url):
            return 'ultramsg'
    if provider == 'waha' or (provider == 'auto' and (':3000' in gateway_url or 'sendText' in gateway_url or 'waha' in gateway_url)):
        if gateway_url:
            return 'waha'
    if gateway_url:
        return 'webhook'
    return None


def send_whatsapp_via_gateway(phone, message, template_name=None, template_lang=None, template_params=None):
    """
    Sends a WhatsApp message via the configured API Gateway.
    Supports Meta WhatsApp Business Cloud API (official), WAHA, UltraMsg, or generic Webhook.
    """
    import json
    import urllib.request
    import urllib.error

    provider = get_active_whatsapp_provider()
    gateway_url = getattr(settings, 'WHATSAPP_GATEWAY_URL', '').strip()
    token = getattr(settings, 'WHATSAPP_TOKEN', '').strip()
    instance_id = getattr(settings, 'WHATSAPP_INSTANCE_ID', '').strip()
    session_name = getattr(settings, 'WHATSAPP_SESSION_NAME', 'default').strip()

    if not provider:
        return {'success': False, 'error': 'No WhatsApp Gateway configured.'}

    wa_phone = format_phone_for_whatsapp(phone)
    if not wa_phone:
        return {'success': False, 'error': 'Invalid phone number.'}

    try:
        # 0. Meta WhatsApp Business Cloud API (Officiel)
        if provider == 'meta':
            meta_token = getattr(settings, 'WHATSAPP_META_ACCESS_TOKEN', '').strip()
            meta_phone_id = getattr(settings, 'WHATSAPP_META_PHONE_NUMBER_ID', '').strip()
            meta_version = getattr(settings, 'WHATSAPP_META_API_VERSION', 'v21.0').strip() or 'v21.0'
            url = f"https://graph.facebook.com/{meta_version}/{meta_phone_id}/messages"

            if template_name:
                body_dict = {
                    'messaging_product': 'whatsapp',
                    'recipient_type': 'individual',
                    'to': wa_phone,
                    'type': 'template',
                    'template': {
                        'name': template_name,
                        'language': {'code': template_lang or 'fr'},
                    },
                }
                if template_params:
                    body_dict['template']['components'] = [
                        {
                            'type': 'body',
                            'parameters': [{'type': 'text', 'text': str(v)} for v in template_params],
                        }
                    ]
            else:
                body_dict = {
                    'messaging_product': 'whatsapp',
                    'recipient_type': 'individual',
                    'to': wa_phone,
                    'type': 'text',
                    'text': {'preview_url': False, 'body': message},
                }

            payload = json.dumps(body_dict).encode('utf-8')
            headers = {
                'Content-Type': 'application/json',
                'Authorization': f"Bearer {meta_token}",
            }
            req = urllib.request.Request(url, data=payload, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as resp:
                res_data = json.loads(resp.read().decode('utf-8'))
                return {'success': True, 'provider': 'meta', 'response': res_data, 'sent_to': wa_phone}

        # 1. WAHA (WhatsApp HTTP API - local or remote)
        if provider == 'waha':
            url = gateway_url if gateway_url.endswith('/api/sendText') else f"{gateway_url.rstrip('/')}/api/sendText"
            payload = json.dumps({
                'session': session_name or 'default',
                'chatId': f"{wa_phone}@c.us",
                'text': message,
            }).encode('utf-8')
            headers = {
                'Content-Type': 'application/json',
            }
            if token:
                headers['X-Api-Key'] = token
            req = urllib.request.Request(url, data=payload, headers=headers)
            with urllib.request.urlopen(req, timeout=25) as resp:
                res_data = json.loads(resp.read().decode('utf-8'))
                return {'success': True, 'provider': 'waha', 'response': res_data, 'sent_to': wa_phone}

        # 2. UltraMsg
        elif provider == 'ultramsg':
            url = gateway_url if gateway_url else f"https://api.ultramsg.com/{instance_id}/messages/chat"
            payload = urllib.parse.urlencode({
                'token': token,
                'to': f"+{wa_phone}",
                'body': message,
            }).encode('utf-8')
            headers = {
                'Content-Type': 'application/x-www-form-urlencoded',
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko)',
            }
            req = urllib.request.Request(url, data=payload, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                res_data = json.loads(resp.read().decode('utf-8'))
                return {'success': True, 'provider': 'ultramsg', 'response': res_data, 'sent_to': wa_phone}

        # 3. Generic JSON Webhook
        else:
            payload = json.dumps({'phone': wa_phone, 'message': message, 'token': token}).encode('utf-8')
            req = urllib.request.Request(gateway_url, data=payload, headers={'Content-Type': 'application/json'})
            with urllib.request.urlopen(req, timeout=10) as resp:
                return {'success': True, 'provider': 'webhook', 'sent_to': wa_phone}
    except urllib.error.HTTPError as e:
        err_body = ''
        try:
            err_body = e.read().decode('utf-8', errors='ignore')[:300]
        except Exception:
            pass
        return {'success': False, 'error': f'HTTP {e.code} ({e.reason}): {err_body}'.strip()}
    except (urllib.error.URLError, TimeoutError) as e:
        return {'success': False, 'error': f'Gateway unreachable or timeout (25s): {e}'}
    except Exception as e:
        return {'success': False, 'error': str(e)}


def dispatch_daily_whatsapp_reminders(target_date=None, target_time=None):
    """
    Automatic dispatcher executed daily (via cron or admin button).
    If target_time is given (e.g. time(9, 30) or '09:30'), only sessions scheduled to be notified
    at or before target_time will be processed.
    Dispatches in-app notifications to parents and sends WhatsApp messages if API gateway is configured.
    Skips any session or day marked as cancelled by admin.
    """
    if target_date is None:
        target_date = date.today()

    if isinstance(target_time, str):
        try:
            parts = [int(p) for p in target_time.strip().split(':')]
            target_time = time(parts[0], parts[1])
        except Exception:
            target_time = None

    if is_day_cancelled(target_date):
        return {
            'total_reminders': 0,
            'notifications_created': 0,
            'whatsapp_sent_via_api': 0,
            'items': [],
            'date': target_date,
            'day_cancelled': True,
        }

    items = get_daily_sessions_reminders(target_date)
    created_notifs = 0
    wa_sent_via_api = 0

    for item in items:
        # Skip if session is cancelled
        if item.get('is_cancelled'):
            continue

        # If a target_time filter is requested, only notify if the session's notification_time <= target_time
        if target_time is not None:
            sess_notif_time = item.get('notification_time_obj')
            if sess_notif_time and sess_notif_time > target_time:
                continue

        parent = item.get('parent')
        user = parent.user if parent else None
        sch = item['schedule']
        st = item['student']
        time_str = item['time_str']

        title_fr = f"🕒 Rappel Séance du Jour ({time_str})"
        title_ar = f"🕒 تذكير بحصة اليوم ({time_str})"
        
        # Check if notification already created today for this session
        existing = False
        if user:
            existing = Notification.objects.filter(
                recipient=user,
                notification_type='session_reminder',
                created_at__date=target_date,
                message_fr__contains=st.get_full_name('fr')
            ).filter(
                models.Q(message_fr__contains=sch.group.name_fr) | models.Q(title_fr__contains=time_str)
            ).exists()

        # Vérifier si déjà délivré sur WhatsApp via WhatsAppDispatchLog
        wa_already_sent = False
        try:
            from academy.models import WhatsAppDispatchLog
            wa_already_sent = WhatsAppDispatchLog.objects.filter(
                student=st,
                session_schedule=sch,
                target_date=target_date,
                message_type='session_reminder',
                status='sent'
            ).exists()
        except Exception:
            wa_already_sent = False

        if not existing and user:
            msg_fr = build_whatsapp_reminder_text(sch, st, lang='fr', target_date=target_date)
            msg_ar = build_whatsapp_reminder_text(sch, st, lang='ar', target_date=target_date)
            Notification.objects.create(
                recipient=user,
                title_fr=title_fr,
                title_ar=title_ar,
                message_fr=msg_fr,
                message_ar=msg_ar,
                notification_type='session_reminder'
            )
            created_notifs += 1

        # Dispatch via Gateway if configured and phone is available and not yet delivered
        if item.get('whatsapp_phone') and not wa_already_sent:
            import time as pytime
            res_gateway = send_whatsapp_via_gateway(item['whatsapp_phone'], item['message_text'])
            success = res_gateway.get('success', False)
            if success:
                wa_sent_via_api += 1

            try:
                from academy.models import WhatsAppDispatchLog
                from django.utils import timezone
                log_entry, _ = WhatsAppDispatchLog.objects.get_or_create(
                    student=st,
                    session_schedule=sch,
                    target_date=target_date,
                    message_type='session_reminder',
                    defaults={
                        'parent': parent,
                        'phone': item['whatsapp_phone'],
                        'message_text': item['message_text'],
                        'attempt_count': 0
                    }
                )
                log_entry.attempt_count += 1
                if success:
                    log_entry.status = 'sent'
                    log_entry.sent_at = timezone.now()
                    log_entry.last_error = ''
                else:
                    log_entry.status = 'retrying'
                    log_entry.last_error = str(res_gateway.get('error', 'Échec passerelle'))
                log_entry.save()
            except Exception:
                pass

            pytime.sleep(1)

    active_items = [i for i in items if not i.get('is_cancelled')]
    return {
        'total_reminders': len(active_items),
        'notifications_created': created_notifs,
        'whatsapp_sent_via_api': wa_sent_via_api,
        'items': items,
        'date': target_date,
        'day_cancelled': False,
    }
