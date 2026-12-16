"""Pages for Campaign with AI (autopilot) and the AI review on each campaign report."""
from datetime import datetime

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import Autopilot, AutopilotPlan, Campaign, EmailAccount, EmailTemplate


def autopilot_page(request):
    from .autopilot import best_segments, best_template, safety
    from .campaign_views import _stats
    from .marketer_views import _best_send_time
    ap = Autopilot.get()
    from .autopilot import target_day
    today = list(AutopilotPlan.objects.filter(day__gte=timezone.localdate()).select_related('template', 'campaign', 'parent')
                 .order_by('day', 'kind', '-id'))
    upcoming = [p for p in today if p.status == 'pending']
    history = list(AutopilotPlan.objects.filter(day__lt=timezone.localdate()).select_related('template', 'campaign')[:20])
    sent = [p.campaign for p in today + history if p.campaign]
    _stats(sent)
    tpl, tpl_why = best_template()
    return render(request, 'scraper/marketer/autopilot.html', {
        'ap': ap, 'today': today, 'pending': upcoming, 'history': history,
        'accounts': EmailAccount.objects.filter(is_active=True),
        'templates': EmailTemplate.objects.filter(is_active=True).order_by('name'),
        'segments': best_segments(limit=3), 'tpl': tpl, 'tpl_why': tpl_why, 'best_time': _best_send_time(),
        'safety': safety(ap) if ap.enabled else '', 'next_day': target_day(ap),
    })


@require_POST
def autopilot_save(request):
    ap = Autopilot.get()
    p = request.POST
    was_on = ap.enabled
    ap.enabled = p.get('enabled') == '1'
    ap.mode = p.get('mode') if p.get('mode') in ('approve', 'auto') else 'approve'
    try:
        ap.daily_limit = max(5, min(500, int(p.get('daily_limit') or 50)))
    except ValueError:
        ap.daily_limit = 50
    ap.account = EmailAccount.objects.filter(id=p.get('account_id') or 0, is_active=True).first() or ap.account \
        or EmailAccount.objects.filter(is_active=True).first()
    for f in ('personalize', 'ab_test', 'followups', 'skip_weekends'):
        setattr(ap, f, p.get(f) == '1')
    if ap.enabled and not was_on:
        ap.resumed_at, ap.paused_reason = timezone.now(), ''
    ap.save()
    if ap.enabled and not was_on:
        messages.success(request, 'Campaign with AI is on. It plans each weekday at 7 AM — or click “Plan now”.')
    else:
        messages.success(request, 'Settings saved.')
    return redirect('email_autopilot')


@require_POST
def autopilot_resume(request):
    Autopilot.objects.filter(id=Autopilot.get().id).update(paused_reason='', resumed_at=timezone.now())
    messages.success(request, 'Resumed. Bounce checks start fresh from now.')
    return redirect('email_autopilot')


@require_POST
def autopilot_plan_now(request):
    from .autopilot import plan_day
    ap = Autopilot.get()
    if not ap.account:
        ap.account = EmailAccount.objects.filter(is_active=True).first()
        ap.save(update_fields=['account'])
    from .autopilot import target_day
    day = target_day(ap)
    AutopilotPlan.objects.filter(day=day, status='pending').update(status='skipped')
    plans = plan_day(day, force=True, user=request.user)
    ap.refresh_from_db()
    if plans:
        n = sum(p.count for p in plans)
        messages.success(request, f'AI planned {len(plans)} campaign{"s" if len(plans) > 1 else ""} ({n} emails).'
                         + (' They are scheduled.' if ap.mode == 'auto' else ' Review and approve below.'))
    else:
        messages.info(request, ap.paused_reason or 'Nothing to plan: no fresh leads with enough volume and no '
                                                   'follow-ups due. Add leads or check again tomorrow.')
    return redirect('email_autopilot')


@require_POST
def plan_approve(request, plan_id):
    from .autopilot import approve
    plan = get_object_or_404(AutopilotPlan, id=plan_id)
    at = None
    if request.POST.get('at'):
        try:
            at = timezone.make_aware(datetime.strptime(request.POST['at'], '%Y-%m-%dT%H:%M'))
        except ValueError:
            pass
    if request.POST.get('name'):
        plan.title = request.POST['name'].strip()[:160] or plan.title
    if 'subject_b' in request.POST:
        plan.subject_b = request.POST['subject_b'].strip()[:300]
    c = approve(plan, user=request.user, template_id=request.POST.get('template_id'), at=at)
    if c:
        messages.success(request, f'Approved — “{c.name}” goes out {timezone.localtime(plan.scheduled_for):%d %b, %I:%M %p}.')
    else:
        messages.error(request, plan.note or 'This plan could not be started.')
    return redirect(request.POST.get('next') or 'email_autopilot')


@require_POST
def plan_skip(request, plan_id):
    AutopilotPlan.objects.filter(id=plan_id, status='pending').update(
        status='skipped', decided_by=request.user, decided_at=timezone.now())
    messages.info(request, 'Plan skipped.')
    return redirect(request.POST.get('next') or 'email_autopilot')


def campaign_ai_review(request, campaign_id):
    """The AI review card on a campaign report (loaded after the page so it never slows it down)."""
    from .campaign_ai import analyze
    c = get_object_or_404(Campaign, id=campaign_id)
    review = analyze(c, refresh=request.method == 'POST')
    from django.http import QueryDict
    for a in review['actions']:
        if a.get('filters'):
            q = QueryDict(mutable=True)
            q.update(a['filters'])
            a['url'] = reverse('compose_bulk') + '?' + q.urlencode()
        elif a['key'] == 'replies':
            a['url'] = reverse('email_history') + '?status=replied&range=30'
        elif a['key'] == 'verify':
            a['url'] = reverse('compose_bulk') + '?verify=unchecked&mailed=new'
        elif a['key'] == 'autopilot':
            a['url'] = reverse('email_autopilot')
    html = render_to_string('scraper/campaigns/_ai_review.html', {'r': review, 'c': c}, request=request)
    return JsonResponse({'ok': True, 'html': html})


@require_POST
def campaign_ai_template(request, campaign_id):
    from .campaign_ai import improved_template
    c = get_object_or_404(Campaign, id=campaign_id)
    tpl, err = improved_template(c)
    if err:
        messages.error(request, f'Could not write the template: {err}')
        return redirect('campaign_detail', campaign_id=c.id)
    messages.success(request, f'AI wrote “{tpl.name}”. Review it, edit anything, and save — then use it in your next send.')
    return redirect('email_template_edit', template_id=tpl.id)
