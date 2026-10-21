"""Train small neural networks on real datasets and save every result as a Run.

    python manage.py train_runs --username maryam

Nothing here is made up. Each run is a real scikit-learn MLPClassifier trained on a
real dataset, and the accuracy is measured on test data the network never saw while
training. The random seed is fixed, so running the command again gives the same numbers.
"""

import itertools
import warnings

import numpy as np
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils.text import slugify
from sklearn.datasets import load_breast_cancer, load_digits
from sklearn.exceptions import ConvergenceWarning
from sklearn.model_selection import train_test_split
from sklearn.neural_network import MLPClassifier
from sklearn.preprocessing import StandardScaler

from tracker.models import Dataset, ImageDataset, MLModel, Optimizer, Project, Run, Tag

RANDOM_STATE = 42
TEST_SIZE = 0.25
BATCH_SIZE = 32

DATASET_SPECS = [
    {
        'slug': 'breast-cancer',
        'name': 'Breast cancer diagnosis',
        'source': 'Breast Cancer Wisconsin (Diagnostic) dataset',
        'task': 'Classify a tumour as malignant or benign from 30 cell measurements.',
        'project_name': 'Breast cancer baseline',
        'loader': load_breast_cancer,
    },
    {
        'slug': 'digits',
        'name': 'Handwritten digits',
        'source': 'Optical Recognition of Handwritten Digits dataset',
        'task': 'Recognise which digit (0 to 9) is written in an 8x8 pixel image.',
        'project_name': 'Digits baseline',
        'loader': load_digits,
        # Images get their own kind of dataset, with a width and a height.
        'image_size': (8, 8),
    },
]

# (name, hidden layer sizes)
NETWORKS = [('MLP 32', '32'), ('MLP 64', '64'), ('MLP 128-64', '128,64')]
OPTIMIZERS = [Optimizer.SGD, Optimizer.ADAM]
LEARNING_RATES = [0.001, 0.01]
MAX_EPOCHS = 100

# The quick set trains only a few runs, for a fast try-out and for the tests.
QUICK_NETWORKS = NETWORKS[:1]
QUICK_LEARNING_RATES = LEARNING_RATES[1:]
QUICK_MAX_EPOCHS = 30


class Command(BaseCommand):
    help = 'Train neural networks on real datasets and save each result as a Run.'

    def add_arguments(self, parser):
        parser.add_argument('--username', required=True, help='User who will own the projects.')
        parser.add_argument(
            '--quick', action='store_true', help='Train only a few runs, for a fast try-out.'
        )

    def handle(self, *args, **options):
        owner = self.get_owner(options['username'])
        configurations = self.configurations(quick=options['quick'])
        max_epochs = QUICK_MAX_EPOCHS if options['quick'] else MAX_EPOCHS

        created_total = skipped_total = 0
        for spec in DATASET_SPECS:
            created, skipped = self.train_dataset(
                spec, owner, configurations, max_epochs, quick=options['quick']
            )
            created_total += created
            skipped_total += skipped

        self.stdout.write(
            self.style.SUCCESS(
                f'Done. Saved {created_total} new runs, '
                f'skipped {skipped_total} that already existed.'
            )
        )

    def get_owner(self, username):
        User = get_user_model()
        try:
            # get() returns exactly one object, and raises DoesNotExist if there is none.
            return User.objects.get(username=username)
        except User.DoesNotExist:
            raise CommandError(
                f'No user called "{username}". '
                'Create one first with: python manage.py createsuperuser'
            ) from None

    def configurations(self, quick):
        networks = QUICK_NETWORKS if quick else NETWORKS
        learning_rates = QUICK_LEARNING_RATES if quick else LEARNING_RATES
        return list(itertools.product(networks, OPTIMIZERS, learning_rates))

    def train_dataset(self, spec, owner, configurations, max_epochs, quick):
        data = spec['loader']()
        features, labels = data.data, data.target

        defaults = {
            'name': spec['name'],
            'source': spec['source'],
            'task': spec['task'],
            'samples': features.shape[0],
            'features': features.shape[1],
            'classes': len(np.unique(labels)),
        }
        model = Dataset
        if 'image_size' in spec:
            # Creating an ImageDataset creates its Dataset row as well.
            model = ImageDataset
            defaults['image_width'], defaults['image_height'] = spec['image_size']
        # update_or_create() looks the row up by the keyword arguments. If it exists, the
        # `defaults` are written to it. If not, it is created with both. The facts about a
        # dataset come from this code and the real data, so the database follows them.
        dataset, _ = model.objects.update_or_create(slug=spec['slug'], defaults=defaults)
        # get_or_create() only uses `defaults` when it creates the row. An existing project
        # belongs to the user, so it is left as it is.
        project, _ = Project.objects.get_or_create(
            owner=owner, name=spec['project_name'], defaults={'dataset': dataset}
        )

        # Split once, so every run on this dataset is judged on the same test data.
        # The scaler learns its statistics from the training data only.
        x_train, x_test, y_train, y_test = train_test_split(
            features, labels, test_size=TEST_SIZE, random_state=RANDOM_STATE, stratify=labels
        )
        scaler = StandardScaler().fit(x_train)
        x_train, x_test = scaler.transform(x_train), scaler.transform(x_test)

        self.stdout.write(
            self.style.MIGRATE_HEADING(f'{dataset.name} ({len(y_train)} train, {len(y_test)} test)')
        )

        # One query for every existing name, instead of one exists() query per run.
        existing_names = set(project.runs.values_list('name', flat=True))
        new_runs, run_tags = [], []
        skipped = 0
        for (network_name, layers), optimizer, learning_rate in configurations:
            # Quick runs use a lower epoch limit, so they get their own names and never
            # stand in for a full run.
            run_name = f'{slugify(network_name)}-{optimizer}-lr{learning_rate}'
            if quick:
                run_name += '-quick'
            if run_name in existing_names:
                skipped += 1
                continue

            network, _ = MLModel.objects.get_or_create(
                name=network_name, defaults={'hidden_layers': layers}
            )
            classifier = MLPClassifier(
                hidden_layer_sizes=network.layer_sizes,
                solver=optimizer,
                learning_rate_init=learning_rate,
                batch_size=BATCH_SIZE,
                max_iter=max_epochs,
                random_state=RANDOM_STATE,
            )
            with warnings.catch_warnings():
                # Stopping at the epoch limit is a normal result for a slow learning rate.
                warnings.simplefilter('ignore', ConvergenceWarning)
                classifier.fit(x_train, y_train)

            # Run(...) builds the object in Python only. Nothing is saved yet.
            run = Run(
                project=project,
                ml_model=network,
                name=run_name,
                optimizer=optimizer,
                learning_rate=learning_rate,
                batch_size=BATCH_SIZE,
                # scikit-learn and numpy return numpy numbers. They are converted to plain
                # Python numbers, because Run.save() validates, and the model's checks expect
                # ordinary values.
                epochs=int(classifier.n_iter_),
                accuracy=float(round(classifier.score(x_test, y_test) * 100, 2)),
                loss=float(round(classifier.loss_, 4)),
                notes=f'Trained with scikit-learn MLPClassifier, seed {RANDOM_STATE}.',
            )
            # bulk_create() below skips save(), so the checks that save() runs are run here.
            run.full_clean()
            layer_count = len(network.layer_sizes)
            tag_names = [
                Optimizer(optimizer).label,
                f'{layer_count} hidden layer{"s" if layer_count > 1 else ""}',
            ]
            new_runs.append(run)
            run_tags.append([Tag.objects.get_or_create(name=name)[0] for name in tag_names])
            self.stdout.write(
                f'  {run.name}: {run.accuracy_percent} accuracy, '
                f'loss {run.loss}, {run.epochs} epochs'
            )

        self.save_runs(project, new_runs, run_tags)
        return len(new_runs), skipped

    def save_runs(self, project, runs, run_tags):
        """Insert all the new runs, and their tags, in a few queries.

        bulk_create() is one INSERT for the whole list, instead of one per run. It skips
        save() and sends no signals, so: the runs were validated with full_clean() before,
        the tags are added through the many-to-many table in one more bulk_create(), and
        the project's summary is refreshed by hand.
        """
        if not runs:
            return
        # The three writes happen together or not at all. Runs saved without their tags
        # would never get them: the next train_runs skips runs whose names exist.
        with transaction.atomic():
            # On SQLite and PostgreSQL, bulk_create() sets the new ids on the objects, which
            # the tags need.
            Run.objects.bulk_create(runs)
            RunTag = Run.tags.through
            RunTag.objects.bulk_create(
                RunTag(run_id=run.pk, tag_id=tag.pk)
                for run, tags in zip(runs, run_tags, strict=True)
                for tag in tags
            )
            Project.refresh_summary(project.pk)
