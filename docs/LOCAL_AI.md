# Optional local AI

The deterministic engine is sufficient for every shipped example. The optional
module uses only Python's standard library and can be removed without breaking
rule-based operation. No cloud engine or SDK is installed.

## Manual setup

Install Ollama and a local model yourself before agent execution. The agent never
runs an installer or downloads/pulls models. Configure the separately managed
Ollama server to bind to `127.0.0.1:11434`, disable cloud integration (for Ollama
versions that support it, set `OLLAMA_NO_CLOUD=1` in the **server's** environment),
and enforce outbound network restrictions if required. A flag in this Python
process does not reconfigure an already-running Ollama server.

Copy `examples/local_ai.template.yaml` to a private local YAML file, set `model` to an installed local model and set
`local_only_attested: true` only after configuring the server. Then:

```bash
python main.py run --task examples/calculator.md \
  --config YOUR_PRIVATE_CONFIG.yaml --engine local_ai --model YOUR_LOCAL_MODEL
```

`--engine local_ai` explicitly enables loopback mode for the default endpoint, but
it does not attest that your separate server is local-only. Without the attestation,
missing model or available service, the engine reports a warning and continues the
same deterministic workflow. No completed action is restarted.

## Trust boundary

The client checks `/api/tags` for installed model metadata and `/api/show` for
local model information. Cloud names and remote metadata are rejected. Requests
are restricted to `/api/tags`, `/api/show`, `/api/chat`; model pulling is impossible
through this client. Proxy variables and HTTP redirects cannot change the host.

The advisor receives only the approved current action and a bounded selection of
local OCR/Accessibility evidence. Screenshots are not sent. Model output must
match a strict response schema and a known tool/input schema. It can approve the
exact current action or request one wait of at most two seconds per action.
It cannot add actions, change arguments, lower risk, modify verification or request
privileges. After one service/validation failure the advisor is disabled for that
session and deterministic execution continues at the same workflow position.

This deliberately constrained integration is not an open-ended goal planner or a
vision-language screenshot interpreter. Unsupported natural-language goals are
still rejected. A trusted future planner should produce a reviewable validated
task before execution, and must retain all of the same policy boundaries.

The Python client cannot independently prove how an arbitrary local server performs
inference. Installed-model metadata, cloud-model rejection and manual server
configuration are complementary checks; OS/network isolation is the stronger
boundary when required.
