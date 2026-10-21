"""The real datasets RunBoard's experiments are trained on.

Both ship with scikit-learn, so no download is needed. They are kept here as plain
Python data for now. Once the database models exist, this information moves into
tables and this file goes away.
"""

DATASETS = [
    {
        'slug': 'breast-cancer',
        'name': 'Breast cancer diagnosis',
        'source': 'Breast Cancer Wisconsin (Diagnostic) dataset',
        'task': 'Classify a tumour as malignant or benign from 30 cell measurements.',
        'samples': 569,
        'features': 30,
        'classes': 2,
    },
    {
        'slug': 'digits',
        'name': 'Handwritten digits',
        'source': 'Optical Recognition of Handwritten Digits dataset',
        'task': 'Recognise which digit (0 to 9) is written in an 8x8 pixel image.',
        'samples': 1797,
        'features': 64,
        'classes': 10,
    },
]


def get_dataset(slug):
    """Return the dataset with this slug, or None if there isn't one."""
    return next((dataset for dataset in DATASETS if dataset['slug'] == slug), None)
