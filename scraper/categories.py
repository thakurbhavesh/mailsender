"""Grouped category filter shared by the send screen and social outreach.

A filter value is "g:<group>" for an AI/keyword group or "c:<raw category>"
for one not grouped yet. See CategoryGroup and email_views.organize_categories.
"""
from django.db.models import Count

from .models import CategoryGroup


def category_options(places):
    """Return (groups, ungrouped) for the given Place queryset, each [(label, count)]."""
    raw_counts = dict(
        places.exclude(category='').order_by()
        .values('category').annotate(n=Count('id')).values_list('category', 'n')
    )
    mapping = dict(CategoryGroup.objects.values_list('raw', 'group'))
    groups, ungrouped = {}, []
    for raw, n in raw_counts.items():
        if raw in mapping:
            groups[mapping[raw]] = groups.get(mapping[raw], 0) + n
        else:
            ungrouped.append((raw, n))
    groups = sorted(groups.items(), key=lambda g: (g[0] == 'Other', -g[1]))
    return groups, sorted(ungrouped, key=lambda c: -c[1])


def apply_category(places, cat):
    if cat.startswith('g:'):
        raws = CategoryGroup.objects.filter(group=cat[2:]).values_list('raw', flat=True)
        return places.filter(category__in=list(raws))
    if cat.startswith('c:'):
        return places.filter(category__iexact=cat[2:])
    return places


def ensure_locations():
    """Parse city/state for leads that were bulk-created without save() (imports, upserts)."""
    from .models import Place, lead_city, lead_state
    todo = list(Place.objects.filter(city__isnull=True).only('id', 'address')[:5000])
    for p in todo:
        p.city, p.state = lead_city(p.address)[:80], lead_state(p.address)
    if todo:
        Place.objects.bulk_update(todo, ['city', 'state'], batch_size=500)
    return len(todo)
