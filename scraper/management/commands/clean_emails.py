from collections import Counter

from django.core.management.base import BaseCommand

from scraper.junk_emails import junk_reason, mark_junk
from scraper.models import Place


class Command(BaseCommand):
    help = 'Flag junk scraped email addresses (file names, placeholders, free website hosts) as invalid.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true')

    def handle(self, *args, **opts):
        qs = Place.objects.exclude(email='').exclude(email_status='invalid')
        if opts['dry_run']:
            hits = [(e, junk_reason(e)) for e in qs.values_list('email', flat=True)]
            hits = [h for h in hits if h[1]]
            for reason, n in Counter(r.split(' (')[0] for _, r in hits).most_common():
                self.stdout.write(f'{n:5}  {reason}')
            for e, r in hits[:40]:
                self.stdout.write(f'   {e:45} {r}')
            self.stdout.write(f'Would flag {len(hits)}.')
            return
        self.stdout.write(f'Flagged {mark_junk(qs)} junk addresses as invalid.')
