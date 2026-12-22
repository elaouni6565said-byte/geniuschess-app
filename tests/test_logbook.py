from datetime import date
import pytest
from django.test import Client
from django.urls import reverse

from academy.models import User, Subject, Group, Parent, Student, SessionLog, StudentEvaluation, SessionSchedule


@pytest.mark.django_db
def test_logbook_sessions_and_star_evaluations_flow():
    admin = User.objects.create_superuser(username="admin_lb", password="pwd", role="admin")
    trainer = User.objects.create_user(username="trainer_lb", password="pwd", role="trainer")
    parent_user = User.objects.create_user(username="parent_lb", password="pwd", role="parent")

    subj = Subject.objects.create(name_fr="Échecs Logbook", name_ar="شطرنج")
    grp = Group.objects.create(name_fr="Échecs N3 LB", name_ar="فوج 3", subject=subj)
    SessionSchedule.objects.create(
        group=grp,
        day_of_week=0,
        start_time="10:00",
        end_time="12:00",
        trainer_name_fr="trainer_lb",
    )
    trainer_unassigned = User.objects.create_user(username="trainer_other", password="pwd", role="trainer")
    parent = Parent.objects.create(user=parent_user, full_name_fr="Parent LB", phone="0600001234")
    st1 = Student.objects.create(registration_number="GCA-LB1", first_name_fr="Adam", last_name_fr="Test", parent=parent, active=True)
    st2 = Student.objects.create(registration_number="GCA-LB2", first_name_fr="Sara", last_name_fr="Test", parent=parent, active=True)
    st1.groups.add(grp)
    st2.groups.add(grp)

    client = Client()

    # 1. Parent n'a pas accès au Carnet de Suivi (visibilité parents désactivée)
    client.force_login(parent_user)
    resp_parent = client.get(reverse("portal:logbook"))
    assert resp_parent.status_code == 302

    # 2. Formateur assigné y a accès, formateur non assigné ne voit aucun groupe
    client.force_login(trainer_unassigned)
    resp_unassigned = client.get(reverse("portal:logbook") + f"?group={grp.id}")
    assert resp_unassigned.status_code == 200
    assert "Adam Test" not in resp_unassigned.content.decode("utf-8")

    client.force_login(trainer)
    resp_trainer = client.get(reverse("portal:logbook") + f"?group={grp.id}")
    assert resp_trainer.status_code == 200
    assert "Adam Test" in resp_trainer.content.decode("utf-8")

    # 3. Enregistrement d'une séance réalisée
    client.force_login(admin)
    resp_add_sess = client.post(
        reverse("portal:logbook_session_add"),
        data={
            "group_id": grp.id,
            "date": "2026-12-17",
            "session_type": "normal",
            "topic": "Finale Roi et Pion",
            "content": "Opposition et règle du carré",
            "homework": "3 exercices sur fiche",
            "trainer_name": "Coach Said",
        },
    )
    assert resp_add_sess.status_code == 302
    log_obj = SessionLog.objects.get(group=grp, topic="Finale Roi et Pion")

    # 4. Saisie groupée d'étoiles (1 à 5 ★) + commentaires
    resp_eval = client.post(
        reverse("portal:logbook_evaluations_save"),
        data={
            "group_id": grp.id,
            "date": "2026-12-17",
            "eval_type": "session",
            "session_log_id": log_obj.id,
            f"stars_{st1.id}": "5",
            f"comment_{st1.id}": "Excellente maîtrise de l'opposition",
            f"stars_{st2.id}": "4",
            f"comment_{st2.id}": "Très bonne participation",
        },
    )
    assert resp_eval.status_code == 302
    assert StudentEvaluation.objects.filter(group=grp).count() == 2

    ev1 = StudentEvaluation.objects.get(student=st1, group=grp)
    assert ev1.stars == 5
    assert ev1.get_stars_display() == "★★★★★"

    # 5. Vérifier l'affichage sur /logbook/
    resp_view = client.get(reverse("portal:logbook") + f"?group={grp.id}")
    html = resp_view.content.decode("utf-8")
    assert "Finale Roi et Pion" in html
    assert "Excellente maîtrise de l&#x27;opposition" in html or "Excellente maîtrise" in html
    assert "5.0 ★" in html or "5,0 ★" in html

    # 5b. Export Excel des leçons et des notes
    import io
    import openpyxl
    resp_exp_lessons = client.get(reverse("portal:logbook_export_excel") + f"?group={grp.id}&mode=lessons")
    assert resp_exp_lessons.status_code == 200
    assert resp_exp_lessons["Content-Type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    wb_l = openpyxl.load_workbook(io.BytesIO(resp_exp_lessons.content))
    txt_l = "\n".join(" ".join(str(c) for c in r if c is not None) for r in wb_l.active.iter_rows(values_only=True))
    assert "Finale Roi et Pion" in txt_l

    resp_exp_notes = client.get(reverse("portal:logbook_export_excel") + f"?group={grp.id}&mode=notes")
    assert resp_exp_notes.status_code == 200
    wb_n = openpyxl.load_workbook(io.BytesIO(resp_exp_notes.content))
    txt_n = "\n".join(" ".join(str(c) for c in r if c is not None) for r in wb_n.active.iter_rows(values_only=True))
    assert "Adam Test" in txt_n
    assert "★★★★★" in txt_n

    # 5c. Modification d'une séance et d'une évaluation
    assert reverse("portal:logbook_session_edit", args=[log_obj.id]) in html
    assert reverse("portal:logbook_evaluation_edit", args=[ev1.id]) in html

    resp_edit_sess = client.post(
        reverse("portal:logbook_session_edit", args=[log_obj.id]),
        data={
            "date": "2026-12-18",
            "session_type": "revision",
            "topic": "Finale Roi et Pion (Révision)",
            "content": "Opposition avancée",
            "homework": "5 exercices",
            "trainer_name": "Coach Said",
        },
    )
    assert resp_edit_sess.status_code == 302
    log_obj.refresh_from_db()
    assert log_obj.topic == "Finale Roi et Pion (Révision)"
    assert log_obj.session_type == "revision"
    assert log_obj.date == date(2026, 12, 18)

    resp_edit_ev = client.post(
        reverse("portal:logbook_evaluation_edit", args=[ev1.id]),
        data={
            "date": "2026-12-18",
            "eval_type": "exercise",
            "session_log_id": log_obj.id,
            "stars": "3",
            "comment": "À consolider sur les finales",
        },
    )
    assert resp_edit_ev.status_code == 302
    ev1.refresh_from_db()
    assert ev1.stars == 3
    assert ev1.eval_type == "exercise"
    assert ev1.comment == "À consolider sur les finales"

    # 6. Suppression évaluation et séance
    resp_del_ev = client.post(reverse("portal:logbook_evaluation_delete", args=[ev1.id]))
    assert resp_del_ev.status_code == 302
    assert not StudentEvaluation.objects.filter(id=ev1.id).exists()

    resp_del_log = client.post(reverse("portal:logbook_session_delete", args=[log_obj.id]))
    assert resp_del_log.status_code == 302
    assert not SessionLog.objects.filter(id=log_obj.id).exists()

    # 7. Page dédiée "Carnet de Notes" seul (/logbook/notes/)
    client.force_login(parent_user)
    assert client.get(reverse("portal:logbook_notes")).status_code == 302

    client.force_login(trainer)
    notes_url = reverse("portal:logbook_notes") + f"?group={grp.id}"
    resp_notes = client.get(notes_url)
    assert resp_notes.status_code == 200
    notes_html = resp_notes.content.decode("utf-8")
    assert "Carnet de Notes" in notes_html
    assert "Sara Test" in notes_html
    assert "Très bonne participation" in notes_html

    # Sauvegarde depuis /logbook/notes/ redirige vers /logbook/notes/
    resp_save_from_notes = client.post(
        reverse("portal:logbook_evaluations_save"),
        data={
            "group_id": grp.id,
            "next": notes_url,
            "date": "2026-12-20",
            "eval_type": "session",
            f"stars_{st1.id}": "5",
            f"comment_{st1.id}": "Note ajoutée depuis page seule",
        },
    )
    assert resp_save_from_notes.status_code == 302
    assert resp_save_from_notes["Location"] == notes_url


@pytest.mark.django_db
def test_session_summary_auto_notification_and_cron_deduplication(monkeypatch):
    from datetime import time as dtime
    from io import StringIO
    from django.core.management import call_command
    from academy.models import Notification, WhatsAppDispatchLog

    admin = User.objects.create_superuser(username="admin_sum", password="pwd", role="admin")
    p_user_fr = User.objects.create_user(username="p_sum_fr", password="pwd", role="parent")
    p_user_ar = User.objects.create_user(username="p_sum_ar", password="pwd", role="parent")

    subj = Subject.objects.create(name_fr="Échecs", name_ar="الشطرنج")
    grp = Group.objects.create(name_fr="Groupe A", name_ar="الفوج أ", subject=subj)
    # 2026-12-22 is a Tuesday (weekday() == 1)
    sch = SessionSchedule.objects.create(
        group=grp,
        day_of_week=1,
        start_time=dtime(16, 0),
        end_time=dtime(18, 0),
        trainer_name_fr="Coach Said",
        trainer_name_ar="المدرب سعيد",
    )

    p_fr = Parent.objects.create(
        user=p_user_fr, full_name_fr="Karim FR", phone="0611223344", preferred_language="fr"
    )
    p_ar = Parent.objects.create(
        user=p_user_ar, full_name_fr="Nadia AR", full_name_ar="نادية", phone="0622334455", preferred_language="ar"
    )
    st1 = Student.objects.create(
        registration_number="GCA-SUM1", first_name_fr="Youssef", last_name_fr="FR", parent=p_fr, active=True
    )
    st2 = Student.objects.create(
        registration_number="GCA-SUM2", first_name_fr="Salma", last_name_fr="AR", first_name_ar="سلمى", last_name_ar="أ", parent=p_ar, active=True
    )
    st1.groups.add(grp)
    st2.groups.add(grp)

    sent_calls = []
    monkeypatch.setattr("academy.whatsapp_session_summary.get_active_whatsapp_provider", lambda: "waha")

    def fake_send(phone, message, **kwargs):
        sent_calls.append((phone, message))
        return {"success": True, "provider": "waha", "sent_to": phone}

    monkeypatch.setattr("academy.whatsapp_session_summary.send_whatsapp_via_gateway", fake_send)

    # 1. Enregistrement depuis le Carnet de Suivi avec notify_parents=1
    client = Client()
    client.force_login(admin)
    resp = client.post(
        reverse("portal:logbook_session_add"),
        data={
            "group_id": grp.id,
            "date": "2026-12-22",
            "session_type": "normal",
            "topic": "Tactique de la fourchette",
            "content": "Double attaque du Cavalier + 4 positions",
            "homework": "2 exercices page 12",
            "trainer_name": "Coach Said",
            "notify_parents": "1",
        },
    )
    assert resp.status_code == 302
    assert len(sent_calls) == 2
    assert any("Séance terminée" in msg and "Tactique de la fourchette" in msg and "2 exercices page 12" in msg for _, msg in sent_calls)
    assert any("انتهت الحصة" in msg and "Tactique de la fourchette" in msg for _, msg in sent_calls)

    assert Notification.objects.filter(notification_type="session_summary").count() == 2
    assert WhatsAppDispatchLog.objects.filter(message_type="session_summary", status="sent", session_schedule=sch).count() == 2

    # 2. Exécution de la commande cron à 18:05 -> aucun doublon ne doit être envoyé
    out = StringIO()
    call_command("send_session_summaries", "--date", "2026-12-22", "--time", "18:05", stdout=out)
    assert len(sent_calls) == 2
    assert Notification.objects.filter(notification_type="session_summary").count() == 2
    assert "1 séance(s) traitée(s)" in out.getvalue()

    # 3. Avant l'heure de fin (17:00 < 18:00), le cron ne traite pas la séance
    out_early = StringIO()
    call_command("send_session_summaries", "--date", "2026-12-22", "--time", "17:00", stdout=out_early)
    assert "0 séance(s) traitée(s)" in out_early.getvalue()
