from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from .models import User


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
    list_display = ('username', 'display_name', 'institution', 'is_staff')
    search_fields = (*DjangoUserAdmin.search_fields, 'display_name', 'institution')
