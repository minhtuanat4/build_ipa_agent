"""Flutter workflow tools registered into the existing agent runtime."""
import fcntl
import hashlib
import os
import shutil
import subprocess
import time
from pathlib import Path

from ..errors import AgentError
from ..tasks import Task
from .flutter_files import FlutterParameters, FileController
from .flutter_terminal import TerminalCommandMonitor

WORKFLOW_PATH = Path(__file__).resolve().parents[2] / 'workflows/flutter/build_ipa_adhoc.yaml'
ALIASES = {'flutter_build_ipa_adhoc','build ipa','build adhoc ipa','build flutter ipa','build production ipa'}


def definition(parameters):
    import yaml
    spec = yaml.safe_load(WORKFLOW_PATH.read_text())
    saved_steps = {'export_ipa_review', 'confirm_ipa_export'}
    steps = [step for step in spec['steps'] if (
        (parameters.upload_ipa.status and (parameters.upload_ipa.saved_ipa if step['id'] in saved_steps
         else parameters.upload_ipa.upload_web)) if step['tool'].startswith('upload.') else
        parameters.xcode_distribution.status if step['tool'].startswith('xcode.') else
        parameters.build_ipa.status and getattr(parameters.build_ipa, step['id'], True))]
    return Task(name=spec['name'], timeout=7200 if parameters.upload_ipa.status else 5400, max_steps=100,
                variables={'flutter_ipa':parameters.model_dump(), 'project_path':parameters.project_path,
                           'main_file':parameters.main_file}, steps=steps)


class FlutterBuild:
    def __init__(self, parameters, agent, config):
        self.parameters, self.agent, self.config = parameters, agent, config
        self.files = None
        self.monitor = None
        self.lock = None
        self.context = None
        self.started_build = None
        self.metadata = {'skipped_sections': {name: 'SKIPPED' for name, enabled in (
            ('build_ipa', parameters.build_ipa.status), ('xcode_distribution', parameters.xcode_distribution.status),
            ('saved_ipa', parameters.upload_ipa.status and parameters.upload_ipa.saved_ipa),
            ('upload_web', parameters.upload_ipa.status and parameters.upload_ipa.upload_web)) if not enabled}}
        self.upload_credentials = None
        self.storage = None

    def git(self, *args):
        result = subprocess.run(['git', '-C', str(self.files.root), *args], capture_output=True, timeout=15)
        if result.returncode:
            raise AgentError('Git workspace inspection failed')
        return result.stdout.decode('utf-8', errors='replace').strip()

    def start(self, context):
        self.context = context
        self.storage = self.agent.reporter.directory/context.session_id/'flutter'
        if self.parameters.upload_ipa.status and self.parameters.upload_ipa.upload_web and not self.config.execution.dry_run:
            from .flutter_files import UploadSettings
            credentials = UploadSettings.model_validate(self.config.flutter_ipa.get('upload_ipa', {}))
            username = credentials.username.get_secret_value() if credentials.username else os.environ.get(credentials.username_env or '')
            password = credentials.password.get_secret_value() if credentials.password else os.environ.get(credentials.password_env or '')
            if not username or not password:
                raise AgentError('Configure MinIO username and password values or their environment variable references')
            self.upload_credentials = (username, password)
        if not self.parameters.build_ipa.status:
            if self.parameters.xcode_distribution.status or self.parameters.upload_ipa.status:
                self.files = FileController(self.parameters, self.storage/'backups')
                self.storage.mkdir(parents=True, exist_ok=True)
            return
        self.files = FileController(self.parameters, self.storage/'backups')
        self.files.validate()
        if self.config.execution.dry_run:
            return
        if self.storage.resolve().is_relative_to(self.files.root):
            raise AgentError('Configure reporting.output_directory outside the Flutter project for backups')
        if not self.parameters.allow_developer_network:
            raise AgentError('This workflow requires explicit developer-network authorization for Git and CocoaPods')
        for name in ('git','fvm','pod','xcodebuild'):
            if not shutil.which(name):
                raise AgentError('Required installed development tool missing: '+name)
        # FVM intentionally symlinks its installed SDK outside the project.
        # This is a read-only availability check, not a writable workspace path.
        if not (self.files.root / '.fvm/flutter_sdk/bin/flutter').is_file():
            raise AgentError('Install the selected FVM Flutter SDK manually before running')
        for permission in ('accessibility','screen_recording'):
            if self.agent.executor.computer.permissions().get(permission) is not True:
                raise AgentError('Missing macOS permission: '+permission)
        locks = self.agent.reporter.directory/'.workspace-locks'
        locks.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(str(self.files.root).encode()).hexdigest()
        self.lock = (locks/(key+'.lock')).open('a')
        fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.metadata = {**self.metadata, 'project_path':str(self.files.root), 'branch':self.git('branch','--show-current'),
                         'commit':self.git('rev-parse','HEAD'), 'requested':self.parameters.model_dump()}
        if self.git('status','--porcelain'):
            if not self.agent.safety.confirm('Workspace has uncommitted changes. Allow this workflow to modify its named configuration files and run a fast-forward pull?'):
                raise AgentError('Uncommitted changes were not authorized')
        if not self.agent.safety.confirm('Authorize the listed Flutter workflow: Git fetch/pull, dependency downloads, flutter clean, configuration edits, Podfile.lock deletion and IPA build? Project scripts will execute in native Terminal.'):
            raise AgentError('Developer workflow was not authorized')
        previous = context.variables.get('_flutter_checkpoint')
        if previous:
            if previous['fingerprint'] != self.fingerprint():
                raise AgentError('Workspace, Git revision or dependency state changed since checkpoint; resume refused')
            self.files.backups = previous['backups']
            self.started_build = previous['started_build']
            self.metadata = previous['metadata']
        self.monitor = TerminalCommandMonitor(self.agent.executor.computer, self.agent.observer,
            context.guard, self.parameters, self.storage, self.config)
        if previous:
            # Re-establish focus through the shared executor; no build step replays.
            from ..actions import Action
            context.check_limits()
            context.step_count += 1
            result = self.agent.executor.execute(Action(tool='app.open_workspace'))
            context.record(result)
            if not result.success:
                raise AgentError('Could not reopen native Terminal for resume')

    def fingerprint(self):
        names = (*self.files.required, 'ios/Podfile.lock', 'pubspec.lock', '.fvmrc')
        return {'commit':self.git('rev-parse','HEAD'), 'status':self.git('status','--porcelain'),
                'diff':hashlib.sha256(self.git('diff','HEAD','--binary').encode()).hexdigest(),
                'files':{name:self.files.digest(self.files.path(name)) for name in names},
                'pods_present':self.files.path('ios/Pods').is_dir(),
                'workspace_present':self.files.path('ios/Runner.xcworkspace').is_dir()}

    def checkpoint(self, context):
        from ..sessions import save
        context.variables['_flutter_checkpoint'] = {'fingerprint':self.fingerprint(),
            'backups':self.files.backups, 'started_build':self.started_build, 'metadata':self.metadata}
        save(context, self.agent.reporter.directory, status_override="PAUSED")

    def finish(self, context):
        try:
            if not self.parameters.build_ipa.status and not self.parameters.xcode_distribution.status and not self.parameters.upload_ipa.status:
                from ..sessions import write_private
                write_private(self.storage/'build.json', {**self.metadata, 'status':context.state.value, 'commands':[]})
            if self.files and not self.config.execution.dry_run:
                if (context.state.value == 'COMPLETED' and self.parameters.restore_on_success) or (context.state.value != 'COMPLETED' and self.parameters.restore_on_failure):
                    self.files.restore()
                from ..sessions import write_private
                records = self.monitor.records if self.monitor else []
                write_private(self.storage/'build.json', {**self.metadata, 'status':context.state.value,
                    'backups':self.files.backups, 'commands':records})
                lines = ['# Flutter IPA build', '', 'Status: '+context.state.value, '',
                         'Project: '+str(self.files.root), '', 'Commit: '+self.metadata.get('commit','unknown'), '',
                         '| Command | Status | Exit | Result source |', '|---|---|---|---|']
                for record in records:
                    lines.append('| '+' '.join(record['command'])+' | '+record['status']+' | '+str(record.get('exit_code','unknown'))+' | '+str(record.get('result_source','unknown'))+' |')
                for artifact in self.metadata.get('artifacts',[]):
                    if artifact.get('kind') == 'xcarchive':
                        lines += ['', 'Xcode archive: '+artifact['path']]
                        continue
                    lines += ['', 'IPA: '+artifact['path'], '', 'SHA-256: '+artifact['sha256']]
                path = self.storage/'build.md'
                path.write_text('\n'.join(lines)+'\n')
                path.chmod(0o600)
        finally:
            if self.lock:
                self.lock.close()
                self.lock = None

    def register(self):
        registry = self.agent.registry
        if self.parameters.xcode_distribution.status:
            from .xcode_distribution import Distribution
            Distribution(self).register(registry)
        if self.parameters.upload_ipa.status:
            from .upload_ipa import UploadIPA
            UploadIPA(self).register(registry)
        if not self.parameters.build_ipa.status:
            return
        computer = self.agent.executor.computer
        # Authorization is acquired once by the lifecycle hook; these tools cannot
        # be registered unless developer automation is enabled for this workflow.
        @registry.register('workspace.validate', 'Validate authorized Flutter workspace', retry_safe=True)
        def validate() -> dict:
            return {'verified':True, 'plan':self.files.validate()}

        @registry.register('app.open_workspace', 'Open native macOS Terminal for this workflow', risk='input', timeout=30)
        def open_workspace() -> dict:
            computer.applications.open_application('Terminal')
            end = time.monotonic() + 15
            while time.monotonic() < end:
                self.context.guard.check()
                app = computer.applications.get_frontmost_application()
                if app and app.get('bundle_id') == 'com.apple.Terminal':
                    return {'verified':True}
                self.context.guard.wait(.25)
            raise AgentError('Native Terminal did not become active')

        @registry.register('terminal.open', 'Create and verify one dedicated native Terminal window', risk='input', timeout=90)
        def open_terminal() -> dict:
            app = computer.applications.get_frontmost_application()
            if not app or app.get('bundle_id') != 'com.apple.Terminal':
                raise AgentError('Native Terminal must be active')
            existing = {w['id'] for w in computer.applications.list_application_windows('Terminal')}
            computer.keyboard.hotkey(['command', 'n'])
            end = time.monotonic() + 15
            while time.monotonic() < end:
                self.context.guard.check()
                app = computer.applications.get_frontmost_application()
                window = computer.screen.get_active_window() or {}
                if app and app.get('bundle_id') == 'com.apple.Terminal' and window.get('id') not in existing and window.get('id') is not None:
                    self.monitor.window_id = window['id']
                    self.monitor.window_pid = window.get('pid')
                    self.metadata['terminal_window_id'] = window['id']
                    # WindowServer can expose a new window before its login
                    # shell accepts keyboard input.
                    self.context.guard.wait(self.config.execution_timing.local_task_delay_seconds)
                    self.monitor.require_workspace_window()
                    result = self.monitor.execute(['/bin/pwd'], self.files.root, 30,
                        persist_directory=True, subtask_id=self.context.workflow.pending.id)
                    if not self.monitor.verify_working_directory(self.files.root):
                        raise AgentError('Terminal working directory was not confirmed by pwd output')
                    self.monitor.require_workspace_window()
                    computer.keyboard.hotkey(['ctrl', 'l'])
                    return result
                self.context.guard.wait(.25)
            raise AgentError('Dedicated Terminal window was not identified')

        commands = {
            'git_fetch':(['git','fetch'],False,300),
            'git_pull':(['git','pull','--ff-only'],False,300),
            'flutter_clean':(['fvm','flutter','clean'],False,300),
            'flutter_pub_get':(['fvm','flutter','pub','get']+(['--offline'] if self.parameters.offline_pub else []),False,self.parameters.dependency_timeout),
            'pod_install':(['pod','install'],True,self.parameters.dependency_timeout),
            'build_ipa':(['fvm','flutter','build','ipa','--export-method','ad-hoc'],False,self.parameters.build_timeout),
        }
        @registry.register('terminal.execute_and_monitor', 'Run a fixed authorized Flutter command and verify its exit result', risk='input', timeout=7500)
        def execute(command_id: str) -> dict:
            if command_id not in commands:
                raise AgentError('Unregistered developer command')
            command, ios, timeout = commands[command_id]
            if command_id == 'build_ipa':
                self.started_build = time.time()
            result = self.monitor.execute(command, self.files.root/('ios' if ios else ''), timeout,
                command_id=command_id, subtask_id=self.context.workflow.pending.id)
            if command_id == 'build_ipa' and result.get('verified'):
                self.metadata['build_verified'] = True
            if command_id == 'git_pull':
                self.metadata['commit'] = self.git('rev-parse','HEAD')
                self.files.validate()
            if command_id == 'pod_install':
                for name in ('ios/Podfile.lock','ios/Pods','ios/Runner.xcworkspace'):
                    if not self.files.path(name).exists():
                        raise AgentError('CocoaPods output missing: '+name)
                self.files.backups['ios/Podfile.lock']['expected'] = self.files.digest(self.files.path('ios/Podfile.lock'))
            return result

        @registry.register('file.update_flutter_configuration', 'Back up and update only Runner Release configuration', risk='input', timeout=30)
        def update() -> dict:
            return self.files.update()

        @registry.register('file.update_main_configuration', 'Back up and update Flutter main environment expressions', risk='input', timeout=240)
        def update_main_configuration(project_path: str, main_file: str) -> dict:
            if project_path != self.parameters.project_path or main_file != self.parameters.main_file:
                raise AgentError('Main configuration arguments differ from authorized Flutter settings')
            from ..optional.ollama import OllamaClient
            from ..safety import OfflinePolicy
            from .flutter_main import update_main_configuration as apply_main
            settings = self.config.local_ai.model_copy(update={
                'model': self.config.local_ai.model or self.config.vision.model,
                'timeout': max(self.config.local_ai.timeout, 180)})
            client = OllamaClient(settings, OfflinePolicy(self.config.network))
            return apply_main(self.files, client, self.context.guard)

        @registry.register('file.remove_pod_lock', 'Back up and delete only the authorized Podfile.lock', risk='input')
        def remove() -> dict:
            relative = 'ios/Podfile.lock'
            self.files.backup(relative)
            path = self.files.path(relative)
            if path.exists():
                path.unlink()
            self.files.backups[relative]['expected'] = None
            if path.exists():
                raise AgentError('Podfile.lock removal failed')
            self.context.guard.wait(self.parameters.pod_lock_delay)
            return {'verified':True}

        @registry.register('artifact.verify_ipa', 'Verify fresh IPA archive and application identity', timeout=120)
        def artifact() -> dict:
            if self.started_build is None:
                raise AgentError('No build was started in this execution')
            result = self.files.verify_ipa(self.started_build)
            self.metadata['artifacts'] = result['artifacts']
            return result

        # Only these registered local handlers can attest their own checked outputs.
        from dataclasses import replace
        for name in ('workspace.validate','app.open_workspace','terminal.open','terminal.execute_and_monitor',
                     'file.update_flutter_configuration','file.update_main_configuration','file.remove_pod_lock','artifact.verify_ipa'):
            registry._tools[name] = replace(registry.get(name), verification='structured_local_result')
