from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from accounts.roles import ROLES, assign_role

# The command takes the role in lower case: set_role maryam reviewer.
CHOICES = {role.lower(): role for role in ROLES}


class Command(BaseCommand):
    help = 'Give a user a role: researcher, reviewer, or admin.'

    def add_arguments(self, parser):
        parser.add_argument('username')
        parser.add_argument('role', choices=sorted(CHOICES))

    def handle(self, *args, username, role, **options):
        User = get_user_model()
        try:
            user = User.objects.get(username=username)
        except User.DoesNotExist as error:
            raise CommandError(f'There is no user called "{username}".') from error
        assign_role(user, CHOICES[role])
        self.stdout.write(self.style.SUCCESS(f'{username} is now a {CHOICES[role]}.'))
