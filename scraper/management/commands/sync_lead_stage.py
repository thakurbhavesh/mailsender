from django.core.management.base import BaseCommand

from scraper.models import EmailLog, Place


class Command(BaseCommand):
    help = 'Move leads still marked "New" to "Contacted" when their address already received an email.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true')

    def handle(self, *args, **opts):
        mailed = {e.lower() for e in EmailLog.objects.filter(status='sent', is_test=False).values_list('to_email', flat=True)}
        ids = [i for i, e in Place.objects.filter(lead_status='new').exclude(email='').values_list('id', 'email')
               if e.lower() in mailed]
        if not opts['dry_run']:
            Place.objects.filter(id__in=ids).update(lead_status='contacted')
        self.stdout.write(f'{"Would move" if opts["dry_run"] else "Moved"} {len(ids)} leads from New to Contacted.')
