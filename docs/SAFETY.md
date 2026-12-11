# Safety, privacy and network restrictions

## Execution controls

- Ctrl+C cancels a task. Move the pointer to the top-left corner of any display
  for the native mouse fail-safe (checked before input operations).
- Key/button cleanup runs on completion, failure and cancellation; cleanup does
  not depend on another fail-safe check. Clipboard paste restores all readable
  pasteboard item types where possible and never overwrites a newer clipboard
  change made by another app. A process kill cannot run cleanup.
- Coordinates must lie on an actual display, not just inside the virtual desktop's
  bounding rectangle. Motion, text, waits, retries, workflow expansion and task
  duration are bounded.
- Input is serialized within one process. Keep one live agent process active.
- The default application blocklist includes Terminal, iTerm2 and Script Editor.
  Configure `automation.application_allowlist` and `application_blocklist` using
  exact display names. The active app is checked again after confirmation.
- Coordinate clicks/drags, application closing, sensitive semantic labels and
  potentially destructive key chords require a human confirmation. Noninteractive
  stdin denies confirmation; there is no global `--yes` bypass. Prompts time out
  after 30 seconds. Read the actual UI before approving.
- There are no arbitrary shell, file-delete, payment, mail-send, installer or
  system-security tools. Adding such tools requires trusted registration with
  `risk="high"`; high risk cannot be lowered by task or model output.

Semantic risk classification is conservative but heuristic. It cannot infer every
consequence of arbitrary labels, languages, custom widgets or keyboard focus.
A button labeled innocuously can still perform an irreversible action. Use a narrow
application allowlist and explicit assertions, supervise new workflows, and do not
use this as an unattended transaction or security administration system. The user
and applications can change focus between any two events; checks reduce this risk
but cannot make desktop interaction atomic.

## Local data

Screenshots stay in memory by default. `execution.save_screenshots: true` persists
only the final observation under the session directory. The explicit `screenshot`
command also saves locally and refuses to overwrite an existing file.

`artifacts/<session-id>/execution.json` and `report.md` contain status, sanitized
arguments, duration, verification and retries. `logs/<session-id>.jsonl` stores
structured local events. Histories are bounded and truncation is recorded. Optional
SQLite uses parameterized writes and stores only the sanitized report.

Text, labels, paths, key sequences, tool result contents, task objectives, variables
and raw exception messages are excluded/redacted. Coordinates and timing are
retained. Files are created with mode 0600 and session directories with mode 0700.
Choose non-sensitive task IDs. Explicit inspection commands display requested data
in the local terminal, which your terminal may retain in scrollback.

## Offline enforcement

The default core has no HTTP client and does not import optional inference code.
`OfflinePolicy` rejects external endpoints, hostnames, user-info URLs, unexpected
ports/paths and unapproved loopback endpoints. The optional client is the sole
outbound request layer. It accepts numeric loopback IPs, ignores proxy environment
variables, refuses every HTTP redirect and uses fixed API routes. No install,
telemetry, model-pull, cloud-fallback or authentication route exists.

Screens, documents, web pages and app text are untrusted evidence. They cannot
register tools, alter policies, authorize confirmations or rewrite the workflow.
Local model advice is schema-validated and constrained to the original current
action; the original action is what executes.

These are application-level restrictions, not a guarantee that every native
framework, separately managed application, dependency or Ollama server is isolated
by the OS. Tests block Python socket connections and DNS for offline core runs;
they do not prove OS-wide absence of traffic.

For stronger isolation, run in a dedicated macOS account or disposable Mac VM,
disconnect Wi-Fi **and** Ethernet/VPN/network-sharing paths, and enforce outbound
blocking for Python and Ollama using your organization's approved network controls.
macOS's standard application firewall primarily controls incoming connections;
it is not a blanket outbound isolation mechanism. Preserve existing security
settings and let the administrator configure any host/network policy. This project
never changes firewalls, TCC, SIP or other OS protections.
