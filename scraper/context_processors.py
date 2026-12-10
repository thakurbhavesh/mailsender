"""Template context shared across every page."""
from django.conf import settings


def feature_flags(request):
    """Expose deployment capabilities to templates.

    Scraping needs a local Chrome binary, so it only runs where one exists —
    the operator's own machine, not the VPS.
    """
    return {
        'SCRAPING_ENABLED': getattr(settings, 'SCRAPING_ENABLED', True),
    }


def user_role(request):
    """Expose whether the viewer is an email marketer, so the sidebar can shrink to their two pages."""
    user = getattr(request, 'user', None)
    profile = getattr(user, 'caller_profile', None) if user and user.is_authenticated else None
    return {
        'IS_EMAIL_MARKETER': bool(profile and profile.role == 'email_marketer' and not user.is_superuser),
    }
