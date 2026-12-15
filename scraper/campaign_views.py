"""Campaigns: a list of every bulk send and a report page for each one."""
from datetime import timedelta

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import Campaign, EmailLog, Place, lead_short_name

ACTIVE = ('scheduled', 'sending', 'paused', 'held')
STATUS_TABS = [('', 'All'), ('active', 'Active'), ('scheduled', 'Scheduled'), ('sent', 'Completed'),
               ('cancelled', 'Cancelled')]


def _stats(campaigns):
    """Attach sent/failed/opened/clicked numbers to each campaign with one query."""
    ids = [c.id for c in campaigns]
    rows = (EmailLog.objects.filter(campaign_id__in=ids).values('campaign_id')
            .annotate(sent=Count('id', filter=Q(status='sent')), failed=Count('id', filter=Q(status='failed')),
                      opened=Count('id', filter=Q(status='sent', opened_count__gt=0)),
                      clicked=Count('id', filter=Q(status='sent', clicked_count__gt=0))))
    by = {r['campaign_id']: r for r in rows}
    for c in campaigns:
        r = by.get(c.id, {})
        c.sent, c.failed = r.get('sent', 0), r.get('failed', 0)
        c.opened, c.clicked = r.get('opened', 0), r.get('clicked', 0)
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
            'clicked': c.clicked, 'open_rate': c.open_rate, 'click_rate': c.click_rate, 'pending': c.pending}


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


RECIPIENT_TABS = [('', 'All'), ('delivered', 'Delivered'), ('opened', 'Opened'), ('clicked', 'Clicked'),
                  ('failed', 'Failed'), ('pending', 'Not sent yet')]


def campaign_detail(request, campaign_id):
    c = get_object_or_404(Campaign.objects.select_related('template', 'account', 'created_by'), id=campaign_id)
    _stats([c])
    logs = EmailLog.objects.filter(campaign=c).select_related('place')
    tab = request.GET.get('show', '')
    pending_ids = []
    if c.pending:
        sent_ids = set(logs.values_list('place_id', flat=True))
        pending_ids = [pid for pid in c.place_ids if pid not in sent_ids]
    tab_counts = {'': c.total, 'delivered': c.sent, 'opened': c.opened, 'clicked': c.clicked,
                  'failed': c.failed, 'pending': len(pending_ids)}

    if tab == 'pending':
        rows = list(Place.objects.filter(id__in=pending_ids[:1000]).only('id', 'name', 'email', 'city', 'state'))
        page = Paginator(rows, 25).get_page(request.GET.get('page'))
    else:
        if tab == 'delivered':
            logs = logs.filter(status='sent')
        elif tab == 'opened':
            logs = logs.filter(status='sent', opened_count__gt=0)
        elif tab == 'clicked':
            logs = logs.filter(status='sent', clicked_count__gt=0)
        elif tab == 'failed':
            logs = logs.filter(status='failed')
        else:
            tab = ''
        page = Paginator(logs.order_by('-sent_at', '-id'), 25).get_page(request.GET.get('page'))
        for l in page.object_list:
            l.display = lead_short_name(l.to_name) if l.to_name else l.to_email.split('@')[0]
            l.state = ('bounced' if l.bounced else 'failed' if l.status == 'failed' else
                       'sending' if l.status == 'queued' else 'clicked' if l.clicked_count else
                       'opened' if l.opened_count else 'delivered')

    # Hour-by-hour activity: sends and first opens, IST.
    timeline = []
    if c.started_at:
        start = timezone.localtime(c.started_at).replace(minute=0, second=0, microsecond=0)
        end = timezone.localtime(c.finished_at or timezone.now())
        hours = min(int((end - start).total_seconds() // 3600) + 1, 48)
        sends = [0] * hours
        opens = [0] * hours
        for sent_at, opened_at in logs.model.objects.filter(campaign=c).values_list('sent_at', 'opened_at'):
            for arr, t in ((sends, sent_at), (opens, opened_at)):
                if t:
                    i = int((timezone.localtime(t) - start).total_seconds() // 3600)
                    if 0 <= i < hours:
                        arr[i] += 1
        timeline = [{'label': (start + timedelta(hours=i)).strftime('%d %b %H:00'), 'sent': sends[i],
                     'opened': opens[i]} for i in range(hours)]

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
    for msg in logs.model.objects.filter(campaign=c, status='failed').values_list('error_message', flat=True):
        r = (msg or 'Unknown error').replace('Bounced: ', '')[:60]
        reasons[r] = reasons.get(r, 0) + 1
    reasons = sorted(reasons.items(), key=lambda x: -x[1])[:5]

    params = request.GET.copy()
    params.pop('page', None)
    tab_params = params.copy()
    tab_params.pop('show', None)
    return render(request, 'scraper/campaigns/detail.html', {
        'c': c, 'page': page, 'tab': tab, 'is_pending_tab': tab == 'pending',
        'tabs': [(k, label, tab_counts[k]) for k, label in RECIPIENT_TABS],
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
    if c.status in ('scheduled', 'sending', 'paused'):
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
