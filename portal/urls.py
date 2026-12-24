from django.urls import path
from portal import views

app_name = 'portal'

urlpatterns = [
    path('', views.dashboard_view, name='dashboard'),
    path('set-language/<str:lang>/', views.set_language, name='set_language'),
    path('set-device-mode/<str:mode>/', views.set_device_mode, name='set_device_mode'),
    path('students/', views.students_list_view, name='students'),
    path('students/export-excel/', views.export_students_excel_view, name='export_students_excel'),
    path('students/export-tracking-excel/', views.export_annual_tracking_excel_view, name='export_annual_tracking_excel'),
    path('planning/', views.planning_view, name='planning'),
    path('planning/pdf/', views.download_planning_pdf_view, name='planning_pdf'),
    path('payments/', views.payments_list_view, name='payments'),
    path('payments/add/', views.payment_create_view, name='payment_add'),
    path('payments/check-duplicate/', views.check_duplicate_payment_ajax_view, name='check_duplicate_payment_ajax'),
    path('payments/export-paid-excel/', views.export_paid_payments_excel_view, name='export_paid_excel'),
    path('payments/export-unpaid-excel/', views.export_unpaid_invoices_excel_view, name='export_unpaid_excel'),
    path('payments/export-annual-oui-non/', views.export_annual_oui_non_excel_view, name='export_annual_oui_non_excel'),
    path('payments/forecast/', views.financial_forecast_view, name='financial_forecast'),
    path('payments/lock-session/', views.financial_lock_session_view, name='financial_lock_session'),
    path('payments/<int:payment_id>/edit/', views.payment_edit_view, name='payment_edit'),
    path('payments/<int:payment_id>/delete/', views.payment_delete_view, name='payment_delete'),
    path('payments/<int:payment_id>/receipt-pdf/', views.download_receipt_pdf_view, name='receipt_pdf'),
    path('payments/<int:payment_id>/pdf/', views.download_receipt_pdf_view),
    path('payments/invoices/<int:invoice_id>/exempt/', views.invoice_exempt_view, name='invoice_exempt'),
    path('payments/invoices/<int:invoice_id>/unexempt/', views.invoice_unexempt_view, name='invoice_unexempt'),
    path('payments/unpaid-reminders/', views.unpaid_reminders_console_view, name='unpaid_reminders'),
    path('payments/unpaid-reminders/send-bulk/', views.unpaid_reminders_send_bulk_view, name='unpaid_reminders_send_bulk'),
    path('payments/unpaid-reminders/send/<int:invoice_id>/', views.unpaid_reminders_send_single_view, name='unpaid_reminders_send_single'),
    path('reminders/run/', views.run_reminders_view, name='run_reminders'),
    path('reminders/whatsapp/', views.whatsapp_reminders_view, name='whatsapp_reminders'),
    path('parent/', views.parent_space_view, name='parent_space'),
    path('trainer/', views.trainer_space_view, name='trainer_space'),
    path('register/', views.register_view, name='register'),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),

    # Élèves CRUD
    path('students/check-duplicate/', views.check_duplicate_student_ajax_view, name='check_duplicate_student_ajax'),
    path('students/add/', views.student_create_view, name='student_add'),
    path('students/<int:student_id>/edit/', views.student_edit_view, name='student_edit'),
    path('students/<int:student_id>/delete/', views.student_delete_view, name='student_delete'),
    path('students/<int:student_id>/timetable-pdf/', views.download_timetable_pdf_view, name='timetable_pdf'),

    # Parents CRUD
    path('parents/', views.parents_list_view, name='parents_list'),
    path('parents/add/', views.parent_create_view, name='parent_add'),
    path('parents/<int:parent_id>/edit/', views.parent_edit_view, name='parent_edit'),
    path('parents/<int:parent_id>/delete/', views.parent_delete_view, name='parent_delete'),
    path('parents/<int:parent_id>/reset-password/', views.parent_reset_password_view, name='parent_reset_password'),

    # Activités & Groupes CRUD
    path('activities/', views.activities_list_view, name='activities_list'),
    path('activities/add/', views.activity_create_view, name='activity_add'),
    path('activities/<int:subject_id>/edit/', views.activity_edit_view, name='activity_edit'),
    path('activities/<int:subject_id>/delete/', views.activity_delete_view, name='activity_delete'),
    path('groups/add/', views.group_create_view, name='group_add'),
    path('groups/<int:group_id>/edit/', views.group_edit_view, name='group_edit'),
    path('groups/<int:group_id>/delete/', views.group_delete_view, name='group_delete'),
    path('groups/<int:group_id>/messages/', views.group_messages_view, name='group_messages'),
    path('groups/<int:group_id>/messages/<int:message_id>/delete/', views.group_message_delete_view, name='group_message_delete'),
    path('groups/<int:group_id>/messages/<int:message_id>/resend-whatsapp/', views.group_message_resend_whatsapp_view, name='group_message_resend_whatsapp'),

    # Planning CRUD
    path('planning/add/', views.session_create_view, name='session_add'),
    path('planning/<int:session_id>/edit/', views.session_edit_view, name='session_edit'),
    path('planning/<int:session_id>/delete/', views.session_delete_view, name='session_delete'),

    # Présences & Badges QR Code
    path('attendance/', views.attendance_list_view, name='attendance_list'),
    path('attendance/scan/', views.quick_scan_view, name='quick_scan'),
    path('attendance/quick-scan/', views.quick_scan_view, name='quick_scan_alt'),
    path('attendance/quick-scan/ajax/', views.quick_scan_ajax_view, name='quick_scan_ajax'),
    path('attendance/recap/', views.attendance_recap_view, name='attendance_recap'),
    path('attendance/recap/excel/', views.attendance_recap_excel_view, name='attendance_recap_excel'),
    path('attendance/<int:session_id>/', views.attendance_sheet_view, name='attendance_sheet'),
    path('attendance/<int:session_id>/scan/', views.attendance_scan_ajax_view, name='attendance_scan_ajax'),
    path('attendance/<int:session_id>/notify-absents/', views.attendance_notify_absents_view, name='attendance_notify_absents'),
    path('attendance/<int:session_id>/notify-absent/<int:student_id>/', views.attendance_notify_single_absent_view, name='attendance_notify_single_absent'),
    path('students/<int:student_id>/card-pdf/', views.student_card_pdf_view, name='student_card_pdf'),
    path('students/cards-pdf/', views.students_cards_sheet_pdf_view, name='students_cards_sheet_pdf'),

    # Progressive Web App (PWA)
    path('manifest.webmanifest', views.pwa_manifest_view, name='pwa_manifest'),
    path('manifest.json', views.pwa_manifest_view, name='pwa_manifest_json'),
    path('service-worker.js', views.pwa_service_worker_view, name='pwa_service_worker'),

    # Carnet de Suivi Pédagogique (Séances Réalisées & Étoiles 1-5 + Commentaires)
    path('logbook/', views.logbook_view, name='logbook'),
    path('logbook/notes/', views.logbook_notes_view, name='logbook_notes'),
    path('logbook/session/add/', views.logbook_session_add_view, name='logbook_session_add'),
    path('logbook/session/<int:log_id>/edit/', views.logbook_session_edit_view, name='logbook_session_edit'),
    path('logbook/session/<int:log_id>/delete/', views.logbook_session_delete_view, name='logbook_session_delete'),
    path('logbook/evaluations/save/', views.logbook_evaluations_save_view, name='logbook_evaluations_save'),
    path('logbook/evaluation/<int:eval_id>/edit/', views.logbook_evaluation_edit_view, name='logbook_evaluation_edit'),
    path('logbook/evaluation/<int:eval_id>/delete/', views.logbook_evaluation_delete_view, name='logbook_evaluation_delete'),
    path('logbook/export-excel/', views.logbook_export_excel_view, name='logbook_export_excel'),
]
