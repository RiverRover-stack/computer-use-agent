from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Action(BaseModel):
    action: Literal["click", "double_click", "right_click", "type", "hotkey", "scroll", "noop"]
    x: float | None = Field(default=None, ge=0, le=1000)
    y: float | None = Field(default=None, ge=0, le=1000)
    text: str | None = None
    keys: str | None = None
    dy: int | None = None

    def to_screen_coords(
        self, monitor_left: int, monitor_top: int, monitor_width: int, monitor_height: int
    ) -> tuple[int, int]:
        if self.x is None or self.y is None:
            raise ValueError(f"Action '{self.action}' has no (x, y) coordinates.")
        sx = monitor_left + round((self.x / 1000.0) * monitor_width)
        sy = monitor_top + round((self.y / 1000.0) * monitor_height)
        return sx, sy