"""A small JSON API for scripts, authenticated with an API key.

    GET  /api/runs/   the runs the key's user can see (everyone's for a Reviewer or Admin), best
                      first, at most RUN_LIST_LIMIT of them. The answer says so:
                      {"runs": [...], "limit": 100, "truncated": true}
    POST /api/runs/   add a run (a JSON body, checked by the same rules as the form). It
                      needs the add_run permission, so a Reviewer's key gets a 403

The ApiKeyAuthenticationMiddleware has already set request.user from the key by the time
these views run.
"""

import json

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from accounts.decorators import api_key_required
from config.ratelimit import api_key_id, rate_limit

from .forms import RunApiForm
from .models import Run

# The most runs a GET returns, best first.
RUN_LIST_LIMIT = 100


def run_to_dict(run, request):
    return {
        'id': run.pk,
        'name': run.name,
        'project': run.project.name,
        'dataset': run.project.dataset.slug,
        'ml_model': run.ml_model.name,
        'optimizer': run.optimizer,
        'learning_rate': run.learning_rate,
        'batch_size': run.batch_size,
        'epochs': run.epochs,
        'accuracy': run.accuracy,
        'loss': run.loss,
        'tags': [tag.name for tag in run.tags.all()],
        'url': request.build_absolute_uri(run.get_absolute_url()),
    }


# csrf_exempt is the outermost decorator: it marks the final function, which is what
# Django's CSRF check looks at. That is safe only because api_key_required refuses
# requests that come with just a browser session.
@csrf_exempt
@api_key_required
@rate_limit('api', key=api_key_id)
@require_http_methods(['GET', 'POST'])
def runs_api(request):
    # The key acts as its user, with that user's role. A Reviewer's key can read, not write.
    needed = 'tracker.view_run' if request.method == 'GET' else 'tracker.add_run'
    if not request.user.has_perm(needed):
        return JsonResponse({'error': f'Your role does not allow this ({needed}).'}, status=403)

    if request.method == 'GET':
        # One row past the limit shows whether there are more, without a COUNT query.
        runs = list(
            Run.objects.visible_to(request.user)
            .select_related('project__dataset', 'ml_model')
            .prefetch_related('tags')[: RUN_LIST_LIMIT + 1]
        )
        truncated = len(runs) > RUN_LIST_LIMIT
        return JsonResponse(
            {
                'runs': [run_to_dict(run, request) for run in runs[:RUN_LIST_LIMIT]],
                'limit': RUN_LIST_LIMIT,
                'truncated': truncated,
            }
        )

    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({'error': 'The body must be JSON.'}, status=400)
    if not isinstance(data, dict):
        return JsonResponse({'error': 'The body must be a JSON object.'}, status=400)

    # The form takes a dictionary just as well as request.POST, so the API follows the same
    # rules as the "add a run" page, including the model's own validation.
    form = RunApiForm(data, user=request.user)
    if not form.is_valid():
        return JsonResponse({'errors': form.errors}, status=400)
    run = form.save()
    response = JsonResponse(run_to_dict(run, request), status=201)
    response['Location'] = run.get_absolute_url()
    return response
