"""Deterministic test double. No native modules or network access."""
from PIL import Image

from ..control import Capture, ComputerController, ExecutionGuard
from ..models import Display, Point, Rect


class MockComputerController(ComputerController):
    def __init__(self):
        self.guard = ExecutionGuard()
        self.mouse = self.keyboard = self.screen = self.applications = self.accessibility = self
        self.calls = []
        self.position = Point(x=100, y=100)
        self.displays = [Display(id="mock", bounds=Rect(x=0, y=0, width=800, height=600), pixel_width=1600, pixel_height=1200, primary=True)]
        self.image = Image.new("RGB", (800, 600), "white")
        self.elements = []
        self.apps = []
        self.active = None
        self.windows = []
        self.text = ""
        self.keys = set()
        self.buttons = set()
        self.released = False
        self.permission_values = {"accessibility": True, "screen_recording": True}
        self.failure = None

    def bind_guard(self, guard):
        self.guard = guard

    def permissions(self):
        return self.permission_values

    def _record(self, name, *args):
        self.guard.check()
        if self.failure:
            raise self.failure
        self.calls.append((name, args))

    def release_inputs(self):
        self.keys.clear()
        self.buttons.clear()
        self.released = True

    def move_mouse(self, x, y):
        if not any(d.bounds.contains(x, y) for d in self.displays):
            raise ValueError("Coordinates outside displays")
        self._record("move_mouse", x, y)
        self.position = Point(x=x, y=y)

    def get_mouse_position(self):
        return self.position

    def click(self, x, y):
        self.move_mouse(x, y)
        self._record("click", x, y)

    def double_click(self, x, y):
        self.move_mouse(x, y)
        self._record("double_click", x, y)

    def right_click(self, x, y):
        self.move_mouse(x, y)
        self._record("right_click", x, y)

    def mouse_down(self, button="left"):
        self._record("mouse_down", button)
        self.buttons.add(button)

    def mouse_up(self, button="left"):
        self._record("mouse_up", button)
        self.buttons.discard(button)

    def drag(self, start_x, start_y, end_x, end_y):
        self.move_mouse(start_x, start_y)
        self.move_mouse(end_x, end_y)
        self._record("drag", start_x, start_y, end_x, end_y)

    def scroll(self, direction, amount):
        self._record("scroll", direction, amount)

    def key_down(self, key):
        self._record("key_down", key)
        self.keys.add(key)

    def key_up(self, key):
        self._record("key_up", key)
        self.keys.discard(key)

    def press_key(self, key):
        self._record("press_key", key)

    def hotkey(self, keys):
        self._record("hotkey", keys)

    def type_text(self, text):
        self._record("type_text", text)
        self.text += text

    def paste_text(self, text, settle_seconds=0.3):
        self.type_text(text)

    def clear_text(self):
        self._record("clear_text")
        self.text = ""

    def select_all(self):
        self._record("select_all")

    def capture_screen(self):
        self._record("capture_screen")
        return Capture(self.image.copy(), self.get_screen_size())

    def capture_display(self, display_id, native_pixels=True):
        display = next(d for d in self.displays if d.id == display_id)
        image = self.image.copy()
        if native_pixels:
            image = image.resize((display.pixel_width, display.pixel_height))
        return Capture(image, display.bounds)

    def capture_region(self, x, y, width, height):
        return Capture(self.image.crop((x, y, x+width, y+height)), Rect(x=x, y=y, width=width, height=height))

    def get_screen_size(self):
        return self.displays[0].bounds

    def get_displays(self):
        return self.displays

    def get_pixel_color(self, x, y):
        return self.image.getpixel((x, y))

    def get_active_window(self):
        return self.windows[0] if self.windows else None

    def open_application(self, name):
        self._record("open_application", name)
        if name not in self.apps:
            self.apps.append(name)
        self.active = name
        self.windows = [{"title": name}]

    def activate_application(self, name):
        self._record("activate_application", name)
        if name not in self.apps:
            raise ValueError("Application is not running")
        self.active = name

    def set_chrome_front_window_bounds(self, x, y, width, height):
        self._record("set_chrome_front_window_bounds", x, y, width, height)
        if self.windows:
            self.windows[0]['bounds'] = {'X': x, 'Y': y, 'Width': width, 'Height': height}

    def list_running_applications(self):
        return [{"name": name} for name in self.apps]

    def get_frontmost_application(self):
        return {"name": self.active} if self.active else None

    def list_application_windows(self, name):
        return self.windows if name == self.active else []

    def get_application_info(self, name):
        return {"name": name} if name in self.apps else None

    def close_application(self, name):
        self._record("close_application", name)
        self.apps.remove(name)
        self.active = None

    def inspect_elements(self):
        return [e.model_copy(deep=True) for e in self.elements]

    def perform_accessibility_action(self, element_id, action="AXPress"):
        self._record("ax_action", element_id, action)
