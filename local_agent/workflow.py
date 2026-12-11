from collections import deque

from .actions import Action, Condition
from .errors import AgentError
from .tasks import substitute


class WorkflowEngine:
    def __init__(self, task, evaluator):
        self.task, self.evaluator = task, evaluator
        self.queue = deque(task.steps)
        self.pending = None
        self.completed = set()
        self.expansions = 0

    def _prepend(self, steps):
        self.queue.extendleft(reversed(steps))

    def next_action(self, context):
        if self.pending:
            return self.resolve(self.pending, context)
        while self.queue:
            context.guard.check()
            self.expansions += 1
            if self.expansions > self.task.max_steps * 10:
                raise AgentError("Workflow expansion limit exceeded")
            step = self.queue.popleft()
            if isinstance(step, tuple):
                self.completed.add(step[1])
                continue
            if any(dependency not in self.completed for dependency in step.depends_on):
                raise AgentError("Step dependency is not satisfied; dependencies must precede consumers")
            if step.tool:
                self.pending = step
                return self.resolve(step, context)
            if step.condition:
                condition = Condition.model_validate(substitute(step.condition.model_dump(), context.variables))
                selected = step.on_true if self.evaluator.evaluate(condition, context) else step.on_false
                self._prepend([*selected, ("complete", step.id)])
            elif step.repeat:
                proceed = step.while_condition is None or self.evaluator.evaluate(
                    Condition.model_validate(substitute(step.while_condition.model_dump(), context.variables)), context)
                if proceed:
                    tail = step.model_copy(update={"repeat": step.repeat - 1}) if step.repeat > 1 else ("complete", step.id)
                    self._prepend([*step.steps, tail])
                else:
                    self.completed.add(step.id)
            elif step.call:
                self._prepend([*self.task.workflows[step.call], ("complete", step.id)])
        return None

    @staticmethod
    def resolve(step, context):
        return Action.model_validate(substitute(step.action().model_dump(), context.variables))

    def commit(self, result, context):
        step = self.pending
        if step is None:
            return
        if result.success:
            self.completed.add(step.id)
            if step.save_as:
                context.variables[step.save_as] = result.data
        elif step.on_error:
            self._prepend(step.on_error)
        else:
            raise AgentError("Workflow step failed without a successful recovery")
        self.pending = None

    @staticmethod
    def validate_tools(task, registry):
        def visit(steps):
            for step in steps:
                if step.tool:
                    tool = registry.get(step.tool)
                    # Validate concrete inputs now, and all runtime substitutions again later.
                    if "${" not in str(step.arguments):
                        tool.validate(step.arguments)
                    if step.alternative:
                        alternate = registry.get(step.alternative.tool)
                        if "${" not in str(step.alternative.arguments):
                            alternate.validate(step.alternative.arguments)
                for children in (step.steps, step.on_true, step.on_false, step.on_error):
                    visit(children)
        visit(task.steps)
        for steps in task.workflows.values():
            visit(steps)
