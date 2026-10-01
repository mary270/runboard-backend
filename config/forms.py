"""Form helpers shared by every app."""

from django import forms

INPUT_CLASSES = (
    'w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm '
    'focus:border-indigo-500 focus:outline-2 focus:outline-indigo-500/30 '
    'dark:border-slate-700 dark:bg-slate-950'
)


class TailwindFormMixin:
    """Give every input the same Tailwind classes, so they are not repeated in each form."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            # Checkboxes are styled by the browser, not as a full-width text input.
            if isinstance(field.widget, (forms.CheckboxSelectMultiple, forms.CheckboxInput)):
                continue
            existing = field.widget.attrs.get('class', '')
            field.widget.attrs['class'] = f'{existing} {INPUT_CLASSES}'.strip()
