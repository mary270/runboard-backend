from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from .models import ApiKey, User


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    """Django's user admin (including the secure password form) plus the profile fields."""

    fieldsets = (
        *DjangoUserAdmin.fieldsets,
        ('Profile', {'fields': ('display_name', 'institution', 'bio')}),
    )
    add_fieldsets = (
        *DjangoUserAdmin.add_fieldsets,
        ('Profile', {'fields': ('display_name', 'institution')}),
    )
    list_display = ('username', 'display_name', 'institution', 'role', 'is_staff')
    # The role is a group, so the built-in "groups" filter filters by role.
    list_filter = ('groups', 'is_staff', 'is_superuser', 'is_active')

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('groups')

    @admin.display(description='Role')
    def role(self, user):
        return user.role or '-'

    search_fields = (*DjangoUserAdmin.search_fields, 'display_name', 'institution')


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
