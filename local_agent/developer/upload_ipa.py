"""Export an Xcode IPA, then authenticate in a dedicated Chrome window."""
import base64
import json
import time
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from PIL import ImageDraw
from pydantic import BaseModel, Field

from ..coordinates import CoordinateMapper
from ..errors import AgentError, SafetyViolation
from ..models import Rect
from ..optional.ollama import OllamaClient
from ..safety import OfflinePolicy


class Finding(BaseModel):
    state: str
    visible: bool
    enabled: bool
    box: list[float] = Field(default_factory=list)
    confidence: float = Field(ge=0, le=1)
    detail: str = ''


class LoginFields(BaseModel):
    state: str
    visible: bool
    confidence: float = Field(ge=0, le=1)
    boxes: dict[str, list[float]]


class UploadIPA:
    actions = ('export_ipa_review', 'confirm_ipa_export', 'open_chrome',
               'navigate_internal_website', 'detect_login_interface', 'enter_login_credentials',
               'submit_website_login')

    def __init__(self, build):
        self.build = build
        self.settings = build.parameters.upload_ipa
        self.computer = build.agent.executor.computer
        self.vision = None
        self.chrome_window = None
        self.input_boxes = {}
        self.export_path = Path(self.settings.existing_ipa).expanduser() if self.settings.existing_ipa else None
        self.credentials_entered = False
        self.submitted = False

    @property
    def guard(self):
        return self.build.context.guard

    def model(self):
        if self.vision is None:
            config = self.build.config
            if config.vision.provider != 'ollama':
                raise AgentError('Local Ollama vision is required for IPA export and login')
            settings = config.local_ai.model_copy(update={'model': config.vision.model,
                'timeout': max(config.vision.inference_timeout_seconds, self.settings.ui_timeout)})
            self.vision = OllamaClient(settings, OfflinePolicy(config.network))
        return self.vision

    def active_window(self, application):
        app = self.computer.applications.get_frontmost_application() or {}
        window = self.computer.screen.get_active_window() or {}
        if app.get('name') != application or window.get('pid') != app.get('pid') or not window.get('id') or not window.get('bounds'):
            raise AgentError('Expected application window is not focused')
        raw = window['bounds']
        bounds = Rect(x=raw.get('X', raw.get('x')), y=raw.get('Y', raw.get('y')),
                      width=raw.get('Width', raw.get('width')), height=raw.get('Height', raw.get('height')))
        if application == 'Google Chrome' and window['id'] != self.chrome_window:
            raise AgentError('Dedicated Chrome window lost focus')
        return window, bounds

    def screenshot(self, application, mask=False):
        window, bounds = self.active_window(application)
        shot = self.build.agent.observer.observe(region=bounds, enable_ocr=False, enable_accessibility=False)
        if shot.active_window != window or self.computer.screen.get_active_window() != window:
            raise AgentError('Window changed during screenshot')
        image = shot.image.copy()
        if mask:
            mapper = CoordinateMapper(bounds, image.width, image.height)
            draw = ImageDraw.Draw(image)
            for box in self.input_boxes.values():
                a = mapper.desktop_to_pixels(box.x, box.y)
                b = mapper.desktop_to_pixels(box.x + box.width, box.y + box.height)
                draw.rectangle((a.x, a.y, b.x, b.y), fill='black')
        image.thumbnail((1200, 1200))
        return image, window, CoordinateMapper(bounds, image.width, image.height)

    def find(self, application, state, target, *, mask=False):
        image, window, mapper = self.screenshot(application, mask=mask)
        buffer = BytesIO()
        image.convert('RGB').save(buffer, format='JPEG', quality=75)
        model = self.model()
        model.ensure_model(self.guard)
        schema = Finding.model_json_schema()
        prompt = (f'Analyze the foreground {application} window. Identify state {state} and target {target}. '
                  'For review require the IPA content summary and enabled Export button. '
                  'For export dialog require Export As and current directory, and enabled Export button. '
                  'For MinIO login require Username, Password and Login. '
                  'For login success accept Object Browser with vtcpay-app even when GNU AGPL v3 License dialog covers it. '
                  'Use state security_warning for a browser certificate or safety warning, '
                  'and authentication_error for a rejected login. '
                  'Return box [left,top,width,height] normalized to this image for the target, or [] when uncertain. '
                  'Never infer invisible targets. Never return credential values.')
        if target == 'destination':
            prompt += (' Return detail as the current export folder name. The expected folder is ' +
                       Path(self.settings.export_directory).name + '.')
        if target == 'export_as':
            prompt += ' Return detail as the exact text currently shown in the Export As field.'
        if mask and target == 'login':
            prompt = ('Inspect this MinIO login page with the credential fields masked. '
                      'Locate only the enabled Login button. Return its normalized box. '
                      'Use state minio_login. Never infer credential values.')
        response = model.request('/api/chat', {'model': model.settings.model, 'stream': False, 'think': False,
            'format': schema, 'options': {'temperature': 0, 'num_ctx': 4096, 'num_predict': 130},
            'messages': [{'role': 'user', 'content': prompt,
                          'images': [base64.b64encode(buffer.getvalue()).decode()]},
                         {'role': 'assistant', 'content': '{'}]}, self.guard)
        try:
            result = Finding.model_validate_json(response['message']['content'])
        except (KeyError, ValueError) as error:
            raise AgentError('Local vision returned invalid Xcode or MinIO analysis') from error
        if self.computer.screen.get_active_window() != window:
            raise AgentError('Window changed after visual analysis')
        return result, mapper, window

    def locate(self, application, state, target, *, mask=False):
        end = time.monotonic() + self.settings.ui_timeout
        while time.monotonic() < end:
            self.guard.check()
            result, mapper, window = self.find(application, state, target, mask=mask)
            if result.state == 'security_warning':
                raise SafetyViolation('Browser security warning blocks internal website login')
            if result.state in ('authentication_error', 'invalid_credentials'):
                raise AgentError('Internal website rejected the login')
            if (result.state == state and result.visible and result.confidence >= .9 and
                    (result.enabled or target in ('page', 'destination', 'export_as'))):
                if target == 'destination' and result.detail != Path(self.settings.export_directory).name:
                    raise AgentError('Xcode export dialog shows a different destination folder')
                if target in ('page', 'destination'):
                    return None, window
                box = result.box
                if len(box) == 4 and all(type(v) in (int, float) and 0 <= v <= 1 for v in box) and box[2] > 0 and box[3] > 0 and box[0] + box[2] <= 1 and box[1] + box[3] <= 1:
                    point = mapper.normalized_to_desktop(box[0] + box[2]/2, box[1] + box[3]/2)
                    frame = Rect(x=mapper.bounds.x + box[0]*mapper.bounds.width,
                                 y=mapper.bounds.y + box[1]*mapper.bounds.height,
                                 width=box[2]*mapper.bounds.width, height=box[3]*mapper.bounds.height)
                    return (point, frame), window
            self.guard.wait(self.settings.ui_delay)
        raise AgentError(f'Could not verify {target} on {state} screen')

    def click(self, application, state, target, *, mask=False):
        location, window = self.locate(application, state, target, mask=mask)
        point, frame = location
        if self.active_window(application)[0] != window:
            raise AgentError('Window changed before click')
        self.computer.mouse.click(point.x, point.y)
        return frame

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
        directory = Path(self.settings.export_directory).expanduser().resolve(strict=True)
        if not directory.is_dir():
            raise AgentError('Configured IPA export directory is missing')
        window, _ = self.active_window('Xcode')
        self.computer.accessibility.focused_text_field_value(window)
        self.computer.keyboard.hotkey(['command', 'a'])
        self.computer.keyboard.type_text(self.build.parameters.bundle_display_name)
        if self.computer.accessibility.focused_text_field_value(window) != self.build.parameters.bundle_display_name:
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
        self.export_path = directory
        self.build.metadata['ipa_export_directory'] = str(directory)
        return {'verified': True}

    def open_chrome(self):
        if not self.export_path:
            raise AgentError('Verified exported IPA is required before Chrome')
        old = {window['id'] for window in self.computer.applications.list_application_windows('Google Chrome')}
        self.computer.keyboard.hotkey(self.settings.launcher_shortcut)
        self.computer.keyboard.type_text('Google Chrome')
        self.computer.keyboard.press_key('enter')
        end = time.monotonic() + self.settings.ui_timeout
        while time.monotonic() < end:
            self.guard.check()
            app = self.computer.applications.get_frontmost_application() or {}
            if app.get('name') == 'Google Chrome':
                break
            self.guard.wait(self.settings.ui_delay)
        else:
            raise AgentError('Google Chrome did not become active')
        self.computer.keyboard.hotkey(self.settings.new_window_shortcut)
        while time.monotonic() < end:
            self.guard.check()
            window = self.computer.screen.get_active_window() or {}
            if window.get('id') and window['id'] not in old:
                self.chrome_window = window['id']
                return {'verified': True}
            self.guard.wait(self.settings.ui_delay)
        raise AgentError('Dedicated Chrome window did not open')

    def origin(self):
        document = self.active_window('Google Chrome')[0].get('document') or ''
        if not urlsplit(document).hostname:
            document = self.computer.applications.chrome_front_url()
        self.active_window('Google Chrome')
        expected = urlsplit(self.settings.website_url)
        actual = urlsplit(document)
        if (actual.scheme, actual.hostname, actual.port) != (expected.scheme, expected.hostname, expected.port):
            raise AgentError('Chrome is not displaying the authorized internal website')

    def navigate_internal_website(self):
        self.active_window('Google Chrome')
        self.computer.keyboard.hotkey(['command', 'l'])
        self.computer.keyboard.type_text(self.settings.website_url)
        self.computer.keyboard.press_key('enter')
        self.guard.wait(self.settings.ui_delay)
        return {'verified': True}

    def detect_login_interface(self):
        for attempt in range(self.settings.navigation_retry_limit + 1):
            try:
                self.origin()
                image, window, mapper = self.screenshot('Google Chrome')
                buffer = BytesIO()
                image.convert('RGB').save(buffer, format='JPEG', quality=75)
                model = self.model()
                model.ensure_model(self.guard)
                response = model.request('/api/chat', {'model': model.settings.model, 'stream': False,
                    'think': False, 'format': LoginFields.model_json_schema(),
                    'options': {'temperature': 0, 'num_ctx': 4096, 'num_predict': 160},
                    'messages': [{'role': 'user', 'content':
                                  'Identify the MinIO Object Store login page. Set state to login, loading, '
                                  'security_warning, or authentication_error. Return visible and normalized '
                                  'bounding boxes for username, password, and login. Use keys username, password, login. '
                                  'Return empty boxes if unavailable. Never transcribe credentials.',
                                  'images': [base64.b64encode(buffer.getvalue()).decode()]},
                                 {'role': 'assistant', 'content': '{'}]}, self.guard)
                fields = LoginFields.model_validate_json(response['message']['content'])
                if fields.state in ('security_warning', 'authentication_error'):
                    raise SafetyViolation('Internal website shows a security or authentication error')
                if not fields.visible or fields.confidence < .9 or self.active_window('Google Chrome')[0] != window:
                    raise AgentError('MinIO login interface was not verified')
                for name in ('username', 'password', 'login'):
                    box = fields.boxes.get(name, [])
                    if (len(box) != 4 or any(type(value) not in (int, float) or not 0 <= value <= 1 for value in box)
                            or min(box[2:]) <= 0 or box[0] + box[2] > 1 or box[1] + box[3] > 1):
                        raise AgentError('MinIO login field location is missing or invalid')
                    self.input_boxes[name] = Rect(x=mapper.bounds.x + box[0]*mapper.bounds.width,
                        y=mapper.bounds.y + box[1]*mapper.bounds.height,
                        width=box[2]*mapper.bounds.width, height=box[3]*mapper.bounds.height)
                return {'verified': True}
            except AgentError:
                if attempt >= self.settings.navigation_retry_limit:
                    raise
                self.navigate_internal_website()
        raise AgentError('MinIO login interface unavailable')

    def enter_login_credentials(self):
        self.origin()
        user, password = self.build.upload_credentials or (None, None)
        if not user or not password:
            raise AgentError('Configured MinIO credential environment variables are unset')
        for name, value in (('username', user), ('password', password)):
            frame = self.input_boxes.get(name)
            if frame is None:
                raise AgentError('Login field location is missing')
            point = frame.center
            self.active_window('Google Chrome')
            self.computer.mouse.click(point.x, point.y)
            self.computer.keyboard.hotkey(['command', 'a'])
            self.computer.keyboard.type_text(value)
        self.credentials_entered = True
        return {'verified': True}

    def submit_website_login(self):
        if not self.credentials_entered or self.submitted:
            raise AgentError('Login submission is unavailable')
        self.origin()
        frame = self.locate('Google Chrome', 'minio_login', 'login', mask=True)[0][1]
        self.active_window('Google Chrome')
        self.computer.mouse.click(frame.center.x, frame.center.y)
        self.submitted = True
        self.guard.wait(self.settings.ui_delay)
        self.origin()
        self.locate('Google Chrome', 'minio_browser', 'page', mask=True)
        return {'verified': True, 'login_status': 'LOGIN_SUCCESS'}

    def register(self, registry):
        for name in self.actions:
            registry.register('upload.' + name, name.replace('_', ' '), risk='input', timeout=self.settings.ui_timeout,
                              output_type=dict, verification='structured_local_result')(getattr(self, name))
