from dataclasses import replace
from datetime import date, timedelta

import pytest

from counterclerk.rules import Item, OrderLine, check_exchange, check_return

TODAY = date(2027, 1, 12)
LINE = OrderLine(
    order_id=1042,
    status="delivered",
    delivered_on=date(2026, 12, 29),
    sku="FT-WALK",
    name="Walking foot",
    unit_cents=8400,
    total_cents=8400,
    final_sale=False,
)
SAME = Item("FT-WALK", "Walking foot", 8400, stock=1)


def code(refusal: object) -> str | None:
    return getattr(refusal, "code", None)


@pytest.mark.parametrize(
    ("days", "expected"), [(0, None), (30, None), (31, "out_of_window"), (400, "out_of_window")]
)
def test_the_window_closes_after_day_30(days: int, expected: str | None) -> None:
    line = replace(LINE, delivered_on=TODAY - timedelta(days=days))
    assert code(check_return(line, TODAY)) == expected


@pytest.mark.parametrize(("cents", "expected"), [(500_00, None), (500_01, "over_limit")])
def test_above_the_limit_a_person_takes_it_from_the_start(cents: int, expected: str | None) -> None:
    refusal = check_return(replace(LINE, unit_cents=cents, total_cents=cents), TODAY)
    assert code(refusal) == expected
    assert refusal is None or refusal.person


def test_the_limit_is_on_the_line_and_not_on_one_unit() -> None:
    assert code(check_return(replace(LINE, unit_cents=300_00, total_cents=600_00), TODAY)) == (
        "over_limit"
    )


@pytest.mark.parametrize("status", ["processing", "shipped"])
def test_nothing_comes_back_before_it_arrives(status: str) -> None:
    line = replace(LINE, status=status, delivered_on=None)
    assert code(check_return(line, TODAY)) == "not_delivered"


def test_cancelled_and_final_sale() -> None:
    assert code(check_return(replace(LINE, status="cancelled", delivered_on=None), TODAY)) == (
        "cancelled"
    )
    assert code(check_return(replace(LINE, final_sale=True), TODAY)) == "final_sale"


@pytest.mark.parametrize(
    ("replacement", "expected"),
    [
        (SAME, None),
        (replace(SAME, sku="FT-OTHER"), None),
        (None, "unknown_item"),
        (replace(SAME, price_cents=8401), "different_price"),
        (replace(SAME, price_cents=8399), "different_price"),
        (replace(SAME, stock=0), "out_of_stock"),
    ],
)
def test_an_exchange_is_like_for_like(replacement: Item | None, expected: str | None) -> None:
    assert code(check_exchange(LINE, replacement, TODAY)) == expected


def test_an_exchange_needs_stock_for_the_whole_line() -> None:
    line = replace(LINE, total_cents=16800)
    assert code(check_exchange(line, SAME, TODAY)) == "out_of_stock"
    assert check_exchange(line, replace(SAME, stock=2), TODAY) is None


def test_an_exchange_does_not_get_around_the_return_rules() -> None:
    late = replace(LINE, delivered_on=TODAY - timedelta(days=31))
    assert code(check_exchange(late, SAME, TODAY)) == "out_of_window"
