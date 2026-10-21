from django.db import migrations


def fill_project_summaries(apps, schema_editor):
    """Fill run_count and best_accuracy for projects that already have runs.

    The new columns start at 0 and empty. The signals keep them right from now on, but they
    only react to changes, so the projects that already exist need their numbers worked out
    once. The historical models are used, so this does not rely on the signals.
    """
    Project = apps.get_model('tracker', 'Project')
    Run = apps.get_model('tracker', 'Run')

    for project in Project.objects.all():
        runs = Run.objects.filter(project_id=project.pk)
        best = runs.order_by('-accuracy').values_list('accuracy', flat=True).first()
        # update() on a filter does not touch the project's updated_at.
        Project.objects.filter(pk=project.pk).update(run_count=runs.count(), best_accuracy=best)


class Migration(migrations.Migration):
    dependencies = [
        ('tracker', '0004_validation_and_project_summary'),
    ]

    operations = [
        # Going backwards needs no work: reversing 0004 drops the columns.
        migrations.RunPython(fill_project_summaries, migrations.RunPython.noop),
    ]
