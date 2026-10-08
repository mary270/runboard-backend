from django.contrib.auth.models import AbstractUser
from django.db import models
from django.urls import reverse


class User(AbstractUser):
    """The project's user model.

    It extends Django's AbstractUser, so it keeps everything the built-in user has
    (username, password, email, permissions) and adds a few optional profile fields.
    The fields are blank by default, so adding them filled the existing users with empty
    text.

    It doesn't override __str__: AbstractBaseUser already returns get_username(), which
    follows USERNAME_FIELD, so it keeps working if users ever log in with an email.
    """

    display_name = models.CharField(max_length=60, blank=True)
    institution = models.CharField(max_length=100, blank=True)
    bio = models.TextField(blank=True)

    def get_absolute_url(self):
        return reverse('accounts:profile')

    def get_short_name(self):
        """The name to show in the interface. Overrides the built-in method.

        AbstractUser returns the first name here. This project shows the display name,
        and falls back to the username so there is always something to show.
        """
        return self.display_name or self.username
