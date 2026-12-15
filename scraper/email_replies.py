"""Find replies to our emails in each sending Gmail account (read-only IMAP).

A reply is matched to the exact email it answers through In-Reply-To /
References (our Message-ID). Older emails sent before Message-IDs were stored
fall back to "latest email we sent to this address from this account".

On a reply:
  - EmailLog.replied_at / reply_snippet are set
  - the lead moves to "Replied" (unless already further along)
  - any drip sequence for that lead stops, and follow-up campaigns skip them
Out-of-office and other automatic replies are ignored.
"""
import email
import imaplib
import re
from datetime import timedelta
from email import policy
from email.utils import getaddresses, parsedate_to_datetime

from django.utils import timezone

from .models import EmailAccount, EmailLog, Place

MSGID_RE = re.compile(r'<[^<>\s]+>')
AUTO_SUBJECT = re.compile(r'^\s*(automatic reply|auto[- ]?reply|auto:|out of (the )?office|ooo\b|away from|'
                          r'i am (currently )?(out|away|on leave)|thank you for (your )?(email|contacting)|'
                          r'we have received your|delivery status|undeliverable|returned mail)', re.I)
QUOTE_START = re.compile(r'^(On .{5,200} wrote:|-----\s*Original Message|From:\s|Sent from my |_{5,})', re.I | re.M)
HEADER_FIELDS = ('FROM SUBJECT DATE IN-REPLY-TO REFERENCES AUTO-SUBMITTED X-AUTOREPLY X-AUTORESPONSE-SUPPRESS '
                 'PRECEDENCE')


def _is_auto(msg):
    if (msg.get('Auto-Submitted') or 'no').strip().lower() not in ('', 'no'):
        return True
    if msg.get('X-Autoreply') or msg.get('X-Autorespond'):
        return True
    if (msg.get('Precedence') or '').strip().lower() in ('auto_reply', 'bulk', 'junk', 'list'):
        return True
    return bool(AUTO_SUBJECT.match(str(msg.get('Subject') or '')))


def _snippet(raw):
    """First lines the person wrote, without the quoted original."""
    msg = email.message_from_bytes(raw, policy=policy.default)
    part = msg.get_body(preferencelist=('plain', 'html'))
    if not part:
        return ''
    try:
        text = part.get_content()
    except Exception:
        return ''
    if part.get_content_type() == 'text/html':
        text = re.sub(r'<(br|p|div)[^>]*>', '\n', text, flags=re.I)
        text = re.sub(r'<[^>]+>', '', text)
    m = QUOTE_START.search(text)
    if m:
        text = text[:m.start()]
    lines = [l.strip() for l in text.splitlines() if l.strip() and not l.strip().startswith('>')]
    return ' '.join(lines)[:380]


def _when(msg):
    try:
        d = parsedate_to_datetime(msg.get('Date'))
        return d if d.tzinfo else timezone.make_aware(d)
    except Exception:
        return timezone.now()


def apply_reply(account, sender, refs, when, snippet):
    """Mark the email this reply answers. Returns the EmailLog, or None."""
    log = None
    if refs:
        log = (EmailLog.objects.filter(message_id__in=refs, is_test=False).order_by('-sent_at').first())
    if not log:
        log = (EmailLog.objects.filter(account=account, to_email__iexact=sender, status='sent', is_test=False,
                                       sent_at__lte=when + timedelta(minutes=5))
               .order_by('-sent_at').first())
    if not log or log.replied_at:
        return None
    from .ai_features import classify_reply
    log.replied_at, log.reply_snippet = when, snippet
    log.reply_intent, log.reply_draft = classify_reply(snippet, log.subject, log.to_name)
    log.save(update_fields=['replied_at', 'reply_snippet', 'reply_intent', 'reply_draft'])
    if log.reply_intent == 'unsubscribe':
        from .models import Suppression
        Suppression.add(log.to_email, reason='unsubscribed', place=log.place, note='Asked in a reply')
    if log.place_id:
        status = {'interested': 'interested', 'pricing': 'interested', 'not_interested': 'rejected',
                  'unsubscribe': 'rejected'}.get(log.reply_intent, 'replied')
        Place.objects.filter(id=log.place_id, lead_status__in=('new', 'contacted', 'replied')).update(lead_status=status)
        from .models import SequenceEnrollment
        SequenceEnrollment.objects.filter(place_id=log.place_id, status='active').update(
            status='stopped', stop_reason='Replied to an email')
    return log


def sync_account(account, days=14):
    out = {'account': account.email, 'checked': 0, 'replies': 0, 'auto': 0, 'error': ''}
    mailed = {e.lower() for e in EmailLog.objects.filter(
        account=account, status='sent', is_test=False,
        sent_at__gte=timezone.now() - timedelta(days=days + 30)).values_list('to_email', flat=True)}
    if not mailed:
        return out
    host = 'imap.gmail.com' if ('gmail' in account.smtp_host or account.email.endswith('gmail.com')) \
        else account.smtp_host.replace('smtp.', 'imap.', 1)
    try:
        M = imaplib.IMAP4_SSL(host, timeout=30)
        M.login(account.email, account.app_password.replace(' ', ''))
        # All Mail also finds replies that were archived or labelled away from the inbox.
        typ, _ = M.select('"[Gmail]/All Mail"', readonly=True)
        if typ != 'OK':
            M.select('INBOX', readonly=True)
        since = (timezone.now() - timedelta(days=days)).strftime('%d-%b-%Y')
        typ, data = M.search(None, f'(SINCE {since} NOT FROM "{account.email}")')
        ids = data[0].split() if typ == 'OK' else []
        for i in range(0, len(ids), 200):
            chunk = b','.join(ids[i:i + 200]).decode()
            typ, rows = M.fetch(chunk, f'(BODY.PEEK[HEADER.FIELDS ({HEADER_FIELDS})])')
            for row in rows or []:
                if not isinstance(row, tuple):
                    continue
                num = row[0].split()[0]
                head = email.message_from_bytes(row[1], policy=policy.default)
                senders = [a.lower() for _, a in getaddresses([str(head.get('From') or '')]) if a]
                sender = next((a for a in senders if a in mailed), '')
                if not sender:
                    continue
                out['checked'] += 1
                if _is_auto(head):
                    out['auto'] += 1
                    continue
                refs = MSGID_RE.findall(f"{head.get('In-Reply-To') or ''} {head.get('References') or ''}")
                typ, body = M.fetch(num, '(BODY.PEEK[])')
                raw = next((b[1] for b in body or [] if isinstance(b, tuple)), b'')
                if apply_reply(account, sender, refs, _when(head), _snippet(raw) if raw else ''):
                    out['replies'] += 1
        M.logout()
    except Exception as e:      # wrong password, IMAP disabled, network
        out['error'] = str(e)[:200]
    return out


def sync_all(days=14):
    return [sync_account(a, days) for a in EmailAccount.objects.filter(is_active=True)]
