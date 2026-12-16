"""AI review of one campaign: what worked, what to improve, and one-click next steps."""
import json
import re
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from .models import Campaign, EmailLog, EmailTemplate

FREE_MAIL = r'@(gmail|yahoo|hotmail|outlook|rediffmail|live|icloud|ymail)\.'


def _rate(a, b):
    return round(100 * a / b, 1) if b else 0.0


def ab_verdict(a_sent, a_open, b_sent, b_open):
    """Is one subject really better, or is it too close to say? Returns 'A', 'B' or ''."""
    if min(a_sent, b_sent) < 10 or a_open + b_open < 4:
        return ''
    ra, rb = a_open / a_sent, b_open / b_sent
    if abs(ra - rb) < 0.05 or abs(a_open - b_open) < 3:
        return ''
    return 'A' if ra > rb else 'B'


def facts(c):
    """Numbers the review is based on (also what the AI sees)."""
    from .campaign_views import _stats
    from .marketer_views import _best_send_time
    _stats([c])
    logs = EmailLog.objects.filter(campaign=c, is_test=False)
    sent = logs.filter(status='sent')
    others = _stats(list(Campaign.objects.exclude(id=c.id).filter(status='sent')))
    others = [o for o in others if o.sent >= 10]
    avg_open = round(sum(o.open_rate for o in others) / len(others), 1) if others else None

    cities = []
    for r in (sent.exclude(place__city__isnull=True).exclude(place__city='').values('place__city')
              .annotate(n=Count('id'), o=Count('id', filter=Q(opened_count__gt=0)),
                        r=Count('id', filter=Q(replied_at__isnull=False))).order_by('-n')[:8]):
        if r['n'] >= 5:
            cities.append({'name': r['place__city'], 'sent': r['n'], 'opened': r['o'], 'open': _rate(r['o'], r['n'])})
    free = sent.filter(to_email__iregex=FREE_MAIL)
    mail_types = {'free_mail': {'sent': free.count(), 'opened': free.filter(opened_count__gt=0).count()},
                  'company_domain': {'sent': sent.exclude(to_email__iregex=FREE_MAIL).count(),
                                     'opened': sent.exclude(to_email__iregex=FREE_MAIL).filter(opened_count__gt=0).count()}}
    ab = None
    if c.subject_b:
        rows = {r['variant']: r for r in sent.filter(variant__in=('A', 'B')).values('variant')
                .annotate(n=Count('id'), o=Count('id', filter=Q(opened_count__gt=0)))}
        g = lambda v, k: rows.get(v, {}).get(k, 0)
        ab = {'A': {'subject': c.subject_a, 'sent': g('A', 'n'), 'opened': g('A', 'o')},
              'B': {'subject': c.subject_b, 'sent': g('B', 'n'), 'opened': g('B', 'o')},
              'clear_winner': ab_verdict(g('A', 'n'), g('A', 'o'), g('B', 'n'), g('B', 'o'))}
    started = timezone.localtime(c.started_at) if c.started_at else None
    first_sent = sent.order_by('sent_at').values_list('sent_at', flat=True).first()
    hours_since = round((timezone.now() - first_sent).total_seconds() / 3600) if first_sent else 0
    reasons = list(logs.filter(status='failed').values_list('error_message', flat=True)[:50])
    tpl = c.template
    subject = c.subject_a or (tpl.subject if tpl else '')
    from .ai_service import SPAM_WORDS
    spam = [w for w in SPAM_WORDS if w in f'{subject} {tpl.body_html if tpl else ""}'.lower()]
    best = _best_send_time()
    return {
        'name': c.name, 'audience': c.audience, 'template': tpl.name if tpl else '', 'subject': subject,
        'sent': c.sent, 'failed': c.failed, 'opened': c.opened, 'clicked': c.clicked, 'replied': c.replied,
        'open_rate': c.open_rate, 'click_rate': c.click_rate, 'reply_rate': c.reply_rate, 'fail_rate': c.fail_rate,
        'your_average_open_rate': avg_open, 'cities': cities, 'mail_types': mail_types, 'ab_test': ab,
        'personal_first_line': c.personalize, 'is_followup': bool(c.parent_id),
        'sent_at': started.strftime('%a %d %b, %I:%M %p IST') if started else '',
        'sent_hour': started.hour if started else None, 'sent_weekday': started.weekday() if started else None,
        'hours_since_sending': hours_since, 'spam_words': spam,
        'bounce_reasons': sorted({(r or '').replace('Bounced: ', '')[:50] for r in reasons})[:3],
        'best_time': best['label'], 'best_time_from_data': best['from_data'], 'best_hour': best['hour'],
    }


def _rules(f):
    """Plain, checkable observations — used as the fallback and to keep the AI honest."""
    good, improve = [], []
    if f['sent'] == 0:
        return good, ['Nothing has been delivered yet — the review will be ready once emails go out.']
    avg = f['your_average_open_rate']
    if avg is not None and f['open_rate'] >= avg + 2:
        good.append(f'Open rate {f["open_rate"]}% is above your average of {avg}%.')
    elif f['open_rate'] >= 20:
        good.append(f'Open rate {f["open_rate"]}% is healthy for cold email.')
    if f['fail_rate'] < 3 and f['sent'] >= 10:
        good.append(f'Clean list: only {f["failed"]} of {f["sent"] + f["failed"]} emails bounced.')
    hot = [x for x in f['cities'] if x['sent'] >= 5 and x['opened']]
    if hot:
        top = max(hot, key=lambda x: x['open'])
        good.append(f'{top["name"]} responded best ({top["open"]}% opened, {top["sent"]} sent).')
    if f['replied']:
        good.append(f'{f["replied"]} {"person" if f["replied"] == 1 else "people"} replied — answer them first.')
    ab = f['ab_test']
    if ab and ab['clear_winner']:
        w = ab[ab['clear_winner']]
        good.append(f'Subject “{w["subject"]}” clearly won the subject test.')

    if f['hours_since_sending'] < 48:
        improve.append('Results are still coming in — most opens arrive within 2–3 days, so check again later.')
    if f['fail_rate'] >= 5:
        improve.append(f'{f["fail_rate"]}% bounced — verify emails before the next send to protect your sender.')
    if f['sent'] >= 20 and f['open_rate'] < 15 and f['hours_since_sending'] >= 24:
        improve.append('Few people opened — the subject line is the main lever; test a new one.')
    if ab and not ab['clear_winner']:
        improve.append('The subject test is too close to call — run it again on a bigger list before trusting it.')
    if f['opened'] and not f['clicked'] and not f['replied']:
        improve.append('People opened but nobody clicked or replied — make the ask simpler (one short question).')
    if not f['personal_first_line']:
        improve.append('Turn on the AI personal first line so each email opens with something about the lead.')
    if f['sent_weekday'] is not None and (f['sent_weekday'] >= 5 or not 9 <= f['sent_hour'] <= 17):
        improve.append(f'It went out at {f["sent_at"]} — business inboxes respond better {f["best_time"]}.')
    if f['spam_words']:
        improve.append(f'Avoid spam-trigger words: {", ".join(f["spam_words"][:4])}.')
    mt = f['mail_types']
    if mt['free_mail']['sent'] >= 5 and mt['company_domain']['sent'] >= 5:
        fr, co = _rate(mt['free_mail']['opened'], mt['free_mail']['sent']), _rate(mt['company_domain']['opened'], mt['company_domain']['sent'])
        if abs(fr - co) >= 8:
            better = 'Gmail/Yahoo addresses' if fr > co else 'company-domain addresses'
            good.append(f'{better} opened more ({max(fr, co)}% vs {min(fr, co)}%).')
    return good[:4], improve[:4]


def _actions(c, f):
    """One-click next steps, most useful first."""
    from .campaign_views import _followup_logs
    acts = []
    opened = _followup_logs(c, 'opened').count()
    unopened = _followup_logs(c, 'unopened').count()
    if f['replied']:
        acts.append({'key': 'replies', 'icon': '💬', 'title': f'Answer {f["replied"]} repl{"y" if f["replied"] == 1 else "ies"}',
                     'detail': 'Each reply already has an AI-drafted answer.', 'button': 'Open replies'})
    if opened:
        acts.append({'key': 'followup_opened', 'icon': '🎯', 'title': f'Follow up with {opened} who opened',
                     'detail': 'They read it — a short, threaded nudge 2–3 days later gets most replies.',
                     'button': 'Plan follow-up', 'segment': 'opened'})
    if unopened >= 5:
        acts.append({'key': 'followup_unopened', 'icon': '🔁', 'title': f'Resend to {unopened} who didn’t open',
                     'detail': 'Same offer, new subject line, 3 days later.', 'button': 'Plan resend',
                     'segment': 'unopened'})
    if c.template_id:
        acts.append({'key': 'new_template', 'icon': '✨', 'title': 'Write an improved template',
                     'detail': 'AI rewrites the email using what worked here. You review it before it is used.',
                     'button': 'Write it'})
    if f['fail_rate'] >= 5:
        acts.append({'key': 'verify', 'icon': '🛡️', 'title': 'Verify emails before the next send',
                     'detail': f'{f["fail_rate"]}% bounced here. Verifying removes dead addresses.', 'button': 'Verify'})
    from .autopilot import best_segments
    seg = (best_segments() or [None])[0]
    if seg:
        acts.append({'key': 'next_target', 'icon': '📍', 'title': f'Next: {seg["label"]}',
                     'detail': seg['why'], 'button': 'Open leads', 'filters': seg['filters']})
    acts.append({'key': 'autopilot', 'icon': '🤖', 'title': 'Let AI plan the next campaigns',
                 'detail': 'Picks leads, template, subject test and time every weekday — you approve.',
                 'button': 'Campaign with AI'})
    return acts[:6]


def analyze(c, refresh=False):
    """Cached review: {'summary', 'good', 'improve', 'actions', 'facts', 'at', 'ai'}."""
    cached = c.ai_analysis or {}
    fresh_enough = cached.get('at') and (timezone.now() - timezone.datetime.fromisoformat(cached['at'])) < timedelta(hours=6)
    if cached and not refresh and (fresh_enough or c.status in ('sent', 'cancelled') and cached.get('final')):
        cached['actions'] = _actions(c, cached['facts'])        # counts change as people reply
        return cached
    f = facts(c)
    good, improve = _rules(f)
    summary, used_ai = '', False
    if f['sent'] >= 5:
        from .ai_service import _generate
        prompt = f"""You are a senior B2B email marketer reviewing one cold email campaign for TheChatNest
(a self-hosted team chat app sold to Indian businesses). Data (JSON): {json.dumps(f)[:5000]}

Notes: opens/clicks already exclude mail scanners. Under ~10 opens, differences are not reliable — say so instead
of over-reading them. "hours_since_sending" under 48 means results are still coming in.
If ab_test.clear_winner is empty, the subject test is too close to call: say that, never name a better subject.
Only describe what the numbers show; do not claim that a feature (personal first line, subject, time) caused a result.
Ignore groups with fewer than 5 emails sent.

Reply with ONLY JSON:
{{"summary": "<2 short sentences: how it went and the single most important next step>",
  "good": ["<up to 3 specific things that worked, with numbers>"],
  "improve": ["<up to 4 specific, practical improvements, with numbers where useful>"]}}
Professional English. No hype. Do not invent numbers that are not in the data."""
        text, err, _ = _generate(prompt, kind='campaign_review')
        m = re.search(r'\{.*\}', text or '', re.S) if not err else None
        try:
            data = json.loads(m.group(0)) if m else {}
        except ValueError:
            data = {}
        if data.get('summary'):
            summary = str(data['summary'])[:400]
            good = [str(x)[:220] for x in data.get('good') or []][:3] or good
            improve = [str(x)[:220] for x in data.get('improve') or []][:4] or improve
            used_ai = True
            ab = f['ab_test']
            if ab and not ab['clear_winner']:
                # Keep the AI honest: no subject "won" a test this small.
                names_subject = re.compile(r'\b(subject|line|variant)\s*[AB]\b|\b[AB]\s*\(\d|outperform|twice as', re.I)
                good = [g for g in good if not names_subject.search(g)]
                if not any('too close' in x.lower() for x in improve):
                    improve = ['The subject test is too close to call — run it again on a bigger list before trusting it.'] + improve[:3]
    if not summary:
        summary = (f'{f["opened"]} of {f["sent"]} delivered emails were opened ({f["open_rate"]}%)'
                   + (f' and {f["replied"]} replied.' if f['replied'] else '.')) if f['sent'] else \
            'No emails delivered yet.'
    out = {'summary': summary, 'good': good, 'improve': improve, 'facts': f, 'ai': used_ai,
           'at': timezone.now().isoformat(), 'final': f['hours_since_sending'] >= 72}
    Campaign.objects.filter(id=c.id).update(ai_analysis=out)
    out['actions'] = _actions(c, f)
    return out


def improved_template(c):
    """AI writes a better version of this campaign's template. Returns (EmailTemplate, error)."""
    from .ai_service import _clean_html, _generate
    tpl = c.template
    if not tpl:
        return None, 'This campaign has no template.'
    review = analyze(c)
    f = review['facts']
    ab = f.get('ab_test') or {}
    winner = ab.get(ab.get('clear_winner') or '', {}).get('subject', '')
    prompt = f"""Rewrite this B2B cold email for TheChatNest so it gets more opens and replies next time.

Current subject: {tpl.subject}
{f'Winning subject from an A/B test: {winner}' if winner else ''}
Results: {f['sent']} delivered, {f['open_rate']}% opened, {f['click_rate']}% clicked, {f['replied']} replies.
What to improve: {'; '.join(review['improve'])}

Current HTML body:
{tpl.body_html[:6000]}

Rules:
- Professional English, under 120 words, one simple call to action (a short question is best).
- Keep every merge field exactly as written (like {{{{short_name}}}}, {{{{city}}}}, {{{{category}}}}) and every link.
- Simple HTML only (<p>, <ul>/<li>, <strong>, <a>). No spam words.
Reply in exactly this format:
SUBJECT: <under 55 characters>
BODY:
<the HTML>"""
    text, err, _ = _generate(prompt, kind='email_write')
    if err or 'BODY:' not in (text or ''):
        return None, err or 'The AI reply could not be read. Try again.'
    subject = text.split('SUBJECT:', 1)[-1].split('BODY:', 1)[0].strip()[:200] or tpl.subject
    body = _clean_html(text.split('BODY:', 1)[1])
    base = re.sub(r'\s*·\s*AI v\d+$', '', tpl.name)
    n = EmailTemplate.objects.filter(name__startswith=f'{base} · AI v').count() + 2
    new = EmailTemplate.objects.create(name=f'{base} · AI v{n}'[:100], subject=subject, body_html=body,
                                       description=f'AI rewrite based on “{c.name}” results'[:255])
    return new, None
