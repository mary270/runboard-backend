from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User

# UserAdmin gives the custom user the same admin screens as Django's built-in user,
# including the secure "change password" form.
admin.site.register(User, UserAdmin)
