"""Explicit opt-in local continuation files, separate from redacted reports."""
import json
import os
from collections import deque
from pathlib import Path

from .actions import ActionResult
from .errors import AgentError
from .tasks import Step, Task


def write_private(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix('.tmp')
    fd = os.open(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
    os.replace(temporary, path)


def save(context, directory, status_override=None):
    # Reject non-JSON variables (e.g. screenshots) rather than silently losing them.
    workflow = context.workflow
    nodes = {}
    def collect(steps):
        for step in steps:
            nodes[step.id] = step
            for children in (step.steps, step.on_true, step.on_false, step.on_error):
                collect(children)
    collect(context.task.steps)
    for steps in context.task.workflows.values():
        collect(steps)
    resume_application = None
    from .tasks import substitute
    for result in reversed(context.history):
        if result.success and result.tool in ("app.open", "app.activate") and result.action_id in nodes:
            resume_application = substitute(nodes[result.action_id].arguments.get("name"), context.variables)
            break
    payload = {
        'resume_application': resume_application,
        'version': 1, 'source_session': context.session_id, 'status': status_override or context.state.value,
        'task': context.task.model_dump(mode='json'), 'variables': context.variables,
        'queue': [{'marker': node[1]} if isinstance(node, tuple) else {'step': node.model_dump(mode='json')} for node in workflow.queue],
        'pending': workflow.pending.model_dump(mode='json') if workflow.pending else None,
        'completed': sorted(workflow.completed), 'expansions': workflow.expansions,
        'step_count': context.step_count, 'total_actions': context.total_actions,
        'unresolved_inputs': context.unresolved_inputs,
        'history': [result.model_dump(mode='json') for result in context.history],
        'retry_counters': context.retry_counters,
    }
    json.dumps(payload, allow_nan=False)
    path = Path(directory) / context.session_id / 'checkpoint.json'
    write_private(path, payload)
    return path


def restore(context, payload):
    if payload.get('version') != 1:
        raise AgentError('Unsupported session checkpoint version')
    context.workflow.queue = deque(('complete', node['marker']) if 'marker' in node else Step.model_validate(node['step']) for node in payload['queue'])
    context.workflow.pending = Step.model_validate(payload['pending']) if payload['pending'] else None
    context.workflow.completed = set(payload['completed'])
    context.workflow.expansions = payload['expansions']
    context.variables = payload['variables']
    context.step_count = payload['step_count']
    context.total_actions = payload['total_actions']
    context.unresolved_inputs = payload['unresolved_inputs']
    context.retry_counters = payload['retry_counters']
    context.history.extend(ActionResult.model_validate(item) for item in payload['history'])
    context.verification_history.extend(item.verification for item in context.history)
    context.warnings.append('Continued from session ' + payload['source_session'])
