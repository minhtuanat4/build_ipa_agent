from typing import Annotated

from pydantic import Field

from .detection import Selector
from .errors import ElementNotFound, VerificationFailed
from .models import Model
from .tools import Text


class ClickSelector(Selector):
    double: bool = False


class WaitSelector(Selector):
    timeout: float = Field(default=10, gt=0, le=60)


class SemanticTools:
    def __init__(self, registry, computer, observer, detector, guard):
        self.computer, self.observer, self.detector, self.guard = computer, observer, detector, guard
        self.prepared_target = None
        self.prepared_selector = None

        @registry.register("screen.find_text", "Find all offline text matches", permissions=("screen_recording",), retry_safe=True)
        def find_text(text: Text, exact: bool = True) -> list[dict]:
            observation = observer.observe()
            matches = detector.find_all(observation, {"text": text, "exact": exact})
            if not matches:
                raise ElementNotFound("Text not found")
            return [self.serialize(e) for e in matches]

        @registry.register("screen.find_image", "Find local image template matches", permissions=("screen_recording",), retry_safe=True)
        def find_image(template: str, confidence: Annotated[float, Field(ge=0, le=1)] = .9) -> list[dict]:
            observation = observer.observe()
            matches = detector.find_all(observation, {"image": template, "confidence": confidence})
            if not matches:
                raise ElementNotFound("Image not found")
            return [self.serialize(e) for e in matches]

        @registry.register("screen.verify_text", "Verify visible text using a fresh observation", permissions=("screen_recording",), retry_safe=True, verification="text_exists")
        def verify_text(text: Text) -> dict:
            observation = observer.observe()
            if not detector.find_all(observation, {"text": text, "exact": False}):
                raise VerificationFailed("Expected text is not visible")
            return {"verified": True}

        @registry.register("screen.wait_for_text", "Wait locally for visible text", permissions=("screen_recording",), timeout=61, retry_safe=True, verification="text_exists")
        def wait_text(text: Text, timeout: Annotated[float, Field(gt=0, le=60)] = 10.0) -> dict:
            return self.wait_for({"text": text, "exact": False}, timeout)

        @registry.register("screen.compare", "Compare two explicitly supplied local images", retry_safe=True)
        def compare(before: str, after: str) -> dict:
            from PIL import Image
            with Image.open(before) as a, Image.open(after) as b:
                return {"similarity": detector.vision.compare_images(a, b)}

        @registry.register("ui.find_element", "Resolve one unambiguous element", input_model=Selector, retry_safe=True)
        def find(**kwargs) -> dict:
            return self.serialize(detector.find(observer.observe(), kwargs))

        @registry.register("ui.get_elements", "Inspect accessibility elements", permissions=("accessibility",), retry_safe=True)
        def elements() -> list[dict]:
            return [self.serialize(e) for e in computer.accessibility.inspect_elements()]

        @registry.register("ui.read_value", "Read a freshly resolved element value", input_model=Selector, retry_safe=True)
        def value(**kwargs) -> dict:
            return {"value": detector.read_element_value(observer.observe(), kwargs)}

        @registry.register("ui.click_element", "Click a freshly resolved unambiguous semantic target", input_model=ClickSelector,
                           permissions=("accessibility",), risk="input")
        def click(**kwargs) -> dict:
            double = kwargs.pop("double", False)
            # Prepared by executor immediately before confirmation; refresh and compare
            # identity + bounds to detect UI changes while the user was approving.
            old = self.prepared_target
            current = detector.find(observer.observe(), kwargs)
            if old is None or any(getattr(old, key) != getattr(current, key) for key in
                                  ("label", "description", "value", "bounding_box", "application", "accessibility_identifier", "source")):
                raise VerificationFailed("UI changed during confirmation; resolve again")
            if current.source == "accessibility" and not double:
                computer.accessibility.perform_accessibility_action(current.element_id)
            else:
                method = computer.mouse.double_click if double else computer.mouse.click
                method(current.center.x, current.center.y)
            return {"delivered": True}

        @registry.register("ui.wait_for_element", "Wait for an unambiguous element", input_model=WaitSelector, timeout=61, retry_safe=True)
        def wait_element(**kwargs) -> dict:
            timeout = kwargs.pop("timeout", 10)
            return self.wait_for(kwargs, timeout)

    @staticmethod
    def serialize(element):
        return {**element.model_dump(), "center": element.center.model_dump()}

    def prepare_target(self, arguments):
        selector = {key: value for key, value in arguments.items() if key != "double"}
        self.prepared_target = self.detector.find(self.observer.observe(), selector)
        return self.prepared_target

    def wait_for(self, selector, timeout):
        from time import monotonic
        end = monotonic() + timeout
        while True:
            self.guard.check()
            observation = self.observer.observe()
            try:
                return self.serialize(self.detector.find(observation, selector))
            except ElementNotFound:
                if monotonic() >= end:
                    raise VerificationFailed("Timed out waiting for UI") from None
                self.guard.wait(min(.25, max(0, end-monotonic())))
