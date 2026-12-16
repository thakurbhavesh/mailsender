"""Email marketing dashboard: what was sent, what landed, what to do next."""
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta

from django.db.models import Count, Q
from django.shortcuts import render
from django.urls import reverse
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

    logs = EmailLog.objects.filter(is_test=False)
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

    from .autopilot import daily_brief
    from .models import WeeklyReport
    return render(request, 'scraper/marketer/dashboard.html', {
        'weekly': WeeklyReport.objects.first(),
        'brief': daily_brief(),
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


# ════════════════════════════════════════════════════════════════
# Integrations: sending accounts + AI providers
# ════════════════════════════════════════════════════════════════
import json

from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from .ai_service import (DEFAULT_MODEL, GEMINI_MODELS, GROQ_DEFAULT_MODEL, _generate,
                         fetch_available_models, groq_models, usage_stats)
from .models import AIGenerationLog, GeminiSetting


def _mask(key):
    return f'{key[:4]}••••••••{key[-4:]}' if key and len(key) > 10 else ('••••' if key else '')


def integrations(request):
    s = GeminiSetting.get()
    accounts = list(EmailAccount.objects.all())
    for a in accounts:
        a.reset_quota_if_needed()
        a.used_pct = min(100, round(100 * a.sent_today / a.daily_limit)) if a.daily_limit else 0
        a.total_sent = EmailLog.objects.filter(account=a, status='sent', is_test=False).count()
    today = usage_stats(days=1)
    return render(request, 'scraper/marketer/integrations.html', {
        'accounts': accounts, 's': s,
        'gemini_masked': _mask(s.api_key), 'groq_masked': _mask(s.groq_api_key),
        'gemini_models': GEMINI_MODELS, 'groq_default': GROQ_DEFAULT_MODEL,
        'ai_today': today,
        'ai_recent': AIGenerationLog.objects.order_by('-created_at')[:6],
        'groq_suggestions': ['llama-3.3-70b-versatile', 'llama-3.1-8b-instant', 'openai/gpt-oss-120b', 'openai/gpt-oss-20b'],
    })


@require_POST
def ai_save(request):
    s = GeminiSetting.get()
    p = request.POST
    if p.get('api_key', '').strip():
        s.api_key = p['api_key'].strip()
    if p.get('groq_api_key', '').strip():
        s.groq_api_key = p['groq_api_key'].strip()
    if p.get('clear') == 'gemini':
        s.api_key = ''
    if p.get('clear') == 'groq':
        s.groq_api_key = ''
    s.model = p.get('model', '').strip() or s.model or DEFAULT_MODEL
    s.groq_model = p.get('groq_model', '').strip() or s.groq_model or GROQ_DEFAULT_MODEL
    if p.get('provider') in dict(GeminiSetting.PROVIDERS):
        s.provider = p['provider']
    s.is_active = p.get('is_active') == 'on'
    s.save()
    messages.success(request, 'AI settings saved.')
    return redirect(reverse('email_integrations') + '#ai')


@require_POST
def ai_test(request):
    provider = request.POST.get('provider')
    if provider not in dict(GeminiSetting.PROVIDERS):
        provider = None
    text, err, usage = _generate('In one short sentence, say hello to a sales team and wish them a good day.',
                                 kind='test', only=provider)
    if err:
        return JsonResponse({'ok': False, 'error': err})
    return JsonResponse({'ok': True, 'output': text, 'usage': usage})


def ai_models(request):
    s = GeminiSetting.get()
    if request.GET.get('provider') == 'groq':
        ids, err = groq_models(s.groq_api_key) if s.groq_api_key else ([], 'Add a Groq key first.')
    else:
        ids, err = fetch_available_models() if s.api_key else ([], 'Add a Gemini key first.')
        ids = [i for i in ids if 'gemini' in i and not any(w in i for w in ('tts', 'audio', 'image', 'embedding', 'live'))]
    return JsonResponse({'ok': err is None, 'models': ids, 'error': err})


@require_POST
def ai_draft(request):
    """Write a template with AI, using merge fields so it personalises per lead."""
    from .ai_service import draft_template
    subject, body, err, usage = draft_template(
        goal=request.POST.get('goal', '').strip()[:400],
        tone=request.POST.get('tone', 'friendly and professional')[:60],
        product=request.POST.get('product', '').strip()[:600],
        audience=request.POST.get('audience', '').strip()[:120],
        length=request.POST.get('length', 'short')[:10],
        language=request.POST.get('language', 'English')[:20])
    if err:
        return JsonResponse({'ok': False, 'error': err})
    return JsonResponse({'ok': True, 'subject': subject, 'body': body, 'usage': usage})


@require_POST
def ai_subjects(request):
    from .ai_service import subject_ideas
    ideas, err = subject_ideas(request.POST.get('subject', '')[:200], request.POST.get('body', '')[:20000],
                               request.POST.get('audience', '')[:120])
    return JsonResponse({'ok': not err, 'ideas': ideas, 'error': err})


@require_POST
def ai_rewrite(request):
    from .ai_service import rewrite_body
    html, err = rewrite_body(request.POST.get('body', '')[:20000], request.POST.get('mode', ''))
    return JsonResponse({'ok': not err, 'body': html, 'error': err})


@require_POST
def ai_review(request):
    from .ai_service import review_email
    r = review_email(request.POST.get('subject', '')[:200], request.POST.get('body', '')[:20000])
    return JsonResponse({'ok': True, 'score': r['score'], 'checks': [{'ok': ok, 'text': t} for ok, t in r['checks']],
                         'tips': r['tips']})


DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']


def _best_send_time():
    """When your past emails got opened most (IST), from real sends with enough volume."""
    by_hour, by_day = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
    for sent_at, opened in (EmailLog.objects.filter(status='sent', is_test=False, sent_at__isnull=False)
                            .values_list('sent_at', 'opened_count')[:5000]):
        t = timezone.localtime(sent_at)
        for bucket, key in ((by_hour, t.hour), (by_day, t.weekday())):
            bucket[key][0] += 1
            bucket[key][1] += 1 if opened else 0
    hours = [(o / n, h, n) for h, (n, o) in by_hour.items() if n >= 15]
    days = [(o / n, d, n) for d, (n, o) in by_day.items() if n >= 15]
    if len(hours) >= 2 and max(hours)[0] > 0:
        rate, h, n = max(hours)
        day = f'{DAYS[max(days)[1]]}, ' if len(days) >= 2 and max(days)[0] > 0 else ''
        label = f'{day}{datetime(2000, 1, 1, h).strftime("%I %p").lstrip("0")}–{datetime(2000, 1, 1, (h + 1) % 24).strftime("%I %p").lstrip("0")} IST'
        return {'label': label, 'hour': h, 'why': f'{round(rate * 100)}% of emails sent at this hour were opened ({n} sent)',
                'from_data': True}
    return {'label': 'Tue–Thu, 10–11 AM IST', 'hour': 10, 'from_data': False,
            'why': 'Not enough history yet — this is the usual best window for Indian B2B inboxes'}


@require_POST
def ai_preflight(request):
    """Check a send before it goes: message quality, expected results, best time, audience risks."""
    from django.http import QueryDict
    from .ai_service import review_email
    from .email_views import filtered_leads
    tpl = EmailTemplate.objects.filter(id=request.POST.get('template_id') or 0).first()
    if not tpl:
        return JsonResponse({'ok': False, 'error': 'Pick a template first.'})
    if request.POST.get('all_matching') == '1':
        places, _ = filtered_leads(QueryDict(request.POST.get('filters', '')))
    else:
        ids = [int(i) for i in request.POST.get('ids', '').split(',') if i.isdigit()][:5000]
        places = Place.objects.filter(id__in=ids)
    places = places.exclude(email='')
    n = places.count()

    review = review_email(tpl.subject, tpl.body_html) if request.POST.get('ai') == '1' else None
    if review is None:                       # fast path: deterministic checks only, no AI call
        from .ai_service import SPAM_WORDS
        import re as _re
        plain = _re.sub(r'\s+', ' ', _re.sub(r'<[^>]+>', ' ', tpl.body_html or '')).strip()
        found = [w for w in SPAM_WORDS if w in (tpl.subject + ' ' + plain).lower()]
        checks = [(8 <= len(tpl.subject) <= 60, f'Subject {len(tpl.subject)} characters'),
                  (not found, 'No spam trigger words' if not found else 'Spam words: ' + ', '.join(found[:4])),
                  ('{{short_name}}' in tpl.body_html + tpl.subject or '{{name}}' in tpl.body_html + tpl.subject,
                   'Personalised with the company name')]
        review = {'score': round(100 * sum(ok for ok, _ in checks) / len(checks)), 'checks': checks, 'tips': []}

    # Expected results from this template's history, else from all your sends.
    hist = EmailLog.objects.filter(status='sent', is_test=False)
    t_hist = hist.filter(template=tpl)
    base, source = (t_hist, 'this template') if t_hist.count() >= 20 else (hist, 'all your past emails')
    agg = base.aggregate(n=Count('id'), o=Count('id', filter=Q(opened_count__gt=0)),
                         r=Count('id', filter=Q(replied_at__isnull=False)), f=Count('id'))
    fails = EmailLog.objects.filter(is_test=False, status='failed').count()
    total_all = hist.count() + fails
    rates = {'open': agg['o'] / agg['n'] if agg['n'] else 0.12, 'reply': agg['r'] / agg['n'] if agg['n'] else 0.01,
             'fail': fails / total_all if total_all else 0.05}
    expected = {'opens': round(n * (1 - rates['fail']) * rates['open']), 'replies': round(n * (1 - rates['fail']) * rates['reply']),
                'open_rate': round(rates['open'] * 100, 1), 'source': source if agg['n'] else 'typical cold email rates'}

    # Audience risks.
    warn = []
    unchecked = places.filter(email_status='').count()
    risky = places.filter(email_status='risky').count()
    if n and unchecked / n > 0.3:
        warn.append({'level': 'warn', 'text': f'{unchecked} of {n} emails are not verified yet — verify first to avoid bounces.',
                     'action': 'verify'})
    if risky:
        warn.append({'level': 'info', 'text': f'{risky} address{"es" if risky != 1 else ""} are on catch-all servers (may not be read).'})
    week = timezone.now() - timedelta(days=7)
    recent = places.filter(email__in=EmailLog.objects.filter(status='sent', is_test=False, sent_at__gte=week)
                           .values('to_email')).count()
    if recent:
        warn.append({'level': 'warn', 'text': f'{recent} of these got an email in the last 7 days — mailing again this soon hurts replies.'})
    free = sum(1 for e in places.values_list('email', flat=True)[:5000]
               if e.lower().endswith(('@gmail.com', '@yahoo.com', '@yahoo.co.in', '@outlook.com', '@hotmail.com')))
    if n:
        warn.append({'level': 'info', 'text': f'{free} Gmail/Yahoo and {n - free} company addresses.'})

    acc = EmailAccount.objects.filter(id=request.POST.get('account_id') or 0).first()
    quota = acc.quota_remaining if acc else 0
    if acc and n > quota:
        warn.append({'level': 'info', 'text': f'{min(n, quota)} go today; the other {n - quota} continue automatically '
                                              f'after the daily limit resets.'})

    return JsonResponse({'ok': True, 'n': n, 'score': review['score'],
                         'checks': [{'ok': bool(ok), 'text': t} for ok, t in review['checks']], 'tips': review['tips'],
                         'expected': expected, 'best_time': _best_send_time(), 'warnings': warn})


# ════════════════════════════════════════════════════════════════
# Test send: mail it to yourself, watch opens and clicks live
# ════════════════════════════════════════════════════════════════
@require_POST
def send_test(request):
    from django.core.validators import validate_email
    from django.core.exceptions import ValidationError
    from .email_service import get_default_account, send_test_copy
    to = request.POST.get('to_email', '').strip()
    try:
        validate_email(to)
    except ValidationError:
        return JsonResponse({'ok': False, 'error': 'Enter a valid email address.'})
    tpl = EmailTemplate.objects.filter(id=request.POST.get('template_id') or 0).first()
    if not tpl:
        return JsonResponse({'ok': False, 'error': 'Pick a template first.'})
    acc_id = request.POST.get('account_id')
    account = EmailAccount.objects.filter(id=acc_id, is_active=True).first() if acc_id else get_default_account()
    if not account:
        return JsonResponse({'ok': False, 'error': 'No sending account. Add one in Integrations.'})
    place = Place.objects.filter(id=request.POST.get('place_id') or 0).first() \
        or Place.objects.exclude(email='').order_by('-lead_score').first()
    log = send_test_copy(account, tpl, to, place=place)
    if log.status != 'sent':
        return JsonResponse({'ok': False, 'error': log.error_message or 'Send failed.', 'log_id': log.id})
    return JsonResponse({'ok': True, 'log_id': log.id, 'as_lead': place.name if place else '',
                         'from': account.email, 'detail_url': reverse('email_log_detail', args=[log.id])})


def _ist(iso):
    """Click times were stored in UTC before; show every one in IST."""
    from datetime import datetime
    try:
        dt = datetime.fromisoformat(iso or '')
    except ValueError:
        return ''
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.utc)
    return timezone.localtime(dt).strftime('%d %b, %H:%M:%S IST')


def log_status(request, log_id):
    log = get_object_or_404(EmailLog, id=log_id)
    fmt = lambda d: timezone.localtime(d).strftime('%d %b, %H:%M:%S IST') if d else None
    return JsonResponse({
        'status': log.status, 'error': log.error_message,
        'sent_at': fmt(log.sent_at),
        'opened': log.opened_count, 'opened_at': fmt(log.opened_at), 'last_opened_at': fmt(log.last_opened_at),
        'clicked': log.clicked_count, 'clicks': [{'url': c.get('url', '')[:120], 'at': _ist(c.get('at'))}
                                                 for c in (log.clicks or [])[-5:]],
        'bounced': log.bounced,
    })


# ════════════════════════════════════════════════════════════════
# Settings, help, search
# ════════════════════════════════════════════════════════════════
def settings_page(request):
    u = request.user
    if request.method == 'POST':
        if request.POST.get('form') == 'password':
            old, new1, new2 = (request.POST.get(k, '') for k in ('old', 'new1', 'new2'))
            if not u.check_password(old):
                messages.error(request, 'Current password is wrong.')
            elif len(new1) < 8:
                messages.error(request, 'New password needs at least 8 characters.')
            elif new1 != new2:
                messages.error(request, 'The two new passwords do not match.')
            else:
                u.set_password(new1)
                u.save()
                update_session_auth_hash(request, u)
                messages.success(request, 'Password changed.')
        else:
            u.first_name = request.POST.get('first_name', '').strip()[:150]
            u.last_name = request.POST.get('last_name', '').strip()[:150]
            u.email = request.POST.get('email', '').strip()[:254]
            u.save()
            messages.success(request, 'Profile saved.')
        return redirect('email_settings')
    return render(request, 'scraper/marketer/settings.html', {})


def help_page(request):
    from .email_service import _get_base_url
    return render(request, 'scraper/marketer/help.html', {'tracking_base': _get_base_url()})


def search(request):
    q = request.GET.get('q', '').strip()
    leads = templates = logs = []
    if q:
        leads = (Place.objects.exclude(email='').filter(Q(name__icontains=q) | Q(email__icontains=q) | Q(category__icontains=q))
                 .order_by('-lead_score')[:12])
        templates = EmailTemplate.objects.filter(Q(name__icontains=q) | Q(subject__icontains=q))[:8]
        logs = EmailLog.objects.filter(Q(to_email__icontains=q) | Q(subject__icontains=q)).order_by('-created_at')[:8]
    return render(request, 'scraper/marketer/search.html', {'q': q, 'leads': leads, 'templates': templates, 'logs': logs})


def history_live(request):
    """Opens and clicks for the rows on screen, so Email History updates without a reload."""
    ids = [int(i) for i in request.GET.get('ids', '').split(',') if i.isdigit()][:200]
    out = {}
    for l in EmailLog.objects.filter(id__in=ids).only('id', 'status', 'opened_count', 'clicked_count', 'opened_at', 'last_opened_at', 'replied_at'):
        out[l.id] = {'status': l.status, 'opened': l.opened_count, 'clicked': l.clicked_count, 'replied': bool(l.replied_at),
                     'opened_at': (l.last_opened_at or l.opened_at).isoformat() if (l.last_opened_at or l.opened_at) else None}
    return JsonResponse({'rows': out, 'at': timezone.now().isoformat()})


def analyze_page(request):
    """Full-page Website Analyzer. The work is done by the assistant's analyse endpoint."""
    return render(request, 'scraper/marketer/analyze.html', {'domain': request.GET.get('domain', '')[:200]})


# ════════════════════════════════════════════════════════════════
# AI: personal first line preview, reply drafts, weekly report
# ════════════════════════════════════════════════════════════════
@require_POST
def ai_opening_preview(request):
    """The personal first line for one lead (generated once, then cached on the lead)."""
    from .ai_features import opening_line
    p = Place.objects.filter(id=request.POST.get('place_id') or 0).exclude(email='').first()
    if not p:
        return JsonResponse({'ok': False, 'error': 'Select at least one lead.'})
    return JsonResponse({'ok': True, 'name': p.name, 'line': opening_line(p, refresh=request.POST.get('refresh') == '1')})


@require_POST
def reply_redraft(request, log_id):
    """Re-read a reply and write a fresh answer."""
    from .ai_features import classify_reply
    log = get_object_or_404(EmailLog, id=log_id, replied_at__isnull=False)
    log.reply_intent, log.reply_draft = classify_reply(log.reply_snippet, log.subject, log.to_name)
    log.save(update_fields=['reply_intent', 'reply_draft'])
    return redirect('email_log_detail', log_id=log.id)


def weekly_report(request):
    from .models import WeeklyReport
    from .weekly_report import build
    reports = list(WeeklyReport.objects.all()[:12])
    if not reports:
        reports = [build()]
    pick = request.GET.get('week')
    rep = next((r for r in reports if r.week_start.isoformat() == pick), reports[0])
    d = rep.data
    def delta(k):
        a, b = d['this'].get(k, 0), d['prev'].get(k, 0)
        return round(a - b, 1)
    return render(request, 'scraper/marketer/weekly_report.html', {
        'rep': rep, 'd': d, 'reports': reports,
        'week_end': rep.week_start + timedelta(days=6),
        'deltas': {k: delta(k) for k in ('sent', 'open_rate', 'click_rate', 'reply_rate', 'fail_rate')},
    })


@require_POST
def weekly_report_refresh(request):
    from .weekly_report import build
    rep = build(force=True)
    messages.success(request, f'Report for the week of {rep.week_start:%d %b} refreshed.')
    return redirect('email_weekly_report')
