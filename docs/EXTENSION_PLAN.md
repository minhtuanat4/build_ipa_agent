# Additive developer extension integration

Existing extension points: create_runtime builds the shared ToolRegistry and injects
it into ActionExecutor and AgentOrchestrator. TaskParser and WorkflowEngine already
support composed actions. SafetyPolicy currently assumes every mutation targets the
frontmost application, and observation is mandatory on every orchestration cycle.

Integration will retain those defaults and introduce explicit non-desktop tool
metadata before enabling headless developer actions. Commands must be fixed,
operator-registered argument vectors, never shell strings or model-generated
executables. Workspace containment, process-group cancellation, execution locks,
verified backups and rollback conflict checks must precede writable tools.

Sequence: feature configuration; restricted controllers; shared tool registration;
registry/router; checkpoint/artifacts; hybrid execution; optional recorder.
No separate executor or orchestrator will be introduced. Existing task formats and
CLI commands remain unchanged. This document records the strategy before code changes.

## Current implementation status

The configuration schema accepts additive feature flags, preserving legacy defaults.
Flags are configuration groundwork; developer controllers are not yet enabled by
them. WorkflowRegistry implements local validated registration, unique aliases and
lookup. TaskRouter preserves existing command precedence and returns ordinary Task
objects for the existing orchestrator. These APIs are not yet wired into the CLI.

The requested extension is not complete: restricted command/process/file/workspace
controllers, execution locks, headless orchestration integration, checkpoint/backup/
rollback, artifacts, recorder, tool registration and developer/hybrid examples still
need implementation. No developer command execution has been enabled. The latest
regression run passed 77 tests with 3 permission-gated integration tests skipped.
