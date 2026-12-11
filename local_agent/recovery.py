import hashlib
import json

from .actions import Action
from .tasks import substitute


class ErrorRecoveryManager:
    permanent_errors = {"PermissionDenied", "SafetyViolation", "ValidationError", "DeadlineExceeded", "Cancelled"}

    def __init__(self, registry):
        self.registry = registry
        self.last_fingerprint = None
        self.same_count = 0

    def next_action(self, action, result, context):
        count = context.retry_counters.get(action.id, 0)
        if count >= action.retry.max_retries or result.error_code in self.permanent_errors:
            return None
        tool = self.registry.get(action.tool)
        # Never replay an input event that might already have reached the application.
        if not tool.retry_safe and result.execution_started:
            return None
        context.retry_counters[action.id] = count + 1
        context.guard.wait(min(10, action.retry.delay * action.retry.backoff ** count))
        step = context.workflow.pending
        if step and step.alternative:
            alternative = Action.model_validate(substitute(step.alternative.model_dump(), context.variables))
            alternative.id = action.id
            alternative.retry = action.retry
            return alternative
        return action

    def made_progress(self, action, result, context):
        if result.verification == "VERIFIED":
            self.same_count = 0
            self.last_fingerprint = None
            return True
        image = context.observation.image
        fingerprint = hashlib.sha256(json.dumps([action.id, action.tool, action.arguments], sort_keys=True, default=str).encode()
                                     + image.resize((32, 32)).tobytes()).digest()
        self.same_count = self.same_count + 1 if fingerprint == self.last_fingerprint else 1
        self.last_fingerprint = fingerprint
        return self.same_count <= 8
