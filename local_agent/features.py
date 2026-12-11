"""Additive capability flags; no optional controller imports or side effects."""
from pydantic import Field
from .models import Model


class Feature(Model):
    enabled: bool = False


class Features(Model):
    computer_automation: Feature = Field(default_factory=lambda: Feature(enabled=True))
    workflow_automation: Feature = Field(default_factory=lambda: Feature(enabled=True))
    developer_automation: Feature = Field(default_factory=Feature)
    workflow_recording: Feature = Field(default_factory=Feature)
    # None retains the existing local_ai.enabled configuration behavior.
    local_ai: Feature | None = None
