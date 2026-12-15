"""Strict task grammar and safe interpolation. No executable expressions."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pydantic import Field, model_validator

from .actions import Action, Condition, RetryPolicy
from .errors import AgentError
from .models import Model, uid


class Step(Model):
    id: str = Field(default_factory=uid, pattern=r"^[A-Za-z0-9_-]{1,128}$")
    tool: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    expected_result: Condition | None = None
    retry: RetryPolicy = Field(default_factory=RetryPolicy)
    condition: Condition | None = None
    on_true: list["Step"] = Field(default_factory=list)
    on_false: list["Step"] = Field(default_factory=list)
    repeat: int | None = Field(default=None, ge=1, le=100)
    while_condition: Condition | None = None
    steps: list["Step"] = Field(default_factory=list)
    call: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    on_error: list["Step"] = Field(default_factory=list)
    alternative: Action | None = None
    save_as: str | None = None

    @model_validator(mode="after")
    def shape(self):
        if sum(v is not None for v in (self.tool, self.condition, self.repeat, self.call)) != 1:
            raise ValueError("Step needs exactly one of tool, condition, repeat or call")
        if self.repeat is not None and not self.steps:
            raise ValueError("Bounded loops need steps")
        if self.repeat is None and (self.steps or self.while_condition):
            raise ValueError("steps/while_condition require repeat")
        if self.condition is None and (self.on_true or self.on_false):
            raise ValueError("Branches require condition")
        if not self.tool and (self.arguments or self.expected_result or self.alternative or self.save_as or self.on_error or self.retry.max_retries):
            raise ValueError("Action fields require tool")
        return self

    def action(self):
        return Action(id=self.id, tool=self.tool, arguments=self.arguments,
                      expected_result=self.expected_result, retry=self.retry)


class Task(Model):
    task_id: str = Field(default_factory=uid, pattern=r"^[A-Za-z0-9_-]{1,128}$")
    name: str = "Local task"
    objective: str = ""
    timeout: float = Field(default=120, gt=0, le=86400)
    max_steps: int = Field(default=100, ge=1, le=10000)
    steps: list[Step] = Field(max_length=1000)
    variables: dict[str, Any] = Field(default_factory=dict)
    workflows: dict[str, list[Step]] = Field(default_factory=dict)
    success_criteria: list[Condition] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def references(self):
        if not self.steps:
            flutter = self.variables.get('flutter_ipa')
            if not isinstance(flutter, dict) or not all(
                isinstance(flutter.get(section), dict) and flutter[section].get('status') is False
                for section in ('build_ipa', 'xcode_distribution', 'upload_ipa')
            ):
                raise ValueError('Task requires at least one step')
        seen = set()
        def visit(nodes, depth=0):
            if depth > 30:
                raise ValueError("Task nesting exceeds 30")
            for step in nodes:
                if step.id in seen:
                    raise ValueError("Step IDs must be globally unique")
                seen.add(step.id)
                if step.call and step.call not in self.workflows:
                    raise ValueError("Unknown reusable workflow")
                for children in (step.steps, step.on_true, step.on_false, step.on_error):
                    visit(children, depth + 1)
        visit(self.steps)
        for steps in self.workflows.values():
            visit(steps)
        def dependencies(nodes):
            for step in nodes:
                if any(dep not in seen or dep == step.id for dep in step.depends_on):
                    raise ValueError("Invalid step dependency")
                for children in (step.steps, step.on_true, step.on_false, step.on_error):
                    dependencies(children)
        dependencies(self.steps)
        for steps in self.workflows.values():
            dependencies(steps)
        # Reject direct and indirect recursion, including calls hidden in branches.
        def calls(nodes):
            found = set()
            for step in nodes:
                if step.call:
                    found.add(step.call)
                for children in (step.steps, step.on_true, step.on_false, step.on_error):
                    found |= calls(children)
            return found
        def walk(name, stack):
            if name in stack:
                raise ValueError("Recursive workflows are forbidden")
            for child in calls(self.workflows[name]):
                walk(child, stack | {name})
        for name in self.workflows:
            walk(name, set())
        return self


def substitute(value, variables):
    if isinstance(value, str):
        exact = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", value)
        def lookup(name):
            if name not in variables:
                raise AgentError("Undefined workflow variable")
            return variables[name]
        if exact:
            return lookup(exact[1])
        return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", lambda match: str(lookup(match[1])), value)
    if isinstance(value, list):
        return [substitute(item, variables) for item in value]
    if isinstance(value, dict):
        return {key: substitute(item, variables) for key, item in value.items()}
    return value


class CommandParser:
    formats = ["Open <application>", "Click <text>", "Double click <text>", "Find text <text>",
               "Type <text>", "Press <key or Command+A>", "Scroll <direction> <pixels>",
               "Move mouse to <x>, <y>", "Wait <seconds> seconds", "Take a screenshot", "Verify text <text>"]

    def __init__(self):
        self.grammar = []
        self.register(r"(?:open|launch) (.+)", lambda m: Action(tool="app.open", arguments={"name": m[1]}))
        self.register(r"double click (.+)", lambda m: Action(tool="ui.click_element", arguments={"text": m[1], "double": True}))
        self.register(r"click (.+)", lambda m: Action(tool="ui.click_element", arguments={"text": m[1]}))
        self.register(r"find text (.+)", lambda m: Action(tool="screen.find_text", arguments={"text": m[1]}))
        self.register(r"type (.+)", lambda m: Action(tool="keyboard.type_text", arguments={"text": m[1]}))
        self.register(r"press ([\w+ -]+)", self._press)
        self.register(r"scroll (up|down|left|right) (\d+)", lambda m: Action(tool="mouse.scroll", arguments={"direction": m[1].lower(), "amount": int(m[2])}))
        self.register(r"move mouse to (-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)", lambda m: Action(tool="mouse.move", arguments={"x": float(m[1]), "y": float(m[2])}))
        self.register(r"wait (\d+(?:\.\d+)?) seconds?", lambda m: Action(tool="system.wait", arguments={"seconds": float(m[1])}))
        self.register(r"(?:take a screenshot|screenshot)", lambda m: Action(tool="screen.capture"))
        self.register(r"verify text (.+)", lambda m: Action(tool="screen.verify_text", arguments={"text": m[1]}, expected_result=Condition(type="text_exists", value=m[1])))

    def register(self, pattern, builder):
        self.grammar.append((re.compile(pattern, re.I), builder))

    @staticmethod
    def _press(match):
        aliases = {"cmd": "command", "option": "alt", "control": "ctrl", "return": "enter", "escape": "esc"}
        keys = [aliases.get(key.strip().lower(), key.strip().lower()) for key in match[1].split("+")]
        valid = {"command", "alt", "ctrl", "shift", "enter", "esc", "tab", "space", "backspace", "delete", "up", "down", "left", "right", "home", "end", "pageup", "pagedown"}
        if any(not (key in valid or re.fullmatch(r"[a-z0-9]|f(?:[1-9]|1[0-9]|20)", key)) for key in keys):
            raise AgentError("Unsupported key; use Enter, Esc, letters, arrows or modifier chords")
        return Action(tool="keyboard.hotkey" if len(keys) > 1 else "keyboard.press", arguments={"keys": keys} if len(keys) > 1 else {"key": keys[0]})

    def parse(self, instruction):
        if "\n" in instruction or "\r" in instruction:
            raise AgentError("A command must be one line; use a task file for multiple steps")
        matches = [(pattern.fullmatch(instruction.strip()), builder) for pattern, builder in self.grammar]
        matches = [(match, builder) for match, builder in matches if match]
        if len(matches) != 1:
            raise AgentError("Unsupported or ambiguous command. Supported formats: " + "; ".join(self.formats))
        return matches[0][1](matches[0][0])


class TaskParser:
    def __init__(self):
        self.commands = CommandParser()

    def command(self, text):
        action = self.commands.parse(text)
        return Task(steps=[Step.model_validate(action.model_dump())])

    def load(self, path: Path):
        if path.stat().st_size > 2_000_000:
            raise AgentError("Task file exceeds 2 MB")
        text = path.read_text(encoding="utf-8")
        if path.suffix.lower() == ".json":
            def unique(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise AgentError("Duplicate JSON key")
                    result[key] = value
                return result
            return Task.model_validate(json.loads(text, object_pairs_hook=unique))
        if path.suffix.lower() == ".md":
            return self.markdown(text)
        raise AgentError("Task files must be .md or .json")

    def markdown(self, text):
        lines = text.strip().splitlines()
        if not lines or not re.fullmatch(r"# Task: .+", lines[0]):
            raise AgentError("Markdown must start with '# Task: <name>'")
        sections, current = {}, None
        for line in lines[1:]:
            if line.startswith("## "):
                current = line[3:]
                if current not in {"Objective", "Steps", "Success Criteria", "Constraints"} or current in sections:
                    raise AgentError("Unknown or duplicate Markdown section")
                sections[current] = []
            elif line.strip():
                if current is None:
                    raise AgentError("Content must belong to a Markdown section")
                sections[current].append(line)
        steps = []
        for index, line in enumerate(sections.get("Steps", []), 1):
            match = re.fullmatch(r"(\d+)\. (.+)", line)
            if not match or int(match[1]) != index:
                raise AgentError("Steps must be consecutively numbered command lines")
            action = self.commands.parse(match[2])
            steps.append(Step.model_validate(action.model_dump()))
        criteria = []
        for line in sections.get("Success Criteria", []):
            if not line.startswith("- "):
                raise AgentError("Success Criteria must be bullet lines")
            content = line[2:]
            if content.lower().startswith("verify text "):
                criteria.append(Condition(type="text_exists", value=content[12:]))
            else:
                match = re.fullmatch(r"(.+?) displays (.+)\.", content)
                if not match:
                    raise AgentError("Use '- Verify text <text>' or '- <app> displays <text>.'")
                criteria += [Condition(type="application_is_active", value=match[1]), Condition(type="text_exists", value=match[2])]
        options = {}
        for line in sections.get("Constraints", []):
            if match := re.fullmatch(r"- Maximum steps: (\d+)", line):
                key, value = "max_steps", int(match[1])
            elif match := re.fullmatch(r"- Timeout: (\d+(?:\.\d+)?) seconds", line):
                key, value = "timeout", float(match[1])
            else:
                raise AgentError("Unsupported Markdown constraint")
            if key in options:
                raise AgentError("Duplicate Markdown constraint")
            options[key] = value
        return Task(name=lines[0][8:], objective="\n".join(sections.get("Objective", [])), steps=steps,
                    success_criteria=criteria, **options)


class TaskManager:
    def __init__(self, parser=None):
        self.parser = parser or TaskParser()
        self.contexts = {}

    def load(self, path):
        return self.parser.load(Path(path))

    def track(self, context):
        self.contexts[context.task.task_id] = context
        if len(self.contexts) > 100:
            self.contexts.pop(next(iter(self.contexts)))

    def cancel(self, task_id):
        self.contexts[task_id].guard.cancelled.set()

    def status(self, task_id):
        context = self.contexts[task_id]
        return {"state": context.state.value, "steps": context.step_count}
