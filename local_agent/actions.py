from typing import Any, Literal

from pydantic import Field, model_validator

from .models import Model, uid, utcnow


ConditionType = Literal["text_exists", "text_not_exists", "element_exists", "element_not_exists", "element_value_equals",
    "image_exists", "image_not_exists", "application_is_running", "application_is_active", "window_exists",
    "screen_changed", "screen_unchanged", "variable_equals", "variable_not_equals", "previous_action_succeeded",
    "previous_action_failed", "event", "state", "AND", "OR", "NOT"]


class Condition(Model):
    type: ConditionType
    value: Any = None
    name: str | None = None
    selector: dict[str, Any] = Field(default_factory=dict)
    conditions: list["Condition"] = Field(default_factory=list)

    @model_validator(mode="after")
    def shape(self):
        if self.type == "NOT" and len(self.conditions) != 1:
            raise ValueError("NOT requires one child")
        if self.type in ("AND", "OR") and not self.conditions:
            raise ValueError("AND/OR require children")
        if self.type not in ("AND", "OR", "NOT") and self.conditions:
            raise ValueError("Leaf conditions cannot contain children")
        if self.type in ("variable_equals", "variable_not_equals") and not self.name:
            raise ValueError("Variable conditions require name")
        if self.type in ("text_exists", "text_not_exists", "image_exists", "image_not_exists", "application_is_running", "application_is_active", "window_exists", "event", "state") and not isinstance(self.value, str):
            raise ValueError("This condition requires a string value")
        return self


class RetryPolicy(Model):
    max_retries: int = Field(default=0, ge=0, le=5)
    delay: float = Field(default=.3, ge=0, le=10)
    backoff: float = Field(default=2, ge=1, le=4)


class Action(Model):
    id: str = Field(default_factory=uid, pattern=r"^[A-Za-z0-9_-]{1,128}$")
    tool: str = Field(min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)
    expected_result: Condition | None = None
    retry: RetryPolicy = Field(default_factory=RetryPolicy)


class ActionResult(Model):
    action_id: str
    tool: str
    parameters: dict[str, Any]
    success: bool = False
    data: Any = Field(default=None, exclude=True)
    error_code: str | None = None
    error_message: str | None = None
    started_at: str = Field(default_factory=utcnow)
    ended_at: str | None = None
    duration: float = 0
    verification: Literal["VERIFIED", "FAILED", "INCONCLUSIVE"] = "INCONCLUSIVE"
    execution_started: bool = False
    dry_run: bool = False
    retry_count: int = 0


class Decision(Model):
    status: Literal["execute", "wait", "complete", "fail", "cancel", "confirmation"]
    action: Action | None = None
    seconds: float = Field(default=1, ge=0, le=60)
    reason: str = ""
    next_state: Literal["APPLICATION_OPENING", "APPLICATION_READY", "FINDING_ELEMENT"] | None = None

    @model_validator(mode="after")
    def shape(self):
        if self.next_state is not None and self.status != "execute":
            raise ValueError("Preparatory state changes require an execute decision")
        if (self.status == "execute") != (self.action is not None):
            raise ValueError("Only execute decisions must contain an action")
        return self

    @classmethod
    def execute(cls, tool, arguments=None, **kwargs):
        return cls(status="execute", action=Action(tool=tool, arguments=arguments or {}, **kwargs))

    @classmethod
    def complete(cls):
        return cls(status="complete")

    @classmethod
    def wait(cls, seconds=1):
        return cls(status="wait", seconds=seconds)
