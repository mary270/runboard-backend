"""Signals: reactions to something that happened somewhere else.

Django sends pre_save and post_save around saving a row, and post_delete after deleting
one. A receiver listens for a signal from a particular model. Here, saving or deleting a
Run keeps the numbers stored on its Project up to date, so the Run model does not need to
know that Project keeps a summary.

These receivers are connected in TrackerConfig.ready(), for Run and for every proxy of
it such as TopRun. Django sends a model's signals with the class that was saved as the
sender, so a receiver connected for Run alone never hears about a TopRun saved or deleted
in the Top runs admin. dispatch_uid makes each connection register only once, and it
includes the model, so the Run and TopRun connections don't replace each other.

Signals are not sent by bulk_create() or QuerySet.update(). After those, call
Project.refresh_summary() by hand.
"""

from django.db.models.signals import post_delete, post_save, pre_save

from .models import Project, Run


def dispatch_uid(receiver_name, model):
    """One receiver's connection name for one model, e.g. 'refresh_summary_after_save.run'."""
    return f'{receiver_name}.{model._meta.model_name}'


def remember_previous_project(sender, instance, raw, **kwargs):
    """Note which project the run belonged to before this save.

    By post_save the old value is gone from the object, so a run that is moved to another
    project would leave the old project's summary wrong.
    """
    instance._previous_project_id = None
    if raw or instance.pk is None:
        return
    instance._previous_project_id = (
        Run.objects.filter(pk=instance.pk).values_list('project_id', flat=True).first()
    )


def refresh_summary_after_save(sender, instance, created, raw, **kwargs):
    # raw is True while loading a fixture. Rows are loaded as they are, with no side effects.
    if raw:
        return
    Project.refresh_summary(instance.project_id)
    previous = getattr(instance, '_previous_project_id', None)
    if previous and previous != instance.project_id:
        Project.refresh_summary(previous)


def refresh_summary_after_delete(sender, instance, **kwargs):
    # Deleting a project deletes its runs too, so the project may already be going away.
    # refresh_summary() uses update() on a filter, which does nothing if it is gone.
    Project.refresh_summary(instance.project_id)


RECEIVERS = [
    (pre_save, remember_previous_project),
    (post_save, refresh_summary_after_save),
    (post_delete, refresh_summary_after_delete),
]


def connect_run_receivers(model):
    """Connect the summary receivers for Run, or for a proxy of it such as TopRun."""
    for signal, receiver in RECEIVERS:
        signal.connect(receiver, sender=model, dispatch_uid=dispatch_uid(receiver.__name__, model))
