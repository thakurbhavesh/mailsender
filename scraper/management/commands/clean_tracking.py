from datetime import datetime

from django.core.management.base import BaseCommand

from scraper.email_tracking import APPLE_MPP_UA, BOT_WINDOW_SECONDS, CLICK_WINDOW_SECONDS
from scraper.models import EmailLog


class Command(BaseCommand):
    help = ('Remove opens/clicks that were not people: hits on bounced emails, scanner hits right after sending, '
            'link checks a few minutes after sending with no open, and Apple Mail automatic image loads.')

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
                age = lambda t: (t - log.sent_at).total_seconds() if t is not None else 10 ** 9
                fast = lambda t: age(t) < BOT_WINDOW_SECONDS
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
                if log.opened_count and (log.user_agent or '').strip() == APPLE_MPP_UA:
                    bot += log.opened_count       # Apple Mail Privacy Protection: loaded on delivery
                    log.opened_count, log.opened_at, log.last_opened_at = 0, None, None
                keep = []
                for c in log.clicks or []:
                    try:
                        at = datetime.fromisoformat(c.get('at', ''))
                    except ValueError:
                        at = None
                    opened_before = log.opened_at is not None and at is not None and log.opened_at <= at
                    scanner = fast(at) or (age(at) < CLICK_WINDOW_SECONDS and not opened_before)
                    (keep.append(c) if not scanner else None)
                bot += len(log.clicks or []) - len(keep)
                log.clicks, log.clicked_count = keep, len(keep)
                if keep and not log.opened_count:
                    # A real click means they opened it, even if their mail app blocked the image.
                    first = datetime.fromisoformat(keep[0]['at'])
                    log.opened_count, log.opened_at, log.last_opened_at = 1, first, first
            if (log.opened_count, log.clicked_count) != before:
                changed += 1
                self.stdout.write(f'{log.id} {log.status:6} opens {before[0]}->{log.opened_count} '
                                  f'clicks {before[1]}->{log.clicked_count}')
                if not opts['dry_run']:
                    log.bot_hits = (log.bot_hits or 0) + bot
                    log.save(update_fields=['opened_count', 'clicked_count', 'clicks', 'opened_at',
                                            'last_opened_at', 'bot_hits'])
        self.stdout.write(f'{"Would change" if opts["dry_run"] else "Changed"} {changed} emails.')
