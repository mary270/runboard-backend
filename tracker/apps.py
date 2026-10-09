from django.apps import AppConfig


class TrackerConfig(AppConfig):
    name = 'tracker'

    def ready(self):
        from . import signals
        from .models import Run

        # Run and every proxy of it (TopRun): a proxy sends signals under its own name.
        # Finding the proxies here means a new one is covered without editing this list.
        for model in self.get_models():
            if model is Run or (model._meta.proxy and issubclass(model, Run)):
                signals.connect_run_receivers(model)
