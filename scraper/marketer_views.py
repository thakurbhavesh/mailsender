"""Email marketing dashboard: what was sent, what landed, what to do next."""
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta

from django.db.models import Count, Q
from django.shortcuts import render
from django.utils import timezone

from .email_views import _template_icon
from .models import EmailAccount, EmailLog, EmailTemplate, Place, Suppression

RANGES = [('today', 'Today'), ('7d', '7 Days'), ('30d', '30 Days'), ('90d', '90 Days')]
RANGE_DAYS = {'7d': 7, '30d': 30, '90d': 90}


def _period(request):
    """Return (start, end, label, key, hourly) for the chosen range, in local time."""
    tz = timezone.get_current_timezone()
    today = timezone.localdate()
    key = request.GET.get('range', '30d')
    if key == 'custom':
        try:
            d1 = datetime.strptime(request.GET.get('from', ''), '%Y-%m-%d').date()
            d2 = datetime.strptime(request.GET.get('to', ''), '%Y-%m-%d').date()
            if d1 > d2:
                d1, d2 = d2, d1
            d1 = max(d1, d2 - timedelta(days=365))
            start = timezone.make_aware(datetime.combine(d1, time.min), tz)
            end = timezone.make_aware(datetime.combine(d2 + timedelta(days=1), time.min), tz)
            return start, end, f'{d1:%d %b} – {d2:%d %b %Y}', key, d1 == d2
        except ValueError:
            key = '30d'
    if key == 'today':
        start = timezone.make_aware(datetime.combine(today, time.min), tz)
        return start, start + timedelta(days=1), 'Today', key, True
    days = RANGE_DAYS.get(key, 30)
    if key not in RANGE_DAYS:
        key = '30d'
    end = timezone.make_aware(datetime.combine(today + timedelta(days=1), time.min), tz)
    return end - timedelta(days=days), end, f'Last {days} days', key, False


def _metrics(logs):
    sent = logs.filter(status='sent')
    n_sent = sent.count()
    opened = sent.filter(opened_count__gt=0).count()
    clicked = sent.filter(clicked_count__gt=0).count()
    return {
        'sent': n_sent,
        'opened': opened,
        'clicked': clicked,
        'failed': logs.filter(status='failed').count(),
        'bounced': sent.filter(bounced=True).count(),
        'open_rate': round(100 * opened / n_sent, 1) if n_sent else 0,
        'click_rate': round(100 * clicked / n_sent, 1) if n_sent else 0,
        'ctor': round(100 * clicked / opened, 1) if opened else 0,
    }


def _delta(now, before):
    """Percent change, or None when there is nothing to compare against."""
    if not before:
        return None
    return round(100 * (now - before) / before)


def email_dashboard(request):
    start, end, label, range_key, hourly = _period(request)
    span = end - start
    account_id = request.GET.get('account', '')
    template_id = request.GET.get('template', '')

    logs = EmailLog.objects.all()
    if account_id.isdigit():
        logs = logs.filter(account_id=int(account_id))
    if template_id.isdigit():
        logs = logs.filter(template_id=int(template_id))

    in_range = Q(sent_at__gte=start, sent_at__lt=end) | Q(sent_at__isnull=True, created_at__gte=start, created_at__lt=end)
    cur = _metrics(logs.filter(in_range))
    prev_q = (Q(sent_at__gte=start - span, sent_at__lt=start) |
              Q(sent_at__isnull=True, created_at__gte=start - span, created_at__lt=start))
    prev = _metrics(logs.filter(prev_q))

    # ── Series: one bucket per hour (single day) or per day ──
    tz = timezone.get_current_timezone()
    step = timedelta(hours=1) if hourly else timedelta(days=1)
    buckets = []
    t = start
    while t < end:
        buckets.append(t)
        t += step

    def key_of(dt):
        dt = timezone.localtime(dt, tz)
        return dt.replace(minute=0, second=0, microsecond=0) if hourly else dt.date()

    sent_c, open_c, click_c = Counter(), Counter(), Counter()
    for dt in logs.filter(status='sent', sent_at__gte=start, sent_at__lt=end).values_list('sent_at', flat=True):
        sent_c[key_of(dt)] += 1
    for dt in logs.filter(opened_at__gte=start, opened_at__lt=end).values_list('opened_at', flat=True):
        open_c[key_of(dt)] += 1
    for clicks in logs.filter(clicked_count__gt=0, sent_at__gte=start - timedelta(days=90)).values_list('clicks', flat=True):
        for c in clicks or []:
            try:
                dt = datetime.fromisoformat(c.get('at', ''))
            except (TypeError, ValueError, AttributeError):
                continue
            if timezone.is_naive(dt):
                dt = timezone.make_aware(dt, tz)
            if start <= dt < end:
                click_c[key_of(dt)] += 1
    series = []
    for b in buckets:
        k = key_of(b)
        series.append({
            'label': timezone.localtime(b, tz).strftime('%H:%M' if hourly else '%d %b'),
            'sent': sent_c[k], 'opened': open_c[k], 'clicked': click_c[k],
        })

    # Sparklines for the KPI tiles reuse the same buckets.
    spark = {k: [p[k] for p in series] for k in ('sent', 'opened', 'clicked')}
    spark['ctr'] = [round(100 * p['clicked'] / p['sent'], 1) if p['sent'] else 0 for p in series]

    # ── Templates overview & performance ──
    templates = list(EmailTemplate.objects.all())
    for t in templates:
        t.icon = _template_icon(t.name)
    active = sum(1 for t in templates if t.is_active)
    perf = (logs.filter(in_range, status='sent', template__isnull=False)
            .values('template_id', 'template__name')
            .annotate(sent=Count('id'),
                      opened=Count('id', filter=Q(opened_count__gt=0)),
                      clicked=Count('id', filter=Q(clicked_count__gt=0)))
            .order_by('-sent')[:6])
    perf = [dict(p, open_rate=round(100 * p['opened'] / p['sent']) if p['sent'] else 0,
                 click_rate=round(100 * p['clicked'] / p['sent']) if p['sent'] else 0) for p in perf]
    for p in perf:
        p['bar'] = p['open_rate']

    # ── Recent activity (newest first, mixed sources) ──
    activity = []
    # Bulk sends become one line per template per minute.
    batches = defaultdict(lambda: {'n': 0})
    for lg in logs.filter(status='sent').select_related('template').order_by('-sent_at')[:300]:
        m = timezone.localtime(lg.sent_at, tz).replace(second=0, microsecond=0)
        b = batches[(lg.template.name if lg.template else 'Custom message', m)]
        b['n'] += 1
        b['at'] = lg.sent_at
    for (name, _), b in batches.items():
        activity.append({'kind': 'sent', 'at': b['at'],
                         'text': f'“{name}” sent to {b["n"]} lead{"s" if b["n"] != 1 else ""}'})
    for lg in logs.filter(opened_at__isnull=False).order_by('-last_opened_at')[:8]:
        activity.append({'kind': 'open', 'at': lg.last_opened_at or lg.opened_at,
                         'text': f'{lg.to_name or lg.to_email} opened “{lg.subject[:48]}”'})
    for lg in logs.filter(clicked_count__gt=0).order_by('-sent_at')[:8]:
        last = (lg.clicks or [{}])[-1]
        try:
            at = datetime.fromisoformat(last.get('at', ''))
        except (TypeError, ValueError):
            at = lg.sent_at
        activity.append({'kind': 'click', 'at': at,
                         'text': f'{lg.to_name or lg.to_email} clicked a link'})
    for lg in logs.filter(status='failed').order_by('-created_at')[:5]:
        activity.append({'kind': 'fail', 'at': lg.created_at,
                         'text': f'Failed to {lg.to_email}: {lg.error_message[:50]}'})
    new_leads = (Place.objects.exclude(email='').filter(created_at__gte=timezone.now() - timedelta(days=14))
                 .extra(select={'d': 'date(created_at)'}).values('d').annotate(n=Count('id')).order_by('-d')[:4])
    for row in new_leads:
        d = row['d'] if not isinstance(row['d'], str) else datetime.strptime(row['d'], '%Y-%m-%d').date()
        activity.append({'kind': 'lead', 'at': timezone.make_aware(datetime.combine(d, time(12)), tz),
                         'text': f'{row["n"]} new lead{"s" if row["n"] != 1 else ""} with email added'})
    for t in sorted(templates, key=lambda t: t.updated_at, reverse=True)[:3]:
        activity.append({'kind': 'template', 'at': t.updated_at, 'text': f'Template “{t.name}” updated'})
    activity = sorted((a for a in activity if a['at']), key=lambda a: a['at'], reverse=True)[:8]

    # ── Pipeline & sending capacity ──
    with_email = Place.objects.exclude(email='')
    mailed_ids = EmailLog.objects.filter(status='sent', place__isnull=False).values('place_id')
    accounts = list(EmailAccount.objects.filter(is_active=True))
    for a in accounts:
        a.reset_quota_if_needed()
        a.used_pct = min(100, round(100 * a.sent_today / a.daily_limit)) if a.daily_limit else 0
    pipeline = {
        'with_email': with_email.count(),
        'never_mailed': with_email.exclude(id__in=mailed_ids).count(),
        'unsubscribed': Suppression.objects.count(),
        'quota_left': sum(a.quota_remaining for a in accounts),
    }

    name = request.user.get_full_name() or request.user.username
    hour = timezone.localtime().hour
    greeting = 'Good Morning' if hour < 12 else 'Good Afternoon' if hour < 17 else 'Good Evening'

    return render(request, 'scraper/marketer/dashboard.html', {
        'greeting': greeting, 'name': name,
        'range_key': range_key, 'range_label': label, 'ranges': RANGES,
        'date_from': timezone.localtime(start, tz).date().isoformat(),
        'date_to': (timezone.localtime(end, tz) - timedelta(seconds=1)).date().isoformat(),
        'account_id': account_id, 'template_id': template_id,
        'accounts': accounts, 'templates': templates,
        'cur': cur, 'prev': prev,
        'delta': {k: _delta(cur[k], prev[k]) for k in ('sent', 'opened', 'clicked')},
        'delta_ctr': round(cur['click_rate'] - prev['click_rate'], 1) if prev['sent'] else None,
        'delta_ctr_abs': abs(round(cur['click_rate'] - prev['click_rate'], 1)) if prev['sent'] else None,
        'series': series, 'spark': spark, 'hourly': hourly,
        'tpl_total': len(templates), 'tpl_active': active, 'tpl_inactive': len(templates) - active,
        'tpl_active_pct': round(100 * active / len(templates)) if templates else 0,
        'tpl_cards': [t for t in templates if t.is_active][:4],
        'perf': perf, 'activity': activity, 'pipeline': pipeline,
        'has_filters': bool(account_id or template_id),
    })
