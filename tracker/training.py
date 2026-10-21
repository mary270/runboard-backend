"""Training a small neural network on a real dataset.

Used by the train_runs command and by the background training task, so both measure
results in exactly the same way: the same split, the same scaling, the same seed.
"""

import warnings
from dataclasses import dataclass

from sklearn.datasets import load_breast_cancer, load_digits
from sklearn.exceptions import ConvergenceWarning
from sklearn.model_selection import train_test_split
from sklearn.neural_network import MLPClassifier
from sklearn.preprocessing import StandardScaler

from .exceptions import RunBoardError

RANDOM_STATE = 42
TEST_SIZE = 0.25
BATCH_SIZE = 32

# The datasets RunBoard can train on, by Dataset.slug.
LOADERS = {'breast-cancer': load_breast_cancer, 'digits': load_digits}


class NoTrainingDataError(RunBoardError):
    """The dataset has no data RunBoard can train on."""


@dataclass(frozen=True)
class Split:
    x_train: object
    x_test: object
    y_train: object
    y_test: object


@dataclass(frozen=True)
class Result:
    epochs: int
    accuracy: float
    loss: float


def load(slug):
    """The scikit-learn dataset for a Dataset slug."""
    try:
        return LOADERS[slug]()
    except KeyError:
        raise NoTrainingDataError(f'There is no training data for the dataset "{slug}".') from None


def split(data):
    """Split once, so every run on a dataset is judged on the same test data.

    The scaler learns its statistics from the training data only.
    """
    x_train, x_test, y_train, y_test = train_test_split(
        data.data, data.target, test_size=TEST_SIZE, random_state=RANDOM_STATE, stratify=data.target
    )
    scaler = StandardScaler().fit(x_train)
    return Split(scaler.transform(x_train), scaler.transform(x_test), y_train, y_test)


def fit(data_split, layer_sizes, optimizer, learning_rate, max_epochs):
    """Train one MLPClassifier and measure it on the test data.

    scikit-learn and numpy return numpy numbers. They are converted to plain Python numbers,
    because Run.save() validates, and the model's checks expect ordinary values.
    """
    classifier = MLPClassifier(
        hidden_layer_sizes=tuple(layer_sizes),
        solver=optimizer,
        learning_rate_init=learning_rate,
        batch_size=BATCH_SIZE,
        max_iter=max_epochs,
        random_state=RANDOM_STATE,
    )
    with warnings.catch_warnings():
        # Stopping at the epoch limit is a normal result for a slow learning rate.
        warnings.simplefilter('ignore', ConvergenceWarning)
        classifier.fit(data_split.x_train, data_split.y_train)
    return Result(
        epochs=int(classifier.n_iter_),
        accuracy=float(round(classifier.score(data_split.x_test, data_split.y_test) * 100, 2)),
        loss=float(round(classifier.loss_, 4)),
    )
