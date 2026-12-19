"""The two presets an admin starts with. No tools or limits yet: they are filled in on the preset page."""

from django.db import migrations

SEED = (("Family", 10), ("Client", 5))


def seed(apps, schema_editor):
    Preset = apps.get_model("accounts", "Preset")
    for name, space_gb in SEED:
        Preset.objects.get_or_create(name=name, defaults={"space_gb": space_gb, "tools": []})


def unseed(apps, schema_editor):
    """Only an untouched seed goes: a preset someone has filled in, or that people started from, stays."""
    Preset = apps.get_model("accounts", "Preset")
    PresetLimit = apps.get_model("accounts", "PresetLimit")
    Person = apps.get_model("accounts", "Person")
    for name, space_gb in SEED:
        for preset in Preset.objects.filter(name=name, space_gb=space_gb):
            if preset.tools:
                continue
            if PresetLimit.objects.filter(preset_id=preset.pk).exists():
                continue
            if Person.objects.filter(preset_id=preset.pk).exists():
                continue
            # Not .delete(): the collector trips over the historical models when migrating to zero,
            # and the guards above mean there is nothing to cascade to.
            Preset.objects.filter(pk=preset.pk)._raw_delete(schema_editor.connection.alias)


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0003_admin_names"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
