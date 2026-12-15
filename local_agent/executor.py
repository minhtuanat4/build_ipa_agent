from threading import RLock
from time import monotonic

from .actions import ActionResult
from .errors import AgentError, Cancelled, DeadlineExceeded, PermissionDenied, SafetyViolation
from .models import utcnow
from .safety import sanitize


class ActionExecutor:
    """Single serialized desktop lane. No abandoned worker threads on timeouts."""
    _desktop_lock = RLock()

    def __init__(self, registry, computer, safety, guard, *, dry_run=False, target_resolver=None):
        self.registry, self.computer, self.safety, self.guard = registry, computer, safety, guard
        self.last_result = None
        self.dry_run, self.target_resolver = dry_run, target_resolver
        computer.bind_guard(guard)

    def execute(self, action):
        result = ActionResult(action_id=action.id, tool=action.tool, parameters=sanitize(action.arguments), dry_run=self.dry_run)
        self.last_result = result
        started = monotonic()
        with self._desktop_lock:
            tool = None
            try:
                self.guard.check()
                tool = self.registry.get(action.tool)
                arguments = tool.validate(action.arguments)
                self.guard.action_deadline = min(self.guard.deadline, monotonic() + tool.timeout)
                active = None
                target = None
                if not self.dry_run:
                    permissions = self.computer.permissions()
                    for requirement in tool.permissions:
                        if permissions.get(requirement) is not True:
                            raise PermissionDenied(f"Missing macOS permission: {requirement}")
                    app = self.computer.applications.get_frontmost_application()
                    active = app["name"] if app else None
                    if tool.name == "ui.click_element" and self.target_resolver:
                        target = self.target_resolver(arguments)
                self.safety.validate(tool, arguments, active_application=active, target=target, dry_run=self.dry_run)
                self.guard.check()
                if not self.dry_run and tool.risk != "read" and not tool.name.startswith("app."):
                    current_app = self.computer.applications.get_frontmost_application()
                    if not current_app or current_app["name"] != active:
                        raise SafetyViolation("The active application changed before dispatch")
                    if (not self.safety._application_transition_target(tool)
                            and not self.safety._authorized_flutter_terminal(tool, current_app["name"])):
                        self.safety.check_application(current_app["name"])
                if not self.dry_run:
                    result.execution_started = True
                    data = tool.handler(**arguments)
                    self.guard.check()
                    result.data = tool.output_adapter.validate_python(data)
                result.success = True
            except (Cancelled, DeadlineExceeded) as error:
                result.error_code = type(error).__name__
                result.error_message = str(error) if isinstance(error, Cancelled) else "Action deadline exceeded."
                raise
            except Exception as error:
                result.error_code = type(error).__name__
                # Third-party exceptions can contain text, credentials or task contents.
                result.error_message = str(error) if isinstance(error, AgentError) and tool is not None and tool.verification == "structured_local_result" else "Action failed; inspect the error code and local UI."
            finally:
                self.guard.action_deadline = self.guard.deadline
                result.ended_at = utcnow()
                result.duration = monotonic() - started
        return result
