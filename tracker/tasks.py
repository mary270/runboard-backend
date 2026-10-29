"""Celery tasks: functions that run in the worker process, not in a web request.

A task gets only simple values (the job's id), never a model object. The message goes
through Redis as JSON, and the worker loads fresh data from the database itself.
"""

import logging
from datetime import timedelta
from io import StringIO

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.core.management import call_command
from django.db import transaction
from django.utils import timezone

from . import training
from .models import Run, TrainingJob

logger = logging.getLogger(__name__)


# soft_time_limit raises SoftTimeLimitExceeded inside the task, which is caught below and
# recorded. time_limit is the hard stop, a little later, in case the task doesn't stop.
# Celery can only enforce them with the prefork pool (Linux, macOS), not with --pool=solo
# on Windows, so fail_stuck_jobs() also checks for jobs running too long.
@shared_task(
    bind=True,
    soft_time_limit=settings.TRAINING_TIME_LIMIT,
    time_limit=settings.TRAINING_TIME_LIMIT + 30,
)
def train_run(self, job_id):
    """Train the network a TrainingJob asks for, save it as a Run, and record the outcome.

    bind=True passes the task itself as `self`, which gives its id (self.request.id).
    """
    # Claim the job: one UPDATE that only matches while the job is still queued. If a
    # message is delivered twice, or two workers get it at once, only one UPDATE changes a
    # row. A read and then a save could let both start the same job.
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
    logger.info('Job %s started: %s on %s.', job.pk, job.ml_model, job.project.dataset)

    try:
        data_split = training.split(training.load(job.project.dataset.slug))
        result = training.fit(
            data_split, job.ml_model.layer_sizes, job.optimizer, job.learning_rate, job.max_epochs
        )
    except SoftTimeLimitExceeded:
        logger.warning(
            'Job %s took longer than %s s and was stopped.', job.pk, settings.TRAINING_TIME_LIMIT
        )
        return finish(
            job,
            TrainingJob.Status.FAILED,
            error=(
                f'Training took longer than {settings.TRAINING_TIME_LIMIT} seconds and was '
                'stopped. Try fewer epochs or a smaller network.'
            ),
        )
    except Exception as error:
        # Any failure is recorded on the job, so the page can show it instead of waiting
        # for ever. logger.exception() also writes the traceback to the worker's log.
        logger.exception('Job %s failed.', job.pk)
        return finish(job, TrainingJob.Status.FAILED, error=str(error) or error.__class__.__name__)

    # Saving the run and finishing the job happen together, or not at all. If the job is no
    # longer running (fail_stuck_jobs gave up on it while it trained), the run is not kept:
    # the job's page already says it failed, and a run left behind would contradict it.
    try:
        with transaction.atomic():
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
            status = finish(job, TrainingJob.Status.SUCCEEDED, run=run)
            if status != TrainingJob.Status.SUCCEEDED:
                raise JobNoLongerRunning
    except JobNoLongerRunning:
        return status
    except Exception as error:
        logger.exception('Job %s failed while saving its run.', job.pk)
        return finish(job, TrainingJob.Status.FAILED, error=str(error) or error.__class__.__name__)
    logger.info('Job %s succeeded: %s at %.1f%%.', job.pk, run.name, run.accuracy)
    return status


class JobNoLongerRunning(Exception):
    """Raised to roll back a finished run whose job was failed while it trained."""


def finish(job, status, error='', run=None):
    """Record the outcome, but only while the job is still running. Returns its status.

    Like the claim at the start, this is one conditional UPDATE. Saving the copy loaded at
    the start would overwrite whatever happened meanwhile, such as fail_stuck_jobs()
    marking it failed, and turn a failed job back into a succeeded one.
    """
    now = timezone.now()
    finished = TrainingJob.objects.filter(pk=job.pk, status=TrainingJob.Status.RUNNING).update(
        status=status, error=error, run=run, finished_at=now, updated_at=now
    )
    if finished:
        return status
    current = TrainingJob.objects.filter(pk=job.pk).values_list('status', flat=True).first()
    logger.warning(
        'Job %s was no longer running (%s), so its outcome (%s) was not saved.',
        job.pk,
        current,
        status,
    )
    return current


@shared_task
def refresh_all_summaries():
    """Repair every project's summary. Celery beat runs this every night (see settings)."""
    out = StringIO()
    # no_color: plain text, even when the worker runs in a colour terminal.
    call_command('refresh_summaries', stdout=out, no_color=True)
    return out.getvalue().strip()


@shared_task
def fail_stuck_jobs():
    """Fail jobs that will never finish on their own. Celery beat runs this every 10 minutes.

    - Running for longer than the time limit (plus a minute): the worker died, or the time
      limit couldn't be enforced (Windows).
    - Queued for longer than TRAINING_QUEUE_TIMEOUT: no worker is taking jobs.

    Without this, their pages would say "Running" or "Queued" for ever.
    """
    now = timezone.now()
    jobs = TrainingJob.objects
    running = jobs.filter(
        status=TrainingJob.Status.RUNNING,
        started_at__lt=now - timedelta(seconds=settings.TRAINING_TIME_LIMIT + 60),
    ).update(
        status=TrainingJob.Status.FAILED,
        error='The job stopped responding while training (the worker may have stopped).',
        finished_at=now,
        updated_at=now,
    )
    queued = jobs.filter(
        status=TrainingJob.Status.QUEUED,
        created_at__lt=now - timedelta(seconds=settings.TRAINING_QUEUE_TIMEOUT),
    ).update(
        status=TrainingJob.Status.FAILED,
        error='No worker picked the job up. Start a Celery worker and try again.',
        finished_at=now,
        updated_at=now,
    )
    if running or queued:
        logger.warning('Failed %s stuck running and %s stuck queued job(s).', running, queued)
    return {'running': running, 'queued': queued}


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
