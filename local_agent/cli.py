"""Explicit local CLI; importing the module has no desktop side effects."""
import importlib.metadata
import json
import os
import platform
import select
import shutil
import sys
from pathlib import Path
from time import monotonic
from typing import Optional

import typer
from rich.console import Console

from .actions import Action
from .config import Config, NetworkConfig
from .errors import AgentError
from .runtime import create_runtime
from .tasks import TaskParser

app = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False,
                  help="Offline-first macOS automation. Rule-based by default; no cloud services.")
console = Console()


def config_from(path, dry_run=False):
    config = Config.load(path)
    if dry_run:
        config.execution.dry_run = True
    return config


def confirmation(message):
    """Human input is bounded and is never assumed from elapsed time or noninteractive stdin."""
    if not sys.stdin.isatty():
        return False
    console.print(message + " Type yes within 30 seconds:", markup=False)
    ready, _, _ = select.select([sys.stdin], [], [], 30)
    return bool(ready) and sys.stdin.readline().strip().casefold() == "yes"


def run_task(task, config, resumable=False, resume_payload=None):
    task.max_steps = min(task.max_steps, config.agent.max_steps)
    task.timeout = min(task.timeout, config.agent.timeout)
    agent = create_runtime(config, confirm=confirmation, task=task)
    agent.resumable = resumable
    agent.resume_payload = resume_payload
    if resumable:
        console.print("Resumable session: Ctrl+C pauses and saves progress. Checkpoints include task text and JSON variables; keep them private.")
    context = agent.run(task)
    console.print(f"Status: {'DRY_RUN' if config.execution.dry_run and context.state.value == 'COMPLETED' else context.state.value}", markup=False)
    if context.failure:
        console.print(f"Failure: {context.failure}", markup=False)
        if context.failure_detail:
            console.print(context.failure_detail, markup=False)
    for warning in context.warnings:
        console.print(f"Warning: {warning}", markup=False)
    console.print(f"Report: {agent.report_path / 'report.md'}", markup=False)
    if context.state.value != "COMPLETED":
        raise typer.Exit(130 if context.state.value == "CANCELLED" else 1)
    return context


def error_exit(error):
    # Pydantic validation messages include input_value; do not echo raw task values.
    from pydantic import ValidationError
    if isinstance(error, ValidationError):
        summary = "; ".join(".".join(map(str, item["loc"])) + ": " + item["type"] for item in error.errors(include_input=False))
        console.print("Invalid input: " + summary, markup=False)
    elif isinstance(error, AgentError):
        console.print(str(error), markup=False)
    else:
        console.print(f"{type(error).__name__}: operation failed. Check dependencies, permissions and input format.", markup=False)
    raise typer.Exit(2)


@app.command()
def run(instruction: Optional[str] = typer.Argument(None), task: Optional[Path] = typer.Option(None, "--task"),
        dry_run: bool = typer.Option(False, "--dry-run"), config: Optional[Path] = typer.Option(None, "--config"),
        resumable: bool = typer.Option(False, "--resumable"),
        variables: list[str] = typer.Option([], "--var"),
        interactive_inputs: bool = typer.Option(False, "--interactive"),
        engine: Optional[str] = typer.Option(None, "--engine"), model: Optional[str] = typer.Option(None, "--model")):
    """Run a supported one-line command or strict Markdown/JSON task."""
    try:
        if (instruction is None) == (task is None):
            raise AgentError("Provide exactly one command or --task file")
        settings = config_from(config, dry_run)
        if engine is not None:
            if engine not in ("rule_based", "local_ai"):
                raise AgentError("Engine must be rule_based or local_ai")
            if engine == "local_ai":
                settings.network = NetworkConfig(mode="local_only", allow_loopback=True)
                settings.local_ai.enabled = True
                settings.agent.default_engine = "local_ai"
            else:
                settings.agent.default_engine = "rule_based"
        if model:
            settings.local_ai.model = model
        parser = TaskParser()
        from .developer.flutter import ALIASES, definition as flutter_definition, FlutterParameters
        requested = instruction.casefold().removeprefix("run workflow ") if instruction else ""
        if requested in ALIASES:
            values = dict(settings.flutter_ipa)
            for assignment in variables:
                key, separator, value = assignment.partition("=")
                if not separator:
                    raise AgentError("Use --var name=value")
                try:
                    values[key] = json.loads(value)
                except json.JSONDecodeError:
                    values[key] = value
            from .developer.flutter_files import BuildSettings, DistributionSettings, UploadSettings
            build = BuildSettings.model_validate(values.get('build_ipa', {}))
            distribution = DistributionSettings.model_validate(values.get('xcode_distribution', {}))
            upload = UploadSettings.model_validate(values.get('upload_ipa', {'status': False}))
            if not build.status and not distribution.status and not (upload.status and (upload.saved_ipa or upload.upload_web_v2)):
                from .sessions import write_private
                from .models import uid
                summary = {'status': 'COMPLETED', 'sections': {'build_ipa': 'SKIPPED', 'xcode_distribution': 'SKIPPED', 'saved_ipa': 'SKIPPED', 'upload_web_v2': 'SKIPPED'}, 'actions': []}
                write_private(Path(settings.reporting.output_directory)/uid()/'flutter'/'build.json', summary)
                console.print_json(json.dumps(summary))
                return
            required = ("project_path", "bundle_display_name", "product_bundle_identifier", "provisioning_profile_specifier")
            if not build.status and distribution.status:
                required = ('project_path', 'product_bundle_identifier')
            elif not build.status:
                required = ('project_path', 'product_bundle_identifier')
            if not build.status and upload.status and (upload.saved_ipa or upload.upload_web_v2):
                required += ('bundle_display_name',)
            for key in required:
                if not values.get(key):
                    if dry_run and not interactive_inputs:
                        continue
                    if not sys.stdin.isatty():
                        raise AgentError("Missing workflow parameter: " + key)
                    values[key] = typer.prompt(key)
            if any(not values.get(key) for key in required):
                console.print("Dry-run template: supply project_path, bundle_display_name, product_bundle_identifier and provisioning_profile_specifier to inspect existing files.")
                console.print("Plan: open native macOS Terminal; create a dedicated window; cd to project and verify pwd; git fetch; git pull --ff-only; edit Release.xcconfig and Runner Release signing; fvm flutter clean; fvm flutter pub get; delete ios/Podfile.lock; wait 1.5s; pod install; fvm flutter build ipa --export-method ad-hoc; verify build/ios/ipa.")
                return
            parameters = FlutterParameters.model_validate(values)
            if dry_run and not build.status:
                console.print_json(json.dumps({'build_ipa': 'SKIPPED', 'steps': [s.id for s in flutter_definition(parameters).steps]}))
                return
            if dry_run:
                from .developer.flutter_files import FileController
                console.print_json(json.dumps(FileController(parameters, Path("artifacts/preview")).validate(), ensure_ascii=False))
                console.print("Commands: git fetch; git pull --ff-only; fvm flutter clean; fvm flutter pub get" + (" --offline" if parameters.offline_pub else "") + "; pod install; fvm flutter build ipa --export-method ad-hoc")
                return
            from .developer.workflows import WorkflowRegistry
            definition = WorkflowRegistry(Path("workflows/registered")).resolve(requested, parameters.model_dump())
            settings.features.developer_automation.enabled = True
            settings.agent.timeout = 7200 if parameters.upload_ipa.status else 5400
            resumable = False
        else:
            if variables or interactive_inputs:
                raise AgentError("--var and --interactive currently apply to the Flutter workflow")
            definition = parser.load(task) if task else parser.command(instruction)
        run_task(definition, settings, resumable=resumable)
    except typer.Exit:
        raise
    except Exception as error:
        error_exit(error)


def execute_manual(name, arguments, config=None):
    settings = config or Config()
    agent = create_runtime(settings, confirm=confirmation)
    try:
        result = agent.executor.execute(Action(tool=name, arguments=arguments))
        if not result.success:
            raise AgentError(f"Tool failed: {result.error_code}")
        return result.data
    finally:
        if not settings.execution.dry_run:
            agent.executor.computer.release_inputs()


@app.command(context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def tool(ctx: typer.Context, name: str, args: Optional[str] = typer.Option(None, "--args"),
         dry_run: bool = typer.Option(False, "--dry-run"), config: Optional[Path] = typer.Option(None, "--config")):
    """Invoke a validated tool. Use --args JSON or --x 100 --y 200 style fields."""
    try:
        parameters = json.loads(args) if args else {}
        tokens = iter(ctx.args)
        for token in tokens:
            if not token.startswith("--"):
                raise AgentError("Tool arguments use --name value")
            key = token[2:].replace("-", "_")
            value = next(tokens, None)
            if value is None or key in parameters:
                raise AgentError("Missing or duplicate tool argument")
            try:
                parameters[key] = json.loads(value)
            except json.JSONDecodeError:
                parameters[key] = value
        data = execute_manual(name, parameters, config_from(config, dry_run))
        if isinstance(data, dict) and "image" in data:
            data = {"bounds": data["bounds"], "dimensions": data["image"].size, "saved": False}
        console.print_json(json.dumps(data, default=str))
        if not dry_run:
            console.print("Tool invocation delivered; workflow outcome verification requires run with success criteria.")
    except Exception as error:
        error_exit(error)


@app.command("list-tools")
def list_tools():
    """Export tool schemas without initializing macOS or opening a network connection."""
    settings = Config()
    settings.execution.dry_run = True
    console.print_json(json.dumps(create_runtime(settings).registry.schemas()))


@app.command("inspect-screen")
def inspect_screen():
    """Inspect current application, window, OCR and accessibility locally."""
    try:
        agent = create_runtime(Config())
        observation = agent.observer.observe()
        console.print_json(observation.model_dump_json())
    except Exception as error:
        error_exit(error)


@app.command()
def screenshot(output: Path = typer.Option(Path("artifacts/screenshot.png"), "--output")):
    """Explicitly persist a screenshot (refuses to overwrite an existing file)."""
    try:
        data = execute_manual("screen.capture", {})
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("xb") as stream:
            data["image"].save(stream, format="PNG")
        os.chmod(output, 0o600)
        console.print(f"Saved locally: {output}", markup=False)
    except Exception as error:
        error_exit(error)


@app.command("find-text")
def find_text(text: str):
    """Return matching text boxes and logical desktop coordinates."""
    try:
        console.print_json(json.dumps(execute_manual("screen.find_text", {"text": text})))
    except Exception as error:
        error_exit(error)


@app.command("inspect-ui")
def inspect_ui():
    """Read the frontmost application's Accessibility tree."""
    try:
        console.print_json(json.dumps(execute_manual("ui.get_elements", {})))
    except Exception as error:
        error_exit(error)


@app.command()
def doctor():
    """Read-only requirements check; no captures, input events or network probes."""
    dependencies = {}
    for package in ("pydantic", "typer", "rich", "PyYAML", "Pillow", "mss", "numpy", "opencv-python-headless", "PyAutoGUI", "pyobjc-framework-Vision", "pyobjc-framework-Quartz", "pyobjc-framework-ApplicationServices"):
        try:
            dependencies[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            dependencies[package] = "missing"
    settings = Config()
    settings.execution.dry_run = True
    report = {"python": sys.version.split()[0], "python_supported": sys.version_info >= (3, 11),
        "os": platform.platform(), "architecture": platform.machine(), "dependencies": dependencies,
        "tools": len(create_runtime(settings).registry.list()), "offline_policy": "offline; no network calls permitted",
        "ocr": "Apple Vision installed" if dependencies["pyobjc-framework-Vision"] != "missing" else "Apple Vision missing",
        "ollama": "optional executable present; service not probed" if shutil.which("ollama") else "optional; not installed"}
    if platform.system() == "Darwin":
        try:
            from .platforms.macos import MacOSComputerController
            computer = MacOSComputerController()
            report["permissions"] = computer.permissions()
            report["displays"] = [d.model_dump() for d in computer.get_displays()]
        except Exception as error:
            report["displays"] = []
            report["native_diagnostics"] = str(error) if isinstance(error, AgentError) else type(error).__name__
    else:
        report["native_diagnostics"] = "Real desktop actions require macOS; mock/dry-run available"
    console.print_json(json.dumps(report))
    permissions = report.get("permissions", {})
    required = {"accessibility": "Accessibility", "screen_recording": "Screen Recording"}
    missing = [label for key, label in required.items() if permissions.get(key) is False]
    if missing:
        console.print("This process reports missing access: " + ", ".join(missing) + ".", markup=False)
        console.print("If already granted, fully quit and reopen the terminal or app launching Python, then run doctor from that same app. Check its entries in System Settings → Privacy & Security. No settings are changed by doctor.")
    elif all(permissions.get(key) is True for key in required):
        console.print("Accessibility and Screen Recording access are available to this process.")
    elif platform.system() == "Darwin":
        console.print("Permission status could not be determined for this process.")
    console.print("Dry-run does not require desktop permissions or perform desktop actions.")


@app.command()
def interactive(config: Optional[Path] = typer.Option(None, "--config")):
    """Run supported commands one at a time; type quit to exit."""
    settings = config_from(config)
    console.print("Supported command grammar only. Type help or quit. Ctrl+C cancels a task.")
    parser = TaskParser()
    while True:
        try:
            instruction = typer.prompt("local-agent")
            if instruction.casefold() in ("quit", "exit"):
                return
            if instruction.casefold() == "help":
                console.print("\n".join(parser.commands.formats))
                continue
            run_task(parser.command(instruction), settings)
        except (KeyboardInterrupt, EOFError, typer.Abort):
            return
        except typer.Exit:
            continue
        except Exception as error:
            console.print(f"Command rejected: {type(error).__name__}")


@app.command()
def resume(session: Path, config: Optional[Path] = typer.Option(None, "--config")):
    """Continue a paused/failed resumable session from its checkpoint directory."""
    import fcntl
    from .sessions import write_private
    from .tasks import Task
    if not session.exists() and (Path("artifacts") / session).is_dir():
        session = Path("artifacts") / session
    path = session / "checkpoint.json" if session.is_dir() else session
    try:
        # A stable sidecar lock prevents concurrent continuation of this checkpoint.
        with path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            payload = json.loads(path.read_text())
            if payload.get("version") != 1 or payload.get("consumed") or payload.get("status") not in ("PAUSED", "FAILED", "CANCELLED"):
                raise AgentError("Checkpoint is not resumable or has already been continued")
            task = Task.model_validate(payload["task"])
            if "flutter_ipa" in task.variables:
                raise AgentError("Flutter IPA builds restart from the initial workflow; run flutter_build_ipa_adhoc again")
            pending = payload.get("pending")
            last = [item for item in payload.get("history", []) if pending and item["action_id"] == pending["id"]][-1:]
            uncertain = bool(pending and last and last[0]["action_id"] == pending["id"] and last[0].get("execution_started"))
            message = "Restore the target application and UI before continuing. Completed steps will not replay."
            if uncertain:
                message += " The unfinished action may already have changed the app. Approve replay ONLY after checking and undoing any partial effect."
            if not confirmation(message + " Resume?"):
                raise AgentError("Resume not confirmed; checkpoint unchanged")
            settings = config_from(config)
            if "flutter_ipa" in task.variables:
                settings.features.developer_automation.enabled = True
                settings.agent.timeout = 5400
                terminal_setup_only = bool(pending and pending["tool"] == "terminal.open" and last and
                    (last[0].get("error_message") == "Dedicated accessible terminal was not established" or
                     (last[0].get("error_message") or "").startswith("Terminal setup failed before command dispatch:")))
                if uncertain and pending["tool"].startswith("terminal.") and not terminal_setup_only:
                    raise AgentError("Terminal action outcome is uncertain. Inspect the dedicated terminal and saved output; automatic replay is blocked.")
            if settings.execution.dry_run:
                raise AgentError("Resume requires live execution; dry-run the original task separately")
            if payload["step_count"] >= min(task.max_steps, settings.agent.max_steps):
                raise AgentError("Session step budget exhausted; cannot resume")
            console.print("Continuing in 5 seconds. Switch back to the target application now.")
            from time import sleep
            sleep(5)
            write_private(path, {**payload, "consumed": True})
            run_task(task, settings, resumable=True, resume_payload=payload)
    except typer.Exit:
        raise
    except Exception as error:
        error_exit(error)
