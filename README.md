# RunBoard Backend

The Django backend for [RunBoard](https://github.com/mary270/runboard), my ML experiment tracker. It stores training runs in a real database, with user accounts, instead of in the browser.

## What it does

- **Real results only.** Every run comes from a real scikit-learn neural network trained on a real dataset (breast cancer diagnosis and handwritten digits), measured on test data it never saw.
- **Accounts.** Sign up, log in, edit a profile. Each user only sees their own projects and runs.
- **Roles.** Researchers work on their own data, Reviewers (such as a supervisor) read everyone's without changing anything, and Admins manage the users.
- **Robust.** Rate limits on logins, sign-ups, and the API, logs of what matters, training jobs that can't get stuck, a health check, and production settings checked in CI.
- **Projects and runs.** Group runs by dataset, add, edit, and delete runs, filter them, see the top runs, and compare two runs side by side.
- **Background training.** Choose a network and train it in the background with Celery. The job page shows the progress, and the result is saved as a run.
- **An API for scripts.** Create an API key on your profile, and a training script on another computer can send its results (`scripts/post_run.py`).
- **Built to learn Django.** Each feature was built in its own small PR, one Django topic at a time (see [How it was built](#how-it-was-built)).

## Contents

- [Why a backend](#why-a-backend)
- [Tech stack](#tech-stack)
- [Getting started](#getting-started)
- [Project structure](#project-structure)
- [How it was built](#how-it-was-built): the PRs, and where each topic of the assignment is
- [Django concepts used](#django-concepts-used): every concept, and the files that show it
- [The database](#the-database)
- [The real data](#the-real-data)
- [Robustness](#robustness)
- [Tests](#tests)
- [Linting and CI](#linting-and-ci)
- [What I would change for production](#what-i-would-change-for-production)

## Why a backend

The React version of RunBoard keeps everything in the browser's localStorage. That means the runs only exist in one browser on one computer, there are no user accounts, and clearing the browser data deletes everything. This backend moves the data into a database on the server, so each user can log in and see their own projects and runs from anywhere.

## Tech stack

| Tool | Why I used it |
|---|---|
| Python 3.12 | The language Django runs on |
| Django 6.1 | Comes with most of what a backend needs built in: ORM, migrations, admin, authentication, forms, and templates |
| SQLite | A single-file database that ships with Python, so there is nothing to install. Django's ORM means switching to PostgreSQL later only changes the settings |
| python-dotenv | Loads settings such as the secret key from a local `.env` file, so secrets stay out of the code |
| scikit-learn | Trains small neural networks on real datasets, so every run in the database is a real result |
| Django REST Framework | The API the React frontend uses: serializers, viewsets, permissions, pagination, and throttling, plus a browsable API to try it in the browser |
| Celery | Runs the training jobs in a separate worker process, so the web page never waits for them |
| Redis | The broker: the queue where Celery's task messages wait for a worker |
| Ruff | Linter and formatter, with Django-specific rules turned on |
| GitHub Actions | Runs lint, Django's checks, and the tests on every pull request |

## Getting started

You need **Python 3.12 or newer**.

```bash
git clone https://github.com/mary270/runboard-backend.git
cd runboard-backend

# Create and activate a virtual environment
python -m venv .venv
.venv\Scripts\activate        # Windows
source .venv/bin/activate     # macOS / Linux

# Install the packages
pip install -r requirements-dev.txt

# Local settings: turns on DEBUG for development (see "Settings" below)
copy .env.example .env        # Windows
cp .env.example .env          # macOS / Linux

# Create the database tables
python manage.py migrate

# Create an admin account for yourself
python manage.py createsuperuser

# Train real models and save the results (takes about half a minute)
python manage.py train_runs --username <your username>

# Start the server
python manage.py runserver
```

Then open http://localhost:8000. The admin site is at http://localhost:8000/admin/.

Until you run `train_runs`, the database is empty and the pages say so.

Projects and runs belong to the user they were trained for, and you only see your own. Log in (or sign up on the site) with the same username you gave to `train_runs`.

**Background training (optional).** The **Train a network** button needs a Celery worker in a second terminal:

```bash
celery -A config worker --pool=solo --loglevel=info
```

It expects Redis on `localhost:6379`. Without Redis, put `CELERY_BROKER_URL=filesystem://` in `.env` first (both the server and the worker read it). See [Background training with Celery](#background-training-with-celery).

### Running with the React frontend

The React app ([mary270/runboard](https://github.com/mary270/runboard)) uses this backend through the REST API. Run both, each in its own terminal:

```bash
# Terminal 1, in runboard-backend
python manage.py runserver

# Terminal 2, in runboard
npm run dev
```

Then open the React app at http://localhost:5173. Vite's dev server forwards every `/api/` request to Django on port 8000 (a proxy). To the browser, the page and the API are then **one site**:

- the session cookie Django sets at login is sent with every API request, with no cross-site cookie settings
- the CSRF check sees the request's `Origin` (`http://localhost:5173`) match its `Host`, so no extra setting is needed
- there are no cross-origin (CORS) requests, so no CORS package is needed

This needs the proxy to keep the browser's `Host` header (`changeOrigin: false` in the frontend's `vite.config.js`). Vite's shorthand, `'/api': 'http://127.0.0.1:8000'`, rewrites it to `127.0.0.1:8000`, and Django then refuses every POST with "CSRF Failed: Origin checking failed", because the `Origin` no longer matches the `Host` it sees.

**A frontend on its own site.** If the built React app is served from another domain than the API, add it to `DJANGO_CSRF_TRUSTED_ORIGINS`, with its scheme (`https://runboard.example.com`). Otherwise every POST it sends is refused as cross-site, even with a valid CSRF token.

### Settings

The defaults in `config/settings.py` are the safe ones for a server: `DEBUG` is off, so a server started without its settings shows no debug pages and refuses to start without a real secret key. For local development, copy `.env.example` to `.env` (one of the steps above), which turns `DEBUG` on. The `.env` file is ignored by git.

| Variable | What it does | Default |
|---|---|---|
| `DJANGO_SECRET_KEY` | Secret used to sign cookies and tokens. Required when `DJANGO_DEBUG` is false: the site refuses to start without it | A development-only key, only when `DJANGO_DEBUG` is true |
| `DJANGO_DEBUG` | `true` shows detailed error pages. Only for development | `false` (`.env.example` sets `true`) |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated host names the site can be served from | `localhost,127.0.0.1` |
| `DJANGO_DB_PATH` | Another SQLite file to use instead of `db.sqlite3`. The frontend's end-to-end test uses it to run against a fresh database | `db.sqlite3` in the project folder |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Comma-separated sites, with their scheme, that may send POSTs from another domain (a React app on its own site). Not needed with the Vite dev server | empty |
| `CELERY_BROKER_URL` | Where Celery's queue is: Redis, RabbitMQ (`amqp://...`), or `filesystem://` | `redis://localhost:6379/0` |
| `CELERY_TASK_ALWAYS_EAGER` | `true` runs background tasks inside the request, with no worker | `false` |
| `RUNBOARD_API_KEY` | Read by `scripts/post_run.py`, not by the server: your API key | None |
| `LOG_LEVEL` | How much is logged: `DEBUG`, `INFO`, `WARNING`, or `ERROR` | `INFO` |
| `TRAINING_TIME_LIMIT` | The longest a training job may run, in seconds | `600` |
| `TRAINING_QUEUE_TIMEOUT` | How long a job may wait for a worker, in seconds | `3600` |
| `DJANGO_NUM_PROXIES` | How many proxies add to `X-Forwarded-For`, so the rate limits count the real client | `0` (header ignored) |
| `DJANGO_BEHIND_TLS_PROXY` | `true` when a proxy ends TLS, so Django trusts `X-Forwarded-Proto` | `false` |
| `DJANGO_SECURE_SSL_REDIRECT`, `DJANGO_HSTS_SECONDS`, `DJANGO_HSTS_PRELOAD` | https settings, used only when `DJANGO_DEBUG` is false | `true`, `3600`, `false` |

### Commands

| Command | What it does |
|---|---|
| `python manage.py runserver` | Starts the development server |
| `python manage.py makemigrations` | Writes migration files after a model changes |
| `python manage.py migrate` | Applies migrations to the database |
| `python manage.py createsuperuser` | Creates an admin account |
| `python manage.py train_runs --username <name>` | Trains real networks and saves each result as a run. Add `--quick` for a fast try-out |
| `python manage.py set_role <username> <researcher, reviewer, or admin>` | Gives a user a role (see "Roles") |
| `python manage.py refresh_summaries` | Recalculates every project's run count and best accuracy, and fixes the wrong ones |
| `celery -A config worker --pool=solo --loglevel=info` | Starts a Celery worker, which runs the background training jobs (see "Background training with Celery") |
| `celery -A config beat` | Starts Celery beat, which sends the scheduled tasks (the nightly summary repair, and the stuck-job check every 10 minutes) |
| `python manage.py sqlmigrate tracker 0001` | Prints the SQL a migration will run |
| `python manage.py test` | Runs the tests |
| `python manage.py check` | Checks the project for configuration problems |
| `ruff check .` | Runs the linter |
| `ruff format .` | Formats the code |

## Project structure

```
config/        The Django project: settings, root URLs, WSGI and ASGI entry points, the
               Celery app (config/celery.py), and the rate limiter (config/ratelimit.py)
accounts/      App for users: the custom user model, the login, logout, and sign-up pages,
               API keys, and the API key middleware (accounts/middleware.py)
  roles.py             The roles (Researcher, Reviewer, Admin) and their permissions
  signals.py           Gives every new user a role
  management/commands/set_role.py   Gives a user a role from the terminal
tracker/       App for the tracker itself: models, pages, and the training command
  models.py            Dataset, MLModel, Project, Tag, and Run tables
  managers.py          Custom managers and QuerySets (Run.objects.for_user(), top(), ...)
  templatetags/runboard.py   Custom template tags and filters ({% load runboard %})
  exceptions.py        RunBoard's own exceptions
  decorators.py        View decorators (server_timing, redirect_on)
  comparison.py        Comparing two runs side by side
  api.py               The JSON API for scripts (/api/runs/)
  training.py          Training a network on a real dataset (used by train_runs and the task)
  tasks.py             Celery tasks: background training, the nightly summary repair, and the
                       stuck-job check
  management/commands/train_runs.py   Trains real networks and saves the results
  templates/tracker/   The app's page templates and partials
  management/commands/refresh_summaries.py   Repairs every project's stored summary
  signals.py           Keeps each project's run count and best accuracy up to date
  validators.py        Field validators for runs
  tests.py             The tracker's tests
api/           App for the REST API the React frontend uses (/api/v1/), with Django REST Framework
  serializers.py       Runs, projects, models, and datasets to JSON and back, with the model's rules
  auth_views.py        Logging in, out, and signing up from React (/api/v1/auth/), with the session
  views.py             The viewsets: what each address lists, shows, adds, changes, or deletes
  permissions.py       The roles applied to the API (RolePermissions, OwnerCanChange)
  authentication.py    API keys for scripts, the session cookie for the browser
  throttling.py        The API's rate limit, from RATE_LIMITS
  pagination.py        ?page= and ?page_size=
  urls.py              The router that builds the /api/v1/ addresses
  tests.py             The API's tests
templates/     Project-wide templates: base layout, navigation, the 400, 403, 404, 429, and 500 pages, and the
               form field partial
static/        Project-wide static files (favicon), and vendor/ for third-party files
scripts/       post_run.py: trains a network and sends the result with an API key
manage.py      Command-line tool for every Django command
```

## How it was built

The backend was built in 18 small pull requests, one topic each. They are **stacked**: each PR is based on the one before it, so each shows only its own changes, and they are reviewed in order. Every PR has a description, a "How to test" section, and screenshots, and CI checks each one.

| PR | Title | Topics |
|---|---|---|
| [#1](https://github.com/mary270/runboard-backend/pull/1) | Set up Django project with custom user model, Ruff, and CI | Project and apps, settings, the custom user model before the first migration, linting, CI |
| [#2](https://github.com/mary270/runboard-backend/pull/2) | Add URL routing and function-based views | `path()`, `include()`, namespaces, path converters, function views |
| [#3](https://github.com/mary270/runboard-backend/pull/3) | Render pages with templates and a shared base layout | Templates, `{% extends %}`, blocks, partials, static files, the 404 page |
| [#4](https://github.com/mary270/runboard-backend/pull/4) | Add database models, migrations, ORM queries, and real training runs | Models, relationships, migrations, the ORM, `filter()` vs `get()`, the admin, a management command |
| [#5](https://github.com/mary270/runboard-backend/pull/5) | Convert the views to class-based views and add project and run pages | Generic class-based views, mixins, `get_queryset()`, pagination |
| [#6](https://github.com/mary270/runboard-backend/pull/6) | Add forms, model forms, and the create, update, and delete views | Forms, ModelForms, validation, initial values, `CreateView` / `UpdateView` / `DeleteView`, messages |
| [#7](https://github.com/mary270/runboard-backend/pull/7) | Add login, logout, and sign-up, and make projects and runs private | Login and logout, sign-up, sessions, `LoginRequiredMixin`, per-user data |
| [#8](https://github.com/mary270/runboard-backend/pull/8) | Extend the user model and add model inheritance | Extending the custom user, abstract base classes, proxy models, multi-table inheritance, data migrations |
| [#9](https://github.com/mary270/runboard-backend/pull/9) | Add model validation, save() overrides, and signals | Validators, `clean()`, constraints, overriding `save()`, `pre_save` / `post_save` / `post_delete` signals |
| [#10](https://github.com/mary270/runboard-backend/pull/10) | Add custom managers and QuerySets | Custom QuerySets, `as_manager()`, `from_queryset()`, a filtering manager |
| [#11](https://github.com/mary270/runboard-backend/pull/11) | Add custom template tags and filters | A filter, simple tags, an inclusion tag, escaping |
| [#12](https://github.com/mary270/runboard-backend/pull/12) | Add custom exceptions, decorators, and a run comparison page | Custom exceptions, `Http404` / `BadRequest`, error pages, built-in and custom decorators |
| [#13](https://github.com/mary270/runboard-backend/pull/13) | Add API key authentication middleware and a runs API | Custom middleware, API key authentication, a JSON API, a script that uses it |
| [#14](https://github.com/mary270/runboard-backend/pull/14) | Use advanced queries: select/prefetch_related, bulk and get/update_or_create | `select_related`, `prefetch_related`, `get_or_create`, `update_or_create`, `bulk_create`, `bulk_update`, `annotate`, `aggregate` |
| [#15](https://github.com/mary270/runboard-backend/pull/15) | Train networks in the background with Celery and Redis | Celery, Redis, tasks, `on_commit()`, beat, testing a worker |
| [#16](https://github.com/mary270/runboard-backend/pull/16) | Complete the README | This README: the topic map, the PR list, tests, and production notes |
| [#17](https://github.com/mary270/runboard-backend/pull/17) | Add roles: Researcher, Reviewer, and Admin | Groups and permissions, a custom permission, `PermissionRequiredMixin`, `perms` in templates, 403 vs 404, `post_migrate` |
| [#18](https://github.com/mary270/runboard-backend/pull/18) | Make the app robust end to end | Rate limits with the cache, logging, Celery time limits and a stuck-job sweeper, an atomic claim, the health check, production settings, an end-to-end test |

### Where each topic of the assignment is

| Topic | PR | Where to look |
|---|---|---|
| URLs and views | [#2](https://github.com/mary270/runboard-backend/pull/2) | `config/urls.py`, `tracker/urls.py`, `tracker/views.py` |
| Class-based views | [#5](https://github.com/mary270/runboard-backend/pull/5), [#6](https://github.com/mary270/runboard-backend/pull/6) | `tracker/views.py`, `accounts/views.py` |
| Models, migrations, and the ORM | [#4](https://github.com/mary270/runboard-backend/pull/4) | `tracker/models.py`, `tracker/migrations/` |
| "Find" vs `get()` | [#4](https://github.com/mary270/runboard-backend/pull/4) | [`filter()` vs `get()`](#filter-vs-get), `FilterVersusGetTests` |
| Forms, ModelForms, and initial values | [#6](https://github.com/mary270/runboard-backend/pull/6) | `tracker/forms.py`, `RunCreateView`, `InitialValuePrecedenceTests` |
| Login and logout | [#7](https://github.com/mary270/runboard-backend/pull/7) | `accounts/views.py`, `accounts/forms.py` |
| Exceptions, custom exceptions, and decorators | [#12](https://github.com/mary270/runboard-backend/pull/12) | `tracker/exceptions.py`, `tracker/decorators.py`, `run_compare` |
| Templating and extending templates | [#3](https://github.com/mary270/runboard-backend/pull/3) | `templates/base.html`, every page template |
| Custom template tags | [#11](https://github.com/mary270/runboard-backend/pull/11) | `tracker/templatetags/runboard.py` |
| Custom user model | [#1](https://github.com/mary270/runboard-backend/pull/1), [#8](https://github.com/mary270/runboard-backend/pull/8) | `accounts/models.py` |
| Model inheritance | [#8](https://github.com/mary270/runboard-backend/pull/8) | `TimeStampedModel`, `TopRun`, `ImageDataset` in `tracker/models.py` |
| Overriding `save()` | [#9](https://github.com/mary270/runboard-backend/pull/9) | `Dataset.save()`, `Run.save()` |
| `pre_save` and `post_save` signals | [#9](https://github.com/mary270/runboard-backend/pull/9) | `tracker/signals.py` |
| Managers and custom managers | [#10](https://github.com/mary270/runboard-backend/pull/10) | `tracker/managers.py` |
| Model validation | [#9](https://github.com/mary270/runboard-backend/pull/9) | `tracker/validators.py`, `Run.clean()`, `Run.Meta.constraints` |
| Middleware (custom authentication) | [#13](https://github.com/mary270/runboard-backend/pull/13) | `accounts/middleware.py` |
| `create`, `get_or_create`, `update_or_create` | [#4](https://github.com/mary270/runboard-backend/pull/4), [#14](https://github.com/mary270/runboard-backend/pull/14) | `train_runs.py` |
| `bulk_create`, `bulk_update` | [#14](https://github.com/mary270/runboard-backend/pull/14) | `train_runs.py`, `refresh_summaries.py` |
| `select_related`, `prefetch_related` | [#14](https://github.com/mary270/runboard-backend/pull/14) | `RunQuerySet.with_related()` |
| Redis, RabbitMQ, and Celery | [#15](https://github.com/mary270/runboard-backend/pull/15) | `config/celery.py`, `tracker/tasks.py` |
| Roles and permissions | [#17](https://github.com/mary270/runboard-backend/pull/17) | `accounts/roles.py`, `RoleRequiredMixin` in `tracker/views.py`, [Roles](#roles) |
| Robust end to end | [#18](https://github.com/mary270/runboard-backend/pull/18) | `config/ratelimit.py`, `LOGGING` in `config/settings.py`, `fail_stuck_jobs` in `tracker/tasks.py`, `tracker/test_end_to_end.py`, [Robustness](#robustness) |
| Linting | [#1](https://github.com/mary270/runboard-backend/pull/1) | `pyproject.toml`, `.github/workflows/` |

Each topic also has its own section below, under "Django concepts used", with the reasons for the choices I made.

## Django concepts used

| Concept | Where |
|---|---|
| Project vs app, settings, `INSTALLED_APPS` | `config/settings.py`, `accounts/` |
| Database configuration | `DATABASES` in `config/settings.py` |
| Custom user model (`AbstractUser`, `AUTH_USER_MODEL`) | `accounts/models.py`, `config/settings.py` |
| Migrations | `accounts/migrations/0001_initial.py` |
| Admin site | `accounts/admin.py` |
| Tests with `TestCase` and the test client | `accounts/tests.py`, `tracker/tests.py` |
| URL routing: `path()`, `include()`, `app_name` namespaces, named URLs | `config/urls.py`, `tracker/urls.py` |
| URL parameters with path converters (`<slug:slug>`) | `tracker/urls.py`, `dataset_detail` in `tracker/views.py` |
| Class-based views: `TemplateView`, `RedirectView`, `ListView`, `DetailView`, a plain `View`, and `as_view()` | `tracker/views.py`, `tracker/urls.py` |
| Overriding `get_queryset()` and `get_context_data()` | `RunListView`, `DatasetDetailView` in `tracker/views.py` |
| Pagination: `paginate_by`, `page_obj`, `is_paginated` | `RunListView`, `tracker/templates/tracker/_pagination.html` |
| Mixins and the method resolution order | `NavSectionMixin` in `tracker/views.py` |
| Default template and context names (`<app>/<model>_list.html`, `object_list`) | `DatasetListView`, `ProjectListView` |
| HTTP method dispatch (`get()`, 405 responses) | `HealthView` in `tracker/views.py` |
| `JsonResponse` | `HealthView` |
| A permanent redirect (301): `RedirectView` with `permanent = True` | `LegacyHomeView` in `tracker/views.py` |
| Only GET and HEAD on read-only pages (`http_method_names`, others get a 405) | `ReadOnlyMixin` in `tracker/views.py`, `ReadOnlyViewTests` |
| Template engine: `render()` with a context, `{{ variables }}`, `{% for %}` / `{% empty %}`, `{% if %}`, filters | `tracker/templates/tracker/` |
| Template inheritance: `{% extends %}`, `{% block %}`, `{{ block.super }}` | `templates/base.html` and every page template |
| Partials with `{% include %}` | `templates/_nav.html`, `tracker/templates/tracker/_dataset_card.html` |
| `{% url %}` and `{% static %}` tags, `STATICFILES_DIRS`, `STATIC_ROOT` and `collectstatic` | `templates/base.html`, `config/settings.py` |
| Highlighting the current page from a value the view puts in the context (`nav_section`) | `templates/_nav.html`, `NavSectionMixin` |
| Custom 404 page | `templates/404.html` |
| Models: field types, `Meta`, `__str__`, `@property`, `get_absolute_url` | `tracker/models.py` |
| Relationships: `ForeignKey`, `ManyToManyField`, `on_delete` (`CASCADE`, `PROTECT`), `related_name` | `tracker/models.py` |
| Field options: `null` vs `blank`, `default`, `choices`, `unique`, validators, constraints | `tracker/models.py` |
| Migrations: `makemigrations`, `migrate`, `sqlmigrate`, `showmigrations` | `tracker/migrations/0001_initial.py` |
| ORM queries: `all`, `filter`, `exclude`, `order_by`, `first`, `count`, `exists`, lookups across relations | `tracker/views.py`, `tracker/tests.py` |
| `filter()` vs `get()`, `DoesNotExist`, `MultipleObjectsReturned` | `FilterVersusGetTests` in `tracker/tests.py`, `get_owner()` in `train_runs.py` |
| Admin: `ModelAdmin`, `list_display`, `list_filter`, `search_fields`, `filter_horizontal` | `tracker/admin.py` |
| Custom management command | `tracker/management/commands/train_runs.py` |
| Forms: a plain `forms.Form` (`RunFilterForm`) and `ModelForm`s (`RunForm`, `ProjectForm`) | `tracker/forms.py` |
| Validation in layers: field checks, `clean_<field>()`, then the model's validators and unique constraints | `tracker/forms.py`, `RunFormTests` in `tracker/tests.py` |
| Initial values: the `initial` attribute, `get_initial()`, an `instance`, and `has_changed()` | `RunCreateView`, `RunUpdateView` in `tracker/views.py` |
| Limiting a field's choices per user | `RunForm.__init__` in `tracker/forms.py` |
| Widgets, labels, and help text in `Meta`, and a mixin that adds classes to every input | `tracker/forms.py` |
| `{% csrf_token %}` and Django's CSRF protection | `tracker/templates/tracker/run_form.html`, `RunCreateViewTests` |
| Rendering a form field by field, with errors | `tracker/templates/tracker/_form_field.html` |
| The messages framework (`messages.success`, `SuccessMessageMixin`) | `tracker/views.py`, `templates/base.html` |
| `CreateView`, `UpdateView`, `DeleteView`, and the redirect to `get_absolute_url()` | `tracker/views.py` |
| `LoginRequiredMixin`, `LOGIN_URL`, `LOGIN_REDIRECT_URL`, `LOGOUT_REDIRECT_URL` | `tracker/views.py`, `config/settings.py` |
| Login and logout with `LoginView` and `LogoutView`, `AuthenticationForm` | `accounts/views.py`, `accounts/forms.py` |
| Sign-up with `UserCreationForm` pointed at the custom user model, and `login()` after sign-up | `accounts/forms.py`, `accounts/views.py` |
| Sessions, `request.user`, and `user` in templates | `templates/base.html` |
| Password hashing and password validators | `AUTH_PASSWORD_VALIDATORS` in `config/settings.py`, `SignUpViewTests` |
| `?next=` and safe redirects | `accounts/templates/accounts/login.html`, `LoginViewTests` |
| Authorization: each user only reaches their own rows (404, not 403) | `VisibleProjectsMixin`, `OwnRunsMixin` in `tracker/views.py`, `PrivacyTests` |
| Roles as Groups, and the permissions Django makes for each model | `accounts/roles.py` |
| A custom permission in `Meta.permissions` (`view_all_runs`) | `Run` in `tracker/models.py`, `tracker/migrations/0007_run_view_all_runs_permission.py` |
| `PermissionRequiredMixin`, `@permission_required`, and `user.has_perm()` | `RoleRequiredMixin`, `run_compare` in `tracker/views.py`, `tracker/api.py` |
| `perms` in templates: only offering what the role allows | `project_detail.html`, `run_detail.html`, `_runs_table.html` |
| A 403 page (`PermissionDenied`) next to the 404 | `templates/403.html` |
| Creating groups with `post_migrate`, and giving existing rows a role with `RunPython` | `accounts/apps.py`, `accounts/migrations/0004_give_existing_users_a_role.py` |
| A `post_save` signal on the user model | `accounts/signals.py` |
| The cache framework (`CACHES`, `caches[...]`, `add()`, `incr()`), used for rate limits | `config/ratelimit.py`, `config/settings.py` |
| A view decorator that answers early (429 with `Retry-After`) | `rate_limit` in `config/ratelimit.py` |
| `LOGGING` with `dictConfig`, named loggers, and `assertLogs()` | `config/settings.py`, `tracker/test_robustness.py` |
| The auth signals `user_logged_in` and `user_login_failed` | `accounts/signals.py` |
| An atomic claim with `filter().update()` instead of read-then-save | `train_run` in `tracker/tasks.py` |
| Celery time limits (`soft_time_limit`, `SoftTimeLimitExceeded`) and a periodic sweeper | `tracker/tasks.py`, `CELERY_BEAT_SCHEDULE` |
| Production settings, `ImproperlyConfigured`, `check --deploy`, `SILENCED_SYSTEM_CHECKS` | `config/settings.py`, `.github/workflows/ci.yml` |
| `override_settings`, `RequestFactory`, and running `manage.py` in a subprocess in a test | `tracker/test_robustness.py` |
| A form partial and a mixin shared by two apps | `templates/_form_field.html`, `config/forms.py` |
| Extending a custom user model with fields, and overriding a built-in method (`get_short_name()`) | `accounts/models.py` |
| Extending `UserAdmin` with extra fieldsets | `accounts/admin.py` |
| Abstract base class (`TimeStampedModel`, `auto_now_add`, `auto_now`) | `tracker/models.py` |
| Proxy model (`TopRun`) and its own admin section | `tracker/models.py`, `tracker/admin.py` |
| Multi-table inheritance (`ImageDataset(Dataset)`) and the reverse one-to-one link | `tracker/models.py` |
| A data migration with `RunPython` | `tracker/migrations/0003_digits_is_an_image_dataset.py` |
| Testing a migration with `MigrationExecutor` | `DigitsMigrationTests` in `tracker/tests.py` |
| `readonly_fields` for values Django sets itself | `tracker/admin.py` |
| Field validators (reusable functions) | `tracker/validators.py`, `Run` in `tracker/models.py` |
| Model-level validation: `clean()` across fields and models, `full_clean()`, errors attached to a field | `Run.clean()`, `ImageDataset.clean()` in `tracker/models.py` |
| `CheckConstraint` with `violation_error_message`: rules enforced by the database | `Run.Meta.constraints` in `tracker/models.py` |
| Overriding `save()`: computing a value, and tidying then validating | `Dataset.save()`, `Run.save()` in `tracker/models.py` |
| Signals: `pre_save`, `post_save`, `post_delete`, `signal.connect()` with `dispatch_uid` in `ready()`, and proxy models as senders | `tracker/signals.py`, `tracker/apps.py` |
| A stored summary kept in sync by signals, and refreshing it by hand | `Project.refresh_summary()` in `tracker/models.py` |
| Testing signals, constraints, and a data migration | `ProjectSummarySignalTests`, `DatabaseConstraintTests`, `ProjectSummaryMigrationTests` in `tracker/tests.py` |
| Custom QuerySet methods that chain (`for_user()`, `top()`, `on_dataset()`) | `tracker/managers.py`, used in `tracker/views.py` |
| `QuerySet.as_manager()` and `Manager.from_queryset()` | `Project.objects`, `Run.objects` in `tracker/models.py` |
| A manager that overrides `get_queryset()`, as a proxy model's default manager | `TopRunManager`, `TopRun` |
| A custom filter with an optional argument (`percent`, `percent:0`) | `tracker/templatetags/runboard.py` |
| A simple tag with `takes_context` that builds safe HTML with `format_html()` (`nav_link`) | `tracker/templatetags/runboard.py`, `templates/_nav.html` |
| A simple tag that reads the request (`url_with`) | `tracker/templatetags/runboard.py`, `tracker/templates/tracker/_pagination.html` |
| An inclusion tag that renders its own template (`accuracy_badge`) | `tracker/templatetags/runboard.py`, `tracker/templates/tracker/_accuracy_badge.html` |
| Custom exceptions: a base class, default messages, extra details, and subclassing Django's `BadRequest` | `tracker/exceptions.py` |
| Raising `Http404` and `BadRequest` from a view, and `raise ... from` | `run_compare` in `tracker/views.py` |
| Custom 400 and 500 pages | `templates/400.html`, `templates/500.html` |
| Built-in view decorators: `@login_required`, `@require_GET`, and their order | `run_compare` in `tracker/views.py` |
| Writing decorators with `functools.wraps`, with and without arguments | `tracker/decorators.py` |
| `method_decorator` to put a function decorator on a class-based view | `RunListView` in `tracker/views.py` |
| Custom middleware: a class with `get_response` and `__call__`, and its place in `MIDDLEWARE` | `accounts/middleware.py`, `config/settings.py` |
| API key authentication: a hashed key, `Authorization: Bearer`, a 401 with `WWW-Authenticate` | `ApiKey` in `accounts/models.py`, `accounts/middleware.py` |
| A JSON view with `csrf_exempt`, `require_http_methods`, and a ModelForm for validation | `tracker/api.py`, `RunApiForm` in `tracker/forms.py` |
| Choice fields that look rows up by name (`to_field_name`) | `RunApiForm` in `tracker/forms.py` |
| Showing a secret once: rendering from the POST, and `never_cache` | `ApiKeyCreateView` in `accounts/views.py` |
| `LiveServerTestCase`: a test against a real running server | `PostRunScriptLiveServerTests` in `tracker/tests.py` |
| `get_or_create()` and `update_or_create()` | `tracker/management/commands/train_runs.py` |
| `bulk_create()`, including the rows of a many-to-many table, and what it skips | `save_runs()` in `train_runs.py` |
| `bulk_update()` with `annotate()`, `Count()`, and `Max()` | `tracker/management/commands/refresh_summaries.py` |
| `aggregate()`: two numbers in one query | `Project.refresh_summary()` in `tracker/models.py` |
| `select_related()` and `prefetch_related()` against the N+1 problem | `RunQuerySet.with_related()` in `tracker/managers.py`, and the views |
| Testing the number of queries (`assertNumQueries`, `CaptureQueriesContext`) | `WithRelatedTests`, `PageQueryCountTests` in `tracker/tests.py` |
| A Celery app configured from Django settings (`CELERY_` namespace), and `autodiscover_tasks()` | `config/celery.py`, `config/__init__.py`, `config/settings.py` |
| Celery tasks: `@shared_task`, `bind=True`, `.delay()`, and passing ids instead of objects | `tracker/tasks.py` |
| Sending a task after the commit with `transaction.on_commit()` | `TrainingJobCreateView` in `tracker/views.py` |
| A status model for a background job, and a page that refreshes itself until it is done | `TrainingJob` in `tracker/models.py`, `trainingjob_detail.html` |
| Celery beat: a task on a schedule (`crontab`) | `CELERY_BEAT_SCHEDULE` in `config/settings.py` |
| Testing Celery: `apply()`, eager mode, `captureOnCommitCallbacks()`, and a real worker in a thread | `TrainRunTaskTests`, `EagerTrainingTests`, `CeleryWorkerTests` in `tracker/tests.py` |

### Pages

| Address | View class | What it shows |
|---|---|---|
| `/` | `HomeView` (`TemplateView`) | Welcome page and the datasets |
| `/home/` | `LegacyHomeView` (`RedirectView`) | Redirects to `/` |
| `/about/` | `AboutView` (`TemplateView`) | What RunBoard is |
| `/datasets/` | `DatasetListView` (`ListView`) | The datasets in the database |
| `/datasets/<slug>/` | `DatasetDetailView` (`DetailView`) | One dataset, and your runs on it if you are logged in |
| `/projects/` | `ProjectListView` (`ListView`) | Your projects. Needs login |
| `/projects/<id>/` | `ProjectDetailView` (`DetailView`) | One of your projects, its best run, and its runs. Needs login |
| `/runs/` | `RunListView` (`ListView`) | Your runs, 10 per page, filterable with `?dataset=`, `?optimizer=` and `?top=on` (checked by a plain form). Needs login |
| `/runs/<id>/` | `RunDetailView` (`DetailView`) | One of your runs with its settings, results, tags, and notes, and a box to compare it with another run. Needs login |
| `/runs/compare/?a=<id>&b=<id>` | `run_compare` (a function view with decorators) | Two of your runs side by side, with the better accuracy and loss highlighted. Needs login |
| `/projects/new/` | `ProjectCreateView` (`CreateView`) | New project. Needs login |
| `/runs/new/` | `RunCreateView` (`CreateView`) | Add a run, with starting values. Needs login |
| `/runs/<id>/edit/` | `RunUpdateView` (`UpdateView`) | Edit your own run. Needs login |
| `/runs/<id>/delete/` | `RunDeleteView` (`DeleteView`) | Confirm, then delete your own run. Needs login |
| `/health/` | `HealthView` (`View`) | `{"status": "ok", "database": "ok"}` as JSON, or a 503 if the database can't be reached |
| `/accounts/login/` | `LoginView` | Log in |
| `/accounts/logout/` | `LogoutView` | Log out (POST only) |
| `/accounts/signup/` | `SignUpView` (`CreateView`) | Create an account |
| `/accounts/profile/` | `ProfileView` (`DetailView`) | Your profile, with your project and run counts. Needs login |
| `/accounts/profile/edit/` | `ProfileUpdateView` (`UpdateView`) | Edit your display name, institution, and bio. Needs login |
| `/accounts/api-keys/new/` | `ApiKeyCreateView` (`FormView`) | Create an API key and see it once. Needs login |
| `/accounts/api-keys/<id>/revoke/` | `ApiKeyRevokeView` (`View`) | Revoke one of your keys (POST only). Needs login |
| `/api/runs/` | `runs_api` (function view) | GET your runs as JSON, POST a new run. Needs an API key, not a login |
| `/api/v1/` | Django REST Framework router | The REST API for the React frontend. See "The REST API" below |
| `/projects/<id>/train/` | `TrainingJobCreateView` (`CreateView`) | Choose a network and start training it in the background. Needs login |
| `/jobs/<id>/` | `TrainingJobDetailView` (`DetailView`) | A training job's progress and result. Refreshes itself until it is done. Needs login |
| `/admin/` | Django admin | Admin site |

### Why the custom user model is in the first PR

Django recommends setting up a custom user model at the very start of a project, even if the built-in one is enough. Almost every other table ends up pointing at the user table, so swapping it after the first migration is very hard. My `User` extends `AbstractUser`. At first it added nothing, so it behaved exactly like Django's default, which is what made it safe to add fields later (see "Advanced models" below).

### How the templates fit together

`templates/base.html` holds the page frame: the `<head>`, header, navigation, and footer. It leaves named holes with `{% block title %}`, `{% block content %}`, and `{% block footer %}`. Each page starts with `{% extends 'base.html' %}` and only fills in those blocks, so the layout is written once. `{{ block.super }}` lets a page add to the base title instead of replacing it, which is how "Datasets | RunBoard" is built.

Small pieces used in more than one place are partials, pulled in with `{% include %}`. Their file names start with an underscore.

Django escapes every `{{ value }}` automatically, so text from a user or the URL can't inject HTML into the page.

Tailwind CSS 4.3.3 styles the pages. Its browser build is a file in `static/vendor/`, served by this site like the favicon, so the project needs no Node build step. It is not loaded from a CDN: a script from another server runs with full access to every page (it could read forms and the CSRF token), and a floating version such as `@4` would run whatever was published last.

The file is byte for byte the one in the official npm package `@tailwindcss/browser@4.3.3` (MIT licence, in `static/vendor/tailwindcss-LICENSE.txt`). A test checks its SHA-256, `a60c785630a06196808cbe79e6f7bdb4abcc8f4421a47b56f29338fc84805e3b`, so a change to it can't go unnoticed. `.gitattributes` stops Git from changing its line endings. To upgrade, download the new version's `dist/index.global.js` from npm, check it, replace the file, and update the checksum in the test. A production site would go one step further and compile the CSS ahead of time, with no Tailwind JavaScript in the browser at all.

### Class-based views

My first version of the views used functions. They are now classes. Django ships ready-made view classes for the common jobs, so I only set attributes and override the methods that need to behave differently.

| Job | Class | Used for |
|---|---|---|
| Show a template | `TemplateView` | Home and about |
| Redirect | `RedirectView` | `/home/` to `/` |
| List rows | `ListView` | Datasets, projects, runs |
| Show one row | `DetailView` | A dataset, a project, a run |
| Anything else | `View` | The JSON health check |

Things worth knowing:

- **`as_view()`**: a class is not a function, so `urls.py` calls `SomeView.as_view()` to get one Django can call.
- **Naming conventions**: a `ListView` on `Run` looks for `tracker/run_list.html` and a `DetailView` for `tracker/run_detail.html`, so most of my views don't set `template_name`. The context has `object_list` and `run_list` (or `object` and `run`), and `context_object_name` renames them.
- **`get_queryset()`** decides which rows a list shows. `RunListView` overrides it to filter by `?dataset=` and `?optimizer=`. The values are checked by a form (`RunFilterForm`), and only valid ones are applied.
- **`get_context_data()`** adds extra values for the template. `DatasetDetailView` adds the dataset's runs, and `RunListView` adds the filter options.
- **Pagination**: `paginate_by = 10` gives the template `page_obj` and `is_paginated`. It needs a fixed order, which `Run.Meta.ordering` provides. A page that doesn't exist is a 404. The page links keep the current filters, by building a `query_string` without the old page number.
- **Mixins**: `NavSectionMixin` adds `nav_section` to the context so the navigation knows which link to highlight. It is listed before the generic view (`class DatasetListView(NavSectionMixin, ListView)`), because Python looks for a method in the parents from left to right (the MRO). Its `get_context_data()` calls `super()`, which carries on to the `ListView`'s.
- **HTTP methods**: Django calls the class method that matches the request, so a view without `post()` answers a POST with 405. `HealthView` sets `http_method_names` to only allow GET and HEAD. In a real browser a POST is stopped earlier by Django's CSRF protection (403). The test client skips that check, so the tests see the 405.

The views that change data (create, update, delete) are described in the next section, because they are built around forms.

### Forms

A form draws the HTML inputs, checks what comes back, and turns it into Python values. Every form here follows the same steps: a GET shows the form, and a POST checks it. If it is not valid, the page is shown again with the errors and everything the user typed. If it is valid, the data is saved and the user is redirected to another page, so refreshing the page doesn't send the form twice.

| Form | Kind | Used for |
|---|---|---|
| `RunFilterForm` | plain `forms.Form` | The dataset and optimizer filters on the runs page. It is not tied to a model and saves nothing |
| `RunForm` | `ModelForm` | Adding and editing a run |
| `ProjectForm` | `ModelForm` | Adding a project |

A `ModelForm` builds its fields from the model, and `form.save()` writes the row. A plain `Form` has no model, so I read `cleaned_data` myself.

**Validation happens in layers.** `is_valid()` runs the field's own checks first (required, type, min and max). Then it runs any `clean_<field>()` methods. For a `ModelForm`, the model's own rules run too: its validators (accuracy from 0 to 100, no spaces in a run name, a learning rate above 0 and at most 1), its `clean()` method, and its unique constraints. That is why a duplicate run name in the same project gives an error message next to the form instead of a database error. The rules for a run used to be written in the form. They now live on the model (see "Validation, `save()`, and signals"), so the admin and any other code follow them too, and the form got them for free.

There is one catch. A project's name is unique per owner, but the owner is not a field on the project form, so Django skips that constraint while validating. `ProjectForm.clean_name()` checks it by hand so the message is friendly, and the database constraint is still there as a backstop. It is the only `clean_<field>()` left, because it needs the logged-in user, which the model doesn't have.

**Default and initial values.** These are three different things:

- `initial` is what the form shows before the user types. The add-run form starts with Adam, a learning rate of 0.001, a batch size of 32, and 30 epochs. `RunCreateView` sets them with the `initial` attribute, and `get_initial()` adds to them: `/runs/new/?project=3` selects project 3, but only if it belongs to the logged-in user.
- A model `default` is what the database uses when no value is given. I don't use any here.
- An `instance` is an existing row that the form edits. The edit page starts with the run's own values.

If they overlap, the `initial` passed to the form wins over the instance's values, and both win over a field's own `initial`. I checked this, because I first assumed the instance would win. It is why the edit view doesn't set any `initial`: it would hide the run's real values. On the edit page, `form.has_changed()` tells me whether anything was actually changed, so saving an untouched form says "No changes to save." instead of writing to the database.

**Only your own data.** A user's form only offers their own projects (the field's `queryset` is set in `RunForm.__init__`), and someone else's run gives a 404 on the edit and delete pages, because those views only look in the current user's runs.

**Widgets and templates.** A widget is the HTML input a field uses. `Meta.widgets` gives the number inputs their `step` and `min`, the notes field a textarea, and the tags a group of checkboxes. `TailwindFormMixin` adds the same classes to every input so I don't repeat them. `_form_field.html` draws one field with its label, help text, and errors. Every form that sends a POST has `{% csrf_token %}`. Without it Django answers 403, which one of the tests checks.

**Messages.** After a save I leave a message with `messages.success()` (or `SuccessMessageMixin`), and `base.html` shows it on the next page.

The create, update, and delete views need a logged-in user. See the next section.

### Authentication

Authentication answers "who are you?", and authorization answers "what are you allowed to do?". Django has both built in.

**How login works.** The login form sends a username and password. `authenticate()` checks them against the stored password hash (Django never stores the password itself). If they are right, `login()` puts the user's id in a session and Django sends the browser a `sessionid` cookie. On every later request the cookie brings the session back, and Django sets `request.user`. In templates the same user is called `user`, which is how the header shows "Signed in as ...". `logout()` deletes the session.

| Piece | Where | What it does |
|---|---|---|
| `LoginView` + `AuthenticationForm` | `accounts/views.py`, `accounts/forms.py` | Shows the form, checks it, logs the user in. A wrong password and an unknown username give the same message |
| `LogoutView` | `accounts/views.py` | Logs out. It only accepts a POST, so the header has a small form with a button. A plain link could be triggered from any other website |
| `SignUpView` + `UserCreationForm` | `accounts/views.py`, `accounts/forms.py` | Creates the account, hashes the password, checks the password rules, and logs the new user in |
| `LoginRequiredMixin` | `tracker/views.py` | Sends visitors who aren't logged in to the login page |
| `LOGIN_URL`, `LOGIN_REDIRECT_URL`, `LOGOUT_REDIRECT_URL` | `config/settings.py` | Where to go |

`UserCreationForm` is written for Django's built-in user, so `SignUpForm` subclasses it and names my own `User` in its `Meta`. That works because the custom user model was set up in the first PR.

**Password rules** come from `AUTH_PASSWORD_VALIDATORS`: at least 8 characters, not a commonly used password, not all digits, and not too similar to the username. The sign-up page lists them, and the tests try a password that breaks each one.

**`?next=`.** If a visitor opens `/runs/` without logging in, they are sent to `/accounts/login/?next=/runs/`. The login template keeps `next` in a hidden field, and after logging in they land on `/runs/`. Django ignores a `next` that points to another website, which stops "open redirect" attacks (one of the tests checks this).

**Authorization.** Projects and runs belong to a user, and the views only look in the rows the user may see (see [Roles](#roles) for Reviewers and Admins). The mixins override `get_queryset()`, so someone else's project or run is a 404. I chose 404 over 403 on purpose: a 403 would confirm that the thing exists. Datasets are shared reference data, so anyone can see them. On a dataset page you only see your own runs on it, and a visitor is asked to log in.

The mixins are listed after `LoginRequiredMixin`, so a visitor is sent to log in before the view tries to read `request.user`.

Things I left out: changing or resetting a password, and email verification. (The extra profile fields came later, in "Advanced models".) Anyone who can reach the site can sign up, which is fine for development but would need a decision before real use.

### Roles

Every user has one role, and the role decides what they can do:

| Role | Who | Can |
|---|---|---|
| **Researcher** | Everyone who signs up | Work on their own projects, runs, and training jobs |
| **Reviewer** | A supervisor or mentor | Read **everyone's** projects, runs, and jobs, and change nothing |
| **Admin** | Whoever runs the site | All the tracker data in the admin site, and give people roles. Not a superuser: it can't change permissions or groups, or make anyone a superuser |

**How it's built.** Django's own permission system does the work:

- Django makes four permissions for every model: `add_run`, `change_run`, `delete_run`, and `view_run`. `Run.Meta.permissions` adds a fifth, my own: `view_all_runs`.
- A role is a **Group**, and a group holds permissions. `accounts/roles.py` lists which permissions each role has, and `setup_roles()` makes the groups match after every `migrate` (a `post_migrate` receiver). A data migration gives the users who already existed a role, and a `post_save` signal gives every new user one (Researcher, or Admin for a superuser).
- Views name what they need: `permission_required = 'tracker.add_run'`. `RoleRequiredMixin` is `LoginRequiredMixin` plus `PermissionRequiredMixin`. The function view uses `@permission_required(..., raise_exception=True)`, and the API checks `request.user.has_perm()`, so a Reviewer's API key can read but not post.
- `visible_to(user)` on the QuerySets returns everyone's rows for a user with `view_all_runs`, and the user's own otherwise. Pages that **show** data use it. Pages that **change** data keep `for_user()`: nobody edits someone else's work on the site, not even an Admin (who can use the admin site for that).
- Templates check `perms`: `{% if perms.tracker.add_run %}` hides the buttons a role can't use. The header and the profile show the role, and Reviewers and Admins get an Owner column in the runs tables.

**403 or 404?** A Reviewer who opens an edit page gets a **403**: they can see the run, so its existence is no secret, they just aren't allowed to change it. Someone opening another user's private run still gets a **404**, so they don't learn that it exists.

**Changing a role.** In the admin site, the user page has one **Role** choice instead of the groups and permissions boxes, and saving it goes through `assign_role()`, so `is_staff` follows the role and a user never has two roles. A user who isn't a superuser can't tick `is_superuser`, or change or delete a superuser's account (which would let them reset its password). From the terminal:

```bash
python manage.py set_role maryam reviewer
```

### Advanced models

**Extending the custom user model.** `User` now has three optional fields next to everything `AbstractUser` already gives it: `display_name`, `institution`, and `bio`. They are `blank=True`, so when I ran the migration, the users that already existed got empty text and nothing broke. I overrode `get_short_name()` to return the display name and fall back to the username, which is what the header shows. The two other ways would have been a separate `Profile` model linked one-to-one, or logging in with an email address. I picked fields on the user because it is one table with no extra join, and a few simple fields is all I need. The profile pages work on `request.user` with no id in the address, so a user can only ever see and edit their own profile.

**Model inheritance.** Django has three kinds, and I use one of each:

| Kind | Tables | Where I use it |
|---|---|---|
| Abstract base class | None for the base. Each child gets the columns in its own table | `TimeStampedModel` gives `Project` and `Run` a `created_at` and an `updated_at` |
| Proxy model | None. It uses its parent's table | `TopRun` is the same rows as `Run`, with its own ordering and its own admin section |
| Multi-table inheritance | One for the parent and one for the child, linked one-to-one | `ImageDataset` is a `Dataset` with a width and a height |

- **`TimeStampedModel`**: `created_at` has `auto_now_add` (set once) and `updated_at` has `auto_now` (set on every `save()`). Both used to be written out in `Project` and `Run`. Moving `created_at` into the base class did not change the database, so only `updated_at` was a new column. One thing to remember: `QuerySet.update()` does not call `save()`, so it does not refresh `updated_at`. A test shows this.
- **`TopRun`**: a proxy has `proxy = True` and no table. It orders runs by accuracy and then by fewest epochs, and its admin section only lists runs at or above `TOP_ACCURACY` (98%), because its manager leaves the others out (see "Managers"). It can't add runs, because it is a different view of runs that already exist.
- **`ImageDataset`**: creating one creates both a `Dataset` row and an `ImageDataset` row. Every image dataset is a dataset, but not every dataset is an image dataset. The breast cancer data is a table of numbers, so it stays a plain `Dataset`. From a `Dataset` you reach the child with `dataset.imagedataset`, which raises `ImageDataset.DoesNotExist` when there is none, so `Dataset.image_size` catches that and returns `None`. The downside of multi-table inheritance is that reading the child's fields needs a join, so I only use it where the extra fields really belong to one kind of dataset.

**Migrating a table that already has data.** The first two migrations are generated by Django. Adding `updated_at` to rows that exist is fine because Django fills it with the current time for `auto_now` fields. The third migration is written by hand with `RunPython`, because my real `digits` dataset already existed as a plain `Dataset` and needed a child row with its 8x8 size. It saves only the child's table (`save_base(raw=True)`), skips datasets that already have a child, and uses the models as they were at that point in the migration history. A test migrates from the state before it to the state after it, with a digits row in between, and also checks that running it twice does not add a second row.

### Validation, `save()`, and signals

**Where a rule lives.** A rule can be checked in three places, and each catches different things:

| Where | Catches | Misses |
|---|---|---|
| A form | Mistakes made through that form | The admin, the shell, imports, scripts |
| The model (`validators`, `clean()`) | Anything that calls `full_clean()`: forms, the admin, my own code | Code that skips `full_clean()` |
| The database (`CheckConstraint`) | Everything, even `bulk_create()` | Only simple rules, with plain messages |

`save()` does not call `full_clean()` by itself, so validation only runs when something asks for it.

- **Field validators** are small functions in `tracker/validators.py`. A learning rate has to be above 0 and at most 1, and a run name can't have spaces. They used to be in the form. On the model, every place that validates a run follows them. Migrations refer to validators by name, so they must keep their names.
- **`Run.clean()`** handles a rule that involves another model: a batch size can't be bigger than the number of samples in the dataset. The error is raised as a dictionary (`{'batch_size': ...}`), which attaches it to that field, so the form and the admin show it in the right place. `ImageDataset.clean()` checks that width times height equals the number of features (8 x 8 = 64 for the digits).
- **`CheckConstraint`s** repeat the simple rules in the database (accuracy 0 to 100, learning rate above 0 and at most 1, batch size and epochs at least 1, loss not negative). They protect the table even from code that skips validation. When `full_clean()` runs, the field validators catch these values first, so the constraints' own messages (`violation_error_message`) only appear when a constraint is asked directly. The tests do that.

**Overriding `save()`.** `Dataset.save()` builds the slug from the name when there isn't one, and adds `-2`, `-3` and so on if it is taken. `Run.save()` removes spaces at the ends of the name, and then calls `full_clean()`, so every `Run.objects.create()` is validated. The order matters: tidy first, then validate. This is a choice with a cost (a few extra queries per save), and it is bypassed by `bulk_create()` and `QuerySet.update()`, which is why the constraints exist.

Adding this validation to `save()` found a real bug in my training command. It was saving numpy numbers (`numpy.float64`) for the accuracy and loss. SQLite accepted them, but `full_clean()` compares a value with an empty list, and numpy answers that with an empty array that Python can't turn into True or False. The command now converts to plain Python numbers.

**Signals.** A signal says that something happened, and receivers elsewhere react. `Project` stores `run_count` and `best_accuracy`, so the projects page doesn't need two queries for every project. Three receivers in `tracker/signals.py` keep them right:

| Signal | What it does |
|---|---|
| `pre_save` on `Run` | Remembers which project the run belonged to before this save |
| `post_save` on `Run` | Refreshes that project's summary, and the old project's too if the run was moved |
| `post_delete` on `Run` | Refreshes the project's summary |

The `pre_save` receiver is needed because by `post_save` the old project is no longer on the object, so a moved run would leave the old project's numbers wrong. The receivers are connected in `TrackerConfig.ready()` for `Run` **and every proxy of it**: Django sends a model's signals with the class that was saved as the sender, so receivers connected for `Run` alone would miss a run edited or deleted in the Top runs admin (`TopRun`). `ready()` finds the proxies itself, so a new one is covered too. Each connection has a `dispatch_uid` that includes the model, so it can't be registered twice, and they skip `raw=True`, which Django passes while loading a fixture. `Project.refresh_summary()` does the work. It uses `update()` on a filter, so it does nothing if the project has already gone (deleting a project deletes its runs, which sends `post_delete` for each), and it doesn't change the project's `updated_at`. A data migration filled the numbers in for the projects that already existed.

**`save()` or a signal?** I override `save()` when the logic is about that model itself (its slug, its validation). I use a signal when the reaction belongs to another model, so `Run` doesn't have to know that `Project` keeps a summary. The cost of signals is that they are hidden: reading `Run` doesn't tell you that saving one touches `Project`. Tests and comments have to cover that.

**What signals don't cover.** `bulk_create()` and `QuerySet.update()` send no signals, so the summary can go stale after them. A test shows it, and `Project.refresh_summary()` is the fix to call by hand afterwards (for one project), or `python manage.py refresh_summaries` (for all of them). Deleting through a queryset (`Run.objects.filter(...).delete()`) does send `post_delete`.

### Managers

A manager is the object behind `Model.objects`. Every query starts from it: `Run.objects.all()` asks the manager for a QuerySet, and `filter()`, `order_by()` and the rest return new QuerySets. Nothing runs in the database until the QuerySet is used (looped over, counted, sliced), so a chain of calls is still one query.

Before this, the owner filter (`filter(owner=user)` or `filter(project__owner=user)`) was written out in eight places across the views, the forms, and the profile page. Now it has a name, in one place (`tracker/managers.py`):

| Method | Means |
|---|---|
| `Run.objects.for_user(user)` | Runs in the user's own projects. Nothing for a visitor who is not logged in, without a query |
| `Run.objects.top()` | Runs at or above `TOP_ACCURACY` (98%) |
| `Run.objects.on_dataset(dataset)` | Runs whose project was trained on that dataset |
| `Project.objects.for_user(user)` | The user's own projects |

**Methods on a QuerySet, not only on the manager.** A method written on the manager works only at the start (`Run.objects.top()`), not after `filter()`. Written on a `QuerySet` subclass, it chains in any order: `Run.objects.for_user(user).top().on_dataset(digits)`. Two ways give the manager those methods too:

- `ProjectQuerySet.as_manager()`: one line, used for `Project.objects`
- `models.Manager.from_queryset(RunQuerySet)`: builds a manager class, used for `Run.objects` because `TopRunManager` needs a class to inherit from

The first manager on a model is its default manager, and related managers are built from it. That is why `project.runs.top()` works too.

**A manager that changes the starting rows.** `TopRunManager` overrides `get_queryset()` to call `top()`. Every query through it, including `count()` and `get()`, sees only top runs, so `TopRun.objects.get(pk=...)` of a 90% run raises `DoesNotExist`. It is the default manager of the `TopRun` proxy, and the admin uses a model's default manager, so the admin's Top runs section no longer needs its own `get_queryset()`.

That is also the danger of this pattern: a filtering default manager hides rows from everything that uses it, such as `dumpdata`. I only did it on the proxy. `Run.objects` stays complete, and Django's `_base_manager`, used when following a relation, is a plain manager that never filters.

**Where it shows.** The runs page has an "Only top runs (98% or more)" box, which adds `.top()` to the chain.

### Custom template tags

Django's template language is small on purpose: no Python in templates. When a page needs some logic, it goes into a template tag or filter, written in Python and loaded with `{% load runboard %}`. Django finds the library because it is `runboard.py` inside the `templatetags` package of an installed app. Every template that uses it has to load it, even one that extends a template that already did.

| Tag or filter | Kind | Example | What it replaced |
|---|---|---|---|
| `percent` | Filter, with an optional argument | `{{ run.accuracy\|percent }}` gives `98.7%`, `{{ value\|percent:0 }}` gives `99%`, and nothing gives `—` | `floatformat:1` plus a `%`, and `{% if %}...{% else %}—{% endif %}` blocks |
| `nav_link` | Simple tag with `takes_context=True` | `{% nav_link 'tracker:run_list' 'Runs' 'runs' %}` | Five copies of the same link with an `{% if %}` for `aria-current` |
| `url_with` | Simple tag that reads the request | `{% url_with page=2 %}` on `/runs/?dataset=digits` gives `?dataset=digits&page=2` | A `query_string` value the view had to build for the page links |
| `accuracy_badge` | Inclusion tag | `{% accuracy_badge run.accuracy %}` | A plain number in the runs table. It is now a pill: green for top runs (98% or more), indigo for 90% or more, amber below |

**Which kind to write.** A filter changes one value and takes at most one argument. A simple tag takes any arguments and returns a string; with `takes_context=True` it can also read the page's variables, such as `nav_section` or `request`. An inclusion tag returns a dictionary and renders a small template with it, which is better than building a lot of HTML in Python. It only sees the values it returns, not the page's variables.

**Escaping.** Django escapes what a filter or a simple tag returns, so a run called `<script>` shows as text. `nav_link` returns HTML, so it builds it with `format_html()`, which escapes each value it inserts and marks the result as safe. `url_with` returns plain text on purpose, so its `&` is escaped to `&amp;`, which is what an `href` needs. `mark_safe()` is only used for a fixed string with nothing from the user in it.

### Exceptions and decorators

The compare page (`/runs/compare/?a=3&b=7`) is a function view, so it shows decorators and exceptions without a class around them. Every way it can go wrong ends differently:

| Problem | What is raised | What the user sees |
|---|---|---|
| Not logged in | Nothing: `@login_required` answers first | The login page |
| A POST instead of a GET | Nothing: `@require_GET` answers | 405 Method Not Allowed |
| `?a=abc`, or a missing id | `InvalidComparisonRequest`, a subclass of Django's `BadRequest` | The 400 page |
| Someone else's run, or no such run | `Http404`, from `get_object_or_404()` | The 404 page |
| The same run twice, or runs on different datasets | `IncompatibleRunsError`, one of RunBoard's own errors | The page they came from, with the reason as a red message |

**Custom exceptions.** `RunBoardError` is the base class for errors the user can fix, so `except RunBoardError` catches all of them. Each has a default message and can carry extra details (`IncompatibleRunsError` keeps the two runs). `InvalidComparisonRequest` inherits from `BadRequest` instead: Django already turns `BadRequest`, `PermissionDenied`, and `Http404` raised in a view into a 400, 403, or 404 response, so the view doesn't catch it. When the id isn't a number, the view raises it with `raise ... from error`, which keeps the original `ValueError` attached for the logs. Any other exception is a bug and becomes a 500. `500.html` extends nothing and uses no variables, because Django renders it with an empty context, and something has already gone wrong.

With `DEBUG` on, Django shows its yellow debug page instead of 400.html and 500.html. The tests run with `DEBUG` off, so they check the real pages.

**Decorators.** A decorator takes a function and returns a new one that wraps it. `@server_timing` above `def view` is the same as `view = server_timing(view)`.

- `@server_timing` times the view and adds a `Server-Timing` header (the browser shows it in the developer tools, under Network > Timing).
- `@redirect_on(IncompatibleRunsError, to='tracker:run_list')` takes arguments, so it is one level deeper: a function that returns the decorator. It catches only the errors it is given, shows the message, and goes back to the previous page. The `Referer` header can be set by anyone, so it is checked with `url_has_allowed_host_and_scheme()`, as the login page checks `?next=`.
- Both use `functools.wraps`, which copies the view's name and docstring onto the wrapper.
- Order matters. Decorators wrap from the bottom up, so the top one runs first. `@login_required` is on top, so a visitor is sent to log in before anything else is checked.
- A function decorator can't go straight on a class. `@method_decorator(server_timing, name='dispatch')` adapts it, and puts it around `dispatch()`, which every request to `RunListView` goes through.

### Middleware and API keys

**Middleware** is code that every request passes through on its way to a view, and every response on its way back. The classes in `MIDDLEWARE` wrap each other like layers: the first one sees the request first and the response last. Django's own middleware handles sessions, CSRF, and the logged-in user. A middleware class gets the next layer (`get_response`) once when the server starts, and is then called once per request.

**Why a custom one.** A browser logs in with a form and keeps a session cookie. A training script can't do that, so it sends a key with every request instead: `Authorization: Bearer rb_...`. `ApiKeyAuthenticationMiddleware` comes right after Django's `AuthenticationMiddleware`, which sets `request.user` from the session first:

| The request has | What the middleware does |
|---|---|
| No `Authorization` header, or another scheme | Nothing. Browsers keep using the session |
| A valid key | Sets `request.user` to the key's user and `request.api_key` to the key, and records when the key was last used |
| A wrong or revoked key | Answers 401 straight away. The view never runs, and the request does not fall back to a session |

Keys only count under `/api/`. Everywhere else the header is ignored, so a key is only good for the API. Otherwise someone holding a leaked key could open the profile page and create a fresh key, and revoking the leaked one would no longer lock them out (CSRF protection doesn't help here, because the attacker controls the client and can read the form's token).

**The keys.** Each user creates keys on their profile page. A key is `rb_` and 32 random bytes. Only its SHA-256 hash is stored, like a password, so a leaked database can't be used to log in. The key itself is shown once, on the page rendered straight from the POST, with `never_cache`. It is never in a redirect, the session, or a message. A password needs a slow hash because people choose guessable ones. A random key can't be guessed, and a fast hash matters here because it runs on every request. The first 10 characters are stored too, so you can tell your keys apart, and a key can be revoked.

**The API.** `/api/runs/` returns your runs as JSON (GET) and adds one (POST). It validates the JSON with `RunApiForm`, the "add a run" form with the project, the model, and the tags given by name (`to_field_name`). So the API follows exactly the same rules as the page, including the model's `clean()`, and the errors come back per field with a 400.

The API view is `csrf_exempt`, because a script has no CSRF token. That is only safe because `@api_key_required` refuses requests that come with just a session cookie: otherwise another website could make your browser post runs as you.

**The script.** `scripts/post_run.py` is what a training script on another computer would do. It doesn't import Django. It trains a scikit-learn network with the same data split as `train_runs`, then sends the result with `urllib`:

The key goes in an environment variable, never in the code. The command depends on the terminal:

| Terminal | Command |
|---|---|
| PowerShell (the prompt starts with `PS`) | `$env:RUNBOARD_API_KEY="rb_..."` |
| Command Prompt | `set RUNBOARD_API_KEY=rb_...` |
| macOS or Linux | `export RUNBOARD_API_KEY=rb_...` |

In PowerShell, `set` is a different command, so the script wouldn't see the key. The variable lasts until the terminal is closed. Then:

```bash
python scripts/post_run.py --project "Digits baseline" --dataset digits --hidden 64 --optimizer adam --lr 0.005
```

The project has to be one of yours, and the model (`MLP 64` for `--hidden 64`) has to exist already. If RunBoard refuses the run, the script prints its errors. A `LiveServerTestCase` runs the script against a real server in the tests.

### Advanced queries

**The N+1 problem.** A page that lists runs makes 1 query for the list. Then, for each row, `{{ run.project.name }}` and `{{ run.ml_model.name }}` each make one more query, because Django loads a related row only when it is used. With 10 rows, that is 1 + 20 queries, and it grows with every row. I measured my real pages before and after this change:

| Page | Queries before | Queries after |
|---|---|---|
| Runs (`/runs/`, 10 rows) | 23 | 4 |
| A dataset (`/datasets/digits/`) | 31 | 4 |
| A project (14 runs) | 19 | 4 |
| Projects (3 cards) | 7 | 1 |
| A run | 6 | 3 |

The pages also show each run's tags now, which would have added another query per row.

- **`select_related()`** follows a foreign key with a SQL `JOIN`, so the related row comes in the same query. It is for "one" relations: a run has one project, a project has one dataset and one owner.
- **`prefetch_related()`** runs one extra query for a "many" relation, and Python matches the results to the rows. A run has many tags, and a `JOIN` would repeat each run once per tag.
- `Run.objects.with_related()` (on the custom QuerySet from the managers PR) does both, so every runs table calls it: the runs page, a project, and a dataset. The tests check that a page makes the same number of queries with 2 rows as with 8.

**Writing many rows.** `train_runs` creates 12 runs per dataset. It used to call `create()` for each, which is an `INSERT` each, plus the signal queries. Now it builds the `Run` objects in Python and saves them with one **`bulk_create()`**. `bulk_create()` is fast because it skips `save()`, so three things are done by hand:

1. `full_clean()` on each run first, because `Run.save()` isn't called
2. the tags with a second `bulk_create()`, on the many-to-many table (`Run.tags.through`)
3. `Project.refresh_summary()`, because no signals are sent

**`bulk_update()`** is the same idea for changes. `python manage.py refresh_summaries` gets every project with its real run count and best accuracy in one query, using **`annotate()`** with `Count('runs')` and `Max('runs__accuracy')`. Then it saves only the wrong ones with one `bulk_update()`. **`aggregate()`** is the one-result version: `Project.refresh_summary()` now gets both numbers for one project in a single query.

**Get, create, or update.**

| Method | If the row exists | If it doesn't |
|---|---|---|
| `create()` | Fails if a unique field clashes | Creates it |
| `get_or_create(lookup, defaults=...)` | Returns it, unchanged | Creates it with the lookup and `defaults` |
| `update_or_create(lookup, defaults=...)` | Writes `defaults` to it | Creates it with the lookup and `defaults` |

`train_runs` uses `update_or_create()` for the datasets: their facts (number of samples, the task) come from the code and the real data, so running the command puts them back if they were changed. It uses `get_or_create()` for projects, models, and tags, which belong to the user or are shared, so it never changes an existing one. At first, the command had its own `find_or_create()` written with `filter().first()`. Both built-in methods also return `created`, `True` or `False`.

### The REST API

`/api/v1/` is the API the React frontend uses, built with **Django REST Framework** (DRF) in its own app, `api`. The scripts' `/api/runs/` stays as it is.

| Address | Methods | Who |
|---|---|---|
| `/api/v1/runs/` | GET (list), POST (add) | GET: anyone logged in sees what their role lets them see (`visible_to()`). POST: needs `add_run`, and only into your own projects |
| `/api/v1/runs/import/` | POST `{"project": 3, "runs": [...]}` | Adds up to 500 runs to one of your own projects (`add_run`). Each run is checked like a single POST; one that breaks a rule is skipped, and the answer lists `created` runs and `skipped` ones with their index and errors. Made with DRF's `@action` on the viewset |
| `/api/v1/runs/<id>/` | GET, PATCH, PUT, DELETE | Changing or deleting needs `change_run` or `delete_run`, and only the owner of the run's project may do it |
| `/api/v1/projects/` | GET, POST (add) | GET: your projects, or everyone's for a Reviewer or Admin. POST `{"name", "dataset": "digits"}` makes a new project of your own; it needs `add_project`, so a Reviewer can't. Projects can't be changed or deleted here (405) |
| `/api/v1/models/`, `/api/v1/datasets/<slug>/` | GET | Anyone logged in |

The runs list takes `?project=<id>`, `?dataset=<slug>`, `?optimizer=adam`, and `?top=true`, and comes in pages: `?page=2&page_size=100` (at most 200). Every page has `count`, the total, so a client knows when it has seen everything. Open `/api/v1/` in the browser while logged in to try it: DRF's **browsable API** shows each address as a page with a form.

How DRF fits together:

- A **serializer** (`api/serializers.py`) is for JSON what a `ModelForm` is for HTML forms. `RunSerializer` turns a run into JSON, with extra read-only values for a table (the project's name, the owner, `can_edit`), and checks the JSON a client sends. DRF does not call the model's `clean()`, so `validate()` runs `full_clean()` on a copy of the run. The API follows exactly the same rules as the forms, and a broken rule comes back as a **400** with a message per field, never a 500.
- A **viewset** (`api/views.py`) is one class for list, retrieve, create, update, and delete. `get_queryset()` starts from `Run.objects.visible_to(user).with_related()`, so a run you can't see is a 404, and a page of runs costs 3 queries however many runs it has (a test checks this).
- **Permissions** (`api/permissions.py`): `RolePermissions` is DRF's `DjangoModelPermissions` with reading added, so the roles decide every method: `view_run` to read, `add_run` to POST, and so on. `OwnerCanChange` lets only the owner of a run change or delete it, so a Reviewer reads everything and changes nothing, and an Admin changes other people's runs only in the admin site.
- **Authentication** (`api/authentication.py`): a script's API key first (checked once, by the middleware), then the session cookie. A write with the session cookie needs the CSRF token, because a browser sends the cookie on its own. A request without a login gets a **401**, which tells the frontend to show the login page.
- A **router** (`api/urls.py`) builds the addresses from the viewsets.

**Logging in from React** (`api/auth_views.py`). React can't use the login page, which answers with HTML and redirects, so these views do the same in JSON:

| Address | Method | Does |
|---|---|---|
| `/api/v1/auth/csrf/` | GET | Sets the `csrftoken` cookie and returns the token. The frontend calls it before its first POST |
| `/api/v1/auth/login/` | POST `{"username", "password"}` | Logs in and returns the user and a new CSRF token (a login always changes it) |
| `/api/v1/auth/logout/` | POST | Logs out (204) |
| `/api/v1/auth/me/` | GET | The user who is logged in: name, role, and what they may do (`add_project`, `add_run`, `view_all_runs`, ...), or a 401 |
| `/api/v1/auth/signup/` | POST `{"username", "password1", "password2"}` | Creates a Researcher and logs them in (201) |

They reuse everything the pages use: `LoginForm` and `SignUpForm` (so the password rules and the "wrong username or password" message are the same), Django's `login()` and `logout()`, the `user_logged_in` and `user_login_failed` signals, and all four login and sign-up rate limits. The limits read the username from a JSON body too (`posted_username()` in `config/ratelimit.py`). The login is still the **session**: after it, the browser sends the session cookie by itself, and the rest of the API knows who is asking. Every POST needs the CSRF token in the `X-CSRFToken` header, including the login: DRF only checks CSRF for a logged-in user, so the login and sign-up views check it themselves. Without that, another site could log a visitor in to an account the attacker controls (login CSRF).

### Background training with Celery

Training a network takes from a second to minutes. If the web request did the training, the page would hang until it finished, and a slow job could hit the server's time limit. So the request only **asks** for the training, and a separate process does it:

```
browser --POST--> Django view: save a TrainingJob, train_run.delay(job.id) --> Redis (the queue)
                       |                                                          |
                       +--redirect--> job page (refreshes every 2 s)              v
                                            ^                       Celery worker: train_run(job.id)
                                            +---- reads the job ----  trains, saves the Run, marks
                                                                      the job succeeded or failed
```

- **Celery** is the task queue: `@shared_task` functions in `tracker/tasks.py` run in a **worker** process. `train_run.delay(job_id)` puts a message on the queue and returns at once.
- **Redis** is the **broker**, the place the messages wait. RabbitMQ is the other common broker; it only needs a different `CELERY_BROKER_URL` (`amqp://...`). The outcome of a job is saved on the `TrainingJob` row, so no Celery result backend is needed.
- A task gets **the job's id**, not the job: the message is JSON, and the worker loads fresh data from the database.
- The view sends the task with **`transaction.on_commit()`**, so it is only sent once the job is really saved. Otherwise a fast worker could look for a job that isn't committed yet.
- The task is **safe to run twice**: it only starts a job that is still queued. Any error is caught, written to the job, and logged, so the page shows "Failed" with the reason instead of waiting for ever. If the queue itself can't be reached, the job fails straight away with a message saying so.
- **Celery beat** sends tasks on a schedule. `CELERY_BEAT_SCHEDULE` runs `refresh_all_summaries` (the `refresh_summaries` command from the advanced queries section) every night at 03:00.
- The training code lives in `tracker/training.py`, shared by `train_runs` and the task, so both measure results the same way.

**Running it.** Three terminals, all in the project folder with the virtual environment active:

1. Redis on port 6379, for example in a container: `docker run -d --name redis -p 6379:6379 redis:7` (or the same command with `podman`). On Windows, Memurai is a Redis-compatible alternative that installs as a service. Without Redis, see below.
2. `python manage.py runserver`
3. `celery -A config worker --pool=solo --loglevel=info` (`--pool=solo` because Celery's default pool doesn't work on Windows)

Then open a project and click **Train a network**.

**Without Redis.** Two settings in `.env` (see `.env.example`) make it work with nothing else installed:

| Setting | What happens |
|---|---|
| `CELERY_BROKER_URL=filesystem://` | The queue is a folder (`.celery-broker/`, ignored by Git). You still start a worker, so it really runs in the background. On Windows it needs `pywin32`, which `requirements-dev.txt` installs |
| `CELERY_TASK_ALWAYS_EAGER=true` | No queue and no worker: `.delay()` runs the task inside the request. The page waits for the training, but everything else works |

I checked the filesystem broker with a real worker. The request answered at once with the job queued, the worker trained `MLP 64` on the digits in under a second, and the job page showed the run.

**Tests.** The tests don't need Redis. `apply()` runs a task in the test process. Eager mode tests the whole page. `captureOnCommitCallbacks()` checks that nothing is sent before the commit. One test starts a real Celery worker in a thread with the in-memory broker (`memory://`) and waits for it to finish a job.

## The database

```
User --owns--> Project --has many--> Run <--uses-- MLModel
 |                |                   |
 |                |                   +--many-to-many-- Tag
 |                +--trained on--> Dataset  (ImageDataset adds a width and a height)
 |                +--has many--> TrainingJob --created (one-to-one)--> Run
 +--has many--> ApiKey
```

| Table | What it holds |
|---|---|
| `Dataset` | A real dataset: name, source, task, and its size (samples, features, classes) |
| `ImageDataset` | A `Dataset` made of images. It adds a width and a height (multi-table inheritance) |
| `MLModel` | A network shape, for example "MLP 128-64" (hidden layers of 128 and 64 units) |
| `Project` | A group of runs on one dataset, owned by one user. It stores a summary of its runs (`run_count` and `best_accuracy`) |
| `Tag` | A label that can be put on many runs |
| `Run` | One training run: optimizer, learning rate, batch size, epochs, accuracy, loss, notes, and when it was created and last updated |
| `TrainingJob` | A request to train a network in the background: its settings, status, Celery task id, error, and the run it created |
| `User` (accounts) | Django's user, plus a display name, an institution, and a bio |
| `ApiKey` (accounts) | A key a script can use instead of logging in. Only its SHA-256 hash is stored |

In Django, a "model" is a database table. It has nothing to do with machine learning models, which is why the class for network shapes is called `MLModel`.

A few choices worth knowing about:

- `on_delete=CASCADE` on `Run.project`: deleting a project deletes its runs. `on_delete=PROTECT` on `Run.ml_model` and `Project.dataset`: a model or dataset that is still in use cannot be deleted.
- `Run.loss` has `null=True, blank=True` because a run might not record a loss (the database stores NULL and forms may leave it empty). `Run.notes` only has `blank=True`, because Django stores an empty string for empty text rather than NULL.
- Run names are unique inside a project, but two projects can use the same run name (`UniqueConstraint`).
- `Run.accuracy_percent` and `Project.best_run` are `@property` methods: values worked out from the data that are not stored in a column. `run_count` and `best_accuracy` on `Project` are the opposite: stored columns, kept up to date by signals.

### `filter()` vs `get()`

Django has no `find()`. The closest thing is `filter()`, and it behaves very differently from `get()`:

| | `filter()` | `get()` |
|---|---|---|
| Returns | A QuerySet of zero or more rows | Exactly one object |
| No match | An empty QuerySet | Raises `DoesNotExist` |
| Several matches | Returns all of them | Raises `MultipleObjectsReturned` |

In the detail views, `DetailView` calls `get()` for me and turns `DoesNotExist` into a 404 page. `FilterVersusGetTests` in `tracker/tests.py` shows each case.

## The real data

Nothing in the database is made up. `python manage.py train_runs --username <name>` loads two real datasets that ship with scikit-learn:

- **Breast cancer diagnosis**: 569 patient records with 30 cell measurements each, classified as malignant or benign
- **Handwritten digits**: 1,797 images of the digits 0 to 9, 8x8 pixels each

For each one it trains 12 small neural networks (`MLPClassifier`) with different settings: 3 network shapes, 2 optimizers (SGD and Adam), and 2 learning rates. The accuracy stored on each run is measured on a test set the network never saw during training (25% of the data), and the loss is the final training loss reported by scikit-learn. The features are standardised, with the scaler fitted on the training data only.

Some things I noticed while looking at the results, so they are not a surprise:

- The **epochs** column is the number of passes the network actually took. It is at most 100, and it is lower when training stopped early because the loss stopped improving.
- On the breast cancer dataset many runs share the same accuracy (96.5%). The test set only has 143 records, so each record is worth about 0.7 percentage points and runs land on the same values.
- The random seed is fixed, so running the command again on a fresh database gives the same numbers. Running it again on the same database skips the runs that already exist.
- `--quick` trains only 4 runs with a 30-epoch limit. Their names end in `-quick`, so they never stand in for a full run.

The command uses `update_or_create()` for the datasets, `get_or_create()` for projects, models, and tags, and saves each dataset's new runs with one `bulk_create()` (see "Advanced queries").

## Robustness

The features above work when everything goes right. This part is about when it doesn't: too many requests, a worker that dies, a database that's down, or a server set up carelessly.

### Rate limits

`config/ratelimit.py` is a view decorator that counts each client's requests in Django's **cache**, and answers a **429 Too Many Requests** with a `Retry-After` header once they go over:

| Limit | Counted per | Default | Stops |
|---|---|---|---|
| `login` | address | 10 attempts in 5 minutes | Guessing passwords |
| `login_user` | username (lower-cased) and address | 10 attempts in 15 minutes | Guessing one account's password from one address. Keyed on the address too, so nobody can lock another user out by trying their username |
| `login_failures` | username, any address, **failed** logins only | 50 in an hour | Guessing one account's password from many addresses. Much looser, and a correct password never counts |
| `signup` | address | 5 accounts an hour | Creating accounts in a loop |
| `api` | API key | 120 requests a minute | A broken script flooding the API |
| `api_v1` | API key, else user, else address | 300 requests a minute | Flooding the REST API (`api/throttling.py`, a DRF throttle that reads the same settings and cache) |

Only POSTs count for the login and sign-up pages, and for the API's `/api/v1/auth/login/` and `/signup/`, which share the same limits: looking at the form is free. The limit is checked before the password, so a correct password doesn't get through once the limit is reached. The numbers are in `RATE_LIMITS` in the settings. **Behind a proxy**, every request seems to come from the proxy, so a limit per address would be one shared limit for the whole site, and anyone could lock everyone out. Set `DJANGO_NUM_PROXIES` to the number of proxies in front of the site: each one adds the address it got the request from to `X-Forwarded-For`, and `client_ip()` takes the real client from the entries those trusted proxies wrote, never from the part the client could fake. The cache is `LocMemCache`, which is enough for one server process; several processes would share one count in Redis. The tests switch the limits off (`TESTING` in the settings), and the rate limit tests switch them back on with `override_settings`.

### Logging

`LOGGING` in the settings sends the project's messages to the console, one line each: time, level, where it came from, and what happened. `LOG_LEVEL` in `.env` chooses how much. What is logged:

- logins, and failed logins (the username and address, never the password)
- refused API keys (only the first 10 characters, never a usable key)
- rate limits reached
- training jobs queued, started, succeeded, failed, and stopped
- the health check failing to reach the database

Django's own `django.request` logger already logs every 4xx and 5xx answer. During the tests the messages are dropped, and the tests that check one use `assertLogs()`.

### Training jobs that can't get stuck

- **Finishing a job is a conditional `UPDATE` too**, which only matches while the job is still running. If `fail_stuck_jobs` gave up on it while it trained, the task's late result is not saved over that, and the run it made is rolled back with it (both happen in one transaction), so the page never says "failed" next to a run that exists.
- **Claiming a job is one `UPDATE`** that only matches while the job is still queued: `filter(status=QUEUED).update(status=RUNNING)`. If a message arrives twice, or two workers get it at once, only one of them changes a row and trains. Reading the job and then saving it could let both start.
- **A time limit**: the task has `soft_time_limit` (10 minutes by default, `TRAINING_TIME_LIMIT`). Past it, Celery raises `SoftTimeLimitExceeded` inside the task, which records "Training took longer than 600 seconds" on the job. `time_limit` is the hard stop, 30 seconds later.
- **A sweeper**: Celery can only enforce time limits with its default pool, not with `--pool=solo` on Windows, and a worker can also just die. So `fail_stuck_jobs`, run by beat every 10 minutes, fails jobs that have been running past the limit or queued for over an hour (`TRAINING_QUEUE_TIMEOUT`), with a reason on the page.
- A job deleted before a worker gets to it is skipped, instead of crashing the worker.

### Health check

`/health/` also runs `SELECT 1`. If the database can't be reached it answers **503** with `{"status": "error", "database": "unreachable"}`, so a monitor or a load balancer knows.

### Production settings

With `DJANGO_DEBUG=false` the site is treated as public:

- It **refuses to start** with the development secret key, the `change-me` placeholder from `.env.example`, or any key under 50 characters, with a message that says how to make one.
- Behind a proxy or load balancer that ends TLS, set `DJANGO_BEHIND_TLS_PROXY=true`, so Django trusts its `X-Forwarded-Proto` header. Without it, every request looks like plain http and the https redirect loops for ever (`check --deploy` can't see this). `/health/` is exempt from the redirect, because load balancers check it over http.
- It redirects http to https, sends cookies only over https, and sends HSTS (an hour by default, `DJANGO_HSTS_SECONDS`; joining the browsers' preload list is left as a decision for later).
- Emails are sent over SMTP instead of being printed.

CI runs `python manage.py check --deploy --fail-level WARNING` with production settings, so any missing security setting fails the build. A test does the same in a separate process, and checks that the insecure keys are refused.

### End to end

`tracker/test_end_to_end.py` walks through the site the way people use it, each step using what the step before created. Someone signs up, creates a project, types in a run, trains one in the background, and compares the two. They create an API key, and a "script" sends a run with it. Another researcher can't see any of it. A supervisor made Reviewer with `set_role` sees everything and can't delete. The owner deletes a run, and logs out.

## Tests

```bash
python manage.py test
```

The tests are in `accounts/tests.py`, `accounts/test_roles.py`, `tracker/tests.py`, `tracker/test_robustness.py`, `tracker/test_end_to_end.py`, and `api/tests.py`, and `python manage.py test` prints how many ran. They take a few minutes, because some of them really train small networks (with the quick settings). They need nothing running: no Redis, no server, no network.

What they cover, besides each page and form:

- **Privacy**: someone else's project, run, job, or key is always a 404, and the API refuses a browser session without a key
- **Roles**: what each role can see and do on every page and the API, the groups' exact permissions, and the 403 page
- **The models' rules**: validators, `clean()`, the database constraints, `save()`, and the signals, including what `bulk_create()` and `update()` skip
- **Both data migrations**, run forwards on a test database with `MigrationExecutor`
- **Query counts**: each list page makes the same number of queries with 2 rows as with 8
- **The real thing where it matters**: `scripts/post_run.py` against a live server (`LiveServerTestCase`), and a real Celery worker taking a job from a queue
- **Robustness**: each rate limit, what is logged (and what never is), the time limit, the stuck-job sweeper, the health check, and the production settings in a separate process
- **The whole journey**, in one end-to-end test

## Linting and CI

Ruff checks the code for mistakes (unused imports, likely bugs, import order, Django-specific issues) and keeps the formatting consistent. Migration files are skipped because Django generates them.

A GitHub Actions workflow runs on every pull request, including stacked PRs:

1. `ruff check .`
2. `ruff format --check .`
3. `python manage.py check`
4. `python manage.py makemigrations --check --dry-run` (fails if a model changed without a migration)
5. `python manage.py check --deploy --fail-level WARNING`, with production settings
6. `python manage.py test`

## What I would change for production

This is a learning project that runs on my laptop. To put it online I would:

- Use **PostgreSQL** instead of SQLite (only `DATABASES` changes, thanks to the ORM), and run `migrate` as part of each deploy
- Set `DJANGO_DEBUG=false`, a real `DJANGO_SECRET_KEY`, and `DJANGO_ALLOWED_HOSTS` (the https settings then switch on by themselves), and serve it with **Gunicorn** behind a web server, with HTTPS
- **Compile Tailwind** ahead of time instead of running its browser build from `static/vendor/`, and serve static files with WhiteNoise or the web server
- Run **Redis** and the **Celery worker and beat** as services that restart on their own, and use Redis as the cache too, so the rate limits are shared by every server process
- Send the logs to a log service, in JSON so it can search them, and set up an SMTP account for the emails
