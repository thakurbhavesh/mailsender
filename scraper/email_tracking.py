"""Email open + click tracking via pixel + redirect."""
import base64
import re
from datetime import datetime
from urllib.parse import unquote

from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt

from .models import EmailLog, Suppression
from .calling_utils import admin_required


# 1x1 transparent GIF
TRANSPARENT_GIF = base64.b64decode(
    'R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7'
)


# Mail security scanners (Microsoft Defender, Mimecast, Proofpoint, Google...) fetch images and
# follow every link within seconds of delivery. A person does not open a cold email that fast.
BOT_WINDOW_SECONDS = 60
# Scanners that sandbox links click a minute or two later, usually without loading images first.
CLICK_WINDOW_SECONDS = 5 * 60
# One IP touching emails of different companies within this time is a shared scanner, not a person.
SHARED_IP_MINUTES = 30
# Mail-app image proxies: many real readers share these IPs, so the shared-IP rule must skip them.
PROXY_UA = re.compile(r'GoogleImageProxy|ggpht\.com|YahooMailProxy|Outlook-iOS|OutlookImageProxy', re.I)
# Apple Mail Privacy Protection loads every image on delivery with this bare user agent.
APPLE_MPP_UA = 'Mozilla/5.0'

BOT_LABELS = {
    'bounced': 'the bounce notice was viewed',
    'too_fast': 'checked within a minute of delivery',
    'scanner_click': 'link checked by a mail security scanner',
    'apple_privacy': 'Apple Mail loads images automatically',
    'shared_ip': 'one scanner checked several companies\' emails',
}


def _ip(request):
    return (request.META.get('HTTP_X_REAL_IP') or request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0]
            or request.META.get('REMOTE_ADDR', '')).strip()[:45]


def _is_proxy(request, ua):
    return bool(PROXY_UA.search(ua)) or 'mail.google.com' in request.META.get('HTTP_REFERER', '')


def is_automatic(log, now=None):
    """True when a hit on this email cannot be a real person reading it (timing rules only)."""
    if log.bounced or log.status == 'failed':
        # The only way to "open" a bounced email is viewing the bounce notice, which quotes it.
        return True
    if log.is_test:
        return False        # you open your own test straight away to check tracking
    now = now or timezone.now()
    return bool(log.sent_at and (now - log.sent_at).total_seconds() < BOT_WINDOW_SECONDS)


def bot_reason(log, kind, ip='', ua='', proxy=False, now=None):
    """'' if a person made this hit, else why it was a machine."""
    from .models import TrackHit
    now = now or timezone.now()
    if log.bounced or log.status == 'failed':
        return 'bounced'
    if log.is_test:
        return ''
    age = (now - log.sent_at).total_seconds() if log.sent_at else 10 ** 9
    if age < BOT_WINDOW_SECONDS:
        return 'too_fast'
    if kind == 'o' and ua.strip() == APPLE_MPP_UA:
        return 'apple_privacy'
    if kind == 'c' and age < CLICK_WINDOW_SECONDS and not (log.opened_count or 0):
        return 'scanner_click'
    if ip and not proxy and TrackHit.objects.filter(
            ip=ip, at__gte=now - timezone.timedelta(minutes=SHARED_IP_MINUTES)).exclude(
            log__to_email__iexact=log.to_email).exclude(log__is_test=True).exists():
        return 'shared_ip'
    return ''


def _undo(hit, reason):
    """A hit we counted as a person turned out to be a scanner: take it back off its email."""
    from .models import TrackHit
    log = hit.log
    if hit.kind == 'c':
        at = timezone.localtime(hit.at).isoformat()[:19]
        clicks = list(log.clicks or [])
        for i, c in enumerate(clicks):
            if c.get('ip') == hit.ip and str(c.get('at', ''))[:19] == at:
                clicks.pop(i)
                break
        log.clicks, log.clicked_count = clicks, max((log.clicked_count or 0) - 1, 0)
    if hit.kind == 'o' or hit.implied_open:
        log.opened_count = max((log.opened_count or 0) - 1, 0)
        if not log.opened_count:
            log.opened_at = log.last_opened_at = None
    log.bot_hits = (log.bot_hits or 0) + 1
    log.save(update_fields=['clicks', 'clicked_count', 'opened_count', 'opened_at', 'last_opened_at', 'bot_hits'])
    TrackHit.objects.filter(pk=hit.pk).update(bot=reason)


def record_hit(request, log, kind, url=''):
    """Store the hit, decide person vs machine, and update the email's counters."""
    from .models import TrackHit
    ip, ua = _ip(request), request.META.get('HTTP_USER_AGENT', '')[:300]
    proxy = _is_proxy(request, ua)
    now = timezone.now()
    reason = bot_reason(log, kind, ip, ua, proxy, now)
    hit = TrackHit.objects.create(log=log, kind=kind, ip=ip, ua=ua, at=now, bot=reason)
    if reason:
        EmailLog.objects.filter(pk=log.pk).update(bot_hits=(log.bot_hits or 0) + 1)
        if reason == 'shared_ip':
            # The same scanner's earlier hits on other companies' emails were not people either.
            for h in TrackHit.objects.filter(ip=ip, bot='', at__gte=now - timezone.timedelta(minutes=SHARED_IP_MINUTES)) \
                    .exclude(log__to_email__iexact=log.to_email).select_related('log'):
                _undo(h, 'shared_ip')
        return False
    fields = ['user_agent']
    if ua and not log.user_agent:
        log.user_agent = ua
    if kind == 'o' or not (log.opened_count or 0):
        # A click means they opened it, even if their mail app blocked the image.
        if kind == 'c':
            hit.implied_open = True
            hit.save(update_fields=['implied_open'])
        log.opened_at = log.opened_at or now
        log.last_opened_at = now
        log.opened_count = (log.opened_count or 0) + 1
        fields += ['opened_at', 'last_opened_at', 'opened_count']
    if kind == 'c':
        log.clicks = (log.clicks or [])[-49:] + [{'url': url[:500], 'at': timezone.localtime(now).isoformat(), 'ip': ip}]
        log.clicked_count = (log.clicked_count or 0) + 1
        fields += ['clicks', 'clicked_count']
    log.save(update_fields=fields)
    return True


def open_pixel(request, token):
    """Tracking pixel — fires when email is opened. Returns 1x1 GIF."""
    log = EmailLog.objects.filter(open_token=token).first()
    if log:
        record_hit(request, log, 'o')
    response = HttpResponse(TRANSPARENT_GIF, content_type='image/gif')
    response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response['Pragma'] = 'no-cache'
    return response


def click_redirect(request, token):
    """Click tracking — log + redirect to target URL."""
    target = unquote(request.GET.get('u', '/'))
    if not (target.startswith('http://') or target.startswith('https://')):
        target = '/'
    log = EmailLog.objects.filter(open_token=token).first()
    if log:
        record_hit(request, log, 'c', target)
    return HttpResponseRedirect(target)


def inject_tracking(html_body, log, base_url=''):
    """Inject tracking pixel + rewrite links for click tracking.

    Args:
        html_body: original HTML
        log: EmailLog instance (must have open_token)
        base_url: absolute URL prefix e.g. 'http://example.com'
    Returns:
        modified HTML
    """
    token = log.ensure_token()
    pixel_url = f'{base_url}/t/o/{token}.gif'
    pixel_tag = f'<img src="{pixel_url}" width="1" height="1" style="display:block;border:0;width:1px;height:1px;" alt="" />'

    # Rewrite href links to go through click tracker
    def rewrite(match):
        full = match.group(0)
        url = match.group(1)
        # Skip mailto/tel/anchor
        low = url.lower()
        if low.startswith('mailto:') or low.startswith('tel:') or low.startswith('#'):
            return full
        # Skip already-tracked
        if '/t/c/' in url:
            return full
        from urllib.parse import quote
        return full.replace(url, f'{base_url}/t/c/{token}/?u={quote(url, safe="")}')

    body = re.sub(r'href=["\']([^"\']+)["\']', rewrite, html_body, flags=re.IGNORECASE)

    # Append pixel before </body> or at end
    if '</body>' in body.lower():
        body = re.sub(r'</body>', pixel_tag + '</body>', body, count=1, flags=re.IGNORECASE)
    else:
        body = body + pixel_tag
    return body


@admin_required
def tracking_stats(request, log_id):
    """View detailed tracking stats for one email."""
    log = get_object_or_404(EmailLog, id=log_id)
    return render(request, 'scraper/email/tracking_stats.html', {'log': log})


@csrf_exempt
def unsubscribe(request, token):
    """Opt-out landing page, and the one-click target for mail clients.

    RFC 8058 one-click arrives as a POST with no user present, so that path
    must act immediately and never show a confirmation.
    """
    log = EmailLog.objects.filter(open_token=token).first()
    if not log:
        return render(request, 'scraper/email/unsubscribed.html',
                      {'ok': False, 'email': ''}, status=404)

    if request.method == 'POST' and log.is_test:
        # A test copy: show the real confirmation, but do not block the marketer's own inbox.
        if not log.unsubscribed_at:
            log.unsubscribed_at = timezone.now()
            log.save(update_fields=['unsubscribed_at'])
        return render(request, 'scraper/email/unsubscribed.html', {'ok': True, 'email': log.to_email})

    if request.method == 'POST':
        Suppression.add(log.to_email, reason='unsubscribed',
                        place=log.place, note='One-click from email')
        if not log.unsubscribed_at:
            log.unsubscribed_at = timezone.now()
            log.save(update_fields=['unsubscribed_at'])

        # Stop any drip that is mid-flight for this lead.
        if log.place_id:
            from .models import SequenceEnrollment
            SequenceEnrollment.objects.filter(
                place_id=log.place_id, status='active'
            ).update(status='stopped', stop_reason='Unsubscribed')

        return render(request, 'scraper/email/unsubscribed.html',
                      {'ok': True, 'email': log.to_email})

    # GET — a person clicked the footer link, so confirm first.
    already = Suppression.blocks(log.to_email)
    return render(request, 'scraper/email/unsubscribe_confirm.html',
                  {'log': log, 'email': log.to_email, 'already': already})
