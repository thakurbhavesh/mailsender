from datetime import datetime

from django.core.management.base import BaseCommand

from scraper.email_tracking import BOT_WINDOW_SECONDS
from scraper.models import EmailLog


class Command(BaseCommand):
    help = 'Remove opens/clicks that were not people: hits on bounced emails and scanner hits right after sending.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true')

    def handle(self, *args, **opts):
        changed = 0
        for log in EmailLog.objects.filter(opened_count__gt=0) | EmailLog.objects.filter(clicked_count__gt=0):
            before = (log.opened_count, log.clicked_count)
            bot = 0
            if log.bounced or log.status == 'failed':
                bot = log.opened_count + log.clicked_count
                log.opened_count = log.clicked_count = 0
                log.clicks, log.opened_at, log.last_opened_at = [], None, None
            elif log.sent_at and not log.is_test:
                fast = lambda t: t is not None and (t - log.sent_at).total_seconds() < BOT_WINDOW_SECONDS
                keep = []
                for c in log.clicks or []:
                    try:
                        at = datetime.fromisoformat(c.get('at', ''))
                    except ValueError:
                        at = None
                    (keep.append(c) if not fast(at) else None)
                bot += len(log.clicks or []) - len(keep)
                log.clicks, log.clicked_count = keep, len(keep)
                if fast(log.opened_at):
                    # Only first/last open times are stored: drop the scanner's open, keep later ones.
                    later = log.last_opened_at if (log.opened_count > 1 and not fast(log.last_opened_at)) else None
                    bot += 1
                    log.opened_count -= 1
                    if later and log.opened_count:
                        log.opened_at = later
                    else:
                        bot += log.opened_count
                        log.opened_count, log.opened_at, log.last_opened_at = 0, None, None
            if (log.opened_count, log.clicked_count) != before:
                changed += 1
                self.stdout.write(f'{log.id} {log.status:6} opens {before[0]}->{log.opened_count} '
                                  f'clicks {before[1]}->{log.clicked_count}')
                if not opts['dry_run']:
                    log.bot_hits = (log.bot_hits or 0) + bot
                    log.save(update_fields=['opened_count', 'clicked_count', 'clicks', 'opened_at',
                                            'last_opened_at', 'bot_hits'])
        self.stdout.write(f'{"Would change" if opts["dry_run"] else "Changed"} {changed} emails.')
