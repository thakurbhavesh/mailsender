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
        for path in ['/', '/clear-data/', '/ai/settings/', '/admin-panel/calling/members/', '/export/csv/']:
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
        self.assertEqual(EmailTemplate.objects.filter(name__startswith='CN').count(), 18)
        self.assertEqual(EmailSequence.objects.filter(name__startswith='TheChatNest').count(), 1)
        tpl = EmailTemplate.objects.get(name='CN 1 · Intro — Software & IT')
        subject, body = tpl.render(self.fresh)
        self.assertEqual(subject, 'Where do your API keys end up, Fresh Co?')
        self.assertNotIn('{{', body)


from unittest import mock


@override_settings(ALLOWED_HOSTS=['testserver'])
class MarketerToolsTests(TestCase):
    def setUp(self):
        from .models import EmailAccount
        self.user = User.objects.create_user('mkt2', password='oldpass123', email='me@example.com')
        CallerProfile.objects.create(user=self.user, role='email_marketer')
        self.client.force_login(self.user)
        self.acc = EmailAccount.objects.create(name='Sales', email='sales@example.com', app_password='x' * 16, is_default=True)
        self.tpl = EmailTemplate.objects.create(name='T', subject='Hi {{short_name}}', body_html='<a href="https://thechatnest.com">Go</a>')
        job = ScrapeJob.objects.create(search_term='t')
        self.lead = Place.objects.create(job=job, name='Acme | Best in Delhi', unique_key='acme', email='a@acme.test')

    def test_new_pages_open(self):
        for path in ['/email/integrations/', '/email/settings/', '/email/help/', '/email/search/?q=acme',
                     '/email/accounts/new/', f'/email/accounts/{self.acc.id}/']:
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertEqual(self.client.get('/email/accounts/')['Location'], '/email/integrations/')

    @mock.patch('scraper.email_service._send_via_smtp', return_value=(True, '', False))
    def test_send_test_is_tracked_but_not_counted(self, smtp):
        r = self.client.post('/email/test/send/', {'to_email': 'me@example.com', 'template_id': self.tpl.id,
                                                    'place_id': self.lead.id}).json()
        self.assertTrue(r['ok'], r)
        log = EmailLog.objects.get(id=r['log_id'])
        self.assertTrue(log.is_test)
        self.assertEqual(log.subject, 'Hi Acme')
        sent_html = smtp.call_args[0][4]
        self.assertIn('/t/o/', sent_html)                    # open pixel
        self.assertIn('/t/c/', sent_html)                    # click-tracked link
        self.client.get(f'/t/o/{log.open_token}.gif')
        self.client.get(f'/t/c/{log.open_token}/?u=https%3A%2F%2Fthechatnest.com')
        st = self.client.get(f'/email/history/{log.id}/status/').json()
        self.assertEqual((st['opened'], st['clicked']), (1, 1))
        dash = self.client.get('/email/dashboard/?range=today')
        self.assertEqual(dash.context['cur']['sent'], 0)      # tests stay out of campaign stats
        self.tpl.refresh_from_db()
        self.assertEqual(self.tpl.times_used, 0)

    def test_test_unsubscribe_does_not_block_own_inbox(self):
        from .models import Suppression
        log = EmailLog.objects.create(to_email='me@example.com', subject='s', body_html='b', status='sent', is_test=True)
        self.client.post(f'/u/{log.ensure_token()}/')
        self.assertFalse(Suppression.blocks('me@example.com'))

    def test_ai_settings_save_keeps_keys(self):
        self.client.post('/email/integrations/ai/save/', {'api_key': 'AIza-test', 'groq_api_key': 'gsk-test',
                                                          'provider': 'groq', 'is_active': 'on', 'groq_model': 'llama-3.1-8b-instant'})
        self.client.post('/email/integrations/ai/save/', {'provider': 'groq', 'is_active': 'on'})   # blank keys = keep
        from .models import GeminiSetting
        s = GeminiSetting.get()
        self.assertEqual((s.api_key, s.groq_api_key, s.provider, s.groq_model), ('AIza-test', 'gsk-test', 'groq', 'llama-3.1-8b-instant'))

    @mock.patch('scraper.ai_service._call_groq', return_value=('OK', 1, 1, 2))
    @mock.patch('scraper.ai_service._call_gemini', side_effect=RuntimeError('404 retired'))
    def test_ai_falls_back_to_the_other_provider(self, gem, groq):
        from .models import GeminiSetting
        from .ai_service import _generate
        GeminiSetting.objects.update_or_create(id=1, defaults={'api_key': 'g', 'groq_api_key': 'q', 'provider': 'gemini', 'is_active': True})
        text, err, usage = _generate('hi', kind='test')
        self.assertEqual((text, err, usage['provider'], usage['fallback']), ('OK', None, 'groq', True))

    def test_password_change(self):
        self.client.post('/email/settings/', {'form': 'password', 'old': 'oldpass123', 'new1': 'newpass456', 'new2': 'newpass456'})
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('newpass456'))
        self.assertEqual(self.client.get('/email/settings/').status_code, 200)   # still logged in

    def test_data_explorer_and_quick_add(self):
        self.assertEqual(self.client.get('/data/?cat=c:Software').status_code, 200)
        self.assertEqual(self.client.get(f'/lead/{self.lead.id}/').status_code, 200)
        self.assertEqual(self.client.get(f'/leads/{self.lead.id}/activity/').status_code, 200)
        r = self.client.post('/quick-add/', {'name': 'New Biz', 'email': 'hi@newbiz.test', 'another': '1'})
        self.assertEqual(r['Location'], '/quick-add/')
        self.assertTrue(Place.objects.filter(name='New Biz').exists())
        # status changes work, deletes are refused for marketers
        self.client.post('/data/bulk/', {'ids': [self.lead.id], 'action': 'status:contacted'})
        self.lead.refresh_from_db()
        self.assertEqual(self.lead.lead_status, 'contacted')
        self.client.post('/data/bulk/', {'ids': [self.lead.id], 'action': 'delete'})
        self.assertTrue(Place.objects.filter(id=self.lead.id).exists())
        for path in ['/export/', '/export/csv/', '/clear-data/', '/enrich-all/']:
            self.assertEqual(self.client.get(path).status_code, 302, path)


@override_settings(ALLOWED_HOSTS=['testserver'])
class LeadFilterTests(TestCase):
    def setUp(self):
        from .models import EmailAccount
        self.user = User.objects.create_user('mkt3', password='x')
        CallerProfile.objects.create(user=self.user, role='email_marketer')
        self.client.force_login(self.user)
        self.acc = EmailAccount.objects.create(name='S', email='s@example.com', app_password='x' * 16, is_default=True, daily_limit=2)
        self.tpl = EmailTemplate.objects.create(name='T', subject='s', body_html='b')
        job = ScrapeJob.objects.create(search_term='t')
        mk = lambda key, **kw: Place.objects.create(job=job, unique_key=key, **kw)
        self.luck = mk('a', name='Lucknow Soft', email='a@x.test', address='Hazratganj, Lucknow, Uttar Pradesh 226001', rating='4.7', reviews_count=120, phone='1')
        self.varanasi = mk('b', name='Varanasi Edu', email='b@x.test', address='Sigra, Varanasi, Uttar Pradesh 221010', rating='3.9', reviews_count=5)
        self.pune = mk('c', name='Pune Apps', email='c@x.test', address='Baner, Pune, Maharashtra 411045', rating='4.5', reviews_count=60)
        self.dup = mk('d', name='Lucknow Soft (copy)', email='a@x.test', address='Hazratganj, Lucknow, Uttar Pradesh 226001')

    def names(self, qs):
        r = self.client.get('/email/compose/bulk/' + qs)
        return {p.name for p in r.context['page'].object_list}

    def test_location_is_parsed_on_save(self):
        self.assertEqual((self.luck.city, self.luck.state), ('Lucknow', 'Uttar Pradesh'))
        self.assertEqual((self.pune.city, self.pune.state), ('Pune', 'Maharashtra'))

    def test_filters(self):
        self.assertEqual(self.names('?state=Uttar+Pradesh'), {'Lucknow Soft', 'Varanasi Edu'})
        self.assertEqual(self.names('?city=Pune'), {'Pune Apps'})
        self.assertEqual(self.names('?rating=4.5'), {'Lucknow Soft', 'Pune Apps'})
        self.assertEqual(self.names('?reviews=100'), {'Lucknow Soft'})
        self.assertEqual(self.names('?has_phone=1'), {'Lucknow Soft'})

    def test_duplicate_emails_listed_once_unless_asked(self):
        self.assertEqual(len(self.names('')), 3)
        self.assertIn('Lucknow Soft (copy)', self.names('?dupes=1'))

    def test_mailed_is_by_address(self):
        EmailLog.objects.create(place=self.dup, to_email='a@x.test', subject='s', body_html='b', status='sent', sent_at=timezone.now())
        self.assertNotIn('Lucknow Soft', self.names(''))            # same address mailed via the duplicate row

    @mock.patch('scraper.email_service.start_campaign')
    def test_send_all_matching_creates_a_deduped_campaign(self, start):
        from .models import Campaign
        self.client.post('/email/send/bulk/', {'template_id': self.tpl.id, 'account_id': self.acc.id, 'campaign_name': 'UP push',
                                               'all_matching': '1', 'filters': 'state=Uttar+Pradesh&dupes=1'})
        c = Campaign.objects.get(name='UP push')
        self.assertEqual(set(Place.objects.filter(id__in=c.place_ids).values_list('email', flat=True)), {'a@x.test', 'b@x.test'})
        self.assertIn('Uttar Pradesh', c.audience)
        start.assert_called_once()

    @mock.patch('scraper.email_service.start_campaign')
    def test_schedule_for_later(self, start):
        from .models import Campaign
        self.client.post('/email/send/bulk/', {'template_id': self.tpl.id, 'account_id': self.acc.id, 'schedule': 'later',
                                               'scheduled_for': (timezone.localtime() + timezone.timedelta(days=1)).strftime('%Y-%m-%dT%H:%M'),
                                               'place_ids': [self.pune.id]})
        c = Campaign.objects.get()
        self.assertEqual(c.status, 'scheduled')
        start.assert_not_called()

    @mock.patch('scraper.email_service.time.sleep')
    @mock.patch('scraper.email_service._send_via_smtp', return_value=(True, '', False))
    def test_campaign_pauses_at_daily_limit_and_resumes_next_day(self, smtp, _sleep):
        from .models import Campaign
        from .email_service import run_campaign, process_campaigns
        ids = [self.luck.id, self.varanasi.id, self.pune.id]
        c = Campaign.objects.create(name='c', template=self.tpl, account=self.acc, place_ids=ids, throttle=1, status='sending')
        run_campaign(c.id)                                              # daily_limit=2
        c.refresh_from_db()
        self.assertEqual((c.status, EmailLog.objects.filter(campaign=c).count()), ('paused', 2))
        self.acc.refresh_from_db()
        self.acc.last_reset = timezone.localdate() - timezone.timedelta(days=1)     # a new day in IST
        self.acc.save()
        process_campaigns()
        c.refresh_from_db()
        self.assertEqual((c.status, EmailLog.objects.filter(campaign=c).count()), ('sent', 3))
        self.assertEqual(smtp.call_count, 3)                            # nobody mailed twice

    def test_cancel(self):
        from .models import Campaign
        c = Campaign.objects.create(name='c', template=self.tpl, account=self.acc, place_ids=[self.pune.id], status='scheduled',
                                    scheduled_for=timezone.now() + timezone.timedelta(days=1))
        self.client.post(f'/email/campaigns/{c.id}/cancel/')
        c.refresh_from_db()
        self.assertEqual(c.status, 'cancelled')


@override_settings(ALLOWED_HOSTS=['testserver'])
class AssistantTests(TestCase):
    def setUp(self):
        from .models import EmailAccount, CategoryGroup
        self.user = User.objects.create_user('mkt4', password='x', email='me@example.com')
        CallerProfile.objects.create(user=self.user, role='email_marketer')
        self.client.force_login(self.user)
        EmailAccount.objects.create(name='S', email='s@example.com', app_password='x' * 16, is_default=True)
        self.tpl = EmailTemplate.objects.create(name='CN 1 · Intro — Software & IT', subject='s', body_html='b')
        CategoryGroup.objects.create(raw='Software company', group='Software & IT')
        job = ScrapeJob.objects.create(search_term='t')
        for i in range(3):
            Place.objects.create(job=job, unique_key=f'l{i}', name=f'Lucknow Soft {i}', email=f'l{i}@x.test', category='Software company',
                                 address='Hazratganj, Lucknow, Uttar Pradesh 226001', lead_score=90 - i)
        Place.objects.create(job=job, unique_key='p', name='Pune Soft', email='p@x.test', category='Software company',
                             address='Baner, Pune, Maharashtra 411045')

    def say(self, **payload):
        import json as _j
        return self.client.post('/email/assistant/', _j.dumps(payload), content_type='application/json').json()

    def test_step_by_step_with_buttons(self):
        r = self.say(action='start')
        self.assertIn('category', r['messages'][0])
        r = self.say(state=r['state'], set={'category': 'g:Software & IT'})
        self.assertIn('state', r['messages'][0])
        self.assertTrue(any('Uttar Pradesh' in c['label'] for c in r['chips']))
        r = self.say(state=r['state'], set={'state': 'Uttar Pradesh'})
        self.assertTrue(any(c['label'].startswith('Lucknow') for c in r['chips']))
        r = self.say(state=r['state'], set={'city': 'Lucknow'})
        self.assertIn('3', r['messages'][0])
        r = self.say(state=r['state'], set={'count': 2})
        self.assertTrue(r['chips'][0]['label'].startswith('★'))          # recommended template for the category
        r = self.say(state=r['state'], set={'template_id': self.tpl.id})
        self.assertIsNotNone(r['card'])
        self.assertEqual(EmailLog.objects.count(), 0)                    # nothing sent without the button
        from .models import Campaign
        with mock.patch('scraper.email_service.start_campaign'):
            r = self.say(state=r['state'], action='send')
        ids = Campaign.objects.get().place_ids
        self.assertEqual(list(Place.objects.filter(id__in=ids).values_list('name', flat=True).order_by('name')),
                         ['Lucknow Soft 0', 'Lucknow Soft 1'])                 # best score first, only 2
        self.assertTrue(r['done'])

    @mock.patch('scraper.assistant._extract_ai', return_value=None)
    def test_one_sentence_fills_everything_it_can(self, _ai):
        r = self.say(message='Lucknow ki software companies ko 2 mail bhejo')
        self.assertEqual((r['state'].get('category'), r['state'].get('city'), r['state'].get('state'), r['state'].get('count')),
                         ('g:Software & IT', 'Lucknow', 'Uttar Pradesh', 2))
        self.assertIn('template', r['messages'][0])                      # only the missing question is asked

    def test_tampered_state_cannot_send_without_template(self):
        from .models import Campaign
        self.say(state={'category': 'g:Software & IT', 'state': '*', 'city': '*', 'count': 'all', 'template_id': 99999}, action='send')
        self.assertFalse(Campaign.objects.exists())

    def test_stats(self):
        r = self.say(action='stats')
        self.assertIn('Today', r['messages'][0])

    def test_suggest_best_segment(self):
        r = self.say(action='suggest')
        self.assertIn('Lucknow', ' '.join(r['messages']))
        self.assertEqual(r['chips'][0]['set'], {'category': 'g:Software & IT', 'state': 'Uttar Pradesh', 'city': 'Lucknow'})

    @mock.patch('scraper.assistant._extract_ai', return_value=None)
    @mock.patch('scraper.ai_service._generate', return_value=('Target **Software & IT** in Lucknow first.', None, {}))
    def test_free_question_is_answered_by_ai(self, gen, _ai):
        r = self.say(message='which segment converts better for chat software?')
        self.assertIn('Software & IT', r['messages'][0])

    @mock.patch('scraper.ai_service._generate', return_value=('SUBJECT: Hello {{short_name}}\nBODY:\n<p>Hi</p>', None, {'provider': 'gemini'}))
    def test_ai_write_creates_and_selects_a_template(self, gen):
        st = {'category': 'g:Software & IT', 'state': 'Uttar Pradesh', 'city': 'Lucknow', 'count': 2, 'active': True}
        r = self.say(state=st, action='ai_write')
        tpl = EmailTemplate.objects.get(id=r['state']['template_id'])
        self.assertTrue(tpl.name.startswith('AI · Software & IT · Lucknow'))
        self.assertIsNotNone(r['card'])                                   # straight to the summary

    @mock.patch('scraper.assistant._extract_ai', return_value={'intent': 'question', 'category': 'Software & IT'})
    @mock.patch('scraper.assistant._answer', return_value='Try a short, specific subject.')
    def test_question_mid_campaign_is_answered_not_treated_as_a_step(self, ans, _ai):
        r = self.say(state={'active': True}, message='what subject line works for IT companies?')
        self.assertEqual(r['messages'][0], 'Try a short, specific subject.')

    @mock.patch('scraper.assistant._extract_ai', return_value={'intent': 'question', 'city': 'Lucknow'})
    def test_bare_answer_mid_campaign_still_fills_the_step_without_ai_intent(self, _ai):
        _ai.return_value = None
        r = self.say(state={'active': True, 'category': 'g:Software & IT'}, message='Lucknow')
        self.assertEqual(r['state'].get('city'), 'Lucknow')


@override_settings(ALLOWED_HOSTS=['testserver'])
class StudioAndTimeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('mkt5', password='x')
        CallerProfile.objects.create(user=self.user, role='email_marketer')
        self.client.force_login(self.user)

    def test_review_runs_without_ai(self):
        with mock.patch('scraper.ai_service._generate', return_value=(None, 'down', None)):
            r = self.client.post('/email/ai/review/', {'subject': 'FREE!!! ACT NOW', 'body': '<p>Click here</p>'}).json()
        self.assertLess(r['score'], 60)
        self.assertTrue(any('Spam trigger' in c['text'] for c in r['checks']))

    @mock.patch('scraper.ai_service._generate', return_value=('["Quick idea for {{short_name}}", "A calmer team chat", "x", "y", "z"]', None, {}))
    def test_subject_ideas(self, _g):
        r = self.client.post('/email/ai/subjects/', {'subject': '', 'body': '<p>hi</p>'}).json()
        self.assertEqual(len(r['ideas']), 5)

    @mock.patch('scraper.ai_service._generate', return_value=('```html\n<p>Shorter {{short_name}}</p>\n```', None, {}))
    def test_rewrite_strips_fences_and_keeps_fields(self, _g):
        r = self.client.post('/email/ai/rewrite/', {'body': '<p>Long text {{short_name}}</p>', 'mode': 'shorter'}).json()
        self.assertEqual(r['body'], '<p>Shorter {{short_name}}</p>')

    def test_quota_day_is_ist(self):
        from .models import EmailAccount
        a = EmailAccount.objects.create(name='S', email='q@example.com', app_password='x' * 16, sent_today=5)
        a.last_reset = timezone.localdate()
        a.save()
        a.reset_quota_if_needed()
        self.assertEqual(a.sent_today, 5)                               # same IST day: no reset


@override_settings(ALLOWED_HOSTS=['testserver'])
class SocialPanelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('mkt6', password='x')
        CallerProfile.objects.create(user=self.user, role='email_marketer')
        self.client.force_login(self.user)
        job = ScrapeJob.objects.create(search_term='t')
        self.p = Place.objects.create(job=job, unique_key='s1', name='Acme Soft | Best IT', email='a@acme.test', phone='9876543210',
                                      linkedin='https://linkedin.com/company/acme', address='Gomti Nagar, Lucknow, Uttar Pradesh 226010')
        EmailLog.objects.create(place=self.p, to_email='a@acme.test', subject='Hi', body_html='b', status='sent',
                                sent_at=timezone.now(), opened_count=2, clicked_count=1)

    def test_panel_includes_email_activity_and_profiles(self):
        d = self.client.get(f'/social/{self.p.id}/panel/').json()
        self.assertEqual((d['lead']['short_name'], d['lead']['city']), ('Acme Soft', 'Lucknow'))
        self.assertEqual((d['email']['sent'], d['email']['opened'], d['email']['clicked']), (1, 1, 1))
        self.assertEqual({p['key'] for p in d['profiles']}, {'linkedin', 'whatsapp'})

    @mock.patch('scraper.ai_service._generate', return_value=('"Hi Acme Soft team, quick question about team chat?"', None, {'provider': 'groq'}))
    def test_ai_message(self, _g):
        d = self.client.post(f'/social/{self.p.id}/ai-message/', {'platform': 'linkedin'}).json()
        self.assertEqual((d['ok'], d['provider']), (True, 'groq'))
        self.assertFalse(d['text'].startswith('"'))

    def test_whatsapp_numbers(self):
        mk = lambda ph: Place(phone=ph).whatsapp_link()
        self.assertTrue(mk('092054 71661').startswith('https://wa.me/919205471661'))
        self.assertTrue(mk('+91 98765 43210').startswith('https://wa.me/919876543210'))
        self.assertTrue(mk('98765 43210').startswith('https://wa.me/919876543210'))
        self.assertEqual(mk('Get directions to AVJ Training'), '')
        self.assertEqual(mk('0522 2345'), '')


@override_settings(ALLOWED_HOSTS=['testserver'])
class AssistantExtraTests(TestCase):
    def setUp(self):
        from .models import CategoryGroup
        self.user = User.objects.create_user('mkt7', password='x')
        CallerProfile.objects.create(user=self.user, role='email_marketer')
        self.client.force_login(self.user)
        CategoryGroup.objects.create(raw='Software company', group='Software & IT')
        job = ScrapeJob.objects.create(search_term='t')
        Place.objects.create(job=job, unique_key='z', name='Zed Soft', email='z@zed.test', category='Software company',
                             address='Baner, Pune, Maharashtra 411045')
        for i in range(12):
            EmailTemplate.objects.create(name=f'T{i:02d}', subject='s', body_html='b')

    def say(self, **payload):
        import json as _j
        return self.client.post('/email/assistant/', _j.dumps(payload), content_type='application/json').json()

    def test_all_templates_listed(self):
        r = self.say(state={'category': 'g:Software & IT', 'state': '*', 'city': '*', 'active': True}, set={'count': 1})
        names = {c['label'].removeprefix('★ ') for c in r['chips']}
        self.assertTrue(all(f'T{i:02d}' in names for i in range(12)))

    def test_chat_history_is_private(self):
        import json as _j
        cid = self.client.post('/email/assistant/chats/save/', _j.dumps({'title': 'Pune IT', 'log': [{'t': 'me', 'text': 'hi'}], 'state': {}}),
                               content_type='application/json').json()['id']
        self.assertEqual(self.client.get('/email/assistant/chats/').json()['chats'][0]['title'], 'Pune IT')
        other = User.objects.create_user('other', password='x')
        CallerProfile.objects.create(user=other, role='email_marketer')
        self.client.force_login(other)
        self.assertEqual(self.client.get(f'/email/assistant/chats/{cid}/').status_code, 404)
        self.assertEqual(self.client.get('/email/assistant/chats/').json()['chats'], [])

    @mock.patch('scraper.assistant._fetch_text', return_value=('Acme CRM', 'CRM for sales teams', 'We help sales teams close deals.'))
    @mock.patch('scraper.ai_service._generate', return_value=('{"company": "Acme CRM", "what_they_sell": "A CRM", "ideal_customers": ["IT services firms"], '
                                                              '"decision_makers": ["CTO"], "pain_points": ["lost leads"], "value_props": ["simple"], '
                                                              '"approach": {"email": "Lead with time saved"}, "subject_lines": ["Close more deals"], '
                                                              '"opening_line": "Hi", "company_size": "20-200", "best_time": "Tue 10 AM", '
                                                              '"matching_categories": ["Software & IT", "Made Up"]}', None, {}))
    def test_analyze_domain(self, _g, _f):
        r = self.say(message='acme.example.com')
        self.assertEqual(r['card']['kind'], 'brief')
        self.assertEqual(r['card']['company'], 'Acme CRM')
        self.assertEqual(r['chips'][0]['set'], {'category': 'g:Software & IT'})     # invented categories dropped
        self.assertEqual(len([c for c in r['chips'] if 'set' in c]), 1)

    def test_private_hosts_are_refused(self):
        from .assistant import _public_host, _fetch_text
        self.assertFalse(_public_host('localhost'))
        self.assertFalse(_public_host('127.0.0.1'))
        self.assertIsNone(_fetch_text('http://127.0.0.1:8000/'))


HARD_DSN = (b"From: Mail Delivery Subsystem <mailer-daemon@googlemail.com>\r\nDate: Tue, 15 Dec 2026 06:14:00 +0000\r\n"
            b"Subject: Delivery Status Notification (Failure)\r\nX-Failed-Recipients: info@nope.test\r\nMIME-Version: 1.0\r\n"
            b"Content-Type: multipart/report; report-type=delivery-status; boundary=\"B\"\r\n\r\n--B\r\nContent-Type: text/plain\r\n\r\n"
            b"Address not found\r\nYour message wasn't delivered to info@nope.test because the address couldn't be found.\r\n\r\n"
            b"--B\r\nContent-Type: message/delivery-status\r\n\r\nReporting-MTA: dns; googlemail.com\r\n\r\n"
            b"Final-Recipient: rfc822; info@nope.test\r\nAction: failed\r\nStatus: 5.1.1\r\n"
            b"Diagnostic-Code: smtp; 550 5.1.1 The email account that you tried to reach does not exist.\r\n\r\n--B--\r\n")
SOFT_DSN = (b"From: Mail Delivery Subsystem <mailer-daemon@googlemail.com>\r\nDate: Tue, 15 Dec 2026 06:20:00 +0000\r\n"
            b"Subject: Delivery Status Notification (Delay)\r\nMIME-Version: 1.0\r\nContent-Type: text/plain\r\n\r\n"
            b"Delivery incomplete\r\nThere was a temporary problem delivering your message to info@slow.test. Gmail will retry.\r\n")


@override_settings(ALLOWED_HOSTS=['testserver'])
class BounceTests(TestCase):
    def setUp(self):
        from .models import EmailAccount
        self.acc = EmailAccount.objects.create(name='S', email='s@example.com', app_password='x' * 16)
        sent = timezone.make_aware(timezone.datetime(2026, 12, 15, 6, 0))
        self.hard = EmailLog.objects.create(account=self.acc, to_email='info@nope.test', subject='s', body_html='b', status='sent', sent_at=sent)
        self.soft = EmailLog.objects.create(account=self.acc, to_email='info@slow.test', subject='s', body_html='b', status='sent', sent_at=sent)

    def test_parse_hard_and_soft(self):
        from .email_bounces import parse_dsn
        _, items = parse_dsn(HARD_DSN)
        self.assertEqual(items[0][:2], ('info@nope.test', 'hard'))
        self.assertIn('does not exist', items[0][2])
        _, items = parse_dsn(SOFT_DSN)
        self.assertEqual(items[0][:2], ('info@slow.test', 'soft'))

    def test_apply_marks_failed_and_blocks_the_address(self):
        from .email_bounces import apply_bounce, parse_dsn
        from .models import Suppression
        for raw in (HARD_DSN, SOFT_DSN):
            when, items = parse_dsn(raw)
            for r, k, reason in items:
                apply_bounce(self.acc, r, k, reason, when)
        self.hard.refresh_from_db(); self.soft.refresh_from_db()
        self.assertEqual((self.hard.status, self.hard.bounced, self.hard.error_message), ('failed', True, 'Bounced: Address does not exist'))
        self.assertTrue(Suppression.blocks('info@nope.test'))
        self.assertEqual((self.soft.status, self.soft.bounced), ('sent', False))
        self.assertTrue(self.soft.bounce_reason.startswith('Delayed'))
        self.assertFalse(Suppression.blocks('info@slow.test'))
        when, items = parse_dsn(HARD_DSN)                                # running again changes nothing
        self.assertFalse(apply_bounce(self.acc, items[0][0], 'hard', items[0][2], when))

    def test_guessed_and_blocked_emails_stay_out_of_campaigns(self):
        from .models import Suppression
        user = User.objects.create_user('mkt8', password='x')
        CallerProfile.objects.create(user=user, role='email_marketer')
        self.client.force_login(user)
        job = ScrapeJob.objects.create(search_term='t')
        Place.objects.create(job=job, unique_key='g', name='Guessed Co', email='info@guess.test', email_guessed=True)
        Place.objects.create(job=job, unique_key='b', name='Bounced Co', email='x@bounced.test')
        Place.objects.create(job=job, unique_key='o', name='Good Co', email='hi@good.test')
        Suppression.add('x@bounced.test', reason='bounced')
        names = lambda qs: {p.name for p in self.client.get('/email/compose/bulk/' + qs).context['page'].object_list}
        self.assertEqual(names(''), {'Good Co'})
        self.assertEqual(names('?guessed=1'), {'Good Co', 'Guessed Co'})

    def test_platform_domains_are_never_guessed(self):
        from .enrichment import is_platform_domain
        self.assertTrue(is_platform_domain('instagram.com'))
        self.assertTrue(is_platform_domain('www.youtube.com'))
        self.assertFalse(is_platform_domain('acme.com'))


class EmailVerifyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('vm', password='x')
        CallerProfile.objects.create(user=self.user, role='email_marketer')
        self.client.force_login(self.user)
        job = ScrapeJob.objects.create(search_term='t')
        mk = lambda n, e: Place.objects.create(job=job, unique_key=n, name=n, email=e)
        self.good = mk('Good Co', 'owner@good.com')
        self.bad = mk('Bad Co', 'nobody@good.com')
        self.catch = mk('Catch Co', 'x@catch.com')
        self.dead = mk('Dead Co', 'a@dead-domain.com')
        self.typo = mk('Typo Co', 'broken@@mail')

    def _fake_probe(self, host, addrs, timeout=10):
        out = {}
        for a in addrs:
            if host == 'mx.catch.com':
                out[a] = (250, 'OK')
            else:
                out[a] = (250, 'OK') if a.startswith('owner@') else (550, '5.1.1 User unknown')
        return out

    def test_verify_classifies_and_hides_invalid(self):
        from . import email_verify as ev
        mx = {'good.com': ['mx.good.com'], 'catch.com': ['mx.catch.com'], 'dead-domain.com': []}
        with mock.patch.object(ev, 'mx_hosts', side_effect=lambda d, timeout=5: mx[d]), \
             mock.patch.object(ev, '_probe', side_effect=self._fake_probe):
            counts = ev.verify_places(Place.objects.all())
        st = {p.name: p.email_status for p in Place.objects.all()}
        self.assertEqual(st, {'Good Co': 'valid', 'Bad Co': 'invalid', 'Catch Co': 'risky',
                              'Dead Co': 'invalid', 'Typo Co': 'invalid'})
        self.assertEqual(counts, {'valid': 1, 'risky': 1, 'invalid': 3})
        from .email_views import filtered_leads, QueryDict
        names = {p.name for p in filtered_leads(QueryDict('mailed=all'))[0]}
        self.assertEqual(names, {'Good Co', 'Catch Co'})
        names = {p.name for p in filtered_leads(QueryDict('mailed=all&verify=valid'))[0]}
        self.assertEqual(names, {'Good Co'})

    def test_verify_view_starts_background_job(self):
        from . import email_verify as ev
        with mock.patch.object(ev, 'start_background', return_value=True) as sb:
            r = self.client.post('/email/verify/', {'filters': 'mailed=all&q=Co'})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(sorted(sb.call_args[0][0]), sorted(Place.objects.values_list('id', flat=True)))
        r = self.client.get('/email/verify/status/')
        self.assertIn('counts', r.json())

    def test_filtered_page_preselects_all_matching(self):
        r = self.client.get('/email/compose/bulk/?mailed=all&q=Co')
        self.assertContains(r, 'allMatching = true')
        self.assertContains(r, 'Verify matching emails')


class TrackingAccuracyTests(TestCase):
    def setUp(self):
        from datetime import timedelta
        self.old = timezone.now() - timedelta(hours=2)

    def _log(self, **kw):
        base = dict(to_email='p@x.test', subject='s', body_html='b', status='sent', open_token=kw.pop('tok'),
                    sent_at=self.old)
        base.update(kw)
        return EmailLog.objects.create(**base)

    def test_scanner_and_bounce_hits_are_not_counted(self):
        real = self._log(tok='real')
        fresh = self._log(tok='fresh', sent_at=timezone.now())
        bounced = self._log(tok='bnc', status='failed', bounced=True)
        for t in ('real', 'fresh', 'bnc'):
            self.client.get(f'/t/o/{t}.gif')
            self.client.get(f'/t/c/{t}/?u=https://thechatnest.com')
        real.refresh_from_db(); fresh.refresh_from_db(); bounced.refresh_from_db()
        self.assertEqual((real.opened_count, real.clicked_count, real.bot_hits), (1, 1, 0))
        self.assertEqual((fresh.opened_count, fresh.clicked_count, fresh.bot_hits), (0, 0, 2))
        self.assertEqual((bounced.opened_count, bounced.clicked_count, bounced.bot_hits), (0, 0, 2))

    def test_bounce_clears_earlier_opens(self):
        from .email_bounces import apply_bounce
        from .models import EmailAccount
        acc = EmailAccount.objects.create(name='S', email='s@example.com', app_password='x' * 16)
        log = self._log(tok='b2', account=acc, opened_count=2, opened_at=self.old)
        apply_bounce(acc, 'p@x.test', 'hard', '550 5.1.1 no such user', timezone.now())
        log.refresh_from_db()
        self.assertEqual((log.status, log.opened_count, log.bot_hits), ('failed', 0, 2))


class CampaignPageTests(TestCase):
    def setUp(self):
        from .models import Campaign, EmailAccount, Suppression
        self.user = User.objects.create_user('cmk', password='x')
        CallerProfile.objects.create(user=self.user, role='email_marketer')
        self.client.force_login(self.user)
        CategoryGroup.objects.create(raw='Cafe', group='Food & Hospitality', source='manual')
        job = ScrapeJob.objects.create(search_term='t')
        mk = lambda k, **kw: Place.objects.create(job=job, unique_key=k, name=k, category='Cafe', **kw)
        self.ok1, self.ok2 = mk('ok1', email='a@cafe.test'), mk('ok2', email='b@cafe.test')
        mk('guess', email='info@g.test', email_guessed=True)
        mk('dead', email='x@dead.test', email_status='invalid')
        mk('blocked', email='z@cafe.test')
        Suppression.objects.create(email='z@cafe.test', reason='bounced')
        self.acc = EmailAccount.objects.create(name='S', email='s@example.com', app_password='x' * 16)
        self.tpl = EmailTemplate.objects.create(name='T', subject='s', body_html='b')
        self.c = Campaign.objects.create(name='Cafes Dec', account=self.acc, template=self.tpl,
                                         place_ids=[self.ok1.id, self.ok2.id], status='sending')
        EmailLog.objects.create(campaign=self.c, place=self.ok1, to_email='a@cafe.test', subject='s',
                                body_html='b', status='sent', sent_at=timezone.now(), opened_count=1)

    def test_category_count_matches_list(self):
        r = self.client.get('/email/compose/bulk/?mailed=all&cat=g:Food+%26+Hospitality')
        self.assertContains(r, 'Food &amp; Hospitality (2)')
        self.assertEqual(r.context['all_count'], 2)

    def test_list_and_detail_pages(self):
        r = self.client.get('/email/campaigns/')
        self.assertContains(r, 'Cafes Dec')
        self.assertContains(r, '100.0%')         # 1 delivered, 1 opened
        r = self.client.get(f'/email/campaigns/{self.c.id}/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(dict((k, n) for k, _, n in r.context['tabs'])['pending'], 1)
        r = self.client.get(f'/email/campaigns/{self.c.id}/?show=pending')
        self.assertContains(r, 'b@cafe.test')
        self.assertEqual(self.client.get('/email/campaigns/progress/?ids=%d' % self.c.id).json()['campaigns'][0]['done'], 1)

    def test_pause_resume_cancel(self):
        from unittest import mock as m
        from .models import Campaign
        self.client.post(f'/email/campaigns/{self.c.id}/pause/')
        self.c.refresh_from_db()
        self.assertEqual(self.c.status, 'held')
        with m.patch('scraper.email_service.start_campaign') as sc:
            self.client.post(f'/email/campaigns/{self.c.id}/resume/')
        self.assertTrue(sc.called)
        self.assertEqual(Campaign.objects.get(id=self.c.id).status, 'paused')
        self.client.post(f'/email/campaigns/{self.c.id}/cancel/')
        self.assertEqual(Campaign.objects.get(id=self.c.id).status, 'cancelled')

    def test_held_campaign_is_not_sent(self):
        from .email_service import run_campaign
        from .models import Campaign
        Campaign.objects.filter(id=self.c.id).update(status='held')
        with mock.patch('scraper.email_service.send_one') as so:
            run_campaign(self.c.id)
        self.assertFalse(so.called)

    def test_recipient_filters_and_export(self):
        EmailLog.objects.create(campaign=self.c, place=self.ok2, to_email='b@cafe.test', to_name='Zed Cafe',
                                subject='s', body_html='b', status='failed', error_message='Bounced: Address does not exist',
                                sent_at=timezone.now())
        base = f'/email/campaigns/{self.c.id}/'
        r = self.client.get(base + '?show=unopened')
        self.assertEqual(r.context['page'].paginator.count, 0)
        r = self.client.get(base + '?show=failed&reason=Address+does+not+exist')
        self.assertEqual(r.context['page'].paginator.count, 1)
        r = self.client.get(base + '?q=zed')
        self.assertEqual([l.to_email for l in r.context['page'].object_list], ['b@cafe.test'])
        r = self.client.get(base + '?mail=free')
        self.assertEqual(r.context['page'].paginator.count, 0)
        r = self.client.get(base + 'export/?show=failed')
        body = r.content.decode('utf-8-sig')
        self.assertIn('b@cafe.test', body)
        self.assertNotIn('a@cafe.test', body)


class RepliesFollowupJunkCompareTests(TestCase):
    def setUp(self):
        from .models import Campaign, EmailAccount, SequenceEnrollment, EmailSequence
        self.user = User.objects.create_user('rf', password='x')
        CallerProfile.objects.create(user=self.user, role='email_marketer')
        self.client.force_login(self.user)
        job = ScrapeJob.objects.create(search_term='t')
        mk = lambda k, e, city='Pune': Place.objects.create(job=job, unique_key=k, name=k, email=e,
                                                             address=f'Main Road, {city}, Maharashtra 411001')
        self.p1, self.p2, self.p3 = mk('One', 'one@co.test'), mk('Two', 'two@gmail.com', 'Delhi'), mk('Three', 'three@co.test')
        self.acc = EmailAccount.objects.create(name='S', email='s@example.com', app_password='x' * 16)
        self.tpl = EmailTemplate.objects.create(name='Intro', subject='Hello there', body_html='b')
        self.tpl2 = EmailTemplate.objects.create(name='Follow-up nudge', subject='Quick follow-up', body_html='b2')
        self.c = Campaign.objects.create(name='Wave 1', account=self.acc, template=self.tpl, status='sent',
                                         place_ids=[self.p1.id, self.p2.id, self.p3.id])
        now = timezone.now()
        mklog = lambda p, **kw: EmailLog.objects.create(campaign=self.c, place=p, account=self.acc, to_email=p.email,
                                                         to_name=p.name, subject='Hello there', body_html='b',
                                                         status='sent', sent_at=now - timezone.timedelta(days=3), **kw)
        self.l1 = mklog(self.p1, message_id='<abc@example.com>')
        self.l2 = mklog(self.p2, opened_count=1, opened_at=now)
        self.l3 = mklog(self.p3)
        seq = EmailSequence.objects.create(name='Seq')
        self.enr = SequenceEnrollment.objects.create(sequence=seq, place=self.p1)

    def test_reply_matched_by_message_id_stops_sequence(self):
        from .email_replies import apply_reply
        log = apply_reply(self.acc, 'one@co.test', ['<abc@example.com>'], timezone.now(), 'Yes, call me tomorrow')
        self.assertEqual(log.id, self.l1.id)
        self.l1.refresh_from_db(); self.p1.refresh_from_db(); self.enr.refresh_from_db()
        self.assertIsNotNone(self.l1.replied_at)
        self.assertEqual((self.l1.reply_intent, self.p1.lead_status), ('interested', 'interested'))
        self.assertIn('demo', self.l1.reply_draft)
        self.assertEqual(self.enr.status, 'stopped')
        self.assertIsNone(apply_reply(self.acc, 'one@co.test', ['<abc@example.com>'], timezone.now(), 'again'))

    def test_auto_reply_detection_and_snippet(self):
        import email as em
        from .email_replies import _is_auto, _snippet
        self.assertTrue(_is_auto(em.message_from_string('Subject: Automatic reply: Hello\n\nx')))
        self.assertTrue(_is_auto(em.message_from_string('Auto-Submitted: auto-replied\nSubject: Re: Hello\n\nx')))
        self.assertFalse(_is_auto(em.message_from_string('Subject: Re: Hello there\n\nx')))
        raw = b'Subject: Re\nContent-Type: text/plain\n\nSounds good, send pricing.\n\nOn Mon, 15 Dec 2026 someone wrote:\n> old text\n'
        self.assertEqual(_snippet(raw), 'Sounds good, send pricing.')

    def test_followup_segments_skip_repliers_and_thread(self):
        from unittest import mock as m
        from .models import Campaign
        from .email_replies import apply_reply
        apply_reply(self.acc, 'three@co.test', [], timezone.now(), 'Interested')
        r = self.client.get(f'/email/campaigns/{self.c.id}/')
        segs = {s['key']: s['n'] for s in r.context['segments']}
        self.assertEqual(segs, {'unopened': 1, 'opened': 1, 'clicked': 0, 'noreply': 2})
        with m.patch('scraper.email_service.start_campaign'):
            r = self.client.post(f'/email/campaigns/{self.c.id}/follow-up/', {
                'segment': 'noreply', 'template_id': self.tpl2.id, 'account_id': self.acc.id, 'thread': '1', 'when': 'now'})
        fu = Campaign.objects.get(parent=self.c)
        self.assertRedirects(r, f'/email/campaigns/{fu.id}/', fetch_redirect_response=False)
        self.assertTrue(fu.thread_reply)
        self.assertEqual(sorted(fu.place_ids), sorted([self.p1.id, self.p2.id]))
        # Threaded send: "Re: <first subject>" with In-Reply-To pointing at the first email.
        from . import email_service as es
        with m.patch.object(es, '_send_via_smtp', return_value=(True, '', False)) as smtp:
            es.deliver(self.acc, self.p1, 'Quick follow-up', 'b2', template=self.tpl2, campaign=fu)
        args, kw = smtp.call_args
        self.assertEqual(args[3], 'Re: Hello there')
        self.assertEqual(kw['in_reply_to'], '<abc@example.com>')
        self.assertTrue(kw['message_id'].startswith('<'))

    def test_junk_rules(self):
        from .junk_emails import junk_reason, mark_junk
        for bad in ('info@me.vercel.app', 'logo@2x.png', '605a7baede844d278b89dc95ae0a9123@sentry-next.wixpress.com',
                    'yourname@domain.com', 'noreply@shop.in', 'u003ehello@gmail.com', 'info@someone.github.io'):
            self.assertTrue(junk_reason(bad), bad)
        for good in ('info@techsoft.in', 'rahul.sharma@gmail.com', 'mail@hindsoft.com', 'sales@company-name.co.in'):
            self.assertEqual(junk_reason(good), '', good)
        self.p3.email = 'hi@portfolio.netlify.app'; self.p3.save()
        self.assertEqual(mark_junk(Place.objects.all()), 1)
        self.p3.refresh_from_db()
        self.assertEqual(self.p3.email_status, 'invalid')

    def test_compare_page(self):
        from .models import Campaign
        c2 = Campaign.objects.create(name='Wave 2', account=self.acc, template=self.tpl2, status='sent', place_ids=[])
        r = self.client.get(f'/email/campaigns/compare/?ids={self.c.id},{c2.id}')
        self.assertEqual(r.status_code, 200)
        self.assertEqual([c.name for c in r.context['chosen']], ['Wave 1', 'Wave 2'])
        self.assertTrue(any(row['name'] == 'Pune' for row in r.context['cities']))
        self.assertEqual({t['name'] for t in r.context['types']}, {'Company domain', 'Gmail / Yahoo / Outlook'})
        self.assertEqual(self.client.get('/email/campaigns/compare/').status_code, 200)

    def test_preflight_check(self):
        r = self.client.post('/email/ai/preflight/', {'template_id': self.tpl.id, 'ids': f'{self.p1.id},{self.p2.id}',
                                                      'account_id': self.acc.id})
        d = r.json()
        self.assertTrue(d['ok'])
        self.assertEqual(d['n'], 2)
        self.assertIn('label', d['best_time'])
        self.assertIn('opens', d['expected'])
        self.assertTrue(any('last 7 days' in w['text'] for w in d['warnings']))   # both were mailed 3 days ago
        self.assertEqual(self.client.post('/email/ai/preflight/', {}).json()['ok'], False)


@override_settings(ALLOWED_HOSTS=['testserver'])
class AIFeatureTests(TestCase):
    """Personal first line, reply intent + draft, A/B subject test, weekly report. AI is mocked off (rule fallbacks)."""
    def setUp(self):
        from unittest import mock
        from .models import Campaign, EmailAccount
        self.nogen = mock.patch('scraper.ai_features._generate', return_value=('', 'no ai', None))
        self.nogen.start(); self.addCleanup(self.nogen.stop)
        self.user = User.objects.create_user('ai', password='x')
        CallerProfile.objects.create(user=self.user, role='email_marketer')
        self.client.force_login(self.user)
        job = ScrapeJob.objects.create(search_term='t')
        self.places = [Place.objects.create(job=job, unique_key=f'k{i}', name=f'Shop {i}', email=f's{i}@co.test',
                                            category='Bakery', address='MG Road, Pune, Maharashtra 411001')
                       for i in range(6)]
        self.acc = EmailAccount.objects.create(name='S', email='s@example.com', app_password='x' * 16, daily_limit=500)
        self.tpl = EmailTemplate.objects.create(name='Intro', subject='Hello {{name}}', body_html='<p>Hi,</p><p>Body</p>')
        self.Campaign = Campaign

    def test_opening_fallback_cached_and_inserted(self):
        from .ai_features import insert_opening, opening_line
        p = self.places[0]
        line = opening_line(p)
        self.assertEqual(line, 'I was looking at bakery businesses in Pune, and Shop 0 stood out.')
        p.refresh_from_db(); self.assertEqual(p.ai_opening, line)
        self.assertEqual(insert_opening('<p>Hi,</p><p>Body</p>', 'X.'), '<p>Hi,</p><p>X.</p><p>Body</p>')
        self.assertEqual(insert_opening('Hello {{opening}} bye', 'X.'), 'Hello X. bye')
        r = self.client.post('/email/ai/opening/', {'place_id': p.id})
        self.assertEqual(r.json()['line'], line)

    def test_reply_rules_and_unsubscribe_suppresses(self):
        from .ai_features import classify_reply
        from .email_replies import apply_reply
        from .models import Suppression
        cases = {'What is the price for 20 users?': 'pricing', 'Not interested, thanks': 'not_interested',
                 'Please remove me from your list': 'unsubscribe', 'Busy now, maybe next month': 'not_now',
                 'Does it work on iPhone?': 'question', 'We posted on facebook': 'other',
                 'Sounds good, book a demo': 'interested'}
        for text, want in cases.items():
            self.assertEqual(classify_reply(text)[0], want, text)
        p = self.places[1]
        EmailLog.objects.create(place=p, account=self.acc, to_email=p.email, subject='s', body_html='b',
                                status='sent', sent_at=timezone.now() - timezone.timedelta(days=1))
        log = apply_reply(self.acc, p.email, [], timezone.now(), 'Unsubscribe me please')
        p.refresh_from_db()
        self.assertEqual((log.reply_intent, p.lead_status), ('unsubscribe', 'rejected'))
        self.assertTrue(Suppression.objects.filter(email__iexact=p.email).exists())
        r = self.client.get(f'/email/history/{log.id}/')
        self.assertContains(r, 'Unsubscribe')
        self.assertEqual(self.client.post(f'/email/history/{log.id}/redraft/').status_code, 302)

    def test_ab_split_sizes(self):
        from .email_views import _ab_fields
        self.assertEqual(_ab_fields(self.tpl, '', 100), {})
        self.assertEqual(_ab_fields(self.tpl, 'Other', 10)['ab_test_count'], 10)
        self.assertEqual(_ab_fields(self.tpl, 'Other', 60)['ab_test_count'], 20)
        self.assertEqual(_ab_fields(self.tpl, 'Other', 500)['ab_test_count'], 100)

    def test_ab_test_then_winner_goes_to_rest(self):
        from unittest import mock
        from . import email_service as es
        ids = [p.id for p in self.places]
        c = self.Campaign.objects.create(name='AB', account=self.acc, template=self.tpl, status='sending', throttle=0,
                                         place_ids=ids, subject_a='Hello {{name}}', subject_b='Quick idea for {{name}}',
                                         ab_test_count=4, personalize=True)
        with mock.patch.object(es, '_send_via_smtp', return_value=(True, '', False)) as smtp:
            es.run_campaign(c.id)
        c.refresh_from_db()
        self.assertEqual(c.status, 'testing')
        logs = list(EmailLog.objects.filter(campaign=c).order_by('id'))
        self.assertEqual([l.variant for l in logs], ['A', 'B', 'A', 'B'])
        self.assertEqual(logs[1].subject, 'Quick idea for Shop 1')
        self.assertIn('stood out', smtp.call_args_list[0][0][4])          # personal first line in the body
        EmailLog.objects.filter(id=logs[1].id).update(opened_count=1)
        self.Campaign.objects.filter(id=c.id).update(ab_decide_at=timezone.now())
        with mock.patch.object(es, '_send_via_smtp', return_value=(True, '', False)):
            es.process_campaigns()
        c.refresh_from_db()
        self.assertEqual((c.ab_winner, c.status), ('B', 'sent'))
        rest = EmailLog.objects.filter(campaign=c, place_id__in=ids[4:])
        self.assertEqual(sorted(l.subject for l in rest), ['Quick idea for Shop 4', 'Quick idea for Shop 5'])
        self.assertEqual(self.client.get(f'/email/campaigns/{c.id}/').status_code, 200)

    def test_weekly_report_build_and_page(self):
        from .weekly_report import build, week_bounds
        _, t0, _ = week_bounds()
        when = t0 + timezone.timedelta(hours=30)
        for i, p in enumerate(self.places):
            EmailLog.objects.create(place=p, account=self.acc, to_email=p.email, subject='s', body_html='b',
                                    status='sent', sent_at=when, opened_count=1 if i < 3 else 0)
        rep = build(force=True)
        self.assertEqual(rep.data['this']['sent'], 6)
        self.assertEqual(rep.data['this']['open_rate'], 50.0)
        self.assertEqual(len(rep.data['tips']), 3)
        r = self.client.get('/email/reports/weekly/')
        self.assertContains(r, 'What to do this week')
        self.assertContains(self.client.get('/email/dashboard/'), 'Full weekly report')
        self.assertEqual(self.client.post('/email/reports/weekly/refresh/').status_code, 302)


class ScannerDetectionTests(TestCase):
    """Security scanners that click a minute or two later, Apple Mail auto-loads, one IP across companies."""
    def _log(self, tok, email, minutes_ago=120):
        return EmailLog.objects.create(to_email=email, subject='s', body_html='b', status='sent', open_token=tok,
                                       sent_at=timezone.now() - timezone.timedelta(minutes=minutes_ago))

    def _hit(self, kind, tok, ip, ua='Mozilla/5.0 (Windows NT 10.0) Chrome/120', **extra):
        url = f'/t/o/{tok}.gif' if kind == 'o' else f'/t/c/{tok}/?u=https://thechatnest.com'
        return self.client.get(url, HTTP_X_REAL_IP=ip, HTTP_USER_AGENT=ua, **extra)

    def test_click_soon_after_sending_without_open_is_scanner(self):
        log = self._log('s1', 'a@one.test', minutes_ago=2)
        self._hit('c', 's1', '4.213.146.154')
        log.refresh_from_db()
        self.assertEqual((log.opened_count, log.clicked_count, log.bot_hits), (0, 0, 1))
        self.assertEqual(log.hits.get().bot, 'scanner_click')
        r = self.client.get(f'/t/c/s1/?u=https://thechatnest.com')
        self.assertEqual(r['Location'], 'https://thechatnest.com')

    def test_real_click_counts_as_open_too(self):
        log = self._log('s2', 'b@two.test')
        self._hit('c', 's2', '49.44.1.1')
        log.refresh_from_db()
        self.assertEqual((log.opened_count, log.clicked_count, log.bot_hits), (1, 1, 0))
        self.assertEqual(log.clicks[0]['ip'], '49.44.1.1')

    def test_apple_mail_auto_load_is_not_an_open(self):
        log = self._log('s3', 'c@three.test')
        self._hit('o', 's3', '172.225.220.145', ua='Mozilla/5.0')
        log.refresh_from_db()
        self.assertEqual((log.opened_count, log.bot_hits), (0, 1))

    def test_one_ip_on_two_companies_is_a_scanner_and_first_hit_is_taken_back(self):
        a, b = self._log('s4', 'x@alpha.test'), self._log('s5', 'y@beta.test')
        self._hit('c', 's4', '103.117.158.1')
        a.refresh_from_db(); self.assertEqual((a.opened_count, a.clicked_count), (1, 1))
        self._hit('c', 's5', '103.117.158.1')
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((a.opened_count, a.clicked_count, a.clicks, a.bot_hits), (0, 0, [], 1))
        self.assertEqual((b.opened_count, b.clicked_count, b.bot_hits), (0, 0, 1))
        self.assertEqual(set(a.hits.values_list('bot', flat=True)), {'shared_ip'})

    def test_gmail_image_proxy_shared_by_many_readers_is_fine(self):
        a, b = self._log('s6', 'p@gamma.test'), self._log('s7', 'q@delta.test')
        ua = 'Mozilla/5.0 (Windows NT 5.1; rv:11.0) Gecko Firefox/11.0 (via ggpht.com GoogleImageProxy)'
        self._hit('o', 's6', '66.249.84.135', ua=ua)
        self._hit('o', 's7', '66.249.84.135', ua=ua)
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((a.opened_count, b.opened_count), (1, 1))

    def test_clean_tracking_fixes_old_scanner_clicks_and_apple_opens(self):
        from django.core.management import call_command
        sent = timezone.now() - timezone.timedelta(days=1)
        clk = EmailLog.objects.create(to_email='d@x.test', subject='s', body_html='b', status='sent', sent_at=sent,
                                      clicked_count=1, clicks=[{'url': 'u', 'at': (sent + timezone.timedelta(seconds=90)).isoformat()}])
        mpp = EmailLog.objects.create(to_email='e@x.test', subject='s', body_html='b', status='sent', sent_at=sent,
                                      opened_count=2, opened_at=sent + timezone.timedelta(minutes=9), user_agent='Mozilla/5.0')
        real = EmailLog.objects.create(to_email='f@x.test', subject='s', body_html='b', status='sent', sent_at=sent,
                                       clicked_count=1, clicks=[{'url': 'u', 'at': (sent + timezone.timedelta(hours=3)).isoformat()}])
        call_command('clean_tracking', stdout=__import__('io').StringIO())
        for l in (clk, mpp, real):
            l.refresh_from_db()
        self.assertEqual((clk.clicked_count, clk.bot_hits), (0, 1))
        self.assertEqual((mpp.opened_count, mpp.bot_hits), (0, 2))
        self.assertEqual((real.opened_count, real.clicked_count), (1, 1))


@override_settings(ALLOWED_HOSTS=['testserver'])
class CampaignAIAutopilotTests(TestCase):
    """AI review on the campaign report, and Campaign with AI (autopilot). AI calls are mocked off."""
    def setUp(self):
        from unittest import mock
        from .models import Campaign, EmailAccount
        for target in ('scraper.ai_service._generate', 'scraper.ai_features._generate'):
            p = mock.patch(target, return_value=('', 'no ai', None)); p.start(); self.addCleanup(p.stop)
        self.user = User.objects.create_user('ap', password='x')
        CallerProfile.objects.create(user=self.user, role='email_marketer')
        self.client.force_login(self.user)
        job = ScrapeJob.objects.create(search_term='t')
        CategoryGroup.objects.create(raw='Software company', group='Software & IT')
        CategoryGroup.objects.create(raw='Bakery', group='Food & Hospitality')
        mk = lambda i, cat, city: Place.objects.create(job=job, unique_key=f'p{cat[:3]}{i}', name=f'{cat} {i}',
                                                       email=f'p{i}@{cat[:3].lower()}{i}.test', category=cat,
                                                       address=f'Main Road, {city}, Maharashtra 411001')
        self.old = [mk(i, 'Software company', 'Pune') for i in range(12)]
        self.fresh_sw = [mk(i, 'Software company', 'Pune' if i % 2 else 'Nagpur') for i in range(20, 32)]
        self.fresh_food = [mk(i, 'Bakery', 'Pune') for i in range(40, 46)]
        self.acc = EmailAccount.objects.create(name='S', email='s@example.com', app_password='x' * 16, daily_limit=400)
        self.tpl = EmailTemplate.objects.create(name='Intro', subject='Hello {{short_name}}', body_html='<p>Hi</p>')
        self.fu = EmailTemplate.objects.create(name='Follow-up nudge', subject='Quick follow-up', body_html='<p>x</p>')
        now = timezone.now()
        self.c = Campaign.objects.create(name='Wave 1', account=self.acc, template=self.tpl, status='sent',
                                         place_ids=[p.id for p in self.old], started_at=now - timezone.timedelta(days=4),
                                         finished_at=now - timezone.timedelta(days=4), subject_a='Hello {{short_name}}',
                                         subject_b='Quick idea', ab_test_count=12)
        for i, p in enumerate(self.old):
            EmailLog.objects.create(campaign=self.c, place=p, account=self.acc, to_email=p.email, subject='s',
                                    body_html='b', status='sent', template=self.tpl, variant='AB'[i % 2],
                                    sent_at=now - timezone.timedelta(days=4), opened_count=1 if i < 4 else 0)

    def test_ab_verdict_needs_real_difference(self):
        from .campaign_ai import ab_verdict
        self.assertEqual(ab_verdict(18, 0, 19, 1), '')          # the 0 vs 1 case: too close to call
        self.assertEqual(ab_verdict(50, 5, 50, 15), 'B')
        r = self.client.get(f'/email/campaigns/{self.c.id}/')
        self.assertTrue(r.context['ab']['too_close'])
        self.assertContains(r, 'too close to call')

    def test_review_card_and_actions(self):
        r = self.client.get(f'/email/campaigns/{self.c.id}/ai/')
        html = r.json()['html']
        self.assertIn('What worked', html)
        self.assertIn('Follow up with 4 who opened', html)
        self.assertIn('Campaign with AI', html)
        self.c.refresh_from_db()
        self.assertEqual(self.c.ai_analysis['facts']['opened'], 4)
        self.assertEqual(self.client.post(f'/email/campaigns/{self.c.id}/ai/').status_code, 200)

    def test_improved_template_creates_a_draft_to_review(self):
        from unittest import mock
        with mock.patch('scraper.ai_service._generate',
                        return_value=('SUBJECT: Better subject\nBODY:\n<p>Hi {{short_name}}</p>', None, None)):
            r = self.client.post(f'/email/campaigns/{self.c.id}/ai/template/')
        t = EmailTemplate.objects.get(name='Intro · AI v2')
        self.assertEqual((t.subject, t.body_html), ('Better subject', '<p>Hi {{short_name}}</p>'))
        self.assertRedirects(r, f'/email/templates/{t.id}/', fetch_redirect_response=False)

    def test_plan_picks_best_segment_followup_and_waits_for_approval(self):
        from unittest import mock
        from .models import Autopilot, AutopilotPlan, Notification
        ap = Autopilot.get(); ap.account = self.acc; ap.enabled = True; ap.daily_limit = 30; ap.save()
        with mock.patch('scraper.ai_service.subject_ideas', return_value=(['A sharper subject'], None)):
            r = self.client.post('/email/autopilot/plan/')
        self.assertEqual(r.status_code, 302)
        plans = {p.kind: p for p in AutopilotPlan.objects.all()}
        fu, new = plans['followup'], plans['new']
        self.assertEqual((fu.parent_id, fu.template_id, fu.status), (self.c.id, self.fu.id, 'pending'))
        self.assertEqual(fu.count, 12)
        # Software & IT has proven opens (33%), so it beats the untested bakery group.
        self.assertTrue(set(new.place_ids) <= {p.id for p in self.fresh_sw})
        self.assertEqual(new.count, 12)
        self.assertEqual(new.subject_b, 'A sharper subject')
        self.assertTrue(Notification.objects.filter(user=self.user, title__startswith='AI plan ready').exists())
        page = self.client.get('/email/autopilot/')
        self.assertContains(page, 'Approve &amp; schedule')
        self.assertGreaterEqual(timezone.localtime(new.scheduled_for).hour, 9)
        with mock.patch('scraper.email_service.start_campaign'):
            self.client.post(f'/email/autopilot/plans/{new.id}/approve/', {'name': 'My AI run', 'template_id': self.tpl.id})
        new.refresh_from_db()
        self.assertEqual((new.status, new.campaign.name, new.campaign.subject_b), ('approved', 'My AI run', 'A sharper subject'))
        self.assertTrue(new.campaign.personalize)
        self.client.post(f'/email/autopilot/plans/{fu.id}/skip/')
        fu.refresh_from_db(); self.assertEqual(fu.status, 'skipped')
        self.assertContains(self.client.get('/email/dashboard/'), "AI plan")

    def test_auto_mode_schedules_and_bounce_pause(self):
        from unittest import mock
        from .autopilot import plan_day, tick
        from .models import Autopilot, AutopilotPlan
        ap = Autopilot.get(); ap.account = self.acc; ap.enabled = True; ap.mode = 'auto'; ap.ab_test = False
        ap.followups = False; ap.save()
        with mock.patch('scraper.email_service.start_campaign'):
            plans = plan_day()
        self.assertEqual([p.status for p in plans], ['approved'])
        self.assertIsNotNone(plans[0].campaign)
        # Too many AI-sent emails bounce → no new plans, with a reason shown.
        for i in range(20):
            EmailLog.objects.create(campaign=plans[0].campaign, to_email=f'b{i}@x.test', subject='s', body_html='b',
                                    status='failed' if i < 3 else 'sent')
        AutopilotPlan.objects.update(day=timezone.localdate() - timezone.timedelta(days=1))
        self.assertEqual(plan_day(), [])
        ap.refresh_from_db()
        self.assertIn('bounced', ap.paused_reason)
        # The timer does nothing before 7 AM IST.
        early = timezone.make_aware(timezone.datetime(2026, 12, 16, 5, 0))
        self.assertEqual(tick(early), [])

    def test_ai_review_cannot_crown_a_subject_in_a_tiny_test(self):
        import json
        from unittest import mock
        from .campaign_ai import analyze
        reply = json.dumps({'summary': 'Okay start.', 'good': ['Subject line B performed twice as well (2/6).', 'Clean list.'],
                            'improve': ['Send on weekdays.']})
        with mock.patch('scraper.ai_service._generate', return_value=(reply, None, None)):
            r = analyze(self.c, refresh=True)
        self.assertEqual(r['good'], ['Clean list.'])
        self.assertIn('too close to call', r['improve'][0])


class LeadStageOnSendTests(TestCase):
    def test_sent_email_moves_lead_from_new_to_contacted(self):
        from unittest import mock
        from . import email_service as es
        from .models import EmailAccount
        job = ScrapeJob.objects.create(search_term='t')
        a = Place.objects.create(job=job, unique_key='a', name='A', email='x@co.test')
        b = Place.objects.create(job=job, unique_key='b', name='A dup', email='X@co.test')
        c = Place.objects.create(job=job, unique_key='c', name='Hot', email='x@co.test', lead_status='interested')
        acc = EmailAccount.objects.create(name='S', email='s@example.com', app_password='x' * 16)
        with mock.patch.object(es, '_send_via_smtp', return_value=(True, '', False)):
            es.deliver(acc, a, 'Hi', '<p>b</p>')
        stages = dict(Place.objects.values_list('unique_key', 'lead_status'))
        self.assertEqual(stages, {'a': 'contacted', 'b': 'contacted', 'c': 'interested'})
