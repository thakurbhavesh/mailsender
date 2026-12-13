"""Outreach templates for TheChatNest (VVM Technologies).

Every claim here comes from thechatnest.com: plan prices, the 14-day trial,
AES-256-GCM at rest (explicitly *not* end-to-end), SaaS / on-premise /
air-gapped deployment, and the published 25-seat comparison with list prices
as of March 2026. Keep it that way: if the site changes, change these.

Load or refresh them with:  python manage.py seed_chatnest_templates
"""

SITE = 'https://thechatnest.com'
SALES = 'sales@thechatnest.com'
ACCENT = '#5b3df5'


def _shell(body, preheader=''):
    """Light, mostly-text layout. Cold email lands better looking like a person wrote it."""
    pre = (f'<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:#fff;font-size:1px;">{preheader}</div>'
           if preheader else '')
    return f'''<div style="background:#f5f5fb;padding:28px 14px;font-family:'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#1f2937;">
{pre}<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;max-width:580px;margin:0 auto;background:#ffffff;border-radius:14px;border:1px solid #ececf6;">
<tr><td style="padding:22px 30px 0;">
  <span style="display:inline-block;font-size:13px;font-weight:800;color:{ACCENT};letter-spacing:.2px;">&#9679; TheChatNest</span>
</td></tr>
<tr><td style="padding:14px 30px 8px;font-size:15px;line-height:1.7;color:#334155;">
{body}
</td></tr>
<tr><td style="padding:16px 30px 24px;border-top:1px solid #f0f0f6;font-size:13px;line-height:1.6;color:#64748b;">
  <strong style="color:#1f2937;">Team TheChatNest</strong> &middot; VVM Technologies<br>
  <a href="{SITE}" style="color:{ACCENT};text-decoration:none;">thechatnest.com</a> &middot;
  <a href="mailto:{SALES}" style="color:{ACCENT};text-decoration:none;">{SALES}</a>
</td></tr>
</table>
</div>'''


def _btn(label, href=SITE):
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:18px 0 6px;"><tr>'
            f'<td style="background:{ACCENT};border-radius:10px;">'
            f'<a href="{href}" style="display:inline-block;padding:12px 24px;color:#ffffff;font-weight:700;'
            f'font-size:14px;text-decoration:none;">{label} &rarr;</a></td></tr></table>')


def _p(text):
    return f'<p style="margin:0 0 14px;">{text}</p>'


def _box(html, tone='violet'):
    bg, border = {'violet': ('#f5f3ff', '#ddd6fe'), 'green': ('#f0fdf4', '#bbf7d0'),
                  'amber': ('#fffbeb', '#fde68a')}[tone]
    return (f'<div style="background:{bg};border:1px solid {border};border-radius:10px;padding:14px 16px;'
            f'margin:4px 0 16px;font-size:14px;line-height:1.65;color:#334155;">{html}</div>')


def _list(items):
    lis = ''.join(f'<li style="margin:0 0 6px;">{i}</li>' for i in items)
    return f'<ul style="margin:0 0 16px;padding-left:20px;">{lis}</ul>'


COMPARE_TABLE = '''<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;border-collapse:collapse;font-size:14px;margin:4px 0 8px;">
<tr style="background:#f5f3ff;"><td style="padding:9px 12px;font-weight:700;">25 people, one year</td><td style="padding:9px 12px;font-weight:700;text-align:right;">List price</td></tr>
<tr><td style="padding:9px 12px;border-top:1px solid #eee;">Slack Pro</td><td style="padding:9px 12px;border-top:1px solid #eee;text-align:right;">&#8377;2,19,188</td></tr>
<tr><td style="padding:9px 12px;border-top:1px solid #eee;">MS Teams Essentials</td><td style="padding:9px 12px;border-top:1px solid #eee;text-align:right;">&#8377;1,00,200</td></tr>
<tr><td style="padding:9px 12px;border-top:1px solid #eee;">Troop Messenger Premium</td><td style="padding:9px 12px;border-top:1px solid #eee;text-align:right;">&#8377;62,625</td></tr>
<tr style="background:#f0fdf4;"><td style="padding:9px 12px;border-top:1px solid #eee;font-weight:700;">TheChatNest Basic</td><td style="padding:9px 12px;border-top:1px solid #eee;text-align:right;font-weight:800;color:#15803d;">&#8377;50,700</td></tr>
</table>
<p style="margin:0 0 14px;font-size:12px;color:#94a3b8;">Published list rates as of March 2026, converted at &#8377;83.5/$1. Full breakdown on our pricing page.</p>'''


def _grid(cells):
    """Two-column feature grid built from tables, so it holds together in Gmail and Outlook.
    cells: [(emoji, title, line)]"""
    rows = ''
    for i in range(0, len(cells), 2):
        tds = ''
        for emoji, title, line in cells[i:i + 2]:
            tds += (f'<td width="50%" valign="top" style="padding:6px;">'
                    f'<div style="background:#f8f7ff;border:1px solid #ece9fe;border-radius:12px;padding:14px;height:100%;">'
                    f'<div style="font-size:22px;line-height:1;">{emoji}</div>'
                    f'<div style="font-weight:700;color:#1f2937;font-size:14px;margin:8px 0 4px;">{title}</div>'
                    f'<div style="font-size:13px;line-height:1.55;color:#64748b;">{line}</div></div></td>')
        if len(cells[i:i + 2]) == 1:
            tds += '<td width="50%"></td>'
        rows += f'<tr>{tds}</tr>'
    return f'<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;margin:4px -6px 14px;">{rows}</table>'


def _stats(items):
    """A row of headline numbers: [(value, label)]"""
    tds = ''.join(f'<td align="center" style="padding:12px 6px;"><div style="font-size:22px;font-weight:800;color:{ACCENT};">{v}</div>'
                  f'<div style="font-size:12px;color:#64748b;margin-top:2px;">{l}</div></td>' for v, l in items)
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;background:#f8f7ff;border-radius:12px;'
            f'margin:4px 0 16px;"><tr>{tds}</tr></table>')


PRICING_TABLE = """<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;border-collapse:collapse;font-size:14px;margin:4px 0 8px;">
<tr style="background:#f5f3ff;"><td style="padding:9px 12px;font-weight:700;">Plan</td><td style="padding:9px 12px;font-weight:700;">Per user / month</td><td style="padding:9px 12px;font-weight:700;">Team size</td><td style="padding:9px 12px;font-weight:700;">Storage</td></tr>
<tr><td style="padding:9px 12px;border-top:1px solid #eee;">Trial</td><td style="padding:9px 12px;border-top:1px solid #eee;"><strong>&#8377;0</strong> for 14 days</td><td style="padding:9px 12px;border-top:1px solid #eee;">up to 10</td><td style="padding:9px 12px;border-top:1px solid #eee;">1 GB</td></tr>
<tr><td style="padding:9px 12px;border-top:1px solid #eee;">Business</td><td style="padding:9px 12px;border-top:1px solid #eee;"><strong>&#8377;149</strong></td><td style="padding:9px 12px;border-top:1px solid #eee;">up to 100</td><td style="padding:9px 12px;border-top:1px solid #eee;">200 GB</td></tr>
<tr style="background:#f0fdf4;"><td style="padding:9px 12px;border-top:1px solid #eee;"><strong>Basic</strong> &middot; most popular</td><td style="padding:9px 12px;border-top:1px solid #eee;"><strong>&#8377;169</strong></td><td style="padding:9px 12px;border-top:1px solid #eee;">up to 50</td><td style="padding:9px 12px;border-top:1px solid #eee;">50 GB</td></tr>
<tr><td style="padding:9px 12px;border-top:1px solid #eee;">Startup</td><td style="padding:9px 12px;border-top:1px solid #eee;"><strong>&#8377;199</strong></td><td style="padding:9px 12px;border-top:1px solid #eee;">up to 20</td><td style="padding:9px 12px;border-top:1px solid #eee;">10 GB</td></tr>
</table>
<p style="margin:0 0 14px;font-size:12px;color:#94a3b8;">Billed every 30 days. Pay yearly and get 2 months free.</p>"""


# (name, description, subject, preheader, body)
EMAIL_TEMPLATES = [

    # ── Product explainers: send any time, or reply with one when someone asks "what is it?" ──
    ('CN · About TheChatNest',
     'Any time · the one-email overview: what it is, what it does, why teams pick it',
     'TheChatNest in 60 seconds',
     'Chat, meetings and files — private to your team',
     _p('Hi there,')
     + _p('Here is TheChatNest in one short email, in case it is useful for <strong>{{short_name}}</strong>.')
     + _box('<strong>What it is:</strong> a secure business messaging app — chat, meetings, files and AI in one place. '
            'Run it on our cloud, inside your own datacentre, or on a network with no internet at all.')
     + _stats([('268', 'features'), ('26', 'AI tools built in'), ('5', 'apps'), ('&#8377;149', 'per user / month')])
     + _grid([('&#128172;', 'Chat that stays private', 'Messages encrypted with AES-256 and never shared outside your team.'),
              ('&#127909;', 'Meetings that write notes', 'Every call can produce a summary and action items with owners and dates.'),
              ('&#10024;', 'AI where you type', 'Smart Reply, Tone Adjuster, Catch-Me-Up and natural-language search.'),
              ('&#128737;', 'Checks before you send', 'Card numbers, passwords and API keys are flagged before they leave the browser.'),
              ('&#127760;', 'Hindi, English, Hinglish', 'Translation in 14 languages and search that works across them.'),
              ('&#128187;', 'Everywhere you work', 'Windows, Mac, Linux, Android and the browser — one account.')])
     + _p('There is a 14-day trial for up to 10 people, with no card needed.')
     + _btn('Take a look')),

    ('CN · Features tour',
     'Any time · feature-by-feature tour for people who want details',
     'Everything TheChatNest does, on one page',
     'Messaging, meetings, files, AI, security and admin',
     _p('Hi there,')
     + _p('You asked what is inside, so here is the tour — grouped the way teams actually use it.')
     + '<p style="margin:18px 0 6px;font-weight:800;color:#1f2937;">&#128172; Messaging &amp; files</p>'
     + _list(['Channels, direct messages and threads', 'Encrypted file sharing in the same conversation',
              '<strong>Broadcast</strong> one message to many people and groups at once, attachments included',
              'Disappearing messages: 24 hours, 7 days or 30 days'])
     + '<p style="margin:18px 0 6px;font-weight:800;color:#1f2937;">&#127909; Meetings</p>'
     + _list(['Video meetings from the chat', '<strong>Meeting notes written for you</strong>: summary, key points, action items with owners and due dates',
              'Camera and mic stay off until you turn them on'])
     + '<p style="margin:18px 0 6px;font-weight:800;color:#1f2937;">&#10024; AI, built in</p>'
     + _list(['<strong>Catch-Me-Up</strong> summarises every chat you missed', '<strong>Ask, don’t scroll</strong>: “files shared by Priya last week” returns the files',
              'Smart Compose, Grammar Check and a <strong>Tone Adjuster</strong> in the composer',
              'Email Composer, Code Explainer and Bug Report Formatter', 'Translation in 14 languages, and an AI guide that answers in Hinglish'])
     + '<p style="margin:18px 0 6px;font-weight:800;color:#1f2937;">&#128274; Security &amp; admin</p>'
     + _list(['AES-256-GCM encryption before anything is stored', 'Two-factor login, app lock with PIN or biometrics',
              'Device limits, IP and platform restrictions, audit-ready activity log',
              'Anti-phishing link warnings and dangerous-file blocking', 'Roles: owner, admin, member and restricted'])
     + _p('That is 268 features in all — this list is the part teams notice in the first week.')
     + _btn('See every feature')),

    ('CN · Why teams choose us',
     'Any time · six reasons, for a decision-maker comparing options',
     'Six reasons teams switch to TheChatNest',
     'Private, cheaper, and the AI is already inside',
     _p('Hi there,')
     + _p('When teams compare us with Slack, Teams or WhatsApp groups, these are the reasons that usually decide it:')
     + _grid([('&#128274;', '1. Your data stays yours', 'Encrypted before storage. Self-host it and even we cannot read it.'),
              ('&#128176;', '2. A fraction of the price', 'For 25 people: &#8377;50,700 a year, against &#8377;2,19,188 on Slack Pro.'),
              ('&#129302;', '3. AI is included', 'Meeting notes, catch-up summaries and tone fixes — no add-on to buy.'),
              ('&#127760;', '4. Built for Indian teams', 'Type in Hindi, search in English. The guide speaks Hinglish.'),
              ('&#127970;', '5. Runs where you need it', 'Our cloud, your datacentre, or fully air-gapped with no internet.'),
              ('&#128105;&#8205;&#128188;', '6. Admins stay in control', 'Device limits, IP rules, roles and an audit log — even on mobile.')])
     + _p('Prices are published list rates as of March 2026. Talk to a person, not a bot, whenever you want.')
     + _btn('Start a 14-day trial')),

    ('CN · Security & privacy explained',
     'Any time · for IT heads, CA/legal firms, anyone who asks "is it safe?"',
     'Where your messages actually go',
     'The full path of a message, step by step',
     _p('Hi there,')
     + _p('Most tools say “secure” and stop there. Here is the whole path a message takes in TheChatNest:')
     + _box('<strong>1 &middot; Your browser</strong> — secrets, harsh tone and spam are checked in the composer. A flagged card number or API key never leaves your machine.<br><br>'
            '<strong>2 &middot; The wire</strong> — standard TLS between browser and server.<br><br>'
            '<strong>3 &middot; The database</strong> — message bodies are encrypted with AES-256-GCM <em>before</em> they are written. The database only holds ciphertext.<br><br>'
            '<strong>4 &middot; The key</strong> — self-hosted, the key lives on your servers, not ours.', 'green')
     + _p('<strong>To be precise:</strong> this is encryption at rest with TLS in transit — not end-to-end encryption. '
          'On our hosted plan the server decrypts messages to deliver them. Self-hosted or air-gapped, the key never leaves your infrastructure and we cannot read anything.')
     + _p('Happy to walk your IT team through it for {{short_name}}.')
     + _btn('Read how it works')),

    ('CN · Pricing at a glance',
     'Any time · when someone asks "how much?" — all plans in one table',
     'TheChatNest plans, in one table',
     'From ₹149 per user — 14 days at no cost first',
     _p('Hi there,')
     + _p('Here are the plans, simply. All prices are per user, per month:')
     + PRICING_TABLE
     + _p('Every plan includes chat, meetings, file sharing and the built-in AI. Tell me how many people are on your team at {{short_name}} and I will tell you exactly which plan fits.')
     + _btn('Compare plans')),

    ('CN · Checks before you hit send',
     'Any time · story email about the composer safety checks',
     'The message you almost sent',
     'Three checks run before a message leaves your screen',
     _p('Hi there,')
     + _p('Everyone has sent something they wish they had not — a password in a group chat, a card number to the wrong person, a reply written in anger.')
     + _p('In <strong>TheChatNest</strong>, three checks run <em>while the message is still a draft</em>:')
     + _grid([('&#128273;', 'Secrets & personal data', 'Card numbers, Aadhaar, passwords, AWS keys, JWTs and OTPs are caught in the browser.'),
              ('&#128545;', 'Tone you might regret', 'Harsh drafts get a gentle nudge — and a rewrite button.'),
              ('&#128683;', 'Spam & bait', 'Link spam, all-caps shouting and bait phrases are flagged.'),
              ('&#9989;', 'You still decide', 'Each one is a warning, not a block. Send anyway if you meant it.')])
     + _p('The flagged text never reaches a server — ours or anyone else’s.')
     + _btn('See it in action')),

    ('CN · Works in your language',
     'Any time · for teams that chat in Hindi or Hinglish',
     'Type in Hindi. Search in English.',
     'A team chat that works the way your team talks',
     _p('Namaste,')
     + _p('Most Indian teams write the way they talk — Hindi, English, or the mix everyone really uses. Most chat tools only handle one of those well.')
     + _list(['<strong>Search across languages</strong>: type “last month invoice” and find the Hindi message that says <em>“इनवॉइस भी अटैच कर देना, पिछले महीने वाला”</em>',
              '<strong>Inline translation</strong> in 14 languages, right on the message',
              '<strong>An AI guide that answers in Hinglish</strong> when that is easier'])
     + _p('If {{short_name}} chats in Hindi and English, this is the part your team will notice first.')
     + _btn('Try it free for 14 days')),
    # ── Step 1: first touch, one per audience ──
    ('CN 1 · Intro — Any business',
     'Day 0 · first email · any category · general pitch',
     'Team chat for {{short_name}}?',
     'One private place for messages, meetings and files',
     _p('Hi there,')
     + _p('Quick question for the team at <strong>{{short_name}}</strong>: where does your day-to-day team chat happen right now — WhatsApp groups, Slack, Teams, or a mix of all three?')
     + _p('We built <strong>TheChatNest</strong> for {{category}} teams that want one private place for messages, meetings and files, without paying Slack prices:')
     + _list(['Chat, video meetings and file sharing in one app — on Windows, Mac, Linux, Android and the browser',
              'Messages encrypted with AES-256 before they are stored, and never shared outside your team',
              'Built-in AI: meeting notes, “catch me up” summaries, tone and grammar fixes',
              'From &#8377;149 per user per month, with a 14-day trial and no card needed'])
     + _p('Would it be useful if I sent a 2-minute walkthrough?')
     + _btn('See how it works')),

    ('CN 1 · Intro — Software & IT',
     'Day 0 · first email · Software & IT companies · secrets + dev features',
     'Where do your API keys end up, {{short_name}}?',
     'A chat app that catches leaked credentials before they are sent',
     _p('Hi there,')
     + _p('Every dev team has pasted an AWS key, a JWT or a database password into a chat at least once. Most tools only notice after it has been sent — if they notice at all.')
     + _p('<strong>TheChatNest</strong> checks the draft <em>in the composer</em>, before it leaves the browser:')
     + _box('&#128273; AWS keys, JWTs, <code>password=</code>, OTPs, card and Aadhaar numbers are flagged before sending<br>'
            '&#129489;&#8205;&#128187; <strong>Code Explainer</strong> walks through any snippet in plain English<br>'
            '&#128027; <strong>Bug Report Formatter</strong> turns a raw stack trace into a clean ticket in one click<br>'
            '&#127970; Self-host it: the encryption key stays on your servers, so we cannot read your messages')
     + _p('For a software company like {{short_name}}, that is your IP staying inside your own walls. Worth a look?')
     + _btn('Explore TheChatNest')),

    ('CN 1 · Intro — Agencies & Design',
     'Day 0 · first email · Marketing, design, advertising, video agencies',
     'Your team, files and client calls in one place',
     'Meetings that write their own notes',
     _p('Hi there,')
     + _p('Agencies like <strong>{{short_name}}</strong> usually juggle WhatsApp for the team, Google Meet for clients and a drive for the files — and the brief gets lost somewhere in between.')
     + _p('<strong>TheChatNest</strong> puts all of it in one place:')
     + _list(['<strong>Meetings that write themselves</strong> — every call can produce a summary, key points and action items with owners and dates',
              '<strong>Encrypted file sharing</strong> for decks and creatives, in the same thread as the feedback',
              '<strong>Tone Adjuster</strong> rewrites a rushed reply into something you can send to a client',
              '<strong>Catch-Me-Up</strong> summarises a busy chat in one tap, so nobody scrolls 400 messages'])
     + _p('Plans start at &#8377;149 per user per month, and the first 14 days cost nothing. Want me to set up a trial for your team?')
     + _btn('Start a 14-day trial')),

    ('CN 1 · Intro — Education',
     'Day 0 · first email · Schools, colleges, coaching, institutes, libraries',
     'Staff chat for {{short_name}} — in Hindi or English',
     'Broadcast notices to every group at once',
     _p('Namaste,')
     + _p('For institutes like <strong>{{short_name}}</strong> in {{city}}, staff and faculty communication usually lives in a dozen WhatsApp groups on personal phones.')
     + _p('<strong>TheChatNest</strong> gives your institute its own private chat:')
     + _list(['<strong>Broadcast</strong> one notice to many groups and contacts at once, attachments included',
              '<strong>Works in Hindi, English and Hinglish</strong> — search in English and it still finds the Hindi message',
              '<strong>Admin control</strong>: roles for owner, admin, member and restricted users, and device limits per person',
              'Data encrypted and kept inside your institute — never shared outside'])
     + _p('There is a 14-day trial with no card needed. Shall I share how other teams set it up?')
     + _btn('Have a look')),

    ('CN 1 · Intro — Finance, Legal & Services',
     'Day 0 · first email · CA firms, legal, HR, consulting, BPO · privacy & control',
     'Client data that stays on your own servers',
     'On-premise or fully air-gapped team chat',
     _p('Hi there,')
     + _p('Firms like <strong>{{short_name}}</strong> handle client documents every day — and too often they move through personal WhatsApp.')
     + _p('<strong>TheChatNest</strong> can run in three ways, depending on how strict you need to be:')
     + _box('<strong>SaaS</strong> — we host it; fastest to start.<br>'
            '<strong>On-premise</strong> — inside your own datacentre; your servers, your data residency.<br>'
            '<strong>Air-gapped</strong> — on a network with no internet at all; nothing leaves.', 'green')
     + _list(['Messages encrypted with AES-256-GCM before they are written to the database',
              'Restrict access by IP range, cap devices per user, and keep an audit-ready activity log',
              'Card numbers, passwords and OTPs are flagged in the draft before they are sent'])
     + _p('To be precise: this is encryption at rest, not end-to-end. On our hosted plan the server can technically decrypt; self-hosted, the key never leaves your infrastructure and we cannot.')
     + _p('Would a short call to see which setup fits {{short_name}} be useful?')
     + _btn('See the deployment options')),

    # ── Steps 2-5: the follow-up sequence ──
    ('CN 2 · Cost vs Slack & Teams',
     'Day 3 · follow-up 1 · price comparison',
     'What 25 seats of Slack really cost',
     '₹1.68 lakh a year less than Slack, at the same size',
     _p('Hi there,')
     + _p('A quick follow-up with numbers instead of adjectives. For a team of 25, a year of list-price chat looks like this:')
     + COMPARE_TABLE
     + _p('That is <strong>&#8377;1,68,488 a year less than Slack</strong> for {{short_name}}, with meetings, file sharing and 26 built-in AI features included.')
     + _btn('Compare plans')),

    ('CN 3 · AI that saves time',
     'Day 7 · follow-up 2 · AI features',
     'Back from leave? One tap catches you up',
     'AI inside the chat, not bolted on the side',
     _p('Hi there,')
     + _p('Most chat tools add one AI assistant on the side. In <strong>TheChatNest</strong> it runs inside the conversation:')
     + _list(['<strong>Catch-Me-Up</strong> — summarises every chat you missed',
              '<strong>Ask, don’t scroll</strong> — “files Priya shared last week” returns the files, not a thousand messages',
              '<strong>Meeting Recap</strong> — summary and action items with owners and due dates',
              '<strong>Smart Reply, Tone Adjuster and Grammar Check</strong> in the composer',
              '<strong>Translation in 14 languages</strong>, right on the message'])
     + _p('If your team at {{short_name}} loses an hour a day to chat, this is where it comes back.')
     + _btn('See the AI features')),

    ('CN 4 · Demo invite',
     'Day 10 · follow-up 3 · book a walkthrough',
     'A 15-minute walkthrough for {{short_name}}?',
     'Set up around your workflow, not a canned script',
     _p('Hi there,')
     + _p('Rather than another email, would a short walkthrough help? We set it up around how <strong>{{short_name}}</strong> actually works — your teams, your groups, your files — not a canned script.')
     + _box('In 15 minutes you will see:<br>&#10003; how your WhatsApp groups map into channels<br>'
            '&#10003; the composer catching a card number before it is sent<br>'
            '&#10003; a meeting producing its own notes and action items', 'violet')
     + _p('Just reply with a day and time that suits you, and I will send an invite.')
     + _btn('Book a free walkthrough')),

    ('CN 5 · Last note',
     'Day 14 · follow-up 4 · polite break-up, ends the sequence',
     'Should I close your file, {{short_name}}?',
     'Three one-word replies are enough',
     _p('Hi there,')
     + _p('I have written a few times about TheChatNest and I do not want to fill your inbox, so this is my last note.')
     + _p('A one-word reply is plenty:')
     + _box('<strong>“Yes”</strong> — send me the trial link.<br><strong>“Later”</strong> — check back next quarter.<br>'
            '<strong>“No”</strong> — no problem at all, I will not write again.', 'amber')
     + _p('Thank you for reading — and good luck with everything at {{short_name}}.')),

    # ── Situational ──
    ('CN · Opened, no reply',
     'Any time · send to leads in the “Opened” tab who did not reply',
     'Did the numbers make sense?',
     'Happy to answer the one question that matters',
     _p('Hi there,')
     + _p('I saw my note reached you — thank you for taking a look.')
     + _p('Usually one question decides it: <em>price</em>, <em>moving off WhatsApp</em>, or <em>where the data lives</em>. Which one is it for {{short_name}}? Reply with one word and I will answer just that, briefly.')
     + _btn('Or explore on your own')),

    ('CN · Trial welcome',
     'After a “yes” · first 3 things to try in the 14-day trial',
     'Your TheChatNest trial — 3 things to try first',
     'Get your team in and working on day one',
     _p('Hi there,')
     + _p('Great to have <strong>{{short_name}}</strong> on board for the 14-day trial. To see the difference quickly, try these three first:')
     + _list(['<strong>Invite your core team</strong> and recreate your two busiest WhatsApp groups as channels',
              '<strong>Run one meeting</strong> and turn on meeting notes — you will get the summary and action items afterwards',
              '<strong>Install the app</strong> on Windows, Mac, Linux or Android, or just stay in the browser'])
     + _p('Stuck anywhere? Reply here or write to support@thechatnest.com — a person answers, not a bot.')
     + _btn('Open TheChatNest')),
]


# (name, platform, body) — plain text for DMs. '' platform = any network.
SOCIAL_TEMPLATES = [
    ('CN · About (short DM)', '',
     "Quick intro, since you asked 🙂\n\n"
     "TheChatNest is a private team chat — messages, meetings and files in one app, AES-256 encrypted, never shared outside your team. "
     "AI is built in (meeting notes, catch-up summaries, tone fixes) and it works in Hindi and English.\n\n"
     "Runs on our cloud or your own servers. From ₹149/user/month, 14-day trial with no card: thechatnest.com"),
    ('CN · Features (short DM)', '',
     "Top things teams use in TheChatNest:\n"
     "• Chat + video meetings + file sharing in one app\n"
     "• Meeting notes with action items, written for you\n"
     "• Catch-Me-Up: one tap summarises what you missed\n"
     "• Flags passwords, card numbers and API keys before they're sent\n"
     "• Hindi/English search and translation in 14 languages\n"
     "• Windows, Mac, Linux, Android and browser\n\n"
     "Full list: thechatnest.com"),
    ('CN · Why us (WhatsApp)', 'whatsapp',
     "Why teams move to TheChatNest:\n\n"
     "1️⃣ Data stays private — encrypted, and you can host it yourself\n"
     "2️⃣ For 25 people ≈ ₹50,700/year vs ₹2.19 lakh on Slack Pro\n"
     "3️⃣ AI included — meeting notes, summaries, tone fixes\n"
     "4️⃣ Works in Hindi, English and Hinglish\n\n"
     "14 din free trial: thechatnest.com"),
    ('CN · LinkedIn — connection note', 'linkedin',
     "Hi — came across {{short_name}} while looking at {{category}} teams in {{city}}. "
     "I work on TheChatNest, a private team chat Indian companies can self-host. Would be glad to connect."),
    ('CN · LinkedIn — connection note (IT)', 'linkedin',
     "Hi — saw {{short_name}}'s work in {{city}}. We build a team chat that flags API keys and passwords "
     "before they are sent, and can run on your own servers. Happy to connect."),
    ('CN · LinkedIn — first message after connect', 'linkedin',
     "Thanks for connecting!\n\n"
     "Quick one: where does the {{short_name}} team chat day to day — WhatsApp, Slack or Teams?\n\n"
     "Asking because we built TheChatNest: chat, meetings and files in one place, AES-256 encrypted, "
     "and you can host it yourself. For 25 people it comes to about ₹50,700 a year versus ₹2.19 lakh on Slack Pro.\n\n"
     "Worth a 2-minute look?"),
    ('CN · LinkedIn — follow-up (value)', 'linkedin',
     "Following up with one thing you might find useful: our composer catches card numbers, passwords and API keys "
     "in a draft before the message is sent — the text never reaches a server.\n\n"
     "If that matters for {{short_name}}, I can show it in 10 minutes: thechatnest.com"),
    ('CN · LinkedIn — last message', 'linkedin',
     "Last note from me so I don't clutter your inbox. If team chat ever comes up at {{short_name}}, "
     "there is a 14-day trial, no card needed: thechatnest.com. All the best!"),
    ('CN · Instagram / Facebook — opener', '',
     "Hi! Came across {{short_name}} while looking at {{category}} businesses in {{city}} 🙂 "
     "Quick question — does your team still coordinate on WhatsApp groups? We built TheChatNest, a private "
     "team chat with meetings and file sharing. Happy to share a 2-minute look if useful."),
    ('CN · Instagram / Facebook — education', '',
     "Namaste! Saw {{short_name}}'s page. Many institutes in {{city}} run staff notices through personal WhatsApp groups. "
     "TheChatNest gives you a private staff chat that works in Hindi and English, with broadcast to all groups at once. "
     "May I share details?"),
    ('CN · WhatsApp — intro (English)', 'whatsapp',
     "Hi, this is Team TheChatNest from VVM Technologies.\n\n"
     "We help {{category}} teams in {{city}} move from scattered WhatsApp groups to one private team chat — "
     "messages, meetings and files, AES-256 encrypted.\n\n"
     "14-day trial, no card needed: thechatnest.com\n\n"
     "Would a 10-minute walkthrough for {{short_name}} help?"),
    ('CN · WhatsApp — intro (Hinglish)', 'whatsapp',
     "Namaste! Main Team TheChatNest (VVM Technologies) se.\n\n"
     "{{short_name}} ki team abhi kaam ki baat WhatsApp groups pe karti hai? Humne ek private office chat banaya hai — "
     "chat, meeting aur files ek jagah, Hindi aur English dono mein.\n\n"
     "14 din free trial, card ki zaroorat nahi: thechatnest.com\n\n"
     "10 minute ka demo dikhaun?"),
    ('CN · WhatsApp — after the email', 'whatsapp',
     "Hi, I emailed {{short_name}} about TheChatNest a couple of days ago — sharing here in case it got buried. "
     "Short version: private team chat + meetings, from ₹149/user/month, 14-day trial. "
     "Shall I send the link?"),
    ('CN · Reply — "how much?"', '',
     "Plans are per user per month: ₹149 (Business, up to 100 users), ₹169 (Basic, up to 50) and ₹199 (Startup, up to 20). "
     "Yearly billing gives 2 months free, and the first 14 days are free with no card. "
     "How many people are on your team? I'll tell you exactly which plan fits."),
    ('CN · Reply — "we already use WhatsApp / Slack"', '',
     "Makes sense — most teams we talk to do. The difference people notice: work stays off personal phones, "
     "files and meetings live in the same thread, and the AI catches you up on what you missed. "
     "For 25 people it's about ₹1.68 lakh a year less than Slack Pro. Happy to set up a side-by-side trial for one team."),
    ('CN · Reply — "is it secure / end-to-end?"', '',
     "Honest answer: messages are AES-256-GCM encrypted before they reach the database, with TLS in transit — "
     "that is encryption at rest, not end-to-end. On our cloud the server can decrypt to deliver messages. "
     "If you self-host (on-premise or fully air-gapped), the key stays on your servers and we cannot read anything."),
    ('CN · Reply — book the demo', '',
     "Great! Which works better for you — tomorrow or the day after, morning or afternoon? "
     "It takes 15 minutes and we'll set it up around your own groups, not a canned script."),
]


SEQUENCE_NAME = 'TheChatNest — 5-touch outreach'
SEQUENCE_STEPS = [  # (template name, days after the previous step)
    ('CN 1 · Intro — Any business', 0),
    ('CN 2 · Cost vs Slack & Teams', 3),
    ('CN 3 · AI that saves time', 4),
    ('CN 4 · Demo invite', 3),
    ('CN 5 · Last note', 4),
]
