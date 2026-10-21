"""Give every user who already exists a role.

New users get one from a signal (accounts/signals.py), but signals don't run for rows that
are already in the database. Superusers become Admins and everyone else a Researcher.

The groups' permissions are not set here. setup_roles() sets them after every migrate,
once all the permissions exist. A migration only creates the empty groups it needs.
"""

from django.db import migrations

ROLE_NAMES = ('Researcher', 'Reviewer', 'Admin')


def give_roles(apps, schema_editor):
    Group = apps.get_model('auth', 'Group')
    User = apps.get_model('accounts', 'User')
    researcher, _ = Group.objects.get_or_create(name='Researcher')
    admin, _ = Group.objects.get_or_create(name='Admin')
    for user in User.objects.exclude(groups__name__in=ROLE_NAMES):
        user.groups.add(admin if user.is_superuser else researcher)


class Migration(migrations.Migration):
    dependencies = [
        ('accounts', '0003_api_key'),
        ('auth', '0012_alter_user_first_name_max_length'),
    ]

    # Going back leaves the groups and memberships in place. They do no harm.
    operations = [migrations.RunPython(give_roles, migrations.RunPython.noop)]
