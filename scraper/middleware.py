"""Login-required + role-based access middleware."""
import re

from django.contrib.auth import logout
from django.shortcuts import redirect
from django.urls import reverse


PUBLIC_PATH_PREFIXES = (
    '/login/',
    '/logout/',
    '/admin/login/',
    '/static/',
    '/favicon',
    '/t/o/',         # email open tracking pixel
    '/t/c/',         # email click tracking redirect
    '/u/',           # unsubscribe — the recipient is never logged in
    '/meet/',        # public booking pages
    '/api/sync/',    # local→prod sync (token-authed)
)

# Callers (non-admin/non-manager) can ONLY access these prefixes
CALLER_ALLOWED_PREFIXES = (
    '/calling/',
    '/route/',
    '/logout/',
    '/static/',
    '/media/',
    '/favicon',
    '/notifications/',
    '/mentions/',
    '/calendar/',
    '/t/',
    '/meet/',
)

# Email marketers see the lead list and send mail — nothing else.
# Exact paths (regex) so SMTP accounts, template editing and suppressions stay admin-only.
EMAIL_MARKETER_ALLOWED = [re.compile(p) for p in (
    r'^/email/dashboard/$',
    r'^/data/$',
    r'^/data/bulk/$',
    r'^/quick-add/$',
    r'^/lead/\d+/$',
    r'^/lead/\d+/edit/$',
    r'^/lead/\d+/update/$',
    r'^/lead/\d+/enrich/$',
    r'^/leads/\d+/activity/$',
    r'^/leads/\d+/follow-up/$',
    r'^/email/integrations/',
    r'^/email/ai/(draft|subjects|rewrite|review|preflight|opening)/$',
    r'^/email/history/\d+/redraft/$',
    r'^/email/reports/weekly/(refresh/)?$',
    r'^/email/test/send/$',
    r'^/email/history/\d+/status/$',
    r'^/email/history/live/$',
    r'^/email/history/export/$',
    r'^/email/history/bounces/$',
    r'^/email/settings/$',
    r'^/email/help/$',
    r'^/email/analyze/$',
    r'^/email/search/$',
    r'^/email/assistant/',
    r'^/email/accounts/$',
    r'^/email/accounts/new/$',
    r'^/email/accounts/\d+/$',
    r'^/email/accounts/\d+/delete/$',
    r'^/email/accounts/\d+/test/$',
    r'^/email/compose/$',
    r'^/email/compose/bulk/$',
    r'^/email/send/$',
    r'^/email/send/bulk/$',
    r'^/email/verify/(status/)?$',
    r'^/email/campaigns/$',
    r'^/email/campaigns/progress/$',
    r'^/email/campaigns/\d+/$',
    r'^/email/campaigns/\d+/export/$',
    r'^/email/campaigns/\d+/follow-up/$',
    r'^/email/campaigns/compare/$',
    r'^/email/campaigns/\d+/(cancel|pause|resume|rename)/$',
    r'^/email/campaigns/live/$',
    r'^/email/campaigns/\d+/ai/(template/)?$',
    r'^/email/autopilot/(save/|resume/|plan/)?$',
    r'^/email/autopilot/plans/\d+/(approve|skip)/$',
    r'^/email/history/$',
    r'^/email/history/\d+/$',
    r'^/email/\d+/tracking/$',
    r'^/email/templates/$',
    r'^/email/templates/new/$',
    r'^/email/templates/\d+/$',
    r'^/email/templates/\d+/delete/$',
    r'^/email/templates/\d+/duplicate/$',
    r'^/email/templates/\d+/toggle/$',
    r'^/email/templates/\d+/preview/$',
    r'^/email/templates/restore-defaults/$',
    r'^/email/categories/organize/$',
    r'^/social/',
    r'^/route/$',
    r'^/logout/',
    r'^/static/',
    r'^/media/',
    r'^/favicon',
    r'^/notifications/',
)]

# Caller-only paths — admins should NOT land here (auto-redirect to admin dashboard)
CALLER_ONLY_PREFIXES = (
    '/calling/',
)


class LoginRequiredMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path

        # Public path? skip auth check
        if any(path.startswith(p) for p in PUBLIC_PATH_PREFIXES):
            return self.get_response(request)

        # Not authenticated? Send to login
        if not request.user.is_authenticated:
            return redirect(f"{reverse('login')}?next={path}")

        user = request.user
        profile = getattr(user, 'caller_profile', None)
        role = profile.role if profile else ('admin' if user.is_superuser else 'caller')
        is_admin = user.is_superuser or role == 'admin'
        is_manager = role == 'manager'
        is_caller = (role == 'caller' and not user.is_superuser)
        is_email_marketer = (role == 'email_marketer' and not user.is_superuser)

        # === Admin / Manager hitting caller-only routes ===
        # Don't redirect — let them view (admins can supervise) — but no auto-bounce
        # EXCEPTION: hitting bare /calling/ — show admin dashboard instead so they
        # don't see the caller workspace by mistake when navigating.
        # Manager can still view caller workspace.
        if is_admin and path == '/calling/':
            return redirect('dashboard')

        # === Email marketer: lead list + sending only ===
        if is_email_marketer:
            if not profile.is_active:
                logout(request)
                return redirect('login')
            if not any(p.match(path) for p in EMAIL_MARKETER_ALLOWED):
                return redirect('email_dashboard')
            return self.get_response(request)

        # === Caller hitting admin routes ===
        if is_caller:
            if not any(path.startswith(p) for p in CALLER_ALLOWED_PREFIXES):
                return redirect('caller_dashboard')

        return self.get_response(request)
