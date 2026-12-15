import json
import logging
import os
import subprocess
import tempfile
import time as pytime
import urllib.request
import urllib.error
from datetime import date, datetime, timezone as dt_timezone
from django.conf import settings
from django.utils import timezone
from academy.models import SessionSchedule, Student, Parent, WhatsAppDispatchLog
from academy.whatsapp_reminders import (
    get_daily_sessions_reminders,
    get_active_whatsapp_provider,
    send_whatsapp_via_gateway,
    format_phone_for_whatsapp,
    is_day_cancelled,
)

logger = logging.getLogger('gca.watchdog')
ADMIN_PHONE = getattr(settings, 'ADMIN_WHATSAPP_PHONE', '212606424142')
WATCHDOG_LOCK_FILE = os.path.join(tempfile.gettempdir(), 'gca_whatsapp_watchdog.lock')
WATCHDOG_LOCK_MAX_AGE_SECONDS = 900  # 15 minutes
WAHA_MIN_UPTIME_BEFORE_RESTART_SECONDS = 180  # 3 minutes


def _acquire_watchdog_lock():
    """Empêche deux exécutions simultanées du watchdog (anti-chevauchement cron)."""
    try:
        if os.path.exists(WATCHDOG_LOCK_FILE):
            age = pytime.time() - os.path.getmtime(WATCHDOG_LOCK_FILE)
            if age < WATCHDOG_LOCK_MAX_AGE_SECONDS:
                return False
        with open(WATCHDOG_LOCK_FILE, 'w', encoding='utf-8') as f:
            f.write(f"{os.getpid()} {datetime.now().isoformat()}")
        return True
    except Exception:
        return True


def _release_watchdog_lock():
    try:
        if os.path.exists(WATCHDOG_LOCK_FILE):
            os.remove(WATCHDOG_LOCK_FILE)
    except Exception:
        pass


def _get_waha_container_uptime_seconds():
    """Retourne l'âge (en secondes) du conteneur Docker 'waha' s'il tourne, sinon None."""
    try:
        res = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Running}}|{{.State.StartedAt}}", "waha"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if res.returncode != 0:
            return None
        out = res.stdout.strip()
        if '|' not in out:
            return None
        running_str, started_str = out.split('|', 1)
        if running_str.lower() != 'true':
            return None
        # Format ISO RFC3339Nano ex: 2026-12-13T09:49:10.123456789Z
        clean_ts = started_str.strip().rstrip('Z')
        if '.' in clean_ts:
            head, frac = clean_ts.split('.', 1)
            clean_ts = f"{head}.{frac[:6]}"
        started_dt = datetime.fromisoformat(clean_ts).replace(tzinfo=dt_timezone.utc)
        return max(0.0, (datetime.now(dt_timezone.utc) - started_dt).total_seconds())
    except Exception:
        return None


def check_waha_health():
    """
    Vérifie l'état de santé de la passerelle WhatsApp active (Meta Cloud API, UltraMsg ou WAHA).
    Retourne un dictionnaire avec le statut et les détails.
    """
    provider = get_active_whatsapp_provider()

    if provider == 'meta':
        meta_token = getattr(settings, 'WHATSAPP_META_ACCESS_TOKEN', '').strip()
        meta_phone_id = getattr(settings, 'WHATSAPP_META_PHONE_NUMBER_ID', '').strip()
        meta_version = getattr(settings, 'WHATSAPP_META_API_VERSION', 'v21.0').strip() or 'v21.0'
        check_url = f"https://graph.facebook.com/{meta_version}/{meta_phone_id}?fields=display_phone_number,verified_name,quality_rating"
        req = urllib.request.Request(
            check_url,
            headers={'Authorization': f"Bearer {meta_token}", 'User-Agent': 'GCA-Watchdog/3.0'}
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode('utf-8'))
                disp = data.get('display_phone_number', meta_phone_id)
                vname = data.get('verified_name', 'Meta Cloud')
                return {
                    'healthy': True,
                    'provider': 'meta',
                    'status': 'META_WORKING',
                    'phone': disp,
                    'detail': f"Meta Cloud API connectée ({vname} - {disp})"
                }
        except urllib.error.HTTPError as e:
            return {'healthy': False, 'provider': 'meta', 'status': f"META_HTTP_{e.code}", 'detail': f"Erreur Meta API HTTP {e.code} ({e.reason})"}
        except Exception as e:
            return {'healthy': False, 'provider': 'meta', 'status': 'META_UNREACHABLE', 'detail': str(e)}

    if provider in ('ultramsg', 'webhook'):
        return {
            'healthy': True,
            'provider': provider,
            'status': f"{provider.upper()}_CONFIGURED",
            'detail': f"Passerelle managée {provider} configurée"
        }

    gateway_url = getattr(settings, 'WHATSAPP_GATEWAY_URL', 'http://127.0.0.1:3000/api/sendText')
    token = getattr(settings, 'WHATSAPP_TOKEN', '')
    session_name = getattr(settings, 'WHATSAPP_SESSION_NAME', 'default')

    base_url = gateway_url.split('/api/')[0] if '/api/' in gateway_url else 'http://127.0.0.1:3000'
    check_url = f"{base_url}/api/sessions"

    req = urllib.request.Request(check_url, headers={'User-Agent': 'GCA-Watchdog/3.0'})
    if token:
        req.add_header('X-Api-Key', token)

    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            if isinstance(data, list):
                for sess in data:
                    if sess.get('name') == session_name:
                        st = sess.get('status')
                        me = sess.get('me', {})
                        phone_id = me.get('id', '') if me else ''
                        if st == 'WORKING':
                            return {
                                'healthy': True,
                                'provider': 'waha',
                                'status': 'WORKING',
                                'phone': phone_id,
                                'detail': f"Session {session_name} connectée ({phone_id})"
                            }
                        return {
                            'healthy': False,
                            'provider': 'waha',
                            'status': st or 'UNKNOWN',
                            'phone': phone_id,
                            'detail': f"Session {session_name} en état: {st}"
                        }
            return {'healthy': True, 'provider': 'waha', 'status': 'ONLINE', 'detail': 'Passerelle répond'}
    except urllib.error.HTTPError as e:
        return {'healthy': False, 'provider': 'waha', 'status': f"HTTP_{e.code}", 'detail': f"Erreur HTTP {e.code} ({e.reason})"}
    except (urllib.error.URLError, TimeoutError) as e:
        return {'healthy': False, 'provider': 'waha', 'status': 'UNREACHABLE', 'detail': f"Injoignable: {e}"}
    except Exception as e:
        return {'healthy': False, 'provider': 'waha', 'status': 'ERROR', 'detail': str(e)}


def _try_restart_waha_session():
    """
    Tente de redémarrer uniquement la session WhatsApp via l'API WAHA
    (beaucoup plus rapide que de redémarrer tout le conteneur Docker).
    """
    gateway_url = getattr(settings, 'WHATSAPP_GATEWAY_URL', 'http://127.0.0.1:3000/api/sendText')
    token = getattr(settings, 'WHATSAPP_TOKEN', '')
    session_name = getattr(settings, 'WHATSAPP_SESSION_NAME', 'default') or 'default'
    base_url = gateway_url.split('/api/')[0] if '/api/' in gateway_url else 'http://127.0.0.1:3000'
    start_url = f"{base_url}/api/sessions/{session_name}/start"

    headers = {'Content-Type': 'application/json', 'User-Agent': 'GCA-Watchdog/3.0'}
    if token:
        headers['X-Api-Key'] = token

    try:
        req = urllib.request.Request(start_url, data=b'{}', headers=headers, method='POST')
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status in (200, 201):
                for _ in range(4):
                    pytime.sleep(5)
                    h = check_waha_health()
                    if h.get('healthy'):
                        return h
    except Exception:
        pass
    return None


def repair_waha_service():
    """
    Tente de réparer automatiquement la passerelle WAHA :
    1. Si WAHA répond mais que la session est STOPPED/FAILED, relance la session via l'API.
    2. Sinon, redémarre le conteneur Docker en évitant les redémarrages en boucle (< 3 min).
    """
    if get_active_whatsapp_provider() != 'waha':
        return {'repaired': False, 'detail': 'Réparation Docker ignorée (fournisseur non-WAHA actif).'}

    # Étape 1 : tentative douce via l'API WAHA si le conteneur répond
    soft_health = _try_restart_waha_session()
    if soft_health and soft_health.get('healthy'):
        logger.info("Watchdog : Session WAHA relancée avec succès via API sans redémarrer Docker.")
        return {'repaired': True, 'health': soft_health, 'detail': 'Session WAHA relancée via API.'}

    uptime = _get_waha_container_uptime_seconds()
    if uptime is not None and uptime < WAHA_MIN_UPTIME_BEFORE_RESTART_SECONDS:
        logger.info(f"Watchdog : WAHA démarre depuis {int(uptime)}s (< {WAHA_MIN_UPTIME_BEFORE_RESTART_SECONDS}s), pas de redémarrage.")
        return {
            'repaired': False,
            'detail': f"Conteneur WAHA démarré il y a {int(uptime)}s (< 3 min) : attente de fin de démarrage."
        }

    logger.warning("Watchdog : Détection d'une défaillance WAHA. Tentative de redémarrage automatique...")
    try:
        res = subprocess.run(
            ["docker", "restart", "waha"],
            capture_output=True,
            text=True,
            timeout=45
        )
        if res.returncode == 0:
            logger.info("Watchdog : Conteneur WAHA redémarré. Attente de reconnexion (jusqu'à 60s)...")
            health = {'healthy': False, 'status': 'STARTING'}
            for _ in range(12):
                pytime.sleep(5)
                health = check_waha_health()
                if health['healthy']:
                    logger.info("Watchdog : WAHA réparé et reconnecté avec succès !")
                    return {'repaired': True, 'health': health, 'detail': 'Conteneur WAHA redémarré avec succès.'}
            return {'repaired': False, 'health': health, 'detail': f"Redémarré mais statut: {health.get('status')}"}
        else:
            return {'repaired': False, 'error': res.stderr or 'Code retour non nul'}
    except Exception as e:
        logger.error(f"Watchdog : Erreur lors de la tentative de redémarrage Docker : {e}")
        return {'repaired': False, 'error': str(e)}


def send_admin_sos(message):
    """
    Envoie une notification d'alerte haute priorité sur le WhatsApp de l'administrateur.
    """
    if not ADMIN_PHONE:
        return False
    try:
        sos_text = f"🚨 *ALERTE WATCHDOG — Genius Chess Academy* 🚨\n\n{message}\n\n🕒 {timezone.now().strftime('%d/%m/%Y %H:%M:%S')}"
        res = send_whatsapp_via_gateway(ADMIN_PHONE, sos_text)
        return res.get('success', False)
    except Exception as e:
        logger.error(f"Erreur envoi alerte admin SOS : {e}")
        return False


def run_reminders_watchdog_loop(target_date=None, force_resend=False):
    """
    Boucle de contrôle principale et d'auto-réparation :
    1. Teste et auto-répare la passerelle WAHA si nécessaire.
    2. Parcourt toutes les séances programmées du jour.
    3. Identifie les élèves n'ayant pas encore reçu leur rappel.
    4. Envoie ou ré-essaye (jusqu'à 3 tentatives intelligentes).
    5. Journalise chaque tentative dans WhatsAppDispatchLog.
    6. Alerte l'administrateur par WhatsApp si un parent reste injoignable.
    """
    if target_date is None:
        target_date = date.today()

    report = {
        'target_date': target_date,
        'executed_at': timezone.now(),
        'waha_initial_health': None,
        'waha_repaired': False,
        'aborted_gateway_down': False,
        'skipped_locked': False,
        'total_sessions': 0,
        'total_expected': 0,
        'already_delivered': 0,
        'newly_sent': 0,
        'failed_attempts': 0,
        'permanent_failures': 0,
        'logs_created_or_updated': 0,
        'day_cancelled': False,
        'details': [],
    }

    if not _acquire_watchdog_lock():
        logger.info("Watchdog : Une autre instance est déjà en cours d'exécution. Cycle ignoré.")
        report['skipped_locked'] = True
        return report

    try:
        # 1. Contrôle & Auto-réparation Passerelle
        health = check_waha_health()
        report['waha_initial_health'] = health
        gateway_ready = bool(health.get('healthy'))

        if not gateway_ready:
            repair_res = repair_waha_service()
            report['waha_repaired'] = repair_res.get('repaired', False)
            gateway_ready = report['waha_repaired']
            if not gateway_ready:
                report['aborted_gateway_down'] = True
                logger.warning(
                    "Watchdog : Passerelle WhatsApp indisponible (%s). Envoi différé sans consommer les essais.",
                    health.get('detail'),
                )
                return report

        if is_day_cancelled(target_date):
            report['day_cancelled'] = True
            return report

        # 2. Collecte des rappels prévus aujourd'hui
        items = get_daily_sessions_reminders(target_date)
        report['total_expected'] = len(items)

        use_meta_tpl = (
            get_active_whatsapp_provider() == 'meta'
            and getattr(settings, 'WHATSAPP_META_USE_TEMPLATES', False)
        )

        for it in items:
            if it.get('is_cancelled'):
                continue

            sch = it['schedule']
            st = it['student']
            parent = it['parent']
            wa_phone = it.get('whatsapp_phone')
            msg_text = it['message_text']

            if not wa_phone:
                report['permanent_failures'] += 1
                report['details'].append({
                    'student': st.get_full_name('fr'),
                    'status': 'error_no_phone',
                    'message': 'Pas de numéro de téléphone parent.'
                })
                continue

            # Vérifier l'historique dans WhatsAppDispatchLog
            log, created = WhatsAppDispatchLog.objects.get_or_create(
                student=st,
                session_schedule=sch,
                target_date=target_date,
                message_type='session_reminder',
                defaults={
                    'parent': parent,
                    'phone': wa_phone,
                    'message_text': msg_text,
                    'status': 'pending',
                    'attempt_count': 0
                }
            )

            # Si déjà envoyé avec succès et pas de forçage : on saute (protection anti-doublon absolue)
            if log.status == 'sent' and not force_resend:
                report['already_delivered'] += 1
                continue

            # Si déjà 3 échecs enregistrés : on ne harcèle pas, on alerte l'admin
            if log.attempt_count >= 3 and log.status == 'failed' and not force_resend:
                report['permanent_failures'] += 1
                continue

            # TENTATIVE D'ENVOI VIA PASSERELLE
            log.attempt_count += 1
            if use_meta_tpl:
                lang = it.get('language', 'fr') or 'fr'
                tpl_name = (
                    getattr(settings, 'WHATSAPP_META_TEMPLATE_REMINDER_AR', 'rappel_seance_ar')
                    if lang == 'ar'
                    else getattr(settings, 'WHATSAPP_META_TEMPLATE_REMINDER_FR', 'rappel_seance_fr')
                )
                tpl_params = [
                    st.get_full_name(lang),
                    sch.group.subject.name_ar if lang == 'ar' else sch.group.subject.name_fr,
                    target_date.strftime('%d/%m/%Y'),
                    it['time_str'],
                ]
                res = send_whatsapp_via_gateway(
                    wa_phone,
                    msg_text,
                    template_name=tpl_name,
                    template_lang=lang,
                    template_params=tpl_params,
                )
            else:
                res = send_whatsapp_via_gateway(wa_phone, msg_text)

            if res.get('success'):
                log.status = 'sent'
                log.sent_at = timezone.now()
                log.response_payload = str(res.get('response', 'OK'))
                log.last_error = ''
                log.save()
                report['newly_sent'] += 1
                report['details'].append({
                    'student': st.get_full_name('fr'),
                    'phone': wa_phone,
                    'status': 'success',
                    'attempt': log.attempt_count
                })
            else:
                err = res.get('error', 'Erreur inconnue')
                log.last_error = str(err)
                if log.attempt_count >= 3:
                    log.status = 'failed'
                    report['permanent_failures'] += 1
                    # Envoi alerte SOS à l'admin
                    send_admin_sos(
                        f"Échec définitif du rappel de séance après 3 tentatives :\n"
                        f"👤 Élève : {st.get_full_name('fr')}\n"
                        f"📞 Parent : {parent.full_name_fr} ({wa_phone})\n"
                        f"🕒 Séance : {it['time_str']}\n"
                        f"❌ Erreur : {err}"
                    )
                else:
                    log.status = 'retrying'
                    report['failed_attempts'] += 1

                log.save()
                report['details'].append({
                    'student': st.get_full_name('fr'),
                    'phone': wa_phone,
                    'status': 'failed',
                    'attempt': log.attempt_count,
                    'error': err
                })

            pytime.sleep(2)

        return report
    finally:
        _release_watchdog_lock()
