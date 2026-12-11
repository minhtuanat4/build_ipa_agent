from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .errors import AgentError
from .models import uid


class State(str, Enum):
    PENDING = "PENDING"
    INITIALIZING = "INITIALIZING"
    INITIAL = "INITIAL"
    RUNNING = "RUNNING"
    WAITING = "WAITING"
    APPLICATION_OPENING = "APPLICATION_OPENING"
    APPLICATION_READY = "APPLICATION_READY"
    FINDING_ELEMENT = "FINDING_ELEMENT"
    EXECUTING_ACTION = "EXECUTING_ACTION"
    VERIFYING = "VERIFYING"
    RECOVERING = "RECOVERING"
    WAITING_FOR_USER = "WAITING_FOR_USER"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    PAUSED = "PAUSED"


TERMINAL = {State.COMPLETED, State.FAILED, State.CANCELLED, State.PAUSED}
ALLOWED = {
    State.PENDING: {State.INITIALIZING},
    State.INITIALIZING: {State.INITIAL, State.RUNNING},
    State.INITIAL: {State.RUNNING},
    State.RUNNING: {State.APPLICATION_OPENING, State.APPLICATION_READY, State.FINDING_ELEMENT, State.EXECUTING_ACTION,
                    State.WAITING, State.WAITING_FOR_USER, State.VERIFYING, State.COMPLETED},
    State.APPLICATION_OPENING: {State.APPLICATION_READY, State.EXECUTING_ACTION, State.RUNNING},
    State.APPLICATION_READY: {State.RUNNING, State.FINDING_ELEMENT, State.EXECUTING_ACTION},
    State.FINDING_ELEMENT: {State.RUNNING, State.EXECUTING_ACTION, State.RECOVERING},
    State.EXECUTING_ACTION: {State.VERIFYING, State.RECOVERING, State.WAITING_FOR_USER},
    State.VERIFYING: {State.RUNNING, State.RECOVERING, State.COMPLETED},
    State.RECOVERING: {State.RUNNING, State.EXECUTING_ACTION, State.WAITING_FOR_USER},
    State.WAITING: {State.RUNNING},
    State.WAITING_FOR_USER: {State.RUNNING, State.EXECUTING_ACTION},
}


class StateMachine:
    def __init__(self):
        self.state = State.PENDING

    def transition(self, target):
        target = State(target)
        if self.state in TERMINAL:
            raise AgentError("Terminal states cannot be resumed")
        if target not in ALLOWED.get(self.state, set()) and target not in (State.FAILED, State.CANCELLED, State.PAUSED):
            raise AgentError("Invalid execution state transition")
        self.state = target


@dataclass
class ExecutionContext:
    task: Any
    workflow: Any
    guard: Any
    history_limit: int = 200
    session_id: str = field(default_factory=uid)
    machine: StateMachine = field(default_factory=StateMachine)
    observation: Any = None
    previous_observation: Any = None
    variables: dict = field(default_factory=dict)
    retry_counters: dict = field(default_factory=dict)
    events: set = field(default_factory=set)
    step_count: int = 0
    current_step: str | None = None
    failure: str | None = None
    failure_detail: str | None = None
    unresolved_inputs: int = 0
    total_actions: int = 0
    warnings: list[str] = field(default_factory=list)

    def __post_init__(self):
        self.history = deque(maxlen=self.history_limit)
        self.verification_history = deque(maxlen=self.history_limit)
        self.variables = dict(self.task.variables)

    @property
    def state(self):
        return self.machine.state

    def transition(self, target):
        self.machine.transition(target)

    def check_limits(self):
        self.guard.check()
        if self.step_count >= self.task.max_steps:
            raise AgentError("Maximum decision/action steps reached")

    def update_observation(self, observation):
        self.previous_observation, self.observation = self.observation, observation

    def record(self, result):
        self.history.append(result)
        self.verification_history.append(result.verification)
        self.total_actions += 1
        self.events = {"previous_action_succeeded" if result.success else "previous_action_failed"}

    def is_terminal(self):
        return self.state in TERMINAL
