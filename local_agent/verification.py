from time import monotonic

from .actions import Condition


class ActionVerifier:
    def __init__(self, evaluator):
        self.evaluator = evaluator
        self.application_settle_timeout = 5.0
        self.registry = None

    @staticmethod
    def expected(action):
        if action.expected_result:
            return action.expected_result
        if action.tool in ("app.open", "app.activate"):
            return Condition(type="application_is_active", value=action.arguments["name"])
        if action.tool == "app.close":
            return Condition(type="NOT", conditions=[Condition(type="application_is_running", value=action.arguments["name"])])
        if action.tool in ("screen.verify_text", "screen.wait_for_text"):
            return Condition(type="text_exists", value=action.arguments["text"])
        if action.tool == "ui.wait_for_element":
            return Condition(type="element_exists", selector={k: v for k, v in action.arguments.items() if k != "timeout"})
        return None

    def verify(self, action, result, context):
        if not result.success:
            return "FAILED"
        if result.dry_run:
            return "INCONCLUSIVE"
        expected = self.expected(action)
        if expected is None:
            if self.registry and self.registry.get(action.tool).verification == "structured_local_result":
                return "VERIFIED" if isinstance(result.data, dict) and result.data.get("verified") is True else "FAILED"
            return "INCONCLUSIVE"
        try:
            return "VERIFIED" if self.evaluator.evaluate(expected, context) else "FAILED"
        except Exception:
            return "INCONCLUSIVE"

    def verify_after_observation(self, action, result, context, observer):
        """Poll asynchronous application transitions without replaying their action."""
        status = self.verify(action, result, context)
        if not result.success or result.dry_run or action.tool not in ("app.open", "app.activate", "app.close"):
            return status
        end = min(context.guard.deadline, monotonic() + self.application_settle_timeout)
        while status != "VERIFIED" and monotonic() < end:
            context.guard.wait(min(0.2, max(0, end - monotonic())))
            context.update_observation(observer.observe())
            status = self.verify(action, result, context)
        return status

    def task_verified(self, context):
        if not context.task.success_criteria:
            return context.unresolved_inputs == 0
        try:
            return all(self.evaluator.evaluate(condition, context) for condition in context.task.success_criteria)
        except Exception:
            return False
