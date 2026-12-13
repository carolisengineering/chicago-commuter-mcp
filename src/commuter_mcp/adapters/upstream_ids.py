"""The only place that knows how the upstream feeds format their IDs."""

import re

from commuter_mcp.domain.model import Direction

_TRAILING_DIGITS = re.compile(r"\d+$")


def train_number_from_trip_id(trip_id: str) -> str:
    """The train number riders know, taken from a trip ID such as `LINE_AB123_V1_A`.

    It is the trailing digits of the second underscore-separated part. A part with
    no trailing digits is returned whole, and an ID with no underscore is returned as is.
    """
    parts = trip_id.split("_")
    if len(parts) < 2:
        return trip_id
    match = _TRAILING_DIGITS.search(parts[1])
    return match.group() if match else parts[1]


def direction_from_id(direction_id: str) -> Direction:
    return "inbound" if direction_id == "1" else "outbound"
