from __future__ import annotations

from datetime import time
from enum import Enum
from typing import Annotated

import pytest

from orderflow.core.schema import (
    BaseModel,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)


class Color(str, Enum):
    RED = "red"
    BLUE = "blue"


class Inner(BaseModel):
    ratio: Annotated[float, Field(gt=0, le=1)]
    code: Annotated[str, Field(pattern=r"^[A-Z]{2}$")] = "AB"


class Outer(BaseModel):
    name: str
    count: Annotated[int, Field(ge=0)]
    at: time
    color: Color
    inner: Inner
    tags: list[str]
    limits: dict[str, Annotated[int, Field(gt=0)]]
    maybe: float | None = None
    flag: bool = False

    @field_validator("tags")
    @classmethod
    def _upper(cls, v: list[str]) -> list[str]:
        return [t.upper() for t in v]

    @model_validator(mode="after")
    def _cross(self) -> Outer:
        if self.count > 100 and self.flag:
            raise ValueError("count too big when flagged")
        return self


GOOD = {
    "name": "x",
    "count": 3,
    "at": "16:30",
    "color": "red",
    "inner": {"ratio": 1},
    "tags": ["a"],
    "limits": {"a": 2},
}


def test_valid_and_coerced() -> None:
    o = Outer.model_validate(GOOD)
    assert o.at == time(16, 30) and o.color is Color.RED and o.inner.ratio == 1.0
    assert isinstance(o.inner.ratio, float) and o.inner.code == "AB" and o.tags == ["A"]
    assert o.model_dump()["inner"] == {"ratio": 1.0, "code": "AB"}
    assert Outer.model_validate(o.model_dump()) == o


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ({"count": -1}, "count: must be >= 0"),
        ({"count": 1.5}, "count: expected an integer"),
        ({"count": True}, "count: expected an integer"),
        ({"at": 990}, "at: expected a time"),
        ({"color": "green"}, "color: 'green' is not one of"),
        ({"inner": {"ratio": 2}}, "inner.ratio: must be <= 1"),
        ({"inner": {"ratio": 0.5, "code": "abc"}}, "inner.code: must match"),
        ({"inner": {"ratio": 0.5, "typo": 1}}, "inner: unknown field(s) ['typo']"),
        ({"limits": {"a": 0}}, "limits.a: must be > 0"),
        ({"tags": "a"}, "tags: expected a list"),
        ({"flag": "yes"}, "flag: expected true/false"),
        ({"extra": 1}, "unknown field(s) ['extra']"),
        ({"count": 101, "flag": True}, "count too big when flagged"),
    ],
)
def test_errors_name_the_field(patch: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError) as exc:
        Outer.model_validate({**GOOD, **patch})
    assert message in str(exc.value)


def test_missing_and_copy_revalidates() -> None:
    bad = dict(GOOD)
    del bad["name"]
    with pytest.raises(ValidationError, match=r"missing field\(s\) \['name'\]"):
        Outer.model_validate(bad)
    o = Outer.model_validate(GOOD)
    assert o.model_copy(update={"count": 5}).count == 5
    with pytest.raises(ValidationError):
        o.model_copy(update={"count": -5})
    with pytest.raises(AttributeError):
        o.count = 9  # type: ignore[misc]
