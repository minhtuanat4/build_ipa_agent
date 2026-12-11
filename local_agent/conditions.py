from .detection import Selector
from .errors import AgentError, ElementNotFound
from .tasks import substitute
from .actions import Condition


class ConditionEvaluator:
    def __init__(self, detector):
        self.detector = detector

    def evaluate(self, condition, context):
        condition = Condition.model_validate(substitute(condition.model_dump(), context.variables))
        kind, value = condition.type, condition.value
        if kind == "AND":
            return all(self.evaluate(c, context) for c in condition.conditions)
        if kind == "OR":
            return any(self.evaluate(c, context) for c in condition.conditions)
        if kind == "NOT":
            return not self.evaluate(condition.conditions[0], context)
        if kind in ("variable_equals", "variable_not_equals"):
            if condition.name not in context.variables:
                raise AgentError("Condition references an undefined variable")
            equal = context.variables[condition.name] == value
            return equal if kind == "variable_equals" else not equal
        if kind.startswith("previous_action_"):
            return bool(context.history) and context.history[-1].success == (kind == "previous_action_succeeded")
        if kind == "event":
            return value in context.events
        if kind == "state":
            return context.state.value == value
        observation = context.observation
        if observation is None:
            raise AgentError("Condition requires a screen observation")
        if kind == "application_is_running":
            return value in observation.applications
        if kind == "application_is_active":
            names = [observation.active_application or "", *observation.active_application_aliases]
            return value.casefold() in [name.casefold() for name in names]
        if kind == "window_exists":
            return any(value.casefold() in str(window.get("title", "")).casefold() for window in observation.windows)
        if kind in ("screen_changed", "screen_unchanged"):
            if context.previous_observation is None:
                raise AgentError("Screen comparison needs a previous observation")
            changed = 1-self.detector.vision.compare_images(context.previous_observation.image, observation.image) > .005
            return changed if kind == "screen_changed" else not changed
        if kind.startswith("text_"):
            selector = {"text": value, "exact": False, **condition.selector}
        elif kind.startswith("image_"):
            if not self.detector.template_matching:
                raise AgentError("Template matching is disabled")
            selector = {"image": value, **condition.selector}
        else:
            selector = condition.selector or {"text": value}
        if kind == "element_value_equals":
            return self.detector.read_element_value(observation, selector) == value
        matches = self.detector.find_all(observation, Selector.model_validate(selector))
        if not matches and observation.warnings:
            # Failed OCR/AX must never prove that a message or element is absent.
            raise AgentError("Observation is incomplete; cannot establish element absence")
        return not matches if "not_exists" in kind else bool(matches)
