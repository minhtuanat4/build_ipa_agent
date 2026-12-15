from .actions import Action, ActionResult, Decision
from .errors import AgentError, Cancelled, DeadlineExceeded
from .state import ExecutionContext, State
from .tasks import substitute
from .workflow import WorkflowEngine
from .safety import sanitize
from pydantic import ValidationError
import re


class AgentOrchestrator:
    def __init__(self, task_manager, observer, decision_engine, registry, executor, verifier,
                 recovery, safety, reporter, evaluator, *, history_limit=200):
        self.task_manager, self.observer, self.decision_engine = task_manager, observer, decision_engine
        self.registry, self.executor, self.verifier = registry, executor, verifier
        self.recovery, self.safety, self.reporter, self.evaluator = recovery, safety, reporter, evaluator
        self.history_limit = history_limit
        self.report_path = None
        self.initial_warnings = []
        self.resumable = False
        self.resume_payload = None
        self.extension = None

    def run(self, task):
        # Serialize complete sessions too: held keys must not span another task.
        with self.executor._desktop_lock:
            return self._run_locked(task)

    def _run_locked(self, task):
        workflow = WorkflowEngine(task, self.evaluator)
        context = ExecutionContext(task, workflow, self.executor.guard, self.history_limit)
        if self.resume_payload:
            from .sessions import restore
            restore(context, self.resume_payload)
        context.warnings.extend(self.initial_warnings)
        self.task_manager.track(context)
        try:
            context.transition(State.INITIALIZING)
            WorkflowEngine.validate_tools(task, self.registry)
            context.transition(State.RUNNING)
            if self.extension:
                self.extension.start(context)
            if not task.steps:
                context.transition(State.COMPLETED)
                return context
            if self.executor.dry_run:
                self._dry_run(context)
                context.transition(State.COMPLETED)
                return context
            if self.resume_payload and self.resume_payload.get("resume_application"):
                context.update_observation(self.observer.observe())
                from .actions import Condition
                if not self.evaluator.evaluate(Condition(type="application_is_active", value=self.resume_payload["resume_application"]), context):
                    raise Cancelled("Restore the original application before resuming")
            while not context.is_terminal():
                # Completion itself does not consume an action slot.
                context.guard.check()
                previous = self.executor.last_result
                if previous is None or previous.tool not in ('xcode.select_release_testing', 'upload.enter_login_credentials', 'upload.submit_website_login'):
                    context.update_observation(self.observer.observe())
                decision = self.decision_engine.decide(context)
                if decision.status == "complete":
                    if not self.verifier.task_verified(context):
                        context.failure = "UNVERIFIED_OUTCOME"
                        context.transition(State.FAILED)
                    else:
                        context.unresolved_inputs = 0
                        context.transition(State.COMPLETED)
                    break
                context.check_limits()
                if decision.next_state:
                    context.transition(decision.next_state)
                if decision.status == "cancel":
                    raise Cancelled("Decision requested cancellation")
                if decision.status == "fail":
                    raise AgentError("Decision engine stopped the task")
                if decision.status == "wait":
                    context.step_count += 1
                    context.transition(State.WAITING)
                    context.guard.wait(decision.seconds)
                    context.transition(State.RUNNING)
                    continue
                if decision.status == "confirmation":
                    context.step_count += 1
                    context.transition(State.WAITING_FOR_USER)
                    if not self.safety.confirm("The workflow requests assistance. Continue after reviewing the screen?"):
                        raise Cancelled("User declined assistance")
                    context.guard.check()
                    context.transition(State.RUNNING)
                    continue
                action = decision.action
                context.current_step = action.id
                self._execute_with_recovery(action, context)
            return context
        except (Cancelled, KeyboardInterrupt) as error:
            context.failure = "PAUSED_BY_USER" if self.resumable else "CANCELLED"
            if isinstance(error, Cancelled):
                context.failure_detail = str(error)
            context.guard.cancelled.set()
            if not context.is_terminal():
                context.transition(State.PAUSED if self.resumable else State.CANCELLED)
            return context
        except Exception as error:
            context.failure = type(error).__name__
            if self.extension and isinstance(error, AgentError):
                recent = context.history[-1] if context.history else None
                context.failure_detail = (recent.error_message if recent and not recent.success and recent.error_message else str(error))
            if not context.is_terminal():
                context.transition(State.FAILED)
            return context
        finally:
            if self.extension:
                try:
                    self.extension.finish(context)
                except Exception as error:
                    context.failure = "ExtensionCleanup:" + type(error).__name__
                    context.machine.state = State.FAILED
                    context.warnings.append("Developer cleanup needs manual review; backups preserved")
            if not self.executor.dry_run:
                self.executor.computer.release_inputs()
            if self.resumable and not self.executor.dry_run and "flutter_ipa" not in context.task.variables:
                from .sessions import save
                try:
                    save(context, self.reporter.directory)
                    context.warnings.append("Resume checkpoint: " + str(self.reporter.directory / context.session_id / "checkpoint.json"))
                except (TypeError, ValueError):
                    context.warnings.append("Checkpoint unavailable: workflow variables contain non-JSON data")
            self.report_path = self.reporter.write(context, dry_run=self.executor.dry_run)

    def _execute_with_recovery(self, action, context):
        original_action = action
        while True:
            context.check_limits()
            context.step_count += 1
            context.transition(State.EXECUTING_ACTION)
            try:
                result = self.executor.execute(action)
            except (Cancelled, DeadlineExceeded, KeyboardInterrupt):
                if self.executor.last_result is not None:
                    context.record(self.executor.last_result)
                raise
            context.transition(State.VERIFYING)
            # Retain the attempted action even if post-action observation fails.
            try:
                if not action.tool.startswith('xcode.') and action.tool not in ('upload.enter_login_credentials', 'upload.submit_website_login'):
                    context.update_observation(self.observer.observe())
                result.verification = self.verifier.verify_after_observation(action, result, context, self.observer)
            except BaseException:
                result.success = False
                result.verification = "INCONCLUSIVE"
                result.error_code = "PostActionObservationFailed"
                context.record(result)
                raise
            result.retry_count = context.retry_counters.get(original_action.id, 0)
            expected = self.verifier.expected(action)
            if result.success and expected is not None and result.verification != "VERIFIED":
                result.success = False
                result.error_code = "VerificationFailed" if result.verification == "FAILED" else "VerificationInconclusive"
                result.error_message = "Expected application state was not observed within the activation window." if action.tool in ("app.open", "app.activate", "app.close") else "The action postcondition was not verified."
            context.record(result)
            tool = self.registry.get(action.tool)
            if tool.risk in ("input", "high") and result.execution_started:
                context.unresolved_inputs += 1
            if result.verification == "VERIFIED":
                context.unresolved_inputs = 0
            if not self.recovery.made_progress(action, result, context):
                raise AgentError("Repeated action without observable progress")
            if result.success:
                if isinstance(result.data, dict) and "task_status" in result.data:
                    status = result.data["task_status"]
                    if status == "fail":
                        raise AgentError("Task explicitly failed")
                    if status == "complete":
                        if not self.verifier.task_verified(context):
                            raise AgentError("Task requested completion without verified outcomes")
                        context.unresolved_inputs = 0
                        context.transition(State.COMPLETED)
                        return
                # Rules may interrupt a pending workflow; only commit its own action.
                if context.workflow.pending and context.workflow.pending.id == original_action.id:
                    context.workflow.commit(result, context)
                    if self.extension and "flutter_ipa" not in context.task.variables:
                        self.extension.checkpoint(context)
                context.transition(State.RUNNING)
                return
            context.transition(State.RECOVERING)
            alternative = self.recovery.next_action(action, result, context)
            if alternative is not None:
                # Re-observe and re-evaluate bounded loop / workflow conditions next cycle;
                # the alternate action is validated through the same executor.
                context.update_observation(self.observer.observe())
                action = alternative
                continue
            if context.workflow.pending and context.workflow.pending.id == original_action.id:
                context.workflow.commit(result, context)
                context.transition(State.RUNNING)
                return
            raise AgentError("No safe recovery is available")

    def _dry_run(self, context):
        # Traverse every branch once. Output-dependent fields get schema-only checks.
        output_variables = set()
        def outputs(steps):
            for step in steps:
                if step.save_as:
                    output_variables.add(step.save_as)
                for children in (step.steps, step.on_true, step.on_false, step.on_error):
                    outputs(children)
        outputs(context.task.steps)
        for steps in context.task.workflows.values():
            outputs(steps)

        def validate_action(action):
            tool = self.registry.get(action.tool)
            refs = set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", str(action.arguments)))
            unresolved = refs - set(context.variables)
            if unresolved - output_variables:
                raise AgentError("Undefined workflow variable")
            if unresolved:
                dynamic_fields = {key for key, value in action.arguments.items()
                    if any("${" + name + "}" in str(value) for name in unresolved)}
                # Validate concrete fields, required fields and unknown keys now.
                placeholders = {**context.variables, **{name: "${" + name + "}" for name in unresolved}}
                arguments = substitute(action.arguments, placeholders)
                try:
                    tool.validate(arguments)
                except ValidationError as error:
                    if any(not item["loc"] or item["loc"][0] not in dynamic_fields or item["type"] == "extra_forbidden" for item in error.errors()):
                        raise
                context.warnings.append("Output-dependent parameters deferred to runtime validation for " + action.tool)
                result = ActionResult(action_id=action.id, tool=action.tool, parameters=sanitize(action.arguments),
                    success=True, dry_run=True)
            else:
                resolved = action.model_copy(update={"arguments": substitute(action.arguments, context.variables)})
                result = self.executor.execute(resolved)
                if not result.success:
                    raise AgentError("Dry-run validation failed")
            context.record(result)

        def visit(steps):
            for step in steps:
                context.guard.check()
                if step.tool:
                    context.step_count += 1
                    validate_action(step.action())
                    if step.alternative:
                        validate_action(step.alternative)
                for children in (step.steps, step.on_true, step.on_false, step.on_error):
                    visit(children)
                if step.call:
                    visit(context.task.workflows[step.call])
        visit(context.task.steps)
