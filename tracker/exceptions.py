"""RunBoard's own exceptions.

A custom exception is a class that inherits from Exception (or from another exception).
Its name says what went wrong, so code can catch exactly that problem with
`except IncompatibleRunsError:` and let anything else through.

There are two families here:

- RunBoardError and its subclasses are problems the user can fix, such as choosing two
  runs that can't be compared. A view catches them and shows the message.
- InvalidComparisonRequest inherits from Django's BadRequest. Django turns BadRequest,
  PermissionDenied, and Http404 raised in a view into a 400, 403, or 404 response, so the
  view doesn't catch it at all.
"""

from django.core.exceptions import BadRequest


class RunBoardError(Exception):
    """The base class for RunBoard's errors. `except RunBoardError` catches all of them."""

    default_message = 'Something went wrong.'

    def __init__(self, message=None):
        super().__init__(message or self.default_message)


class IncompatibleRunsError(RunBoardError):
    """Two runs that can't be compared, such as runs on different datasets."""

    default_message = 'These runs cannot be compared.'

    def __init__(self, message=None, *, left=None, right=None):
        super().__init__(message)
        # Extra details for the code that catches the error.
        self.left = left
        self.right = right


class InvalidComparisonRequest(BadRequest):
    """The address of a comparison is broken, for example ?a=abc. Django answers with a 400."""
