# Flutter Ad Hoc IPA workflow

The workflow is defined in `workflows/flutter/build_ipa_adhoc.yaml` and expands to
ordinary Task/Step models. It uses the existing orchestrator, executor, safety
policy, screen observer, rule engine, verifier and reports. Developer tools are
registered only for a task with `variables.flutter_ipa` and the developer feature
enabled. Existing desktop workflows do not register or execute these tools.

## Start

```bash
.venv/bin/python main.py run flutter_build_ipa_adhoc \
  --var project_path=/absolute/path/to/project \
  --var bundle_display_name='My Application' \
  --var product_bundle_identifier=com.company.application \
  --var provisioning_profile_specifier='MyApp AdHoc Profile' \
  --var allow_developer_network=true
```

Aliases: `"build ipa"`, `"build adhoc ipa"`, `"build flutter ipa"`,
`"build production ipa"`. Use `--interactive` for missing required inputs.
Copy `examples/flutter_ipa.template.yaml` to a private local YAML file, supply
your settings, then use `--config PATH`. Local configuration is ignored by Git.
JSON tasks can supply the same parameter object in `variables.flutter_ipa`, using
the tool steps from the YAML definition, with the developer feature enabled in
configuration. No AI model is involved in routing or execution.

Preview without any terminal commands or writes:

```bash
.venv/bin/python main.py run flutter_build_ipa_adhoc --dry-run
.venv/bin/python main.py run flutter_build_ipa_adhoc --config YOUR_PRIVATE_CONFIG.yaml --dry-run
```

The first prints the template. With real parameters, preview reads the project and
uses local `plutil` to validate its structure, then displays existing/proposed
settings, exact command list, deletion target and output directory. Missing
parameters must be supplied before live execution.

## Prerequisites and authorization

Install VS Code, Git, FVM, the selected local Flutter SDK, CocoaPods and Xcode
manually. The project must already have `.fvm/flutter_sdk/bin/flutter`. Accept
Xcode licenses and install the requested signing identity/provisioning profile
before starting. The agent does not install SDKs or enter credentials.

Grant Accessibility and Screen Recording to the launcher. VS Code must expose its
integrated terminal through Accessibility, use English Command Palette command
names, and offer a **bash** terminal profile. The workflow creates a new VS Code
window and a new terminal with that profile. It refuses to type a shell command
unless a focused terminal Accessibility element can be identified; unsupported
terminal accessibility layouts stop safely rather than using fixed coordinates.

A confirmation covers the workflow's named commands, network use, clean, file edits
and Podfile.lock deletion. Dirty workspaces need an additional confirmation; the
agent never resets, stashes or force-pulls. Project hooks, Flutter tooling and
CocoaPods can execute project-defined code: run only trusted projects. Core HTTP
policy remains offline; explicitly authorized developer processes may use networking.
`offline_pub: true` adds `--offline` only to pub get; it does not make Git or
CocoaPods offline.

## Execution and safety

A fixed command-ID allowlist prevents arbitrary shell-command submission. The
controller arms a command-specific function in the dedicated native Terminal
window, then types the actual CLI line, such as `git fetch`, at its prompt.
The function changes to the authorized root or ios directory, streams output to
a private command-specific file, and writes an exit result. The monitor waits for
a command-specific start signal and requires that exit result before advancing.
The controller clears the setup text from the visible Terminal viewport before
typing each actual CLI command; the private result files remain available.
Native OCR is optional; authentication prompts and focus loss stop dependent steps.

On interruption, cancellation attempts to terminate only a process group whose
leader PID and command marker match this command. It never sends Ctrl+C to an
unrelated focused terminal. If that process cannot be identified, inspect and stop
the dedicated terminal job manually before continuing. Terminal jobs are not
unconditionally assumed terminated when Python exits.

File changes are confined to the project, with symlink escape checks. UTF-8 xcconfig
(with optional BOM) is preserved; unsupported encoding fails before writes.
The display-name key must exist exactly once. The project is parsed through plutil,
and edits are limited to the unique Runner application target's Release
configuration and the two specified conditional signing keys. Edited plist data
must match the original except for those exact keys. Other signing settings are
untouched. Backups are stored in the session directory outside project sources.
The default preserves edited configuration. Optional restoration refuses conflicts.

IPA verification checks freshness, nonzero regular-file size, ZIP integrity, a
single Payload application Info.plist, matching identity/display name and SHA-256.

## Reports and continuation

Normal redacted reports remain under `artifacts/SESSION_ID`. The `flutter/`
subdirectory contains private `build.json`, `build.md`, `terminal.json` and backups.
Terminal JSON contains command-specific output tails and event observations,
potentially including private terminal text. Optional screenshots are sent only
to the configured local Ollama endpoint for event-based vision analysis.

A checkpoint is saved after every successful step, recording Git revision/diff,
relevant file hashes and dependency/workspace presence. To resume:

```bash
.venv/bin/python main.py resume SESSION_ID --config YOUR_CONFIG.yaml
```

Resume rejects changed workspace fingerprints. Restore the original VS Code
window and dedicated terminal before continuing. An unfinished terminal action
that was already dispatched is deliberately blocked from automatic replay: inspect
its output and complete/recover it manually. This release does not attach to an
unknown still-running command. A new live invocation should be used when safe
continuation cannot be established.

## Validation status and limitations

Syntax compilation and CLI dry-run checks were performed. No test cases were read,
created, modified or executed, per the user's instruction. No real Flutter project
was modified, no network development command was executed, and no IPA was built
in this environment. Live VS Code accessibility, signing and build behavior require
validation with an actual configured project.

This implementation requires a recognizable bash terminal Accessibility node;
customized/localized VS Code interfaces can be rejected. Terminal output retention
is bounded OCR sampling, not a complete byte-for-byte terminal transcript. Workspace
locking coordinates sessions using the same artifact directory; other external
build tools do not participate. Do not run another build in the same project.

Terminal placement is explicit: the workflow moves VS Code's panel to the bottom,
focuses its integrated Terminal view, and creates a separate bash session. If VS
Code's default terminal location is the editor area, it moves the new session into
the panel. Existing user terminal sessions are preserved. No external Terminal app
is opened. Panel placement changes the VS Code UI layout; it does not edit files.


### Existing-terminal mode

The workflow now reuses the existing VS Code workspace and focuses its current
integrated Terminal, as requested. It no longer creates a bash session or switches
profiles. Before the first CLI command it requires a stable empty `$` or `%` prompt
from local OCR; it never clears unfinished input or interrupts an existing process.
Unsupported/unreadable prompts stop execution. Keep the terminal visible and idle.
Commands run via quoted `/bin/sh` wrappers in that terminal, with completion markers.
This behavior supersedes the dedicated-session instructions above.


## Failure handling

Flutter IPA builds now start from the initial workflow after any failure or
interruption. Their reports omit the resume command and no continuation checkpoint
is created. The `resume` CLI rejects older Flutter checkpoints as well. Backups
and terminal/build reports remain available for manual review before a new run.

## Native Terminal provider (current)

The Flutter IPA workflow now opens `com.apple.Terminal`, creates a new native
Terminal window with Command+N, and tracks that window's WindowServer ID. The
previous VS Code terminal instructions in this document are superseded for this
workflow. The setup command changes to the selected project and runs `pwd`; local
The setup types `cd -- <project_path>` in the dedicated shell, then runs a
command-specific `pwd` probe that records its output and exit code. The exact
project path must match before Git fetch begins.
Every later command runs in the same tracked window. If another
Terminal window takes focus, input stops. The dedicated window remains open after
completion or failure. VS Code automation elsewhere in the agent is unchanged.

## Adaptive Terminal observation

`execution_timing` in `config.yaml` sets a 1-second local command delay,
2-second network polling, and 5-second build polling. Unchanged network/build
output can increase the interval up to 10 seconds. These intervals only schedule
observation; each command's private exit result and expected postconditions gate
the next command. Command timeouts remain separate.

Optional `vision.provider: ollama` analyzes network completion and ambiguous or
failed states. It does not run for every command or every poll. Configure
`network.mode: local_only`, `network.allow_loopback: true`, and
`local_ai.local_only_attested: true` after securing a local Ollama server and
installing the configured vision model manually. The default provider is `none`.
Vision images are resized before inference, requests do not overlap, and the
Ollama model is released after each analysis.
`examples/flutter_ipa.yaml` enables the installed `qwen3-vl:4b` model for this
workflow. An unchanged network command receives one vision analysis after 15
seconds. Vision cannot establish Git completion without the command's exit
result; an unreachable remote still fails at the existing command timeout.

Native OCR is disabled by default for this IPA workflow. The Terminal controller
waits for a command specific start file, then reads that command's output and
exit result. It captures a screenshot only for configured visual events and
labels each observation and vision result with the subtask and execution IDs.
After a new Terminal window appears, the controller allows the configured local
delay for its shell to start. It holds pasted command text for that delay before
pressing Enter. If no start signal appears, it records a diagnostic observation.
`examples/flutter_ipa.yaml` sets `ocr.enabled: false`, `ocr.required: false`,
and `execution.require_start_confirmation: true`. Other workflows retain their
existing OCR defaults. Optional vision failures do not determine command success.
Stalled-command vision runs in the background while command output, process status,
and the exit file continue to be polled. A short status line is printed every 15
seconds for a command that remains active. Git fetch, Git pull, Flutter clean,
Flutter pub get, CocoaPods install, and the IPA build all use this same monitor.
