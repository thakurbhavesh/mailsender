"""AI helpers for campaigns: personal opening lines, reading replies, weekly report.

Every function has a plain fallback, so a send never fails because the AI is
off, slow or out of quota.
"""
import json
import re

from .ai_service import _generate
from .models import lead_city, lead_short_name

BANNED = re.compile(r'hope (this|you)|i came across your|i noticed your website|impressive|amazing|'
                    r'\bAI\b|as an? (ai|language model)', re.I)


# ─────────────────────────── 1. Personal first line ───────────────────────────
def _site_text(url, limit=1800):
    if not url:
        return ''
    try:
        from .enrichment import _fetch, is_platform_domain
        from urllib.parse import urlparse
        if is_platform_domain(urlparse(url if '//' in url else '//' + url).hostname or ''):
            return ''
        html, _ = _fetch(url if url.startswith('http') else 'https://' + url, timeout=8)
    except Exception:
        return ''
    if not html:
        return ''
    title = re.search(r'<title[^>]*>(.*?)</title>', html, re.I | re.S)
    desc = re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)', html, re.I)
    body = re.sub(r'<(script|style|noscript)[^>]*>.*?</\1>', ' ', html, flags=re.I | re.S)
    body = re.sub(r'<[^>]+>', ' ', body)
    body = re.sub(r'\s+', ' ', body)
    parts = [title.group(1).strip() if title else '', desc.group(1).strip() if desc else '', body[:limit]]
    return ' | '.join(p for p in parts if p)[:limit]


def fallback_opening(place):
    city = lead_city(place.address)
    cat = (place.category or 'business').lower()
    name = lead_short_name(place.name) or 'your team'
    return f'I was looking at {cat} businesses in {city}, and {name} stood out.' if city else \
        f'I was looking at {cat} businesses, and {name} stood out.'


def opening_line(place, refresh=False):
    """One personal sentence about this lead. Cached on the lead."""
    if place.ai_opening and not refresh:
        return place.ai_opening
    site = _site_text(place.website)
    prompt = f"""Write ONE opening sentence (max 24 words) for a B2B cold email to this business.
Business: {place.name}
Category: {place.category or 'unknown'}
City: {lead_city(place.address) or 'India'}
Google rating: {place.rating or 'n/a'} ({place.reviews_count or 0} reviews)
Their website says: {site or '(no website text available)'}

Rules: mention one specific, real detail from the information above (a service they offer, who they serve,
their location or their reviews). Professional, warm English. No flattery words like "impressive" or "amazing",
no "I hope this finds you well", no "I came across", do not mention AI or that you read their website,
do not pitch anything. Return only the sentence."""
    text, err, _ = _generate(prompt, kind='opening', place=place)
    line = (text or '').strip().strip('"').split('\n')[0].strip()
    if err or not line or len(line) > 220 or BANNED.search(line):
        line = fallback_opening(place)
    if not line.endswith(('.', '!', '?')):
        line += '.'
    type(place).objects.filter(pk=place.pk).update(ai_opening=line[:300])
    place.ai_opening = line[:300]
    return place.ai_opening


def insert_opening(body, line):
    """Put the line where the template asks ({{opening}}), else right after the greeting."""
    if '{{opening}}' in body:
        return body.replace('{{opening}}', line)
    m = re.search(r'</p>|<br\s*/?>\s*<br\s*/?>', body, re.I)
    if m and len(re.sub(r'<[^>]+>', '', body[:m.start()]).strip()) <= 60:     # first block is "Hi X,"
        return body[:m.end()] + f'<p>{line}</p>' + body[m.end():]
    return f'<p>{line}</p>' + body


# ─────────────────────────── 2. Understanding replies ───────────────────────────
INTENTS = {
    'interested': ('Interested', '🔥'),
    'pricing': ('Asked about price', '💰'),
    'question': ('Has a question', '❓'),
    'not_now': ('Not right now', '⏳'),
    'not_interested': ('Not interested', '🚫'),
    'unsubscribe': ('Unsubscribe', '✋'),
    'other': ('Other', '💬'),
}
RULES = [
    ('unsubscribe', r'unsubscribe|remove me|stop (emailing|sending)|do not (email|contact)|take me off'),
    ('not_interested', r'not interested|no thanks|no, thank|we are not looking|don.?t need|already (have|use)'),
    ('pricing', r'\b(price|prices|pricing|cost|costs|charges|quotation|quote|how much|rates?|plans?)\b'),
    ('not_now', r'later|next (month|quarter|year)|not now|busy|after (diwali|the)|get back to you'),
    ('interested', r'interested|call me|let.?s (talk|connect|discuss)|\bbook\b|\bdemo\b|schedule|sounds good|share more|send (me )?details'),
    ('question', r'\?'),
]


def classify_reply(text, subject='', name=''):
    """Returns (intent, draft). Rules first; AI refines and writes the answer when available."""
    low = (text or '').lower()
    intent = next((k for k, pat in RULES if re.search(pat, low)), 'other')
    prompt = f"""A prospect replied to our cold email about TheChatNest (a self-hosted team chat app by VVM Technologies;
plans for small teams to enterprise, free trial, works in Indian languages).
Our subject: {subject}
Their name/company: {name}
Their reply: \"\"\"{(text or '')[:1500]}\"\"\"

1) Classify the reply as exactly one of: interested, pricing, question, not_now, not_interested, unsubscribe, other.
2) Write a short reply we can send back (professional English, 40-90 words, no subject line, sign off as "Team TheChatNest").
   - interested: thank them and propose a 20-minute demo this week, ask for a suitable time.
   - pricing: say plans depend on team size, ask how many users, offer the free trial and a quick call.
   - question: answer briefly if you can, otherwise offer a call.
   - not_now: thank them, say you will check back in a couple of months.
   - not_interested / unsubscribe: thank them politely and confirm they will not be emailed again.
Reply with ONLY JSON: {{"intent": "...", "reply": "..."}}"""
    raw, err, _ = _generate(prompt, kind='reply')
    draft = ''
    if not err and raw:
        m = re.search(r'\{.*\}', raw, re.S)
        try:
            data = json.loads(m.group(0)) if m else {}
            if data.get('intent') in INTENTS:
                intent = data['intent']
            draft = (data.get('reply') or '').strip()
        except (ValueError, AttributeError):
            pass
    if not draft:
        draft = {
            'interested': 'Thank you for getting back to us. Would a 20-minute demo this week suit you? Please share a '
                          'convenient time and the best number to reach you.\n\nTeam TheChatNest',
            'pricing': 'Thanks for asking. Pricing depends on the number of users — how many people would use it? '
                       'You can also start a free trial, and we are happy to walk you through the plans on a quick call.'
                       '\n\nTeam TheChatNest',
            'not_now': 'Thank you for letting us know. We will check back in a couple of months.\n\nTeam TheChatNest',
            'not_interested': 'Thank you for your reply. We will not email you again.\n\nTeam TheChatNest',
            'unsubscribe': 'Done — you have been removed from our list and will not hear from us again.\n\nTeam TheChatNest',
        }.get(intent, 'Thank you for your reply. Could we set up a short call to answer this properly? '
                      'Please share a suitable time.\n\nTeam TheChatNest')
    return intent, draft[:2000]


# ─────────────────────────── 4. Weekly report ───────────────────────────
def weekly_advice(data):
    """Three recommendations for next week. Falls back to rule-based advice."""
    prompt = f"""You are an email marketing analyst for an Indian B2B SaaS (TheChatNest). Here are last week's cold email
results as JSON: {json.dumps(data)[:3500]}

Write exactly 3 short recommendations for next week (one sentence each, professional English, specific: name the
city, category or template from the data). Only use what the data shows; never suggest changing the data or the
report itself. Reply as 3 lines starting with "- "."""
    if data['this']['sent'] < 10:          # too little to analyse: plain, practical advice
        text, err = '', 'thin'
    else:
        text, err, _ = _generate(prompt, kind='weekly')
    tips = [l.strip('-• ').strip() for l in (text or '').splitlines() if l.strip().startswith(('-', '•'))][:3] \
        if not err else []
    if len(tips) >= 2:
        return tips
    tips = []
    if data.get('best_city'):
        tips.append(f'Send more to {data["best_city"]["name"]} — it had the best open rate '
                    f'({data["best_city"]["open"]}%).')
    if data.get('best_template'):
        tips.append(f'Reuse “{data["best_template"]["name"]}” — your strongest template last week.')
    if data['this']['fail_rate'] >= 8:
        tips.append(f'{data["this"]["fail_rate"]}% of emails failed — verify emails before the next campaign.')
    if data['this']['sent'] == 0:
        tips.append('No emails went out last week — plan at least one campaign for this week.')
    if data['this']['sent'] and data['this']['open_rate'] < 25:
        tips.append(f'Open rate was {data["this"]["open_rate"]}% — turn on the A/B subject test to find a stronger subject.')
    if data['this']['sent'] and not data['this'].get('replied'):
        tips.append('No replies yet — turn on the personal first line so each email opens with something about the lead.')
    tips.append('Follow up with everyone who opened but did not reply, 3–4 days after the first email.')
    tips.append('Verify emails before sending so fewer bounce and your sender stays trusted.')
    return tips[:3]
