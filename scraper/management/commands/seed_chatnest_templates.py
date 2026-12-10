"""Load the TheChatNest email + social templates and the 5-touch drip sequence.

Safe to run again: templates are matched by name and updated in place, and
the sequence is only created if it does not exist yet.
"""
from django.core.management.base import BaseCommand

from scraper.chatnest_templates import (
    EMAIL_TEMPLATES, SOCIAL_TEMPLATES, SEQUENCE_NAME, SEQUENCE_STEPS, _shell,
)
from scraper.models import EmailSequence, EmailTemplate, SequenceStep, SocialTemplate


class Command(BaseCommand):
    help = 'Create or refresh the TheChatNest outreach templates and drip sequence.'

    def handle(self, *args, **opts):
        made = updated = 0
        for name, desc, subject, preheader, body in EMAIL_TEMPLATES:
            _, created = EmailTemplate.objects.update_or_create(
                name=name,
                defaults={'description': desc, 'subject': subject,
                          'body_html': _shell(body, preheader), 'is_active': True},
            )
            made += created
            updated += not created

        s_made = s_updated = 0
        for name, platform, body in SOCIAL_TEMPLATES:
            _, created = SocialTemplate.objects.update_or_create(
                name=name, defaults={'platform': platform, 'body': body, 'is_active': True},
            )
            s_made += created
            s_updated += not created

        seq_note = 'already exists, left as is'
        if not EmailSequence.objects.filter(name=SEQUENCE_NAME).exists():
            seq = EmailSequence.objects.create(
                name=SEQUENCE_NAME,
                description='Intro → price comparison → AI features → demo invite → last note, over 14 days. '
                            'Stops when the lead replies or is marked converted / rejected.',
            )
            for order, (tpl_name, days) in enumerate(SEQUENCE_STEPS, start=1):
                SequenceStep.objects.create(sequence=seq, order=order, days_after_previous=days,
                                            template=EmailTemplate.objects.get(name=tpl_name))
            seq_note = f'created with {len(SEQUENCE_STEPS)} steps'

        self.stdout.write(self.style.SUCCESS(
            f'Email templates: {made} new, {updated} refreshed. '
            f'Social templates: {s_made} new, {s_updated} refreshed. '
            f'Sequence "{SEQUENCE_NAME}": {seq_note}.'))
