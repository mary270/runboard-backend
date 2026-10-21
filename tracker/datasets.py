"""The real datasets RunBoard's experiments are trained on.

Both ship with scikit-learn, so no download is needed. They are kept here as plain
Python data for now. Once the database models exist, this information moves into
tables and this file goes away.
"""

DATASETS = {
    'breast-cancer': {
        'name': 'Breast cancer diagnosis',
        'source': 'Breast Cancer Wisconsin (Diagnostic) dataset',
        'task': 'Classify a tumour as malignant or benign from 30 cell measurements.',
        'samples': 569,
        'features': 30,
        'classes': 2,
    },
    'digits': {
        'name': 'Handwritten digits',
        'source': 'Optical Recognition of Handwritten Digits dataset',
        'task': 'Recognise which digit (0 to 9) is written in an 8x8 pixel image.',
        'samples': 1797,
        'features': 64,
        'classes': 10,
    },
}
