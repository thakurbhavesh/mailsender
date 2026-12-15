"""Check whether a lead's email address can actually receive mail.

Three layers, cheapest first:
  1. Syntax, our own bounce/unsubscribe list and known platform domains.
  2. DNS: the domain must publish an MX record (or at least an A record).
  3. SMTP: ask the domain's mail server whether it would accept the mailbox
     (RCPT TO, then QUIT before any message is sent). A random address is
     tried first so "catch-all" servers that accept everything are spotted.

Results stored on Place.email_status:
  valid   - the mail server confirmed the mailbox
  risky   - the domain takes mail but the mailbox could not be confirmed
            (catch-all server, greylisting, or the probe was refused)
  invalid - bad syntax, no mail server, mailbox rejected, or bounced before
"""
import logging
import re
import secrets
import smtplib
import socket
import json
import os
import pathlib
import subprocess
import sys
import time

from django.utils import timezone

log = logging.getLogger(__name__)

SYNTAX = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}$")
HELO_HOST = 'mailsender.vvmtechnologies.com'
PROBE_FROM = 'verify@mailsender.vvmtechnologies.com'
DISPOSABLE = {'mailinator.com', 'yopmail.com', 'guerrillamail.com', 'tempmail.com',
              '10minutemail.com', 'trashmail.com', 'sharklasers.com', 'getnada.com'}
# Big providers that never reveal whether a mailbox exists - SMTP probing them only wastes time.
NO_PROBE = {'yahoo.com', 'yahoo.co.in', 'ymail.com', 'rediffmail.com', 'aol.com'}


def mx_hosts(domain, timeout=5):
    """Mail servers for a domain, best first. [] when the domain takes no mail."""
    try:
        import dns.resolver
        res = dns.resolver.Resolver()
        res.lifetime = timeout
        try:
            answers = res.resolve(domain, 'MX')
            hosts = sorted((r.preference, str(r.exchange).rstrip('.')) for r in answers)
            hosts = [h for _, h in hosts if h and h != '.']
            if hosts:
                return hosts
        except (dns.resolver.NoAnswer, dns.resolver.NoNameservers):
            pass
        except dns.resolver.NXDOMAIN:
            return []
    except ImportError:
        pass
    # No MX record: RFC 5321 says fall back to the domain's own A record.
    try:
        socket.getaddrinfo(domain, 25)
        return [domain]
    except Exception:
        return []


def _probe(host, addresses, timeout=10):
    """RCPT-check addresses on one mail server. Returns {addr: (code, text)} or None if unreachable."""
    out = {}
    try:
        with smtplib.SMTP(host, 25, timeout=timeout, local_hostname=HELO_HOST) as s:
            s.ehlo_or_helo_if_needed()
            code, _ = s.mail(PROBE_FROM)
            if code >= 400:
                return None
            for a in addresses:
                code, msg = s.rcpt(a)
                out[a] = (code, (msg or b'').decode('utf-8', 'ignore')[:150])
            try:
                s.rset()
            except Exception:
                pass
    except (OSError, smtplib.SMTPException) as e:
        log.info('SMTP probe to %s failed: %s', host, e)
        return out or None
    return out


def check_domain(domain, addresses, probe=True):
    """Verify several addresses on one domain with a single SMTP conversation.

    Returns {addr: (status, note)}.
    """
    domain = domain.lower()
    if domain in DISPOSABLE:
        return {a: ('invalid', 'Disposable email domain') for a in addresses}
    hosts = mx_hosts(domain)
    if not hosts:
        return {a: ('invalid', 'Domain has no mail server') for a in addresses}
    if not probe or domain in NO_PROBE:
        return {a: ('risky', 'Domain accepts mail; mailbox not confirmed') for a in addresses}

    fake = f'lh-{secrets.token_hex(6)}@{domain}'
    answers = None
    for host in hosts[:2]:
        answers = _probe(host, [fake] + list(addresses))
        if answers:
            break
    if not answers:
        return {a: ('risky', 'Mail server did not answer the check') for a in addresses}

    catch_all = answers.get(fake, (0, ''))[0] in (250, 251)
    result = {}
    for a in addresses:
        code, text = answers.get(a, (0, ''))
        if code in (250, 251):
            result[a] = ('risky', 'Server accepts every address (catch-all)') if catch_all \
                else ('valid', 'Mailbox confirmed by the mail server')
        elif code in (550, 551, 553) or (500 <= code < 600 and re.search(
                r'5\.1\.[0-9]|no such|unknown|does not exist|not found|invalid|disabled', text, re.I)):
            result[a] = ('invalid', 'Mailbox does not exist')
        else:
            result[a] = ('risky', f'Server could not confirm ({code or "no reply"})')
    return result


def verify_places(places, probe=True, progress=None):
    """Verify a queryset/list of Places, grouped by domain. Saves results. Returns counts."""
    from .models import Suppression
    bounced = {e.lower() for e in Suppression.objects.filter(reason='bounced').values_list('email', flat=True)}
    by_domain, counts = {}, {'valid': 0, 'risky': 0, 'invalid': 0}
    now = timezone.now()

    def save(p, status, note):
        p.email_status, p.email_check_note, p.email_checked_at = status, note[:200], now
        type(p).objects.filter(pk=p.pk).update(
            email_status=status, email_check_note=note[:200], email_checked_at=now)
        counts[status] += 1
        if progress:
            progress()

    for p in places:
        addr = (p.email or '').strip().lower()
        if not addr:
            continue
        if not SYNTAX.match(addr):
            save(p, 'invalid', 'Not a valid email address')
        elif addr in bounced:
            save(p, 'invalid', 'Bounced before')
        else:
            by_domain.setdefault(addr.split('@', 1)[1], []).append((addr, p))

    for domain, items in by_domain.items():
        addrs = sorted({a for a, _ in items})
        try:
            res = {}
            for i in range(0, len(addrs), 20):   # keep each SMTP session short
                res.update(check_domain(domain, addrs[i:i + 20], probe=probe))
        except Exception as e:   # never let one odd domain stop the batch
            log.warning('verify %s failed: %s', domain, e)
            res = {a: ('risky', 'Check failed; try again later') for a in addrs}
        for addr, p in items:
            save(p, *res.get(addr, ('risky', 'Not checked')))
    return counts


def _state_path():
    from django.conf import settings
    return pathlib.Path(settings.BASE_DIR) / '.email_verify_state.json'


def _write_state(**kw):
    path = _state_path()
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(kw))
    os.replace(tmp, path)


def status():
    """Progress of the current/last run, shared by every web worker through a small file."""
    try:
        st = json.loads(_state_path().read_text())
    except Exception:
        return {'active': False, 'done': 0, 'total': 0}
    # A run that has not reported for 3 minutes has died (server restart etc.).
    if st.get('active') and time.time() - st.get('ts', 0) > 180:
        st['active'] = False
    return st


def run_job(ids, probe=True):
    """Verify the given Place ids, reporting progress. Used by the verify_emails command."""
    from .models import Place
    done = [0]
    _write_state(active=True, done=0, total=len(ids), ts=time.time())

    def tick():
        done[0] += 1
        if done[0] % 5 == 0:
            _write_state(active=True, done=done[0], total=len(ids), ts=time.time())
    counts = {'valid': 0, 'risky': 0, 'invalid': 0}
    try:
        for i in range(0, len(ids), 200):
            c = verify_places(Place.objects.filter(pk__in=ids[i:i + 200]), probe=probe, progress=tick)
            for k in counts:
                counts[k] += c[k]
    finally:
        _write_state(active=False, done=done[0], total=len(ids), ts=time.time(), counts=counts)
    return counts


def start_background(place_ids, probe=True):
    """Verify in a separate process so the page returns at once. False if a run is already going."""
    from django.conf import settings
    if status().get('active'):
        return False
    ids = [int(i) for i in place_ids]
    job = pathlib.Path(settings.BASE_DIR) / '.email_verify_job.json'
    job.write_text(json.dumps({'ids': ids, 'probe': probe}))
    _write_state(active=True, done=0, total=len(ids), ts=time.time())
    subprocess.Popen([sys.executable, str(pathlib.Path(settings.BASE_DIR) / 'manage.py'), 'verify_emails',
                      '--job', str(job)], cwd=str(settings.BASE_DIR), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return True
