"""Fail-closed policies, independent from task files and model output."""
import re
from urllib.parse import urlsplit

from .config import Config, NetworkConfig
from .errors import SafetyViolation


class OfflinePolicy:
    def __init__(self, config: NetworkConfig):
        self.config = config
        for endpoint in config.allowed_endpoints:
            self._canonical(endpoint)

    @staticmethod
    def _canonical(endpoint):
        p = urlsplit(endpoint)
        if (p.scheme != "http" or p.hostname not in ("127.0.0.1", "::1") or p.username or p.password
                or p.path not in ("", "/") or p.query or p.fragment or not p.port):
            raise SafetyViolation("Only explicit HTTP loopback IP endpoints with ports are supported")
        return (p.scheme, p.hostname, p.port)

    def validate_endpoint(self, endpoint):
        canonical = self._canonical(endpoint)
        if self.config.mode != "local_only" or not self.config.allow_loopback:
            raise SafetyViolation("Network access is disabled")
        if canonical not in [self._canonical(e) for e in self.config.allowed_endpoints]:
            raise SafetyViolation("Loopback endpoint is not approved")


def sanitize(arguments):
    """Allowlist structural fields; arbitrary strings, labels and values are sensitive."""
    safe = {"x", "y", "start_x", "start_y", "end_x", "end_y", "width", "height", "amount", "seconds", "timeout", "confidence", "double"}
    return {k: v if k in safe and isinstance(v, (int, float, bool)) else "[REDACTED]" for k, v in arguments.items()}


class SafetyPolicy:
    sensitive = re.compile(r"\b(delete|remove|trash|send|post|publish|purchase|buy|pay|payment|checkout|install|security|submit|confirm|transfer|erase|format|quit|close)\b", re.I)

    def __init__(self, config: Config, confirm=None):
        self.config = config
        self.confirm = confirm or (lambda message: False)
        OfflinePolicy(config.network)

    def check_application(self, name):
        settings = self.config.automation
        normalized = name.casefold()
        blocked = [item.casefold() for item in settings.application_blocklist]
        allowed = [item.casefold() for item in settings.application_allowlist]
        if normalized in blocked or (allowed and normalized not in allowed):
            raise SafetyViolation("Application is blocked by policy")
        if "/" in name or name.startswith("-") or "\x00" in name:
            raise SafetyViolation("Use an application display name, not a path or option")

    def requires_confirmation(self, tool, arguments, target=None):
        if tool.risk == "high":
            return True
        if tool.risk == "read":
            return False
        if tool.name.startswith("mouse.") and tool.name not in ("mouse.move", "mouse.scroll"):
            return True  # coordinates do not convey semantic intent
        if tool.name in ("keyboard.press", "keyboard.hotkey", "keyboard.key_down"):
            keys = arguments.get("keys", [arguments.get("key", "")])
            keys = [key.lower() for key in keys]
            safe = {("command", "a"), ("command", "n"), ("command", "c")}
            if len(keys) > 1 and tuple(keys) not in safe:
                return True
            if any(k in ("enter", "return", "delete", "backspace", "command", "ctrl", "control", "alt", "option") for k in keys) and tuple(keys) not in safe:
                return True
        if tool.name in ("keyboard.type_text", "keyboard.paste_text"):
            return any(c in arguments.get("text", "") for c in ("\n", "\r", "\x1b"))
        if tool.name == "ui.click_element":
            text = " ".join(str(arguments.get(k, "")) for k in ("text", "identifier", "description", "role"))
            if target:
                text += " " + target.label + " " + target.description + " " + str(target.value or "")
            return bool(self.sensitive.search(text)) or not text.strip()
        return False

    def _authorized_flutter_terminal(self, tool, active_application):
        return (self.config.features.developer_automation.enabled
                and active_application == 'Terminal'
                and tool.name in {'terminal.open', 'terminal.execute_and_monitor',
                                  'upload.upload_web_v2',
                                  'file.update_flutter_configuration', 'file.update_main_configuration', 'file.remove_pod_lock',
                                  'artifact.verify_ipa', 'xcode.open_xcode_archive', 'workspace.validate'})

    def _application_transition_target(self, tool):
        if self.config.features.developer_automation.enabled and tool.name == 'upload.open_chrome':
            return 'Google Chrome'
        return None

    def validate(self, tool, arguments, *, active_application=None, target=None, dry_run=False):
        if tool.name.startswith("app.") and "name" in arguments:
            self.check_application(arguments["name"])
        if tool.risk != "read" and not tool.name.startswith("app."):
            if not active_application and not dry_run:
                raise SafetyViolation("Cannot establish the active application")
            transition_target = self._application_transition_target(tool)
            if transition_target:
                self.check_application(transition_target)
            elif active_application and not self._authorized_flutter_terminal(tool, active_application):
                self.check_application(active_application)
        if not dry_run and self.requires_confirmation(tool, arguments, target):
            if not self.confirm(f"Allow this potentially irreversible {tool.name} action? Review the current UI before approving."):
                raise SafetyViolation("Sensitive action was not confirmed")
