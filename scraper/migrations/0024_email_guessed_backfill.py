"""Flag guessed emails and clear ones guessed on social/listing domains.

Kept apart from 0023: PostgreSQL will not build the new index in the same
transaction as these row updates ("pending trigger events").
"""
from django.db import migrations


def backfill(apps, schema_editor):
    """Flag guessed emails from the enrichment log, and clear ones guessed on social/listing domains."""
    from scraper.enrichment import is_platform_domain
    Place = apps.get_model('scraper', 'Place')
    Place.objects.filter(enrichment_log__contains='Using guessed email').update(email_guessed=True)
    for p in Place.objects.exclude(email='').only('id', 'email', 'email_guessed'):
        if p.email_guessed and is_platform_domain(p.email.split('@')[-1]):
            Place.objects.filter(id=p.id).update(email='', email_guessed=False)


class Migration(migrations.Migration):
    dependencies = [('scraper', '0023_email_guessed')]
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
