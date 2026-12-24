"""Native macOS capabilities. Imports are lazy: core and dry-runs are platform neutral."""
from __future__ import annotations

import math
import platform
import subprocess
from time import monotonic

from ..config import AutomationConfig
from ..control import Capture, ComputerController, ExecutionGuard
from ..errors import AgentError, Cancelled, PermissionDenied
from ..models import Display, Point, Rect, UIElement, uid


class MacOSComputerController(ComputerController):
    def __init__(self, settings: AutomationConfig | None = None):
        if platform.system() != "Darwin":
            raise AgentError("The native controller requires macOS")
        import AppKit
        import ApplicationServices as AX
        import Quartz
        self.Q, self.A, self.AX = Quartz, AppKit, AX
        self.settings = settings or AutomationConfig()
        self.guard = ExecutionGuard()
        self.keys: set[str] = set()
        self.buttons: set[str] = set()
        self._ax_refs: dict = {}
        self.mouse = self.keyboard = self.screen = self.applications = self.accessibility = self

    def bind_guard(self, guard):
        self.guard = guard

    def permissions(self):
        q = self.Q
        return {"accessibility": bool(self.AX.AXIsProcessTrusted()),
                "screen_recording": bool(q.CGPreflightScreenCaptureAccess()),
                "input_monitoring": bool(q.CGPreflightListenEventAccess()) if hasattr(q, "CGPreflightListenEventAccess") else "unknown",
                "automation": "not required: no Apple Events used"}

    def _check(self):
        self.guard.check()
        p = self.get_mouse_position()
        # An equivalent fail-safe covers the top-left of every attached display.
        if any(abs(p.x - d.bounds.x) < 2 and abs(p.y - d.bounds.y) < 2 for d in self.get_displays()):
            raise Cancelled("Emergency stop: pointer at a display's top-left corner")

    def get_displays(self):
        q = self.Q
        error, identifiers, count = q.CGGetActiveDisplayList(32, None, None)
        if error:
            raise AgentError("Unable to enumerate displays")
        result = []
        for identifier in identifiers[:count]:
            b = q.CGDisplayBounds(identifier)
            mode = q.CGDisplayCopyDisplayMode(identifier)
            result.append(Display(id=str(identifier), bounds=Rect(x=b.origin.x, y=b.origin.y,
                width=b.size.width, height=b.size.height), pixel_width=q.CGDisplayModeGetPixelWidth(mode),
                pixel_height=q.CGDisplayModeGetPixelHeight(mode), primary=identifier == q.CGMainDisplayID()))
        if not result:
            raise AgentError("No active displays")
        return result

    def get_screen_size(self):
        displays = self.get_displays()
        left = min(d.bounds.x for d in displays)
        top = min(d.bounds.y for d in displays)
        return Rect(x=left, y=top, width=max(d.bounds.x + d.bounds.width for d in displays) - left,
                    height=max(d.bounds.y + d.bounds.height for d in displays) - top)

    def _point(self, x, y):
        if not math.isfinite(x) or not math.isfinite(y) or not any(d.bounds.contains(x, y) for d in self.get_displays()):
            raise AgentError("Coordinates are outside active displays")
        return (float(x), float(y))

    def get_mouse_position(self):
        p = self.Q.CGEventGetLocation(self.Q.CGEventCreate(None))
        return Point(x=p.x, y=p.y)

    def _mouse_event(self, kind, x, y, button="left", count=1):
        q = self.Q
        b = {"left": q.kCGMouseButtonLeft, "right": q.kCGMouseButtonRight, "middle": q.kCGMouseButtonCenter}[button]
        e = q.CGEventCreateMouseEvent(None, kind, (x, y), b)
        q.CGEventSetIntegerValueField(e, q.kCGMouseEventClickState, count)
        q.CGEventPost(q.kCGHIDEventTap, e)

    def _move(self, x, y, dragging=False):
        self._point(x, y)
        start = self.get_mouse_position()
        duration = self.settings.movement_duration
        steps = max(1, int(duration / 0.01))
        for i in range(1, steps + 1):
            self._check()
            t = i / steps
            t = t * t * (3 - 2 * t)
            self._mouse_event(self.Q.kCGEventLeftMouseDragged if dragging else self.Q.kCGEventMouseMoved,
                              start.x + (x - start.x) * t, start.y + (y - start.y) * t)
            self.guard.wait(duration / steps)

    def move_mouse(self, x, y):
        self._move(x, y)

    def mouse_down(self, button="left"):
        self._check()
        p = self.get_mouse_position()
        kinds = {"left": self.Q.kCGEventLeftMouseDown, "right": self.Q.kCGEventRightMouseDown, "middle": self.Q.kCGEventOtherMouseDown}
        self.buttons.add(button)
        self._mouse_event(kinds[button], p.x, p.y, button)

    def mouse_up(self, button="left"):
        p = self.get_mouse_position()
        kinds = {"left": self.Q.kCGEventLeftMouseUp, "right": self.Q.kCGEventRightMouseUp, "middle": self.Q.kCGEventOtherMouseUp}
        self._mouse_event(kinds[button], p.x, p.y, button)
        self.buttons.discard(button)

    def click(self, x, y):
        self.move_mouse(x, y)
        try:
            self.mouse_down()
        finally:
            self.mouse_up()

    def double_click(self, x, y):
        self.move_mouse(x, y)
        for count in (1, 2):
            self._check()
            try:
                self.buttons.add("left")
                self._mouse_event(self.Q.kCGEventLeftMouseDown, x, y, count=count)
            finally:
                self._mouse_event(self.Q.kCGEventLeftMouseUp, x, y, count=count)
                self.buttons.discard("left")
            self.guard.wait(self.settings.click_interval)

    def right_click(self, x, y):
        self.move_mouse(x, y)
        try:
            self.mouse_down("right")
        finally:
            self.mouse_up("right")

    def drag(self, start_x, start_y, end_x, end_y):
        self._point(end_x, end_y)
        self.move_mouse(start_x, start_y)
        try:
            self.mouse_down()
            self._move(end_x, end_y, dragging=True)
        finally:
            self.mouse_up()

    def scroll(self, direction, amount):
        self._check()
        q = self.Q
        # Scroll amounts are pixels, not platform-dependent wheel notches.
        dy = amount * (1 if direction == "up" else -1) if direction in ("up", "down") else 0
        dx = amount * (1 if direction == "left" else -1) if direction in ("left", "right") else 0
        q.CGEventPost(q.kCGHIDEventTap, q.CGEventCreateScrollWheelEvent(None, q.kCGScrollEventUnitPixel, 2, dy, dx))

    def _keyboard(self):
        import pyautogui
        pyautogui.FAILSAFE = True
        pyautogui.PAUSE = 0
        return pyautogui

    @staticmethod
    def normalize_key(key):
        return {"cmd": "command", "option": "alt", "ctrl": "ctrl", "control": "ctrl", "return": "enter", "escape": "esc"}.get(key.lower(), key.lower())

    def key_down(self, key):
        self._check()
        key = self.normalize_key(key)
        backend = self._keyboard()
        if key not in backend.KEYBOARD_KEYS:
            raise AgentError("Unsupported key name")
        self.keys.add(key)
        backend.keyDown(key)

    def key_up(self, key):
        key = self.normalize_key(key)
        # Cleanup must bypass PyAutoGUI's corner fail-safe, but never disables it globally.
        self._keyboard().platformModule._keyUp(key)
        self.keys.discard(key)

    def press_key(self, key):
        try:
            self.key_down(key)
        finally:
            if self.normalize_key(key) in self.keys:
                self.key_up(key)

    def hotkey(self, keys):
        try:
            for key in keys:
                self.key_down(key)
        finally:
            for key in reversed(keys):
                if self.normalize_key(key) in self.keys:
                    self.key_up(key)

    def command_new_window(self):
        self._check()
        q = self.Q
        for down in (True, False):
            event = q.CGEventCreateKeyboardEvent(None, 45, down)
            q.CGEventSetFlags(event, q.kCGEventFlagMaskCommand)
            q.CGEventPost(q.kCGHIDEventTap, event)
        self.guard.wait(.1)

    def type_text(self, text):
        # Quartz Unicode events avoid changing the clipboard and support Vietnamese/Japanese.
        q = self.Q
        for character in text:
            self._check()
            for down in (True, False):
                event = q.CGEventCreateKeyboardEvent(None, 0, down)
                q.CGEventKeyboardSetUnicodeString(event, len(character.encode("utf-16-le")) // 2, character)
                q.CGEventPost(q.kCGHIDEventTap, event)
            self.guard.wait(self.settings.typing_interval)

    def paste_text(self, text, settle_seconds=0.3):
        a = self.A
        board = a.NSPasteboard.generalPasteboard()
        saved = []
        for item in board.pasteboardItems() or []:
            restored = a.NSPasteboardItem.alloc().init()
            for kind in item.types():
                data = item.dataForType_(kind)
                if data is not None:
                    restored.setData_forType_(data, kind)
            saved.append(restored)
        board.clearContents()
        board.setString_forType_(text, a.NSPasteboardTypeString)
        inserted_version = board.changeCount()
        try:
            self.hotkey(["command", "v"])
            self.guard.wait(settle_seconds)
        finally:
            # Do not overwrite a newer clipboard update from another app.
            if board.changeCount() == inserted_version:
                board.clearContents()
                if saved:
                    board.writeObjects_(saved)

    def select_all(self):
        self.hotkey(["command", "a"])

    def clear_text(self):
        self.select_all()
        self.press_key("backspace")

    def capture_screen(self):
        if not self.permissions()["screen_recording"]:
            raise PermissionDenied("Grant Screen Recording permission in System Settings")
        import mss
        from PIL import Image
        bounds = self.get_screen_size()
        canvas = Image.new("RGB", (round(bounds.width), round(bounds.height)))
        # Capture each monitor separately and normalize to logical points. Mixed Retina
        # scale factors must not be applied to a single raw desktop bitmap.
        with mss.mss() as capture:
            for display in self.get_displays():
                self.guard.check()
                b = display.bounds
                raw = capture.grab({"left": int(b.x), "top": int(b.y), "width": int(b.width), "height": int(b.height)})
                image = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
                image = image.resize((round(b.width), round(b.height)), Image.Resampling.LANCZOS)
                canvas.paste(image, (round(b.x - bounds.x), round(b.y - bounds.y)))
        return Capture(canvas, bounds)

    def capture_display(self, display_id, native_pixels=True):
        if not self.permissions()["screen_recording"]:
            raise PermissionDenied("Grant Screen Recording permission in System Settings")
        import mss
        from PIL import Image
        display = next((d for d in self.get_displays() if d.id == display_id), None)
        if display is None:
            raise AgentError("Unknown display identifier")
        b = display.bounds
        with mss.mss() as capture:
            raw = capture.grab({"left": int(b.x), "top": int(b.y), "width": int(b.width), "height": int(b.height)})
            image = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        if not native_pixels:
            image = image.resize((round(b.width), round(b.height)))
        return Capture(image, b)

    def capture_region(self, x, y, width, height):
        region = Rect(x=x, y=y, width=width, height=height)
        capture = self.capture_screen()
        b = capture.bounds
        if x < b.x or y < b.y or x + width > b.x + b.width or y + height > b.y + b.height:
            raise AgentError("Capture region is outside the desktop")
        return Capture(capture.image.crop((round(x-b.x), round(y-b.y), round(x-b.x+width), round(y-b.y+height))), region)

    def get_pixel_color(self, x, y):
        self._point(x, y)
        return self.capture_region(x, y, 1, 1).image.getpixel((0, 0))

    def _app_info(self, app):
        url = app.bundleURL()
        bundle_name = str(url.URLByDeletingPathExtension().lastPathComponent()) if url else ""
        return {"name": str(app.localizedName() or ""), "bundle_name": bundle_name,
                "bundle_id": str(app.bundleIdentifier() or ""), "pid": app.processIdentifier()}

    def _refresh_application_state(self):
        # NSWorkspace notifications are delivered through the Cocoa run loop.
        # A synchronous CLI must service it explicitly before reading cached state.
        self.A.NSRunLoop.currentRunLoop().runUntilDate_(self.A.NSDate.dateWithTimeIntervalSinceNow_(0.01))

    def list_running_applications(self):
        self._refresh_application_state()
        return [self._app_info(a) for a in self.A.NSWorkspace.sharedWorkspace().runningApplications()]

    def get_frontmost_application(self):
        self._refresh_application_state()
        # Query WindowServer's focused application via Accessibility, rather than
        # relying only on NSWorkspace's notification-backed cached application.
        system = self.AX.AXUIElementCreateSystemWide()
        code, focused = self.AX.AXUIElementCopyAttributeValue(system, "AXFocusedApplication", None)
        if code == 0 and focused is not None:
            code, pid = self.AX.AXUIElementGetPid(focused, None)
            if code == 0:
                app = self.A.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
                if app is not None:
                    return self._app_info(app)
        app = self.A.NSWorkspace.sharedWorkspace().frontmostApplication()
        return self._app_info(app) if app else None

    def _find_app(self, name):
        self._refresh_application_state()
        for app in self.A.NSWorkspace.sharedWorkspace().runningApplications():
            info = self._app_info(app)
            if name.casefold() in (info["name"].casefold(), info["bundle_id"].casefold(), info["bundle_name"].casefold()):
                return app
        return None

    def get_application_info(self, name):
        app = self._find_app(name)
        return self._app_info(app) if app else None

    def open_archive(self, path):
        import subprocess
        self._check()
        subprocess.run(['/usr/bin/open', str(path)], check=True, timeout=10)

    def chrome_front_url(self):
        import subprocess
        self._check()
        script = 'tell application id "com.google.Chrome" to get URL of active tab of front window'
        result = subprocess.run(['/usr/bin/osascript', '-e', script], capture_output=True, text=True, timeout=10)
        if result.returncode:
            raise AgentError('Cannot verify the URL of the dedicated Chrome window')
        return result.stdout.strip()

    def set_chrome_front_window_bounds(self, x, y, width, height):
        import subprocess
        self._check()
        x, y, width, height = (int(value) for value in (x, y, width, height))
        if width <= 0 or height <= 0:
            raise AgentError('Chrome window size must be positive')
        script = ('tell application id "com.google.Chrome" to set bounds of front window to '
                  f'{{{x}, {y}, {x + width}, {y + height}}}')
        result = subprocess.run(['/usr/bin/osascript', '-e', script], capture_output=True, text=True, timeout=10)
        if result.returncode:
            raise AgentError('Chrome did not allow the dedicated window to be resized')

    def open_application(self, name):
        self._check()
        # Argument vector, no shell or interpolated AppleScript.
        subprocess.run(["/usr/bin/open", "-a", name], check=True,
                       timeout=max(0.01, min(10, self.guard.action_deadline - monotonic())))

    def activate_application(self, name):
        self._check()
        app = self._find_app(name)
        if app is None:
            raise AgentError("Application is not running")
        if not app.activateWithOptions_(self.A.NSApplicationActivateIgnoringOtherApps):
            raise AgentError("Application activation failed")

    def close_application(self, name):
        self._check()
        app = self._find_app(name)
        if app is None:
            raise AgentError("Application is not running")
        if not app.terminate():
            raise AgentError("Application declined termination")

    def list_application_windows(self, name):
        app = self.get_application_info(name)
        if not app:
            return []
        q = self.Q
        windows = q.CGWindowListCopyWindowInfo(q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements, q.kCGNullWindowID)
        return [{"id": int(w[q.kCGWindowNumber]), "title": str(w.get(q.kCGWindowName, "")),
                 "bounds": dict(w[q.kCGWindowBounds])} for w in windows if w.get(q.kCGWindowOwnerPID) == app["pid"]]

    def focus_application_window(self, bundle_id, title_token):
        """Raise one matching native window; refuse ambiguous or unrelated matches."""
        app = self._find_app(bundle_id)
        if app is None:
            return False
        root = self.AX.AXUIElementCreateApplication(app.processIdentifier())
        windows = self._attribute(root, 'AXWindows') or []
        matches = []
        for window in windows:
            title = str(self._attribute(window, 'AXTitle') or '')
            import re
            if re.search(r'(?:^|[\s—–-])' + re.escape(title_token) + r'(?:$|[\s—–-])', title):
                matches.append(window)
        if len(matches) != 1:
            return False
        app.activateWithOptions_(self.A.NSApplicationActivateIgnoringOtherApps)
        if self.AX.AXUIElementPerformAction(matches[0], 'AXRaise') != 0:
            return False
        self.AX.AXUIElementSetAttributeValue(root, 'AXFocusedWindow', matches[0])
        return True

    def get_active_window(self):
        app = self.get_frontmost_application()
        if not app:
            return None
        root = self.AX.AXUIElementCreateApplication(app['pid'])
        focused = self._attribute(root, 'AXFocusedWindow')
        if focused is None:
            return None
        title = str(self._attribute(focused, 'AXTitle') or '')
        document = str(self._attribute(focused, 'AXDocument') or '')
        number = self._attribute(focused, 'AXWindowNumber')
        windows = self.list_application_windows(app['name'])
        matches = [w for w in windows if (w['id'] == int(number) if number is not None else w['title'] == title)]
        if len(matches) != 1:
            # Terminal changes its title while a command is being typed, and
            # some AX windows omit AXWindowNumber. Match the focused AX frame
            # to exactly one WindowServer frame before declaring focus unknown.
            pos = self._attribute(focused, 'AXPosition')
            size = self._attribute(focused, 'AXSize')
            if pos is not None and size is not None:
                okp, point = self.AX.AXValueGetValue(pos, self.AX.kAXValueCGPointType, None)
                oks, extent = self.AX.AXValueGetValue(size, self.AX.kAXValueCGSizeType, None)
                if okp and oks:
                    def same_frame(window):
                        bounds = window.get('bounds') or {}
                        values = (bounds.get('X', bounds.get('x')),
                                  bounds.get('Y', bounds.get('y')),
                                  bounds.get('Width', bounds.get('width')),
                                  bounds.get('Height', bounds.get('height')))
                        return (None not in values and
                                all(abs(a - b) <= 8 for a, b in zip(values,
                                    (point.x, point.y, extent.width, extent.height))))
                    matches = [window for window in windows if same_frame(window)]
        if len(matches) != 1:
            return {'title':title, 'document':document, 'id':None, 'pid':app['pid']}
        return {**matches[0], 'title':title, 'document':document, 'pid':app['pid']}

    def _attribute(self, element, attribute):
        code, value = self.AX.AXUIElementCopyAttributeValue(element, attribute, None)
        return value if code == 0 else None

    def focused_sheet_frame(self, window):
        """Return the attached sheet's desktop frame when AX exposes exactly one."""
        if self.get_active_window() != window:
            return None
        root = self.AX.AXUIElementCreateApplication(window['pid'])
        focused = self._attribute(root, 'AXFocusedWindow')
        if focused is None:
            return None
        if self._attribute(focused, 'AXRole') == 'AXSheet':
            return self._archive_control_frame(focused)
        sheets = self._attribute(focused, 'AXSheets') or []
        if not sheets:
            sheets = [child for child in self._attribute(focused, 'AXChildren') or []
                      if self._attribute(child, 'AXRole') == 'AXSheet']
        return self._archive_control_frame(sheets[0]) if len(sheets) == 1 else None

    def distribution_method_option(self, window, label):
        if self.get_active_window() != window:
            raise AgentError('Xcode method sheet lost focus')
        root = self.AX.AXUIElementCreateApplication(window['pid'])
        focused = self._attribute(root, 'AXFocusedWindow')
        pending = [focused] if focused is not None else []
        matches = []
        while pending:
            self.guard.check()
            node = pending.pop()
            labels = [str(self._attribute(node, key) or '') for key in
                      ('AXTitle', 'AXDescription', 'AXValue')]
            if label in labels and self._attribute(node, 'AXEnabled') is not False:
                matches.append(node)
            pending.extend(self._attribute(node, 'AXChildren') or [])
        if len(matches) != 1:
            raise AgentError('Cannot uniquely locate Release Testing in Xcode method sheet')
        return self._archive_control_frame(matches[0])

    def distribute_app_button(self, window, label='Distribute App', require_enabled=True):
        if self.get_active_window() != window:
            raise AgentError('Organizer focus changed before locating Distribute App')
        root = self.AX.AXUIElementCreateApplication(window['pid'])
        focused = self._attribute(root, 'AXFocusedWindow')
        pending = [focused] if focused is not None else []
        matches = []
        while pending:
            self.guard.check()
            node = pending.pop()
            role = self._attribute(node, 'AXRole')
            if role == 'AXButton':
                labels = [self._attribute(node, key) for key in ('AXTitle', 'AXDescription')]
                if label in labels and (not require_enabled or self._attribute(node, 'AXEnabled')):
                    matches.append(node)
            elif role not in ('AXTable', 'AXOutline'):
                pending.extend(self._attribute(node, 'AXChildren') or [])
        if len(matches) != 1:
            raise AgentError(f'Cannot uniquely locate enabled {label} button in Organizer')
        return self._archive_control_frame(matches[0])

    def focused_text_field_value(self, window):
        if self.get_active_window() != window:
            raise AgentError('Focused window changed before reading text field')
        root = self.AX.AXUIElementCreateApplication(window['pid'])
        focused = self._attribute(root, 'AXFocusedUIElement')
        if focused is None or self._attribute(focused, 'AXRole') != 'AXTextField':
            raise AgentError('Expected text field is not focused')
        value = self._attribute(focused, 'AXValue')
        if not isinstance(value, str):
            raise AgentError('Focused text field has no readable value')
        return value

    def set_focused_text_field_value(self, window, value):
        self.focused_text_field_value(window)
        root = self.AX.AXUIElementCreateApplication(window['pid'])
        focused = self._attribute(root, 'AXFocusedUIElement')
        if self.AX.AXUIElementSetAttributeValue(focused, 'AXValue', value) != 0:
            raise AgentError('Focused text field could not be updated through Accessibility')

    def browser_login_controls(self, window):
        if self.get_active_window() != window:
            raise AgentError('Chrome focus changed before locating login controls')
        root = self.AX.AXUIElementCreateApplication(window['pid'])
        focused = self._attribute(root, 'AXFocusedWindow')
        pending = [focused] if focused is not None else []
        matches = {'username': [], 'password': [], 'login': []}
        text_fields = []
        visited = 0
        while pending:
            self.guard.check()
            visited += 1
            if visited > 3000:
                raise AgentError('Chrome login controls could not be uniquely located')
            node = pending.pop()
            role = str(self._attribute(node, 'AXRole') or '')
            if role in ('AXTextField', 'AXSecureTextField', 'AXButton'):
                if role in ('AXTextField', 'AXSecureTextField'):
                    text_fields.append(node)
                labels = {str(self._attribute(node, key) or '').strip().casefold()
                          for key in ('AXTitle', 'AXDescription', 'AXPlaceholderValue', 'AXIdentifier')}
                for name in matches:
                    if any(name in label for label in labels) and (role == 'AXButton' if name == 'login'
                                           else role in ('AXTextField', 'AXSecureTextField')):
                        matches[name].append(node)
            pending.extend(self._attribute(node, 'AXChildren') or [])
        if len(matches['login']) != 1:
            raise AgentError('Missing or ambiguous Chrome Login button')
        if len(matches['username']) != 1 or len(matches['password']) != 1:
            button = self._archive_control_frame(matches['login'][0])
            nearby = []
            for node in text_fields:
                try:
                    frame = self._archive_control_frame(node)
                except AgentError:
                    continue
                if (button.y - 180 <= frame.center.y < button.y and
                        button.x <= frame.center.x < button.x + button.width and
                        frame.width >= 100):
                    nearby.append((frame.center.y, node))
            nearby.sort(key=lambda item: item[0])
            if len(nearby) == 2:
                for name, node in zip(('username', 'password'), (nearby[0][1], nearby[1][1])):
                    if matches[name] and matches[name] != [node]:
                        raise AgentError('Chrome login field labels disagree with their positions')
                    matches[name] = [node]
        if any(len(nodes) != 1 for nodes in matches.values()):
            raise AgentError('Missing or ambiguous Chrome login controls')
        return {name: self._archive_control_frame(nodes[0]) for name, nodes in matches.items()}

    def first_archive_cell(self, expected_window, require_selected=False):
        """Find row zero in the focused Organizer archive table by its columns."""
        if self.get_active_window() != expected_window:
            raise AgentError('Organizer focus changed before archive row inspection')
        ax = self.AX
        root = ax.AXUIElementCreateApplication(expected_window['pid'])
        focused = self._attribute(root, 'AXFocusedWindow')
        pending = [focused] if focused is not None else []
        matches = []
        visited = 0
        while pending:
            self.guard.check()
            visited += 1
            if visited > 3000:
                raise AgentError('Cannot uniquely identify the archive table')
            node = pending.pop()
            role = self._attribute(node, 'AXRole')
            if role in ('AXTable', 'AXOutline'):
                columns = self._attribute(node, 'AXColumns') or []
                headers = []
                for column in columns:
                    header = self._attribute(column, 'AXHeader')
                    label = self._attribute(header, 'AXTitle') if header is not None else None
                    headers.append(str(label or self._attribute(column, 'AXTitle') or '').strip().casefold())
                if 'name' in headers and 'version' in headers:
                    rows = self._attribute(node, 'AXRows') or []
                    if rows:
                        matches.append((rows[0], headers.index('name')))
                continue
            pending.extend(self._attribute(node, 'AXChildren') or [])
        if len(matches) != 1:
            raise AgentError('Cannot uniquely identify the Organizer archive table by Name and Version')
        row, column_index = matches[0]
        if require_selected and not self._attribute(row, 'AXSelected'):
            raise AgentError('Organizer has not selected the first archive row')
        cells = self._attribute(row, 'AXChildren') or []
        cell = cells[column_index] if column_index < len(cells) else row
        return self._archive_control_frame(cell)

    def _archive_control_frame(self, cell):
        ax = self.AX
        position = self._attribute(cell, 'AXPosition')
        size = self._attribute(cell, 'AXSize')
        if position is None or size is None:
            raise AgentError('Organizer control has no accessible frame')
        ok, origin = ax.AXValueGetValue(position, ax.kAXValueCGPointType, None)
        valid, extent = ax.AXValueGetValue(size, ax.kAXValueCGSizeType, None)
        if not ok or not valid or extent.width <= 0 or extent.height <= 0:
            raise AgentError('Organizer control has an invalid frame')
        return Rect(x=origin.x, y=origin.y, width=extent.width, height=extent.height)

    def inspect_elements(self):
        if not self.permissions()["accessibility"]:
            raise PermissionDenied("Grant Accessibility permission in System Settings")
        app = self.get_frontmost_application()
        if not app:
            return []
        ax = self.AX
        root = ax.AXUIElementCreateApplication(app["pid"])
        ax.AXUIElementSetMessagingTimeout(root, 0.3)
        focused_node = self._attribute(root, "AXFocusedUIElement")
        self._ax_refs.clear()
        queue, elements, visited = [(root, 0)], [], 0
        while queue and visited < 1000:
            self.guard.check()
            node, depth = queue.pop(0)
            visited += 1
            pos, size = self._attribute(node, "AXPosition"), self._attribute(node, "AXSize")
            if pos is not None and size is not None:
                okp, p = ax.AXValueGetValue(pos, ax.kAXValueCGPointType, None)
                oks, s = ax.AXValueGetValue(size, ax.kAXValueCGSizeType, None)
                if okp and oks and s.width > 0 and s.height > 0:
                    identifier = uid()
                    def string(attribute):
                        value = self._attribute(node, attribute)
                        return str(value) if value is not None else ""
                    element = UIElement(element_id=identifier, element_type=string("AXRole"), label=string("AXTitle"),
                        description=string("AXDescription"), value=string("AXValue"),
                        accessibility_identifier=string("AXIdentifier") or None,
                        bounding_box=Rect(x=p.x, y=p.y, width=s.width, height=s.height), source="accessibility",
                        enabled=self._attribute(node, "AXEnabled") is not False,
                        focused=bool(self._attribute(node, "AXFocused")) or (focused_node is not None and node == focused_node), application=app["name"])
                    elements.append(element)
                    self._ax_refs[identifier] = node
            if depth < 20:
                children = self._attribute(node, "AXChildren") or []
                queue.extend((child, depth + 1) for child in children[:200])
        return elements

    def perform_accessibility_action(self, element_id, action="AXPress"):
        self._check()
        node = self._ax_refs.get(element_id)
        if node is None:
            raise AgentError("Stale accessibility reference; refresh the observation")
        code, actions = self.AX.AXUIElementCopyActionNames(node, None)
        if code != 0 or action not in (actions or []):
            raise AgentError("Accessibility action is unavailable")
        if self.AX.AXUIElementPerformAction(node, action) != 0:
            raise AgentError("Accessibility action failed")

    def release_inputs(self):
        for key in list(self.keys):
            try:
                self.key_up(key)
            except Exception:
                pass
        for button in list(self.buttons):
            try:
                self.mouse_up(button)
            except Exception:
                pass
