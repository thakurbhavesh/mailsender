"""Email Marketer role: what they can reach, templates, mail-status tabs, category groups."""
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from .ai_service import rule_group
from .models import (
    CallerProfile, CategoryGroup, EmailLog, EmailSequence, EmailTemplate, Place, ScrapeJob, SequenceStep,
)


@override_settings(ALLOWED_HOSTS=['testserver'])
class EmailMarketerTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('mkt', password='x')
        CallerProfile.objects.create(user=self.user, role='email_marketer')
        self.client.force_login(self.user)
        job = ScrapeJob.objects.create(search_term='test')
        self.fresh = Place.objects.create(job=job, name='Fresh Co', unique_key='fresh', email='a@fresh.test', category='Software company')
        self.mailed = Place.objects.create(job=job, name='Mailed Co', unique_key='mailed', email='b@mailed.test', category='College')
        EmailLog.objects.create(place=self.mailed, to_email=self.mailed.email, subject='s', body_html='b',
                                status='sent', sent_at=timezone.now())

    def test_only_email_pages_are_reachable(self):
        for path in ['/email/dashboard/', '/email/dashboard/?range=today', '/email/dashboard/?range=custom&from=2026-01-01&to=2026-02-01', '/email/compose/bulk/', '/email/history/', '/email/templates/', '/email/templates/new/']:
            self.assertEqual(self.client.get(path).status_code, 200, path)
        for path in ['/', '/data/', '/email/accounts/', '/admin-panel/calling/members/', '/export/csv/']:
            r = self.client.get(path)
            self.assertEqual((r.status_code, r['Location']), (302, '/email/dashboard/'), path)

    def test_new_tab_hides_already_mailed(self):
        html = self.client.get('/email/compose/bulk/').content.decode()
        self.assertIn('Fresh Co', html)
        self.assertNotIn('Mailed Co', html)
        html = self.client.get('/email/compose/bulk/?mailed=mailed').content.decode()
        self.assertIn('Mailed Co', html)
        self.assertNotIn('Fresh Co', html)

    def test_group_filter(self):
        CategoryGroup.objects.create(raw='College', group='Education')
        html = self.client.get('/email/compose/bulk/?mailed=all&cat=g:Education').content.decode()
        self.assertIn('Mailed Co', html)
        self.assertNotIn('Fresh Co', html)

    def test_marketer_can_add_and_delete_template(self):
        self.client.post('/email/templates/new/', {'name': 'Mine', 'subject': 'Hi', 'body_html': '<p>x</p>',
                                                    'is_active': 'on'})
        tpl = EmailTemplate.objects.get(name='Mine')
        self.client.post(f'/email/templates/{tpl.id}/delete/')
        self.assertFalse(EmailTemplate.objects.filter(id=tpl.id).exists())

    def test_template_used_by_sequence_is_not_deleted(self):
        tpl = EmailTemplate.objects.create(name='Drip', subject='s', body_html='b')
        seq = EmailSequence.objects.create(name='Seq')
        SequenceStep.objects.create(sequence=seq, template=tpl, order=1)
        self.client.post(f'/email/templates/{tpl.id}/delete/')
        self.assertTrue(EmailTemplate.objects.filter(id=tpl.id).exists())
        self.assertTrue(SequenceStep.objects.filter(template=tpl).exists())

    def test_keyword_rules(self):
        self.assertEqual(rule_group('Computer training school'), 'Education')
        self.assertEqual(rule_group('Computer store'), 'Retail')
        self.assertEqual(rule_group('Chinese restaurant'), 'Food & Hospitality')
        self.assertEqual(rule_group('Software company'), 'Software & IT')
        self.assertEqual(rule_group('2\n'), 'Other')

    def test_duplicate_and_toggle_template(self):
        tpl = EmailTemplate.objects.create(name='Base', subject='s', body_html='b', is_active=True)
        self.client.post(f'/email/templates/{tpl.id}/duplicate/')
        copy = EmailTemplate.objects.get(name='Base (copy)')
        self.assertFalse(copy.is_active)
        self.client.post(f'/email/templates/{tpl.id}/toggle/')
        tpl.refresh_from_db()
        self.assertFalse(tpl.is_active)

    def test_social_and_history_pages(self):
        self.assertEqual(self.client.get('/social/?per_page=10').status_code, 200)
        html = self.client.get('/email/history/?status=opened').content.decode()
        self.assertNotIn('b@mailed.test', html)          # sent but never opened
        EmailLog.objects.update(opened_count=1)
        html = self.client.get('/email/history/?status=opened').content.decode()
        self.assertIn('b@mailed.test', html)

    def test_dashboard_counts_todays_send(self):
        r = self.client.get('/email/dashboard/?range=today')
        self.assertEqual(r.context['cur']['sent'], 1)
        self.assertEqual(sum(p['sent'] for p in r.context['series']), 1)
        self.assertEqual(len(r.context['series']), 24)        # hourly buckets for one day
        self.assertEqual(self.client.get('/route/')['Location'], '/email/dashboard/')

    def test_short_name_and_city(self):
        from .models import lead_city, lead_short_name
        self.assertEqual(lead_short_name('Appslure WebSolutions | Mobile App Development Company in Delhi'), 'Appslure WebSolutions')
        self.assertEqual(lead_short_name('Binarysoft Technologies (We bring IT)'), 'Binarysoft Technologies')
        self.assertEqual(lead_short_name('Design-Pods'), 'Design-Pods')            # hyphen inside a word is kept
        self.assertEqual(lead_city('Sector 12, Gurugram, Haryana 122001'), 'Gurugram')
        self.assertEqual(lead_city('Civil Lines, Lucknow, Uttar Pradesh 226001, India'), 'Lucknow')
        self.assertEqual(lead_city(''), '')

    def test_chatnest_seed_is_idempotent(self):
        from django.core.management import call_command
        call_command('seed_chatnest_templates', verbosity=0)
        call_command('seed_chatnest_templates', verbosity=0)
        self.assertEqual(EmailTemplate.objects.filter(name__startswith='CN').count(), 11)
        self.assertEqual(EmailSequence.objects.filter(name__startswith='TheChatNest').count(), 1)
        tpl = EmailTemplate.objects.get(name='CN 1 · Intro — Software & IT')
        subject, body = tpl.render(self.fresh)
        self.assertEqual(subject, 'Where do your API keys end up, Fresh Co?')
        self.assertNotIn('{{', body)
