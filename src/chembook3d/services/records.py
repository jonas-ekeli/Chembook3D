"""Shared helpers for the pathway-structure services (steps, branches, transitions, groups)."""

import math
import re
from typing import Any, TypeVar

from sqlalchemy import select
from sqlalchemy.orm import Session

from chembook3d.models import Status

T = TypeVar("T")

COLOUR = re.compile(r"^#[0-9a-fA-F]{6}$")


class RecordError(ValueError):
    """The request breaks a rule; nothing was changed."""


class RecordNotFound(LookupError):
    pass


def get(session: Session, model: type[T], record_id: str | None, what: str) -> T:
    record = session.get(model, record_id) if record_id else None
    if record is None:
        from chembook3d.services import history  # it reaches the models only

        raise RecordNotFound(f"{what} not found." + history.gone(session, record_id))
    return record


def text_value(field: str, value: Any) -> str:
    if not isinstance(value, str):
        raise RecordError(f"{field} must be text")
    return value


def unique_name(
    session: Session,
    model: type[Any],
    value: Any,
    article_and_noun: str,
    own_id: str | None = None,
) -> str:
    """The name for a `model` record ("a turnover"), stripped: it must not be empty, nor the
    name of another such record (`own_id` is the record being renamed)."""
    name = text_value("name", value).strip()
    if not name:
        raise RecordError(f"{article_and_noun} needs a name")
    clash = session.scalar(select(model).where(model.name == name))
    if clash is not None and clash.id != own_id:
        raise RecordError(f"there is already {article_and_noun} called “{name}”")
    return name


def status_value(value: Any) -> str:
    if value not in {s.value for s in Status}:
        raise RecordError(f"unknown status '{value}'")
    return value


def colour_value(value: Any) -> str:
    if not isinstance(value, str) or not COLOUR.match(value):
        raise RecordError("colour must be written as #rrggbb")
    return value.lower()


def finite(value: Any) -> bool:
    """D329: a number that is not nan, infinite or too large for a float."""
    if not isinstance(value, int | float) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # an int beyond the floats
        return False


def number_value(field: str, value: Any) -> float:
    if not finite(value):
        raise RecordError(f"{field} must be a number")
    return float(value)
