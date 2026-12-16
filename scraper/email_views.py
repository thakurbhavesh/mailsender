"""Email tool views: accounts, templates, compose, send, history."""
from django.shortcuts import render, redirect, get_object_or_404
from django.http import JsonResponse, HttpResponse
from django.contrib import messages
from django.views.decorators.http import require_POST
from django.http import QueryDict
from django.utils import timezone
from django.urls import reverse
from django.core.paginator import Paginator
from django.db.models import Count, Q, Max

from .categories import category_options, apply_category
from .models import lead_context
from .models import EmailAccount, EmailTemplate, EmailLog, Place, CategoryGroup, SequenceStep
from .email_service import (
    send_one, send_test_email, send_bulk_async,
    get_default_account, seed_default_templates,
)


# ─── Email Dashboard ───────────────────────────────────────
def email_home(request):
    accounts = EmailAccount.objects.all()
    templates = EmailTemplate.objects.filter(is_active=True)
    if not templates.exists():
        seed_default_templates()
        templates = EmailTemplate.objects.filter(is_active=True)

    total_sent = EmailLog.objects.filter(status='sent').count()
    total_failed = EmailLog.objects.filter(status='failed').count()
    total_queued = EmailLog.objects.filter(status='queued').count()
    leads_with_email = Place.objects.exclude(email='').count()

    recent_logs = EmailLog.objects.select_related('account', 'template', 'place')[:10]
    default_acc = get_default_account()
    if default_acc:
        default_acc.reset_quota_if_needed()

    return render(request, 'scraper/email_home.html', {
        'accounts': accounts,
        'templates': templates,
        'total_sent': total_sent,
        'total_failed': total_failed,
        'total_queued': total_queued,
        'leads_with_email': leads_with_email,
        'recent_logs': recent_logs,
        'default_account': default_acc,
    })


# ─── Accounts ──────────────────────────────────────────────
def account_list(request):
    # Accounts are managed on the Integrations page, next to the AI keys.
    return redirect('email_integrations')


def account_form(request, account_id=None):
    account = get_object_or_404(EmailAccount, id=account_id) if account_id else None
    if request.method == 'POST':
        data = request.POST
        if account is None:
            account = EmailAccount()
        account.name = data.get('name', '').strip()
        account.email = data.get('email', '').strip()
        account.sender_name = data.get('sender_name', '').strip()
        new_pass = data.get('app_password', '').strip()
        if new_pass:
            account.app_password = new_pass.replace(' ', '')
        account.smtp_host = data.get('smtp_host', 'smtp.gmail.com').strip()
        account.smtp_port = int(data.get('smtp_port') or 587)
        account.use_tls = data.get('use_tls') == 'on'
        account.is_default = data.get('is_default') == 'on'
        account.is_active = data.get('is_active') == 'on'
        account.daily_limit = max(1, min(2000, int(data.get('daily_limit') or 400)))
        if EmailAccount.objects.filter(email__iexact=account.email).exclude(pk=account.pk).exists():
            messages.error(request, f'{account.email} is already added.')
            return render(request, 'scraper/email_account_form.html', {'account': account})
        if not account.app_password:
            messages.error(request, 'Add the 16-character Gmail app password.')
            return render(request, 'scraper/email_account_form.html', {'account': account})
        account.save()
        messages.success(request, f'Account "{account.email}" saved. Use “Test” to check the app password.')
        return redirect('email_integrations')
    return render(request, 'scraper/email_account_form.html', {'account': account})


@require_POST
def account_delete(request, account_id):
    a = get_object_or_404(EmailAccount, id=account_id)
    a.delete()
    messages.success(request, 'Account deleted.')
    return redirect('email_integrations')


@require_POST
def account_test(request, account_id):
    account = get_object_or_404(EmailAccount, id=account_id)
    test_to = request.POST.get('test_email', account.email).strip()
    ok, err = send_test_email(account, test_to)
    if ok:
        messages.success(request, f'✅ Test email sent to {test_to}!')
    else:
        messages.error(request, f'❌ Failed: {err}')
    return redirect('email_integrations')


# ─── Templates ─────────────────────────────────────────────
def template_list(request):
    templates = EmailTemplate.objects.all()
    if not templates.exists():
        seed_default_templates()
        templates = EmailTemplate.objects.all()
    templates = list(templates.order_by('-is_active', 'name'))
    for t in templates:
        t.icon = _template_icon(t.name)
    logs = EmailLog.objects.filter(template__isnull=False, is_test=False)
    sent = logs.filter(status='sent').count()
    failed = logs.filter(status='failed').count()
    opened = logs.filter(status='sent', opened_count__gt=0).count()
    return render(request, 'scraper/email_templates.html', {
        'templates': templates,
        'active_count': sum(1 for t in templates if t.is_active),
        'sent_count': sent,
        'delivery_rate': round(100 * sent / (sent + failed)) if sent + failed else None,
        'open_rate': round(100 * opened / sent) if sent else None,
    })


_TEMPLATE_ICONS = [
    (('about',), '💬'),
    (('features',), '✨'),
    (('why',), '🏆'),
    (('security', 'privacy'), '🛡️'),
    (('checks',), '🔑'),
    (('language',), '🌐'),
    (('software', ' it'), '💻'),
    (('agenc', 'design'), '🎨'),
    (('education', 'school', 'college'), '🎓'),
    (('finance', 'legal'), '🔒'),
    (('cost', 'price', 'pricing'), '💰'),
    ((' ai ',), '🤖'),
    (('welcome', 'trial'), '🎉'),
    (('opened',), '👀'),
    (('last note', 'break'), '👋'),
    (('intro',), '🚀'),
    (('re-engage', 'reengage', 'win back', 'revive'), '📨'),
    (('demo',), '💻'),
    (('partner', 'collab'), '🤝'),
    (('offer', 'promo', 'discount', 'deal'), '🎁'),
    (('follow',), '🔁'),
    (('cold', 'intro', 'first'), '❄️'),
    (('thank',), '🙏'),
    (('meeting', 'call', 'book'), '📅'),
    (('festiv', 'diwali', 'holiday'), '🎉'),
]


def _template_icon(name):
    n = ' ' + (name or '').lower() + ' '
    for words, icon in _TEMPLATE_ICONS:
        if any(w in n for w in words):
            return icon
    return '✉️'


@require_POST
def template_duplicate(request, template_id):
    t = get_object_or_404(EmailTemplate, id=template_id)
    copy = EmailTemplate.objects.create(
        name=f'{t.name} (copy)'[:100], subject=t.subject, body_html=t.body_html,
        description=t.description, is_active=False,
    )
    messages.success(request, f'Copied "{t.name}". The copy starts inactive — edit it, then switch it on.')
    return redirect('email_template_edit', template_id=copy.id)


@require_POST
def template_toggle(request, template_id):
    t = get_object_or_404(EmailTemplate, id=template_id)
    t.is_active = not t.is_active
    t.save(update_fields=['is_active', 'updated_at'])
    messages.success(request, f'"{t.name}" is now {"active" if t.is_active else "inactive"}.')
    return redirect('email_templates')


@require_POST
def restore_default_templates(request):
    seed_default_templates(force_update=True)
    messages.success(request, '✨ Default templates refreshed with latest professional designs.')
    return redirect('email_templates')


def template_form(request, template_id=None):
    tpl = get_object_or_404(EmailTemplate, id=template_id) if template_id else None
    if request.method == 'POST':
        data = request.POST
        if tpl is None:
            tpl = EmailTemplate()
        tpl.name = data.get('name', '').strip()
        tpl.subject = data.get('subject', '').strip()
        tpl.body_html = data.get('body_html', '').strip()
        tpl.description = data.get('description', '').strip()
        tpl.is_active = data.get('is_active') == 'on'
        tpl.save()
        messages.success(request, f'Template "{tpl.name}" saved.')
        return redirect('email_templates')
    groups, _ = category_options(Place.objects.exclude(email=''))
    return render(request, 'scraper/email_template_form.html', {
        'tpl': tpl, 'ai_groups': groups, 'ai_open': request.GET.get('ai') == '1' or not tpl,
    })


@require_POST
def template_delete(request, template_id):
    t = get_object_or_404(EmailTemplate, id=template_id)
    # Sequence steps cascade on delete — refuse rather than silently gut a drip campaign.
    used = SequenceStep.objects.filter(template=t).count()
    if used:
        messages.error(request, f'"{t.name}" is used in {used} drip sequence step{"s" if used != 1 else ""}. '
                                'Remove it from those sequences first, or untick Active to hide it.')
        return redirect('email_templates')
    t.delete()
    messages.success(request, 'Template deleted.')
    return redirect('email_templates')


# ─── Compose & Send ────────────────────────────────────────
def compose(request):
    place_id = request.GET.get('place')
    place = get_object_or_404(Place, id=place_id) if place_id else None

    accounts = EmailAccount.objects.filter(is_active=True)
    templates = EmailTemplate.objects.filter(is_active=True)
    default_acc = get_default_account()

    return render(request, 'scraper/email_compose.html', {
        'place': place,
        'accounts': accounts,
        'templates': templates,
        'default_account': default_acc,
    })


@require_POST
def send_single(request):
    place_id = request.POST.get('place_id')
    template_id = request.POST.get('template_id')
    account_id = request.POST.get('account_id')
    custom_subject = request.POST.get('subject', '').strip()
    custom_body = request.POST.get('body_html', '').strip()

    place = get_object_or_404(Place, id=place_id)
    if not place.email:
        messages.error(request, 'This lead has no email address.')
        return redirect(reverse('compose') + f'?place={place_id}')

    account = get_object_or_404(EmailAccount, id=account_id) if account_id else get_default_account()
    if not account:
        messages.error(request, 'No active email account. Configure one first.')
        return redirect('email_accounts')

    if template_id:
        template = get_object_or_404(EmailTemplate, id=template_id)
        if custom_subject or custom_body:
            from .email_service import deliver
            subject = custom_subject or template.subject
            body = custom_body or template.body_html
            for k, v in lead_context(place).items():
                subject = subject.replace('{{' + k + '}}', str(v or ''))
                body = body.replace('{{' + k + '}}', str(v or ''))
            # deliver() handles suppression, tracking, the unsubscribe link,
            # quota and bounce recording — the same as a template send.
            log = deliver(account, place, subject, body, template=template)
            if log and log.status == 'sent':
                messages.success(request, f'✅ Email sent to {place.email}')
            else:
                messages.error(request, f'❌ Send failed: {log.error_message if log else "no email address"}')
        else:
            log = send_one(account, place, template)
            if log and log.status == 'sent':
                messages.success(request, f'✅ Email sent to {place.email}')
            else:
                messages.error(request, f'❌ Send failed: {log.error_message if log else "unknown"}')
    else:
        messages.error(request, 'Pick a template.')

    return redirect('email_history')


def _ab_fields(tpl, subject_b, n):
    """A/B subject test: small lists split 50/50; bigger ones test on 20% (min 20) and send the winner to the rest."""
    subject_b = (subject_b or '').strip()[:300]
    if not subject_b or not tpl or subject_b == tpl.subject or n < 2:
        return {}
    test = n if n < 50 else max(20, round(n * 0.2))
    return {'subject_a': tpl.subject, 'subject_b': subject_b, 'ab_test_count': test}


def queue_campaign(account, place_ids, template_id, throttle=2, name='', scheduled_for=None, user=None, audience='',
                   parent=None, thread_reply=False, personalize=False, subject_b=''):
    """Create a campaign (one email per address) and start it now, or leave it for the timer if scheduled.

    Shared by the Send button and the chat assistant. Nothing is dropped at the
    daily limit: the campaign pauses and the timer continues it the next day.
    Returns {'campaign', 'ids', 'queued', 'dupes', 'today', 'later'}.
    """
    from django.utils import timezone as tz
    from .email_service import start_campaign
    from .models import Campaign
    order = {int(pid): i for i, pid in enumerate(place_ids)}
    rows = sorted(Place.objects.filter(id__in=place_ids).exclude(email='').exclude(email_status='invalid')
                  .values_list('id', 'email'),
                  key=lambda r: order.get(r[0], 0))
    seen, ids = set(), []
    for pid, email in rows:
        key = email.strip().lower()
        if key not in seen:
            seen.add(key)
            ids.append(pid)
    dupes = len(place_ids) - len(ids)
    account.reset_quota_if_needed()
    later_start = scheduled_for and scheduled_for > tz.now()
    today = 0 if later_start else min(len(ids), max(0, account.quota_remaining))
    if not ids:
        return {'campaign': None, 'ids': [], 'queued': 0, 'dupes': dupes, 'today': 0, 'later': 0}
    tpl = EmailTemplate.objects.filter(id=template_id).first()
    c = Campaign.objects.create(
        name=(name or f'{tpl.name if tpl else "Campaign"} · {tz.localtime():%d %b %H:%M}')[:160],
        audience=audience[:300], template=tpl, account=account, place_ids=ids, throttle=max(1, min(60, throttle)),
        status='scheduled', scheduled_for=scheduled_for if later_start else None, created_by=user,
        parent=parent, thread_reply=bool(parent and thread_reply), personalize=personalize,
        **_ab_fields(tpl, subject_b, len(ids)))
    if not later_start:
        start_campaign(c)
    return {'campaign': c, 'ids': ids, 'queued': len(ids), 'dupes': dupes, 'today': today, 'later': len(ids) - today}


@require_POST
def send_bulk(request):
    from django.http import QueryDict
    template_id = request.POST.get('template_id')
    account_id = request.POST.get('account_id')
    try:
        throttle = max(1, min(60, int(request.POST.get('throttle', 2))))
    except ValueError:
        throttle = 2

    if request.POST.get('all_matching') == '1':
        # "Send to every lead matching the filters" — rebuild the exact same list server-side.
        leads, _ = filtered_leads(QueryDict(request.POST.get('filters', '')))
        place_ids = list(leads.values_list('id', flat=True))
    else:
        place_ids = request.POST.getlist('place_ids')

    if not template_id or not place_ids:
        messages.error(request, 'Select a template and at least one lead.')
        return redirect('compose_bulk')

    account = get_object_or_404(EmailAccount, id=account_id) if account_id else get_default_account()
    if not account:
        messages.error(request, 'No active email account configured.')
        return redirect('email_integrations')

    scheduled_for = None
    if request.POST.get('schedule') == 'later':
        from datetime import datetime
        from django.utils import timezone as tz
        try:
            scheduled_for = tz.make_aware(datetime.strptime(request.POST.get('scheduled_for', ''), '%Y-%m-%dT%H:%M'))
        except ValueError:
            messages.error(request, 'Pick a date and time to schedule the campaign.')
            return redirect('compose_bulk')
        if scheduled_for <= tz.now():
            messages.error(request, 'The scheduled time is in the past. Pick a later time (IST).')
            return redirect('compose_bulk')

    if request.POST.get('all_matching') == '1':
        audience = audience_label(QueryDict(request.POST.get('filters', ''))) or 'All new leads'
    else:
        audience = f'{len(place_ids)} hand-picked lead{"s" if len(place_ids) != 1 else ""}'
    result = queue_campaign(account, place_ids, template_id, throttle, name=request.POST.get('campaign_name', '').strip(),
                            scheduled_for=scheduled_for, user=request.user, audience=audience,
                            personalize=request.POST.get('personalize') == '1',
                            subject_b=request.POST.get('subject_b', '') if request.POST.get('ab_test') == '1' else '')
    c = result['campaign']
    if not c:
        messages.error(request, 'None of the selected leads has an email address.')
        return redirect('compose_bulk')
    note = []
    if result['dupes']:
        note.append(f'{result["dupes"]} duplicate address{"es" if result["dupes"] != 1 else ""} skipped')
    if scheduled_for:
        from django.utils import timezone as tz
        messages.success(request, f'📅 “{c.name}” is scheduled for {tz.localtime(scheduled_for):%d %b, %I:%M %p} IST '
                                  f'to {result["queued"]} leads' + (f' ({"; ".join(note)})' if note else '') + '.')
    else:
        if result['later']:
            note.append(f'{result["later"]} will continue automatically tomorrow after today’s Gmail limit')
        messages.success(request, f'🚀 “{c.name}” started: {result["queued"]} emails'
                                  + (f' ({"; ".join(note)})' if note else '') + '. Live progress is shown here.')
    return redirect('campaign_detail', campaign_id=c.id)


def audience_label(params):
    """'Software & IT · Lucknow · ★ 4.5+' from a Leads & Send query."""
    parts = []
    for k in ('cat', 'city', 'state', 'lead_status', 'rating', 'reviews', 'min_score', 'has_phone', 'has_website', 'added', 'q'):
        v = (params.get(k) or '').strip()
        if v and not (k == 'state' and params.get('city')):
            parts.append(_FILTER_LABELS[k](v))
    return ' · '.join(parts)


def campaigns_live(request):
    return JsonResponse({'campaigns': [
        {'id': c.id, 'status': c.status, 'done': c.done, 'total': c.total, 'pct': c.pct, 'failed': c.failed,
         'opened': c.opened, 'clicked': c.clicked, 'open_rate': c.open_rate, 'click_rate': c.click_rate}
        for c in recent_campaigns()]})


def recent_campaigns(limit=8):
    """Campaigns with live progress numbers, newest first."""
    from .models import Campaign
    out = []
    for c in Campaign.objects.select_related('template', 'account')[:limit]:
        logs = EmailLog.objects.filter(campaign=c)
        agg = logs.aggregate(sent=Count('id', filter=Q(status='sent')), failed=Count('id', filter=Q(status='failed')),
                             opened=Count('id', filter=Q(opened_count__gt=0)), clicked=Count('id', filter=Q(clicked_count__gt=0)))
        c.sent, c.failed, c.opened, c.clicked = agg['sent'], agg['failed'], agg['opened'], agg['clicked']
        c.done = c.sent + c.failed
        c.pct = round(100 * c.done / c.total) if c.total else 0
        c.open_rate = round(100 * c.opened / c.sent) if c.sent else 0
        c.click_rate = round(100 * c.clicked / c.sent) if c.sent else 0
        out.append(c)
    return out


def _rules_only_count():
    return CategoryGroup.objects.filter(source='rules').count()


LEAD_FILTER_KEYS = ('q', 'cat', 'state', 'city', 'lead_status', 'min_score', 'rating', 'reviews',
                    'has_phone', 'has_website', 'added', 'dupes', 'job', 'guessed', 'verify')


def sendable_places():
    """Leads that can actually be emailed (same safety rules as Leads & Send), for counts elsewhere."""
    return filtered_leads(QueryDict('mailed=all'))[1]['safe']


def filtered_leads(params):
    """The Leads & Send filter, shared by the list and by "send to all matching".

    Returns (places, info). `places` is ordered and already split by the New /
    Mailed tab; info carries the parsed values and tab counts.
    """
    from datetime import timedelta
    from django.db.models import Exists, OuterRef, Min, Subquery
    from django.utils import timezone
    g = lambda k, d='': (params.get(k) or d).strip()
    f = {k: g(k) for k in LEAD_FILTER_KEYS}
    if not f['cat'] and g('category'):                      # old links
        f['cat'] = 'c:' + g('category')
    mailed = g('mailed', 'new')
    if mailed not in ('new', 'mailed', 'all'):
        mailed = 'new'
    sort = g('sort', 'score')

    # Mailed means this *address* got a real email, whichever lead row it came from.
    sent_to = EmailLog.objects.filter(to_email__iexact=OuterRef('email'), status='sent', is_test=False)
    places = (Place.objects.exclude(email='').select_related('job')
              .annotate(was_mailed=Exists(sent_to),
                        last_mailed=Subquery(sent_to.order_by('-sent_at').values('sent_at')[:1])))
    # Never list addresses that bounced or unsubscribed, and leave out guessed info@ addresses
    # (they bounce often) unless asked for.
    from .models import Suppression
    places = places.exclude(email__in=Suppression.objects.values('email'))
    if f['guessed'] != '1':
        places = places.filter(email_guessed=False)
    # Addresses the verifier found dead never go out unless explicitly listed.
    if f['verify'] == 'invalid':
        places = places.filter(email_status='invalid')
    else:
        places = places.exclude(email_status='invalid')
        if f['verify'] == 'valid':
            places = places.filter(email_status='valid')
        elif f['verify'] == 'ok':
            places = places.filter(email_status__in=('valid', 'risky'))
        elif f['verify'] == 'risky':
            places = places.filter(email_status='risky')
        elif f['verify'] == 'unchecked':
            places = places.filter(email_status='')
    if f['dupes'] != '1':
        # One row per email address: keep the first-added lead for each address.
        first = (Place.objects.exclude(email='').values('email').annotate(keep=Min('id')).values('keep'))
        places = places.filter(id__in=Subquery(first))
    safe = places          # what can actually be sent to; dropdown counts are taken from this
    if f['q']:
        places = places.filter(Q(name__icontains=f['q']) | Q(email__icontains=f['q']) | Q(address__icontains=f['q']))
    places = apply_category(places, f['cat'])
    if f['state']:
        places = places.filter(state__iexact=f['state'])
    if f['city']:
        places = places.filter(city__iexact=f['city'])
    if f['job']:
        places = places.filter(job_id=f['job'])
    if f['lead_status']:
        places = places.filter(lead_status=f['lead_status'])
    if f['min_score'].isdigit():
        places = places.filter(lead_score__gte=int(f['min_score']))
    if f['rating'] in ('4', '4.5'):
        places = places.filter(rating__gte=f['rating'], rating__lte='5.0').exclude(rating='')   # ratings are "x.y"
    if f['reviews'].isdigit():
        places = places.filter(reviews_count__gte=int(f['reviews']))
    if f['has_phone'] == '1':
        places = places.exclude(phone='')
    if f['has_website'] == '1':
        places = places.exclude(website='')
    if f['added'] in ('7', '30', '90'):
        places = places.filter(created_at__gte=timezone.now() - timedelta(days=int(f['added'])))

    tab_counts = places.aggregate(all=Count('id'), mailed=Count('id', filter=Q(was_mailed=True)))
    tab_counts['new'] = tab_counts['all'] - tab_counts['mailed']
    if mailed == 'new':
        places = places.filter(was_mailed=False)
    elif mailed == 'mailed':
        places = places.filter(was_mailed=True)

    if sort == 'newest':
        places = places.order_by('-created_at')
    elif sort == 'reviews':
        places = places.order_by('-reviews_count', '-lead_score')
    elif sort == 'recent_mail' and mailed != 'new':
        places = places.order_by('-last_mailed')
    else:
        sort = 'score'
        places = places.order_by('-lead_score', '-created_at')
    return places, {**f, 'mailed': mailed, 'sort': sort, 'tab_counts': tab_counts, 'safe': safe}


def _location_options(base=None):
    from collections import Counter
    base = Place.objects.exclude(email='') if base is None else base
    rows = base.exclude(state='').order_by().values_list('state', 'city')
    states, cities = Counter(), Counter()
    for st, ci in rows:
        states[st] += 1
        if ci:
            cities[(st, ci)] += 1
    return (sorted(states.items(), key=lambda x: -x[1]),
            sorted(((st, ci, n) for (st, ci), n in cities.items()), key=lambda x: (-x[2], x[1])))


_FILTER_LABELS = {
    'rating': lambda v: f'★ {v}+', 'reviews': lambda v: f'{v}+ reviews', 'has_phone': lambda v: 'Has phone',
    'has_website': lambda v: 'Has website', 'added': lambda v: f'Added in last {v} days',
    'min_score': lambda v: f'Score {v}+', 'dupes': lambda v: 'Showing duplicate emails',
    'guessed': lambda v: 'Including guessed emails',
    'verify': lambda v: {'valid': 'Verified only', 'ok': 'Verified + risky', 'risky': 'Risky only',
                         'unchecked': 'Not verified yet', 'invalid': 'Invalid emails'}.get(v, v),
    'lead_status': lambda v: dict(Place.LEAD_STATUS_CHOICES).get(v, v), 'q': lambda v: f'“{v}”',
    'cat': lambda v: v[2:], 'state': lambda v: v, 'city': lambda v: v, 'job': lambda v: f'Job #{v}',
}


def _verify_counts():
    rows = Place.objects.exclude(email='').values('email_status').annotate(n=Count('id'))
    c = {r['email_status'] or 'unchecked': r['n'] for r in rows}
    return {k: c.get(k, 0) for k in ('valid', 'risky', 'invalid', 'unchecked')}


def _verify_state():
    from .email_verify import status
    return status()


@require_POST
def verify_emails(request):
    """Verify every lead matching the current filters (all pages), in the background."""
    from .email_verify import start_background
    params = QueryDict(request.POST.get('filters', ''))
    places, _ = filtered_leads(params)
    if request.POST.get('only_unchecked', '1') == '1':
        places = places.filter(email_status='')
    ids = list(places.values_list('id', flat=True)[:3000])
    back = reverse('compose_bulk') + ('?' + params.urlencode() if params else '')
    if not ids:
        messages.info(request, 'Every matching email has already been verified.')
    elif start_background(ids):
        messages.success(request, f'Verifying {len(ids)} email{"s" if len(ids) != 1 else ""} in the background. '
                                  'Invalid addresses will be removed from your sending lists automatically.')
    else:
        messages.warning(request, 'A verification run is already in progress. Please wait for it to finish.')
    return redirect(back)


def verify_status(request):
    return JsonResponse({**_verify_state(), 'counts': _verify_counts()})


def compose_bulk(request):
    """Pick recipients with filters, then send."""
    from .categories import ensure_locations
    ensure_locations()
    places, f = filtered_leads(request.GET)
    paginator = Paginator(places, 50)
    page = paginator.get_page(request.GET.get('page'))

    accounts = EmailAccount.objects.filter(is_active=True)
    templates = EmailTemplate.objects.filter(is_active=True)
    default_acc = get_default_account()
    # Counts in the dropdowns use the same rules as the list (no guessed, bounced, invalid or duplicate
    # addresses), so "Food & Hospitality (2)" really means 2 leads you can send to.
    safe = f['safe']
    groups, ungrouped = category_options(safe)
    states, cities = _location_options(safe)
    if f['cat'].startswith('g:') and f['cat'][2:] not in {g for g, _ in groups}:
        groups.append((f['cat'][2:], 0))           # keep the chosen option visible even with 0 sendable
    elif f['cat'].startswith('c:') and f['cat'][2:] not in {c for c, _ in ungrouped}:
        ungrouped.append((f['cat'][2:], 0))
    params = request.GET.copy()
    params.pop('page', None)
    tab_params = params.copy()
    tab_params.pop('mailed', None)
    tab_params.pop('category', None)

    chips = []
    for k in LEAD_FILTER_KEYS:
        if f[k]:
            rest = params.copy()
            rest.pop(k, None)
            if k == 'state':
                rest.pop('city', None)
            chips.append({'label': _FILTER_LABELS[k](f[k]), 'url': '?' + rest.urlencode()})
    more_open = any(f[k] for k in ('min_score', 'rating', 'reviews', 'has_phone', 'has_website', 'added', 'dupes', 'guessed', 'verify'))
    from .models import Suppression
    guessed_hidden = 0 if f['guessed'] == '1' else Place.objects.filter(email_guessed=True).exclude(email='').count()
    blocked = Suppression.objects.count()
    dupes_hidden = 0
    if f['dupes'] != '1':
        dupes_hidden = Place.objects.exclude(email='').count() - Place.objects.exclude(email='').values('email').distinct().count()

    return render(request, 'scraper/email_compose_bulk.html', {
        'qs': params.urlencode(), 'tab_qs': tab_params.urlencode(),
        'filter_qs': params.urlencode(),
        'has_filters': bool(chips), 'chips': chips, 'more_open': more_open, 'dupes_hidden': dupes_hidden,
        'guessed_hidden': guessed_hidden, 'blocked_count': blocked,
        'verify_counts': _verify_counts(), 'verify_running': _verify_state(),
        'page': page, 'all_count': paginator.count,
        'tab_counts': f['tab_counts'], 'mailed': f['mailed'], 'sort': f['sort'],
        'accounts': accounts, 'templates': templates, 'default_account': default_acc,
        'groups': groups, 'ungrouped': ungrouped, 'rules_only': _rules_only_count(),
        'states': states, 'cities': cities, 'f': f,
        'cat': f['cat'], 'q': f['q'], 'job_id': f['job'], 'min_score': f['min_score'], 'lead_status': f['lead_status'],
        'status_choices': Place.LEAD_STATUS_CHOICES,
        'preselect_template': request.GET.get('template', ''),
        'campaigns': recent_campaigns(),
        'audience_hint': audience_label(request.GET),
        **_schedule_defaults(),
    })


def _schedule_defaults():
    from datetime import timedelta
    now = timezone.localtime()
    tomorrow = (now + timedelta(days=1)).replace(hour=10, minute=0)
    monday = (now + timedelta(days=(7 - now.weekday()) or 7)).replace(hour=10, minute=0)
    f = '%Y-%m-%dT%H:%M'
    return {'now_local': now.strftime(f), 'tomorrow_10': tomorrow.strftime(f), 'next_monday_10': monday.strftime(f)}


@require_POST
def organize_categories(request):
    """Let Gemini sort raw categories into broad groups. Only unsorted ones by default."""
    from .ai_service import group_categories
    redo = request.POST.get('redo') == '1'
    from .ai_service import rule_group
    nxt = request.POST.get('next') or ''
    if not nxt.startswith('/'):
        nxt = reverse('compose_bulk')
    # order_by() clears Place's default ordering, which would otherwise defeat distinct().
    raws = set(Place.objects.exclude(email='').exclude(category='')
               .order_by().values_list('category', flat=True).distinct())
    # Re-sort anything not yet grouped, plus anything only the keyword rules have sorted.
    keep = set(CategoryGroup.objects.exclude(source='rules').values_list('raw', flat=True))
    raws = sorted(r for r in raws if r not in keep)
    if not raws:
        messages.info(request, 'All categories are already grouped by AI.')
        return redirect(nxt)
    existing = list(CategoryGroup.objects.exclude(source='rules')
                    .order_by().values_list('group', flat=True).distinct())

    mapping, error = {}, None
    for i in range(0, len(raws), 120):
        part, err = group_categories(raws[i:i + 120], existing + sorted(set(mapping.values())))
        if err:
            error = err
            break
        mapping.update(part)
    for raw, group in mapping.items():
        CategoryGroup.objects.update_or_create(raw=raw, defaults={'group': group, 'source': 'ai'})
    # Whatever AI didn't cover still gets a sensible group from the keyword rules.
    leftover = [r for r in raws if r not in mapping]
    for raw in leftover:
        CategoryGroup.objects.update_or_create(raw=raw, defaults={'group': rule_group(raw), 'source': 'rules'})

    if mapping:
        messages.success(request, f'✨ AI sorted {len(mapping)} categories into {len(set(mapping.values()))} groups.')
    if leftover:
        why = 'Gemini refused the request — check the API key in AI Settings.' if error and '403' in error \
            else (f'AI unavailable: {error[:120]}' if error else 'AI skipped some.')
        messages.warning(request, f'{why} Sorted {len(leftover)} categories with built-in keyword rules instead; '
                                  f'press "Sort with AI" again once AI works.')
    return redirect(nxt)


# ─── History ───────────────────────────────────────────────
def log_detail(request, log_id):
    log = get_object_or_404(EmailLog, id=log_id)
    from .ai_features import INTENTS
    label = ' '.join(reversed(INTENTS.get(log.reply_intent, ('Reply', '💬'))))
    from collections import Counter
    from .email_tracking import BOT_LABELS
    why = Counter(h.bot for h in log.hits.exclude(bot=''))
    bot_why = '; '.join(f'{n}× {BOT_LABELS.get(k, k)}' for k, n in why.most_common())
    return render(request, 'scraper/email_log_detail.html', {'log': log, 'intent_label': label, 'bot_why': bot_why})


def template_preview(request, template_id):
    """AJAX endpoint: render template against a sample place."""
    tpl = get_object_or_404(EmailTemplate, id=template_id)
    place_id = request.GET.get('place')
    if place_id:
        place = get_object_or_404(Place, id=place_id)
    else:
        place = Place.objects.exclude(email='').first() or Place.objects.first()
    if place:
        subject, body = tpl.render(place)
        meta = {'name': place.name, 'category': place.category, 'address': place.address}
    else:
        # Use sample data if no places
        class _Dummy:
            name = 'Acme Industries'
            category = 'Manufacturing'
            address = '123 Industrial Park, Mumbai'
            phone = '+91 98765 43210'
            website = 'https://acme.example.com'
            rating = '4.5'
            reviews_count = 120
        subject, body = tpl.render(_Dummy())
        meta = {'name': 'Acme Industries (sample)', 'category': 'Manufacturing', 'address': '123 Industrial Park, Mumbai'}
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or 'json' in request.GET:
        return JsonResponse({'subject': subject, 'body': body, 'sample': meta})
    return render(request, 'scraper/email_template_preview.html', {
        'tpl': tpl, 'subject': subject, 'body': body, 'sample': meta,
    })
