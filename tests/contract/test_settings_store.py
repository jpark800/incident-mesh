from datetime import timedelta

from incimesh.core.models import RosterEntry, Settings
from incimesh.core.ports import SettingsStore


def test_settings_default_until_saved(settings_store: SettingsStore):
    assert settings_store.load() == Settings()

    settings = Settings(
        roster=(RosterEntry(name="Ana", slack_id="U1"), RosterEntry(name="Ben")),
        escalation_timeout=timedelta(minutes=5),
    )
    settings_store.save(settings)

    assert settings_store.load() == settings
