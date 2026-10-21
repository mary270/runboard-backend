from django.contrib.auth.models import AbstractUser


class User(AbstractUser):
    """The project's user model.

    It adds nothing to Django's built-in user yet. It exists from the first migration
    because swapping the user model later, once other tables point at it, is very
    hard. Extra fields are added in a later PR.

    It doesn't override __str__: AbstractBaseUser already returns get_username(), which
    follows USERNAME_FIELD, so it keeps working if users ever log in with an email.
    """
