# Offline Local Computer Agent

Current project version: **1.0.0**. Future updates begin at **2.0.0**; see
[CHANGELOG.md](CHANGELOG.md).

A modular Python 3.11+ computer automation framework for macOS. The default engine
uses deterministic commands, conditions and workflows. It works without Ollama,
models, API keys or an Internet connection. There are no cloud SDKs, telemetry,
runtime installers, model downloads or cloud fallbacks.

## Get started

The existing project virtual environment now has the required packages installed.
From this directory:

```bash
.venv/bin/python main.py doctor
.venv/bin/python main.py list-tools
.venv/bin/python main.py run --task examples/calculator.md --dry-run
.venv/bin/python main.py run "Open Calculator"
```

For a new installation, manually create a virtual environment and install once:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
```

Installation may use the Internet. Normal execution never installs dependencies.
For an air-gapped installation, provision compatible wheels beforehand and use
`pip install --no-index --find-links /path/to/wheels -e '.[test]'` with the build
requirements already installed (or install a previously built project wheel).

Grant **Accessibility** and **Screen Recording** to the terminal/application that
launches Python in **System Settings → Privacy & Security**, then restart it.
The agent checks permissions but never requests or modifies them automatically.
Input Monitoring is reported; the agent does not install a global keyboard hook.
Automation/Apple Events permission is unnecessary for these native APIs.

## Commands

```bash
python main.py run "Open Calculator"
python main.py run --task examples/textedit.md
python main.py run --task examples/conditional_task.json
python main.py run --task examples/calculator.md --dry-run
python main.py run --task examples/calculator.md --config config.yaml
python main.py tool mouse.click --x 100 --y 200
python main.py tool keyboard.hotkey --args '{"keys":["command","a"]}'
python main.py tool screen.displays
python main.py inspect-screen
python main.py screenshot --output artifacts/my-screen.png
python main.py find-text "Login"
python main.py inspect-ui
python main.py list-tools
python main.py doctor
python main.py interactive
```

`python` above means your activated project interpreter. `--config` is explicit;
configuration files are not silently discovered. Dry-run validates every branch,
loop body and alternate action without initializing native frameworks or reading
or changing the desktop. Output-dependent variable values are deferred to runtime
validation and reported. It writes local validation reports, and cannot establish
which branches will run or whether an application operation will succeed.

Manual `tool` commands report delivery and return data locally. For independent
outcome verification, use `run` with an expected result or success criteria. A task
that only clicks or types without a verifiable outcome finishes with
`UNVERIFIED_OUTCOME`, rather than claiming success. Open/activate actions have an
implicit active-application check. Standalone read-only tasks can complete without
a UI change.

## What is implemented

- Platform-neutral controller contracts and a macOS backend: mouse buttons,
  smooth movement, dragging, pixel scrolling, keys and chords, Unicode text,
  clipboard paste with restoration, applications, windows and Accessibility.
- In-memory MSS screenshots, per-display native captures, cropped/resized
  observations and Retina/multiple-monitor coordinate mapping, including negative
  coordinates. Desktop composites use one pixel per logical point; native display
  captures retain their actual bitmap size and must be mapped using that size.
- Local Apple Vision OCR, an optional Tesseract adapter, OpenCV image templates,
  screen comparisons and semantic UI selection. Ambiguous matches fail explicitly.
- A typed registry with schemas, permissions, risk, timeout and retry metadata;
  a serialized executor; cancellation; bounded history; verification and recovery.
- Strict Markdown/JSON tasks, an extensible command grammar, variables, dependencies,
  bounded loops, branches, reusable workflows, waits, error handlers and rules.
- Local redacted JSON/Markdown reports and JSONL logs. Optional SQLite persistence
  is available through `Reporter(sqlite_path=...)`. Screenshots remain in memory
  unless screenshot persistence or the explicit `screenshot` command is requested.
- Optional Ollama advice with loopback allowlisting, strict output validation,
  no proxies or redirects, installed-model checks, and deterministic fallback.

See [architecture](docs/ARCHITECTURE.md), [task grammar](docs/TASKS.md),
[safety and offline policy](docs/SAFETY.md), [optional AI](docs/LOCAL_AI.md),
and [validation record](docs/VALIDATION.md).

## Examples

| File | Behavior |
|---|---|
| `examples/calculator.md` | Compute 125 × 8 and verify 1000 |
| `examples/textedit.md` | Create an unsaved document, enter multilingual text and verify it |
| `examples/screen_text.json` | Capture locally and return text matches into a workflow variable |
| `examples/conditional_task.json` | Click Login when present; otherwise wait |
| `examples/error_recovery.json` | Try Accessibility identifier, then OCR text, with bounded retries |
| `examples/reusable_workflow.json` | Demonstrate dependencies, variables and bounded reusable steps |

Examples involving an existing UI require that UI to be visible. Calculator output
formatting varies by locale; adjust the assertion if your Mac displays `1,000` or
`1.000`. TextEdit may open a file chooser or restore a prior session; dismiss that
or adapt the steps to your setup. Examples are editable workflows, not universal
application-state handlers. `find-text` prints boxes and global logical coordinates;
raw recognized text and variable contents are deliberately excluded from reports.

## Verification and limits

Run the desktop-free suite:

```bash
.venv/bin/python -m pytest -q
```

Actual capture, Accessibility and input tests are separate opt-ins; see
[validation](docs/VALIDATION.md). The current execution process lacks macOS desktop
permissions. Synthetic native OCR has been checked outside the tool sandbox;
actual desktop input, capture and multi-monitor behavior still need validation on
your permission-enabled Mac.

This is deterministic automation with explicit postconditions. It does not claim
unrestricted natural-language understanding, guaranteed understanding of every
button's consequences, preemptible native OS calls, or OS-wide network isolation.
The optional model cannot generate a new unconstrained plan: it can approve the
current workflow action or request one short wait. See the safety documentation
before extending the tool set.

The original `tools/computer.py` and `examples/legacy_demo.py` are preserved for
compatibility. They are legacy code, outside the new policy/executor path; the new
CLI does not import or run them. Importing `main.py` performs no desktop actions.

## Pause and resume a session

Opt in before starting:

```bash
.venv/bin/python main.py run --task examples/calculator.md --resumable
```

Press **Ctrl+C** to pause. Held inputs are released and a private `checkpoint.json`
is saved in the session's artifact directory. Failures also retain the current
workflow position. The JSON report, Markdown report and final JSONL log entry
include a resume command:

```bash
.venv/bin/python main.py resume artifacts/SESSION_ID
```

Resume asks for confirmation and provides five seconds to return focus to the target
application. Completed steps are retained; the unfinished step runs again. If that
step had already begun, review and undo partial effects before approving replay
(e.g. partially typed text). When a previous successful app-open/activate step is
available, resume checks that application before proceeding. It cannot restore
window contents, cursor position or application state automatically.

Each continuation creates a new session/report and consumes the previous checkpoint
so it cannot accidentally be resumed twice. Step/retry counts remain cumulative;
the task time allowance restarts for the continuation. Use the same `--config` on
resume if the original run used custom settings. Resume currently supports the
built-in sequential/conditional workflow engine, not custom stateful decision
plugins. Keep the same project version while continuing a session.

Checkpoints are explicitly opt-in because they contain **unredacted task arguments
and JSON workflow variables**, potentially including private text. They are local
files with mode 0600, separate from redacted reports. Non-JSON variables such as
in-memory images prevent checkpoint creation and produce a warning. No screenshots
are saved by this feature. Old reports created without `--resumable` cannot be
resumed. Force-killing the process does not create a final checkpoint; use Ctrl+C.

## Flutter Ad Hoc IPA builds

The additive VS Code workflow is available as `flutter_build_ipa_adhoc` (also
`"build ipa"`). Start with `python main.py run flutter_build_ipa_adhoc --dry-run`.
See [Flutter setup, commands and limitations](docs/FLUTTER_IPA.md) before live use.
It uses the existing runtime and local OCR, with explicit developer-network
permission and confirmation. No actual IPA build has been verified yet.
# build_ipa_agent
