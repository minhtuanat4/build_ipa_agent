"""Export an Xcode IPA and upload it through a Terminal script."""
import shutil
import time
from pathlib import Path

from ..coordinates import CoordinateMapper
from ..errors import AgentError
from ..models import Rect

class UploadIPA:
    actions = ('export_ipa_review', 'confirm_ipa_export', 'upload_web_v2')

    def __init__(self, build):
        self.build = build
        self.settings = build.parameters.upload_ipa
        self.computer = build.agent.executor.computer
        self.export_path = None

    @property
    def guard(self):
        return self.build.context.guard

    def active_window(self, application):
        app = self.computer.applications.get_frontmost_application() or {}
        window = self.computer.screen.get_active_window() or {}
        if app.get('name') != application or window.get('pid') != app.get('pid') or not window.get('id') or not window.get('bounds'):
            raise AgentError('Expected application window is not focused')
        raw = window['bounds']
        bounds = Rect(x=raw.get('X', raw.get('x')), y=raw.get('Y', raw.get('y')),
                      width=raw.get('Width', raw.get('width')), height=raw.get('Height', raw.get('height')))
        return window, bounds

    def screenshot(self, application):
        window, bounds = self.active_window(application)
        shot = self.build.agent.observer.observe(region=bounds, enable_ocr=False, enable_accessibility=False)
        if shot.active_window != window or self.computer.screen.get_active_window() != window:
            raise AgentError('Window changed during screenshot')
        image = shot.image.copy()
        image.thumbnail((1200, 1200))
        return image, window, CoordinateMapper(bounds, image.width, image.height)

    def export_ipa_review(self):
        if self.settings.existing_ipa:
            return {'verified': True, 'existing_ipa': True}
        if not self.build.parameters.xcode_distribution.status:
            if not self.settings.existing_ipa:
                raise AgentError('An existing IPA is required when distribution is disabled')
            return {'verified': True, 'existing_ipa': True}
        window, _ = self.active_window('Xcode')
        frame = self.computer.accessibility.distribute_app_button(window, label='Export', require_enabled=False)
        pointer = self.computer.mouse.get_mouse_position()
        if frame.contains(pointer.x, pointer.y):
            if self.active_window('Xcode')[0] != window:
                raise AgentError('Xcode window changed before IPA Review export')
            self.computer.mouse.click(pointer.x, pointer.y)
            self.guard.wait(1)
            return {'verified': True}
        _, current_window, mapper = self.screenshot('Xcode')
        if current_window != window:
            raise AgentError('Xcode window changed before IPA Review export')
        if self.active_window('Xcode')[0] != window:
            raise AgentError('Xcode window changed before IPA Review export')
        frame = self.computer.accessibility.distribute_app_button(window, label='Export', require_enabled=False)
        point = frame.center
        if not mapper.bounds.contains(point.x, point.y):
            raise AgentError('IPA Review Export button is outside the Xcode window')
        if self.active_window('Xcode')[0] != window:
            raise AgentError('Xcode window changed before IPA Review export')
        self.computer.mouse.move_mouse(point.x, point.y)
        self.computer.mouse.click(point.x, point.y)
        self.guard.wait(1)
        return {'verified': True}

    def confirm_ipa_export(self):
        if self.settings.existing_ipa:
            return {'verified': True, 'existing_ipa': True}
        if not self.build.parameters.xcode_distribution.status:
            return {'verified': True, 'existing_ipa': True}
        if not self.settings.export_directory:
            raise AgentError('Configure upload_ipa.export_directory to verify the exported IPA')
        directory = Path(self.settings.export_directory).expanduser()
        if not directory.is_dir() or directory.is_symlink():
            raise AgentError('Configured IPA export directory is missing or invalid')
        directory = directory.resolve()
        name = self.build.parameters.bundle_display_name
        if not name or Path(name).name != name:
            raise AgentError('bundle_display_name is not a valid export folder name')
        exported = directory / name
        if exported.is_symlink():
            raise AgentError('Existing IPA export folder is a symlink')
        if exported.exists():
            if not exported.is_dir() or exported.resolve().parent != directory:
                raise AgentError('Existing IPA export path is not a folder inside the export directory')
            try:
                shutil.rmtree(exported)
            except OSError as error:
                raise AgentError('Existing IPA export folder could not be removed') from error
        window, _ = self.active_window('Xcode')
        self.computer.accessibility.set_focused_text_field_value(window, name)
        def export_name_matches():
            end = time.monotonic() + 1.5
            while time.monotonic() < end:
                self.guard.check()
                if self.computer.accessibility.focused_text_field_value(window) == name:
                    return True
                self.guard.wait(.1)
            return False
        if not export_name_matches():
            raise AgentError('Export As does not match the configured bundle display name')
        if self.active_window('Xcode')[0] != window:
            raise AgentError('Xcode window changed before IPA export')
        frame = self.computer.accessibility.distribute_app_button(window, label='Export', require_enabled=False)
        point = frame.center
        if not any(display.bounds.contains(point.x, point.y) for display in self.computer.screen.get_displays()):
            raise AgentError('IPA Export button is outside the active displays')
        if self.active_window('Xcode')[0] != window:
            raise AgentError('Xcode window changed before IPA export')
        self.computer.mouse.move_mouse(point.x, point.y)
        self.computer.mouse.click(point.x, point.y)
        self.guard.wait(.5)
        self.export_path = directory / self.build.parameters.bundle_display_name
        self.build.metadata['ipa_export_directory'] = str(directory)
        return {'verified': True}

    def upload_web_v2(self):
        from .flutter_terminal import TerminalCommandMonitor
        script_dir = Path('/Users/trantrang/Desktop/local-agent-minio')
        script = script_dir / 'run-minio-login.sh'
        name = self.build.parameters.bundle_display_name
        if not name or Path(name).name != name or name in ('.', '..'):
            raise AgentError('bundle_display_name is not a valid IPA folder name')
        directory = Path(self.settings.export_directory or '').expanduser()
        if not directory.is_dir() or directory.is_symlink():
            raise AgentError('Configured IPA export directory is missing or invalid')
        ipa = directory.resolve() / name / (name + '.ipa')
        if not ipa.is_file() or ipa.is_symlink():
            raise AgentError('Exported IPA was not found: ' + str(ipa))
        if not script.is_file() or script.is_symlink():
            raise AgentError('MinIO upload script was not found: ' + str(script))
        self.computer.applications.open_application('Terminal')
        end = time.monotonic() + 15
        while time.monotonic() < end:
            self.guard.check()
            app = self.computer.applications.get_frontmost_application() or {}
            if app.get('bundle_id') == 'com.apple.Terminal':
                break
            self.guard.wait(.25)
        else:
            raise AgentError('Native Terminal did not become active')
        old = {w['id'] for w in self.computer.applications.list_application_windows('Terminal') if w.get('id')}
        # Launching Terminal creates a window when none existed. Otherwise
        # request a fresh one and wait for both WindowServer and AX focus.
        if old:
            self.computer.keyboard.hotkey(['command', 'n'])
        for attempt in range(2):
            end = time.monotonic() + 15
            while time.monotonic() < end:
                self.guard.check()
                app = self.computer.applications.get_frontmost_application() or {}
                window = self.computer.screen.get_active_window() or {}
                visible = {w['id'] for w in self.computer.applications.list_application_windows('Terminal') if w.get('id')}
                if (app.get('bundle_id') == 'com.apple.Terminal' and window.get('id') and
                        window['id'] in visible and (window['id'] not in old or not old)):
                    break
                self.guard.wait(.25)
            else:
                if attempt == 0 and not (visible - old):
                    self.computer.applications.activate_application('Terminal')
                    self.computer.keyboard.hotkey(['command', 'n'])
                    continue
                raise AgentError('New Terminal window was not identified or focused')
            break
        monitor = TerminalCommandMonitor(self.computer, self.build.agent.observer, self.guard,
            self.build.parameters, self.build.storage, self.build.config)
        monitor.window_id = window['id']
        monitor.window_pid = window.get('pid')
        self.guard.wait(self.build.config.execution_timing.local_task_delay_seconds)
        monitor.require_workspace_window()
        monitor.execute(['/bin/pwd'], script_dir, 15, persist_directory=True,
            subtask_id=self.build.context.workflow.pending.id)
        if not monitor.verify_working_directory(script_dir):
            raise AgentError('MinIO script directory was not confirmed')
        result = monitor.execute(['bash', script.name, str(ipa)], script_dir, 90,
            command_id='upload_web_v2', subtask_id=self.build.context.workflow.pending.id,
            double_quote_arguments=True)
        self.build.metadata['upload_web_v2_ipa'] = str(ipa)
        self.build.metadata['upload_web_v2_result'] = result
        if self.build.monitor:
            self.build.monitor.records.extend(monitor.records)
        return result

    def register(self, registry):
        for name in self.actions:
            registry.register('upload.' + name, name.replace('_', ' '), risk='input', timeout=150 if name == 'upload_web_v2' else self.settings.ui_timeout,
                              output_type=dict, verification='structured_local_result')(getattr(self, name))
