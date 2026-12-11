"""Versioned local workflow storage and deterministic routing."""
import json
import re
from pathlib import Path

from ..errors import AgentError
from ..tasks import Task, TaskParser


class WorkflowRegistry:
    def __init__(self, directory):
        self.directory = Path(directory)

    def _path(self, workflow_id):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", workflow_id):
            raise AgentError("Invalid workflow identifier")
        return self.directory / (workflow_id + ".json")

    def list(self):
        records = []
        if not self.directory.exists():
            return records
        for path in sorted(self.directory.glob("*.json")):
            if path.is_symlink():
                raise AgentError("Workflow symlinks are not supported")
            record = json.loads(path.read_text())
            Task.model_validate(record["task"])
            records.append(record)
        return records

    def register(self, workflow_id, task: Task, aliases=()):
        path = self._path(workflow_id)
        aliases = list(aliases)
        if any(not isinstance(alias, str) or not alias.strip() for alias in aliases):
            raise AgentError("Aliases must be nonempty strings")
        names = [workflow_id.casefold(), *(alias.casefold() for alias in aliases)]
        if len(set(names)) != len(names):
            raise AgentError("Duplicate workflow alias")
        for record in self.list():
            existing = [record["id"].casefold(), *(alias.casefold() for alias in record["aliases"])]
            if set(names).intersection(existing):
                raise AgentError("Workflow ID or alias is already registered")
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        import os
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as stream:
            json.dump({"version":1, "id":workflow_id, "aliases":aliases,
                       "task":task.model_dump(mode="json")}, stream, indent=2)

    def resolve(self, name, variables=None):
        matches = [record for record in self.list() if name.casefold() in
                   [record["id"].casefold(), *(alias.casefold() for alias in record["aliases"])]]
        if not matches:
            from .flutter import ALIASES, FlutterParameters, definition
            if name.casefold() in ALIASES:
                return definition(FlutterParameters.model_validate(variables or {}))
        if len(matches) != 1:
            raise AgentError("Unknown or ambiguous registered workflow")
        return Task.model_validate(matches[0]["task"])


class TaskRouter:
    def __init__(self, registry=None, parser=None):
        self.registry = registry
        self.parser = parser or TaskParser()

    def route(self, instruction=None, *, path=None):
        if (instruction is None) == (path is None):
            raise AgentError("Provide one instruction or task file")
        if path is not None:
            return self.parser.load(Path(path))
        if instruction.casefold().startswith("run workflow "):
            if self.registry is None:
                raise AgentError("No workflow registry configured")
            return self.registry.resolve(instruction[13:].strip())
        # Existing grammar takes precedence over aliases to preserve compatibility.
        try:
            return self.parser.command(instruction)
        except AgentError:
            if self.registry is None:
                raise
            return self.registry.resolve(instruction)
