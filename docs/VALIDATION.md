# Implementation and validation record

Date: 2026-12-09 (Asia/Ho_Chi_Minh). Environment: macOS 26.5, Apple Silicon,
Python 3.15.0 in the existing project virtual environment. Python 3.11 is the
package minimum; other interpreter/OS versions were not exercised here.

## Incremental checkpoints

The components were introduced in the requested order, with tests executed after
each layer. README progress notes were updated at each checkpoint and consolidated
into the current README and this record.

| Phase | Implemented | Executed checkpoint |
|---|---|---|
| 1 | Controller contracts, native backend, permissions, config, mock, coordinates, initial CLI | 9 tests passed |
| 2 | Typed registry, executor, risk/permission checks and redaction | 14 tests passed |
| 3 | Commands, Markdown/JSON, variables and bounded workflows | 30 tests passed |
| 4 | Observation, OCR adapters, selectors and local CV | 34 tests passed |
| 5 | Safe conditions, priority rules and state machine | 37 tests passed |
| 6 | Orchestration, verification, lifecycle and reports | 42 tests passed |
| 7 | Recovery, cancellation, offline policy and reliability tests | 56 tests passed |
| 8 | Optional loopback-only model client and constrained advice | 67 tests passed |
| Final review | Focus checks, report retention, dependency completion, injection and terminal-state regressions | **74 passed, 3 skipped** |

Final suite command:

```bash
.venv/bin/python -m pytest -q
```

The three skipped tests are explicitly opt-in macOS integration tests. All default
unit tests use mocks or synthetic images and do not interact with the real desktop.
The integration OCR test was additionally executed on its own outside the tool
sandbox and passed; that does not change its default skipped status.

Additional checks performed:

- All six Markdown/JSON example tasks parsed and completed static dry-run checks.
- CLI help, manual tool dry-run arguments and Calculator dry-run were exercised.
- Explicit `--engine local_ai --model ... --dry-run` remained desktop/network free.
- `compileall` completed successfully before the final small regression fix; the
  final pytest run imported and exercised the modified modules.
- Source inspection found only the approved numeric loopback default in network
  configuration; no cloud SDKs, arbitrary shell tool, eval or exec implementation.
- Read-only `doctor` enumerated installed dependencies and registry schemas.

## Offline acceptance evidence

| Requirement | Evidence / limitation |
|---|---|
| Core without Ollama/models | Default import isolation and unavailable/absent optional-module tests; no model needed |
| Rule-based execution without networking | Socket connection and DNS functions patched to reject access during successful mock workflows |
| Markdown without AI | Parsed and executed against mock controller with network calls blocked |
| JSON without AI | Parsed and executed against mock controller with network calls blocked |
| Local screenshot processing | Mock capture, in-memory observations, coordinate and synthetic OpenCV tests passed; native capture remains unverified |
| Offline OCR | Actual Apple Vision recognized a generated image outside the tool sandbox; mock OCR and coordinate tests passed |
| Accessibility find/interact | Mock semantic lookup, ambiguity, identifier/alternate strategy and AX dispatch passed; native interaction remains unverified |
| Reject external HTTP | Endpoint rejection tests passed |
| Reject unapproved loopback | Port and hostname rejection tests passed |
| No cloud fallback | Unavailable/invalid-model fallback tests and fixed-route client checks passed |
| Unavailable Ollama | Mock connection refusal continued the same workflow without duplicate dispatch |
| Unsafe model output | Unknown tools, changed arguments, low confidence, malformed output and injected screen instructions rejected |

This verifies the tested application paths and mocked network boundary. It does
**not** certify OS-wide offline isolation, actual Ollama inference or live desktop
operation. No Internet connectivity was required by the running agent tests.
Dependency installation was separately approved and performed during setup.

## Native OCR result

```bash
LOCAL_AGENT_NATIVE_OCR=1 .venv/bin/python -m pytest -q \
  tests/test_integration_macos.py::test_apple_vision_synthetic_image
```

Inside the restricted execution sandbox, Apple Vision returned failure without an
NSError, including with CPU-only processing. The same generated-image test passed
outside the sandbox: **1 passed**. It generates text on an image in memory; it
neither captures nor changes the user's desktop. This evidence points to a sandbox
restriction, while the exact OS cause was not determined.

## Permission-gated checks still required

The read-only diagnostic inside this execution environment reported Accessibility,
Screen Recording and Input Monitoring as unavailable and could not access an active
display. No permission settings were changed. No actual mouse/keyboard input,
clipboard paste, application opening/closing or screen capture was attempted.

After granting permissions to your terminal, opt in to read-only desktop tests:

```bash
LOCAL_AGENT_DESKTOP_TESTS=1 .venv/bin/python -m pytest -q \
  tests/test_integration_macos.py::test_real_capture_and_accessibility
```

To explicitly open Calculator and deliver input:

```bash
LOCAL_AGENT_INPUT_TESTS=1 .venv/bin/python -m pytest -q \
  tests/test_integration_macos.py::test_calculator_input_and_verification
```

Also verify on your Mac:

- Retina and mixed-DPI displays, including a monitor left/above the primary display.
- Unicode delivery, keyboard layout behavior and clipboard restoration timing.
- Accessibility attributes/actions exposed by the specific target applications.
- TextEdit's startup/document state and Calculator's locale-specific formatting.
- Optional installed local model and separately configured local-only Ollama server.

## Known practical limitations

- AX traversal inspects the frontmost app, with node/depth/time budgets; it does not
  promise exhaustive discovery of virtualized or custom-rendered controls.
- Window observations use visible frontmost-app window information. OCR recognizes
  visible text, not hidden/offscreen controls; uncertain absence fails verification.
- A native OS call may exceed the cooperative deadline until it returns. No unsafe
  worker-thread timeout is used to pretend that a live input operation stopped.
- Semantic sensitive-action classification is heuristic. Arbitrary third-party UI
  consequences cannot be guaranteed safe solely from labels or screenshots.
- Local AI is a constrained advisor, not unrestricted natural-language planning.
- Optional Tesseract and real Ollama inference were not installed/exercised by this
  implementation; their adapters are isolated and covered through mocked boundaries.
