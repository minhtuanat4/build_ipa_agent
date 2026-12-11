"""Built-in tools; all side effects are reached through ActionExecutor."""
from typing import Annotated, Literal

from pydantic import Field

from .registry import ToolRegistry

Coordinate = Annotated[float, Field(ge=-100000, le=100000)]
Key = Annotated[str, Field(min_length=1, max_length=30, pattern=r"^[a-zA-Z0-9_+\-]+$")]
Text = Annotated[str, Field(max_length=100000)]
Name = Annotated[str, Field(min_length=1, max_length=200)]
Seconds = Annotated[float, Field(ge=0, le=60)]


def build_registry(computer, guard):
    registry = ToolRegistry()
    mouse, keyboard, screen, apps = computer.mouse, computer.keyboard, computer.screen, computer.applications
    input_options = dict(permissions=("accessibility",), risk="input")

    @registry.register("mouse.move", "Move to logical desktop coordinates", retry_safe=True, **input_options)
    def move(x: Coordinate, y: Coordinate) -> None:
        mouse.move_mouse(x, y)

    @registry.register("mouse.click", "Click a logical desktop coordinate", **input_options)
    def click(x: Coordinate, y: Coordinate) -> None:
        mouse.click(x, y)

    @registry.register("mouse.double_click", "Double-click a coordinate", **input_options)
    def double_click(x: Coordinate, y: Coordinate) -> None:
        mouse.double_click(x, y)

    @registry.register("mouse.right_click", "Right-click a coordinate", **input_options)
    def right_click(x: Coordinate, y: Coordinate) -> None:
        mouse.right_click(x, y)

    @registry.register("mouse.drag", "Drag between logical coordinates", **input_options)
    def drag(start_x: Coordinate, start_y: Coordinate, end_x: Coordinate, end_y: Coordinate) -> None:
        mouse.drag(start_x, start_y, end_x, end_y)

    @registry.register("mouse.scroll", "Scroll by pixels", **input_options)
    def scroll(direction: Literal["up", "down", "left", "right"], amount: Annotated[int, Field(ge=1, le=10000)]) -> None:
        mouse.scroll(direction, amount)

    @registry.register("mouse.position", "Read logical pointer coordinates", retry_safe=True)
    def position() -> dict:
        return mouse.get_mouse_position().model_dump()

    @registry.register("mouse.down", "Hold a mouse button", risk="high", permissions=("accessibility",))
    def mouse_down(button: Literal["left", "right", "middle"] = "left") -> None:
        mouse.mouse_down(button)

    @registry.register("mouse.up", "Release a mouse button", **input_options)
    def mouse_up(button: Literal["left", "right", "middle"] = "left") -> None:
        mouse.mouse_up(button)

    @registry.register("keyboard.press", "Press one key", **input_options)
    def press(key: Key) -> None:
        keyboard.press_key(key)

    @registry.register("keyboard.hotkey", "Press a macOS key chord", **input_options)
    def hotkey(keys: Annotated[list[Key], Field(min_length=1, max_length=5)]) -> None:
        keyboard.hotkey(keys)

    @registry.register("keyboard.key_down", "Hold one key", **input_options)
    def key_down(key: Key) -> None:
        keyboard.key_down(key)

    @registry.register("keyboard.key_up", "Release one key", **input_options)
    def key_up(key: Key) -> None:
        keyboard.key_up(key)

    @registry.register("keyboard.type_text", "Enter Unicode text locally", timeout=300, **input_options)
    def type_text(text: Text) -> None:
        keyboard.type_text(text)

    @registry.register("keyboard.paste_text", "Paste text and restore clipboard where possible", **input_options)
    def paste_text(text: Text) -> None:
        keyboard.paste_text(text)

    @registry.register("keyboard.clear", "Select all and clear the focused field", **input_options)
    def clear() -> None:
        keyboard.clear_text()

    @registry.register("keyboard.select_all", "Select all in the focused field", **input_options)
    def select_all() -> None:
        keyboard.select_all()

    @registry.register("screen.capture", "Capture the desktop into memory", permissions=("screen_recording",), retry_safe=True)
    def capture() -> dict:
        frame = screen.capture_screen()
        return {"image": frame.image, "bounds": frame.bounds.model_dump()}

    @registry.register("screen.capture_region", "Capture a logical desktop rectangle", permissions=("screen_recording",), retry_safe=True)
    def capture_region(x: Coordinate, y: Coordinate, width: Annotated[float, Field(gt=0)], height: Annotated[float, Field(gt=0)]) -> dict:
        frame = screen.capture_region(x, y, width, height)
        return {"image": frame.image, "bounds": frame.bounds.model_dump()}

    @registry.register("screen.capture_display", "Capture one display at its native pixel resolution", permissions=("screen_recording",), retry_safe=True)
    def capture_display(display_id: str, native_pixels: bool = True) -> dict:
        frame = screen.capture_display(display_id, native_pixels)
        return {"image": frame.image, "bounds": frame.bounds.model_dump()}

    @registry.register("screen.displays", "Read display bounds and native pixel sizes", retry_safe=True)
    def displays() -> list[dict]:
        return [display.model_dump() for display in screen.get_displays()]

    @registry.register("screen.size", "Read logical virtual-desktop bounds", retry_safe=True)
    def size() -> dict:
        return screen.get_screen_size().model_dump()

    @registry.register("screen.active_window", "Read the active window", retry_safe=True)
    def active_window() -> dict | None:
        return screen.get_active_window()

    @registry.register("screen.pixel", "Read a pixel in logical coordinates", permissions=("screen_recording",), retry_safe=True)
    def pixel(x: Coordinate, y: Coordinate) -> tuple:
        return screen.get_pixel_color(x, y)

    @registry.register("app.open", "Open an installed application by display name", risk="input", retry_safe=True)
    def open_app(name: Name) -> None:
        apps.open_application(name)

    @registry.register("app.activate", "Activate a running application", risk="input", retry_safe=True)
    def activate(name: Name) -> None:
        apps.activate_application(name)

    @registry.register("app.list", "List running applications", retry_safe=True)
    def list_apps() -> list[dict]:
        return apps.list_running_applications()

    @registry.register("app.frontmost", "Read the active application", retry_safe=True)
    def frontmost() -> dict | None:
        return apps.get_frontmost_application()

    @registry.register("app.windows", "Read visible application windows", retry_safe=True)
    def windows(name: Name) -> list[dict]:
        return apps.list_application_windows(name)

    @registry.register("app.info", "Read running application metadata", retry_safe=True)
    def app_info(name: Name) -> dict | None:
        return apps.get_application_info(name)

    @registry.register("app.close", "Ask an application to terminate; always confirm", risk="high")
    def close(name: Name) -> None:
        apps.close_application(name)

    @registry.register("system.wait", "Wait cooperatively for a bounded duration", timeout=61, retry_safe=True)
    def wait(seconds: Seconds) -> None:
        guard.wait(seconds)

    @registry.register("task.complete", "Request task completion; success criteria still apply")
    def complete() -> dict:
        return {"task_status": "complete"}

    @registry.register("task.fail", "Stop the current task as failed")
    def fail() -> dict:
        return {"task_status": "fail"}

    @registry.register("task.cancel", "Cancel the current task")
    def cancel() -> dict:
        guard.cancelled.set()
        return {"task_status": "cancel"}

    @registry.register("task.request_confirmation", "Request explicit user confirmation", risk="high")
    def confirm() -> dict:
        return {"confirmed": True}

    return registry
