"""Read bounce notices from each sending Gmail inbox and mark those emails as failed.

Gmail accepts every message over SMTP, so a send always looks successful at first.
Minutes later "Address not found" or "Delivery incomplete" notices arrive in the
sending inbox from mailer-daemon. This reads them over IMAP with the same app
password (read-only: nothing is deleted, moved or marked read), finds the email
each one is about, and:

- permanent failure (5.x.x, "Address not found"): log -> failed + bounced, and the
  address goes on the suppression list so it is never mailed again
- temporary delay (4.x.x, "Delivery incomplete"): log stays sent, tagged Delayed;
  Gmail keeps retrying and sends a final notice if it gives up
"""
import email
import imaplib
import re
from datetime import timedelta
from email import policy
from email.utils import parsedate_to_datetime

from django.utils import timezone

from .models import EmailAccount, EmailLog, Suppression

ADDR_RE = re.compile(r'[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}')
_ADDR = r"([A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,})"
TEXT_PATTERNS = [
    re.compile(r"wasn'?t delivered to\s+" + _ADDR, re.I),
    re.compile(r"problem delivering your message to\s+" + _ADDR, re.I),
    re.compile(r"could not be delivered to\s+" + _ADDR, re.I),
]


def _text(msg):
    out = []
    for part in msg.walk():
        if part.get_content_type() in ('text/plain', 'text/html'):
            try:
                out.append(part.get_content())
            except Exception:
                pass
    return '\n'.join(out)


def parse_dsn(raw):
    """Return (date, [(recipient, 'hard'|'soft', reason)]) for one bounce email."""
    msg = email.message_from_bytes(raw, policy=policy.default)
    try:
        when = parsedate_to_datetime(msg['Date'])
    except Exception:
        when = timezone.now()
    results = {}
    # Standard delivery-status report: one block per recipient.
    for part in msg.walk():
        if part.get_content_type() != 'message/delivery-status':
            continue
        blocks = part.get_payload()
        blocks = blocks if isinstance(blocks, list) else [blocks]
        for b in blocks:
            if not hasattr(b, 'get'):
                continue
            rcpt = (b.get('Final-Recipient') or b.get('Original-Recipient') or '')
            m = ADDR_RE.search(str(rcpt))
            if not m:
                continue
            action = str(b.get('Action') or '').lower()
            status = str(b.get('Status') or '')
            diag = re.sub(r'\s+', ' ', str(b.get('Diagnostic-Code') or '')).strip()
            hard = action == 'failed' or status.startswith('5')
            results[m.group(0).lower()] = ('hard' if hard else 'soft', diag or status or action)
    # Fallbacks: X-Failed-Recipients and the human-readable text.
    if not results:
        subject = str(msg['Subject'] or '')
        soft = 'delay' in subject.lower() or 'incomplete' in _text(msg).lower()
        body = _text(msg)
        rcpts = [a.strip().lower() for a in str(msg.get('X-Failed-Recipients') or '').split(',') if '@' in a]
        for pat in TEXT_PATTERNS:
            rcpts += [m.lower() for m in pat.findall(body)]
        reason = 'Address not found' if 'not found' in body.lower() else ('Delivery delayed' if soft else 'Delivery failed')
        for r in rcpts:
            results.setdefault(r.rstrip('.'), ('soft' if soft else 'hard', reason))
    return when, [(r, k, d) for r, (k, d) in results.items()]


def _short(reason):
    r = reason.lower()
    if 'does not exist' in r or 'not found' in r or 'no such user' in r or 'no such recipient' in r or 'unknown user' in r or '5.1.1' in r:
        return 'Address does not exist'
    if 'domain' in r and ('not' in r or 'no ' in r) or '5.1.2' in r or 'nxdomain' in r:
        return 'Domain does not accept email'
    if 'mailbox full' in r or 'quota' in r or '5.2.2' in r:
        return 'Mailbox full'
    if 'spam' in r or 'blocked' in r or 'policy' in r or '5.7' in r:
        return 'Blocked by the receiving server'
    return reason[:80] or 'Delivery failed'


def apply_bounce(account, recipient, kind, reason, when):
    """Mark the latest email to `recipient` from `account` sent before `when`. Returns True if changed."""
    log = (EmailLog.objects.filter(account=account, to_email__iexact=recipient, sent_at__lte=when + timedelta(minutes=5))
           .exclude(status='queued').order_by('-sent_at').first())
    if not log:
        return False
    if kind == 'hard':
        if log.bounced:
            return False
        log.bounced, log.bounced_at = True, when
        log.bounce_reason = reason[:300]
        log.status = 'failed'
        log.error_message = f'Bounced: {_short(reason)}'
        # Any "open" so far came from viewing the bounce notice, not from the recipient.
        log.bot_hits = (log.bot_hits or 0) + (log.opened_count or 0) + (log.clicked_count or 0)
        log.opened_count, log.clicked_count, log.clicks = 0, 0, []
        log.opened_at = log.last_opened_at = None
        log.save(update_fields=['bounced', 'bounced_at', 'bounce_reason', 'status', 'error_message', 'bot_hits',
                                'opened_count', 'clicked_count', 'clicks', 'opened_at', 'last_opened_at'])
        if not log.is_test:
            Suppression.add(recipient, reason='bounced', place=log.place, note=_short(reason))
        return True
    if log.bounced or (log.bounce_reason or '').startswith('Delayed'):
        return False
    log.bounce_reason = f'Delayed: {reason}'[:300]
    log.save(update_fields=['bounce_reason'])
    return True


def sync_account(account, days=21):
    """Read one inbox. Returns {'checked', 'hard', 'soft', 'error'}."""
    out = {'account': account.email, 'checked': 0, 'hard': 0, 'soft': 0, 'error': ''}
    if 'gmail' not in account.smtp_host and not account.email.endswith(('gmail.com', 'googlemail.com')):
        imap_host = account.smtp_host.replace('smtp.', 'imap.', 1)
    else:
        imap_host = 'imap.gmail.com'
    try:
        M = imaplib.IMAP4_SSL(imap_host, timeout=30)
        M.login(account.email, account.app_password.replace(' ', ''))
        M.select('INBOX', readonly=True)                  # read-only: nothing changes in the mailbox
        since = (timezone.now() - timedelta(days=days)).strftime('%d-%b-%Y')
        typ, data = M.search(None, f'(FROM "mailer-daemon" SINCE {since})')
        ids = data[0].split() if typ == 'OK' else []
        typ2, data2 = M.search(None, f'(FROM "postmaster" SINCE {since})')
        ids += [i for i in (data2[0].split() if typ2 == 'OK' else []) if i not in ids]
        for i in ids:
            typ, msg = M.fetch(i, '(BODY.PEEK[])')
            if typ != 'OK' or not msg or not isinstance(msg[0], tuple):
                continue
            out['checked'] += 1
            when, items = parse_dsn(msg[0][1])
            for rcpt, kind, reason in items:
                if apply_bounce(account, rcpt, kind, reason, when):
                    out[kind] += 1
        M.logout()
    except imaplib.IMAP4.error as e:
        out['error'] = f'IMAP login failed — check that IMAP is on in Gmail settings ({str(e)[:80]})'
    except Exception as e:
        out['error'] = str(e)[:160]
    return out


def sync_all(days=21):
    return [sync_account(a, days) for a in EmailAccount.objects.filter(is_active=True)]
