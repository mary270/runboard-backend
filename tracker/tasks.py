"""Celery tasks: functions that run in the worker process, not in a web request.

A task gets only simple values (the job's id), never a model object. The message goes
through Redis as JSON, and the worker loads fresh data from the database itself.
"""

import logging
from io import StringIO

from celery import shared_task
from django.core.management import call_command
from django.utils import timezone

from . import training
from .models import Run, TrainingJob

logger = logging.getLogger(__name__)


@shared_task(bind=True)
def train_run(self, job_id):
    """Train the network a TrainingJob asks for, save it as a Run, and record the outcome.

    bind=True passes the task itself as `self`, which gives its id (self.request.id).
    """
    # Claim the job: one UPDATE that only matches while the job is still queued. If a
    # message is delivered twice, or two workers get it at once, only one UPDATE changes a
    # row. Reading the status and then saving would let both start the same job, and the
    # second would then fail on the run's unique name and mark a finished job as failed.
    claimed = TrainingJob.objects.filter(pk=job_id, status=TrainingJob.Status.QUEUED).update(
        status=TrainingJob.Status.RUNNING,
        task_id=self.request.id or '',
        started_at=timezone.now(),
        updated_at=timezone.now(),
    )
    job = (
        TrainingJob.objects.select_related('project__dataset', 'ml_model').filter(pk=job_id).first()
    )
    if job is None:
        # Deleted (with its project) before the worker got to it.
        logger.warning('Job %s no longer exists. Skipping it.', job_id)
        return 'missing'
    if not claimed:
        logger.info('Job %s is %s, not queued. Skipping it.', job.pk, job.status)
        return job.status

    try:
        data_split = training.split(training.load(job.project.dataset.slug))
        result = training.fit(
            data_split, job.ml_model.layer_sizes, job.optimizer, job.learning_rate, job.max_epochs
        )
        # create() calls Run.save(), which validates, and the signals update the project.
        run = Run.objects.create(
            project=job.project,
            ml_model=job.ml_model,
            name=job.run_name,
            optimizer=job.optimizer,
            learning_rate=job.learning_rate,
            batch_size=training.BATCH_SIZE,
            epochs=result.epochs,
            accuracy=result.accuracy,
            loss=result.loss,
            notes=f'Trained in the background by job {job.pk} (Celery task {job.task_id}).',
        )
    except Exception as error:
        # Any failure is recorded on the job, so the page can show it instead of waiting
        # for ever. logger.exception() also writes the traceback to the worker's log.
        logger.exception('Job %s failed.', job.pk)
        job.status = TrainingJob.Status.FAILED
        job.error = str(error) or error.__class__.__name__
    else:
        job.status = TrainingJob.Status.SUCCEEDED
        job.run = run
    job.finished_at = timezone.now()
    job.save(update_fields=['status', 'error', 'run', 'finished_at', 'updated_at'])
    return job.status


@shared_task
def refresh_all_summaries():
    """Repair every project's summary. Celery beat runs this every night (see settings)."""
    out = StringIO()
    call_command('refresh_summaries', stdout=out)
    return out.getvalue().strip()


def start_training(job_id):
    """Put the job on the queue. If that fails, fail the job with a reason.

    .delay() sends a message to the broker and returns at once. It doesn't wait for the
    task to run. The usual failure is kombu's OperationalError (Redis isn't running), but
    a broker can fail in other ways, such as a missing package. Any of them would otherwise
    become an error page after the job was already saved, so they are all caught here.
    """
    try:
        train_run.delay(job_id)
    except Exception as error:
        logger.exception('Could not queue job %s.', job_id)
        TrainingJob.objects.filter(pk=job_id).update(
            status=TrainingJob.Status.FAILED,
            error=(
                f'The task queue could not be reached ({error.__class__.__name__}). Start Redis '
                'and a Celery worker, or set CELERY_TASK_ALWAYS_EAGER=true (see the README).'
            ),
            finished_at=timezone.now(),
        )
