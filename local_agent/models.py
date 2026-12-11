from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


def uid() -> str:
    return uuid4().hex


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, allow_inf_nan=False)


class Point(Model):
    x: float
    y: float


class Rect(Model):
    x: float
    y: float
    width: float = Field(gt=0)
    height: float = Field(gt=0)

    @property
    def center(self) -> Point:
        return Point(x=self.x + self.width / 2, y=self.y + self.height / 2)

    def contains(self, x: float, y: float) -> bool:
        return self.x <= x < self.x + self.width and self.y <= y < self.y + self.height


class Display(Model):
    id: str
    bounds: Rect
    pixel_width: int = Field(gt=0)
    pixel_height: int = Field(gt=0)
    primary: bool = False


class UIElement(Model):
    element_id: str = Field(default_factory=uid)
    element_type: str = "text"
    label: str = ""
    description: str = ""
    value: Any = None
    accessibility_identifier: str | None = None
    bounding_box: Rect
    confidence: float = Field(default=1, ge=0, le=1)
    source: Literal["accessibility", "ocr", "image", "coordinates"]
    enabled: bool = True
    focused: bool = False
    application: str | None = None
    observation_id: str = ""

    @property
    def center(self) -> Point:
        return self.bounding_box.center


class OCRResult(Model):
    text: str
    bounding_box: Rect
    confidence: float = Field(ge=0, le=1)
    screen_position: Point | None = None


class ScreenObservation(Model):
    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)
    observation_id: str = Field(default_factory=uid)
    subtask_id: str | None = None
    execution_id: str | None = None
    timestamp: str = Field(default_factory=utcnow)
    image: Any = Field(default=None, exclude=True)
    screenshot_width: int = 0
    screenshot_height: int = 0
    bounds: Rect
    active_application: str | None = None
    active_application_aliases: list[str] = Field(default_factory=list)
    active_window: dict[str, Any] | None = None
    applications: list[str] = Field(default_factory=list)
    windows: list[dict[str, Any]] = Field(default_factory=list)
    displays: list[Display] = Field(default_factory=list)
    mouse_position: Point | None = None
    accessibility_elements: list[UIElement] = Field(default_factory=list)
    ocr_results: list[OCRResult] = Field(default_factory=list)
    visual_elements: list[UIElement] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    @property
    def logical_width(self) -> float:
        return self.bounds.width

    @property
    def logical_height(self) -> float:
        return self.bounds.height

    def has_text(self, text: str) -> bool:
        value = text.casefold()
        return any(value in r.text.casefold() for r in self.ocr_results) or any(
            value in (e.label + " " + str(e.value or "")).casefold()
            for e in self.accessibility_elements
        )
