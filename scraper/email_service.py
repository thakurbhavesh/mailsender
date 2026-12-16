"""Gmail SMTP email sending service."""
import re
import smtplib
import threading
import time
from datetime import timedelta
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.utils import formataddr
from django.utils import timezone

from .models import EmailAccount, EmailTemplate, EmailLog, Place, Suppression


def _send_via_smtp(account, to_email, to_name, subject, body_html, unsub_url='', message_id='', in_reply_to=''):
    """Low-level SMTP send.

    Returns (success, error_message, hard_bounce). hard_bounce is True when
    the server refused the recipient outright, which means the address is
    dead and should not be tried again.
    """
    try:
        msg = MIMEMultipart('alternative')
        msg['Subject'] = subject
        from_display = account.sender_name or account.email.split('@')[0].title()
        msg['From'] = formataddr((from_display, account.email))
        msg['To'] = formataddr((to_name, to_email)) if to_name else to_email
        if message_id:
            msg['Message-ID'] = message_id
        if in_reply_to:                       # a follow-up shown in the same conversation
            msg['In-Reply-To'] = in_reply_to
            msg['References'] = in_reply_to

        # Gmail and Yahoo require these on bulk mail (RFC 8058). Without them
        # cold sends land in spam regardless of content.
        if unsub_url:
            msg['List-Unsubscribe'] = f'<{unsub_url}>'
            msg['List-Unsubscribe-Post'] = 'List-Unsubscribe=One-Click'

        msg.attach(MIMEText(body_html, 'html', 'utf-8'))

        if account.use_tls:
            server = smtplib.SMTP(account.smtp_host, account.smtp_port, timeout=30)
            server.starttls()
        else:
            server = smtplib.SMTP_SSL(account.smtp_host, account.smtp_port, timeout=30)

        server.login(account.email, account.app_password)
        server.sendmail(account.email, [to_email], msg.as_string())
        server.quit()
        return True, '', False
    except smtplib.SMTPAuthenticationError as e:
        return False, f"Auth failed: Use Gmail App Password (16 chars). {e}", False
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused) as e:
        return False, str(e)[:300], True
    except smtplib.SMTPResponseException as e:
        # 5xx is permanent; 4xx is worth retrying later.
        return False, f"{e.smtp_code} {e.smtp_error}"[:300], 500 <= e.smtp_code < 600
    except Exception as e:
        return False, str(e)[:500], False


def _get_base_url():
    """Best-effort base URL for tracking links. Override via TRACKING_BASE_URL env."""
    import os
    return os.environ.get('TRACKING_BASE_URL', '').rstrip('/') or 'http://127.0.0.1:8000'


UNSUB_FOOTER = (
    '<div style="margin-top:18px;padding-top:12px;border-top:1px solid #e2e8f0;'
    'font-size:11px;color:#94a3b8;text-align:center;font-family:Arial,sans-serif;">'
    'Not interested in these emails? '
    '<a href="{url}" style="color:#94a3b8;text-decoration:underline;">Unsubscribe</a>'
    '</div>'
)


def append_unsub_footer(html, unsub_url):
    """Add a visible opt-out link; the header alone is not enough for humans."""
    if not unsub_url or '/u/' in html:
        return html
    return html + UNSUB_FOOTER.format(url=unsub_url)


def _unsub_url(log):
    return f"{_get_base_url()}/u/{log.ensure_token()}/"


def deliver(account, place, subject, body, template=None, enrollment=None, campaign=None):
    """Send one message to a lead and record it.

    Both the template path and the hand-edited path go through here, so
    suppression, tracking, the unsubscribe link and bounce handling apply
    the same way to each.
    """
    if not place.email:
        return None

    account.reset_quota_if_needed()
    if account.quota_remaining <= 0:
        return EmailLog.objects.create(
            place=place, template=template, account=account,
            to_email=place.email, to_name=place.name,
            subject='', body_html='', status='failed',
            error_message='Daily quota exhausted', campaign=campaign,
        )

    # Never mail an address that unsubscribed, bounced or complained.
    if Suppression.blocks(place.email):
        return EmailLog.objects.create(
            place=place, template=template, account=account,
            to_email=place.email, to_name=place.name,
            subject='', body_html='', status='failed',
            error_message='Suppressed: unsubscribed or bounced', campaign=campaign,
        )

    # A threaded follow-up goes out as "Re: <first subject>" replying to the first email.
    in_reply_to = ''
    if campaign is not None and campaign.parent_id and campaign.thread_reply:
        first = (EmailLog.objects.filter(campaign_id=campaign.parent_id, place=place, status='sent')
                 .only('subject', 'message_id').first())
        if first:
            base = re.sub(r'^(\s*re:\s*)+', '', first.subject, flags=re.I)
            subject = f'Re: {base}'
            in_reply_to = first.message_id

    from email.utils import make_msgid
    msg_id = make_msgid(domain=account.email.split('@')[-1])
    log = EmailLog.objects.create(
        place=place, template=template, account=account,
        to_email=place.email, to_name=place.name,
        subject=subject, body_html=body, status='queued',
        sequence_enrollment=enrollment, campaign=campaign, message_id=msg_id,
    )

    from .email_tracking import inject_tracking
    unsub = _unsub_url(log)
    try:
        tracked_body = inject_tracking(body, log, base_url=_get_base_url())
    except Exception:
        tracked_body = body
    tracked_body = append_unsub_footer(tracked_body, unsub)

    ok, err, hard_bounce = _send_via_smtp(
        account, place.email, place.name, subject, tracked_body, unsub_url=unsub,
        message_id=msg_id, in_reply_to=in_reply_to)

    if ok:
        log.status = 'sent'
        log.sent_at = timezone.now()
        account.sent_today += 1
        account.save(update_fields=['sent_today'])
        if template and template.pk:
            template.times_used += 1
            template.save(update_fields=['times_used'])
        # A lead that got an email is no longer "New" in the pipeline (every lead row with this address).
        Place.objects.filter(email__iexact=place.email, lead_status='new').update(lead_status='contacted')
    else:
        log.status = 'failed'
        log.error_message = err
        if hard_bounce:
            log.bounced = True
            log.bounce_reason = err[:300]
            log.bounced_at = timezone.now()
            # A dead address stays dead — stop wasting sends on it.
            Suppression.add(place.email, reason='bounced', place=place, note=err)
    log.save()
    return log


def send_test_copy(account, template, to_email, place=None, subject=None, body=None):
    """Send a campaign email to the marketer's own inbox, exactly as a lead would get it.

    Same personalisation, tracking pixel, tracked links and unsubscribe footer
    as deliver(), so opens and clicks can be checked before the real send.
    Marked is_test so campaign stats, lead status and template counts ignore it.
    """
    from .email_tracking import inject_tracking
    if subject is None or body is None:
        if place is not None:
            subject, body = render_for(place, template)
        else:
            subject, body = template.subject, template.body_html.replace(
                '{{opening}}', 'A personal first line about each business appears here.')
    account.reset_quota_if_needed()
    log = EmailLog.objects.create(
        template=template, account=account, to_email=to_email,
        to_name=(place.name if place else ''), subject=subject, body_html=body,
        status='queued', is_test=True,
    )
    if account.quota_remaining <= 0:
        log.status, log.error_message = 'failed', 'Daily quota exhausted'
        log.save(update_fields=['status', 'error_message'])
        return log
    unsub = _unsub_url(log)
    try:
        tracked = inject_tracking(body, log, base_url=_get_base_url())
    except Exception:
        tracked = body
    tracked = append_unsub_footer(tracked, unsub)
    ok, err, _ = _send_via_smtp(account, to_email, '', subject, tracked, unsub_url=unsub)
    if ok:
        log.status, log.sent_at = 'sent', timezone.now()
        account.sent_today += 1
        account.save(update_fields=['sent_today'])
    else:
        log.status, log.error_message = 'failed', err
    log.save()
    return log


def render_for(place, template, campaign=None, subject=None):
    """Subject + body for one lead: merge fields, optional A/B subject, AI personal first line."""
    from .models import lead_context
    subj, body = template.render(place)
    if subject:                                   # A/B variant subject, with the same merge fields
        subj = subject
        for k, v in lead_context(place).items():
            subj = subj.replace('{{' + k + '}}', str(v))
    if '{{opening}}' in body or (campaign is not None and campaign.personalize):
        from .ai_features import insert_opening, opening_line
        body = insert_opening(body, opening_line(place))
    return subj, body


def send_one(account, place, template, enrollment=None, campaign=None, subject=None, variant=''):
    """Send a template to a lead."""
    if not place.email:
        return None
    subj, body = render_for(place, template, campaign, subject)
    log = deliver(account, place, subj, body, template=template, enrollment=enrollment, campaign=campaign)
    if log is not None and variant:
        EmailLog.objects.filter(pk=log.pk).update(variant=variant)
    return log


def decide_ab(campaign):
    """Pick the subject that was opened more in the test group (replies count extra). Ties go to A."""
    from django.db.models import Count, Q
    rows = {r['variant']: r for r in EmailLog.objects.filter(campaign=campaign, status='sent', variant__in=('A', 'B'))
            .values('variant').annotate(n=Count('id'), o=Count('id', filter=Q(opened_count__gt=0)),
                                        r=Count('id', filter=Q(replied_at__isnull=False)))}
    score = {v: ((rows[v]['o'] + 3 * rows[v]['r']) / rows[v]['n']) if v in rows and rows[v]['n'] else 0 for v in 'AB'}
    return 'B' if score['B'] > score['A'] else 'A'


def run_campaign(campaign_id):
    """Send (or resume) a campaign. Safe to call again: leads that already have a log are skipped.

    Stops on cancel, pauses at the account's daily limit (the timer resumes it
    the next day), and marks the campaign sent when every lead has been tried.
    """
    from django.db import close_old_connections
    from .models import Campaign
    c = Campaign.objects.select_related('account', 'template').get(id=campaign_id)
    if c.status not in ('scheduled', 'sending', 'paused') or not c.account or not c.template:
        return
    ab = bool(c.subject_b and c.ab_test_count)
    test_ids = set(c.place_ids[:c.ab_test_count]) if ab else set()
    position = {pid: i for i, pid in enumerate(c.place_ids)}
    import secrets
    token = secrets.token_hex(6)
    claimed = Campaign.objects.filter(id=c.id, status=c.status).update(
        status='sending', started_at=c.started_at or timezone.now(), last_activity=timezone.now(), run_token=token)
    if not claimed:          # changed (paused, cancelled, started elsewhere) since we read it
        return
    mine = Campaign.objects.filter(id=c.id, status='sending', run_token=token)
    done = set(EmailLog.objects.filter(campaign=c).values_list('place_id', flat=True))
    todo = [pid for pid in c.place_ids if pid not in done]
    account, template = c.account, c.template
    for pid in todo:
        if not mine.exists():       # paused, cancelled, or another run took over
            return
        account.refresh_from_db(fields=['sent_today', 'last_reset'])
        account.reset_quota_if_needed()
        if account.quota_remaining <= 0:
            mine.update(status='paused', last_activity=timezone.now())
            return
        if ab and pid not in test_ids and not c.ab_winner and c.ab_test_count < len(c.place_ids):
            # Test group done: wait for opens before choosing the subject for everyone else.
            mine.update(status='testing', ab_decide_at=timezone.now() + timedelta(hours=c.ab_wait_hours),
                        last_activity=timezone.now())
            return
        place = Place.objects.filter(id=pid).first()
        if place and c.parent_id and EmailLog.objects.filter(to_email__iexact=place.email, replied_at__isnull=False).exists():
            continue                  # they answered since the follow-up was planned: don't chase them
        if place and place.email and not EmailLog.objects.filter(campaign=c, place_id=pid).exists():
            try:
                if ab and pid in test_ids:
                    v = 'A' if position[pid] % 2 == 0 else 'B'
                    send_one(account, place, template, campaign=c, subject=c.subject_a if v == 'A' else c.subject_b,
                             variant=v)
                elif ab:
                    send_one(account, place, template, campaign=c,
                             subject=c.subject_b if c.ab_winner == 'B' else c.subject_a, variant=c.ab_winner)
                else:
                    send_one(account, place, template, campaign=c)
            except Exception:
                pass
        Campaign.objects.filter(id=c.id).update(last_activity=timezone.now())
        time.sleep(c.throttle)
    mine.update(status='sent', finished_at=timezone.now())
    close_old_connections()


def process_campaigns():
    """Called by the timer (send_due_steps): start what is due, resume what stopped.

    - scheduled campaigns whose time has come
    - paused campaigns whose account has quota again (a new day in IST)
    - 'sending' campaigns with no activity for 10 minutes (the web worker restarted)
    Returns the number of campaigns run.
    """
    from datetime import timedelta
    from .models import Campaign
    now = timezone.now()
    # A/B tests whose waiting time is over: pick the winner, then send to the rest.
    for c in Campaign.objects.filter(status='testing', ab_decide_at__lte=now):
        Campaign.objects.filter(id=c.id, status='testing').update(ab_winner=decide_ab(c), status='paused')
    due = list(Campaign.objects.filter(status='scheduled', scheduled_for__lte=now))
    for c in Campaign.objects.filter(status='paused').select_related('account'):
        if c.account:
            c.account.reset_quota_if_needed()
            if c.account.quota_remaining > 0:
                due.append(c)
    due += list(Campaign.objects.filter(status='sending', last_activity__lt=now - timedelta(minutes=10)))
    for c in due:
        run_campaign(c.id)
    return len(due)


def start_campaign(campaign):
    """Run a campaign in a background thread now."""
    def _run():
        try:
            run_campaign(campaign.id)
        except Exception:
            pass
    threading.Thread(target=_run, daemon=True).start()


def send_test_email(account, recipient_email):
    """Send a quick test email to verify SMTP credentials."""
    subject = "✅ LeadHunt SMTP Test"
    body = f"""<div style="font-family:Arial,sans-serif;max-width:600px;margin:auto;padding:20px;">
        <h2 style="color:#6366f1;">SMTP Test Successful 🎉</h2>
        <p>This is a test email from your LeadHunt dashboard.</p>
        <p><strong>Account:</strong> {account.email}<br>
        <strong>Sender:</strong> {account.sender_name or 'Not set'}<br>
        <strong>Sent at:</strong> {timezone.now().strftime('%Y-%m-%d %H:%M:%S')}</p>
        <hr><p style="color:#64748b;font-size:12px;">If you received this, your Gmail App Password is configured correctly.</p>
    </div>"""
    ok, err, _ = _send_via_smtp(account, recipient_email, '', subject, body)
    EmailLog.objects.create(
        account=account, to_email=recipient_email,
        subject=subject, body_html=body,
        status='sent' if ok else 'failed',
        error_message=err if not ok else '',
        sent_at=timezone.now() if ok else None,
    )
    return ok, err


def send_bulk_async(account_id, place_ids, template_id, throttle_seconds=2):
    """Send to many places in a background thread with rate limiting."""
    def _run():
        try:
            account = EmailAccount.objects.get(id=account_id)
            template = EmailTemplate.objects.get(id=template_id)
            places = Place.objects.filter(id__in=place_ids).exclude(email='')
            for p in places:
                try:
                    send_one(account, p, template)
                except Exception:
                    pass
                time.sleep(throttle_seconds)
        except Exception:
            pass
    t = threading.Thread(target=_run, daemon=True)
    t.start()


def get_default_account():
    return EmailAccount.objects.filter(is_default=True, is_active=True).first() \
        or EmailAccount.objects.filter(is_active=True).first()


def _wrap(content_html, accent='#6366f1', preheader=''):
    """Professional email shell with header band, content card, footer."""
    return f'''<div style="background:#f4f6fb;padding:32px 16px;font-family:'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#1f2937;">
{f'<div style="display:none;font-size:1px;color:#f4f6fb;line-height:1px;max-height:0;max-width:0;opacity:0;overflow:hidden;">{preheader}</div>' if preheader else ''}
<table role="presentation" cellpadding="0" cellspacing="0" style="max-width:600px;margin:0 auto;background:#ffffff;border-radius:14px;overflow:hidden;box-shadow:0 8px 32px rgba(15,23,42,0.08);">
  <tr>
    <td style="background:linear-gradient(135deg,{accent} 0%,#ec4899 100%);padding:28px 32px;color:#ffffff;">
      <div style="font-size:13px;font-weight:600;text-transform:uppercase;letter-spacing:2px;opacity:0.9;">A personal note for you</div>
      <div style="font-size:22px;font-weight:800;margin-top:6px;letter-spacing:-0.3px;">Hi {{{{name}}}}, 👋</div>
    </td>
  </tr>
  <tr>
    <td style="padding:32px;font-size:15px;line-height:1.7;color:#334155;">
      {content_html}
    </td>
  </tr>
  <tr>
    <td style="padding:20px 32px 28px;border-top:1px solid #e2e8f0;background:#fafbfc;font-size:12px;color:#64748b;line-height:1.6;">
      <div style="margin-bottom:6px;">Sent with care from our team — replies go straight to my inbox.</div>
      <div style="font-size:11px;color:#94a3b8;">If this is not relevant, just reply "unsubscribe" and I will remove you immediately.</div>
    </td>
  </tr>
</table>
</div>'''


def _btn(label, color='#6366f1'):
    return f'''<table role="presentation" cellpadding="0" cellspacing="0" style="margin:18px 0;">
  <tr><td style="background:{color};border-radius:10px;">
    <a href="#reply" style="display:inline-block;padding:13px 28px;color:#ffffff;font-weight:700;font-size:14px;text-decoration:none;letter-spacing:0.3px;">{label} →</a>
  </td></tr>
</table>'''


DEFAULT_TEMPLATES = [
    {
        'name': 'Cold Outreach',
        'description': 'First-touch introduction email',
        'subject': 'Quick idea for {{name}}',
        'body_html': _wrap(
            preheader="A 10-minute idea I'd love to share with you",
            accent='#6366f1',
            content_html='''<p style="margin:0 0 14px;">I came across <strong>{{name}}</strong> while researching the best <strong>{{category}}</strong> businesses in <strong>{{city}}</strong> — and what you've built really stood out.</p>
<p style="margin:0 0 14px;">I help teams like yours <strong>generate qualified leads on autopilot</strong> using a combination of smart scraping, AI personalization, and proven outreach playbooks. A few clients have seen <strong>3-5x more replies</strong> within the first 30 days.</p>
<div style="background:#f8fafc;border-left:4px solid #6366f1;padding:14px 18px;border-radius:6px;margin:18px 0;font-size:14px;color:#475569;">
<strong style="color:#1e293b;">What I am proposing:</strong> A 10-minute call this week. No deck, no pitch — just an honest look at whether we can help. If yes, we go further. If not, we part friends.
</div>
<p style="margin:0 0 14px;">Worth a quick chat?</p>
''' + _btn('Reply yes — book a slot') + '''<p style="margin:18px 0 0;color:#475569;">Best regards,<br><strong>The Growth Team</strong></p>'''
        ),
    },
    {
        'name': 'Follow-Up',
        'description': 'Polite follow-up after no reply',
        'subject': 'One last thought, {{name}}',
        'body_html': _wrap(
            preheader="Bumping this in case it got buried",
            accent='#0ea5e9',
            content_html='''<p style="margin:0 0 14px;">I know inboxes get noisy, so I wanted to bring my last note back to the top in case it got missed.</p>
<p style="margin:0 0 14px;">Here is the short version: We help <strong>{{category}}</strong> businesses like yours win more clients with personalized outreach — and we would love to explore if we are a fit for <strong>{{name}}</strong>.</p>
<div style="background:#eff6ff;border:1px solid #bfdbfe;border-radius:10px;padding:16px 18px;margin:18px 0;font-size:14px;color:#1e40af;">
<strong>Three ways to respond:</strong><br>
✅ <strong>Yes</strong> — I will share a 2-minute Loom and a calendar link.<br>
🤔 <strong>Not now</strong> — happy to circle back next quarter.<br>
🚫 <strong>Not interested</strong> — say the word, I will close the loop.
</div>
<p style="margin:18px 0 0;color:#475569;">Thank you for reading,<br><strong>The Growth Team</strong></p>'''
        ),
    },
    {
        'name': 'Special Offer',
        'description': 'Promotional email with offer',
        'subject': 'A limited offer crafted for {{name}}',
        'body_html': _wrap(
            preheader="30% off — this week only, hand-picked for you",
            accent='#f59e0b',
            content_html='''<p style="margin:0 0 14px;">We are running an exclusive offer for <strong>{{category}}</strong> businesses in {{city}} — and you are on our shortlist.</p>
<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;margin:18px 0;">
  <tr><td style="background:linear-gradient(135deg,#f59e0b 0%,#ef4444 100%);border-radius:14px;padding:28px 24px;text-align:center;color:#ffffff;">
    <div style="font-size:14px;font-weight:700;text-transform:uppercase;letter-spacing:2px;opacity:0.9;">Exclusive offer</div>
    <div style="font-size:42px;font-weight:900;margin:8px 0;letter-spacing:-1px;">30% OFF</div>
    <div style="font-size:14px;opacity:0.95;">Growth Package · This week only</div>
  </td></tr>
</table>
<p style="margin:0 0 8px;">Whats included:</p>
<ul style="margin:0 0 14px;padding-left:22px;color:#475569;">
  <li style="margin:4px 0;">100 AI-personalized cold emails</li>
  <li style="margin:4px 0;">Priority lead scraping (Maps + B2B platforms)</li>
  <li style="margin:4px 0;">Dedicated onboarding call</li>
</ul>
''' + _btn('Claim my 30% off', '#f59e0b') + '''<p style="margin:18px 0 0;color:#94a3b8;font-size:12px;">Offer expires in 7 days. Reply to lock it in.</p>'''
        ),
    },
    {
        'name': 'Partnership',
        'description': 'Collaboration / partnership pitch',
        'subject': 'A natural fit between us, {{name}}',
        'body_html': _wrap(
            preheader="Could we create something together?",
            accent='#10b981',
            content_html='''<p style="margin:0 0 14px;">I lead partnerships at our team and I have been studying <strong>{{name}}</strong> for a while. The way you serve the <strong>{{category}}</strong> market is genuinely impressive.</p>
<p style="margin:0 0 14px;">Here is the thing — we work with non-competing businesses in adjacent niches and have built a referral engine that consistently sends <strong>warm, paying clients</strong> in both directions.</p>
<div style="display:table;width:100%;margin:18px 0;border-collapse:separate;border-spacing:8px;">
  <div style="display:table-row;">
    <div style="display:table-cell;background:#ecfdf5;border-radius:10px;padding:14px;text-align:center;width:33%;">
      <div style="font-size:24px;">🤝</div>
      <div style="font-size:13px;font-weight:700;color:#065f46;margin-top:4px;">Mutual referrals</div>
    </div>
    <div style="display:table-cell;background:#eff6ff;border-radius:10px;padding:14px;text-align:center;width:33%;">
      <div style="font-size:24px;">📈</div>
      <div style="font-size:13px;font-weight:700;color:#1e40af;margin-top:4px;">Co-marketing</div>
    </div>
    <div style="display:table-cell;background:#fef3c7;border-radius:10px;padding:14px;text-align:center;width:33%;">
      <div style="font-size:24px;">💰</div>
      <div style="font-size:13px;font-weight:700;color:#92400e;margin-top:4px;">Revenue share</div>
    </div>
  </div>
</div>
<p style="margin:0 0 14px;">A 15-minute exploratory chat would tell us both whether this is worth pursuing. No commitments.</p>
''' + _btn('Lets talk partnership', '#10b981') + '''<p style="margin:18px 0 0;color:#475569;">Looking forward,<br><strong>The Partnerships Team</strong></p>'''
        ),
    },
    {
        'name': 'Demo Invite',
        'description': 'Invite a lead to a product demo',
        'subject': 'See {{name}} grow — 10-min demo?',
        'body_html': _wrap(
            preheader="A short walkthrough tailored to your business",
            accent='#8b5cf6',
            content_html='''<p style="margin:0 0 14px;">A quick demo would show you exactly how <strong>{{name}}</strong> can land 5-10 qualified <strong>{{category}}</strong> leads every single day — without lifting a finger.</p>
<p style="margin:0 0 14px;">Here is what you will see in 10 minutes:</p>
<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;margin:14px 0;">
  <tr><td style="padding:10px 0;border-bottom:1px solid #e2e8f0;font-size:14px;">
    <strong style="color:#8b5cf6;">①</strong> &nbsp; How we surface high-intent prospects in your niche
  </td></tr>
  <tr><td style="padding:10px 0;border-bottom:1px solid #e2e8f0;font-size:14px;">
    <strong style="color:#8b5cf6;">②</strong> &nbsp; Live AI-personalized email written for one of your prospects
  </td></tr>
  <tr><td style="padding:10px 0;border-bottom:1px solid #e2e8f0;font-size:14px;">
    <strong style="color:#8b5cf6;">③</strong> &nbsp; The dashboard — track every lead from first touch to closed deal
  </td></tr>
  <tr><td style="padding:10px 0;font-size:14px;">
    <strong style="color:#8b5cf6;">④</strong> &nbsp; Realistic numbers — what 30 days could look like for you
  </td></tr>
</table>
''' + _btn('Pick a 10-min slot', '#8b5cf6') + '''<p style="margin:14px 0 0;color:#475569;">Cheers,<br><strong>The Team</strong></p>'''
        ),
    },
    {
        'name': 'Re-engagement',
        'description': 'Bring back a cold or rejected lead',
        'subject': 'Did things change at {{name}}?',
        'body_html': _wrap(
            preheader="Thought of you and figured I would check in",
            accent='#ec4899',
            content_html='''<p style="margin:0 0 14px;">It has been a while since we last connected, and I have been thinking about <strong>{{name}}</strong>.</p>
<p style="margin:0 0 14px;">A lot has changed on our side too — and I figured if priorities have shifted at <strong>{{name}}</strong>, this might be the right moment to reopen the conversation.</p>
<div style="background:#fdf2f8;border:1px dashed #f9a8d4;border-radius:10px;padding:16px 18px;margin:18px 0;font-size:14px;color:#831843;">
<strong>Quick yes/no:</strong> Would a fresh look at how we could help <strong>{{name}}</strong> grow be useful right now?
</div>
<p style="margin:0 0 14px;">No long emails, no pressure — just a quick reply gets us started.</p>
<p style="margin:18px 0 0;color:#475569;">All the best,<br><strong>The Team</strong></p>'''
        ),
    },
]


def seed_default_templates(force_update=False):
    """Seed default templates. If force_update=True, also overwrite existing ones."""
    for t in DEFAULT_TEMPLATES:
        if force_update:
            EmailTemplate.objects.update_or_create(
                name=t['name'],
                defaults={
                    'subject': t['subject'],
                    'body_html': t['body_html'],
                    'description': t['description'],
                    'is_active': True,
                },
            )
        else:
            EmailTemplate.objects.get_or_create(
                name=t['name'],
                defaults={
                    'subject': t['subject'],
                    'body_html': t['body_html'],
                    'description': t['description'],
                },
            )
