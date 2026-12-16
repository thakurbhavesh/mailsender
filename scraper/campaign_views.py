"""Campaigns: a list of every bulk send and a report page for each one."""
import re
from datetime import timedelta

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import Campaign, EmailLog, Place, lead_short_name

ACTIVE = ('scheduled', 'sending', 'paused', 'held', 'testing')
STATUS_TABS = [('', 'All'), ('active', 'Active'), ('scheduled', 'Scheduled'), ('sent', 'Completed'),
               ('cancelled', 'Cancelled')]


def _stats(campaigns):
    """Attach sent/failed/opened/clicked numbers to each campaign with one query."""
    ids = [c.id for c in campaigns]
    rows = (EmailLog.objects.filter(campaign_id__in=ids).values('campaign_id')
            .annotate(sent=Count('id', filter=Q(status='sent')), failed=Count('id', filter=Q(status='failed')),
                      opened=Count('id', filter=Q(status='sent', opened_count__gt=0)),
                      clicked=Count('id', filter=Q(status='sent', clicked_count__gt=0)),
                      replied=Count('id', filter=Q(replied_at__isnull=False))))
    by = {r['campaign_id']: r for r in rows}
    for c in campaigns:
        r = by.get(c.id, {})
        c.sent, c.failed = r.get('sent', 0), r.get('failed', 0)
        c.opened, c.clicked, c.replied = r.get('opened', 0), r.get('clicked', 0), r.get('replied', 0)
        c.reply_rate = round(100 * c.replied / c.sent, 1) if c.sent else 0
        c.done = c.sent + c.failed
        c.pending = max(c.total - c.done, 0) if c.status != 'cancelled' else 0
        c.pct = min(100, round(100 * c.done / c.total)) if c.total else 0
        c.open_rate = round(100 * c.opened / c.sent, 1) if c.sent else 0
        c.click_rate = round(100 * c.clicked / c.sent, 1) if c.sent else 0
        c.fail_rate = round(100 * c.failed / c.done, 1) if c.done else 0
        c.is_active = c.status in ACTIVE
    return campaigns


def _json(c):
    return {'id': c.id, 'status': c.status, 'status_label': c.get_status_display(), 'done': c.done,
            'total': c.total, 'pct': c.pct, 'sent': c.sent, 'failed': c.failed, 'opened': c.opened,
            'clicked': c.clicked, 'open_rate': c.open_rate, 'click_rate': c.click_rate, 'pending': c.pending,
            'replied': c.replied, 'reply_rate': c.reply_rate}


def campaign_list(request):
    tab = request.GET.get('status', '')
    q = (request.GET.get('q') or '').strip()
    base = Campaign.objects.select_related('template', 'account', 'created_by')
    if q:
        base = base.filter(Q(name__icontains=q) | Q(audience__icontains=q) | Q(template__name__icontains=q))
    counts = base.aggregate(all=Count('id'), active=Count('id', filter=Q(status__in=ACTIVE)),
                            scheduled=Count('id', filter=Q(status='scheduled')),
                            sent=Count('id', filter=Q(status='sent')),
                            cancelled=Count('id', filter=Q(status='cancelled')))
    qs = base
    if tab == 'active':
        qs = qs.filter(status__in=ACTIVE)
    elif tab in ('scheduled', 'sent', 'cancelled'):
        qs = qs.filter(status=tab)
    else:
        tab = ''
    page = Paginator(qs, 15).get_page(request.GET.get('page'))
    _stats(page.object_list)

    # Totals across every campaign (not just this page), last 30 days vs all time.
    logs = EmailLog.objects.filter(campaign__isnull=False, is_test=False)
    agg = logs.aggregate(sent=Count('id', filter=Q(status='sent')), failed=Count('id', filter=Q(status='failed')),
                         opened=Count('id', filter=Q(status='sent', opened_count__gt=0)),
                         clicked=Count('id', filter=Q(status='sent', clicked_count__gt=0)))
    s = agg['sent']
    kpi = {
        'campaigns': counts['all'], 'active': counts['active'], 'sent': s, 'failed': agg['failed'],
        'open_rate': round(100 * agg['opened'] / s, 1) if s else 0, 'opened': agg['opened'],
        'click_rate': round(100 * agg['clicked'] / s, 1) if s else 0, 'clicked': agg['clicked'],
        'fail_rate': round(100 * agg['failed'] / (s + agg['failed']), 1) if (s + agg['failed']) else 0,
    }
    # Best campaign by open rate (needs at least 10 delivered to be meaningful).
    best = None
    finished = _stats(list(Campaign.objects.filter(status__in=('sent', 'sending', 'paused'))[:60]))
    ranked = [c for c in finished if c.sent >= 10]
    if ranked:
        best = max(ranked, key=lambda c: (c.open_rate + 2 * c.click_rate, c.sent))

    tabs = [(k, label, counts['all' if not k else k]) for k, label in STATUS_TABS]
    params = request.GET.copy()
    params.pop('page', None)
    return render(request, 'scraper/campaigns/list.html', {
        'page': page, 'tabs': tabs, 'tab': tab, 'q': q, 'kpi': kpi, 'best': best,
        'qs': params.urlencode(), 'any_active': any(c.is_active for c in page.object_list),
    })


RECIPIENT_TABS = [('', 'All'), ('delivered', 'Delivered'), ('opened', 'Opened'), ('unopened', 'Not opened'),
                  ('clicked', 'Clicked'), ('replied', 'Replied'), ('failed', 'Failed'), ('pending', 'Not sent yet')]
RECIPIENT_SORTS = [('newest', 'Latest sent first'), ('oldest', 'First sent first'), ('opens', 'Most opens'),
                   ('clicks', 'Most clicks'), ('name', 'Name A–Z')]
FREE_MAIL = ('gmail.com', 'yahoo.com', 'yahoo.co.in', 'hotmail.com', 'outlook.com', 'rediffmail.com', 'icloud.com')


def _recipient_filters(params):
    g = lambda k: (params.get(k) or '').strip()
    f = {'show': g('show'), 'q': g('q'), 'city': g('city'), 'mail': g('mail'), 'reason': g('reason'),
         'sort': g('sort') or 'newest'}
    if f['show'] not in dict(RECIPIENT_TABS):
        f['show'] = ''
    if f['sort'] not in dict(RECIPIENT_SORTS):
        f['sort'] = 'newest'
    return f


def _mail_q(prefix, kind):
    """Q for free-mail (gmail etc.) vs business-domain addresses."""
    q = Q()
    for d in FREE_MAIL:
        q |= Q(**{prefix + '__iendswith': '@' + d})
    return q if kind == 'free' else ~q


def _filter_logs(c, f):
    logs = EmailLog.objects.filter(campaign=c).select_related('place')
    show = f['show']
    if show == 'delivered':
        logs = logs.filter(status='sent')
    elif show == 'opened':
        logs = logs.filter(status='sent', opened_count__gt=0)
    elif show == 'unopened':
        logs = logs.filter(status='sent', opened_count=0)
    elif show == 'clicked':
        logs = logs.filter(status='sent', clicked_count__gt=0)
    elif show == 'replied':
        logs = logs.filter(replied_at__isnull=False)
    elif show == 'failed':
        logs = logs.filter(status='failed')
    if f['q']:
        logs = logs.filter(Q(to_email__icontains=f['q']) | Q(to_name__icontains=f['q']))
    if f['city']:
        logs = logs.filter(place__city__iexact=f['city'])
    if f['mail'] in ('free', 'business'):
        logs = logs.filter(_mail_q('to_email', f['mail']))
    if f['reason']:
        logs = logs.filter(status='failed', error_message__icontains=f['reason'])
    order = {'oldest': ['sent_at', 'id'], 'opens': ['-opened_count', '-sent_at'], 'clicks': ['-clicked_count', '-sent_at'],
             'name': ['to_name', 'to_email']}.get(f['sort'], ['-sent_at', '-id'])
    return logs.order_by(*order)


def _state(l):
    return ('bounced' if l.bounced else 'failed' if l.status == 'failed' else 'sending' if l.status == 'queued'
            else 'replied' if l.replied_at else 'clicked' if l.clicked_count else 'opened' if l.opened_count else 'delivered')


def _pending_places(c, f):
    sent_ids = set(EmailLog.objects.filter(campaign=c).values_list('place_id', flat=True))
    ids = [pid for pid in c.place_ids if pid not in sent_ids]
    places = Place.objects.filter(id__in=ids)
    if f['q']:
        places = places.filter(Q(name__icontains=f['q']) | Q(email__icontains=f['q']))
    if f['city']:
        places = places.filter(city__iexact=f['city'])
    if f['mail'] in ('free', 'business'):
        places = places.filter(_mail_q('email', f['mail']))
    return places.order_by('name').only('id', 'name', 'email', 'city', 'state')


def _timeline(c):
    """Sends and first opens over time (IST). 10-minute buckets for short runs, hours for longer ones."""
    if not c.started_at:
        return [], ''
    end = timezone.localtime(c.finished_at or timezone.now())
    start = timezone.localtime(c.started_at)
    span = (end - start).total_seconds()
    step = 600 if span <= 3 * 3600 else 3600
    start = start.replace(second=0, microsecond=0, minute=(start.minute // 10) * 10 if step == 600 else 0)
    n = min(int((end - start).total_seconds() // step) + 1, 48)
    # Opens keep coming after sending ends: stretch the window to include them (still capped).
    rows = list(EmailLog.objects.filter(campaign=c).values_list('sent_at', 'opened_at'))
    last_open = max((timezone.localtime(o) for _, o in rows if o), default=None)
    if last_open:
        n = min(max(n, int((last_open - start).total_seconds() // step) + 1), 48)
    sends, opens = [0] * n, [0] * n
    for sent_at, opened_at in rows:
        for arr, t in ((sends, sent_at), (opens, opened_at)):
            if t:
                k = int((timezone.localtime(t) - start).total_seconds() // step)
                if 0 <= k < n:
                    arr[k] += 1
    fmt = '%d %b %H:%M'
    return ([{'label': (start + timedelta(seconds=step * k)).strftime(fmt), 'sent': sends[k], 'opened': opens[k]}
             for k in range(n)], 'per 10 minutes' if step == 600 else 'per hour')


def campaign_detail(request, campaign_id):
    c = get_object_or_404(Campaign.objects.select_related('template', 'account', 'created_by'), id=campaign_id)
    _stats([c])
    f = _recipient_filters(request.GET)
    tab = f['show']
    tab_counts = {'': c.total, 'delivered': c.sent, 'opened': c.opened, 'unopened': c.sent - c.opened,
                  'clicked': c.clicked, 'replied': c.replied, 'failed': c.failed, 'pending': c.pending}

    if tab == 'pending':
        page = Paginator(_pending_places(c, f), 25).get_page(request.GET.get('page'))
    else:
        page = Paginator(_filter_logs(c, f), 25).get_page(request.GET.get('page'))
        for l in page.object_list:
            l.display = lead_short_name(l.to_name) if l.to_name else l.to_email.split('@')[0]
            l.state = _state(l)

    cities = (Place.objects.filter(id__in=c.place_ids).exclude(city='').exclude(city__isnull=True)
              .values('city').annotate(n=Count('id')).order_by('-n', 'city')[:60])
    timeline, bucket = _timeline(c)
    followups = _stats(list(c.followups.all()))
    ab = None
    if c.subject_b:
        rows = {r['variant']: r for r in EmailLog.objects.filter(campaign=c, status='sent', variant__in=('A', 'B'))
                .values('variant').annotate(n=Count('id'), o=Count('id', filter=Q(opened_count__gt=0)),
                                            r=Count('id', filter=Q(replied_at__isnull=False)))}
        ab = {'variants': [{'key': v, 'subject': c.subject_a if v == 'A' else c.subject_b,
                            'sent': rows.get(v, {}).get('n', 0), 'opened': rows.get(v, {}).get('o', 0),
                            'replied': rows.get(v, {}).get('r', 0),
                            'rate': _rate(rows.get(v, {}).get('o', 0), rows.get(v, {}).get('n', 0))} for v in 'AB'],
              'winner': c.ab_winner, 'decide_at': c.ab_decide_at, 'split_only': c.ab_test_count >= c.total}
        if not ab['winner'] and ab['split_only'] and c.status in ('sent', 'cancelled'):
            from .campaign_ai import ab_verdict
            a, b = ab['variants']
            ab['leader'] = ab_verdict(a['sent'], a['opened'], b['sent'], b['opened'])
            ab['too_close'] = not ab['leader']
        # Show subjects the way recipients saw them (merge fields filled with a real lead).
        sample = Place.objects.filter(id__in=c.place_ids[:1]).first()
        if sample:
            from .models import lead_context
            ctx = lead_context(sample)
            for v in ab['variants']:
                v['shown'] = re.sub(r'\{\{\s*(\w+)\s*\}\}', lambda m: str(ctx.get(m.group(1), m.group(0))), v['subject'])
    from .ai_features import INTENTS
    segments = _followup_segments(c)
    from .models import EmailAccount, EmailTemplate
    tpls = list(EmailTemplate.objects.filter(is_active=True).order_by('name'))
    hint = re.compile(r'follow|last note|opened|reminder|checking in|bump|re:', re.I)
    tpls.sort(key=lambda t: (not hint.search(t.name), t.name.lower()))
    tomorrow = timezone.localtime() + timedelta(days=3)

    # Which links people clicked.
    links = {}
    for clicks in EmailLog.objects.filter(campaign=c, clicked_count__gt=0).values_list('clicks', flat=True):
        for k in clicks or []:
            u = (k.get('url') or '').split('?')[0]
            if u.startswith('http'):
                links[u] = links.get(u, 0) + 1
    links = sorted(links.items(), key=lambda x: -x[1])[:6]

    # Why emails failed.
    reasons = {}
    for msg in EmailLog.objects.filter(campaign=c, status='failed').values_list('error_message', flat=True):
        r = (msg or 'Unknown error').replace('Bounced: ', '')[:60]
        reasons[r] = reasons.get(r, 0) + 1
    reasons = sorted(reasons.items(), key=lambda x: -x[1])[:5]

    params = request.GET.copy()
    params.pop('page', None)
    tab_params = params.copy()
    tab_params.pop('show', None)
    tab_params.pop('reason', None)
    narrowed = any(f[k] for k in ('q', 'city', 'mail', 'reason'))
    return render(request, 'scraper/campaigns/detail.html', {
        'c': c, 'page': page, 'tab': tab, 'is_pending_tab': tab == 'pending', 'f': f, 'narrowed': narrowed,
        'tabs': [(k, label, tab_counts[k]) for k, label in RECIPIENT_TABS],
        'sorts': RECIPIENT_SORTS, 'cities': cities, 'bucket': bucket, 'followups': followups,
        'segments': segments, 'fu_templates': tpls, 'ab': ab, 'intents': INTENTS,
        'first_subject': re.sub(r'^(\s*re:\s*)+', '', EmailLog.objects.filter(campaign=c, status='sent')
                                .values_list('subject', flat=True).first() or '', flags=re.I), 'fu_hint_ids': [t.id for t in tpls if hint.search(t.name)],
        'accounts': EmailAccount.objects.filter(is_active=True),
        'fu_default_at': tomorrow.replace(hour=11, minute=0).strftime('%Y-%m-%dT%H:%M'),
        'qs': params.urlencode(), 'tab_qs': tab_params.urlencode(), 'timeline': timeline,
        'links': links, 'reasons': reasons,
        'eta_minutes': max(1, -(-c.pending * (c.throttle + 1) // 60)) if c.pending else 0,
    })


def campaign_live(request):
    """Progress numbers for the given campaign ids (or the 20 newest)."""
    ids = [int(i) for i in request.GET.get('ids', '').split(',') if i.isdigit()][:50]
    qs = Campaign.objects.filter(id__in=ids) if ids else Campaign.objects.all()[:20]
    return JsonResponse({'campaigns': [_json(c) for c in _stats(list(qs))]})


def _back(request, c):
    nxt = request.POST.get('next', '')
    if nxt.startswith('/email/'):
        return redirect(nxt)
    return redirect('campaign_detail', campaign_id=c.id)


@require_POST
def campaign_pause(request, campaign_id):
    c = get_object_or_404(Campaign, id=campaign_id)
    if c.status in ('scheduled', 'sending', 'paused', 'testing'):
        Campaign.objects.filter(id=c.id).update(status='held', run_token='', last_activity=timezone.now())
        messages.success(request, f'“{c.name}” paused. Nothing more will be sent until you resume it.')
    return _back(request, c)


@require_POST
def campaign_resume(request, campaign_id):
    from .email_service import start_campaign
    c = get_object_or_404(Campaign, id=campaign_id)
    if c.status != 'held':
        return _back(request, c)
    if c.scheduled_for and c.scheduled_for > timezone.now() and not c.started_at:
        Campaign.objects.filter(id=c.id, status='held').update(status='scheduled')
        messages.success(request, f'“{c.name}” is scheduled again for '
                                  f'{timezone.localtime(c.scheduled_for):%d %b, %I:%M %p} IST.')
    else:
        Campaign.objects.filter(id=c.id, status='held').update(status='paused')
        c.refresh_from_db()
        start_campaign(c)
        messages.success(request, f'“{c.name}” resumed. Remaining emails are going out now.')
    return _back(request, c)


@require_POST
def campaign_cancel(request, campaign_id):
    c = get_object_or_404(Campaign, id=campaign_id)
    if c.status in ACTIVE:
        Campaign.objects.filter(id=c.id).update(status='cancelled', run_token='', finished_at=timezone.now())
        messages.success(request, f'“{c.name}” cancelled. Emails already sent stay sent.')
    return _back(request, c)


@require_POST
def campaign_rename(request, campaign_id):
    c = get_object_or_404(Campaign, id=campaign_id)
    name = (request.POST.get('name') or '').strip()[:160]
    if name:
        Campaign.objects.filter(id=c.id).update(name=name)
        messages.success(request, 'Campaign renamed.')
    return _back(request, c)


def campaign_export(request, campaign_id):
    """CSV of the recipients as currently filtered on the report page."""
    import csv
    from django.http import HttpResponse
    c = get_object_or_404(Campaign, id=campaign_id)
    f = _recipient_filters(request.GET)
    resp = HttpResponse(content_type='text/csv; charset=utf-8')
    safe = ''.join(ch if ch.isalnum() else '-' for ch in c.name)[:50].strip('-') or 'campaign'
    resp['Content-Disposition'] = f'attachment; filename="{safe}-{f["show"] or "all"}.csv"'
    resp.write('\ufeff')                    # Excel opens UTF-8 correctly with a BOM
    w = csv.writer(resp)
    tsv = lambda t: timezone.localtime(t).strftime('%Y-%m-%d %H:%M') if t else ''
    if f['show'] == 'pending':
        w.writerow(['Lead', 'Email', 'City', 'State', 'Status'])
        for p in _pending_places(c, f):
            w.writerow([p.name, p.email, p.city or '', p.state or '', 'Not sent yet'])
        return resp
    w.writerow(['Lead', 'Email', 'City', 'Status', 'Reason', 'Opens', 'First opened (IST)', 'Clicks',
                'Sent (IST)', 'Lead page'])
    base = request.build_absolute_uri('/')[:-1]
    for l in _filter_logs(c, f).iterator():
        w.writerow([l.to_name, l.to_email, l.place.city if l.place else '', _state(l).capitalize(),
                    (l.error_message or '').replace('Bounced: ', ''), l.opened_count, tsv(l.opened_at),
                    l.clicked_count, tsv(l.sent_at), f'{base}/lead/{l.place_id}/' if l.place_id else ''])
    return resp


FOLLOWUP_SEGMENTS = [
    ('unopened', 'Didn’t open', 'Delivered but never opened — try a new subject line'),
    ('opened', 'Opened, no reply', 'They read it — a short nudge often gets the reply'),
    ('clicked', 'Clicked, no reply', 'Most interested — offer a demo or a call'),
    ('noreply', 'Everyone who hasn’t replied', 'All delivered recipients except those who answered'),
]


def _followup_logs(c, segment):
    """Delivered emails of this campaign whose recipient has not replied (to anything)."""
    replied = EmailLog.objects.filter(replied_at__isnull=False).values('to_email')
    logs = (EmailLog.objects.filter(campaign=c, status='sent', is_test=False)
            .exclude(to_email__in=replied).exclude(place__isnull=True))
    from .models import Suppression
    logs = logs.exclude(to_email__in=Suppression.objects.values('email'))
    if segment == 'unopened':
        logs = logs.filter(opened_count=0)
    elif segment == 'opened':
        logs = logs.filter(opened_count__gt=0)
    elif segment == 'clicked':
        logs = logs.filter(clicked_count__gt=0)
    return logs


def _followup_segments(c):
    return [{'key': k, 'label': label, 'hint': hint, 'n': _followup_logs(c, k).count()}
            for k, label, hint in FOLLOWUP_SEGMENTS]


@require_POST
def campaign_followup(request, campaign_id):
    """Create a follow-up campaign for one segment of this campaign, now or later."""
    from datetime import datetime
    from .email_views import queue_campaign
    from .models import EmailAccount
    c = get_object_or_404(Campaign, id=campaign_id)
    seg = request.POST.get('segment', 'unopened')
    if seg not in dict((k, 1) for k, *_ in FOLLOWUP_SEGMENTS):
        seg = 'unopened'
    account = EmailAccount.objects.filter(id=request.POST.get('account_id'), is_active=True).first() or c.account
    tpl_id = request.POST.get('template_id')
    if not account or not tpl_id:
        messages.error(request, 'Choose a template and a sending account for the follow-up.')
        return redirect('campaign_detail', campaign_id=c.id)
    when = None
    if request.POST.get('when') == 'later':
        try:
            when = timezone.make_aware(datetime.strptime(request.POST.get('at', ''), '%Y-%m-%dT%H:%M'))
        except ValueError:
            messages.error(request, 'Pick a valid date and time for the follow-up.')
            return redirect('campaign_detail', campaign_id=c.id)
        if when <= timezone.now():
            when = None
    ids = list(_followup_logs(c, seg).order_by('sent_at').values_list('place_id', flat=True))
    if not ids:
        messages.info(request, 'Nobody in that group to follow up with.')
        return redirect('campaign_detail', campaign_id=c.id)
    label = dict((k, l) for k, l, _ in FOLLOWUP_SEGMENTS)[seg]
    name = (request.POST.get('name') or '').strip() or f'Follow-up · {c.name}'
    res = queue_campaign(account, ids, tpl_id, throttle=c.throttle, name=name, scheduled_for=when,
                         user=request.user, audience=f'{label} — from “{c.name}”'[:300], parent=c,
                         thread_reply=request.POST.get('thread') == '1')
    fu = res['campaign']
    if not fu:
        messages.info(request, 'Nobody in that group can be mailed (blocked or invalid addresses).')
        return redirect('campaign_detail', campaign_id=c.id)
    if when:
        messages.success(request, f'📅 Follow-up scheduled for {timezone.localtime(when):%d %b, %I:%M %p} IST to '
                                  f'{res["queued"]} people. Anyone who replies before then is skipped automatically.')
    else:
        messages.success(request, f'🚀 Follow-up started to {res["queued"]} people.')
    return redirect('campaign_detail', campaign_id=fu.id)


MIN_SAMPLE = 20      # fewer delivered than this: show the numbers but don't crown a winner


def _rate(n, d):
    return round(100 * n / d, 1) if d else 0


def _breakdown(ids, key):
    """Per-campaign delivered/opened/clicked/replied split by city or email type. {group: {cid: stats}}."""
    from collections import defaultdict
    out = defaultdict(dict)
    rows = EmailLog.objects.filter(campaign_id__in=ids, status='sent', is_test=False)
    if key == 'city':
        rows = rows.values('campaign_id', 'place__city')
        name = lambda r: r['place__city'] or 'Unknown'
    else:
        from django.db.models import BooleanField, Case, Value, When
        rows = rows.annotate(free=Case(When(_mail_q('to_email', 'free'), then=Value(True)), default=Value(False),
                                       output_field=BooleanField())).values('campaign_id', 'free')
        name = lambda r: 'Gmail / Yahoo / Outlook' if r['free'] else 'Company domain'
    rows = rows.annotate(n=Count('id'), o=Count('id', filter=Q(opened_count__gt=0)),
                         k=Count('id', filter=Q(clicked_count__gt=0)), r=Count('id', filter=Q(replied_at__isnull=False)))
    for r in rows:
        cell = out[name(r)].setdefault(r['campaign_id'], {'n': 0, 'o': 0, 'k': 0, 'r': 0})
        for f in ('n', 'o', 'k', 'r'):
            cell[f] += r[f]
    for g in out.values():
        for cell in g.values():
            cell['open'] = _rate(cell['o'], cell['n'])
    return out


def _leaderboard(field, min_sent=10, limit=10):
    """Every campaign email grouped by template or by city: which works best overall."""
    rows = (EmailLog.objects.filter(campaign__isnull=False, status='sent', is_test=False)
            .values(field).annotate(n=Count('id'), o=Count('id', filter=Q(opened_count__gt=0)),
                                    k=Count('id', filter=Q(clicked_count__gt=0)),
                                    r=Count('id', filter=Q(replied_at__isnull=False)),
                                    camps=Count('campaign', distinct=True)))
    out = []
    for r in rows:
        if not r[field] or r['n'] < min_sent:
            continue
        out.append({'name': r[field], 'n': r['n'], 'camps': r['camps'], 'open': _rate(r['o'], r['n']),
                    'click': _rate(r['k'], r['n']), 'reply': _rate(r['r'], r['n']),
                    'score': _rate(r['o'], r['n']) + 3 * _rate(r['k'], r['n']) + 6 * _rate(r['r'], r['n'])})
    out.sort(key=lambda x: (-x['score'], -x['n']))
    top = max((x['open'] for x in out), default=0) or 1
    for x in out:
        x['bar'] = round(100 * x['open'] / top)
    return out[:limit]


def campaign_compare(request):
    ids = []
    for part in request.GET.getlist('ids') + request.GET.get('c', '').split(','):
        ids += [int(i) for i in part.split(',') if i.strip().isdigit()]
    ids = list(dict.fromkeys(ids))[:4]
    camps = {c.id: c for c in _stats(list(Campaign.objects.filter(id__in=ids).select_related('template', 'account')))}
    chosen = [camps[i] for i in ids if i in camps]
    for c in chosen:
        c.small = c.sent < MIN_SAMPLE

    rows, insights = [], []
    if len(chosen) >= 2:
        def best(attr, low=False):
            pool = [c for c in chosen if not c.small] or []
            if len(pool) < 2:
                return None
            vals = [getattr(c, attr) for c in pool]
            target = min(vals) if low else max(vals)
            winners = [c.id for c in pool if getattr(c, attr) == target]
            return winners[0] if len(winners) == 1 else None
        metrics = [('Delivered', 'sent', '', False), ('Open rate', 'open_rate', '%', False),
                   ('Click rate', 'click_rate', '%', False), ('Reply rate', 'reply_rate', '%', False),
                   ('Failed', 'fail_rate', '%', True)]
        for label, attr, unit, low in metrics:
            win = best(attr, low) if attr != 'sent' else None
            rows.append({'label': label, 'unit': unit, 'cells': [{'v': getattr(c, attr), 'win': c.id == win,
                                                                  'n': {'open_rate': c.opened, 'click_rate': c.clicked,
                                                                        'reply_rate': c.replied, 'fail_rate': c.failed}.get(attr)}
                                                                 for c in chosen]})
        pool = [c for c in chosen if not c.small]
        if len(pool) >= 2:
            a, b = sorted(pool, key=lambda c: -c.open_rate)[:2]
            if a.open_rate > b.open_rate:
                tpl = (f' — template “{a.template.name}” vs “{b.template.name}”'
                       if a.template and b.template and a.template_id != b.template_id else '')
                insights.append(f'“{a.name}” was opened more: {a.open_rate}% vs {b.open_rate}%{tpl}.')
            r = sorted(pool, key=lambda c: -c.reply_rate)[0]
            if r.replied:
                insights.append(f'Most replies came from “{r.name}” ({r.replied}, {r.reply_rate}%). Replies matter more than opens.')
            k = sorted(pool, key=lambda c: -c.click_rate)[0]
            if k.clicked:
                insights.append(f'Best click rate: “{k.name}” at {k.click_rate}%.')
            f = sorted(pool, key=lambda c: -c.fail_rate)[0]
            if f.fail_rate >= 10:
                insights.append(f'“{f.name}” had {f.fail_rate}% failures — verify that audience’s emails before the next send.')
        if any(c.small for c in chosen):
            insights.append(f'Campaigns with fewer than {MIN_SAMPLE} delivered emails are shown but not ranked — too few to judge.')

    cities, types = [], []
    if chosen:
        bd = _breakdown([c.id for c in chosen], 'city')
        ranked = sorted(bd.items(), key=lambda kv: -sum(x['n'] for x in kv[1].values()))[:12]
        for city, by in ranked:
            cells = [by.get(c.id) for c in chosen]
            fair = [x for x in cells if x and x['n'] >= 5]
            top = max((x['open'] for x in fair), default=None) if len(fair) >= 2 else None
            cities.append({'name': city, 'cells': [dict(x, win=(top is not None and x['n'] >= 5 and x['open'] == top and top > 0))
                                                   if x else None for x in cells]})
        for t, by in sorted(_breakdown([c.id for c in chosen], 'type').items()):
            types.append({'name': t, 'cells': [by.get(c.id) for c in chosen]})

    return render(request, 'scraper/campaigns/compare.html', {
        'chosen': chosen, 'rows': rows, 'insights': insights, 'cities': cities, 'types': types,
        'all_campaigns': Campaign.objects.exclude(id__in=[c.id for c in chosen]).only('id', 'name', 'created_at')[:100],
        'ids_csv': ','.join(str(c.id) for c in chosen),
        'tpl_board': _leaderboard('template__name'), 'city_board': _leaderboard('place__city'),
        'chart': [{'name': c.name[:28], 'open': c.open_rate, 'click': c.click_rate, 'reply': c.reply_rate} for c in chosen],
        'min_sample': MIN_SAMPLE,
    })
