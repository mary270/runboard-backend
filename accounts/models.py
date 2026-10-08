import hashlib
import secrets

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models
from django.urls import reverse
from django.utils import timezone

# Every key starts with this, so a leaked key is easy to recognise, for example by a
# secret scanner.
API_KEY_PREFIX = 'rb_'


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

    @property
    def role(self):
        """Researcher, Reviewer or Admin (see accounts/roles.py), or None."""
        from .roles import role_of

        return role_of(self)


def hash_api_key(raw_key):
    """SHA-256 of a key, as hex.

    Passwords use a deliberately slow hash because people choose guessable ones. An API
    key is 32 random bytes, so it can't be guessed, and a fast hash is enough. It also
    has to be fast, because it runs on every request that carries a key.
    """
    return hashlib.sha256(raw_key.encode()).hexdigest()


class ApiKey(models.Model):
    """A key that lets a script act as its user, sent as "Authorization: Bearer <key>".

    Only a hash of the key is stored, like a password. The key itself is shown once, when
    it is created. If the database leaks, the hashes can't be used to log in.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='api_keys'
    )
    name = models.CharField(
        max_length=60, help_text='What uses this key, for example "laptop training script".'
    )
    # The start of the key, so the user can tell their keys apart.
    prefix = models.CharField(max_length=12, editable=False)
    hashed_key = models.CharField(max_length=64, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True, editable=False)
    revoked_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'API key'

    def __str__(self):
        return f'{self.name} ({self.prefix}…)'

    @classmethod
    def generate(cls, user, name):
        """Create a key for the user. Returns (ApiKey, raw_key).

        The raw key is not stored anywhere. The caller shows it once and then forgets it.
        """
        raw_key = API_KEY_PREFIX + secrets.token_urlsafe(32)
        api_key = cls.objects.create(
            user=user, name=name, prefix=raw_key[:10], hashed_key=hash_api_key(raw_key)
        )
        return api_key, raw_key

    @classmethod
    def find_active(cls, raw_key):
        """The key that matches, if it isn't revoked and its user is active. Otherwise None."""
        if not raw_key.startswith(API_KEY_PREFIX):
            return None
        return (
            cls.objects.select_related('user')
            .filter(hashed_key=hash_api_key(raw_key), revoked_at__isnull=True, user__is_active=True)
            .first()
        )

    @property
    def is_active(self):
        return self.revoked_at is None

    def revoke(self):
        self.revoked_at = timezone.now()
        self.save(update_fields=['revoked_at'])
