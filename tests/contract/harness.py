"""Contract test harness: every port's suite runs against each implementation registered here.

To register an implementation, add a factory to IMPLEMENTATIONS under its port. A factory takes
pytest's tmp_path and returns a fresh instance, or a harness for ports whose effects can't be
seen through the port itself. A port with no implementation yet shows its suite as skipped.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from incimesh.core.ports import ActionAdapter, IntakeAdapter, Notifier, Scheduler


@dataclass
class SchedulerHarness:
    scheduler: Scheduler
    run_due: Callable[[datetime], list[Mapping[str, str]]]
    """Runs the jobs due at the given time and returns their payloads."""


@dataclass
class NotifierHarness:
    notifier: Notifier
    pages: Callable[[], list[tuple[str, str]]]
    """(incident ID, person's name) for each page delivered, in order."""


@dataclass
class IntakeHarness:
    adapter: IntakeAdapter
    firing: Mapping[str, Any]
    """The source's payload for a firing checkout error-rate alert."""
    resolved: Mapping[str, Any]
    """The same alert, resolved."""


@dataclass
class ActionHarness:
    adapter: ActionAdapter
    applied: Callable[[], list[str]]
    """The action IDs the source system has applied, in order."""


IMPLEMENTATIONS: dict[str, list[Callable[[Path], Any]]] = {
    "event_store": [],
    "settings_store": [],
    "blob_store": [],
    "retriever": [],
    "scheduler": [],
    "notifier": [],
    "intake": [],
    "action_adapter": [],
}
