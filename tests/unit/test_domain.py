from copy import deepcopy
from dataclasses import dataclass

import pytest

from northstar_orders.domain import calculate_total_minor


@dataclass
class Item:
    quantity: int
    unit_price_minor: int


@pytest.mark.parametrize(
    ("items", "expected"),
    [([], 0), ([Item(2, 1250)], 2500), ([Item(7, 0)], 0),
     ([Item(2, 1250), Item(3, 99), Item(1, 0)], 2797),
     ([Item(10_000, 100_000_000)] * 100, 100_000_000_000_000)],
)
def test_exact_total(items, expected):
    assert calculate_total_minor(items) == expected


def test_does_not_mutate_inputs():
    items = [Item(2, 1250), Item(3, 99)]
    original = deepcopy(items)
    assert calculate_total_minor(items) == 2797
    assert items == original


def test_accepts_iterable():
    assert calculate_total_minor(iter([Item(2, 11)])) == 22
