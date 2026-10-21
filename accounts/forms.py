from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm

from config.forms import TailwindFormMixin

from .models import ApiKey, User


class LoginForm(TailwindFormMixin, AuthenticationForm):
    """Django's login form, with the project's styling.

    AuthenticationForm checks the username and password with authenticate(), and
    reports a wrong password without saying which of the two was wrong.
    """


class SignUpForm(TailwindFormMixin, UserCreationForm):
    """Django's sign-up form, pointed at the project's own User model.

    UserCreationForm hashes the password and runs the password rules from
    AUTH_PASSWORD_VALIDATORS. It is written for Django's built-in user, so the Meta
    class names our model instead.
    """

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ('username',)


class ProfileForm(TailwindFormMixin, forms.ModelForm):
    """Edit the profile fields of a user. The username and password are not on this form."""

    class Meta:
        model = User
        fields = ['display_name', 'institution', 'bio']
        widgets = {'bio': forms.Textarea(attrs={'rows': 4})}
        help_texts = {
            'display_name': 'Shown in the header instead of your username.',
        }


class ApiKeyForm(TailwindFormMixin, forms.ModelForm):
    class Meta:
        model = ApiKey
        fields = ['name']
