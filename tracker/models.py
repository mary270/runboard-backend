"""Database tables for the tracker.

Each class is a table and each attribute is a column. Django reads these classes to
write the migrations that create the tables.

    User --owns--> Project --has many--> Run <--uses-- MLModel
                      |                   |
                      |                   +--many-to-many-- Tag
                      +--trained on--> Dataset
"""

import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils.text import slugify

from .managers import (
    TOP_ACCURACY,
    ProjectQuerySet,
    RunManager,
    TopRunManager,
    TrainingJobQuerySet,
)
from .validators import validate_learning_rate, validate_run_name


class TimeStampedModel(models.Model):
    """An abstract base class: fields shared by several models, written once.

    abstract = True means Django makes no table for this class. Each model that
    inherits from it gets these columns in its own table.
    """

    # auto_now_add sets the date once, when the row is created.
    created_at = models.DateTimeField(auto_now_add=True)
    # auto_now sets it again on every save(). QuerySet.update() does not call save(),
    # so it does not refresh this column.
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Dataset(models.Model):
    """A real dataset the experiments are trained on."""

    # Blank is allowed: save() builds the slug from the name when none is given.
    slug = models.SlugField(unique=True, blank=True)
    name = models.CharField(max_length=100)
    source = models.CharField(max_length=200)
    task = models.CharField(max_length=200)
    samples = models.PositiveIntegerField()
    features = models.PositiveIntegerField()
    classes = models.PositiveIntegerField()

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        """Fill in the slug from the name if there is none, then save as usual."""
        if not self.slug:
            self.slug = self._unique_slug()
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('tracker:dataset_detail', args=[self.slug])

    def _unique_slug(self):
        """slugify(name), or slugify(name)-2, -3 and so on if that slug is already taken.

        The name can be longer than the slug field allows (100 against 50 characters), so
        the slug is cut to fit, leaving room for the -N suffix. Otherwise it would save,
        and then full_clean() and the admin would refuse the dataset.
        """
        max_length = self._meta.get_field('slug').max_length
        base = (slugify(self.name) or 'dataset')[:max_length].strip('-')
        slug, number = base, 2
        while Dataset.objects.filter(slug=slug).exclude(pk=self.pk).exists():
            suffix = f'-{number}'
            slug = base[: max_length - len(suffix)].strip('-') + suffix
            number += 1
        return slug

    @property
    def is_binary(self):
        """True when the task has two classes, such as malignant or benign."""
        return self.classes == 2

    @property
    def image_size(self):
        """(width, height) in pixels if this is an image dataset, otherwise None.

        A child row is found through the reverse one-to-one link `imagedataset`. When
        there is none, Django raises ImageDataset.DoesNotExist.
        """
        try:
            image_dataset = self.imagedataset
        except ImageDataset.DoesNotExist:
            return None
        return image_dataset.image_width, image_dataset.image_height


class ImageDataset(Dataset):
    """A dataset made of images.

    This is multi-table inheritance: ImageDataset has its own table with only the extra
    columns, linked one-to-one to the Dataset row. Creating an ImageDataset creates both
    rows, and every ImageDataset is also a Dataset. A table of numbers, such as the breast
    cancer data, stays a plain Dataset.
    """

    image_width = models.PositiveIntegerField()
    image_height = models.PositiveIntegerField()

    def clean(self):
        """A rule across fields: one feature per pixel, so width x height = features."""
        super().clean()
        if self.image_width and self.image_height and self.features:
            if self.pixels != self.features:
                raise ValidationError(
                    {
                        'features': (
                            f'{self.image_width}x{self.image_height} images have {self.pixels} '
                            f'features (one per pixel), not {self.features}.'
                        )
                    },
                    code='features_do_not_match_image_size',
                )

    @property
    def pixels(self):
        return self.image_width * self.image_height


# Whole numbers above 0 (no leading zero), separated by commas: "64" or "128,64".
HIDDEN_LAYERS_PATTERN = re.compile(r'[1-9][0-9]*(,[1-9][0-9]*)*')


class MLModel(models.Model):
    """A neural network shape, for example a single hidden layer of 64 units."""

    name = models.CharField(max_length=50, unique=True)
    hidden_layers = models.CharField(
        max_length=50,
        help_text='Comma-separated sizes of the hidden layers, for example "128,64".',
    )

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    def clean(self):
        """hidden_layers must be whole numbers above 0, separated by commas, like "128,64".

        layer_sizes turns them into numbers, so a value such as "wide" or "128,64," would
        save and then crash training. Forms and the admin call clean() through full_clean(),
        so such values are refused there, next to the field.
        """
        super().clean()
        if not HIDDEN_LAYERS_PATTERN.fullmatch(self.hidden_layers or ''):
            raise ValidationError(
                {'hidden_layers': 'Enter layer sizes above 0 separated by commas, like 128,64.'},
                code='invalid_hidden_layers',
            )

    @property
    def layer_sizes(self):
        """The hidden layer sizes as numbers, for example (128, 64)."""
        return tuple(int(size) for size in self.hidden_layers.split(','))


class Project(TimeStampedModel):
    """A group of runs on one dataset, owned by one user."""

    # on_delete=CASCADE: deleting the owner deletes their projects.
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='projects'
    )
    # on_delete=PROTECT: a dataset that projects use cannot be deleted.
    dataset = models.ForeignKey(Dataset, on_delete=models.PROTECT, related_name='projects')
    name = models.CharField(max_length=100)
    # A summary of the project's runs, kept up to date by the signals in signals.py. It is
    # stored so that listing projects does not need two queries for every project.
    run_count = models.PositiveIntegerField(default=0, editable=False)
    best_accuracy = models.FloatField(null=True, blank=True, editable=False)

    # as_manager() turns the QuerySet into a manager, so Project.objects.for_user(user) works.
    objects = ProjectQuerySet.as_manager()

    class Meta:
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(fields=['owner', 'name'], name='unique_project_name_per_owner'),
        ]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse('tracker:project_detail', args=[self.pk])

    @property
    def best_run(self):
        """The run with the highest accuracy, or None if the project has no runs.

        Runs often tie on accuracy, and the database returns tied rows in no fixed order,
        so this sorts exactly like the runs tables do (Run.Meta.ordering: accuracy, then
        name). The pages and this property then always agree on which run is best.
        """
        return self.runs.order_by(*Run._meta.ordering).first()

    @classmethod
    def refresh_summary(cls, project_id):
        """Recalculate run_count and best_accuracy from the project's runs.

        The signals call this after a run is saved or deleted. Call it by hand after
        bulk_create() or QuerySet.update(), which send no signals. It takes an id and uses
        update() on a filter, so it is harmless if the project no longer exists, and it does
        not change the project's updated_at.
        """
        # aggregate() asks the database for both numbers in one query, and returns a
        # dictionary: {'count': 3, 'best': 97.5}. Max() of no rows is None.
        summary = Run.objects.filter(project_id=project_id).aggregate(
            count=models.Count('pk'), best=models.Max('accuracy')
        )
        cls.objects.filter(pk=project_id).update(
            run_count=summary['count'], best_accuracy=summary['best']
        )


class Tag(models.Model):
    """A label that can be put on many runs."""

    name = models.CharField(max_length=50, unique=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Optimizer(models.TextChoices):
    """The allowed optimizers. Each choice is a stored value and a display label."""

    SGD = 'sgd', 'SGD'
    ADAM = 'adam', 'Adam'


class Run(TimeStampedModel):
    """One training run: the settings used and the results measured."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='runs')
    ml_model = models.ForeignKey(MLModel, on_delete=models.PROTECT, related_name='runs')
    name = models.CharField(max_length=100, validators=[validate_run_name])
    optimizer = models.CharField(max_length=10, choices=Optimizer.choices)
    learning_rate = models.FloatField(validators=[validate_learning_rate])
    batch_size = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    epochs = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    accuracy = models.FloatField(
        validators=[MinValueValidator(0.0), MaxValueValidator(100.0)],
        help_text='Percent correct on the test set, from 0 to 100.',
    )
    # null=True: the database may store NULL, for runs that never recorded a loss.
    # blank=True: forms may leave it empty.
    loss = models.FloatField(null=True, blank=True, validators=[MinValueValidator(0.0)])
    # For text, Django stores an empty string rather than NULL, so only blank=True.
    notes = models.TextField(blank=True)
    tags = models.ManyToManyField(Tag, blank=True, related_name='runs')

    # The first manager on a model is its default manager. Related managers such as
    # project.runs are built from it, so they have for_user(), top(), and on_dataset() too.
    objects = RunManager()

    class Meta:
        ordering = ['-accuracy', 'name']
        # A custom permission, next to the four Django makes (add, change, delete, view).
        # The Reviewer and Admin roles have it (accounts/roles.py).
        permissions = [
            ('view_all_runs', "Can see every user's projects, runs and training jobs"),
        ]
        constraints = [
            models.UniqueConstraint(fields=['project', 'name'], name='unique_run_name_per_project'),
            # Database-level checks. They protect the table even from code that skips
            # validation, such as bulk_create() or QuerySet.update().
            models.CheckConstraint(
                condition=Q(accuracy__gte=0) & Q(accuracy__lte=100),
                name='run_accuracy_between_0_and_100',
                violation_error_message='Accuracy must be between 0 and 100.',
            ),
            models.CheckConstraint(
                condition=Q(learning_rate__gt=0) & Q(learning_rate__lte=1),
                name='run_learning_rate_above_0_up_to_1',
                violation_error_message='The learning rate must be above 0 and at most 1.',
            ),
            models.CheckConstraint(
                condition=Q(batch_size__gte=1) & Q(epochs__gte=1),
                name='run_batch_size_and_epochs_at_least_1',
                violation_error_message='The batch size and the epochs must be at least 1.',
            ),
            models.CheckConstraint(
                condition=Q(loss__isnull=True) | Q(loss__gte=0),
                name='run_loss_not_negative',
                violation_error_message='The loss cannot be negative.',
            ),
        ]

    def __str__(self):
        return f'{self.name} ({self.accuracy_percent})'

    def save(self, *args, **kwargs):
        """Tidy the name, check every rule, then save.

        Tidying comes first, so the checks see the final value. full_clean() is not called
        by save() on its own. Calling it here means every Run.objects.create() and save() is
        validated, not just the ones that come from a form. bulk_create() and update() still
        skip this method, which is why the database constraints above exist.
        """
        self.name = self.name.strip()
        self.full_clean()
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('tracker:run_detail', args=[self.pk])

    def clean(self):
        """A rule that involves more than one field, or another model.

        full_clean() calls this after the fields are checked. An error given as a
        dictionary is attached to that field, so forms and the admin show it there.
        """
        super().clean()
        if self.project_id and self.batch_size is not None:
            samples = self.project.dataset.samples
            if self.batch_size > samples:
                raise ValidationError(
                    {
                        'batch_size': (
                            f'The batch size ({self.batch_size}) is larger than the number of '
                            f'samples in this dataset ({samples}).'
                        )
                    },
                    code='batch_size_too_large',
                )

    @property
    def accuracy_percent(self):
        return f'{self.accuracy:.1f}%'

    @property
    def is_top(self):
        return self.accuracy >= TOP_ACCURACY


class TopRun(Run):
    """A proxy model: the same table and rows as Run, with different Python behaviour.

    proxy = True means no new table. A proxy can have its own default ordering, methods,
    and admin page. Here the admin lists only the top runs, ranked by accuracy and then by
    fewest epochs, which is not how Run orders its rows.

    Its manager starts from the top runs only, so TopRun.objects lists only them, and the
    admin, which uses the default manager, does too.
    """

    objects = TopRunManager()

    class Meta:
        proxy = True
        verbose_name = 'top run'
        ordering = ['-accuracy', 'epochs', 'name']


class TrainingJob(TimeStampedModel):
    """A request to train a network in the background, and what became of it.

    The web page creates the job and hands its id to a Celery task. The task trains the
    network in a separate worker process, saves the Run, and records the outcome here, so
    the page can show the progress.
    """

    class Status(models.TextChoices):
        QUEUED = 'queued', 'Queued'
        RUNNING = 'running', 'Running'
        SUCCEEDED = 'succeeded', 'Succeeded'
        FAILED = 'failed', 'Failed'

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='training_jobs')
    ml_model = models.ForeignKey(MLModel, on_delete=models.PROTECT, related_name='training_jobs')
    optimizer = models.CharField(max_length=10, choices=Optimizer.choices)
    learning_rate = models.FloatField(validators=[validate_learning_rate])
    max_epochs = models.PositiveIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(500)],
        help_text='Training stops earlier if the loss stops improving.',
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    # The id Celery gave the task, to find it in the worker's log.
    task_id = models.CharField(max_length=255, blank=True)
    # The run the job created. SET_NULL: deleting the run keeps the job's history.
    run = models.OneToOneField(
        Run, null=True, blank=True, on_delete=models.SET_NULL, related_name='training_job'
    )
    error = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    objects = TrainingJobQuerySet.as_manager()

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'Job {self.pk}: {self.ml_model} on {self.project} ({self.get_status_display()})'

    def get_absolute_url(self):
        return reverse('tracker:training_job_detail', args=[self.pk])

    @property
    def is_finished(self):
        return self.status in {self.Status.SUCCEEDED, self.Status.FAILED}

    @property
    def run_name(self):
        """A name for the run, unique because it includes the job's id."""
        return f'{slugify(self.ml_model.name)}-{self.optimizer}-lr{self.learning_rate}-job{self.pk}'
