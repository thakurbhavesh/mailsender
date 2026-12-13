"""Google Gemini AI service — email writer, reply assist, subject suggest, text improve."""
from .models import GeminiSetting, AIGenerationLog


# Models offered in AI Settings. Google retires model versions for new keys
# (gemini-2.5-flash started returning 404 in Dec 2026), so the "-latest"
# aliases are the default: they move to the newest version on their own.
# Free-tier limits change per account and model; see aistudio.google.com.
DEFAULT_MODEL = 'gemini-flash-lite-latest'
GEMINI_MODELS = [
    {'id': 'gemini-flash-lite-latest', 'name': 'Gemini Flash-Lite (latest)',
     'desc': 'Always the newest Flash-Lite. Fast and cheap, and never retired. Recommended.',
     'free_rpm': None, 'free_tpm': None, 'free_rpd': None, 'context': '1M tokens', 'badge': 'Recommended'},
    {'id': 'gemini-flash-latest', 'name': 'Gemini Flash (latest)',
     'desc': 'Always the newest Flash. Better writing than Flash-Lite, a little slower.',
     'free_rpm': None, 'free_tpm': None, 'free_rpd': None, 'context': '1M tokens', 'badge': 'Auto-updating'},
    {'id': 'gemini-3.5-flash-lite', 'name': 'Gemini 3.5 Flash-Lite',
     'desc': 'Pinned version — same answers until Google retires it.',
     'free_rpm': None, 'free_tpm': None, 'free_rpd': None, 'context': '1M tokens', 'badge': 'Pinned'},
    {'id': 'gemini-3.5-flash', 'name': 'Gemini 3.5 Flash',
     'desc': 'Pinned version with stronger reasoning, for longer emails.',
     'free_rpm': None, 'free_tpm': None, 'free_rpd': None, 'context': '1M tokens', 'badge': 'Pinned'},
]


def _client():
    s = GeminiSetting.get()
    try:
        from google import genai
    except ImportError:
        return None, s, ("Gemini library missing on the server. Run: pip install -r requirements-prod.txt "
                         "(needs the google-genai package), then restart.")
    if not s.api_key or not s.is_active:
        return None, s, "Gemini not configured. Add API key in AI Settings."
    try:
        client = genai.Client(api_key=s.api_key)
        return client, s, None
    except Exception as e:
        return None, s, f"Gemini init failed: {e}"


GROQ_URL = 'https://api.groq.com/openai/v1'
GROQ_DEFAULT_MODEL = 'llama-3.3-70b-versatile'


def _call_gemini(s, prompt):
    """Returns (text, prompt_tokens, output_tokens, total_tokens). Raises on any failure."""
    if not s.api_key:
        raise RuntimeError('No Gemini key')
    from google import genai
    client = genai.Client(api_key=s.api_key)   # keep a reference: the client closes itself when collected
    resp = client.models.generate_content(model=s.model or DEFAULT_MODEL, contents=prompt)
    usage = getattr(resp, 'usage_metadata', None)
    pt = getattr(usage, 'prompt_token_count', 0) or 0
    ot = getattr(usage, 'candidates_token_count', 0) or 0
    return (resp.text or '').strip(), pt, ot, getattr(usage, 'total_token_count', pt + ot) or 0


def _call_groq(s, prompt):
    if not s.groq_api_key:
        raise RuntimeError('No Groq key')
    import requests
    r = requests.post(f'{GROQ_URL}/chat/completions', timeout=60,
                      headers={'Authorization': f'Bearer {s.groq_api_key}'},
                      json={'model': s.groq_model or GROQ_DEFAULT_MODEL,
                            'messages': [{'role': 'user', 'content': prompt}]})
    if r.status_code != 200:
        try:
            msg = r.json().get('error', {}).get('message', r.text)
        except ValueError:
            msg = r.text
        raise RuntimeError(f'Groq {r.status_code}: {msg[:300]}')
    d = r.json()
    u = d.get('usage') or {}
    return ((d['choices'][0]['message']['content'] or '').strip(),
            u.get('prompt_tokens', 0), u.get('completion_tokens', 0), u.get('total_tokens', 0))


def _providers(s, only=None):
    """[(name, model, caller)] in the order to try: the chosen provider, then the other as backup."""
    table = {'gemini': (s.model or DEFAULT_MODEL, _call_gemini, s.api_key),
             'groq': (s.groq_model or GROQ_DEFAULT_MODEL, _call_groq, s.groq_api_key)}
    order = [only] if only else [s.provider or 'gemini'] + [p for p in table if p != (s.provider or 'gemini')]
    return [(p, table[p][0], table[p][1]) for p in order if table[p][2]]


def _generate(prompt, kind='email_write', place=None, only=None):
    """Run a prompt on the configured AI. Returns (text, error, usage)."""
    s = GeminiSetting.get()
    if not s.is_active and not only:
        err = 'AI is switched off. Turn it on in Integrations.'
        AIGenerationLog.objects.create(kind=kind, place=place, prompt=prompt[:2000], error=err)
        return None, err, None
    providers = _providers(s, only)
    if not providers:
        err = 'No AI key added yet. Add a Gemini or Groq key in Integrations.'
        AIGenerationLog.objects.create(kind=kind, place=place, prompt=prompt[:2000], error=err)
        return None, err, None
    errors = []
    for name, model, call in providers:
        try:
            text, pt, ot, tt = call(s, prompt)
        except Exception as e:
            errors.append(f'{name}: {str(e)[:300]}')
            AIGenerationLog.objects.create(kind=kind, model=model, place=place, prompt=prompt[:2000], error=str(e)[:1000])
            continue
        AIGenerationLog.objects.create(kind=kind, model=model, place=place, prompt=prompt[:2000], output=text[:5000],
                                       prompt_tokens=pt, output_tokens=ot, total_tokens=tt)
        return text, None, {'prompt_tokens': pt, 'output_tokens': ot, 'total_tokens': tt,
                            'model': model, 'provider': name, 'fallback': bool(errors)}
    return None, ' | '.join(errors), None


def groq_models(api_key):
    """Live list of chat models for a Groq key. Returns (ids, error)."""
    import requests
    try:
        r = requests.get(f'{GROQ_URL}/models', headers={'Authorization': f'Bearer {api_key}'}, timeout=20)
        if r.status_code != 200:
            return [], f'Groq {r.status_code}: {r.text[:200]}'
        ids = sorted(m['id'] for m in r.json().get('data', [])
                     if not any(w in m['id'] for w in ('whisper', 'tts', 'guard', 'playai')))
        return ids, None
    except Exception as e:
        return [], str(e)[:200]


def _place_context(place):
    if not place:
        return "Generic business"
    parts = []
    if place.name: parts.append(f"Name: {place.name}")
    if place.category: parts.append(f"Category: {place.category}")
    if place.address: parts.append(f"Address: {place.address}")
    if place.rating: parts.append(f"Rating: {place.rating} ({place.reviews_count} reviews)")
    if place.website: parts.append(f"Website: {place.website}")
    return "\n".join(parts)


def write_email(place, goal='cold outreach', tone='professional and warm', extra=''):
    ctx = _place_context(place)
    extra_block = f"\nExtra instructions: {extra}" if extra else ""
    prompt = f"""You write personalized cold outreach emails for B2B sales.

LEAD CONTEXT:
{ctx}

GOAL: {goal}
TONE: {tone}{extra_block}

Write ONE short email (max 120 words) that:
1. Opens with a specific, personalized line referencing their business
2. States the value proposition in 1 sentence
3. Asks for a 10-minute call as the CTA
4. Avoids spam words (free, urgent, click here)
5. Sounds human, not generic AI

OUTPUT FORMAT (strict):
SUBJECT: <one short subject under 60 chars>
BODY:
<HTML body, use <p> tags, no greetings like "Dear Sir/Madam">

Do not include any markdown, explanations, or text outside SUBJECT/BODY."""
    text, err, usage = _generate(prompt, kind='email_write', place=place)
    if err:
        return None, None, err, usage
    subject, body = '', ''
    if 'SUBJECT:' in text and 'BODY:' in text:
        try:
            subject = text.split('SUBJECT:')[1].split('BODY:')[0].strip()
            body = text.split('BODY:')[1].strip()
        except Exception:
            body = text
    else:
        body = text
    return subject[:200], body, None, usage


def suggest_subject(name, category, current_subject=''):
    prompt = f"""Suggest 5 short, high-open-rate email subject lines (each under 50 chars) for outreach to:
Name: {name}
Category: {category}
Current draft: {current_subject or '(none)'}

Output ONE subject per line, numbered 1-5. No explanations."""
    text, err, usage = _generate(prompt, kind='subject')
    if err:
        return None, err
    return text, None


def suggest_reply(incoming, place=None, my_intent='warm response leading to a call'):
    ctx = _place_context(place) if place else ''
    prompt = f"""A prospect replied to my outreach email. Draft a brief reply.

LEAD:
{ctx}

THEIR REPLY:
\"\"\"{incoming}\"\"\"

MY INTENT: {my_intent}

Write a 60-100 word reply that:
- Acknowledges their message
- Moves toward a call or next step
- Sounds human and friendly

Output the reply text only — no subject line, no explanations."""
    text, err, usage = _generate(prompt, kind='reply', place=place)
    return text, err


def improve_text(text, instruction='make it sound more natural and concise'):
    prompt = f"""Improve the following email text. Instruction: {instruction}

ORIGINAL:
\"\"\"{text}\"\"\"

Output the improved version only. Keep HTML tags if present."""
    out, err, usage = _generate(prompt, kind='improve')
    return out, err


def enhance_search_query(query, source='google_maps'):
    """Suggest 6 better, more specific search query variations for the chosen source.
    Returns (list_of_suggestions, error)."""
    src_label = {
        'google_maps': 'Google Maps',
        'justdial': 'JustDial India (B2B local)',
        'indiamart': 'IndiaMART (B2B suppliers/manufacturers)',
    }.get(source, 'business directory')
    prompt = f"""You are an expert at writing high-yield search queries for {src_label}.

USER ENTERED: "{query}"

Generate 6 better, more specific search variations that will return more relevant business results.
Mix in: location specifics, niche modifiers, intent qualifiers, alternative names, and target sub-types.

Output exactly 6 lines, each one a complete search query (no numbering, no bullets, no quotes, no explanation).
Each line should be on its own line."""
    text, err, _ = _generate(prompt, kind='subject')
    if err:
        return [], err
    suggestions = [line.strip() for line in text.split('\n') if line.strip()]
    # Clean numbering/bullets
    cleaned = []
    for s in suggestions:
        s = s.lstrip('0123456789.-) "\'').strip().rstrip('"\'').strip()
        if s and len(s) < 200:
            cleaned.append(s)
    return cleaned[:6], None


def extract_emails_with_ai(html, max_chars=15000):
    """Send contact-page HTML to Gemini and extract emails + contact info as JSON.
    Returns (dict|None, error). dict shape: {emails: [...], phones: [...], socials: {fb, ig, li}}"""
    if not html:
        return None, "Empty HTML"
    # Trim HTML to focus on body (Gemini has 1M context but cheaper to be brief)
    snippet = html[:max_chars]
    prompt = f"""Extract real contact information from this contact-page HTML.

HTML:
\"\"\"
{snippet}
\"\"\"

Return ONLY valid JSON (no markdown, no commentary) with this exact shape:
{{"emails": ["..."], "phones": ["..."], "socials": {{"facebook": "", "instagram": "", "linkedin": ""}}}}

Rules:
- emails: deduped, real business emails only (skip noreply@, sentry@, .png@ junk, image filenames)
- phones: deduped, formatted with country code if visible
- socials: only profile URLs, not share links
- If a field has no data, use empty list/empty string. Never invent data."""
    text, err, _ = _generate(prompt, kind='improve')
    if err:
        return None, err
    # Parse JSON (strip markdown fences if present)
    import json, re as _re
    cleaned = text.strip()
    cleaned = _re.sub(r'^```(?:json)?\s*', '', cleaned)
    cleaned = _re.sub(r'\s*```$', '', cleaned)
    try:
        data = json.loads(cleaned)
        if not isinstance(data, dict):
            return None, "Bad shape"
        return data, None
    except json.JSONDecodeError as e:
        return None, f"JSON parse: {e}"


def test_prompt(custom_prompt):
    """Send a custom prompt to the configured model. Returns (output, error, usage)."""
    if not custom_prompt or not custom_prompt.strip():
        custom_prompt = "In one sentence, suggest a creative business name for an AI lead-generation SaaS targeting Indian SMBs."
    return _generate(custom_prompt, kind='test')


def fetch_available_models():
    """Live-list models from Gemini API. Returns ([model_ids], error)."""
    client, s, err = _client()
    if err:
        return [], err
    try:
        models = client.models.list()
        ids = []
        for m in models:
            name = getattr(m, 'name', '') or ''
            short = name.replace('models/', '')
            if 'gemini' in short.lower():
                ids.append(short)
        return sorted(set(ids)), None
    except Exception as e:
        return [], str(e)


def usage_stats(model_id=None, days=1):
    """Aggregated token usage from local logs."""
    from django.db.models import Sum, Count
    from datetime import timedelta
    from django.utils import timezone
    qs = AIGenerationLog.objects.all()
    if model_id:
        qs = qs.filter(model=model_id)
    since = timezone.now() - timedelta(days=days)
    qs = qs.filter(created_at__gte=since)
    agg = qs.aggregate(
        n=Count('id'),
        prompt=Sum('prompt_tokens'),
        out=Sum('output_tokens'),
        total=Sum('total_tokens'),
    )
    return {
        'requests': agg['n'] or 0,
        'prompt_tokens': agg['prompt'] or 0,
        'output_tokens': agg['out'] or 0,
        'total_tokens': agg['total'] or 0,
    }


def group_categories(raw_categories, existing_groups=()):
    """Ask Gemini to sort raw business categories into a few broad groups.

    Returns ({raw: group}, error). Only keys from raw_categories come back, so a
    hallucinated category can never be written.
    """
    import json, re
    raw_categories = [c for c in raw_categories if c]
    if not raw_categories:
        return {}, None
    existing = ', '.join(sorted(set(existing_groups))) or '(none yet)'
    prompt = f"""You organise business categories for a B2B email outreach tool.
Put each raw category below into ONE broad group.

Rules:
- Use at most 12 groups in total, including the existing ones. Reuse an existing group whenever it fits.
- Group names: 1-3 words, Title Case, plain English, e.g. "Software & IT", "Education", "Marketing & Design",
  "Finance & Legal", "Food & Hospitality", "Healthcare", "Retail", "Manufacturing", "Real Estate", "Events".
- Anything meaningless, numeric or garbled goes to "Other".
- Reply with ONLY a JSON object mapping each raw category, spelled exactly as given, to its group. No commentary.

Existing groups: {existing}

Raw categories:
{json.dumps(raw_categories, ensure_ascii=False)}"""
    text, err, _ = _generate(prompt, kind='category_group')
    if err:
        return {}, err
    m = re.search(r'\{.*\}', text or '', re.S)
    if not m:
        return {}, 'AI reply was not JSON.'
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return {}, 'AI reply was not valid JSON.'
    wanted = set(raw_categories)
    out = {}
    for raw, group in data.items():
        if raw in wanted and isinstance(group, str) and group.strip():
            out[raw] = group.strip()[:60]
    return out, None


# Fallback when Gemini is unavailable: first matching rule wins, so order matters
# (a "Computer training school" is Education, a "Computer store" is Retail).
_CATEGORY_RULES = [
    ('Education', ('college', 'university', 'school', 'institute', 'coaching', 'training', 'education',
                   'library', 'tuition', 'academy')),
    ('Events & Weddings', ('wedding', 'banquet', 'event', 'marriage')),
    ('Food & Hospitality', ('restaurant', 'cafe', 'bakery', 'cake', 'pub', 'hotel', 'motel', 'guest house',
                            'food', 'catering', 'dhaba', 'sweet')),
    ('Retail', ('store', 'shop', 'mart', 'retail', 'boutique', 'showroom')),
    ('Marketing & Design', ('marketing', 'advertis', 'branding', 'design', 'graphic', 'video', 'animation',
                            'media', 'seo', 'printing')),
    ('Software & IT', ('software', 'computer', 'web', 'hosting', 'network', 'security', 'technology',
                       'automation', 'electronic', 'it ', 'digital', 'app ', 'research', 'tech')),
    ('Finance & Legal', ('account', 'bookkeep', 'payroll', 'invest', 'legal', 'lawyer', 'advocate', 'tax',
                         'finance', 'insurance', 'bank', 'chartered')),
    ('Real Estate', ('real estate', 'property', 'builder', 'construction', 'architect')),
    ('Manufacturing & Industry', ('manufactur', 'industrial', 'fmcg', 'equipment', 'factory', 'engineering',
                                  'supplier', 'export')),
    ('Healthcare', ('hospital', 'clinic', 'doctor', 'dental', 'pharma', 'medical', 'health', 'diagnostic')),
    ('Business Services', ('consult', 'bpo', 'business', 'corporate', 'office', 'human resource', 'typist',
                           'staffing', 'recruit', 'agency', 'service')),
]


def rule_group(raw):
    text = ' ' + (raw or '').lower() + ' '
    if not any(ch.isalpha() for ch in text):
        return 'Other'
    for group, words in _CATEGORY_RULES:
        if any(w in text for w in words):
            return group
    return 'Other'


PRODUCT_BRIEF = ('TheChatNest — a private, self-hostable team chat for Indian businesses: messaging, video meetings with '
                 'AI-written notes, encrypted file sharing, 26 built-in AI tools (Catch-Me-Up, Smart Reply, Tone Adjuster), '
                 'Hindi/English/Hinglish support, AES-256-GCM encryption at rest (not end-to-end), runs on our cloud, '
                 'on-premise or air-gapped. Plans from ₹149 per user per month; 14-day trial with no card.')


def draft_template(goal='', tone='friendly and professional', product='', audience='', length='short', language='English'):
    """Write an email template with merge fields. Returns (subject, body_html, error, usage)."""
    prompt = f"""You write B2B cold emails for Indian small and mid-sized businesses.

What we sell: {product or PRODUCT_BRIEF}
Who receives it: {audience or 'business owners and team leads'}
Goal of this email: {goal or 'first email introducing the product and asking for a short call'}
Tone: {tone}
Language: {language}

Rules:
- {'Under 90 words' if length == 'short' else 'Under 160 words' if length == 'medium' else 'Under 130 words'}. One clear call to action. No hype, no "Dear Sir/Madam", no spam words (free!!!, urgent, guaranteed).
- Personalise with these merge fields exactly as written: {{{{short_name}}}} (the company), {{{{category}}}}, {{{{city}}}}.
- Do not invent statistics, prices or customer names beyond what is given above.
- Body is simple HTML: <p> paragraphs, optional <ul><li>, <strong> for 1-2 key phrases. No <html>, <head> or <style>.
- Include one link to https://thechatnest.com as the call to action.

Reply in exactly this format:
SUBJECT: <under 55 characters>
BODY:
<the HTML>"""
    text, err, usage = _generate(prompt, kind='email_write')
    if err:
        return '', '', err, None
    subject, body = '', text
    if 'SUBJECT:' in text and 'BODY:' in text:
        subject = text.split('SUBJECT:', 1)[1].split('BODY:', 1)[0].strip()
        body = text.split('BODY:', 1)[1].strip()
    body = body.strip().removeprefix('```html').removeprefix('```').removesuffix('```').strip()
    return subject[:200], body, None, usage



def _clean_html(text):
    return (text or '').strip().removeprefix('```html').removeprefix('```').removesuffix('```').strip()


def subject_ideas(subject='', body='', audience=''):
    """Five subject lines for this email. Returns (list, error)."""
    import json as _json, re as _re
    plain = _re.sub(r'<[^>]+>', ' ', body or '')[:1500]
    prompt = f"""Suggest 5 subject lines for this B2B cold email. Audience: {audience or 'Indian business owners'}.
Current subject: {subject or '(none)'}
Email text: {plain}

Rules: professional English; 30-55 characters; no clickbait, no ALL CAPS, no emojis, no "free" or "urgent";
you may use the merge field {{{{short_name}}}} for the company name in at most two of them.
Reply with ONLY a JSON array of 5 strings."""
    text, err, _ = _generate(prompt, kind='subject')
    if err:
        return [], err
    m = _re.search(r'\[.*\]', text or '', _re.S)
    try:
        ideas = [str(x).strip()[:120] for x in _json.loads(m.group(0))] if m else []
    except ValueError:
        ideas = []
    return [i for i in ideas if i][:5], (None if ideas else 'The AI reply could not be read. Try again.')


REWRITES = {
    'shorter': 'Make it about 40% shorter. Keep the call to action.',
    'persuasive': 'Make it more persuasive: lead with the reader’s problem, make the benefit concrete, keep it honest.',
    'formal': 'Make the tone more formal and polished, suitable for a senior decision-maker.',
    'friendly': 'Make the tone warmer and more conversational, like a helpful person, not a company.',
    'grammar': 'Fix grammar, spelling and awkward phrasing only. Do not change the meaning or length.',
    'clearer_cta': 'Make the call to action clearer and easier to say yes to (one simple next step).',
}


def rewrite_body(body, mode):
    """Rewrite an email body. Returns (html, error)."""
    instruction = REWRITES.get(mode)
    if not instruction or not (body or '').strip():
        return '', 'Nothing to rewrite.'
    prompt = f"""Rewrite this HTML email body. {instruction}

Rules:
- Professional English.
- Keep every merge field exactly as written (anything like {{{{short_name}}}}, {{{{city}}}}, {{{{category}}}}).
- Keep every link (href) exactly as it is.
- Keep simple HTML: <p>, <ul>/<li>, <strong>, <a>, and any table layout already present.
- Reply with ONLY the new HTML, nothing else.

HTML:
{body[:8000]}"""
    text, err, _ = _generate(prompt, kind='improve')
    if err:
        return '', err
    return _clean_html(text), None


SPAM_WORDS = ['free', 'guarantee', 'guaranteed', 'urgent', 'act now', 'limited time', 'winner', 'cash', 'risk-free',
              'click here', 'buy now', '100%', 'cheap', 'offer expires', 'no obligation', 'earn money', '!!!']


def review_email(subject, body):
    """Spam and quality check. Deterministic checks always run; AI adds advice when available.
    Returns {'score': 0-100, 'checks': [(ok, text)], 'tips': [str]}."""
    import re as _re
    plain = _re.sub(r'\s+', ' ', _re.sub(r'<[^>]+>', ' ', body or '')).strip()
    words = len(plain.split())
    low = (subject + ' ' + plain).lower()
    found = [w for w in SPAM_WORDS if w in low]
    links = len(_re.findall(r'href=["\']https?://', body or '', _re.I))
    checks = [
        (8 <= len(subject) <= 60, f'Subject length {len(subject)} characters' + ('' if 8 <= len(subject) <= 60 else ' — aim for 30–55')),
        (not subject.isupper() and '!!' not in subject, 'No shouting in the subject'),
        (40 <= words <= 200, f'{words} words in the body' + ('' if 40 <= words <= 200 else ' — 60–150 reads best')),
        (not found, 'No spam trigger words' if not found else f'Spam trigger words: {", ".join(found)}'),
        (1 <= links <= 3, f'{links} link(s)' + ('' if 1 <= links <= 3 else ' — use 1 to 3')),
        ('{{short_name}}' in body + subject or '{{name}}' in body + subject, 'Personalised with the company name'),
        (bool(_re.search(r'\?|reply|book|call|demo|trial|look', plain, _re.I)), 'Has a clear next step'),
    ]
    score = round(100 * sum(1 for ok, _ in checks if ok) / len(checks))
    tips = []
    prompt = f"""You are an email deliverability and copywriting reviewer. In professional English, give the 3 most
useful, specific improvements for this B2B cold email (one short sentence each). Reply as plain lines starting with "- ".
Subject: {subject}
Body: {plain[:2500]}"""
    text, err, _ = _generate(prompt, kind='review')
    if not err and text:
        tips = [l.strip('-• ').strip() for l in text.splitlines() if l.strip().startswith(('-', '•'))][:3]
    return {'score': score, 'checks': checks, 'tips': tips}
