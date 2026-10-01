"""Managers and QuerySets.

A manager is the object behind Model.objects. Every query starts there: Run.objects.all()
asks the manager for a QuerySet, and filter(), order_by() and the rest return new
QuerySets. There are two ways to customise this:

- Add methods to a QuerySet subclass. They give a common filter a name, and they chain
  with each other and with Django's own methods: Run.objects.for_user(user).top().
- Override get_queryset() on a Manager subclass. That changes the rows the manager
  starts from, so every query through it sees only those rows.
"""

from django.db import models

# A run counts as a top run at or above this test accuracy (percent).
TOP_ACCURACY = 98.0


class ProjectQuerySet(models.QuerySet):
    def for_user(self, user):
        """The user's own projects. A visitor who is not logged in has none."""
        if not user.is_authenticated:
            return self.none()
        return self.filter(owner=user)


class RunQuerySet(models.QuerySet):
    def for_user(self, user):
        """Runs in the user's own projects. A visitor who is not logged in has none."""
        if not user.is_authenticated:
            return self.none()
        # project__owner follows the foreign key from Run to Project.
        return self.filter(project__owner=user)

    def top(self):
        """Runs at or above TOP_ACCURACY."""
        return self.filter(accuracy__gte=TOP_ACCURACY)

    def on_dataset(self, dataset):
        """Runs whose project was trained on this dataset."""
        return self.filter(project__dataset=dataset)


class RunManager(models.Manager.from_queryset(RunQuerySet)):
    """The manager for Run.objects.

    from_queryset() builds a Manager class that has the QuerySet's methods, so they work
    straight from the manager (Run.objects.top()) and after any other call
    (Run.objects.filter(...).top()). RunQuerySet.as_manager() does the same in one line,
    but gives no class to subclass, and TopRunManager below needs one.
    """


class TopRunManager(RunManager):
    """A manager that starts from the top runs only.

    Overriding get_queryset() changes every query made through this manager: all(),
    filter(), count(), get(). A run below the threshold is not found through it.
    """

    def get_queryset(self):
        return super().get_queryset().top()
