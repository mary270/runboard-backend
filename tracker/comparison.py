"""Comparing two runs side by side."""

from dataclasses import dataclass

from .exceptions import IncompatibleRunsError


@dataclass(frozen=True)
class ComparisonRow:
    label: str
    left: object
    right: object
    # 'left' or 'right' when one value is better, otherwise None.
    better: str | None = None


def _better(left, right, *, higher_is_better):
    if left is None or right is None or left == right:
        return None
    left_wins = left > right if higher_is_better else left < right
    return 'left' if left_wins else 'right'


def compare_runs(left, right):
    """The rows of a side-by-side comparison of two runs.

    Raises IncompatibleRunsError when the comparison would mean nothing: the same run twice,
    or runs on different datasets, whose accuracies measure different tasks.
    """
    if left.pk == right.pk:
        raise IncompatibleRunsError('Choose two different runs to compare.', left=left, right=right)
    left_dataset, right_dataset = left.project.dataset, right.project.dataset
    if left_dataset != right_dataset:
        raise IncompatibleRunsError(
            f'"{left.name}" was trained on {left_dataset.name} and "{right.name}" on '
            f'{right_dataset.name}. Only runs on the same dataset can be compared.',
            left=left,
            right=right,
        )
    return [
        ComparisonRow('Project', left.project.name, right.project.name),
        ComparisonRow('Model', left.ml_model.name, right.ml_model.name),
        ComparisonRow('Optimizer', left.get_optimizer_display(), right.get_optimizer_display()),
        ComparisonRow('Learning rate', left.learning_rate, right.learning_rate),
        ComparisonRow('Batch size', left.batch_size, right.batch_size),
        ComparisonRow('Epochs', left.epochs, right.epochs),
        ComparisonRow(
            'Accuracy',
            left.accuracy,
            right.accuracy,
            _better(left.accuracy, right.accuracy, higher_is_better=True),
        ),
        ComparisonRow(
            'Loss', left.loss, right.loss, _better(left.loss, right.loss, higher_is_better=False)
        ),
    ]
