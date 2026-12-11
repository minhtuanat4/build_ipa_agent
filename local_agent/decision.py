from abc import ABC, abstractmethod
from dataclasses import dataclass

from .actions import Condition, Decision


class DecisionEngine(ABC):
    @abstractmethod
    def decide(self, context) -> Decision: ...


@dataclass
class Rule:
    rule_id: str
    description: str
    priority: int
    condition: Condition
    action: Decision
    next_state: str | None = None
    max_executions: int = 1
    minimum_step_interval: int = 0

    def __post_init__(self):
        if not (1 <= self.max_executions <= 100) or self.minimum_step_interval < 0:
            raise ValueError("Rules require bounded execution constraints")
        if self.next_state:
            from .state import State
            State(self.next_state)


class RuleBasedDecisionEngine(DecisionEngine):
    def __init__(self, evaluator, rules=()):
        self.evaluator = evaluator
        self.rules = sorted(rules, key=lambda rule: -rule.priority)
        if len({r.rule_id for r in self.rules}) != len(self.rules):
            raise ValueError("Rule IDs must be unique")
        self.session_id = None
        self.fired = {}
        self.last_step = {}

    def decide(self, context):
        if self.session_id != context.session_id:
            self.fired.clear()
            self.last_step.clear()
            self.session_id = context.session_id
        for rule in self.rules:
            key = (context.session_id, rule.rule_id)
            if self.fired.get(key, 0) >= rule.max_executions:
                continue
            if context.step_count-self.last_step.get(key, -10000) < rule.minimum_step_interval:
                continue
            if self.evaluator.evaluate(rule.condition, context):
                self.fired[key] = self.fired.get(key, 0) + 1
                self.last_step[key] = context.step_count
                return Decision.model_validate({**rule.action.model_dump(), "next_state": rule.next_state})
        action = context.workflow.next_action(context)
        return Decision(status="execute", action=action) if action else Decision.complete()


class MockDecisionEngine(DecisionEngine):
    def __init__(self, decisions):
        self.decisions = iter(decisions)

    def decide(self, context):
        return next(self.decisions, Decision.complete())
