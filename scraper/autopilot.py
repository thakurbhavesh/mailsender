"""Campaign with AI: every weekday the AI plans who to email, with what, and when.

In "Ask me first" mode the plan waits for one-click approval; in "Send automatically" mode it is queued
straight away. Safety rules always apply: daily cap, only safe addresses, never repliers or unsubscribers,
and an automatic pause if too many emails bounce.
"""
import re
from datetime import datetime, time, timedelta

from django.db.models import Count, Q
from django.utils import timezone

from .models import Autopilot, AutopilotPlan, Campaign, CategoryGroup, EmailLog, EmailTemplate, Place

PLAN_HOUR = 7                 # IST: the day's plan is made at 7 AM
MIN_SENT = 10                 # a segment needs this much history before its open rate is trusted
BOUNCE_PAUSE = 5.0            # % bounced in the last 7 days that pauses the autopilot
FOLLOWUP_AFTER_DAYS = 3
FOLLOWUP_HINT = re.compile(r'follow|last note|opened|reminder|checking in|bump|re:', re.I)


def _rate(a, b):
    return round(100 * a / b, 1) if b else 0.0


def _fresh_leads():
    """Leads that can be emailed and never were, and are not already waiting in a plan or campaign."""
    from django.http import QueryDict
    from .email_views import filtered_leads
    places, _ = filtered_leads(QueryDict('mailed=new'))
    busy = set()
    for ids in AutopilotPlan.objects.filter(status='pending').values_list('place_ids', flat=True):
        busy.update(ids or [])
    for ids in Campaign.objects.filter(status__in=('scheduled', 'sending', 'paused', 'held', 'testing')) \
            .values_list('place_ids', flat=True):
        busy.update(ids or [])
    return places.exclude(id__in=busy)


def best_segments(limit=3):
    """Category groups ranked by past results, with how many fresh leads each still has.

    Known performers come first; groups with no history are tried next (so the AI keeps learning).
    """
    groups = dict(CategoryGroup.objects.values_list('raw', 'group'))
    hist = {}
    for r in (EmailLog.objects.filter(status='sent', is_test=False).values('place__category')
              .annotate(n=Count('id'), o=Count('id', filter=Q(opened_count__gt=0)),
                        r=Count('id', filter=Q(replied_at__isnull=False)))):
        g = groups.get(r['place__category']) or r['place__category']
        if g:
            h = hist.setdefault(g, [0, 0, 0])
            h[0] += r['n']; h[1] += r['o']; h[2] += r['r']
    fresh = {}
    for cat, n in _fresh_leads().values_list('category').annotate(n=Count('id')):
        g = groups.get(cat) or cat
        if g:
            fresh[g] = fresh.get(g, 0) + n
    known = [v for v in hist.values() if v[0] >= MIN_SENT]
    avg = _rate(sum(v[1] for v in known), sum(v[0] for v in known)) if known else 0
    out = []
    for g, n in fresh.items():
        if n < 5:
            continue
        sent, opened, replied = hist.get(g, (0, 0, 0))
        if sent >= MIN_SENT:
            rate = _rate(opened, sent)
            score = rate + 5 * _rate(replied, sent)
            why = f'{rate}% opened from {sent} sent before; {n} leads not emailed yet.'
        else:
            score = avg * 0.9 + 0.5          # untested: slightly below the proven average, so winners stay first
            why = f'Not tried enough yet ({sent} sent) — worth testing; {n} leads not emailed yet.'
        if g.strip().lower() in ('other', 'others', 'uncategorized', 'misc', 'miscellaneous'):
            score -= 1000                    # a mixed bag: only when nothing better is left
        cat = f'g:{g}' if CategoryGroup.objects.filter(group=g).exists() else f'c:{g}'
        out.append({'group': g, 'label': g, 'fresh': n, 'score': score, 'why': why,
                    'filters': {'cat': cat, 'mailed': 'new'}})
    out.sort(key=lambda x: (-x['score'], -x['fresh']))
    return out[:limit]


def _best_city(places):
    """Within a segment, the city that opened most before (else the one with most fresh leads). (city, reason)"""
    hist = {}
    sent = EmailLog.objects.filter(status='sent', is_test=False, place__in=Place.objects.filter(
        category__in=places.values('category')))
    for r in sent.values('place__city').annotate(n=Count('id'), o=Count('id', filter=Q(opened_count__gt=0))):
        if r['place__city'] and r['n'] >= MIN_SENT:
            hist[r['place__city']] = (_rate(r['o'], r['n']), r['n'])
    counts = dict(places.exclude(city='').exclude(city__isnull=True).values_list('city').annotate(n=Count('id')))
    if not counts:
        return '', ''
    city = max(counts, key=lambda c: (hist.get(c, (-1, 0))[0], counts[c]))
    if city in hist and hist[city][0] > 0:
        return city, f'Starting with {city}: {hist[city][0]}% opened there before ({hist[city][1]} sent).'
    if counts[city] < 5:
        return '', ''
    return city, f'Starting with {city}, which has the most new leads ({counts[city]}).'


def best_template():
    """The first-touch template with the best results (opens, clicks, replies); else the newest one."""
    from .campaign_views import _leaderboard
    active = {t.name: t for t in EmailTemplate.objects.filter(is_active=True)}
    for row in _leaderboard('template__name', min_sent=MIN_SENT, limit=20):
        t = active.get(row['name'])
        if t and not FOLLOWUP_HINT.search(t.name):
            return t, f'“{t.name}” has your best results ({row["open"]}% opened, {row["n"]} sent).'
    used = (Campaign.objects.filter(template__is_active=True, parent__isnull=True).order_by('-created_at')
            .values_list('template', flat=True).first())
    t = EmailTemplate.objects.filter(id=used).first() if used else None
    t = t or next((x for x in EmailTemplate.objects.filter(is_active=True).order_by('-created_at')
                   if not FOLLOWUP_HINT.search(x.name)), None)
    return t, (f'“{t.name}” — not enough results yet to compare templates.' if t else '')


def followup_template():
    t = next((x for x in EmailTemplate.objects.filter(is_active=True).order_by('-times_used', '-created_at')
              if FOLLOWUP_HINT.search(x.name)), None)
    return t


def target_day(ap=None, now=None):
    """The day the next plan is for: today if there is still time to send, else the next working day."""
    ap = ap or Autopilot.get()
    now = timezone.localtime(now or timezone.now())
    day = now.date() if now.hour < 16 else now.date() + timedelta(days=1)
    while ap.skip_weekends and day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def send_time(day, now=None):
    """Best hour on `day` (IST), or soon if that hour already passed today."""
    from .marketer_views import _best_send_time
    now = now or timezone.now()
    hour = _best_send_time()['hour']
    hour = hour if 9 <= hour <= 17 else 10
    at = timezone.make_aware(datetime.combine(day, time(hour, 0)), timezone.get_current_timezone())
    if at < now + timedelta(minutes=15):
        at = now + timedelta(minutes=30)      # only happens for today's plan before 4 PM
    return at


def safety(ap):
    """'' when it is safe to plan more sends, else the reason to pause."""
    if not ap.account or not ap.account.is_active:
        return 'Choose an active sending account.'
    since = max(timezone.now() - timedelta(days=7), ap.resumed_at or timezone.now() - timedelta(days=7))
    a = EmailLog.objects.filter(campaign__plans__isnull=False, is_test=False, created_at__gte=since).aggregate(
        s=Count('id', filter=Q(status='sent')), f=Count('id', filter=Q(status='failed')))
    done = a['s'] + a['f']
    if done >= 20 and _rate(a['f'], done) >= BOUNCE_PAUSE:
        return (f'{_rate(a["f"], done)}% of AI-sent emails bounced in the last 7 days. Verify your leads '
                f'(Leads & Send → Verify emails), then resume.')
    return ''


def _notify(plan):
    from django.contrib.auth.models import User
    from django.urls import reverse
    from .models import Notification
    users = User.objects.filter(Q(caller_profile__role='email_marketer') | Q(is_superuser=True), is_active=True)
    for u in users:
        Notification.objects.create(user=u, kind='system', title=f'AI plan ready: {plan.title}'[:200],
                                    body=f'{plan.count} emails at {timezone.localtime(plan.scheduled_for):%I:%M %p}. '
                                         'Approve or skip it.', url=reverse('email_autopilot'))


def plan_day(day=None, force=False, user=None):
    """Make the plan(s) for `day`. Returns the list of new plans (may be empty, with ap.paused_reason set)."""
    ap = Autopilot.get()
    day = day or target_day(ap)
    if not force and AutopilotPlan.objects.filter(day=day).exists():
        return []
    reason = safety(ap)
    if reason:
        Autopilot.objects.filter(id=ap.id).update(paused_reason=reason[:300])
        return []
    if ap.paused_reason:
        Autopilot.objects.filter(id=ap.id).update(paused_reason='')
    ap.account.reset_quota_if_needed()
    budget = min(ap.daily_limit, max(ap.account.daily_limit, 0))
    plans, at = [], send_time(day)

    # 1. Follow-ups first: people who got a first email a few days ago and have not answered.
    if ap.followups and budget > 0:
        from .campaign_views import _followup_logs
        fu_tpl = followup_template()
        cutoff = timezone.now() - timedelta(days=FOLLOWUP_AFTER_DAYS)
        for c in (Campaign.objects.filter(parent__isnull=True, status='sent', finished_at__lte=cutoff,
                                          finished_at__gte=cutoff - timedelta(days=7), followups__isnull=True)
                  .exclude(id__in=AutopilotPlan.objects.filter(kind='followup').exclude(parent__isnull=True)
                           .values('parent')).order_by('-finished_at')[:3]):
            if not fu_tpl or budget < 3:
                break
            opened = list(_followup_logs(c, 'opened').values_list('place_id', flat=True))
            rest = list(_followup_logs(c, 'unopened').values_list('place_id', flat=True))
            ids = (opened + rest)[:budget]
            if len(ids) < 3:
                continue
            plans.append(AutopilotPlan.objects.create(
                day=day, kind='followup', title=f'Follow-up · {c.name}'[:160], parent=c, template=fu_tpl,
                audience=f'No reply to “{c.name}” ({len(opened)} opened it)', place_ids=ids,
                personalize=False, scheduled_for=at + timedelta(minutes=5),
                why=[f'Sent {FOLLOWUP_AFTER_DAYS}+ days ago; {len(ids)} have not replied.',
                     'Threaded as “Re:” so it reads like a personal nudge.',
                     f'Template “{fu_tpl.name}”. People who opened go first.']))
            budget -= len(ids)

    # 2. New leads from the best segment.
    if budget >= 5:
        segs = best_segments(limit=3)
        tpl, tpl_why = best_template()
        if segs and tpl:
            from .categories import apply_category
            seg = segs[0]
            pool = apply_category(_fresh_leads(), seg['filters']['cat'])
            city, city_why = _best_city(pool)
            ordered = list(pool.filter(city=city).order_by('-lead_score').values_list('id', flat=True)[:budget]) \
                if city else []
            if len(ordered) < budget:
                more = pool.exclude(id__in=ordered).order_by(
                    '-lead_score').values_list('id', flat=True)[:budget - len(ordered)]
                ordered += list(more)
            subject_b = ''
            if ap.ab_test and len(ordered) >= 10:
                from .ai_service import subject_ideas
                ideas, _ = subject_ideas(tpl.subject, tpl.body_html, seg['label'])
                subject_b = next((i for i in ideas if i.strip().lower() != tpl.subject.strip().lower()), '')
            why = [seg['why'], tpl_why]
            if city_why:
                why.append(city_why)
            if subject_b:
                why.append('Two subject lines are tested; the better one goes to the rest.')
            if ap.personalize:
                why.append('Each email opens with a personal first line about the lead.')
            label = f'{seg["label"]}' + (f' · {city}' if city else '')
            plans.append(AutopilotPlan.objects.create(
                day=day, kind='new', title=f'AI · {label} · {day:%d %b}'[:160], template=tpl,
                audience=f'{seg["label"]} — new leads{f", {city} first" if city else ""}'[:300],
                filters=seg['filters'], place_ids=ordered, subject_b=subject_b, personalize=ap.personalize,
                scheduled_for=at, why=why))

    for p in plans:
        if ap.mode == 'auto':
            approve(p, user=None)
        else:
            _notify(p)
    return plans


def approve(plan, user=None, template_id=None, at=None):
    """Turn a plan into a scheduled campaign. Returns the campaign or None."""
    from .email_views import queue_campaign
    ap = Autopilot.get()
    if plan.status != 'pending' or not ap.account:
        return None
    if template_id:
        plan.template = EmailTemplate.objects.filter(id=template_id).first() or plan.template
    when = max(at or plan.scheduled_for, timezone.now())
    ids = list(plan.place_ids)
    if plan.kind == 'new':                       # someone may have emailed them since the plan was made
        rows = list(Place.objects.filter(id__in=ids).values_list('id', 'email'))
        mailed = {e.lower() for e in EmailLog.objects.filter(status='sent', is_test=False, to_email__in=[r[1] for r in rows])
                  .values_list('to_email', flat=True)}
        keep = {i for i, e in rows if e.lower() not in mailed}
        ids = [i for i in ids if i in keep]
    res = queue_campaign(ap.account, ids, plan.template_id, throttle=3, name=plan.title,
                         scheduled_for=when if when > timezone.now() + timedelta(minutes=1) else None,
                         user=user, audience=plan.audience, parent=plan.parent,
                         thread_reply=plan.kind == 'followup', personalize=plan.personalize,
                         subject_b=plan.subject_b)
    c = res['campaign']
    plan.status = 'approved' if c else 'failed'
    plan.note = '' if c else 'Nobody left to email in this plan.'
    plan.campaign, plan.decided_by, plan.decided_at, plan.scheduled_for = c, user, timezone.now(), when
    plan.save()
    return c


def tick(now=None):
    """Run by the 10-minute timer."""
    now = timezone.localtime(now or timezone.now())
    AutopilotPlan.objects.filter(status='pending', day__lt=now.date()).update(status='expired')
    ap = Autopilot.get()
    if not ap.enabled or now.hour < PLAN_HOUR or now.hour >= 16:
        return []
    if ap.skip_weekends and now.weekday() >= 5:
        return []
    return plan_day(now.date())


def daily_brief():
    """For the dashboard: yesterday's results, today's plan, and replies waiting for an answer."""
    today = timezone.localdate()
    y0 = timezone.make_aware(datetime.combine(today - timedelta(days=1), time.min), timezone.get_current_timezone())
    y1 = y0 + timedelta(days=1)
    y = EmailLog.objects.filter(is_test=False, sent_at__gte=y0, sent_at__lt=y1).aggregate(
        sent=Count('id', filter=Q(status='sent')), opened=Count('id', filter=Q(status='sent', opened_count__gt=0)),
        replied=Count('id', filter=Q(replied_at__isnull=False)))
    waiting = EmailLog.objects.filter(replied_at__gte=timezone.now() - timedelta(days=7),
                                      reply_intent__in=('interested', 'pricing', 'question')).count()
    ap = Autopilot.get()
    return {'yesterday': y, 'plans': list(AutopilotPlan.objects.filter(day__gte=today).exclude(status__in=('skipped', 'expired'))
                                          .select_related('template', 'campaign').order_by('day', 'kind')[:4]),
            'waiting_replies': waiting, 'ap': ap}
