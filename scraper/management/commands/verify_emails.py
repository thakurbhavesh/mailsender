import json
import pathlib

from django.core.management.base import BaseCommand

from scraper.email_verify import run_job


class Command(BaseCommand):
    help = 'Check lead email addresses (MX + mailbox). --job FILE from the web app, or --unchecked N.'

    def add_arguments(self, parser):
        parser.add_argument('--job', help='JSON file with {"ids": [...], "probe": true}')
        parser.add_argument('--unchecked', type=int, default=0, help='Verify up to N never-checked leads')
        parser.add_argument('--no-smtp', action='store_true', help='Only check DNS, skip the mailbox probe')

    def handle(self, *args, **opts):
        probe = not opts['no_smtp']
        if opts['job']:
            data = json.loads(pathlib.Path(opts['job']).read_text())
            ids, probe = data['ids'], data.get('probe', probe)
        else:
            from scraper.models import Place
            ids = list(Place.objects.exclude(email='').filter(email_status='')
                       .values_list('id', flat=True)[:opts['unchecked'] or 100])
        counts = run_job(ids, probe=probe)
        self.stdout.write(f"Checked {len(ids)}: {counts}")
