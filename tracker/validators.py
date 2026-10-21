"""Reusable field validators.

A validator is a function that raises ValidationError when a value is not acceptable.
Putting a rule here and attaching it to a model field means every place that validates the
model follows it: forms, the admin, and any code that calls full_clean(). Migrations point
at these functions by name, so they must keep their names.
"""

from django.core.exceptions import ValidationError


def validate_learning_rate(value):
    if value <= 0 or value > 1:
        raise ValidationError(
            'Enter a learning rate above 0 and at most 1.', code='invalid_learning_rate'
        )


def validate_run_name(value):
    if value != value.strip() or ' ' in value:
        raise ValidationError(
            'Use dashes instead of spaces, for example mlp-64-adam.', code='spaces_in_name'
        )
