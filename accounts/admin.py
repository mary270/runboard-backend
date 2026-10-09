from django import forms
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.forms import AdminUserCreationForm, UserChangeForm

from .models import ApiKey, User
from .roles import DEFAULT_ROLE, ROLES, assign_role

ROLE_CHOICES = [(role, role) for role in ROLES]
ROLE_HELP = "Researcher: their own work. Reviewer: reads everyone's. Admin: this site."


class RoleChangeForm(UserChangeForm):
    """One role per user, chosen from a list, instead of ticking groups.

    Ticking groups would skip assign_role(), so is_staff would not follow the role, and two
    role groups at once would give the permissions of both.
    """

    role = forms.ChoiceField(choices=ROLE_CHOICES, help_text=ROLE_HELP)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['role'].initial = self.instance.role or DEFAULT_ROLE


class RoleCreationForm(AdminUserCreationForm):
    role = forms.ChoiceField(choices=ROLE_CHOICES, initial=DEFAULT_ROLE, help_text=ROLE_HELP)


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    """Django's user admin (including the secure password form), the profile fields, and
    the role.

    Permissions come only from roles here, so the groups and user_permissions fields are
    not on the form, and is_staff follows the role. A user who isn't a superuser can't make
    anyone a superuser, and can't change or delete a superuser's account (for example, to
    reset its password and log in as it).
    """

    form = RoleChangeForm
    add_form = RoleCreationForm
    fieldsets = (
        (None, {'fields': ('username', 'password')}),
        ('Personal info', {'fields': ('first_name', 'last_name', 'email')}),
        ('Profile', {'fields': ('display_name', 'institution', 'bio')}),
        ('Role and access', {'fields': ('role', 'is_active', 'is_staff', 'is_superuser')}),
        ('Important dates', {'fields': ('last_login', 'date_joined')}),
    )
    add_fieldsets = (
        *DjangoUserAdmin.add_fieldsets,
        ('Profile', {'fields': ('display_name', 'institution')}),
        ('Role', {'fields': ('role',)}),
    )
    list_display = ('username', 'display_name', 'institution', 'role', 'is_staff')
    # The role is a group, so the built-in "groups" filter filters by role.
    list_filter = ('groups', 'is_staff', 'is_superuser', 'is_active')
    search_fields = (*DjangoUserAdmin.search_fields, 'display_name', 'institution')

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('groups')

    @admin.display(description='Role')
    def role(self, user):
        return user.role or '-'

    def get_readonly_fields(self, request, obj=None):
        # is_staff is set by the role. The dates are records, not settings.
        fields = ['is_staff', 'last_login', 'date_joined']
        if not request.user.is_superuser:
            fields.append('is_superuser')
        return fields

    def has_change_permission(self, request, obj=None):
        if obj is not None and obj.is_superuser and not request.user.is_superuser:
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.is_superuser and not request.user.is_superuser:
            return False
        return super().has_delete_permission(request, obj)

    def save_related(self, request, form, formsets, change):
        """After the form is saved, give the user the chosen role, through assign_role()."""
        super().save_related(request, form, formsets, change)
        if 'role' in form.cleaned_data:
            assign_role(form.instance, form.cleaned_data['role'])


@admin.register(ApiKey)
class ApiKeyAdmin(admin.ModelAdmin):
    """Keys can be looked at here, but not created: the raw key is only shown to its owner."""

    list_display = ('name', 'user', 'prefix', 'created_at', 'last_used_at', 'revoked_at')
    list_filter = ('revoked_at',)
    search_fields = ('name', 'user__username', 'prefix')
    readonly_fields = ('user', 'prefix', 'created_at', 'last_used_at', 'revoked_at')
    exclude = ('hashed_key',)

    def has_add_permission(self, request):
        return False
