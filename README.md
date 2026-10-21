# RunBoard Backend

The Django backend for [RunBoard](https://github.com/mary270/runboard), my ML experiment tracker. It stores training runs in a real database, with user accounts, instead of in the browser.

> This README is a skeleton. Each section is filled in by the PR that builds the related feature, and completed in the final docs PR.

## Why a backend

The React version of RunBoard keeps everything in the browser's localStorage. That means the runs only exist in one browser on one computer, there are no user accounts, and clearing the browser data deletes everything. This backend moves the data into a database on the server, so each user can log in and see their own projects and runs from anywhere.

## Tech stack

| Tool | Why I used it |
|---|---|
| Python 3.12 | The language Django runs on |
| Django 6.1 | Comes with most of what a backend needs built in: ORM, migrations, admin, authentication, forms, and templates |
| SQLite | A single-file database that ships with Python, so there is nothing to install. Django's ORM means switching to PostgreSQL later only changes the settings |
| python-dotenv | Loads settings such as the secret key from a local `.env` file, so secrets stay out of the code |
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

# Start the server
python manage.py runserver
```

Then open http://localhost:8000. The admin site is at http://localhost:8000/admin/.

### Settings

The defaults in `config/settings.py` are the safe ones for a server: `DEBUG` is off, so a server started without its settings shows no debug pages and refuses to start without a real secret key. For local development, copy `.env.example` to `.env` (one of the steps above), which turns `DEBUG` on. The `.env` file is ignored by git.

| Variable | What it does | Default |
|---|---|---|
| `DJANGO_SECRET_KEY` | Secret used to sign cookies and tokens. Required when `DJANGO_DEBUG` is false: the site refuses to start without it | A development-only key, only when `DJANGO_DEBUG` is true |
| `DJANGO_DEBUG` | `true` shows detailed error pages. Only for development | `false` (`.env.example` sets `true`) |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated host names the site can be served from | `localhost,127.0.0.1` |

### Commands

| Command | What it does |
|---|---|
| `python manage.py runserver` | Starts the development server |
| `python manage.py makemigrations` | Writes migration files after a model changes |
| `python manage.py migrate` | Applies migrations to the database |
| `python manage.py createsuperuser` | Creates an admin account |
| `python manage.py test` | Runs the tests |
| `python manage.py check` | Checks the project for configuration problems |
| `ruff check .` | Runs the linter |
| `ruff format .` | Formats the code |

## Project structure

```
config/        The Django project: settings, root URLs, WSGI and ASGI entry points
accounts/      App for users. Holds the custom user model
tracker/       App for the tracker itself: pages, and later projects and runs
  templates/tracker/   The app's page templates and partials
templates/     Project-wide templates: base layout, navigation, 404 page
static/        Project-wide static files (favicon), and vendor/ for third-party files
manage.py      Command-line tool for every Django command
```

More apps are added as features are built.

## Django concepts used

_A full table mapping each topic to its files is added in the final docs PR._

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
| Function-based views: `render`, `JsonResponse`, `redirect`, `Http404` | `tracker/views.py` |
| A permanent redirect (301) with `redirect(..., permanent=True)` | `legacy_home` in `tracker/views.py` |
| Allowing only GET and HEAD with `@require_safe` (others get a 405) | `tracker/views.py`, `ReadOnlyViewTests` |
| Template engine: `render()` with a context, `{{ variables }}`, `{% for %}` / `{% empty %}`, `{% if %}`, filters | `tracker/templates/tracker/` |
| Template inheritance: `{% extends %}`, `{% block %}`, `{{ block.super }}` | `templates/base.html` and every page template |
| Partials with `{% include %}` | `templates/_nav.html`, `tracker/templates/tracker/_dataset_card.html` |
| `{% url %}` and `{% static %}` tags, `STATICFILES_DIRS`, `STATIC_ROOT` and `collectstatic` | `templates/base.html`, `config/settings.py` |
| Context processors (`request` in every template) | `templates/_nav.html` highlights the current page |
| Custom 404 page | `templates/404.html` |

### Pages so far

| Address | View | What it shows |
|---|---|---|
| `/` | `home` | Welcome page |
| `/home/` | `legacy_home` | Redirects to `/` |
| `/about/` | `about` | What RunBoard is |
| `/datasets/` | `dataset_list` | The real datasets the experiments use |
| `/datasets/<slug>/` | `dataset_detail` | One dataset, or a 404 if the slug is unknown |
| `/health/` | `health` | `{"status": "ok"}` as JSON |
| `/admin/` | Django admin | Admin site |

### Why the custom user model is in the first PR

Django recommends setting up a custom user model at the very start of a project, even if the built-in one is enough. Almost every other table ends up pointing at the user table, so swapping it after the first migration is very hard. My `User` extends `AbstractUser` and adds nothing yet, so it behaves exactly like Django's default. It is there so I can add fields later without a painful migration.

### How the templates fit together

`templates/base.html` holds the page frame: the `<head>`, header, navigation, and footer. It leaves named holes with `{% block title %}`, `{% block content %}`, and `{% block footer %}`. Each page starts with `{% extends 'base.html' %}` and only fills in those blocks, so the layout is written once. `{{ block.super }}` lets a page add to the base title instead of replacing it, which is how "Datasets | RunBoard" is built.

Small pieces used in more than one place are partials, pulled in with `{% include %}`. Their file names start with an underscore.

Django escapes every `{{ value }}` automatically, so text from a user or the URL can't inject HTML into the page.

Tailwind CSS 4.3.3 styles the pages. Its browser build is a file in `static/vendor/`, served by this site like the favicon, so the project needs no Node build step. It is not loaded from a CDN: a script from another server runs with full access to every page (it could read forms and the CSRF token), and a floating version such as `@4` would run whatever was published last.

The file is byte for byte the one in the official npm package `@tailwindcss/browser@4.3.3` (MIT licence, in `static/vendor/tailwindcss-LICENSE.txt`). A test checks its SHA-256, `a60c785630a06196808cbe79e6f7bdb4abcc8f4421a47b56f29338fc84805e3b`, so a change to it can't go unnoticed. `.gitattributes` stops Git from changing its line endings. To upgrade, download the new version's `dist/index.global.js` from npm, check it, replace the file, and update the checksum in the test. A production site would go one step further and compile the CSS ahead of time, with no Tailwind JavaScript in the browser at all.

## Linting and CI

Ruff checks the code for mistakes (unused imports, likely bugs, import order, Django-specific issues) and keeps the formatting consistent. Migration files are skipped because Django generates them.

A GitHub Actions workflow runs on every pull request, including stacked PRs:

1. `ruff check .`
2. `ruff format --check .`
3. `python manage.py check`
4. `python manage.py makemigrations --check --dry-run` (fails if a model changed without a migration)
5. `python manage.py test`
