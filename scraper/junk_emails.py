"""Spot scraped "emails" that are not a real business inbox.

Scraping websites picks up a lot of noise: image file names that look like
addresses (logo@2x.png), error-tracker IDs (3f2a...@sentry.io), template
placeholders (yourname@domain.com), and addresses on free hosting sites
(someone's portfolio on vercel.app). Mailing these only produces bounces.
"""
import re

# Free website hosts / builders: an address here is a personal or demo site, not a business mailbox.
HOSTING_DOMAINS = (
    'vercel.app', 'netlify.app', 'github.io', 'gitlab.io', 'herokuapp.com', 'web.app', 'firebaseapp.com',
    'pages.dev', 'workers.dev', 'onrender.com', 'railway.app', 'fly.dev', 'glitch.me', 'repl.co', 'replit.app',
    'wixsite.com', 'wixstudio.io', 'weebly.com', 'blogspot.com', 'wordpress.com', 'godaddysites.com',
    'square.site', 'business.site', 'carrd.co', 'webflow.io', 'framer.website', 'framer.app', 'myshopify.com',
    'strikingly.com', 'jimdosite.com', 'site123.me', 'ueniweb.com', 'mystrikingly.com', 'azurewebsites.net',
    'cloudfront.net', 'amazonaws.com', 'ngrok.io', 'surge.sh', 'neocities.org', 'tumblr.com', 'medium.com',
)
# Services whose addresses show up in page code but never belong to the business.
SERVICE_DOMAINS = (
    'sentry.io', 'sentry-next.wixpress.com', 'wixpress.com', 'example.com', 'example.org', 'example.net',
    'domain.com', 'yourdomain.com', 'yoursite.com', 'website.com', 'company.com',
    'test.com', 'sample.com', 'mysite.com', 'yourcompany.com', 'sitename.com', 'abc.com', 'xyz.com',
    'instagram.com', 'facebook.com', 'youtube.com', 'linkedin.com', 'twitter.com', 'x.com', 'google.com',
    'justdial.com', 'indiamart.com', 'sulekha.com', 'tradeindia.com', 'whatsapp.com', 'schema.org', 'w3.org',
    'godaddy.com', 'cloudflare.com', 'jquery.com', 'bootstrapcdn.com', 'gstatic.com', 'googleapis.com',
)
PLACEHOLDER_LOCAL = {
    'yourname', 'your.name', 'youremail', 'your.email', 'your-email', 'name', 'email', 'user', 'username',
    'test', 'testing', 'example', 'sample', 'johndoe', 'john.doe', 'janedoe', 'jane.doe', 'someone', 'demo',
    'xyz', 'abc', 'abcd', 'emailaddress', 'email.address', 'yourmail', 'mymail',
    'firstname.lastname', 'first.last', 'firstname', 'lastname', 'user.name',
}
SYSTEM_LOCAL = {'noreply', 'no-reply', 'no.reply', 'donotreply', 'do-not-reply', 'mailer-daemon', 'postmaster',
                'bounce', 'bounces', 'nobody', 'devnull', 'null'}
FILE_TLDS = ('png', 'jpg', 'jpeg', 'gif', 'svg', 'webp', 'ico', 'bmp', 'css', 'js', 'json', 'pdf', 'mp4', 'woff',
             'woff2', 'ttf', 'avif', 'php', 'html', 'htm', 'xml', 'zip')
VALID = re.compile(r'^[a-z0-9._%+\-]+@[a-z0-9\-]+(\.[a-z0-9\-]+)*\.[a-z]{2,24}$')


def _on(domain, domains):
    return next((d for d in domains if domain == d or domain.endswith('.' + d)), '')


def junk_reason(addr):
    """'' if the address looks like a real mailbox, else a short reason."""
    a = (addr or '').strip().lower()
    if not a:
        return ''
    if '%' in a or 'u003' in a or '\\' in a or ' ' in a:
        return 'Broken text copied from the page'
    if not VALID.match(a) or '..' in a or a.startswith('.') or '.@' in a:
        return 'Not a valid email address'
    local, domain = a.split('@', 1)
    tld = domain.rsplit('.', 1)[-1]
    if tld in FILE_TLDS or re.search(r'@\d+x\.', a):
        return 'Image or file name, not an email'
    if re.fullmatch(r'[0-9a-f]{20,}', local):
        return 'Tracking ID, not a person'
    host = _on(domain, HOSTING_DOMAINS)
    if host:
        return f'Free website host ({host})'
    svc = _on(domain, SERVICE_DOMAINS)
    if svc:
        return f'Not the business ({svc})'
    if local in PLACEHOLDER_LOCAL:
        return 'Template placeholder'
    if local in SYSTEM_LOCAL:
        return 'System address (no one reads it)'
    if len(local) > 64 or len(a) > 100:
        return 'Too long to be real'
    return ''


def mark_junk(places):
    """Flag junk addresses as invalid (kept on the lead, never mailed). Returns how many were flagged."""
    from django.utils import timezone
    from .models import Place
    flagged = []
    for pid, email in places.exclude(email='').exclude(email_status='invalid').values_list('id', 'email'):
        r = junk_reason(email)
        if r:
            flagged.append((pid, r))
    now = timezone.now()
    for pid, r in flagged:
        Place.objects.filter(id=pid).update(email_status='invalid', email_check_note=f'Junk: {r}'[:200],
                                            email_checked_at=now)
    return len(flagged)
