"""Monday report: what last week's emails did, and what to do next week."""
from datetime import datetime, time, timedelta

from django.db.models import Count, Q
from django.utils import timezone

from .models import EmailLog, Place, WeeklyReport

MIN_SENT = 10


def _rate(a, b):
    return round(100 * a / b, 1) if b else 0


def _totals(qs):
    a = qs.aggregate(sent=Count('id', filter=Q(status='sent')), failed=Count('id', filter=Q(status='failed')),
                     opened=Count('id', filter=Q(status='sent', opened_count__gt=0)),
                     clicked=Count('id', filter=Q(status='sent', clicked_count__gt=0)),
                     replied=Count('id', filter=Q(replied_at__isnull=False)))
    a['open_rate'], a['click_rate'] = _rate(a['opened'], a['sent']), _rate(a['clicked'], a['sent'])
    a['reply_rate'] = _rate(a['replied'], a['sent'])
    a['fail_rate'] = _rate(a['failed'], a['sent'] + a['failed'])
    return a


def _groups(qs, field, label_fn=lambda v: v):
    rows = (qs.filter(status='sent').values(field)
            .annotate(n=Count('id'), o=Count('id', filter=Q(opened_count__gt=0)),
                      r=Count('id', filter=Q(replied_at__isnull=False))))
    out = [{'name': label_fn(r[field]), 'sent': r['n'], 'open': _rate(r['o'], r['n']), 'replies': r['r']}
           for r in rows if r[field] and r['n'] >= MIN_SENT]
    return sorted(out, key=lambda x: (-(x['open'] + 5 * _rate(x['replies'], x['sent'])), -x['sent']))


def week_bounds(day=None):
    """Monday 00:00 → next Monday 00:00 (IST) of the week *before* `day`."""
    day = day or timezone.localdate()
    this_monday = day - timedelta(days=day.weekday())
    start = this_monday - timedelta(days=7)
    tz = timezone.get_current_timezone()
    return start, timezone.make_aware(datetime.combine(start, time.min), tz), \
        timezone.make_aware(datetime.combine(this_monday, time.min), tz)


def build(day=None, force=False):
    """Create (or refresh with force) the report for last week. Returns the WeeklyReport."""
    from .ai_features import INTENTS, weekly_advice
    from .models import CategoryGroup
    start, a, b = week_bounds(day)
    existing = WeeklyReport.objects.filter(week_start=start).first()
    if existing and not force:
        return existing
    real = EmailLog.objects.filter(is_test=False)
    week = real.filter(Q(sent_at__gte=a, sent_at__lt=b) | Q(sent_at__isnull=True, created_at__gte=a, created_at__lt=b))
    prev = real.filter(sent_at__gte=a - timedelta(days=7), sent_at__lt=a)
    groups = dict(CategoryGroup.objects.values_list('raw', 'group'))
    cats = {}
    for r in (week.filter(status='sent').values('place__category')
              .annotate(n=Count('id'), o=Count('id', filter=Q(opened_count__gt=0)),
                        rr=Count('id', filter=Q(replied_at__isnull=False)))):
        g = groups.get(r['place__category']) or r['place__category']
        if not g:
            continue
        c = cats.setdefault(g, {'name': g, 'sent': 0, 'o': 0, 'replies': 0})
        c['sent'] += r['n']; c['o'] += r['o']; c['replies'] += r['rr']
    cat_list = sorted([dict(c, open=_rate(c['o'], c['sent'])) for c in cats.values() if c['sent'] >= MIN_SENT],
                      key=lambda x: (-(x['open'] + 5 * _rate(x['replies'], x['sent'])), -x['sent']))
    cities = _groups(week, 'place__city')
    templates = _groups(week, 'template__name')
    replies = week.model.objects.filter(is_test=False, replied_at__gte=a, replied_at__lt=b)
    intents = [{'key': k, 'label': INTENTS.get(k, ('Other', ''))[0], 'icon': INTENTS.get(k, ('', '💬'))[1], 'n': n}
               for k, n in replies.values_list('reply_intent').annotate(n=Count('id')).order_by('-n')]
    data = {
        'from': start.isoformat(), 'to': (start + timedelta(days=6)).isoformat(),
        'this': _totals(week), 'prev': _totals(prev),
        'leads_added': Place.objects.filter(created_at__gte=a, created_at__lt=b).exclude(email='').count(),
        'cities': cities[:5], 'categories': cat_list[:5], 'templates': templates[:5],
        'best_city': cities[0] if cities else None, 'worst_city': cities[-1] if len(cities) > 1 else None,
        'best_template': templates[0] if templates else None, 'best_category': cat_list[0] if cat_list else None,
        'replies': intents,
    }
    data['tips'] = weekly_advice(data)
    rep, _ = WeeklyReport.objects.update_or_create(week_start=start, defaults={'data': data})
    return rep
