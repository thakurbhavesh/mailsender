"""Chat assistant that builds and sends an email campaign one question at a time.

The browser keeps the conversation state (category, state, city, count,
template) and posts it back with each message. The server never trusts it:
every option is checked against real data, the recipient list is rebuilt with
the same filter as Leads & Send, and nothing is sent without an explicit
"send" action from a button.

Free text ("lucknow ki software companies ko 50 mail bhejo") goes to the
configured AI (Gemini or Groq) to pull out the slots; if the AI is down a
keyword matcher does the same job less cleverly.
"""
import json
import re
from collections import Counter
from datetime import timedelta

from django.http import JsonResponse, QueryDict
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .categories import category_options
from .models import EmailAccount, EmailLog, EmailTemplate, Place

ANY = '*'
STEPS = ['category', 'state', 'city', 'count', 'template']

# Best first email per category group (template names from chatnest_templates.py).
RECOMMEND = [
    (('software', ' it'), 'CN 1 · Intro — Software & IT'),
    (('marketing', 'design', 'advertis'), 'CN 1 · Intro — Agencies & Design'),
    (('education',), 'CN 1 · Intro — Education'),
    (('finance', 'legal', 'business services', 'consult'), 'CN 1 · Intro — Finance, Legal & Services'),
]


# ─────────────────────────────── helpers ───────────────────────────────
def _params(st, with_city=True):
    q = QueryDict(mutable=True)
    q['mailed'] = 'new'
    if st.get('category') and st['category'] != ANY:
        q['cat'] = st['category']
    if st.get('state') and st['state'] != ANY:
        q['state'] = st['state']
    if with_city and st.get('city') and st['city'] != ANY:
        q['city'] = st['city']
    return q


def _leads(st, with_city=True):
    from .email_views import filtered_leads
    places, _ = filtered_leads(_params(st, with_city))
    return places


def _label_cat(v):
    return 'All categories' if v in (None, '', ANY) else v[2:]


def _templates():
    return list(EmailTemplate.objects.filter(is_active=True).order_by('name'))


def _recommended_template(st):
    cat = ' ' + _label_cat(st.get('category')).lower() + ' '
    names = {t.name: t for t in _templates()}
    for words, name in RECOMMEND:
        if any(w in cat for w in words) and name in names:
            return names[name]
    return names.get('CN 1 · Intro — Any business') or (next(iter(names.values()), None))


def _account():
    from .email_service import get_default_account
    a = get_default_account()
    if a:
        a.reset_quota_if_needed()
    return a


def _reply(texts, chips=None, state=None, card=None, done=False):
    return JsonResponse({'messages': [t for t in texts if t], 'chips': chips or [], 'state': state or {},
                         'card': card, 'done': done})


# ─────────────────────────── understanding text ──────────────────────────
def _options(st):
    groups, _ = category_options(Place.objects.exclude(email=''))
    places = Place.objects.exclude(email='').exclude(state='')
    states = Counter(places.values_list('state', flat=True))
    cities = Counter(places.exclude(city='').values_list('state', 'city'))
    return {
        'categories': [g for g, _ in groups],
        'states': [s for s, _ in states.most_common()],
        'cities': {c: s for (s, c), _ in cities.most_common(300)},
        'templates': [t.name for t in _templates()],
    }


def _extract_ai(message, opts):
    from .ai_service import _generate
    prompt = f"""You read one message from an email marketer (English, Hindi or Hinglish) and fill a form.

Allowed values — copy them EXACTLY, or use null:
categories: {json.dumps(opts['categories'], ensure_ascii=False)}
states: {json.dumps(opts['states'], ensure_ascii=False)}
cities: {json.dumps(list(opts['cities'])[:200], ensure_ascii=False)}
templates: {json.dumps(opts['templates'], ensure_ascii=False)}

Message: {json.dumps(message, ensure_ascii=False)}

Reply with ONLY this JSON:
{{"intent": "campaign" | "stats" | "help" | "other",
  "category": <category or "*" for all categories or null>,
  "state": <state or "*" for all of India or null>,
  "city": <city or "*" for the whole state or null>,
  "count": <whole number, or "all", or null>,
  "template": <template or null>}}
Rules: "campaign" = they want to send emails. Map words like "IT companies" to the closest category,
"UP" to "Uttar Pradesh", "Bangalore" to "Bengaluru". Never invent values that are not in the lists."""
    text, err, _ = _generate(prompt, kind='assistant')
    if err or not text:
        return None
    m = re.search(r'\{.*\}', text, re.S)
    try:
        return json.loads(m.group(0)) if m else None
    except ValueError:
        return None


def _extract_keywords(message, opts):
    low = ' ' + message.lower() + ' '
    out = {'intent': 'other'}
    if re.search(r'mail|email|bhej|send|campaign|bulk', low):
        out['intent'] = 'campaign'
    elif re.search(r'stat|report|kitn|open|click|result|dashboard', low):
        out['intent'] = 'stats'
    elif re.search(r'help|kya kar|madad|how', low):
        out['intent'] = 'help'
    for c in opts['categories']:
        if any(w and w in low for w in re.split(r'[ &/]+', c.lower()) if len(w) > 3):
            out['category'] = c
            break
    for s in opts['states']:
        if s.lower() in low:
            out['state'] = s
    for c in opts['cities']:
        if f' {c.lower()} ' in low or f' {c.lower()}' in low:
            out['city'] = c
            break
    if re.search(r'\b(all|sab|sabko|saare|sabhi)\b', low):
        out['count'] = 'all'
    n = re.search(r'\b(\d{1,4})\b', low)
    if n:
        out['count'] = int(n.group(1))
    return out


def _merge(st, found, opts):
    """Copy only values that really exist into the state."""
    lc = lambda xs: {x.lower(): x for x in xs}
    cats, states = lc(opts['categories']), lc(opts['states'])
    cities = {c.lower(): (c, s) for c, s in opts['cities'].items()}
    tpls = lc(opts['templates'])
    v = found.get('category')
    if v == ANY:
        st['category'] = ANY
    elif isinstance(v, str) and v.lower() in cats:
        st['category'] = 'g:' + cats[v.lower()]
    v = found.get('state')
    if v == ANY:
        st['state'] = ANY
    elif isinstance(v, str) and v.lower() in states:
        st['state'] = states[v.lower()]
    v = found.get('city')
    if v == ANY:
        st['city'] = ANY
    elif isinstance(v, str) and v.lower() in cities:
        city, state = cities[v.lower()]
        st['city'], st['state'] = city, state
    v = found.get('count')
    if v == 'all' or (isinstance(v, int) and v > 0) or (isinstance(v, str) and v.isdigit()):
        st['count'] = 'all' if v == 'all' else int(v)
    v = found.get('template')
    if isinstance(v, str) and v.lower() in tpls:
        st['template_id'] = EmailTemplate.objects.filter(name=tpls[v.lower()]).values_list('id', flat=True).first()
    return st


# ─────────────────────────────── questions ───────────────────────────────
def _ask(st):
    """Return the reply for the first slot that is still empty, or the summary card."""
    if not st.get('category'):
        groups, _ = category_options(Place.objects.exclude(email=''))
        chips = [{'label': f'{g} · {n}', 'set': {'category': 'g:' + g}} for g, n in groups[:10]]
        chips.append({'label': 'All categories', 'set': {'category': ANY}})
        return _reply(['Kis **category** ko mail bhejna hai?'], chips, st)

    if not st.get('state'):
        rows = Counter(_leads(st, with_city=False).exclude(state='').values_list('state', flat=True))
        if not rows:
            return _reply([f'**{_label_cat(st["category"])}** mein abhi koi nayi lead nahi bachi jise mail na gaya ho.'],
                          [{'label': 'Doosri category chuno', 'set': {'category': ''}}], st)
        chips = [{'label': f'{s} · {n}', 'set': {'state': s}} for s, n in rows.most_common(10)]
        chips.append({'label': f'Poora India · {sum(rows.values())}', 'set': {'state': ANY, 'city': ANY}})
        return _reply(['Kaunsa **state**?'], chips, st)

    if st.get('state') == ANY:
        st['city'] = ANY
    if not st.get('city'):
        rows = Counter(_leads(st, with_city=False).exclude(city='').values_list('city', flat=True))
        total = _leads(st, with_city=False).count()
        chips = [{'label': f'{c} · {n}', 'set': {'city': c}} for c, n in rows.most_common(10)]
        chips.insert(0, {'label': f'Poora {st["state"]} · {total}', 'set': {'city': ANY}})
        return _reply(['Kaunsa **city**? (ya poora state)'], chips, st)

    total = _leads(st).count()
    if total == 0:
        return _reply(['Is filter mein koi nayi lead nahi mili.'],
                      [{'label': 'City badlo', 'set': {'city': ''}}, {'label': 'State badlo', 'set': {'state': '', 'city': ''}},
                       {'label': 'Category badlo', 'set': {'category': '', 'state': '', 'city': ''}}], st)

    acc = _account()
    quota = acc.quota_remaining if acc else 0
    if not st.get('count'):
        nums = [n for n in (10, 25, 50, 100) if n < total]
        chips = [{'label': f'{n} leads', 'set': {'count': n}} for n in nums]
        chips.append({'label': f'Sab {total}', 'set': {'count': 'all'}})
        note = f' Aaj {acc.email} se **{quota}** aur mail ja sakte hain.' if acc else ''
        return _reply([f'**{total}** nayi leads mili (har email ek hi baar). **Kitno** ko bhejna hai?{note}',
                       'Best score wali leads pehle jayengi.'], chips, st)

    if not st.get('template_id'):
        rec = _recommended_template(st)
        tpls = _templates()
        chips = []
        if rec:
            chips.append({'label': f'⭐ {rec.name}', 'set': {'template_id': rec.id}})
        chips += [{'label': t.name, 'set': {'template_id': t.id}} for t in tpls if not rec or t.id != rec.id][:9]
        return _reply(['Kaunsa **template**? ⭐ wala is category ke liye sabse sahi hai.'], chips, st)

    return _summary(st, total, acc)


def _summary(st, total, acc):
    tpl = EmailTemplate.objects.filter(id=st['template_id'], is_active=True).first()
    if not tpl:
        st['template_id'] = None
        return _ask(st)
    n = total if st['count'] == 'all' else min(int(st['count']), total)
    from .models import lead_short_name
    sample = [lead_short_name(n) for n in _leads(st).values_list('name', flat=True)[:3]]
    where = 'Poora India' if st['state'] == ANY else (st['state'] if st['city'] == ANY else f"{st['city']}, {st['state']}")
    quota = acc.quota_remaining if acc else 0
    card = {
        'rows': [['Category', _label_cat(st['category'])], ['Location', where], ['Leads', f'{n} (best score first, new only)'],
                 ['Template', tpl.name], ['From', acc.email if acc else '— no account —'],
                 ['Today left', f'{quota} emails']],
        'sample': sample,
        'warn': (f'Aaj ki limit ki wajah se sirf {quota} jayenge, baaki kal.' if acc and n > quota else
                 ('Pehle Integrations mein Gmail account jodo.' if not acc else '')),
    }
    chips = [{'label': f'🚀 Send to {min(n, quota) if acc else 0} leads', 'action': 'send', 'primary': True},
             {'label': '🧪 Pehle mujhe test bhejo', 'action': 'test'},
             {'label': '✏️ Kuch badlo', 'action': 'edit'},
             {'label': 'Cancel', 'action': 'reset'}]
    if not acc or quota <= 0:
        chips = chips[1:]
    return _reply(['Ye raha campaign — check karke bhejo:'], chips, st, card=card)


# ─────────────────────────────── actions ───────────────────────────────
def _do_send(request, st):
    from .email_views import queue_campaign
    acc = _account()
    tpl = EmailTemplate.objects.filter(id=st.get('template_id'), is_active=True).first()
    if not (acc and tpl and all(st.get(k) for k in ('category', 'state', 'city', 'count'))):
        return _ask(st)
    ids = list(_leads(st).values_list('id', flat=True))
    if st['count'] != 'all':
        ids = ids[:int(st['count'])]
    r = queue_campaign(acc, ids, tpl.id, throttle=2)
    if not r['queued']:
        return _reply([f'Aaj {acc.email} ki limit poori ho gayi hai. Integrations mein doosra Gmail jodo ya kal bhejo.'], state={})
    extra = []
    if r['dupes']:
        extra.append(f"{r['dupes']} duplicate address skip kiye")
    if r['over']:
        extra.append(f"{r['over']} kal ke liye bache")
    mins = max(1, round(r['queued'] * 2.5 / 60))
    return _reply([f"🚀 **{r['queued']}** mail bhejna shuru! Har 2 second mein ek — lagbhag {mins} min lagenge."
                   + (f" ({', '.join(extra)})" if extra else ''),
                   f"Opens aur clicks [Email History]({reverse('email_history')}) mein dikhenge."],
                  [{'label': '📨 Email History kholo', 'href': reverse('email_history')},
                   {'label': '➕ Ek aur campaign', 'action': 'reset'}], {}, done=True)


def _do_test(request, st):
    from .email_service import send_test_copy
    acc = _account()
    tpl = EmailTemplate.objects.filter(id=st.get('template_id'), is_active=True).first()
    to = request.user.email or (acc.email if acc else '')
    if not (acc and tpl and to):
        return _reply(['Test ke liye Settings mein apna email daalo aur ek Gmail account jodo.'], state=st)
    lead = _leads(st).first()
    log = send_test_copy(acc, tpl, to, place=lead)
    if log.status != 'sent':
        return _reply([f'Test nahi gaya: {log.error_message}'], state=st)
    chips = [{'label': '🚀 Ab sabko bhejo', 'action': 'send', 'primary': True},
             {'label': '👀 Test ka report', 'href': reverse('email_log_detail', args=[log.id])},
             {'label': '✏️ Kuch badlo', 'action': 'edit'}]
    return _reply([f'🧪 Test **{to}** par bhej diya{f" ({lead.name} ke naam se)" if lead else ""}. '
                   'Inbox mein kholo aur button dabao — open/click report mein turant dikhega.'], chips, st)


def _stats():
    now = timezone.now()
    base = EmailLog.objects.filter(is_test=False, status='sent')
    def nums(since):
        q = base.filter(sent_at__gte=since)
        sent = q.count()
        op, cl = q.filter(opened_count__gt=0).count(), q.filter(clicked_count__gt=0).count()
        return sent, op, cl, (round(100 * op / sent) if sent else 0)
    t = nums(now.replace(hour=0, minute=0, second=0, microsecond=0))
    w = nums(now - timedelta(days=7))
    new = Place.objects.exclude(email='').exclude(email__in=base.values('to_email')).values('email').distinct().count()
    return _reply([f'📊 **Aaj:** {t[0]} bheje · {t[1]} khule · {t[2]} click',
                   f'**Pichhle 7 din:** {w[0]} bheje · {w[1]} khule ({w[3]}%) · {w[2]} click',
                   f'**{new}** email address abhi tak ek baar bhi mail nahi hue.'],
                  [{'label': '✉️ Mail bhejo', 'action': 'start'}, {'label': 'Dashboard', 'href': reverse('email_dashboard')}])


HELP = ['Main campaign banane mein madad karta hoon. Bas likho, jaise:',
        '• *"mail bhejo"* — main category, state, city, kitne, template poochhunga',
        '• *"Lucknow ki software companies ko 50 mail bhejo"* — sab ek saath',
        '• *"aaj kitne open hue"* — report',
        'Bhejne se pehle hamesha summary dikhaunga, aur aap test bhi le sakte ho.']


@require_POST
def assistant(request):
    try:
        data = json.loads(request.body or b'{}')
    except ValueError:
        data = {}
    st = {k: v for k, v in (data.get('state') or {}).items() if k in STEPS + ['template_id', 'active']}
    action, message = data.get('action'), (data.get('message') or '').strip()[:500]

    if action == 'reset':
        return _reply(['Theek hai. Kya karna hai?'], [{'label': '✉️ Mail bhejo', 'action': 'start'},
                                                      {'label': '📊 Aaj ka report', 'action': 'stats'}], {})
    if action == 'start':
        return _ask({'active': True})
    if action == 'stats':
        return _stats()
    if action == 'send':
        return _do_send(request, st)
    if action == 'test':
        return _do_test(request, st)
    if action == 'edit':
        chips = [{'label': f'Category: {_label_cat(st.get("category"))}', 'set': {'category': '', 'state': '', 'city': '', 'count': None}},
                 {'label': f'Location', 'set': {'state': '', 'city': '', 'count': None}},
                 {'label': f'Kitne: {st.get("count")}', 'set': {'count': None}},
                 {'label': 'Template', 'set': {'template_id': None}}]
        return _reply(['Kya badalna hai?'], chips, st)
    if isinstance(data.get('set'), dict):
        for k, v in data['set'].items():
            if k in STEPS + ['template_id']:
                st[k] = v
        if data['set'].get('state') and data['set']['state'] != ANY and 'city' not in data['set']:
            st['city'] = ''
        st['active'] = True
        return _ask(st)

    if not message:
        return _reply(HELP, [{'label': '✉️ Mail bhejo', 'action': 'start'}, {'label': '📊 Aaj ka report', 'action': 'stats'}], st)

    opts = _options(st)
    found = _extract_ai(message, opts) or _extract_keywords(message, opts)
    intent = found.get('intent')
    if intent == 'stats' and not st.get('active'):
        return _stats()
    if intent == 'help':
        return _reply(HELP, [{'label': '✉️ Mail bhejo', 'action': 'start'}], st)
    if intent == 'campaign' or st.get('active'):
        st = _merge(st, found, opts)
        st['active'] = True
        return _ask(st)
    return _reply(['Main abhi sirf mail campaign aur report mein madad kar sakta hoon.'] + HELP[1:3],
                  [{'label': '✉️ Mail bhejo', 'action': 'start'}, {'label': '📊 Aaj ka report', 'action': 'stats'}], st)
