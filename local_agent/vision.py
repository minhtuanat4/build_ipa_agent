"""Entirely local OCR and image matching."""
from abc import ABC, abstractmethod
from difflib import SequenceMatcher
from io import BytesIO
from pathlib import Path

from .errors import AmbiguousElement, ElementNotFound
from .models import OCRResult, Rect


def text_matches(actual, expected, *, exact=True, case_sensitive=False, fuzzy=1.0):
    if not case_sensitive:
        actual, expected = actual.casefold(), expected.casefold()
    if fuzzy < 1:
        return SequenceMatcher(None, actual, expected).ratio() >= fuzzy
    return actual == expected if exact else expected in actual


class OCREngine(ABC):
    def __init__(self):
        self.results = []

    @abstractmethod
    def recognize_text(self, image) -> list[OCRResult]: ...

    def find_all_text(self, text, **options):
        return [result for result in self.results if text_matches(result.text, text, **options)]

    def find_text(self, text, **options):
        matches = self.find_all_text(text, **options)
        if not matches:
            raise ElementNotFound("Text not found")
        if len(matches) > 1:
            raise AmbiguousElement("Multiple text matches; narrow the region")
        return matches[0]

    def extract_text_from_region(self, image, region: Rect):
        results = self.recognize_text(image.crop((int(region.x), int(region.y), int(region.x+region.width), int(region.y+region.height))))
        return [r.model_copy(update={"bounding_box": r.bounding_box.model_copy(update={"x": r.bounding_box.x + region.x, "y": r.bounding_box.y + region.y})}) for r in results]


class AppleVisionOCR(OCREngine):
    def recognize_text(self, image):
        import Foundation
        import Vision
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        data = Foundation.NSData.dataWithBytes_length_(buffer.getvalue(), len(buffer.getvalue()))
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setUsesLanguageCorrection_(True)
        handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(data, {})
        success, error = handler.performRequests_error_([request], None)
        if not success:
            raise RuntimeError("Apple Vision OCR failed")
        results = []
        width, height = image.size
        for result in request.results() or []:
            candidates = result.topCandidates_(1)
            if not candidates:
                continue
            candidate, box = candidates[0], result.boundingBox()
            # Vision uses a bottom-left normalized origin; screenshots use top-left.
            results.append(OCRResult(text=str(candidate.string()), confidence=float(candidate.confidence()),
                bounding_box=Rect(x=box.origin.x * width, y=(1-box.origin.y-box.size.height)*height,
                                  width=max(1, box.size.width*width), height=max(1, box.size.height*height))))
        self.results = results
        return results


class TesseractOCR(OCREngine):
    def recognize_text(self, image):
        import pytesseract
        data = pytesseract.image_to_data(image, output_type=pytesseract.Output.DICT, timeout=10)
        # Group words into lines to support multiword semantic selectors.
        lines = {}
        for i, word in enumerate(data["text"]):
            if not word.strip() or float(data["conf"][i]) < 0:
                continue
            key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
            lines.setdefault(key, []).append(i)
        self.results = []
        for indices in lines.values():
            x = min(data["left"][i] for i in indices)
            y = min(data["top"][i] for i in indices)
            right = max(data["left"][i] + data["width"][i] for i in indices)
            bottom = max(data["top"][i] + data["height"][i] for i in indices)
            self.results.append(OCRResult(text=" ".join(data["text"][i] for i in indices),
                confidence=sum(float(data["conf"][i]) for i in indices)/len(indices)/100,
                bounding_box=Rect(x=x, y=y, width=right-x, height=bottom-y)))
        return self.results


class NullOCR(OCREngine):
    def recognize_text(self, image):
        self.results = []
        return []


class MockOCR(OCREngine):
    def __init__(self, results=None):
        super().__init__()
        self.results = results or []

    def recognize_text(self, image):
        return [result.model_copy(deep=True) for result in self.results]


class ComputerVision:
    def __init__(self):
        self.previous = None

    def find_all_images(self, image, template, confidence=.9, limit=100):
        import cv2
        import numpy as np
        from PIL import Image
        if isinstance(template, (str, Path)):
            path = Path(template)
            if "://" in str(template) or not path.is_file():
                raise ValueError("Template must be an existing local image")
            with Image.open(path) as source:
                template = source.convert("RGB")
        source = cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2GRAY)
        target = cv2.cvtColor(np.asarray(template.convert("RGB")), cv2.COLOR_RGB2GRAY)
        h, w = target.shape
        if h > source.shape[0] or w > source.shape[1]:
            return []
        if float(target.std()) < .01:
            raise ValueError("Uniform templates are ambiguous; provide a distinctive crop")
        scores = cv2.matchTemplate(source, target, cv2.TM_CCOEFF_NORMED)
        results = []
        for _ in range(limit):
            _, maximum, _, location = cv2.minMaxLoc(scores)
            if maximum < confidence:
                break
            x, y = location
            results.append((Rect(x=x, y=y, width=w, height=h), float(maximum)))
            # Nonmaximum suppression: do not return many overlapping pixels as matches.
            scores[max(0, y-h//2):y+h//2+1, max(0, x-w//2):x+w//2+1] = -1
        return results

    def find_image(self, image, template, confidence=.9):
        matches = self.find_all_images(image, template, confidence)
        if not matches:
            raise ElementNotFound("Image not found")
        if len(matches) > 1:
            raise AmbiguousElement("Multiple template matches")
        return matches[0]

    @staticmethod
    def compare_images(before, after):
        import numpy as np
        if before.size != after.size:
            return 0.0
        difference = np.abs(np.asarray(before.convert("RGB"), dtype=float) - np.asarray(after.convert("RGB"), dtype=float)).mean()
        return float(1 - difference / 255)

    def detect_screen_change(self, image, threshold=.005):
        changed = self.previous is not None and 1-self.compare_images(self.previous, image) > threshold
        self.previous = image.copy()
        return changed
