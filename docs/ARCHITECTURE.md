# Architecture and extension points

## Control flow

```text
CLI → TaskParser → TaskManager → AgentOrchestrator
                                 │
              ScreenObserver ← ComputerController (read capabilities)
                     ↓
              ExecutionContext + ConditionEvaluator
                     ↓
              DecisionEngine → structured Decision
                     ↓
              ActionExecutor → ToolRegistry → platform capabilities
                 │       │
          SafetyPolicy   ExecutionGuard
                     ↓
          fresh observation → ActionVerifier
                     ↓
          context/history → recovery or next workflow step
                     ↓
              local Reporter / JSONL / optional SQLite
```

Decision engines do not receive a controller and never invoke OS tools. Observation
is a separate read-only capability. Registered tool handlers are invoked only by
the executor. A detector's `click_element` convenience method also delegates to
the executor. Trusted Python extensions necessarily run in-process; this is not a
sandbox for hostile plugin code.

## Modules

| Module | Responsibility |
|---|---|
| `control.py`, `coordinates.py` | Capability contracts, cooperative guard and coordinate mapping |
| `platforms/macos.py` | Lazy native framework imports and OS adapters |
| `platforms/mock.py` | Deterministic desktop test double |
| `models.py`, `actions.py`, `config.py` | Strict typed data and configuration |
| `registry.py`, `tools.py`, `semantic_tools.py` | Schemas, metadata and built-in handlers |
| `tasks.py`, `workflow.py` | Input grammar, bounded scheduling and substitution |
| `vision.py`, `observation.py`, `detection.py` | Local OCR, CV and semantic observation |
| `conditions.py`, `decision.py`, `state.py` | Safe conditions, rules and validated transitions |
| `executor.py`, `verification.py`, `recovery.py` | Dispatch, independent verification and bounded recovery |
| `orchestrator.py`, `runtime.py` | Lifecycle and dependency wiring |
| `safety.py`, `reporting.py` | Local policy and redacted persistence |
| `optional/` | Optional local inference; never imported in default operation |

## Add a tool

Create a typed handler, register it before `run`, and supply metadata. Decorator
registration generates strict input schemas from annotations (including Annotated
constraints) and an output schema from the return annotation. Explicit Pydantic
input models support keyword-based handlers.

```python
from typing import Annotated
from pydantic import Field

@registry.register(
    name="example.counter",
    description="Return a bounded local counter",
    timeout=1,
    retry_safe=True,
    risk="read",
)
def counter(value: Annotated[int, Field(ge=0, le=10)]) -> dict:
    return {"value": value + 1}
```

Unknown tools and extra parameters fail validation. Names must be unique. Use
`registry.schemas()`, `registry.get(name)` and `registry.unregister(name)` to inspect
or manage registration. Do not mark side-effecting handlers `retry_safe=True` unless
repeating them is safe even after a partially completed invocation. Registering
new tools requires no orchestrator edits.

## Add a rule

Rules are trusted Python configuration, not executable code loaded from task files.
Inject a `RuleBasedDecisionEngine(evaluator, rules)` into the runtime. A `Rule`
contains an ID, description, priority, Condition, Decision, optional next state,
maximum execution count and minimum step interval. Highest-priority matching rules
run first, subject to limits. Workflow execution resumes afterward. Rule actions
use the same registry, policy, verification and limits as ordinary steps.

`MockDecisionEngine` accepts a finite sequence of decisions. Use it with the mock
controller for orchestration tests. Never replace the decision abstraction with a
controller-owning model client.

## State and progress

The state machine validates initialization, running, waiting, input dispatch,
verification, recovery, user assistance and terminal transitions. Application/UI
states are also available to rules. Terminal states cannot be resumed. Context
contains current/previous observations, workflow cursor, current step, bounded
action/verification histories, retry counts, variables, events and cancellation.

A full session holds the executor's reentrant desktop lock, preventing another
in-process session from interleaving while keys are held. This does not coordinate
separate agent processes or prevent the human user from interacting with the Mac.
Run one live agent process at a time.

A configured success condition is evaluated after a fresh observation. Missing or
failed observation capabilities cannot prove a negative condition. Input delivery
alone is INCONCLUSIVE. Explicit postconditions can verify a group of preceding
inputs; choose assertions that actually establish the intended outcome.

## Recovery and deadlines

Permission, policy, validation and cancellation errors are not retried. A
side-effecting action is never replayed after dispatch solely because verification
failed. Pre-dispatch lookup failures may use a configured alternate selector.
Idempotent/read tools may retry with bounded exponential backoff. Each retry
consumes the task step budget. Repeated identical actions with unchanged screen
content are stopped. Loops and workflow expansion have separate finite limits;
recursive reusable workflows are rejected before execution.

Waits, movement and typing check the guard repeatedly. Native API calls, OCR and
local HTTP operations have bounded/cooperative checks where supported. No timeout
leaves an abandoned input thread running. A synchronous native call that blocks
inside macOS cannot safely be forcibly interrupted; its deadline is checked on
return. This is a practical limitation, not a hard real-time timeout guarantee.
