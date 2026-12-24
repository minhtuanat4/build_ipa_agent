"""Fixed developer commands in a tracked native macOS Terminal window."""
import re
import os
import signal
import subprocess
import shlex
import time
import uuid
import threading
import queue
from enum import Enum

from ..errors import AgentError, Cancelled


class CommandStatus(str, Enum):
    PENDING='PENDING'
    RUNNING='RUNNING'
    SUCCEEDED='SUCCEEDED'
    FAILED='FAILED'
    WAITING_FOR_USER='WAITING_FOR_USER'
    TIMED_OUT='TIMED_OUT'
    CANCELLED='CANCELLED'
    UNKNOWN='UNKNOWN'


class TerminalCommandMonitor:
    def __init__(self, computer, observer, guard, parameters, output, config=None):
        self.computer, self.observer, self.guard = computer, observer, guard
        self.parameters, self.output = parameters, output
        self.records = []
        self.status = CommandStatus.PENDING
        self.started_build = None
        self.window_id = None
        self.window_title = None
        self.window_pid = None
        self.config = config
        self.cli_output_only = True
        # IPA defaults to no native OCR even when other workflows retain the
        # global OCR defaults. An explicit ocr.enabled setting can opt back in.
        self.ocr_enabled = (True if config is None else config.ocr.enabled
                            if 'enabled' in config.ocr.model_fields_set else False)
        self._vision_client = None
        self._vision_lock = threading.Lock()
        self._vision_results = queue.Queue()
        self._last_vision_at = 0.0
        self._last_vision_state = None
        self.active_execution_id = None

    def _category(self, command_id):
        if command_id in ('git_fetch', 'git_pull', 'flutter_pub_get', 'pod_install'):
            return 'network'
        if command_id == 'build_ipa':
            return 'build'
        return 'local'

    def _vision(self, observation, reason, state, record, *, background=False):
        if self.config is None or self.config.vision.provider != 'ollama':
            return
        execution_id = record['execution_id']
        if execution_id != self.active_execution_id:
            return
        now = time.monotonic()
        if (now - self._last_vision_at < self.config.execution_timing.vision_min_interval_seconds
                or (self.config.vision.skip_unchanged_screen and state == self._last_vision_state)):
            return
        if not self._vision_lock.acquire(blocking=False):
            return
        request_id = uuid.uuid4().hex
        self._last_vision_at = now
        self._last_vision_state = state
        def infer():
            result = {'error': 'Vision inference did not return'}
            try:
                if self._vision_client is None:
                    from ..optional.ollama import OllamaClient
                    from ..safety import OfflinePolicy
                    settings = self.config.local_ai.model_copy(update={
                        'model': self.config.vision.model,
                        'timeout': self.config.vision.inference_timeout_seconds})
                    self._vision_client = OllamaClient(settings, OfflinePolicy(self.config.network))
                question = ('Inspect only the current Terminal execution. Ignore earlier scrollback. '
                    'Subtask: ' + record['subtask_id'] + '; execution: ' + execution_id +
                    '; marker: ' + record['marker'] + '; reason: ' + reason +
                    '. Current command output tail: ' + record.get('output_tail', '')[-1000:] +
                    '. Report visible errors, blocking conditions, or ambiguous completion; do not infer success from old lines.')
                analysis = self._vision_client.analyze_image(observation.image, question,
                    None if background else self.guard)
                result = {'analysis': analysis}
            except Exception as error:
                result = {'error': str(error)[:200]}
            finally:
                self._vision_results.put({'execution_id': execution_id,
                    'subtask_id': record['subtask_id'], 'observation_id': observation.observation_id,
                    'request_id': request_id, 'reason': reason, **result})
                self._vision_lock.release()
        if background:
            threading.Thread(target=infer, name='flutter-vision-' + execution_id[:8], daemon=True).start()
        else:
            infer()
            self._drain_vision(record)

    def _drain_vision(self, record):
        while True:
            try:
                result = self._vision_results.get_nowait()
            except queue.Empty:
                return
            if result['execution_id'] == self.active_execution_id == record['execution_id']:
                record.setdefault('vision', []).append(result)

    def require_workspace_window(self):
        app = self.computer.applications.get_frontmost_application()
        if not app or app.get('bundle_id') != 'com.apple.Terminal':
            raise Cancelled('Native Terminal lost focus; input stopped')
        window = self.computer.screen.get_active_window() or {}
        # Accessibility can briefly return no focused window while Terminal
        # initializes its new shell. Retry only the missing-ID state.
        if window.get('id') is None:
            for _ in range(5):
                self.guard.wait(.1)
                current = self.computer.applications.get_frontmost_application()
                if not current or current.get('bundle_id') != 'com.apple.Terminal':
                    raise Cancelled('Native Terminal lost focus; input stopped')
                window = self.computer.screen.get_active_window() or {}
                if window.get('id') is not None:
                    break
        if self.window_id is None or window.get('id') != self.window_id:
            raise Cancelled('Dedicated Terminal window is no longer focused; input stopped')
        if self.window_pid is not None and window.get('pid') != self.window_pid:
            raise Cancelled('Terminal process changed; input stopped')

    def terminal_region(self):
        self.require_workspace_window()
        from ..models import Rect
        window = self.computer.screen.get_active_window() or {}
        bounds = window.get('bounds') or {}
        x = bounds.get('X', bounds.get('x'))
        y = bounds.get('Y', bounds.get('y'))
        width = bounds.get('Width', bounds.get('width'))
        height = bounds.get('Height', bounds.get('height'))
        if None not in (x, y, width, height) and width > 0 and height > 0:
            return Rect(x=x, y=y, width=width, height=height)
        # Some Accessibility focused-window records lack a WindowServer frame.
        # Resolve the already tracked ID directly; never select another window.
        windows = self.computer.applications.list_application_windows('Terminal')
        match = next((item for item in windows if item.get('id') == self.window_id), None)
        if match:
            frame = match.get('bounds') or {}
            x = frame.get('X', frame.get('x'))
            y = frame.get('Y', frame.get('y'))
            width = frame.get('Width', frame.get('width'))
            height = frame.get('Height', frame.get('height'))
            if None not in (x, y, width, height) and width > 0 and height > 0:
                return Rect(x=x, y=y, width=width, height=height)
        # The focused Terminal window was verified by ID immediately above.
        # Capture the desktop as a last resort; completion markers are unique to
        # this session and no command is sent if focus verification fails.
        return self.computer.screen.get_screen_size()

    def save_diagnostics(self):
        """Record UI structure only, excluding terminal content and source text."""
        from ..sessions import write_private
        elements = self.computer.accessibility.inspect_elements()
        write_private(self.output / 'terminal-diagnostics.json', {
            'elements': [{'role':e.element_type, 'focused':e.focused,
                          'terminal_label':'terminal' in (e.label+' '+e.description).casefold(),
                          'bash_label':'bash' in (e.label+' '+e.description).casefold(),
                          'bounds':e.bounding_box.model_dump()}
                         for e in elements if e.focused or 'terminal' in (e.label+' '+e.description).casefold()],
            'inspected_count':len(elements)})

    def observe(self, *, subtask_id=None, execution_id=None):
        region = self.terminal_region()
        return self.observer.observe(region=region, enable_ocr=self.ocr_enabled,
            subtask_id=subtask_id, execution_id=execution_id)

    def require_idle_prompt(self):
        previous = None
        end = time.monotonic() + 15
        while time.monotonic() < end:
            observation = self.observe()
            lines = sorted((r for r in observation.ocr_results if r.confidence >= .55 and r.text.strip()),
                           key=lambda r: (r.bounding_box.y, r.bounding_box.x))
            last = lines[-1].text.strip() if lines else ''
            if re.search(r'[$%]\s*[|█▏]?$', last) and last == previous:
                return
            previous = last
            self.guard.wait(.5)
        raise AgentError('Empty Terminal shell prompt was not verified by local OCR')

    def verify_working_directory(self, project):
        if not self.records:
            return False
        record = self.records[-1]
        if record.get('exit_code') != 0 or record.get('command') != ['/bin/pwd']:
            return False
        expected = str(project)
        output_path = record.get('output_path')
        if output_path:
            try:
                return open(output_path, encoding='utf-8').read().strip() == expected
            except OSError:
                return False
        return False

    @staticmethod
    def recognized_lines(observation):
        """Keep OCR in visual line order and join fragments on the same row."""
        results = sorted((r for r in observation.ocr_results if r.confidence >= .5 and r.text.strip()),
                         key=lambda r: (r.bounding_box.y, r.bounding_box.x))
        rows = []
        for result in results:
            y = result.bounding_box.y + result.bounding_box.height / 2
            row = next((row for row in rows if abs(row[0] - y) <= max(7, result.bounding_box.height * .6)), None)
            if row is None:
                row = [y, []]
                rows.append(row)
            row[1].append((result.bounding_box.x, result.text.strip()))
        return [' '.join(text for _, text in sorted(parts)) for _, parts in rows]

    @staticmethod
    def double_quote(value):
        return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('$', '\\$').replace('`', '\\`') + '"'

    def execute(self, command, cwd, timeout, persist_directory=False, command_id=None, subtask_id=None,
                double_quote_arguments=False):
        """Dispatch one tracked Terminal command and monitor its own result files."""
        marker = 'AGENTDONE' + uuid.uuid4().hex[:8].upper()
        execution_id = uuid.uuid4().hex
        subtask_id = subtask_id or command_id or 'terminal.open'
        self.output.mkdir(parents=True, exist_ok=True, mode=0o700)
        base = self.output.resolve() / marker
        pidfile = base.with_suffix('.pid')
        statusfile = base.with_suffix('.exit')
        outputfile = base.with_suffix('.output')
        script_path = base.with_suffix('.sh')
        armfile = base.with_suffix('.armed')
        outputfile.touch(mode=0o600, exist_ok=False)
        if persist_directory:
            # cd runs visibly in the interactive shell. A subsequent sourced
            # script records pwd and its exit status without native OCR.
            script = ('printf "%s\\n" "$$" > ' + shlex.quote(str(pidfile)) + '\n'
                      '/bin/pwd | /usr/bin/tee ' + shlex.quote(str(outputfile)) + '\n'
                      'agent_exit=${pipestatus[1]}\n'
                      'printf "\\n' + marker + ':%s\\n" "$agent_exit"\n'
                      'printf "%s\\n" "$agent_exit" > ' + shlex.quote(str(statusfile) + '.tmp') + '\n'
                      '/bin/mv -- ' + shlex.quote(str(statusfile) + '.tmp') + ' ' + shlex.quote(str(statusfile)) + '\n')
            script_path.write_text(script)
            script_path.chmod(0o600)
            line = '. ' + shlex.quote(str(script_path))
        else:
            executable = command[0]
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', executable):
                raise AgentError('Unsupported developer command name')
            # Arm one shell function, then type the real CLI command at the
            # prompt. The function records this execution's output and exit.
            script = ('unalias ' + executable + ' 2>/dev/null\n'
                      'function ' + executable + '() {\n'
                      '  printf "%s\\n" "$$" > ' + shlex.quote(str(pidfile)) + '\n'
                      '  if cd -- ' + shlex.quote(str(cwd)) + '; then\n'
                      '    command ' + executable + ' "$@" 2>&1 | /usr/bin/tee ' + shlex.quote(str(outputfile)) + '\n'
                      '    agent_exit=${pipestatus[1]}\n'
                      '  else\n    agent_exit=$?\n  fi\n'
                      '  printf "\\n' + marker + ':%s\\n" "$agent_exit"\n'
                      '  unfunction ' + executable + '\n'
                      '  printf "%s\\n" "$agent_exit" > ' + shlex.quote(str(statusfile) + '.tmp') + '\n'
                      '  /bin/mv -- ' + shlex.quote(str(statusfile) + '.tmp') + ' ' + shlex.quote(str(statusfile)) + '\n'
                      '  return "$agent_exit"\n}\n'
                      'printf "armed\\n" > ' + shlex.quote(str(armfile)) + '\n')
            script_path.write_text(script)
            script_path.chmod(0o600)
            line = (shlex.quote(command[0]) + ' ' + shlex.quote(command[1]) + ' ' +
                    ' '.join(self.double_quote(arg) for arg in command[2:])
                    if double_quote_arguments else shlex.join(command))
        dispatch_stage = 'check_window_before_paste'
        try:
            self.terminal_region()
            # Type into the tracked window and recheck focus before Enter.
            if persist_directory:
                dispatch_stage = 'type_cd_command'
                self.computer.keyboard.type_text('cd -- ' + shlex.quote(str(cwd)))
                dispatch_stage = 'check_window_before_cd_enter'
                self.terminal_region()
                dispatch_stage = 'press_cd_enter'
                self.computer.keyboard.press_key('enter')
                if self.config:
                    self.guard.wait(self.config.execution_timing.local_task_delay_seconds)
                dispatch_stage = 'check_window_before_pwd'
                self.terminal_region()
                dispatch_stage = 'type_pwd_probe'
                self.computer.keyboard.type_text(line)
            else:
                dispatch_stage = 'type_command_arm'
                self.computer.keyboard.type_text('. ' + shlex.quote(str(script_path)))
                dispatch_stage = 'check_window_before_arm_enter'
                self.terminal_region()
                dispatch_stage = 'press_arm_enter'
                self.computer.keyboard.press_key('enter')
                dispatch_stage = 'wait_for_command_arm'
                arm_deadline = time.monotonic() + 10
                while time.monotonic() < arm_deadline and not armfile.exists():
                    self.guard.wait(.1)
                if not armfile.exists():
                    raise AgentError('Terminal did not arm the command before dispatch')
                dispatch_stage = 'check_window_before_command'
                self.terminal_region()
                # Erase the recorder setup from the visible viewport. The
                # function remains defined in this shell and its files remain
                # available to the monitor.
                dispatch_stage = 'clear_setup_display'
                self.computer.keyboard.hotkey(['ctrl', 'l'])
                self.terminal_region()
                dispatch_stage = 'type_visible_command'
                self.computer.keyboard.type_text(line)
            dispatch_stage = 'check_window_before_enter'
            self.terminal_region()
            dispatch_stage = 'press_enter'
            self.computer.keyboard.press_key('enter')
        except BaseException as error:
            from ..sessions import write_private
            current_app = self.computer.applications.get_frontmost_application() or {}
            current_window = self.computer.screen.get_active_window() or {}
            write_private(self.output / 'terminal-dispatch.json', {
                'subtask_id': subtask_id, 'execution_id': execution_id,
                'stage': dispatch_stage, 'error_type': type(error).__name__,
                'tracked_window_id': self.window_id, 'focused_window_id': current_window.get('id'),
                'frontmost_bundle_id': current_app.get('bundle_id'),
                'detail': str(error) if isinstance(error, (AgentError, Cancelled)) else None})
            raise
        self.active_execution_id = execution_id
        self.status = CommandStatus.PENDING
        started = time.time()
        started_at = time.monotonic()
        end = started_at + timeout
        record = {'subtask_id': subtask_id, 'execution_id': execution_id,
                  'command': command, 'cwd': str(cwd), 'marker': marker,
                  'status': self.status.value, 'output_path': str(outputfile),
                  'shell_function': not persist_directory,
                  'observations': [], 'vision': []}
        self.records.append(record)
        category = self._category(command_id)
        timing = self.config.execution_timing if self.config else None
        interval = (timing.network_poll_interval_seconds if category == 'network' else
                    timing.build_poll_interval_seconds if category == 'build' else
                    timing.local_task_delay_seconds) if timing else self.parameters.polling_interval
        last_output = ''
        last_output_size = 0
        last_progress = started_at
        last_notice = started_at
        stall_analyzed = False
        missing_process_polls = 0
        last_observation = None
        def settle_terminal():
            # The command runs as a function in the persistent zsh. Its exit
            # file is the final function action; the shell itself stays open.
            self.guard.wait(.2)
        try:
            # A new PID file proves that Terminal started this invocation. A
            # status file also qualifies for very short commands that finish
            # before the first poll. Neither file can belong to a prior step.
            if self.config is None or self.config.execution.require_start_confirmation:
                while time.monotonic() < end:
                    self.guard.check()
                    if pidfile.exists() or statusfile.exists():
                        self.status = CommandStatus.RUNNING
                        record['start_confirmed'] = True
                        record['started_at'] = time.time()
                        break
                    self.guard.wait(min(.2, max(.01, end - time.monotonic())))
                if not record.get('start_confirmed'):
                    self.status = CommandStatus.TIMED_OUT
                    diagnostic = None if self.cli_output_only else self._observe_current(record)
                    if diagnostic is not None and self.config and self.config.vision.analyze_on_unknown_state:
                        self._vision(diagnostic, 'dispatch_unconfirmed', execution_id + ':dispatch', record)
                    raise AgentError('Terminal command dispatch was not confirmed before timeout')
            else:
                self.status = CommandStatus.RUNNING
                record['start_confirmed'] = False
            if category == 'local' and timing and timing.local_task_delay_seconds:
                self.guard.wait(min(timing.local_task_delay_seconds, max(.01, end - time.monotonic())))
            while time.monotonic() < end:
                self.guard.check()
                self._drain_vision(record)
                if not self.cli_output_only and not persist_directory and pidfile.exists() and not statusfile.exists():
                    try:
                        shell_pid = int(pidfile.read_text().strip())
                        probe = subprocess.run(['/usr/bin/pgrep', '-P', str(shell_pid)],
                            capture_output=True, text=True, timeout=2)
                        record['process_alive'] = probe.returncode == 0 and bool(probe.stdout.strip())
                        missing_process_polls = 0 if record['process_alive'] else missing_process_polls + 1
                    except (OSError, ValueError, subprocess.TimeoutExpired):
                        record['process_alive'] = False
                        missing_process_polls += 1
                    if (not self.cli_output_only and missing_process_polls == 2 and self.config
                            and self.config.vision.analyze_on_unknown_state):
                        lost_observation = self._observe_current(record)
                        if lost_observation is not None:
                            self._vision(lost_observation, 'process_missing', execution_id + ':process_missing', record,
                                background=True)
                try:
                    with outputfile.open('rb') as stream:
                        stream.seek(0, os.SEEK_END)
                        output_size = stream.tell()
                        stream.seek(max(0, output_size - 12000))
                        current_output = stream.read().decode('utf-8', errors='replace')
                except FileNotFoundError:
                    current_output = ''
                    output_size = 0
                if output_size != last_output_size or current_output != last_output:
                    last_output = current_output
                    last_output_size = output_size
                    last_progress = time.monotonic()
                    record['output_tail'] = current_output[-2000:]
                    record['output_changed_at'] = time.time()
                if statusfile.exists() and statusfile.stat().st_mtime > started + timeout:
                    break
                if statusfile.exists():
                    raw = statusfile.read_text().strip()
                    if not re.fullmatch(r'\d{1,3}', raw):
                        raise AgentError('Terminal command returned an invalid exit status')
                    code = int(raw)
                    record.update(exit_code=code, result_source='terminal_exit_file')
                    self.status = CommandStatus.SUCCEEDED if code == 0 else CommandStatus.FAILED
                    reason = ('network_completion' if code == 0 and category == 'network' else
                              'command_error' if code else None)
                    if reason and not self.cli_output_only and self.config and getattr(self.config.vision,
                            'analyze_on_network_completion' if code == 0 else 'analyze_on_error'):
                        last_observation = self._observe_current(record)
                        if last_observation is not None:
                            self._vision(last_observation, reason, execution_id + ':' + reason, record)
                    if code:
                        raise AgentError('Terminal command failed with exit code ' + str(code))
                    settle_terminal()
                    return {'verified': True, 'exit_code': 0, 'execution_id': execution_id,
                            'subtask_id': subtask_id, 'marker': marker}
                lower_output = current_output.casefold()
                if any(token in lower_output for token in ('password:', 'username for',
                        'enter passphrase', 'authentication required')):
                    self.status = CommandStatus.WAITING_FOR_USER
                    if not self.cli_output_only and self.config and self.config.vision.analyze_on_error:
                        last_observation = self._observe_current(record)
                        if last_observation is not None:
                            self._vision(last_observation, 'authentication', execution_id + ':auth', record)
                    raise AgentError('Terminal requires authentication; no credentials will be entered')
                if (not self.cli_output_only and category == 'network' and self.config and not stall_analyzed and
                        self.config.vision.analyze_on_unknown_state and
                        time.monotonic() - last_progress >= self.config.vision.network_stall_analysis_seconds):
                    last_observation = self._observe_current(record)
                    if last_observation is not None:
                        self._vision(last_observation, 'network_stall', execution_id + ':stall', record,
                            background=True)
                    stall_analyzed = True
                if time.monotonic() - last_notice >= 15:
                    print(f'{subtask_id}: running {int(time.monotonic() - started_at)}s; '
                          f'output {output_size} bytes; process {"alive" if record.get("process_alive") else "unknown"}',
                          flush=True)
                    last_notice = time.monotonic()
                unchanged_for = time.monotonic() - last_progress
                if self.cli_output_only:
                    delay = .5
                elif timing and timing.adaptive_polling and category != 'local':
                    delay = min(timing.max_poll_interval_seconds,
                                interval * (2 ** min(int(unchanged_for // (3 * interval)), 4)))
                else:
                    delay = interval
                remaining = end - time.monotonic()
                if remaining > 0:
                    self.guard.wait(min(delay, remaining))
            # A vision call may have occupied the last part of the command
            # budget. The result file remains authoritative even then.
            if statusfile.exists() and statusfile.stat().st_mtime <= started + timeout:
                raw = statusfile.read_text().strip()
                if re.fullmatch(r'\d{1,3}', raw):
                    code = int(raw)
                    record.update(exit_code=code, result_source='terminal_exit_file')
                    self.status = CommandStatus.SUCCEEDED if code == 0 else CommandStatus.FAILED
                    if code:
                        raise AgentError('Terminal command failed with exit code ' + str(code))
                    settle_terminal()
                    return {'verified': True, 'exit_code': 0, 'execution_id': execution_id,
                            'subtask_id': subtask_id, 'marker': marker}
            self.status = CommandStatus.TIMED_OUT
            if not self.cli_output_only and self.config and self.config.vision.analyze_on_timeout:
                last_observation = self._observe_current(record)
                if last_observation is not None:
                    self._vision(last_observation, 'timeout', execution_id + ':timeout', record)
            # A command can finish while a bounded vision request is running.
            # Keep its real exit code and output in the report, but never treat
            # completion after the deadline as a successful in-time result.
            if statusfile.exists():
                raw = statusfile.read_text().strip()
                if re.fullmatch(r'\d{1,3}', raw):
                    code = int(raw)
                    record.update(exit_code=code, result_source='terminal_exit_file',
                                  completed_after_timeout=True)
                    with outputfile.open('rb') as stream:
                        stream.seek(0, os.SEEK_END)
                        stream.seek(max(0, stream.tell() - 2000))
                        record['output_tail'] = stream.read().decode('utf-8', errors='replace')
                    if code:
                        self.status = CommandStatus.FAILED
                        raise AgentError('Terminal command returned exit code ' + str(code) + ' after its timeout')
            raise AgentError('Terminal command did not return an exit result before timeout')
        except BaseException as error:
            record['stop_reason'] = type(error).__name__
            if isinstance(error, (AgentError, Cancelled)):
                record['stop_detail'] = str(error)
            # Only a separately identified script process group can be stopped.
            # The persistent interactive shell is never a termination target.
            if not persist_directory and not record['shell_function']:
                try:
                    pid = int(pidfile.read_text().strip())
                    details = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'command='],
                        capture_output=True, text=True, timeout=3)
                    if marker in details.stdout and os.getpgid(pid) == pid:
                        os.killpg(pid, signal.SIGTERM)
                        record['termination_requested'] = True
                    else:
                        record['termination_requested'] = False
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    record['termination_requested'] = False
            if self.status in (CommandStatus.PENDING, CommandStatus.RUNNING):
                self.status = CommandStatus.CANCELLED
            raise
        finally:
            self._drain_vision(record)
            record.update(status=self.status.value, duration=time.time() - started)
            from ..sessions import write_private
            write_private(self.output / 'terminal.json', self.records)
            if self.active_execution_id == execution_id:
                self.active_execution_id = None

    def _observe_current(self, record):
        """Capture only the active command's window; vision errors are advisory."""
        if record['execution_id'] != self.active_execution_id:
            return None
        try:
            observation = self.observe(subtask_id=record['subtask_id'], execution_id=record['execution_id'])
            record['observations'].append({'observation_id': observation.observation_id,
                'execution_id': record['execution_id'], 'subtask_id': record['subtask_id'],
                'timestamp': observation.timestamp, 'warnings': observation.warnings})
            return observation
        except (Cancelled, KeyboardInterrupt):
            raise
        except Exception as error:
            record.setdefault('observation_errors', []).append(type(error).__name__)
            return None
