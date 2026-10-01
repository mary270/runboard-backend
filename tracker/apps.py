from django.apps import AppConfig


class TrackerConfig(AppConfig):
    name = 'tracker'

    def ready(self):
        # Importing the module connects its receivers to the signals.
        from . import signals  # noqa: F401
