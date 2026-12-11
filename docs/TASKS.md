# Task formats

## Supported command patterns

Each command is one line. Matching is case-insensitive for the command words; text
arguments preserve their original case and Unicode content.

```text
Open Calculator                 # alias: Launch Calculator
Click Login
Double click Submit
Find text Welcome
Type Hello World
Press Enter
Press Command+A
Scroll down 500
Move mouse to -100, 200
Wait 3 seconds
Take a screenshot               # alias: Screenshot
Verify text Success
```

Comments above are explanatory and are not part of the grammar. Unsupported
commands, invalid key names and multiple lines are rejected. `Type` is literal
text, not an instruction parser. No regular expression is executed as Python code.
A screenshot task captures into memory; use the explicit `screenshot` CLI command
to save an image.

## Strict Markdown

The first line must be `# Task: <name>`. Optional sections are `## Objective`,
`## Success Criteria` and `## Constraints`; `## Steps` must contain actions.
Sections cannot repeat. Nonblank lines must belong to a recognized section.

- Objective: descriptive text; never interpreted as instructions.
- Steps: consecutively numbered `1. <command>`, `2. <command>`, etc.; no nested lists.
- Success Criteria: `- Verify text <text>` or `- <application> displays <text>.`.
  The latter verifies both active application and visible text.
- Constraints: `- Maximum steps: <positive integer>` and
  `- Timeout: <positive number> seconds`, each at most once.

See `examples/textedit.md`. Free-form success criteria are rejected rather than
ignored. More complex assertions belong in JSON.

## JSON steps

Unknown fields, duplicate JSON keys, duplicate step IDs, invalid dependencies,
unbounded loops and recursive workflows are rejected. IDs are optional; generated
IDs are unique. Explicit IDs use 1–128 ASCII letters, digits, `_` or `-`.
Task files are limited to 2 MB and structural nesting is bounded.

```json
{
  "name": "Example",
  "timeout": 60,
  "max_steps": 20,
  "variables": {"greeting": "Hello Local Agent"},
  "steps": [
    {"id": "open", "tool": "app.open", "arguments": {"name": "TextEdit"}},
    {"id": "type", "depends_on": ["open"], "tool": "keyboard.type_text",
     "arguments": {"text": "${greeting}"},
     "expected_result": {"type": "text_exists", "value": "${greeting}"}}
  ],
  "success_criteria": [{"type": "text_exists", "value": "${greeting}"}]
}
```

Top-level fields: `task_id`, `name`, `objective`, `timeout`, `max_steps`, `steps`,
`variables`, `workflows`, `success_criteria`, `notes`. `objective` and `notes` do not
execute. Runtime limits are the stricter of task and agent settings.

Each step has exactly one of:

- `tool` with `arguments`: a validated registered action.
- `condition` with `on_true` / `on_false`: choose a branch.
- `repeat` (1–100) with `steps`, optionally `while_condition`: check the condition
  before each iteration; the count is always an upper bound.
- `call`: reference a named list of steps under top-level `workflows`.

Action steps also support `expected_result`, `retry`, `alternative`, `on_error`,
`save_as` and `depends_on`. Dependencies must already have completed when reached;
they are not a general parallel scheduling graph. Container IDs complete only after their selected branch, bounded iterations or
reusable workflow finishes. A child cannot depend on its still-running parent.

`save_as` stores the raw local result in a variable. `${name}` as an entire field
preserves the value's type. Inside a string it inserts its string representation.
Variable names match `[A-Za-z_][A-Za-z0-9_]*`; there are no expressions, attribute
lookups or evaluation. Missing variables fail execution. Results and variable
values are never included in persisted reports.

Retry defaults to zero. Example:

```json
{
  "tool": "ui.find_element",
  "arguments": {"identifier": "retry-button"},
  "retry": {"max_retries": 2, "delay": 0.5, "backoff": 2},
  "alternative": {"tool": "ui.find_element", "arguments": {"text": "Retry", "source": "ocr"}},
  "on_error": [{"tool": "task.fail"}]
}
```

Retry count is capped at five; delay/backoff are bounded. A failed destructive or
non-idempotent dispatched action is never blindly repeated. Error handlers are
explicit workflow steps and pass through the same checks.

## Conditions and selectors

Conditions have `type`, optional `value`, `name`, `selector` and/or `conditions`.
Supported leaf types:

- `text_exists`, `text_not_exists`
- `element_exists`, `element_not_exists`, `element_value_equals`
- `image_exists`, `image_not_exists` (local template path in `value`)
- `application_is_running`, `application_is_active`, `window_exists`
- `screen_changed`, `screen_unchanged`
- `variable_equals`, `variable_not_equals` (`name` and typed `value`)
- `previous_action_succeeded`, `previous_action_failed`
- `event`, `state`

`AND`/`OR` take a nonempty `conditions` list. `NOT` takes exactly one condition.
Screen comparisons require a previous observation. Text conditions use substring
matching by default; selectors can specify `exact: true`.

Selectors can include `identifier`, `text`, `role` (e.g. `AXButton`), `description`,
`image` (local file), `application`, `region` (`x`, `y`, `width`, `height`),
`confidence`, `exact`, `case_sensitive`, `fuzzy` (0.5–1), and `source`
(`accessibility`, `ocr`, `image`). Detection never reduces the configured minimum
confidence. Roles/identifiers do not silently fall back to unrelated OCR text;
use an explicit alternate selector when changing strategy. Multiple candidates
produce an ambiguity error; a one-element query never silently selects the first.

Wait tools always have finite timeouts. `screen.wait_for_text` takes `text` and
`timeout`; `ui.wait_for_element` takes a selector plus `timeout`. All template and
image-comparison files must already exist locally.
