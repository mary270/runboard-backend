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
from django.urls import reverse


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

    slug = models.SlugField(unique=True)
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

    def get_absolute_url(self):
        return reverse('tracker:dataset_detail', args=[self.slug])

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


# A run counts as a top run at or above this test accuracy (percent).
TOP_ACCURACY = 98.0


class Run(TimeStampedModel):
    """One training run: the settings used and the results measured."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='runs')
    ml_model = models.ForeignKey(MLModel, on_delete=models.PROTECT, related_name='runs')
    name = models.CharField(max_length=100)
    optimizer = models.CharField(max_length=10, choices=Optimizer.choices)
    learning_rate = models.FloatField(validators=[MinValueValidator(0.0)])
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

    class Meta:
        ordering = ['-accuracy', 'name']
        constraints = [
            models.UniqueConstraint(fields=['project', 'name'], name='unique_run_name_per_project'),
        ]

    def __str__(self):
        return f'{self.name} ({self.accuracy_percent})'

    def get_absolute_url(self):
        return reverse('tracker:run_detail', args=[self.pk])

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
    """

    class Meta:
        proxy = True
        verbose_name = 'top run'
        ordering = ['-accuracy', 'epochs', 'name']
