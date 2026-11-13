"""Pure calculations on already validated order items."""

from collections.abc import Iterable
from typing import Protocol


class PricedItem(Protocol):
    @property
    def quantity(self) -> int: ...

    @property
    def unit_price_minor(self) -> int: ...


def calculate_total_minor(items: Iterable[PricedItem]) -> int:
    """Sum integer minor-unit prices without I/O or input mutation."""
    return sum(item.quantity * item.unit_price_minor for item in items)
