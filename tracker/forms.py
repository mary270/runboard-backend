"""Forms.

A form draws HTML inputs, validates what comes back, and turns it into Python values.
Validation runs in layers: the field's own checks, then clean_<field>() methods, and,
for a ModelForm, the model's validators and unique constraints.
"""

from django import forms
from django.core.exceptions import ValidationError

from config.forms import TailwindFormMixin

from .models import Dataset, MLModel, Optimizer, Project, Run, Tag, TrainingJob


class RunFilterForm(TailwindFormMixin, forms.Form):
    """A plain Form: it is not tied to a model and never saves anything.

    It checks the ?dataset=, ?optimizer= and ?top= values from the address, and remembers
    which choices are selected.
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
    top = forms.BooleanField(required=False, label='Only top runs')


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
        self.fields['project'].queryset = Project.objects.for_user(user)


class RunApiForm(RunForm):
    """RunForm for the API: the project, the model, and the tags are given by name.

    A script knows "Digits baseline" and "MLP 64", not their ids. to_field_name makes a
    choice field look rows up by that column instead of by id.
    """

    project = forms.ModelChoiceField(queryset=Project.objects.none(), to_field_name='name')
    ml_model = forms.ModelChoiceField(queryset=MLModel.objects.all(), to_field_name='name')
    tags = forms.ModelMultipleChoiceField(
        queryset=Tag.objects.all(), to_field_name='name', required=False
    )


class TrainingJobForm(TailwindFormMixin, forms.ModelForm):
    """The settings for a network to train in the background."""

    class Meta:
        model = TrainingJob
        fields = ['ml_model', 'optimizer', 'learning_rate', 'max_epochs']
        widgets = {'learning_rate': forms.NumberInput(attrs={'step': 'any', 'min': 0})}
        labels = {'ml_model': 'Model', 'max_epochs': 'Most epochs'}
