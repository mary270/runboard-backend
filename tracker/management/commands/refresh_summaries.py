"""Recalculate every project's run_count and best_accuracy, and fix the ones that are wrong.

    python manage.py refresh_summaries

The signals keep the summaries right, but bulk_create() and QuerySet.update() send no
signals, and neither does editing the database by hand. This command repairs them all in
at most two queries, however many projects there are.
"""

from django.core.management.base import BaseCommand
from django.db.models import Count, Max

from tracker.models import Project


class Command(BaseCommand):
    help = "Recalculate every project's run count and best accuracy."

    def handle(self, *args, **options):
        # annotate() adds a calculated value to every row of the query. Count('runs') and
        # Max('runs__accuracy') follow the reverse foreign key, so the database works them
        # out for every project in a single query (a JOIN with GROUP BY).
        projects = Project.objects.annotate(
            actual_count=Count('runs'), actual_best=Max('runs__accuracy')
        )
        stale = []
        for project in projects:
            if (project.run_count, project.best_accuracy) != (
                project.actual_count,
                project.actual_best,
            ):
                project.run_count = project.actual_count
                project.best_accuracy = project.actual_best
                stale.append(project)

        # bulk_update() writes the listed fields of many objects in one query, instead of
        # one save() each. Like bulk_create(), it skips save() and sends no signals.
        Project.objects.bulk_update(stale, ['run_count', 'best_accuracy'])

        self.stdout.write(
            self.style.SUCCESS(f'Checked {len(projects)} projects, fixed {len(stale)}.')
        )
