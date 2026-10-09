"""Roles: what each kind of user may do.

A role is a Django Group, and a group holds permissions. A user gets every permission of
their groups, and user.has_perm('tracker.add_run') checks them. Django creates four
permissions for every model (add, change, delete, view), and Run.Meta.permissions adds
one more, view_all_runs.

- Researcher: their own projects, runs and training jobs. Everyone who signs up.
- Reviewer: reads everything, from every user, and changes nothing. For a supervisor.
- Admin: all the tracker data, and the admin site, where people are given their roles.
  Admin is not superuser: it can't change permissions or groups, or make anyone a
  superuser, so the role can't grant itself more. Superusers (createsuperuser) can.

The groups are created after every `migrate` (setup_roles below), so they always match
this file.
"""

from django.apps import apps
from django.contrib.auth.management import create_permissions
from django.contrib.auth.models import Group, Permission

RESEARCHER = 'Researcher'
REVIEWER = 'Reviewer'
ADMIN = 'Admin'
ROLES = (RESEARCHER, REVIEWER, ADMIN)
DEFAULT_ROLE = RESEARCHER

READ = [
    'tracker.view_project',
    'tracker.view_run',
    'tracker.view_trainingjob',
]
WRITE = [
    'tracker.add_project',
    'tracker.change_project',
    'tracker.delete_project',
    'tracker.add_run',
    'tracker.change_run',
    'tracker.delete_run',
    'tracker.add_trainingjob',
]
SEE_EVERYONE = ['tracker.view_all_runs']

# Managing users in the admin site. Nothing from the auth app: with change_group or the
# *_permission permissions, an Admin could give a role (or itself) anything.
MANAGE_USERS = [
    'accounts.view_user',
    'accounts.add_user',
    'accounts.change_user',
    'accounts.delete_user',
    'accounts.view_apikey',
]

ROLE_PERMISSIONS = {
    RESEARCHER: READ + WRITE,
    REVIEWER: READ + SEE_EVERYONE,
    # Admin also gets every permission of the tracker app, see setup_roles().
    ADMIN: MANAGE_USERS,
}
# The apps whose permissions must exist before the groups are set up.
PERMISSION_APPS = ('tracker', 'accounts', 'auth')


def _permissions(names):
    """Permission rows for 'app_label.codename' names. A missing one is an error."""
    found = []
    for name in names:
        app_label, codename = name.split('.')
        found.append(Permission.objects.get(content_type__app_label=app_label, codename=codename))
    return found


def setup_roles(**kwargs):
    """Create the three groups and give each exactly its permissions.

    Connected to post_migrate. Django creates the permissions in post_migrate too, app by
    app, so the tracker's may not exist yet when this runs. create_permissions() makes
    sure they do. It is safe to run any number of times.
    """
    for label in PERMISSION_APPS:
        create_permissions(apps.get_app_config(label), verbosity=0)

    for role, names in ROLE_PERMISSIONS.items():
        group, _ = Group.objects.get_or_create(name=role)
        permissions = _permissions(names)
        if role == ADMIN:
            permissions += list(Permission.objects.filter(content_type__app_label='tracker'))
        group.permissions.set(permissions)


def role_of(user):
    """The user's role name, or None. A superuser is always an Admin."""
    if user.is_superuser:
        return ADMIN
    names = {group.name for group in user.groups.all()}
    # The most powerful role wins if someone was put in two groups by hand.
    for role in (ADMIN, REVIEWER, RESEARCHER):
        if role in names:
            return role
    return None


def assign_role(user, role):
    """Give the user exactly one role. Admins can also log in to the admin site."""
    if role not in ROLES:
        raise ValueError(f'Unknown role "{role}". Choose one of: {", ".join(ROLES)}.')
    user.groups.remove(*Group.objects.filter(name__in=ROLES))
    user.groups.add(Group.objects.get(name=role))
    if not user.is_superuser:
        user.is_staff = role == ADMIN
        user.save(update_fields=['is_staff'])
    # has_perm() keeps the permissions it has looked up. Forget them, so the new role
    # counts straight away on this same object.
    for cache in ('_perm_cache', '_user_perm_cache', '_group_perm_cache'):
        user.__dict__.pop(cache, None)
