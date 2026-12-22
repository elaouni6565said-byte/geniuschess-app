from datetime import date, datetime
from django.core.management.base import BaseCommand
from academy.whatsapp_session_summary import dispatch_ended_sessions_summaries


class Command(BaseCommand):
    help = "Envoie automatiquement le compte-rendu de fin de séance (SessionLog) aux parents pour les créneaux terminés."

    def add_arguments(self, parser):
        parser.add_argument(
            "--date",
            type=str,
            help="Date cible au format YYYY-MM-DD (par défaut : aujourd'hui).",
        )
        parser.add_argument(
            "--time",
            type=str,
            help="Heure de référence HH:MM (ex: 18:00). Par défaut : heure locale actuelle.",
        )
        parser.add_argument(
            "--all",
            action="store_true",
            help="Ignorer le filtre d'heure de fin et traiter toutes les séances du jour ayant un SessionLog.",
        )

    def handle(self, *args, **options):
        target_date = date.today()
        if options.get("date"):
            try:
                target_date = datetime.strptime(options["date"], "%Y-%m-%d").date()
            except ValueError:
                self.stderr.write(
                    self.style.ERROR(f"Format de date invalide : {options['date']}. Attendu YYYY-MM-DD.")
                )
                return

        result = dispatch_ended_sessions_summaries(
            target_date=target_date,
            current_time=options.get("time"),
            ignore_time=bool(options.get("all")),
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"[OK] {result['sessions_processed']} séance(s) traitée(s) pour {target_date} : "
                f"{result['notifications_created']} notification(s) Espace Parent, "
                f"{result['whatsapp_sent_via_api']} message(s) WhatsApp envoyé(s)."
            )
        )
