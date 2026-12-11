"""Local-only, redacted reports; no raw screen/text/exception contents by default."""
import json
import os
import sqlite3
from pathlib import Path


class Reporter:
    def __init__(self, directory="artifacts", *, save_screenshots=False, sqlite_path=None, log_directory=None, log_level="INFO"):
        self.directory = Path(directory)
        self.save_screenshots = save_screenshots
        self.sqlite_path = sqlite_path
        self.log_directory = Path(log_directory) if log_directory else None
        self.log_level = log_level

    def write(self, context, *, dry_run=False):
        directory = self.directory / context.session_id
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(directory, 0o700)
        payload = {"task_id": context.task.task_id, "session_id": context.session_id,
                   "status": "DRY_RUN" if dry_run and context.state.value == "COMPLETED" else context.state.value,
                   "steps": context.step_count, "total_actions": context.total_actions,
                   "history_truncated": context.total_actions > len(context.history),
                   "failure": context.failure, "failure_detail": context.failure_detail, "warnings": context.warnings,
                   "outcome_verified": not dry_run and context.state.value == "COMPLETED" and context.unresolved_inputs == 0,
                   "actions": [result.model_dump(mode="json") for result in context.history]}
        checkpoint = directory / "checkpoint.json"
        if "flutter_ipa" not in context.task.variables and checkpoint.exists() and context.state.value in ("PAUSED", "FAILED", "CANCELLED"):
            import shlex
            payload["resume_command"] = ".venv/bin/python main.py resume " + shlex.quote(str(directory))
        else:
            payload["resume_command"] = None
        # Only generated filenames, exclusive creation, no arbitrary task-controlled paths.
        self._write(directory / "execution.json", json.dumps(payload, indent=2))
        lines = ["# Local execution report", "", f"Status: **{payload['status']}**", "",
                 f"Actions: {context.total_actions}; retained: {len(context.history)}.", "",
                 "| Tool | Delivered | Verification | Retries | Duration |", "|---|---|---|---|---|"]
        lines.extend(f"| {r.tool} | {r.success} | {r.verification} | {r.retry_count} | {r.duration:.3f}s |" for r in context.history)
        if payload["resume_command"]:
            lines += ["", "Resume this session:", "", "```bash", payload["resume_command"], "```", "", "Checkpoints contain private task inputs. Restore the target UI before continuing."]
        if dry_run:
            lines += ["", "Static validation only. No screen conditions or outcomes were evaluated."]
        if context.failure:
            lines += ["", "Failure code: " + context.failure]
        if context.failure_detail:
            lines += ["", context.failure_detail]
        self._write(directory / "report.md", "\n".join(lines) + "\n")
        if self.save_screenshots and context.observation is not None and not dry_run:
            screenshots = directory / "screenshots"
            screenshots.mkdir(mode=0o700)
            path = screenshots / "final.png"
            context.observation.image.save(path)
            os.chmod(path, 0o600)
        if self.log_directory:
            self.log_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            events = []
            for index, result in enumerate(context.history):
                if self.log_level in ("WARNING", "ERROR") and result.success:
                    continue
                events.append({"session_id": context.session_id, "task_id": context.task.task_id,
                    "step": context.total_actions - len(context.history) + index + 1,
                    "level": "INFO" if result.success else "ERROR", **result.model_dump(mode="json")})
            events.append({"session_id": context.session_id, "final_status": payload["status"], "resume_command": payload["resume_command"]})
            self._write(self.log_directory / (context.session_id + ".jsonl"), "\n".join(json.dumps(e) for e in events) + "\n")
        if self.sqlite_path:
            with sqlite3.connect(self.sqlite_path) as database:
                database.execute("CREATE TABLE IF NOT EXISTS sessions (session_id TEXT PRIMARY KEY, report TEXT NOT NULL)")
                database.execute("INSERT INTO sessions VALUES (?, ?)", (context.session_id, json.dumps(payload)))
            os.chmod(self.sqlite_path, 0o600)
        return directory

    @staticmethod
    def _write(path, content):
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
