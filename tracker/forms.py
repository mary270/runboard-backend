"""Forms.

A form draws HTML inputs, validates what comes back, and turns it into Python values.
Validation runs in layers: the field's own checks, then clean_<field>() methods, and,
for a ModelForm, the model's validators and unique constraints.
"""

from django import forms
from django.core.exceptions import ValidationError

from .models import Dataset, Optimizer, Project, Run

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
            # Checkboxes are styled by the browser and drawn as a list, not as one input.
            if isinstance(field.widget, forms.CheckboxSelectMultiple):
                continue
            existing = field.widget.attrs.get('class', '')
            field.widget.attrs['class'] = f'{existing} {INPUT_CLASSES}'.strip()


class RunFilterForm(TailwindFormMixin, forms.Form):
    """A plain Form: it is not tied to a model and never saves anything.

    It checks the ?dataset= and ?optimizer= values from the address, and remembers which
    choices are selected.
    """

    dataset = forms.ModelChoiceField(
        queryset=Dataset.objects.all(),
        to_field_name='slug',
        required=False,
        empty_label='All datasets',
    )
    optimizer = forms.ChoiceField(
        choices=[('', 'All optimizers'), *Optimizer.choices],
        required=False,
    )


class ProjectForm(TailwindFormMixin, forms.ModelForm):
    """A ModelForm builds its fields from the model, and form.save() writes the row."""

    class Meta:
        model = Project
        fields = ['name', 'dataset']

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_name(self):
        name = self.cleaned_data['name'].strip()
        # The owner is not a field of this form, so Django skips the "unique per owner"
        # constraint while validating. The database still enforces it; this check gives a
        # friendly message instead of an error page.
        duplicates = Project.objects.filter(owner=self.user, name=name)
        if duplicates.exclude(pk=self.instance.pk).exists():
            raise ValidationError('You already have a project with this name.')
        return name


class RunForm(TailwindFormMixin, forms.ModelForm):
    class Meta:
        model = Run
        fields = [
            'project',
            'ml_model',
            'name',
            'optimizer',
            'learning_rate',
            'batch_size',
            'epochs',
            'accuracy',
            'loss',
            'notes',
            'tags',
        ]
        # A widget is the HTML input a field uses.
        widgets = {
            'learning_rate': forms.NumberInput(attrs={'step': 'any', 'min': 0}),
            'accuracy': forms.NumberInput(attrs={'step': '0.01', 'min': 0, 'max': 100}),
            'loss': forms.NumberInput(attrs={'step': 'any', 'min': 0}),
            'notes': forms.Textarea(attrs={'rows': 3}),
            'tags': forms.CheckboxSelectMultiple,
        }
        labels = {'ml_model': 'Model', 'batch_size': 'Batch size', 'learning_rate': 'Learning rate'}
        help_texts = {
            'name': 'Use dashes instead of spaces, for example mlp-64-adam.',
            'learning_rate': 'Above 0 and at most 1.',
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        # Only offer the projects that belong to this user.
        self.fields['project'].queryset = Project.objects.filter(owner=user)

    def clean_name(self):
        name = self.cleaned_data['name'].strip()
        if ' ' in name:
            raise ValidationError('Use dashes instead of spaces, for example mlp-64-adam.')
        return name

    def clean_learning_rate(self):
        learning_rate = self.cleaned_data['learning_rate']
        # The model only requires 0 or more; a learning rate of 0 never trains anything.
        if learning_rate <= 0 or learning_rate > 1:
            raise ValidationError('Enter a learning rate above 0 and at most 1.')
        return learning_rate
