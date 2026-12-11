from dataclasses import dataclass

from .models import Point, Rect


@dataclass(frozen=True)
class CoordinateMapper:
    """Map a specific capture (possibly cropped/resized) to global logical points.

    Captures spanning mixed-DPI displays are composited at one logical pixel per
    point by the backend. A per-display native capture can use any pixel size.
    """
    bounds: Rect
    pixel_width: int
    pixel_height: int

    def __post_init__(self):
        if self.pixel_width <= 0 or self.pixel_height <= 0:
            raise ValueError("Capture dimensions must be positive")

    def pixels_to_desktop(self, x: float, y: float) -> Point:
        return Point(x=self.bounds.x + x * self.bounds.width / self.pixel_width,
                     y=self.bounds.y + y * self.bounds.height / self.pixel_height)

    def desktop_to_pixels(self, x: float, y: float) -> Point:
        return Point(x=(x - self.bounds.x) * self.pixel_width / self.bounds.width,
                     y=(y - self.bounds.y) * self.pixel_height / self.bounds.height)

    def normalized_to_desktop(self, x: float, y: float) -> Point:
        if not (0 <= x <= 1 and 0 <= y <= 1):
            raise ValueError("Normalized coordinates must be in [0, 1]")
        return Point(x=self.bounds.x + x * self.bounds.width, y=self.bounds.y + y * self.bounds.height)

    def box_to_desktop(self, box: Rect) -> Rect:
        p = self.pixels_to_desktop(box.x, box.y)
        return Rect(x=p.x, y=p.y, width=box.width * self.bounds.width / self.pixel_width,
                    height=box.height * self.bounds.height / self.pixel_height)

    @staticmethod
    def window_to_global(x: float, y: float, window: Rect) -> Point:
        return Point(x=window.x + x, y=window.y + y)
