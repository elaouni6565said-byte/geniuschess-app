import io
from datetime import date, time
from decimal import Decimal
import pytest
from django.test import Client
from django.urls import reverse
from openpyxl import load_workbook

from academy.models import User, Subject, Group, Parent, Student, SessionSchedule, Attendance
from finance.models import Invoice, Payment, PaymentExemption
from portal.excel_annual_matrix import generate_annual_tracking_excel


@pytest.mark.django_db
def test_annual_tracking_excel_structure_and_data():
    # 1. Créer activités, groupes, formateurs
    subj_chess = Subject.objects.create(name_fr="Échecs", name_ar="شطرنج")
    subj_robot = Subject.objects.create(name_fr="Robotique", name_ar="روبوتيك")

    grp_chess = Group.objects.create(name_fr="Échecs N3", name_ar="شطرنج 3", subject=subj_chess, monthly_fee=Decimal("300.00"))
    grp_robot = Group.objects.create(name_fr="Robotique N3", name_ar="روبوتيك 3", subject=subj_robot, monthly_fee=Decimal("350.00"))

    sched_chess = SessionSchedule.objects.create(
        group=grp_chess,
        trainer_name_fr="Elaouni Said",
        trainer_name_ar="سعيد العوني",
        day_of_week=5,
        start_time=time(10, 0),
        end_time=time(11, 30),
    )
    sched_robot = SessionSchedule.objects.create(
        group=grp_robot,
        trainer_name_fr="Elaouni",
        trainer_name_ar="العوني",
        day_of_week=6,
        start_time=time(14, 0),
        end_time=time(15, 30),
    )

    parent = Parent.objects.create(
        full_name_fr="Parent Test",
        full_name_ar="ولي الأمر",
        phone="0600000001",
    )

    st1 = Student.objects.create(
        registration_number="GCA-T01",
        first_name_fr="Malak",
        last_name_fr="Chahboun",
        first_name_ar="ملاك",
        last_name_ar="شهبون",
        parent=parent,
        active=True,
    )
    st1.groups.add(grp_chess, grp_robot)

    st2 = Student.objects.create(
        registration_number="GCA-T02",
        first_name_fr="Majd",
        last_name_fr="Elabdali",
        first_name_ar="مجد",
        last_name_ar="العبدلي",
        parent=parent,
        active=True,
    )
    st2.groups.add(grp_chess)

    st_unassigned = Student.objects.create(
        registration_number="GCA-T03",
        first_name_fr="Amine",
        last_name_fr="Sansgroupe",
        first_name_ar="أمين",
        last_name_ar="بدون فوج",
        parent=parent,
        active=True,
    )

    # 2. Présences en Novembre 2026 (mois index 2 dans Sept..Juin)
    Attendance.objects.create(student=st1, session=sched_chess, date=date(2026, 11, 7), status="present")
    Attendance.objects.create(student=st2, session=sched_chess, date=date(2026, 11, 7), status="late")
    Attendance.objects.create(student=st1, session=sched_chess, date=date(2026, 11, 14), status="absent")
    Attendance.objects.create(student=st2, session=sched_chess, date=date(2026, 11, 14), status="justified")

    # 3. Paiements et exonérations
    Invoice.objects.create(
        student=st1,
        group=grp_chess,
        period_month=11,
        period_year=2026,
        amount_due=Decimal("300.00"),
        amount_paid=Decimal("300.00"),
        status="paid",
        due_date=date(2026, 11, 15),
    )
    PaymentExemption.objects.create(
        student=st2,
        period_month=11,
        period_year=2026,
        reason="Bourse",
    )

    # 4. Générer le classeur Excel
    excel_bytes = generate_annual_tracking_excel(academic_start_year=2026, lang="fr")
    wb = load_workbook(io.BytesIO(excel_bytes))

    # Vérifier les onglets : Suivi Global + Trimestres 1/2/3 + Activités + Groupes
    assert "Suivi Global" in wb.sheetnames
    assert "Trimestre 1 (Sep-Déc)" in wb.sheetnames
    assert "Trimestre 2 (Jan-Mar)" in wb.sheetnames
    assert "Trimestre 3 (Avr-Juin)" in wb.sheetnames
    assert "Échecs" in wb.sheetnames
    assert "Robotique" in wb.sheetnames
    assert "Grp - Échecs N3" in wb.sheetnames
    assert "Grp - Robotique N3" in wb.sheetnames

    ws = wb["Suivi Global"]
    all_values = [
        [cell.value for cell in row]
        for row in ws.iter_rows(values_only=False)
    ]

    flat_text = "\n".join(" | ".join(str(v) for v in r if v is not None) for r in all_values)
    assert "Échecs N3" in flat_text
    assert "Robotique N3" in flat_text
    assert "Elaouni Said" in flat_text
    assert "Malak Chahboun" in flat_text
    assert "Majd Elabdali" in flat_text
    assert "Amine Sansgroupe" in flat_text
    assert "Novembre 2026" in flat_text
    assert "S1" in flat_text and "S4" in flat_text
    assert "Payé" in flat_text

    # Vérifier les codes P, A, R, J et OUI / EXONÉRÉ sur l'onglet Échecs
    ws_chess = wb["Échecs"]
    chess_values = [
        [cell.value for cell in row]
        for row in ws_chess.iter_rows(values_only=False)
    ]
    malak_row = next(r for r in chess_values if len(r) > 1 and r[1] == "Malak Chahboun")
    majd_row = next(r for r in chess_values if len(r) > 1 and r[1] == "Majd Elabdali")

    # Novembre 2026 est le 3ème mois (index 2 : Sept=0, Oct=1, Nov=2) -> colonnes 0-based : 2 + 2*6 = 14 (S1), 15 (S2), 18 (OUI), 19 (NON)
    nov_base = 2 + 2 * 6
    assert malak_row[nov_base] == "P"
    assert malak_row[nov_base + 1] == "A"
    assert malak_row[nov_base + 4] == "OUI"

    assert majd_row[nov_base] == "R"
    assert majd_row[nov_base + 1] == "J"
    assert majd_row[nov_base + 4] == "EXONÉRÉ"

    # Vérifier la ligne de total des payants du groupe Échecs N3
    total_grp_row = next(
        r for r in chess_values
        if r and r[0] and "TOTAL PAYANTS (Échecs N3)" in str(r[0])
    )
    assert total_grp_row[nov_base + 4] == 1  # 1 payant (Malak Chahboun)
    assert "Payants: 1 (+1 Exon.)" in str(total_grp_row[nov_base])

    # Vérifier la ligne de total général en bas de la feuille
    grand_tot_row = next(
        r for r in chess_values
        if r and r[0] and "TOTAL GÉNÉRAL PAYANTS" in str(r[0])
    )
    assert grand_tot_row[nov_base + 4] >= 1


@pytest.mark.django_db
def test_annual_tracking_excel_endpoint():
    admin = User.objects.create_superuser(username="admin_exp", password="pwd", role="admin")
    subj = Subject.objects.create(name_fr="Calcul Mental", name_ar="الحساب الذهني")
    Group.objects.create(name_fr="CM Groupe 1", name_ar="فوج 1", subject=subj)

    client = Client()
    client.force_login(admin)

    url = reverse("portal:export_annual_tracking_excel")
    resp = client.get(url)
    assert resp.status_code == 200
    assert resp["Content-Type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    wb = load_workbook(io.BytesIO(resp.content))
    assert len(wb.sheetnames) >= 1

    # Avec filtre subject
    resp_filtered = client.get(f"{url}?subject={subj.id}")
    assert resp_filtered.status_code == 200
    wb_f = load_workbook(io.BytesIO(resp_filtered.content))
    assert "Suivi Global" in wb_f.sheetnames

    # Vérifier la présence du bouton dans le tableau de bord et la page des paiements
    dash_resp = client.get(reverse("portal:dashboard"))
    assert dash_resp.status_code == 200
    assert url in dash_resp.content.decode("utf-8")

    pay_resp = client.get(reverse("portal:payments"))
    assert pay_resp.status_code == 200
    assert url in pay_resp.content.decode("utf-8")


@pytest.mark.django_db
def test_annual_full_year_payment_coverage():
    admin = User.objects.create_superuser(username="admin_ann", password="pwd", role="admin")
    subj = Subject.objects.create(name_fr="Échecs", name_ar="شطرنج")
    grp = Group.objects.create(name_fr="Échecs Annuel", name_ar="شطرنج سنوي", subject=subj, monthly_fee=Decimal("300.00"))
    parent = Parent.objects.create(full_name_fr="Parent Annuel", full_name_ar="ولي سنوي", phone="0600000099")
    student = Student.objects.create(
        registration_number="GCA-ANN01",
        first_name_fr="Sara",
        last_name_fr="Annuelle",
        first_name_ar="سارة",
        last_name_ar="سنوية",
        parent=parent,
        active=True,
    )
    student.groups.add(grp)

    client = Client()
    client.force_login(admin)

    resp = client.post(
        reverse("portal:payment_add"),
        data={
            "security_code": "8081",
            "student": student.id,
            "payment_coverage": "annual",
            "period_month": 9,
            "period_year": 2026,
            "amount": "3000.00",
            "payment_date": "2026-09-10",
            "payment_method": "transfer",
            "reference": "VIR-ANNUEL-2026",
            "notes": "Paiement annuel complet",
        },
    )
    assert resp.status_code == 302

    # Vérifier que les 10 mois (Sep 2026 à Juin 2027) sont bien créés et marqués 'paid'
    invoices = Invoice.objects.filter(student=student)
    assert invoices.count() == 10
    assert all(inv.status == "paid" for inv in invoices)
    assert Payment.objects.filter(student=student).count() == 10


@pytest.mark.django_db
def test_export_annual_oui_non_excel_with_prof_and_centre_sums():
    """
    Vérifie l'export Excel unique (Septembre 2026 -> Juin 2027) avec :
    - Colonne 1 : Nom et Prénom (1 ligne par élève)
    - Colonne 2 : Activité(s)
    - 10 mois x 2 sous-colonnes (OUI / NON)
    - En bas de chaque mois : Somme reçue par le Prof et Somme reçue par le Centre
    """
    subj1 = Subject.objects.create(name_fr="Échecs", name_ar="شطرنج")
    subj2 = Subject.objects.create(name_fr="Robotique", name_ar="روبوتيك")
    grp1 = Group.objects.create(name_fr="Échecs G1", name_ar="ف1", subject=subj1)
    grp2 = Group.objects.create(name_fr="Robotique G1", name_ar="ف2", subject=subj2)

    parent = Parent.objects.create(full_name_fr="Parent OUI NON", phone="0611220099")
    st1 = Student.objects.create(
        registration_number="GCA-ON-1",
        first_name_fr="Yassine",
        last_name_fr="Berrada",
        parent=parent,
        active=True,
    )
    st1.groups.add(grp1, grp2)
    st2 = Student.objects.create(
        registration_number="GCA-ON-2",
        first_name_fr="Lina",
        last_name_fr="Alami",
        parent=parent,
        active=True,
    )
    st2.groups.add(grp1)

    # Paiement de 250 DH en Septembre 2026 pour st1 (2 activités -> Centre 70 DH, Prof 180 DH)
    Payment.objects.create(
        student=st1,
        amount=Decimal("250.00"),
        payment_date=date(2026, 9, 5),
        period_month=9,
        period_year=2026,
        payment_method="cash",
    )

    admin = User.objects.create_superuser(username="admin_on", password="pwd", role="admin")
    client = Client()
    client.force_login(admin)

    resp = client.get(reverse("portal:export_annual_oui_non_excel"))
    assert resp.status_code == 200
    assert resp["Content-Type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    import io
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(resp.content))
    assert len(wb.sheetnames) == 1
    ws = wb.active

    # En-têtes
    assert ws["A3"].value == "Nom et Prénom"
    assert ws["B3"].value == "Activité(s)"
    assert ws["C3"].value == "Septembre 2026"
    assert ws["C4"].value == "OUI"
    assert ws["D4"].value == "NON"
    assert ws["U3"].value == "Juin 2027"
    assert ws["U4"].value == "OUI"
    assert ws["V4"].value == "NON"

    # Lignes élèves & totaux recherchés par nom/libellé (indépendant des fixtures)
    rows_by_col_a = {ws.cell(row=r, column=1).value: r for r in range(5, ws.max_row + 1)}
    r_lina = rows_by_col_a["Lina Alami"]
    r_yassine = rows_by_col_a["Yassine Berrada"]

    assert ws.cell(row=r_lina, column=2).value == "Échecs"
    assert ws.cell(row=r_lina, column=3).value is None  # Sept 2026 OUI vide
    assert ws.cell(row=r_lina, column=4).value is None  # Colonne NON laissée vide (sans "NON")

    assert "Échecs" in ws.cell(row=r_yassine, column=2).value and "Robotique" in ws.cell(row=r_yassine, column=2).value
    assert ws.cell(row=r_yassine, column=3).value == "OUI"  # Sept 2026 OUI
    assert ws.cell(row=r_yassine, column=4).value is None  # Sept 2026 NON vide
    assert ws.cell(row=r_yassine, column=6).value is None  # Oct 2026 NON vide

    # Totaux en bas de Septembre 2026 (colonne C)
    sep_payments = [
        p for p in Payment.objects.all()
        if (p.period_month or (p.invoice.period_month if p.invoice else p.payment_date.month)) == 9
        and (p.period_year or (p.invoice.period_year if p.invoice else p.payment_date.year)) == 2026
        and p.amount and p.amount > 0
    ]
    expected_prof = float(sum(p.coach_share for p in sep_payments))
    expected_centre = float(sum(p.centre_share for p in sep_payments))

    r_prof = rows_by_col_a["Somme reçue par le Prof (DH)"]
    r_centre = rows_by_col_a["Somme reçue par le Centre (DH)"]
    r_total = rows_by_col_a["Total encaissé du mois (DH)"]
    assert ws.cell(row=r_prof, column=3).value == expected_prof
    assert ws.cell(row=r_centre, column=3).value == expected_centre
    assert ws.cell(row=r_total, column=3).value == expected_prof + expected_centre

    # Mois à venir (ex: Juin 2027, colonne U=21) -> pas de sommes affichées
    assert ws.cell(row=r_prof, column=21).value is None
    assert ws.cell(row=r_centre, column=21).value is None
    assert ws.cell(row=r_total, column=21).value is None


