from django.db import migrations
from django.db.models import F

DIGITS_SLUG = 'digits'
DIGITS_IMAGE_SIZE = 8  # the scikit-learn digits are 8x8 pixel images


def attach_image_size_to_digits(apps, schema_editor):
    """A data migration: it changes rows, not columns.

    The digits dataset was saved as a plain Dataset before ImageDataset existed. With
    multi-table inheritance an existing parent row has no child row, so one is added here.
    apps.get_model() gives the models as they were at this point in the migration history,
    not the current code, so the migration keeps working after the models change again.
    """
    Dataset = apps.get_model('tracker', 'Dataset')
    ImageDataset = apps.get_model('tracker', 'ImageDataset')

    for parent in Dataset.objects.filter(slug=DIGITS_SLUG):
        if ImageDataset.objects.filter(pk=parent.pk).exists():
            continue
        child = ImageDataset(
            dataset_ptr_id=parent.pk,
            image_width=DIGITS_IMAGE_SIZE,
            image_height=DIGITS_IMAGE_SIZE,
        )
        # raw=True saves only the child's own table. The parent row already exists, and
        # saving it again would overwrite it with the blank values on this new object.
        child.save_base(raw=True)


def updated_at_starts_as_created_at(apps, schema_editor):
    """Existing projects and runs were last changed when they were created.

    0002 added updated_at with auto_now, which fills the column with the time the
    migration runs, so every old row would look edited on the day of the deploy.
    QuerySet.update() doesn't call save(), so auto_now doesn't overwrite the copy.
    """
    for name in ('Project', 'Run'):
        apps.get_model('tracker', name).objects.update(updated_at=F('created_at'))


class Migration(migrations.Migration):
    dependencies = [
        ('tracker', '0002_imagedataset_toprun_project_updated_at_and_more'),
    ]

    operations = [
        # Going backwards does nothing here. Reversing 0002 drops the ImageDataset table,
        # and deleting a child through the ORM would delete the parent row as well.
        migrations.RunPython(attach_image_size_to_digits, migrations.RunPython.noop),
        migrations.RunPython(updated_at_starts_as_created_at, migrations.RunPython.noop),
    ]
