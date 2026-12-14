from time import monotonic

from .coordinates import CoordinateMapper
from .errors import Cancelled, DeadlineExceeded
from .models import ScreenObservation


class ScreenObserver:
    def __init__(self, computer, ocr, config):
        self.computer, self.ocr, self.config = computer, ocr, config

    def observe(self, *, region=None, enable_ocr=None, enable_accessibility=None, subtask_id=None, execution_id=None):
        computer = self.computer
        # The caller supplies a bounded guard; observation itself gets a short budget.
        previous_deadline = computer.guard.action_deadline
        computer.guard.action_deadline = min(previous_deadline, monotonic() + 20)
        try:
            region = self.config.observation.region if region is None else region
            capture = computer.screen.capture_region(**region.model_dump()) if region else computer.screen.capture_screen()
            image = capture.image
            max_width = self.config.observation.max_image_width
            if max_width and image.width > max_width:
                image = image.resize((max_width, max(1, round(image.height * max_width/image.width))))
            app = computer.applications.get_frontmost_application()
            observation = ScreenObservation(image=image, subtask_id=subtask_id, execution_id=execution_id,
                screenshot_width=image.width, screenshot_height=image.height,
                bounds=capture.bounds, active_application=app["name"] if app else None,
                active_window=computer.screen.get_active_window(), displays=computer.screen.get_displays(),
                mouse_position=computer.mouse.get_mouse_position(),
                applications=[app["name"] for app in computer.applications.list_running_applications()])
            observation.active_application_aliases = [str(app[key]) for key in ("name", "bundle_name", "bundle_id") if app and app.get(key)]
            observation.windows = computer.applications.list_application_windows(observation.active_application) if observation.active_application else []
            use_accessibility = self.config.observation.enable_accessibility if enable_accessibility is None else enable_accessibility
            if use_accessibility:
                try:
                    observation.accessibility_elements = [element for element in computer.accessibility.inspect_elements()
                        if capture.bounds.contains(element.center.x, element.center.y)]
                    for element in observation.accessibility_elements:
                        element.observation_id = observation.observation_id
                except (Cancelled, DeadlineExceeded):
                    raise
                except Exception as error:
                    observation.warnings.append("accessibility:" + type(error).__name__)
            use_ocr = (self.config.observation.enable_ocr and self.config.ocr.enabled) if enable_ocr is None else enable_ocr
            if use_ocr and self.config.ocr.provider != "none":
                try:
                    observation.ocr_results = self.ocr.recognize_text(image)
                    mapper = CoordinateMapper(capture.bounds, image.width, image.height)
                    for result in observation.ocr_results:
                        result.screen_position = mapper.box_to_desktop(result.bounding_box).center
                except (Cancelled, DeadlineExceeded):
                    raise
                except Exception as error:
                    observation.warnings.append("ocr:" + type(error).__name__)
            if not use_accessibility and (not use_ocr or self.config.ocr.provider == "none"):
                observation.warnings.append("detection:no_sources_enabled")
            computer.guard.check()
            return observation
        finally:
            computer.guard.action_deadline = previous_deadline
