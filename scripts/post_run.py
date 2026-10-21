"""Train one network on a real dataset and send the result to RunBoard with an API key.

This is what a training script on another computer would do. It doesn't import Django or
touch the database: it trains with scikit-learn, then talks to RunBoard over HTTP, with
the key in the Authorization header.

    $env:RUNBOARD_API_KEY="rb_..."      (PowerShell)
    set RUNBOARD_API_KEY=rb_...          (Command Prompt)
    export RUNBOARD_API_KEY=rb_...       (macOS or Linux)
    python scripts/post_run.py --project "Digits baseline" --dataset digits --hidden 64 \
        --optimizer adam --lr 0.005

The project must be one of yours, and the model ("MLP 64" for --hidden 64) must already
exist in RunBoard. Any error RunBoard sends back is printed.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
import warnings

from sklearn.datasets import load_breast_cancer, load_digits
from sklearn.exceptions import ConvergenceWarning
from sklearn.model_selection import train_test_split
from sklearn.neural_network import MLPClassifier
from sklearn.preprocessing import StandardScaler

DATASETS = {'breast-cancer': load_breast_cancer, 'digits': load_digits}
# The same split and batch size as the train_runs command, so the results compare fairly.
RANDOM_STATE = 42
TEST_SIZE = 0.25
BATCH_SIZE = 32
DEFAULT_URL = 'http://localhost:8000/api/runs/'


def model_name(hidden):
    """'128,64' -> 'MLP 128-64', the name RunBoard knows the network by."""
    return 'MLP ' + '-'.join(size.strip() for size in hidden.split(','))


def train(dataset, hidden, optimizer, learning_rate, max_epochs):
    """Train one MLPClassifier and return its epochs, test accuracy (percent), and loss."""
    data = DATASETS[dataset]()
    x_train, x_test, y_train, y_test = train_test_split(
        data.data, data.target, test_size=TEST_SIZE, random_state=RANDOM_STATE, stratify=data.target
    )
    scaler = StandardScaler().fit(x_train)
    classifier = MLPClassifier(
        hidden_layer_sizes=tuple(int(size) for size in hidden.split(',')),
        solver=optimizer,
        learning_rate_init=learning_rate,
        batch_size=BATCH_SIZE,
        max_iter=max_epochs,
        random_state=RANDOM_STATE,
    )
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', ConvergenceWarning)
        classifier.fit(scaler.transform(x_train), y_train)
    return {
        'epochs': int(classifier.n_iter_),
        'accuracy': float(round(classifier.score(scaler.transform(x_test), y_test) * 100, 2)),
        'loss': float(round(classifier.loss_, 4)),
    }


def build_payload(args, result):
    """The JSON body for POST /api/runs/."""
    name = args.name or f'mlp-{args.hidden.replace(",", "-")}-{args.optimizer}-lr{args.lr}-api'
    return {
        'project': args.project,
        'ml_model': model_name(args.hidden),
        'name': name,
        'optimizer': args.optimizer,
        'learning_rate': args.lr,
        'batch_size': BATCH_SIZE,
        'notes': f'Sent by scripts/post_run.py. scikit-learn MLPClassifier, seed {RANDOM_STATE}.',
        **result,
    }


def post_run(url, api_key, payload):
    """Send the run. Returns (HTTP status, decoded JSON answer)."""
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        method='POST',
        headers={'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json'},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        # 4xx and 5xx answers arrive as an exception. RunBoard's API answers in JSON, but a
        # wrong --url (a 404 page), a server error (500.html), or a proxy answers in HTML.
        body = error.read()
        try:
            return error.code, json.loads(body or b'{}')
        except json.JSONDecodeError:
            return error.code, {'error': body.decode(errors='replace').strip()[:500]}


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--project', required=True, help='Name of one of your projects.')
    parser.add_argument('--dataset', required=True, choices=sorted(DATASETS))
    parser.add_argument('--hidden', default='64', help='Hidden layer sizes, for example 128,64.')
    parser.add_argument('--optimizer', default='adam', choices=['adam', 'sgd'])
    parser.add_argument('--lr', type=float, default=0.001, help='Learning rate.')
    parser.add_argument('--epochs', type=int, default=100, help='The most epochs to train.')
    parser.add_argument('--name', help='Run name. Built from the settings when left out.')
    parser.add_argument('--url', default=os.environ.get('RUNBOARD_URL', DEFAULT_URL))
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    api_key = os.environ.get('RUNBOARD_API_KEY')
    if not api_key:
        print('Set RUNBOARD_API_KEY to a key from your RunBoard profile page.', file=sys.stderr)
        return 2

    print(f'Training {model_name(args.hidden)} on {args.dataset}...')
    result = train(args.dataset, args.hidden, args.optimizer, args.lr, args.epochs)
    print(f'  accuracy {result["accuracy"]}%, loss {result["loss"]}, {result["epochs"]} epochs')

    status, answer = post_run(args.url, api_key, build_payload(args, result))
    if status == 201:
        print(f'Saved as "{answer["name"]}": {answer["url"]}')
        return 0
    print(f'RunBoard answered {status}: {json.dumps(answer, indent=2)}', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
