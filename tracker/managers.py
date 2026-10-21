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

    def with_related(self):
        """Load what a table of runs shows, in a fixed number of queries.

        Without this, each row costs extra queries: one for its project, one for its model,
        one for its tags. That is the N+1 problem: 1 query for the list, then N more.

        - select_related() follows foreign keys with a JOIN, in the same query. It works
          for "one" relations: a run has one project, the project has one dataset.
        - prefetch_related() runs one more query for a "many" relation, and Python joins
          the results. A run has many tags, so a JOIN would repeat each run once per tag.
        """
        return self.select_related('project__dataset', 'ml_model').prefetch_related('tags')


class TrainingJobQuerySet(models.QuerySet):
    def for_user(self, user):
        """Jobs in the user's own projects. A visitor who is not logged in has none."""
        if not user.is_authenticated:
            return self.none()
        return self.filter(project__owner=user)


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
