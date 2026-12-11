from typing import Any

from pydantic import Field, model_validator

from .coordinates import CoordinateMapper
from .errors import AmbiguousElement, ElementNotFound
from .models import Model, Rect, UIElement
from .vision import text_matches


class Selector(Model):
    identifier: str | None = None
    text: str | None = None
    role: str | None = None
    description: str | None = None
    image: str | None = None
    application: str | None = None
    region: Rect | None = None
    confidence: float = Field(default=.8, ge=0, le=1)
    exact: bool = True
    case_sensitive: bool = False
    fuzzy: float = Field(default=1, ge=.5, le=1)
    source: str | None = None

    @model_validator(mode="after")
    def nonempty(self):
        if not any((self.identifier, self.text, self.role, self.description, self.image)):
            raise ValueError("Supply an identifier, text, role, description or image")
        if self.source not in (None, "accessibility", "ocr", "image"):
            raise ValueError("Unknown detection source")
        return self


class UIElementDetector:
    def __init__(self, vision, confidence=.8, template_matching=True):
        self.vision, self.confidence, self.template_matching = vision, confidence, template_matching

    def find_all(self, observation, selector: Selector | dict):
        selector = Selector.model_validate(selector)
        threshold = max(self.confidence, selector.confidence)
        mapper = CoordinateMapper(observation.bounds, observation.screenshot_width, observation.screenshot_height)
        match = lambda actual, expected: text_matches(actual, expected, exact=selector.exact,
                                                     case_sensitive=selector.case_sensitive, fuzzy=selector.fuzzy)
        def keep(element):
            if element.confidence < threshold or not element.enabled:
                return False
            if selector.application and element.application != selector.application:
                return False
            if selector.role and not match(element.element_type, selector.role):
                return False
            if selector.region and not selector.region.contains(element.center.x, element.center.y):
                return False
            return True
        candidates = []
        if selector.source in (None, "accessibility"):
            for element in observation.accessibility_elements:
                if not keep(element):
                    continue
                if selector.identifier and element.accessibility_identifier != selector.identifier:
                    continue
                if selector.text and not any(match(str(text or ""), selector.text) for text in (element.label, element.value)):
                    continue
                if selector.description and not match(element.description, selector.description):
                    continue
                if selector.image and not any((selector.identifier, selector.text, selector.role, selector.description)):
                    continue
                candidates.append(element)
            if candidates:
                return candidates  # preserve ambiguity; do not silently downgrade to OCR
        # An accessibility-only identity/role must not silently become a text match.
        if selector.identifier or selector.role or selector.description:
            return []
        if selector.text and selector.source in (None, "ocr"):
            for result in observation.ocr_results:
                if result.confidence >= threshold and match(result.text, selector.text):
                    element = UIElement(label=result.text, bounding_box=mapper.box_to_desktop(result.bounding_box),
                        confidence=result.confidence, source="ocr", application=observation.active_application,
                        observation_id=observation.observation_id)
                    if keep(element):
                        candidates.append(element)
            if candidates:
                return candidates
        if selector.image and selector.source in (None, "image") and self.template_matching:
            for box, confidence in self.vision.find_all_images(observation.image, selector.image, threshold):
                element = UIElement(bounding_box=mapper.box_to_desktop(box), confidence=confidence,
                    source="image", application=observation.active_application, observation_id=observation.observation_id)
                if keep(element):
                    candidates.append(element)
        return candidates

    def find(self, observation, selector):
        candidates = self.find_all(observation, selector)
        if not candidates:
            raise ElementNotFound("No matching UI element; refresh or use another selector")
        if len(candidates) > 1:
            raise AmbiguousElement("Multiple UI elements match; specify role, application or region")
        return candidates[0]

    def find_by_identifier(self, observation, identifier, **kwargs):
        return self.find(observation, {"identifier": identifier, **kwargs})

    def find_by_text(self, observation, text, **kwargs):
        return self.find(observation, {"text": text, **kwargs})

    def find_by_role(self, observation, role, **kwargs):
        return self.find(observation, {"role": role, **kwargs})

    def find_by_description(self, observation, description, **kwargs):
        return self.find(observation, {"description": description, **kwargs})

    def find_by_image(self, observation, image, **kwargs):
        return self.find(observation, {"image": image, **kwargs})

    def read_element_value(self, observation, selector):
        return self.find(observation, selector).value

    def click_element(self, selector, executor):
        # Detector never invokes the OS; convenience calls still go through policy.
        from .actions import Action
        return executor.execute(Action(tool="ui.click_element", arguments=selector))
