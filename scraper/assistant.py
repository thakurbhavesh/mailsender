"""Campaign Assistant: plan, test and send an email campaign in a chat.

The browser keeps the conversation state (category, state, city, count,
template) and posts it back with each message. The server never trusts it:
every option is checked against real data, the recipient list is rebuilt with
the same filter as Leads & Send, and nothing is sent without an explicit
"send" action from a button.

AI (Gemini or Groq, whichever is configured first) is used for three things:
reading free text into the form, answering questions with the account's real
numbers, and writing a fresh email for a segment. Every path also works
without AI, using keyword matching and data-only suggestions.
"""
import json
import re
from collections import Counter, defaultdict
from datetime import timedelta

from django.db.models import Avg, Count
from django.http import JsonResponse, QueryDict
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .categories import category_options
from .models import CategoryGroup, EmailLog, EmailTemplate, Place, lead_short_name

ANY = '*'
STEPS = ['category', 'state', 'city', 'count', 'template']

# Best first email per category group (names from chatnest_templates.py).
RECOMMEND = [
    (('software', ' it', 'technology'), 'CN 1 · Intro — Software & IT'),
    (('marketing', 'design', 'advertis', 'media'), 'CN 1 · Intro — Agencies & Design'),
    (('education',), 'CN 1 · Intro — Education'),
    (('finance', 'legal', 'business services', 'consult'), 'CN 1 · Intro — Finance, Legal & Services'),
]

MENU = [{'label': 'Start a campaign', 'desc': 'Create and launch your next campaign', 'icon': '🚀', 'action': 'start', 'primary': True},
        {'label': 'Suggest the best segment', 'desc': 'Find the right audience', 'icon': '📈', 'action': 'suggest'},
        {'label': "Today's report", 'desc': 'View campaign performance', 'icon': '📊', 'action': 'stats'},
        {'label': 'Analyze a website', 'desc': 'Audience and approach for any domain', 'icon': '🔍', 'action': 'analyze'}]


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


def _where(st):
    if st.get('state') in (None, '', ANY):
        return 'All of India'
    return st['state'] if st.get('city') in (None, '', ANY) else f"{st['city']}, {st['state']}"


def _templates():
    return list(EmailTemplate.objects.filter(is_active=True).order_by('name'))


def _recommended_template(st):
    cat = ' ' + _label_cat(st.get('category')).lower() + ' '
    names = {t.name: t for t in _templates()}
    for words, name in RECOMMEND:
        if any(w in cat for w in words) and name in names:
            return names[name]
    return names.get('CN 1 · Intro — Any business') or next(iter(names.values()), None)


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
def _sendable():
    from .email_views import sendable_places
    return sendable_places()


def _options():
    groups, _ = category_options(_sendable())
    places = _sendable().exclude(state='').order_by()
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
{{"intent": "campaign" | "suggest" | "stats" | "help" | "question",
  "category": <category or "*" for all categories or null>,
  "state": <state or "*" for all of India or null>,
  "city": <city or "*" for the whole state or null>,
  "count": <whole number, or "all", or null>,
  "template": <template or null>}}
Intents: "campaign" = they want to send emails now. "suggest" = they ask whom to target / which segment is best.
"stats" = numbers, opens, clicks, results. "help" = what can you do. "question" = anything else.
Map words like "IT companies" to the closest category, "UP" to "Uttar Pradesh", "Bangalore" to "Bengaluru".
Never invent values that are not in the lists."""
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
    out = {'intent': 'question'}
    if re.search(r'suggest|best segment|kisko|whom|target|recommend', low):
        out['intent'] = 'suggest'
    elif re.search(r'mail|email|bhej|send|campaign|bulk', low):
        out['intent'] = 'campaign'
    elif re.search(r'stat|report|kitn|open|click|result', low):
        out['intent'] = 'stats'
    elif re.search(r'^\s*(help|hi|hello|hey|namaste)\b|kya kar sak|what can you', low):
        out['intent'] = 'help'
    for c in opts['categories']:
        if any(len(w) > 3 and w in low for w in re.split(r'[ &/]+', c.lower())):
            out['category'] = c
            break
    for s in opts['states']:
        if s.lower() in low:
            out['state'] = s
    for c in opts['cities']:
        if f' {c.lower()}' in low:
            out['city'] = c
            break
    if re.search(r'\b(all|sab|sabko|saare|sabhi|everyone)\b', low):
        out['count'] = 'all'
    n = re.search(r'\b(\d{1,4})\b', low)
    if n:
        out['count'] = int(n.group(1))
    return out


def _merge(st, found, opts):
    """Copy only values that really exist into the state."""
    lc = lambda xs: {x.lower(): x for x in xs}
    cats, states, tpls = lc(opts['categories']), lc(opts['states']), lc(opts['templates'])
    cities = {c.lower(): (c, s) for c, s in opts['cities'].items()}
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
        st['city'], st['state'] = cities[v.lower()]
    v = found.get('count')
    if v == 'all' or (isinstance(v, int) and v > 0) or (isinstance(v, str) and v.isdigit()):
        st['count'] = 'all' if v == 'all' else int(v)
    v = found.get('template')
    if isinstance(v, str) and v.lower() in tpls:
        st['template_id'] = EmailTemplate.objects.filter(name=tpls[v.lower()]).values_list('id', flat=True).first()
    return st


# ─────────────────────────────── questions ───────────────────────────────
def _ask(st):
    """Ask for the first missing slot, or show the summary card."""
    if not st.get('category'):
        groups, _ = category_options(_sendable())
        chips = [{'label': f'{g} · {n}', 'set': {'category': 'g:' + g}} for g, n in groups[:10]]
        chips.append({'label': 'All categories', 'set': {'category': ANY}})
        return _reply(['Which **category** would you like to target?'], chips, st)

    if not st.get('state'):
        rows = Counter(_leads(st, with_city=False).exclude(state='').values_list('state', flat=True))
        if not rows:
            return _reply([f'Every lead in **{_label_cat(st["category"])}** has already been emailed.'],
                          [{'label': 'Choose another category', 'set': {'category': ''}}], st)
        chips = [{'label': f'{s} · {n}', 'set': {'state': s}} for s, n in rows.most_common(10)]
        chips.append({'label': f'All of India · {sum(rows.values())}', 'set': {'state': ANY, 'city': ANY}})
        return _reply(['Which **state**?'], chips, st)

    if st.get('state') == ANY:
        st['city'] = ANY
    if not st.get('city'):
        rows = Counter(_leads(st, with_city=False).exclude(city='').values_list('city', flat=True))
        total = _leads(st, with_city=False).count()
        chips = [{'label': f'{c} · {n}', 'set': {'city': c}} for c, n in rows.most_common(10)]
        chips.insert(0, {'label': f'All of {st["state"]} · {total}', 'set': {'city': ANY}})
        return _reply(['Which **city**? You can also take the whole state.'], chips, st)

    total = _leads(st).count()
    if total == 0:
        return _reply(['No new leads match this selection.'],
                      [{'label': 'Change city', 'set': {'city': ''}}, {'label': 'Change state', 'set': {'state': '', 'city': ''}},
                       {'label': 'Change category', 'set': {'category': '', 'state': '', 'city': ''}}], st)

    acc = _account()
    quota = acc.quota_remaining if acc else 0
    if not st.get('count'):
        chips = [{'label': f'{n} leads', 'set': {'count': n}} for n in (10, 25, 50, 100) if n < total]
        chips.append({'label': f'All {total}', 'set': {'count': 'all'}})
        limit = f' You can send **{quota}** more today from {acc.email}.' if acc else ''
        return _reply([f'**{total}** new leads match — each address counted once. **How many** should receive this?{limit}',
                       'Highest-scoring leads go first.'], chips, st)

    if not st.get('template_id'):
        rec = _recommended_template(st)
        chips = []
        if rec:
            chips.append({'label': f'★ {rec.name}', 'set': {'template_id': rec.id}, 'primary': True})
        chips.append({'label': '✨ Write a new email with AI', 'action': 'ai_write'})
        chips += [{'label': t.name, 'set': {'template_id': t.id}} for t in _templates() if not rec or t.id != rec.id]
        return _reply([f'Which **template**? The ★ one is the best match for this category ({len(_templates())} available).'], chips, st)

    return _summary(st, total, acc)


def _summary(st, total, acc):
    tpl = EmailTemplate.objects.filter(id=st['template_id'], is_active=True).first()
    if not tpl:
        st['template_id'] = None
        return _ask(st)
    n = total if st['count'] == 'all' else min(int(st['count']), total)
    first = _leads(st).first()
    sample = [lead_short_name(x) for x in _leads(st).values_list('name', flat=True)[:3]]
    quota = acc.quota_remaining if acc else 0
    sendable = min(n, quota) if acc else 0
    card = {
        'rows': [['Category', _label_cat(st['category'])], ['Location', _where(st)],
                 ['Recipients', f'{n} new leads, best score first'], ['Template', tpl.name],
                 ['From', acc.email if acc else 'No sending account'], ['Daily limit', f'{quota} left today']],
        'sample': sample,
        'warn': ('Add a Gmail account in Integrations before sending.' if not acc else
                 f'Only {quota} can go today because of the daily limit; the rest stay for tomorrow.' if n > quota else ''),
    }
    preview = reverse('email_template_preview', args=[tpl.id]) + (f'?place={first.id}' if first else '')
    chips = [{'label': f'Send to {sendable} leads', 'action': 'send', 'primary': True},
             {'label': 'Send me a test first', 'action': 'test'},
             {'label': 'Preview email', 'href': preview},
             {'label': 'Edit', 'action': 'edit'},
             {'label': 'Cancel', 'action': 'reset'}]
    if not sendable:
        chips = chips[1:]
    return _reply(['Here is your campaign. Please review it before sending.'], chips, st, card=card)


# ─────────────────────────────── actions ───────────────────────────────
def _do_send(st, user=None):
    from .email_views import queue_campaign
    acc = _account()
    tpl = EmailTemplate.objects.filter(id=st.get('template_id'), is_active=True).first()
    if not (acc and tpl and all(st.get(k) for k in ('category', 'state', 'city', 'count'))):
        return _ask(st)
    ids = list(_leads(st).values_list('id', flat=True))
    if st['count'] != 'all':
        ids = ids[:int(st['count'])]
    name = f'{_label_cat(st["category"])} · {_where(st)} · {timezone.localtime():%d %b}'
    r = queue_campaign(acc, ids, tpl.id, throttle=2, name=name, user=user,
                       audience=f'{_label_cat(st["category"])} · {_where(st)}')
    if not r['queued']:
        return _reply(['None of these leads has an email address any more.'], MENU, {})
    notes = []
    if r['dupes']:
        notes.append(f"{r['dupes']} duplicate address{'es' if r['dupes'] != 1 else ''} skipped")
    if r['later']:
        notes.append(f"{r['later']} will continue automatically tomorrow after today’s Gmail limit")
    mins = max(1, round(max(r['today'], 1) * 2.5 / 60))
    return _reply([f"Campaign **{name}** started: **{r['queued']}** emails, one every 2 seconds"
                   + (f" (about {mins} min for today’s batch)" if r['today'] else '') + '.'
                   + (f" {'; '.join(notes).capitalize()}." if notes else ''),
                   'Progress, opens and clicks update live under Campaigns on Leads & Send.'],
                  [{'label': 'View campaign progress', 'href': reverse('compose_bulk') + '#campaigns', 'primary': True},
                   {'label': 'Start another campaign', 'action': 'reset'}], {}, done=True)


def _do_test(request, st):
    from .email_service import send_test_copy
    acc = _account()
    tpl = EmailTemplate.objects.filter(id=st.get('template_id'), is_active=True).first()
    to = request.user.email or (acc.email if acc else '')
    if not (acc and tpl and to):
        return _reply(['To send a test, add your email in Settings and connect a Gmail account in Integrations.'], state=st)
    lead = _leads(st).first()
    log = send_test_copy(acc, tpl, to, place=lead)
    if log.status != 'sent':
        return _reply([f'The test could not be sent: {log.error_message}'], state=st)
    return _reply([f'Test sent to **{to}**' + (f', personalised as {lead_short_name(lead.name)}' if lead else '') + '.',
                   'Open it and click the button — the report updates within seconds.'],
                  [{'label': 'Send the campaign now', 'action': 'send', 'primary': True},
                   {'label': 'View test report', 'href': reverse('email_log_detail', args=[log.id])},
                   {'label': 'Edit', 'action': 'edit'}], st)


def _do_ai_write(st):
    """Draft a fresh email for the chosen segment and save it as a template."""
    from .ai_service import draft_template
    from .chatnest_templates import _shell
    cat, where = _label_cat(st.get('category')), _where(st)
    subject, body, err, usage = draft_template(
        goal=f'first email to {cat} businesses in {where}, asking for a short demo of TheChatNest',
        audience=f'{cat} businesses in {where}')
    if err or not body:
        return _reply([f'AI could not write the email right now ({(err or "empty reply")[:120]}). Pick a ready template instead.'],
                      [{'label': 'Show templates', 'set': {'template_id': None}}], st)
    name = f'AI · {cat} · {where} · {timezone.localdate():%d %b}'[:100]
    tpl = EmailTemplate.objects.create(name=name, subject=subject or 'An idea for {{short_name}}',
                                       body_html=_shell(body), description=f'Written by AI for {cat} in {where}',
                                       is_active=True)
    st['template_id'] = tpl.id
    provider = 'Groq' if (usage or {}).get('provider') == 'groq' else 'Gemini'
    data = json.loads(_ask(st).content)
    data['messages'] = [f'{provider} wrote a new email and saved it as **{name}**. Subject: *{subject}*',
                        'Open “Preview email” to read it before sending — you can edit it any time in Templates.'] + data['messages']
    return JsonResponse(data)


def _segments(limit=3):
    """Best untouched segments: (group, state, city) with many new leads and high scores."""
    groups = dict(CategoryGroup.objects.values_list('raw', 'group'))
    rows = (_leads({}, with_city=False).exclude(city='').order_by()
            .values('category', 'state', 'city').annotate(n=Count('id'), score=Avg('lead_score')))
    agg = defaultdict(lambda: [0, 0.0])
    for r in rows:
        g = groups.get(r['category'])
        if not g or g == 'Other':
            continue
        a = agg[(g, r['state'], r['city'])]
        a[1] = (a[1] * a[0] + (r['score'] or 0) * r['n']) / (a[0] + r['n'])
        a[0] += r['n']
    ranked = sorted(agg.items(), key=lambda kv: kv[1][0] * (kv[1][1] / 100 + .5), reverse=True)
    return [(g, s, c, n, round(sc)) for (g, s, c), (n, sc) in ranked[:limit]]


def _suggest():
    segs = _segments()
    if not segs:
        return _reply(['Every segment has already been emailed — time to add new leads.'], MENU)
    lines = [f'{i}. **{g}** in **{c}** — {n} new leads, average score {sc}' for i, (g, s, c, n, sc) in enumerate(segs, 1)]
    chips = [{'label': f'{g} · {c} · {n}', 'set': {'category': 'g:' + g, 'state': s, 'city': c}, 'primary': i == 0}
             for i, (g, s, c, n, sc) in enumerate(segs)]
    return _reply(['Best segments to email next, based on untouched leads and their quality:'] + lines
                  + ['Pick one and I will set up the rest.'], chips, {'active': True})


def _stats():
    now = timezone.now()
    base = EmailLog.objects.filter(is_test=False, status='sent')

    def nums(since):
        q = base.filter(sent_at__gte=since)
        sent = q.count()
        op, cl = q.filter(opened_count__gt=0).count(), q.filter(clicked_count__gt=0).count()
        return sent, op, cl, (round(100 * op / sent) if sent else 0)
    t = nums(timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0))
    w = nums(now - timedelta(days=7))
    new = Place.objects.exclude(email='').exclude(email__in=base.values('to_email')).values('email').distinct().count()
    tests = EmailLog.objects.filter(is_test=True, sent_at__gte=now - timedelta(days=7))
    tline = (f'Test emails this week: {tests.count()} sent, {tests.filter(opened_count__gt=0).count()} opened, '
             f'{tests.filter(clicked_count__gt=0).count()} clicked.') if tests.exists() else ''
    return _reply([f'**Today:** {t[0]} sent · {t[1]} opened · {t[2]} clicked',
                   f'**Last 7 days:** {w[0]} sent · {w[1]} opened ({w[3]}%) · {w[2]} clicked',
                   f'**{new}** email addresses have not been contacted yet.', tline],
                  [{'label': 'Start a campaign', 'action': 'start', 'primary': True},
                   {'label': 'Open dashboard', 'href': reverse('email_dashboard')}])


def _answer(message):
    """Answer a free question with the account's real numbers as context."""
    from .ai_service import PRODUCT_BRIEF, _generate
    base = EmailLog.objects.filter(is_test=False, status='sent')
    sent = base.count()
    acc = _account()
    ctx = {
        'emails_sent_total': sent,
        'open_rate_pct': round(100 * base.filter(opened_count__gt=0).count() / sent) if sent else 0,
        'click_rate_pct': round(100 * base.filter(clicked_count__gt=0).count() / sent) if sent else 0,
        'leads_with_email': Place.objects.exclude(email='').values('email').distinct().count(),
        'best_untouched_segments': [f'{g} in {c}, {s}: {n} leads' for g, s, c, n, _ in _segments(5)],
        'active_templates': [t.name for t in _templates()][:25],
        'daily_gmail_limit_left': acc.quota_remaining if acc else 0,
    }
    prompt = f"""You are the Campaign Assistant inside LeadHunt, an email outreach tool used to sell this product:
{PRODUCT_BRIEF}

Live account data (trust only this, do not invent numbers): {json.dumps(ctx, ensure_ascii=False)}

The user asks: {json.dumps(message, ensure_ascii=False)}

Answer as a sharp, professional email-marketing advisor. Always reply in clear, professional English,
even when the question is written in Hindi or Hinglish. At most 90 words. Use **bold** for key numbers. No headings.
If they want to send emails, tell them to press "Start a campaign". Never claim to have sent anything."""
    text, err, _ = _generate(prompt, kind='assistant')
    if err or not text:
        return None
    return text.strip()[:1200]



# ─────────────────────────── website analysis ───────────────────────────
DOMAIN_RE = re.compile(r'^(?:https?://)?(?:www\.)?([a-z0-9-]+(?:\.[a-z0-9-]+)+)(?:/\S*)?$', re.I)


def _public_host(host):
    """Refuse hosts that resolve to private, loopback or link-local addresses (no SSRF into the server's network)."""
    import ipaddress
    import socket
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False
    return True


def _fetch_text(url, limit=7000):
    """Fetch a public page and return (title, description, visible text). Follows at most 3 checked redirects."""
    import requests
    from html import unescape
    from urllib.parse import urljoin, urlparse
    headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36'}
    for _ in range(4):
        host = urlparse(url).hostname or ''
        if urlparse(url).scheme not in ('http', 'https') or not _public_host(host):
            return None
        r = requests.get(url, headers=headers, timeout=10, allow_redirects=False, stream=True)
        if r.is_redirect or r.status_code in (301, 302, 303, 307, 308):
            url = urljoin(url, r.headers.get('Location', ''))
            continue
        if r.status_code != 200:
            return None
        html = r.raw.read(1_500_000, decode_content=True).decode(r.encoding or 'utf-8', errors='ignore')
        title = re.search(r'<title[^>]*>(.*?)</title>', html, re.I | re.S)
        desc = re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)', html, re.I)
        body = re.sub(r'<(script|style|noscript|svg)[^>]*>.*?</\1>', ' ', html, flags=re.I | re.S)
        text = re.sub(r'\s+', ' ', unescape(re.sub(r'<[^>]+>', ' ', body))).strip()
        return (unescape(title.group(1).strip()) if title else '', unescape(desc.group(1)) if desc else '', text[:limit])
    return None


def _analyze(domain):
    from .ai_service import _generate
    url = 'https://' + domain
    try:
        page = _fetch_text(url) or _fetch_text('http://' + domain)
    except Exception:
        page = None
    if not page:
        return _reply([f'I could not open **{domain}**. Check the spelling, or try the full address (https://…).'],
                      [{'label': 'Try another domain', 'action': 'analyze'}], {'await': 'domain'})
    title, desc, text = page
    about = None
    try:
        about = _fetch_text(url.rstrip('/') + '/about', limit=2500)
    except Exception:
        pass
    groups, _ = category_options(_sendable())
    cats = {g: n for g, n in groups}
    prompt = f"""You are a senior B2B go-to-market strategist for the Indian market. Study this company's website and
produce an outreach brief. Professional English. Be specific to what the site actually says; do not invent facts.

Website: {domain}
Title: {title}
Meta description: {desc}
Home page text: {text}
About page text: {about[2] if about else '(none)'}

Our lead database has these business categories (with lead counts): {json.dumps(cats, ensure_ascii=False)}

Reply with ONLY this JSON:
{{"company": "<name>",
  "what_they_sell": "<one sentence>",
  "ideal_customers": ["<4-6 specific customer types>"],
  "company_size": "<typical size of a buyer>",
  "decision_makers": ["<3-4 job titles>"],
  "pain_points": ["<3-4 problems this product solves for them>"],
  "value_props": ["<3 short reasons to buy>"],
  "approach": {{"email": "<how to pitch by email, 1-2 sentences>", "linkedin": "<1-2 sentences>", "whatsapp": "<1-2 sentences>"}},
  "best_time": "<best days/times to reach them in IST>",
  "subject_lines": ["<3 subject lines, under 55 characters>"],
  "opening_line": "<a first line for a cold email>",
  "matching_categories": ["<up to 4 names copied EXACTLY from our category list that fit the ideal customers>"]}}"""
    out, err, usage = _generate(prompt, kind='domain_brief')
    m = re.search(r'\{.*\}', out or '', re.S)
    try:
        brief = json.loads(m.group(0)) if (m and not err) else None
    except ValueError:
        brief = None
    if not brief:
        return _reply([f'I opened **{domain}** but the AI could not analyse it right now ({(err or "unreadable reply")[:100]}).'],
                      [{'label': 'Try again', 'action': 'analyze'}], {'await': 'domain'})
    as_list = lambda v: [str(x) for x in v] if isinstance(v, list) else ([str(v)] if v else [])
    matches = [c for c in as_list(brief.get('matching_categories')) if c in cats][:4]
    card = {
        'kind': 'brief', 'domain': domain, 'company': str(brief.get('company') or domain)[:80],
        'summary': str(brief.get('what_they_sell') or '')[:300],
        'sections': [
            ['🎯 Ideal customers', as_list(brief.get('ideal_customers'))[:6]],
            ['👤 Decision makers', as_list(brief.get('decision_makers'))[:4]],
            ['🏢 Company size', as_list(brief.get('company_size'))[:1]],
            ['😣 Pain points', as_list(brief.get('pain_points'))[:4]],
            ['💎 Why they buy', as_list(brief.get('value_props'))[:3]],
        ],
        'approach': {k: str(v)[:300] for k, v in (brief.get('approach') or {}).items() if k in ('email', 'linkedin', 'whatsapp')},
        'best_time': str(brief.get('best_time') or '')[:120],
        'subjects': as_list(brief.get('subject_lines'))[:3],
        'opening': str(brief.get('opening_line') or '')[:300],
    }
    chips = [{'label': f'Email {c} · {cats[c]} leads', 'set': {'category': 'g:' + c}, 'primary': i == 0} for i, c in enumerate(matches)]
    chips.append({'label': 'Analyze another domain', 'action': 'analyze'})
    msgs = [f'Here is the outreach brief for **{card["company"]}**.']
    msgs.append('Matching segments in your leads are below — pick one to start a campaign.' if matches
                else 'None of your current lead categories is a close match — consider scraping the customer types listed above.')
    return _reply(msgs, chips, {'active': True} if matches else {}, card=card)


# ─────────────────────────── chat history ───────────────────────────
def chats(request):
    from .models import AssistantChat
    rows = AssistantChat.objects.filter(user=request.user).values('id', 'title', 'updated_at')[:40]
    return JsonResponse({'chats': [{'id': r['id'], 'title': r['title'], 'updated': r['updated_at'].isoformat()} for r in rows]})


def chat_get(request, chat_id):
    from django.shortcuts import get_object_or_404
    from .models import AssistantChat
    c = get_object_or_404(AssistantChat, id=chat_id, user=request.user)
    return JsonResponse({'id': c.id, 'title': c.title, 'log': c.log, 'state': c.state})


@require_POST
def chat_save(request):
    from .models import AssistantChat
    try:
        data = json.loads(request.body or b'{}')
    except ValueError:
        return JsonResponse({'ok': False}, status=400)
    log = data.get('log') if isinstance(data.get('log'), list) else []
    log = log[-80:]
    if len(json.dumps(log)) > 400_000:
        log = log[-30:]
    title = (data.get('title') or 'New chat')[:120]
    cid = data.get('id')
    c = AssistantChat.objects.filter(id=cid, user=request.user).first() if isinstance(cid, int) else None
    if c:
        c.log, c.state, c.title = log, data.get('state') or {}, title
        c.save()
    else:
        c = AssistantChat.objects.create(user=request.user, title=title, log=log, state=data.get('state') or {})
    return JsonResponse({'ok': True, 'id': c.id})


@require_POST
def chat_delete(request, chat_id):
    from .models import AssistantChat
    AssistantChat.objects.filter(id=chat_id, user=request.user).delete()
    return JsonResponse({'ok': True})


HELP = ['I can plan, test and send email campaigns for you. Try:',
        '• *"Start a campaign"* — I will ask for category, location, how many and which template',
        '• *"Send 50 emails to IT companies in Lucknow"* — everything in one line',
        '• *"Whom should I email next?"* — the best untouched segments',
        '• *"How many opened today?"* — a quick report',
        '• *"Analyze stripe.com"* — target audience and how to approach them',
        'You always see a summary first, and you can send yourself a test before the real send.']


@require_POST
def assistant(request):
    try:
        data = json.loads(request.body or b'{}')
    except ValueError:
        data = {}
    st = {k: v for k, v in (data.get('state') or {}).items() if k in STEPS + ['template_id', 'active', 'await']}
    action, message = data.get('action'), (data.get('message') or '').strip()[:500]

    if action == 'reset':
        return _reply(['How can I help?'], MENU, {})
    if action == 'start':
        return _ask({'active': True})
    if action == 'stats':
        return _stats()
    if action == 'suggest':
        return _suggest()
    if action == 'analyze':
        return _reply(['Which website should I analyse? Type a domain, e.g. **thechatnest.com**.',
                       'I will read it and tell you the target audience, who decides, their pain points and how to approach them.'],
                      [], {'await': 'domain'})
    if action == 'send':
        return _do_send(st, request.user)
    if action == 'test':
        return _do_test(request, st)
    if action == 'ai_write':
        return _do_ai_write(st)
    if action == 'edit':
        chips = [{'label': f'Category · {_label_cat(st.get("category"))}', 'set': {'category': '', 'state': '', 'city': '', 'count': None}},
                 {'label': f'Location · {_where(st)}', 'set': {'state': '', 'city': '', 'count': None}},
                 {'label': f'Recipients · {st.get("count")}', 'set': {'count': None}},
                 {'label': 'Template', 'set': {'template_id': None}}]
        return _reply(['What would you like to change?'], chips, st)
    if isinstance(data.get('set'), dict):
        for k, v in data['set'].items():
            if k in STEPS + ['template_id']:
                st[k] = v
        if data['set'].get('state') and data['set']['state'] != ANY and 'city' not in data['set']:
            st['city'] = ''
        st['active'] = True
        return _ask(st)

    if not message:
        return _reply(['Hello! 👋 I am your **Campaign Assistant**.', 'I can plan, test and send email campaigns for you. Try:'], MENU, st)

    dm = DOMAIN_RE.match(message.strip())
    if dm and (st.get('await') == 'domain' or ' ' not in message.strip()):
        return _analyze(dm.group(1).lower())
    m2 = re.search(r'(?:analy[sz]e|audience (?:for|of)|research)\s+(?:https?://)?(?:www\.)?([a-z0-9-]+(?:\.[a-z0-9-]+)+)', message, re.I)
    if m2:
        return _analyze(m2.group(1).lower())

    opts = _options()
    found = _extract_ai(message, opts)
    from_ai = found is not None
    found = found or _extract_keywords(message, opts)
    intent = found.get('intent')
    if intent == 'stats':
        return _stats()
    if intent == 'suggest':
        return _suggest()
    if intent == 'help':
        return _reply(HELP, MENU, st)
    # Mid-campaign, a bare "Lucknow" or "50" fills the next slot. But when the AI reads the
    # message as a question ("what subject line for agencies?"), answer it instead.
    continues = (st.get('active') and not (from_ai and intent == 'question')
                 and any(found.get(k) for k in ('category', 'state', 'city', 'count', 'template')))
    if intent == 'campaign' or continues:
        st = _merge(st, found, opts)
        st['active'] = True
        return _ask(st)
    answer = _answer(message)
    if answer:
        return _reply([answer], MENU + ([{'label': 'Continue my campaign', 'set': {}}] if st.get('active') else []), st)
    return _reply(['I could not reach the AI to answer that. Here is what I can do right away:'] + HELP[1:5], MENU, st)
