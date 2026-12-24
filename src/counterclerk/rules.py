"""The shop's house rules. Pure functions: no database, no model."""

from dataclasses import dataclass
from datetime import date

RETURN_DAYS = 30
REVIEW_LIMIT_CENTS = 500_00


@dataclass(frozen=True)
class Refusal:
    """Why something cannot go ahead. `person` says a person at the shop may still decide it."""

    code: str
    message: str
    person: bool


@dataclass(frozen=True)
class OrderLine:
    order_id: int
    status: str
    delivered_on: date | None
    sku: str
    name: str
    unit_cents: int
    total_cents: int
    final_sale: bool


@dataclass(frozen=True)
class Item:
    sku: str
    name: str
    price_cents: int
    stock: int


def dollars(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def check_return(line: OrderLine, today: date) -> Refusal | None:
    """The part refunds and exchanges share. None means it may go to the approval queue."""
    if line.status == "cancelled":
        return Refusal("cancelled", f"Order {line.order_id} was cancelled.", person=True)
    if line.delivered_on is None:
        return Refusal(
            "not_delivered",
            f"Order {line.order_id} has not been delivered yet, so there is nothing to send back.",
            person=True,
        )
    if line.final_sale:
        return Refusal(
            "final_sale",
            f"{line.name} is final sale: needles, bobbins, belts and cut fabric cannot come back.",
            person=False,
        )
    days = (today - line.delivered_on).days
    if days > RETURN_DAYS:
        return Refusal(
            "out_of_window",
            f"{line.name} was delivered {days} days ago. Returns close {RETURN_DAYS} days after "
            "delivery.",
            person=False,
        )
    if line.total_cents > REVIEW_LIMIT_CENTS:
        return Refusal(
            "over_limit",
            f"{line.name} came to {dollars(line.total_cents)}. Above {dollars(REVIEW_LIMIT_CENTS)} "
            "a person at the shop handles the return from the start.",
            person=True,
        )
    return None


def check_exchange(line: OrderLine, replacement: Item | None, today: date) -> Refusal | None:
    """An exchange is like for like: the same item, or another at the same price, on the shelf."""
    refusal = check_return(line, today)
    if refusal:
        return refusal
    if replacement is None:
        return Refusal("unknown_item", "The shop has no item with that code.", person=False)
    if replacement.price_cents != line.unit_cents:
        return Refusal(
            "different_price",
            f"{replacement.name} costs {dollars(replacement.price_cents)} and the original was "
            f"{dollars(line.unit_cents)}. Exchanges are for the same price.",
            person=True,
        )
    if replacement.stock < line.total_cents // line.unit_cents:
        return Refusal("out_of_stock", f"{replacement.name} is not in stock.", person=True)
    return None
