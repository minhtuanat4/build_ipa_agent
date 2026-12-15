"""Export an Xcode IPA, then authenticate in a dedicated Chrome window."""
import base64
import json
import re
import shutil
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


class UploadIPA:
    actions = ('export_ipa_review', 'confirm_ipa_export', 'open_chrome',
               'navigate_internal_website', 'detect_login_interface', 'enter_login_credentials',
               'submit_website_login', 'acknowledge_minio_license', 'open_minio_upload_menu',
               'choose_minio_upload_file', 'select_ipa_in_chooser')

    def __init__(self, build):
        self.build = build
        self.settings = build.parameters.upload_ipa
        self.computer = build.agent.executor.computer
        self.vision = None
        self.chrome_window = None
        self.input_boxes = {}
        self.export_path = None
        self.credentials_entered = False
        self.submitted = False
        self.upload_button_frame = None
        self.chooser_open = False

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

    def open_chrome(self):
        if not self.settings.export_directory or not self.build.parameters.bundle_display_name:
            raise AgentError('Configure upload_ipa.export_directory and bundle_display_name before Chrome')
        directory = Path(self.settings.export_directory).expanduser()
        if not directory.is_dir() or directory.is_symlink():
            raise AgentError('Configured IPA export directory is missing or invalid')
        directory = directory.resolve()
        name = self.build.parameters.bundle_display_name
        if Path(name).name != name:
            raise AgentError('bundle_display_name is not a valid export folder name')
        exported = directory / name
        if not exported.exists() or exported.is_symlink():
            raise AgentError('Exported IPA folder was not found before Chrome: ' + str(exported))
        self.export_path = exported
        old = {window['id'] for window in self.computer.applications.list_application_windows('Google Chrome')}
        self.computer.applications.open_application('Google Chrome')
        end = time.monotonic() + min(15, self.settings.ui_timeout)
        while time.monotonic() < end:
            self.guard.check()
            app = self.computer.applications.get_frontmost_application() or {}
            if app.get('name') == 'Google Chrome':
                break
            if self.computer.applications.get_application_info('Google Chrome'):
                self.computer.applications.activate_application('Google Chrome')
            self.guard.wait(.25)
        else:
            raise AgentError('Google Chrome did not become active')
        self.computer.keyboard.command_new_window()
        end = time.monotonic() + min(15, self.settings.ui_timeout)
        while time.monotonic() < end:
            self.guard.check()
            app = self.computer.applications.get_frontmost_application() or {}
            window = self.computer.screen.get_active_window() or {}
            if app.get('name') == 'Google Chrome' and window.get('id') and window['id'] not in old:
                self.chrome_window = window['id']
                return {'verified': True}
            self.guard.wait(.25)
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
        self.origin()
        window, bounds = self.active_window('Google Chrome')
        try:
            controls = self.computer.accessibility.browser_login_controls(window)
        except AgentError:
            shot = self.build.agent.observer.observe(region=bounds, enable_ocr=False, enable_accessibility=False)
            if shot.active_window != window or self.active_window('Google Chrome')[0] != window:
                raise AgentError('Chrome window changed during login detection')
            results = self.build.agent.observer.ocr.recognize_text(shot.image)
            mapper = CoordinateMapper(bounds, shot.image.width, shot.image.height)
            words = {'username': [], 'password': [], 'login': []}
            for result in results:
                name = result.text.strip().casefold()
                if name in words and result.confidence >= .4:
                    words[name].append(mapper.box_to_desktop(result.bounding_box))
            if any(len(frames) != 1 for frames in words.values()):
                found = ', '.join(f'{name}={len(frames)}' for name, frames in words.items())
                raise AgentError('MinIO login text could not be uniquely located: ' + found)
            controls = {name: frames[0] for name, frames in words.items()}
        user, password, login = (controls[name].center for name in ('username', 'password', 'login'))
        if not (user.y < password.y < login.y and login.y - user.y < bounds.height * .25 and
                abs(user.x - password.x) < bounds.width * .12 and
                abs(password.x - login.x) < bounds.width * .12):
            raise AgentError('MinIO login control positions do not match the expected form layout')
        if self.active_window('Google Chrome')[0] != window:
            raise AgentError('Chrome window changed before login control verification')
        displays = self.computer.screen.get_displays()
        if not all(any(display.bounds.contains(frame.center.x, frame.center.y) for display in displays)
                   for frame in controls.values()):
            raise AgentError('MinIO login control is outside the active displays')
        self.input_boxes = controls
        return {'verified': True}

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
            self.computer.mouse.move_mouse(point.x, point.y)
            self.computer.mouse.click(point.x, point.y)
            self.computer.keyboard.hotkey(['command', 'a'])
            self.computer.keyboard.type_text(value)
        self.credentials_entered = True
        return {'verified': True}

    def submit_website_login(self):
        if not self.credentials_entered or self.submitted:
            raise AgentError('Login submission is unavailable')
        self.origin()
        frame = self.input_boxes.get('login')
        if frame is None:
            raise AgentError('Login button location is missing')
        self.active_window('Google Chrome')
        self.computer.mouse.move_mouse(frame.center.x, frame.center.y)
        self.computer.mouse.click(frame.center.x, frame.center.y)
        self.submitted = True
        self.guard.wait(1)
        return {'verified': True}

    def _click_minio_text(self, label, required_text=(), top_right=False, timeout=8):
        self.origin()
        end = time.monotonic() + min(timeout, self.settings.ui_timeout)
        last_seen = 'no matching control'
        while time.monotonic() < end:
            self.guard.check()
            window, bounds = self.active_window('Google Chrome')
            if top_right:
                elements = self.computer.accessibility.inspect_elements()
                for role in ('AXMenuItem', 'AXButton', 'AXStaticText'):
                    controls = [element for element in elements
                                if element.element_type == role and
                                any(str(value or '').strip().casefold() == label.casefold()
                                    for value in (element.label, element.description, element.value)) and
                                bounds.contains(element.center.x, element.center.y) and
                                element.center.x > bounds.x + bounds.width * .65 and
                                element.center.y < bounds.y + bounds.height * .5]
                    if len(controls) == 1 and self.active_window('Google Chrome')[0] == window:
                        point = controls[0].center
                        self.computer.mouse.move_mouse(point.x, point.y)
                        self.computer.mouse.click(point.x, point.y)
                        return controls[0].bounding_box
            shot = self.build.agent.observer.observe(region=bounds, enable_ocr=False, enable_accessibility=False)
            if shot.active_window != window or self.active_window('Google Chrome')[0] != window:
                raise AgentError('Chrome window changed during MinIO control detection')
            results = self.build.agent.observer.ocr.recognize_text(shot.image)
            visible = [result for result in results if result.confidence >= .4]
            if all(any(text.casefold() in result.text.casefold() for result in visible) for text in required_text):
                matches = [result for result in visible
                           if (result.text.strip().casefold() == label.casefold() or
                               (top_right and result.text.strip().casefold().startswith(label.casefold())
                                and len(result.text.strip()) < 20))]
                if len(matches) == 1:
                    mapper = CoordinateMapper(bounds, shot.image.width, shot.image.height)
                    point = mapper.box_to_desktop(matches[0].bounding_box).center
                    if top_right and not (point.x > bounds.x + bounds.width * .65 and
                                          point.y < bounds.y + bounds.height * .5):
                        raise AgentError('MinIO Upload text is outside the expected toolbar')
                    if not bounds.contains(point.x, point.y):
                        raise AgentError('MinIO ' + label + ' is outside the Chrome window')
                    if self.active_window('Google Chrome')[0] != window:
                        raise AgentError('Chrome window changed before MinIO click')
                    self.computer.mouse.move_mouse(point.x, point.y)
                    self.computer.mouse.click(point.x, point.y)
                    return mapper.box_to_desktop(matches[0].bounding_box)
                last_seen = f'{len(matches)} matching {label} OCR labels'
            else:
                last_seen = 'required page text was not recognized'
            self.guard.wait(.2)
        raise AgentError('MinIO ' + label + ' control was not uniquely visible: ' + last_seen)

    def acknowledge_minio_license(self):
        if not self.submitted:
            raise AgentError('Login must be submitted before acknowledging the MinIO license')
        self._click_minio_text('Acknowledge', ('License', 'Acknowledge'))
        self.guard.wait(.2)
        return {'verified': True, 'login_status': 'LOGIN_SUCCESS'}

    def open_minio_upload_menu(self):
        self.upload_button_frame = self._click_minio_text('Upload', top_right=True)
        self.guard.wait(.2)
        return {'verified': True}

    def choose_minio_upload_file(self):
        try:
            self._click_minio_text('Upload File', top_right=True, timeout=2)
        except AgentError as error:
            if 'control was not uniquely visible' not in str(error) or self.upload_button_frame is None:
                raise
            self.origin()
            _, bounds = self.active_window('Google Chrome')
            button = self.upload_button_frame
            offset = button.height * .7 if button.height >= 28 else bounds.height * .04
            point = button.center
            target_y = button.y + button.height + offset
            if not (bounds.contains(point.x, target_y) and
                    point.x > bounds.x + bounds.width * .65 and
                    target_y < bounds.y + bounds.height * .5):
                raise AgentError('Upload File menu position is outside the expected toolbar')
            self.computer.mouse.move_mouse(point.x, target_y)
            self.computer.mouse.click(point.x, target_y)
        end = time.monotonic() + min(8, self.settings.ui_timeout)
        while time.monotonic() < end:
            self.guard.check()
            app = self.computer.applications.get_frontmost_application() or {}
            window = self.computer.screen.get_active_window() or {}
            if (app.get('name') == 'Google Chrome' and window.get('pid') == app.get('pid') and
                    ((window.get('id') and window['id'] != self.chrome_window) or
                     self.computer.accessibility.focused_sheet_frame(window) is not None)):
                self.chooser_open = True
                return {'verified': True, 'file_chooser_open': True}
            self.guard.wait(.2)
        raise AgentError('MinIO file chooser did not appear')

    def _chooser_path(self):
        directory = Path(self.settings.export_directory).expanduser().resolve(strict=True)
        if not directory.is_dir():
            raise AgentError('IPA export directory is missing')
        name = self.build.parameters.bundle_display_name
        if not name or Path(name).name != name:
            raise AgentError('Invalid bundle display name for IPA chooser')
        folder = directory / name
        ipa = folder / (name + '.ipa')
        if (folder.is_symlink() or ipa.is_symlink() or not folder.is_dir() or
                not ipa.is_file() or ipa.stat().st_size == 0):
            raise AgentError('Configured exported IPA is missing or invalid')
        return directory, folder, ipa

    def _chooser_click(self, label, area):
        if not self.chooser_open:
            raise AgentError('Chrome file chooser is not open')
        app = self.computer.applications.get_frontmost_application() or {}
        window = self.computer.screen.get_active_window() or {}
        if app.get('name') != 'Google Chrome' or window.get('pid') != app.get('pid'):
            raise AgentError('Chrome file chooser lost focus')
        raw = window.get('bounds') or {}
        bounds = Rect(x=raw.get('X', raw.get('x')), y=raw.get('Y', raw.get('y')),
                      width=raw.get('Width', raw.get('width')), height=raw.get('Height', raw.get('height')))
        def in_area(point):
            if not bounds.contains(point.x, point.y):
                return False
            x = (point.x - bounds.x) / bounds.width
            y = (point.y - bounds.y) / bounds.height
            if area == 'sidebar':
                return x < .25
            if area == 'open':
                return x > .75 and y > .7
            return x > .13 and y < .7
        def name_matches(value):
            value = str(value or '').strip().casefold()
            expected = label.casefold()
            if area == 'item' and expected.endswith('.ipa'):
                compact = re.sub(r'[\s._-]+', '', value)
                if compact == re.sub(r'[\s._-]+', '', expected):
                    return True
            return value == expected or (area == 'item' and
                    value.startswith(expected) and len(value) > len(expected) and
                    value[len(expected)] in (' ', ',', '\n'))
        elements = self.computer.accessibility.inspect_elements()
        for role in ('AXButton', 'AXRow', 'AXCell', 'AXImage', 'AXGroup', 'AXStaticText'):
            matches = [element for element in elements if element.element_type == role and
                       (area != 'open' or element.enabled) and
                       any(name_matches(value) for value in
                           (element.label, element.description, element.value)) and
                       in_area(element.center)]
            if len(matches) == 1:
                point = matches[0].center
                break
        else:
            shot = self.build.agent.observer.observe(region=bounds, enable_ocr=False, enable_accessibility=False)
            if shot.active_window != window:
                raise AgentError('File chooser changed during detection')
            results = self.build.agent.observer.ocr.recognize_text(shot.image)
            mapper = CoordinateMapper(bounds, shot.image.width, shot.image.height)
            matches = [mapper.box_to_desktop(result.bounding_box).center for result in results
                       if result.confidence >= .4 and name_matches(result.text)]
            matches = [candidate for candidate in matches if in_area(candidate)]
            if len(matches) != 1:
                raise AgentError('File chooser target is missing or ambiguous: ' + label)
            point = matches[0]
        if self.computer.screen.get_active_window() != window:
            raise AgentError('File chooser changed before click')
        self.computer.mouse.move_mouse(point.x, point.y)
        self.computer.mouse.click(point.x, point.y)
        self.guard.wait(.2)

    def select_ipa_in_chooser(self):
        if not self.chooser_open:
            raise AgentError('Chrome file chooser is not open')
        _, _, ipa = self._chooser_path()
        self.computer.keyboard.hotkey(['command', 'shift', 'g'])
        end = time.monotonic() + min(3, self.settings.ui_timeout)
        while time.monotonic() < end:
            self.guard.check()
            app = self.computer.applications.get_frontmost_application() or {}
            window = self.computer.screen.get_active_window() or {}
            if app.get('name') == 'Google Chrome' and window.get('pid') == app.get('pid'):
                try:
                    self.computer.accessibility.set_focused_text_field_value(window, str(ipa))
                    if self.computer.accessibility.focused_text_field_value(window) == str(ipa):
                        break
                except AgentError:
                    pass
            self.guard.wait(.1)
        else:
            raise AgentError('Go to Folder text field did not accept the configured IPA path')
        self.computer.keyboard.press_key('enter')
        self.guard.wait(.2)
        if (self.computer.screen.get_active_window() or {}).get('id') != self.chrome_window:
            self._chooser_click('Open', 'open')
        end = time.monotonic() + min(5, self.settings.ui_timeout)
        while time.monotonic() < end:
            self.guard.check()
            window = self.computer.screen.get_active_window() or {}
            if window.get('id') == self.chrome_window:
                break
            self.guard.wait(.2)
        else:
            raise AgentError('File chooser did not close after selecting the IPA')
        self.chooser_open = False
        return {'verified': True, 'selected_ipa': str(ipa)}

    def register(self, registry):
        for name in self.actions:
            registry.register('upload.' + name, name.replace('_', ' '), risk='input', timeout=self.settings.ui_timeout,
                              output_type=dict, verification='structured_local_result')(getattr(self, name))
