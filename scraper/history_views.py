"""Email History: every email sent, who opened or clicked it, with filters, trends and export."""
import csv
from collections import Counter
from datetime import datetime, time, timedelta

from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from .models import Campaign, EmailLog, EmailTemplate, lead_short_name

RANGES = [('7', 'Last 7 days'), ('30', 'Last 30 days'), ('90', 'Last 90 days'), ('all', 'All time'), ('custom', 'Custom range')]
SORTS = [('latest', 'Latest first'), ('oldest', 'Oldest first'), ('opens', 'Most opened'), ('clicks', 'Most clicked')]
STATUS_TABS = [('', 'All'), ('sent', 'Delivered'), ('opened', 'Opened'), ('clicked', 'Clicked'), ('replied', 'Replied'),
               ('failed', 'Failed')]


def _period(g):
    """(start, end, key, label) in IST. end is exclusive; start None = all time."""
    tz = timezone.get_current_timezone()
    today = timezone.localdate()
    key = g('range', '30')
    if key == 'custom':
        try:
            d1 = datetime.strptime(g('from'), '%Y-%m-%d').date()
            d2 = datetime.strptime(g('to'), '%Y-%m-%d').date()
            d1, d2 = min(d1, d2), max(d1, d2)
            start = timezone.make_aware(datetime.combine(d1, time.min), tz)
            end = timezone.make_aware(datetime.combine(d2 + timedelta(days=1), time.min), tz)
            return start, end, key, f'{d1:%d %b} – {d2:%d %b %Y}'
        except ValueError:
            key = '30'
    end = timezone.make_aware(datetime.combine(today + timedelta(days=1), time.min), tz)
    if key == 'all':
        return None, end, key, 'All time'
    days = int(key) if key in ('7', '30', '90') else 30
    return end - timedelta(days=days), end, str(days), f'Last {days} days'


def _filtered(request):
    g = lambda k, d='': (request.GET.get(k) or d).strip()
    start, end, range_key, range_label = _period(g)
    f = {k: g(k) for k in ('campaign', 'template', 'kind', 'status', 'q', 'sort')}
    when = Q(sent_at__lt=end) | Q(sent_at__isnull=True, created_at__lt=end)
    if start:
        when &= Q(sent_at__gte=start) | Q(sent_at__isnull=True, created_at__gte=start)
    base = EmailLog.objects.select_related('template', 'account', 'place', 'campaign').filter(when)
    if f['campaign'].isdigit():
        base = base.filter(campaign_id=int(f['campaign']))
    if f['template'].isdigit():
        base = base.filter(template_id=int(f['template']))
    if f['kind'] == 'tests':
        base = base.filter(is_test=True)
    elif f['kind'] != 'all':                      # default: real campaign emails only
        f['kind'] = 'real'
        base = base.filter(is_test=False)
    if f['q']:
        base = base.filter(Q(to_email__icontains=f['q']) | Q(to_name__icontains=f['q']) | Q(subject__icontains=f['q']))
    logs = base
    st = f['status']
    if st == 'opened':
        logs = logs.filter(status='sent', opened_count__gt=0)
    elif st == 'replied':
        logs = logs.filter(replied_at__isnull=False)
    elif st == 'clicked':
        logs = logs.filter(status='sent', clicked_count__gt=0)
    elif st in ('sent', 'failed', 'queued'):
        logs = logs.filter(status=st)
    order = {'oldest': ['created_at'], 'opens': ['-opened_count', '-created_at'],
             'clicks': ['-clicked_count', '-created_at']}.get(f['sort'], ['-created_at'])
    if f['sort'] not in dict(SORTS):
        f['sort'] = 'latest'
    return logs.order_by(*order), base, f, (start, end, range_key, range_label)


def _rates(qs):
    sent = qs.filter(status='sent').count()
    opened = qs.filter(status='sent', opened_count__gt=0).count()
    clicked = qs.filter(status='sent', clicked_count__gt=0).count()
    failed = qs.filter(status='failed').count()
    total = sent + failed
    return {'sent': sent, 'opened': opened, 'clicked': clicked, 'failed': failed,
            'open_rate': round(100 * opened / sent, 1) if sent else 0,
            'click_rate': round(100 * clicked / sent, 1) if sent else 0,
            'fail_rate': round(100 * failed / total, 1) if total else 0}


def _delta(now, before):
    if not before:
        return None
    return round(100 * (now - before) / before)


def email_history(request):
    logs, base, f, (start, end, range_key, range_label) = _filtered(request)

    # KPI cards for the whole filtered period (status tab not applied), compared with the period before.
    cur = _rates(base)
    prev = None
    if start:
        span = end - start
        prev_q = EmailLog.objects.filter(
            Q(sent_at__gte=start - span, sent_at__lt=start) | Q(sent_at__isnull=True, created_at__gte=start - span, created_at__lt=start))
        if f['kind'] == 'tests':
            prev_q = prev_q.filter(is_test=True)
        elif f['kind'] == 'real':
            prev_q = prev_q.filter(is_test=False)
        prev = _rates(prev_q)
    delta = {k: (_delta(cur[k], prev[k]) if prev else None) for k in ('sent', 'open_rate', 'click_rate', 'fail_rate')}

    # Daily sparkline values (last 30 days of the period at most).
    days_end = timezone.localtime(end - timedelta(seconds=1)).date()
    days = [days_end - timedelta(days=i) for i in range(29, -1, -1)]
    if start:
        first = timezone.localtime(start).date()
        days = [d for d in days if d >= first] or [days_end]
    by_day = {k: Counter() for k in ('sent', 'opened', 'clicked', 'failed')}
    for s, sent_at, created, o, c in base.values_list('status', 'sent_at', 'created_at', 'opened_count', 'clicked_count'):
        d = timezone.localtime(sent_at or created).date()
        if s == 'sent':
            by_day['sent'][d] += 1
            by_day['opened'][d] += 1 if o else 0
            by_day['clicked'][d] += 1 if c else 0
        elif s == 'failed':
            by_day['failed'][d] += 1
    spark = {k: [by_day[k][d] for d in days] for k in by_day}

    counts = {
        '': base.count(), 'sent': base.filter(status='sent').count(),
        'opened': base.filter(status='sent', opened_count__gt=0).count(),
        'clicked': base.filter(status='sent', clicked_count__gt=0).count(),
        'replied': base.filter(replied_at__isnull=False).count(),
        'failed': base.filter(status='failed').count(),
    }
    try:
        per_page = int(request.GET.get('per_page', 25))
    except ValueError:
        per_page = 25
    per_page = per_page if per_page in (10, 25, 50, 100) else 25
    paginator = Paginator(logs, per_page)
    page = paginator.get_page(request.GET.get('page'))
    from .ai_features import INTENTS
    for l in page.object_list:
        l.intent_label = ' '.join(reversed(INTENTS[l.reply_intent])) if l.reply_intent in INTENTS else ''
        # A test goes to you but is personalised as a lead: name the person who received it.
        l.display_name = l.to_email.split('@')[0] if (l.is_test or not l.to_name) else lead_short_name(l.to_name)
        l.as_lead = lead_short_name(l.to_name) if l.is_test and l.to_name else ''
        l.state = ('bounced' if l.bounced else 'failed' if l.status == 'failed' else 'sending' if l.status == 'queued' else
                   'delayed' if (l.bounce_reason or '').startswith('Delayed') and not (l.opened_count or l.clicked_count) else
                   'replied' if l.replied_at else 'clicked' if l.clicked_count else 'opened' if l.opened_count else 'delivered')

    params = request.GET.copy()
    params.pop('page', None)
    tab_params = params.copy()
    tab_params.pop('status', None)
    window = list(range(max(1, page.number - 2), min(paginator.num_pages, page.number + 2) + 1))
    campaign = Campaign.objects.filter(id=int(f['campaign'])).first() if f['campaign'].isdigit() else None
    advanced = any(f[k] for k in ('campaign', 'template', 'q')) or f['kind'] != 'real' or f['sort'] != 'latest' or range_key == 'custom'

    return render(request, 'scraper/email_history.html', {
        'page': page, 'f': f, 'cur': cur, 'delta': delta, 'spark': spark, 'counts': counts,
        'tabs': [(k, label, counts[k]) for k, label in STATUS_TABS],
        'ranges': RANGES, 'sorts': SORTS, 'range_key': range_key, 'range_label': range_label,
        'date_from': timezone.localtime(start).date().isoformat() if start else '',
        'date_to': timezone.localtime(end - timedelta(seconds=1)).date().isoformat(),
        'campaigns': Campaign.objects.order_by('-created_at')[:50],
        'templates': EmailTemplate.objects.order_by('name'),
        'campaign': campaign, 'advanced': advanced, 'per_page': per_page,
        'qs': params.urlencode(), 'tab_qs': tab_params.urlencode(), 'page_window': window,
        'tests_count': EmailLog.objects.filter(is_test=True).count(),
    })


def history_export(request):
    """CSV of exactly what the current filters show."""
    logs, _, _, (_, _, _, label) = _filtered(request)
    resp = HttpResponse(content_type='text/csv; charset=utf-8')
    resp['Content-Disposition'] = f'attachment; filename="email-report-{timezone.localdate():%Y-%m-%d}.csv"'
    resp.write('﻿')                                   # Excel opens UTF-8 correctly
    w = csv.writer(resp)
    w.writerow(['Recipient', 'Email', 'Subject', 'Template', 'Campaign', 'From', 'Status', 'Opens', 'First opened (IST)',
                'Clicks', 'Sent (IST)', 'Test', 'Error'])
    fmt = lambda d: timezone.localtime(d).strftime('%Y-%m-%d %H:%M') if d else ''
    for l in logs.iterator(chunk_size=500):
        w.writerow([l.to_name, l.to_email, l.subject, l.template.name if l.template else '',
                    l.campaign.name if l.campaign else '', l.account.email if l.account else '',
                    'bounced' if l.bounced else l.status, l.opened_count, fmt(l.opened_at), l.clicked_count,
                    fmt(l.sent_at or l.created_at), 'yes' if l.is_test else '', l.error_message[:200]])
    return resp


def check_bounces(request):
    """Read the sending inboxes for bounce notices now (POST)."""
    from django.contrib import messages
    from django.shortcuts import redirect
    from .email_bounces import sync_all
    if request.method != 'POST':
        return redirect('email_history')
    results = sync_all(days=30)
    hard = sum(r['hard'] for r in results)
    soft = sum(r['soft'] for r in results)
    errors = [f"{r['account']}: {r['error']}" for r in results if r['error']]
    from .email_replies import sync_all as sync_replies
    rep = sync_replies(days=30)
    replies = sum(r['replies'] for r in rep)
    errors += [f"{r['account']} (replies): {r['error']}" for r in rep if r['error']]
    if replies:
        messages.success(request, f'💬 {replies} new repl{"ies" if replies != 1 else "y"} found — the leads are marked Replied '
                                  'and taken out of follow-ups.')
    if hard or soft:
        messages.success(request, f'Checked the inboxes: {hard} email{"s" if hard != 1 else ""} bounced (now marked Failed and blocked), '
                                  f'{soft} delayed (Gmail is still retrying).')
    elif not errors:
        messages.success(request, 'Checked the inboxes: no new bounces.')
    for e in errors:
        messages.error(request, e)
    return redirect(request.META.get('HTTP_REFERER') or 'email_history')
