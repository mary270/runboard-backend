"""The Celery app.

Celery runs functions ("tasks") in a separate worker process, so a slow job such as
training a network doesn't keep a web request waiting. The web process puts a message on
a queue in the broker (Redis), and a worker takes it from there and runs the task.

    web request --task.delay(job_id)--> Redis queue --> celery worker runs the task

Start a worker in its own terminal (--pool=solo because Celery's default pool doesn't work
on Windows):

    celery -A config worker --pool=solo --loglevel=info
"""

import os

from celery import Celery

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

app = Celery('config')
# Every Django setting that starts with CELERY_ configures Celery: CELERY_BROKER_URL is
# Celery's broker_url, and so on.
app.config_from_object('django.conf:settings', namespace='CELERY')
# Find tasks.py in every installed app.
app.autodiscover_tasks()
