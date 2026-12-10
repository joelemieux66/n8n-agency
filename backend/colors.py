"""Validation of the colour stored on an instance or a workspace.

The value is written into `style` attributes by the frontend, so only a plain
CSS colour is stored or returned: nothing that can end the declaration.
"""

from __future__ import annotations

import re
from typing import Annotated, Any

from pydantic import AfterValidator

COLOR_ERROR = (
    "Colour must be empty, a hex value (#rgb, #rgba, #rrggbb, #rrggbbaa), "
    "a CSS colour name, or rgb(), rgba(), hsl() or hsla() with numeric arguments"
)

# Hex with 3, 4, 6 or 8 digits; a bare name of up to 24 letters; or a colour
# function whose arguments hold only digits, `.`, `,`, `%`, `/` and spaces.
_COLOR_RE = re.compile(
    r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})"
    r"|[A-Za-z]{1,24}"
    r"|(?:rgb|rgba|hsl|hsla)\([0-9.,%/ ]{1,48}\)",
)


def is_valid_color(value: Any) -> bool:
    """True for an empty string or a plain CSS colour."""
    if not isinstance(value, str):
        return False
    return value == "" or _COLOR_RE.fullmatch(value) is not None


def require_color(value: Any) -> str:
    """Write side. The trimmed colour, or ValueError when it is not a plain CSS colour."""
    if value is None:
        return ""
    candidate = value.strip() if isinstance(value, str) else value
    if not is_valid_color(candidate):
        raise ValueError(COLOR_ERROR)
    return candidate


def clean_color(value: Any) -> str:
    """Read side. The stored colour, or an empty string when it is not a plain CSS colour."""
    return value if value and is_valid_color(value) else ""


# Request-model field type: a refused colour answers 422.
Color = Annotated[str, AfterValidator(require_color)]
