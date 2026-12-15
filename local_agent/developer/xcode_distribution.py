"""Xcode Organizer distribution through fixed, verified visual transitions."""
import base64
import json
from io import BytesIO
from typing import Literal

from pydantic import Field, ValidationError

from ..coordinates import CoordinateMapper
from ..errors import AgentError, Cancelled, DeadlineExceeded, SafetyViolation
from ..models import Model, Rect


METHODS_PROMPT = ('Look at the frontmost sheet titled "Select a method for distribution:". '
                  'It shows App Store Connect, TestFlight Internal Only, Release Testing, Enterprise, '
                  'Debugging and Custom, with Cancel and Distribute below. Ignore Archives behind it.')
ARCHIVES_PROMPT = 'Recognize the Organizer Archives page by its archive list and Distribute App button. Column names and sidebar layout vary across Xcode versions. No targets or archive metadata are requested yet.'


class View(Model):
    screen_state: Literal['archives', 'methods', 'distribution', 'ipa_review', 'export_destination', 'export_summary', 'unknown']
    expected_screen_detected: bool
    target_elements: list[str]
    bounding_boxes: dict[str, Rect]
    selected_state: Literal['first_archive', 'release_testing', 'other', 'none']
    progress_state: Literal['processing', 'completed', 'failed', 'interaction', 'unknown', 'idle']
    error_message: str
    confidence: float = Field(ge=0, le=1)
    archive_metadata: dict[str, str]


class Distribution:
    def __init__(self, build):
        self.build = build
        self.settings = build.parameters.xcode_distribution
        self.computer = build.agent.executor.computer
        self.client = None
        self.last_observation = "awaiting focused Xcode window"

    @property
    def guard(self):
        return self.build.context.guard

    def window(self):
        app = self.computer.applications.get_frontmost_application() or {}
        window = self.computer.screen.get_active_window() or {}
        if app.get('bundle_id') == 'com.apple.dt.Xcode' and window.get('pid') == app.get('pid') and window.get('id') and window.get('bounds'):
            return window

    def observe(self, prompt, target=None):
        window = self.window()
        if not window:
            self.last_observation = "no uniquely identified focused Xcode window"
            return None
        bounds = Rect(**{k.lower(): v for k, v in window['bounds'].items()})
        methods = prompt == METHODS_PROMPT or target in ('release_testing', 'distribute')
        if methods:
            sheet = self.computer.accessibility.focused_sheet_frame(window)
            if sheet is not None:
                bounds = sheet
        shot = self.build.agent.observer.observe(region=bounds, enable_ocr=False, enable_accessibility=False)
        self.last_observation = "Xcode window changed during capture"
        if shot.active_window != window or shot.bounds != bounds or self.window() != window:
            return None
        if self.client is None:
            from ..optional.ollama import OllamaClient
            from ..safety import OfflinePolicy
            config = self.build.config
            if config.vision.provider != 'ollama':
                raise AgentError('Configure local Ollama vision for Xcode distribution')
            settings = config.local_ai.model_copy(update={'model': config.vision.model,
                'timeout': max(config.vision.inference_timeout_seconds, self.settings.ui_timeout)})
            self.client = OllamaClient(settings, OfflinePolicy(config.network))
        image = shot.image.copy()
        recognition_only = prompt in (ARCHIVES_PROMPT, METHODS_PROMPT)
        archive_control = target in ('first_archive', 'distribute_app')
        method_control = target in ('release_testing', 'distribute')
        compact = recognition_only or archive_control or method_control
        image.thumbnail((960, 960) if compact else (1440, 1440))
        schema = View.model_json_schema()
        if target:
            schema['properties']['target_elements'] = {'type': 'array', 'maxItems': 1,
                                                      'items': {'const': target}}
            schema['properties']['bounding_boxes'] = {
                'type': 'object', 'properties': {target: {'$ref': '#/$defs/Rect'}},
                'additionalProperties': False}
        if recognition_only:
            # This observation authorizes no click. Ask for just the visible page
            # classification; later observations verify selection and coordinates.
            schema = {'type': 'object', 'properties': {'page': {'type': 'string',
                      'enum': ['methods' if methods else 'archives', 'other', 'uncertain']}}, 'required': ['page'],
                      'additionalProperties': False}

        if archive_control:
            schema = {'type': 'object', 'properties': {'visible': {'type': 'boolean'}},
                      'required': ['visible'], 'additionalProperties': False}

        if method_control:
            schema = {'type': 'object', 'additionalProperties': False,
                      'properties': {'confidence': {'type': 'number', 'minimum': 0, 'maximum': 1},
                                     'selection': {'enum': ['release_testing', 'other', 'unknown']},
                                     'box': {'type': 'array', 'maxItems': 4,
                                             'items': {'type': 'number', 'minimum': 0, 'maximum': 1}}},
                      'required': ['selection', 'box', 'confidence']}

        if target in ('release_testing', 'distribute'):
            schema = {'type': 'object', 'properties': {'ready': {'type': 'boolean'}},
                      'required': ['ready'], 'additionalProperties': False}

        buffer = BytesIO()
        image.convert('RGB').save(buffer, format='JPEG', quality=88)
        instruction = ('Inspect only this Xcode Organizer window. ' + prompt +
            ' Report only clearly visible enabled targets. Use normalized x,y,width,height bounding boxes. '
            'Transcribe selected archive details only when visible: bundle_id, version, build, created '
            '(local YYYY-MM-DD HH:MM, 24 hour clock). Never infer hidden values. '
            'Report signing errors, login prompts or unexpected interaction via progress_state. '
            'Use idle for a normal archive list, an empty error_message when no error is visible, and empty maps for unrequested details.')
        if target:
            instruction += (f' Use exactly "{target}" in target_elements and as the bounding_boxes key. '
                            'Report empty targets and boxes if obscured or ambiguous. '
                            'Coordinates are fractions of this image, from 0 to 1, measured from the top left.')
        if recognition_only:
            instruction = ('Classify the visible Xcode window. Return archives only if the archive list '
                           'and Distribute App control are both clearly visible without a covering dialog. '
                           'Return other for another screen or uncertain when unclear.')
        if methods:
            if recognition_only:
                instruction = METHODS_PROMPT + ' Return methods if this sheet is visible, otherwise other or uncertain.'
            else:
                label = 'Release Testing option' if target == 'release_testing' else 'Distribute button'
                instruction = (METHODS_PROMPT + f' Locate the enabled {label}. Return box as '
                               '[left,top,width,height], fractions of the supplied image. Return [] if '
                               'the sheet or target is unclear. Report the highlighted method as selection: '
                               'release_testing, other, or unknown. Always locate the Release Testing option when requested, even if selected. Report confidence from 0 to 1. Do not infer selection from the requested target.')
        if target in ('release_testing', 'distribute'):
            instruction = (METHODS_PROMPT +
                (' Return ready=true only if the Release Testing option is clearly visible and clickable.'
                 if target == 'release_testing' else
                 ' Return ready=true only if Release Testing is visibly selected and the Distribute button is enabled.'))

        if archive_control:
            condition = ('the first archive row is named Runner' if target == 'first_archive' else
                         'the first Runner row is visibly selected and Distribute App is enabled')
            instruction = f'Inspect the Xcode Archives window. Return visible=true only if {condition} and no dialog covers it.'
        self.last_observation = 'waiting for local vision model'
        self.client.ensure_model(self.guard)
        self.last_observation = 'waiting for Ollama screenshot inference' + (f' for {target}' if target else '')
        response = self.client.request('/api/chat', {'model': self.client.settings.model, 'think': False,
            'stream': False, 'format': schema, 'options': {'temperature': 0, 'num_ctx': 4096, 'num_predict': 96 if compact else 768},
            'messages': [{'role': 'user', 'content': instruction,
                          'images': [base64.b64encode(buffer.getvalue()).decode()]},
                         {'role': 'assistant', 'content': '{'}]}, self.guard)
        content = response['message']['content']
        if target in ('release_testing', 'distribute'):
            if json.loads(content) != {'ready': True} or self.window() != window:
                self.last_observation = 'Release Testing selection and enabled Distribute button not visually confirmed'
                return None
            return target, window, CoordinateMapper(bounds, image.width, image.height)
        if method_control:
            answer = json.loads(content)
            selection = answer.get('selection') if isinstance(answer, dict) else None
            box = answer.get('box') if isinstance(answer, dict) else None
            confidence = answer.get('confidence') if isinstance(answer, dict) else None
            if self.window() != window:
                self.last_observation = 'Focused window changed during method observation'
                return None
            if type(confidence) not in (int, float) or not .9 <= confidence <= 1:
                self.last_observation = f'Insufficient confidence for {target}: {confidence}'
                return None
            if selection not in ('release_testing', 'other', 'unknown') or (target == 'distribute' and selection != 'release_testing'):
                self.last_observation = f'Release Testing selection unverified: {selection}'
                return None
            if (not isinstance(box, list) or len(box) != 4 or
                    not all(type(v) in (int, float) and 0 <= v <= 1 for v in box) or
                    min(box[2:]) <= 0 or box[0] + box[2] > 1 or box[1] + box[3] > 1):
                self.last_observation = f'Invalid or missing bounding box for {target}'
                return None
            frame = Rect(x=box[0], y=box[1], width=box[2], height=box[3])
            view = View(screen_state='methods', expected_screen_detected=True, target_elements=[target],
                        bounding_boxes={target: frame}, selected_state=selection if selection != 'unknown' else 'none',
                        progress_state='idle', error_message='', confidence=confidence, archive_metadata={})
            return view, window, CoordinateMapper(bounds, image.width, image.height)
        if archive_control:
            answer = json.loads(content)
            if not isinstance(answer, dict) or answer.get('visible') is not True or self.window() != window:
                self.last_observation = f'Organizer did not visually confirm {target}'
                return None
            return target, window, CoordinateMapper(bounds, image.width, image.height)
        if recognition_only:
            classification = json.loads(content)
            page = 'methods' if methods else 'archives'
            if classification != {'page': page} or self.window() != window:
                self.last_observation = f'{page} not confirmed in foreground'
                return None
            return page, window, None
        view = View.model_validate_json(content, strict=True)
        if self.window() != window:
            return None
        if view.error_message or view.progress_state in ('failed', 'interaction'):
            raise AgentError('Xcode distribution reported an error or requires user interaction')
        self.last_observation = f'{view.screen_state}, detected={view.expected_screen_detected}, confidence={view.confidence:.2f}'
        if view.confidence >= .9 and view.expected_screen_detected:
            return view, window, CoordinateMapper(bounds, image.width, image.height)

    def read(self, prompt, target=None):
        try:
            return self.observe(prompt, target)
        except (Cancelled, DeadlineExceeded, SafetyViolation):
            raise
        except (OSError, KeyError, ValidationError, json.JSONDecodeError) as error:
            self.last_observation = f"{type(error).__name__}: {self.last_observation}"
            return None

    def ui(self, state, prompt, selected=None, target=None):
        try:
            return self.wait_for_view(state, prompt, selected, target)
        except DeadlineExceeded as error:
            raise AgentError(f'Xcode did not verify {state} before the deadline: {self.last_observation}') from error

    def wait_for_view(self, state, prompt, selected, target):
        raised = False
        while True:
            self.guard.check()
            if state == 'archives' and not raised and not self.window():
                raised = self.computer.applications.focus_application_window('com.apple.dt.Xcode', 'Organizer')
            result = self.read(prompt, target)
            if target in ('first_archive', 'distribute_app', 'release_testing', 'distribute') and result and result[0] == target:
                return result
            if prompt in (ARCHIVES_PROMPT, METHODS_PROMPT) and result and result[0] == state:
                return result
            if result and result[0].screen_state == state and (not selected or result[0].selected_state == selected):
                if not target or self.valid_target(result[0], target):
                    return result
                self.last_observation = f'{state} visible but {target} lacks one valid normalized bounding box'
            self.guard.wait(self.settings.ui_poll_interval)

    @staticmethod
    def valid_target(view, name):
        box = view.bounding_boxes.get(name)
        return (view.target_elements.count(name) == 1 and box is not None and
                min(box.x, box.y) >= 0 and box.x + box.width <= 1 and box.y + box.height <= 1)

    def click(self, result, name):
        view, window, mapper = result
        if name == 'first_archive' and view == name:
            point = self.computer.accessibility.first_archive_cell(window).center
        elif name == 'release_testing' and view == name:
            point = self.computer.accessibility.distribution_method_option(window, 'Release Testing').center
        elif name == 'distribute' and view == name:
            point = self.computer.accessibility.distribute_app_button(window, label='Distribute').center
        elif name == 'distribute_app' and view == name:
            self.computer.accessibility.first_archive_cell(window, require_selected=True)
            point = self.computer.accessibility.distribute_app_button(window).center
        else:
            if not self.valid_target(view, name):
                raise AgentError('Missing or ambiguous Xcode target: ' + name)
            box = view.bounding_boxes[name]
            point = mapper.normalized_to_desktop(box.center.x, box.center.y)
        if not mapper.bounds.contains(point.x, point.y):
            raise AgentError('Xcode target is outside the focused window')
        self.guard.check()
        if self.window() != window:
            raise AgentError('Xcode window changed before click')
        self.computer.mouse.click(point.x, point.y)

    def open_xcode_archive(self):
        b = self.build
        current = b.parameters.build_ipa.status
        if current and not (b.metadata.get('build_verified') and b.started_build):
            raise AgentError('A successful current IPA build is required')
        archive, b.metadata['distribution_identity'] = b.files.verify_xcode_archive(b.started_build if current else None)
        self.computer.applications.open_archive(archive)
        self.ui('archives', ARCHIVES_PROMPT)
        return {'verified': True}

    def select_archive_and_distribute(self):
        result = self.ui('archives', 'Locate the first archive data row directly below the column headers. Report first_archive only if its Name is Runner.', target='first_archive')
        self.click(result, 'first_archive')
        self.click(('distribute_app', result[1], result[2]), 'distribute_app')
        return {'verified': True}

    def select_release_testing(self):
        self.guard.wait(1.0)
        window = self.window()
        if not window:
            raise AgentError('Xcode method sheet is not focused')
        option = self.computer.accessibility.distribution_method_option(window, 'Release Testing').center
        distribute = self.computer.accessibility.distribute_app_button(
            window, label='Distribute', require_enabled=False).center
        displays = self.computer.screen.get_displays()
        if not all(any(display.bounds.contains(point.x, point.y) for display in displays)
                   for point in (option, distribute)):
            raise AgentError('Xcode distribution controls are outside the active displays')
        if self.window() != window:
            raise AgentError('Xcode method sheet changed before Release Testing click')
        self.computer.mouse.click(option.x, option.y)
        self.guard.wait(.25)
        enabled_distribute = self.computer.accessibility.distribute_app_button(window, label='Distribute').center
        if not any(display.bounds.contains(enabled_distribute.x, enabled_distribute.y) for display in displays):
            raise AgentError('Enabled Distribute button is outside the active displays')
        # Durable marker prevents replay after a lost click result.
        try:
            (self.build.storage / 'distribution-attempted').touch(exist_ok=False)
        except FileExistsError:
            raise AgentError('Distribution was already attempted in this session') from None
        if self.window() != window:
            raise AgentError('Xcode method sheet changed before Distribute click')
        self.computer.mouse.click(enabled_distribute.x, enabled_distribute.y)
        return {'verified': True}

    def monitor_distribution_progress(self):
        next_check_delay = self.settings.distribution_poll_interval
        while True:
            self.guard.wait(next_check_delay)
            next_check_delay = 10
            result = self.read(
                'Classify the current Xcode distribution screen. The sheet titled "Review <app>.ipa content" '
                'with Runner.app, a summary, and an Export button is screen_state ipa_review and '
                'progress_state completed. Preparing, locating signing assets, and visible progress indicators '
                'are screen_state distribution and progress_state processing. Report errors and login requests.')
            if result:
                view = result[0]
                if view.screen_state == 'ipa_review':
                    return {'verified': True, 'screen_state': 'ipa_review'}
                if view.progress_state == 'completed' and view.screen_state in ('export_destination', 'export_summary'):
                    return {'verified': True, 'screen_state': view.screen_state}
                if view.progress_state != 'processing' or view.screen_state != 'distribution':
                    raise AgentError('Unexpected Xcode distribution screen')

    def register(self, registry):
        for name in ('open_xcode_archive', 'select_archive_and_distribute', 'select_release_testing', 'monitor_distribution_progress'):
            timeout = self.settings.distribution_timeout if name == 'monitor_distribution_progress' else self.settings.ui_timeout
            registry.register('xcode.' + name, name.replace('_', ' '), timeout=timeout, output_type=dict,
                              risk='input', verification='structured_local_result')(getattr(self, name))
