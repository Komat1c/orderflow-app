"""Minimal, dependency-free validated models (the subset of the pydantic API this project uses).

Why not pydantic: pydantic v2's core is a compiled Rust extension, and it does not package
reliably for Android (the phone app embeds Python via Chaquopy). Configuration is the only
place this project used pydantic, so a small pure-Python equivalent keeps the whole engine
installable on a phone.

Supported (and nothing more):
* ``class M(BaseModel)`` with type annotations. Models are frozen, keyword-only dataclasses.
* Types: ``int``, ``float``, ``bool``, ``str``, ``datetime.time`` (from "HH:MM"), ``Enum``
  subclasses (by value), nested models (from dicts), ``list[T]``, ``dict[K, V]``,
  ``T | None``, and ``Annotated[T, Field(gt=, ge=, lt=, le=, pattern=)]``.
* Unknown keys are rejected (``extra="forbid"`` behaviour).
* ``@field_validator("a", "b")`` stacked on ``@classmethod``: called with the coerced value,
  returns the (possibly changed) value.
* ``@model_validator(mode="after")``: called with the instance after all fields are valid.
* ``Model.model_validate(dict)``, ``m.model_copy(update={...})`` (re-validated, unlike
  pydantic), ``m.model_dump()``.
* Errors raise :class:`ValidationError` (a ``ValueError``) naming the field path.
"""

from __future__ import annotations

import dataclasses
import re
import sys
import types
import typing
from collections.abc import Callable
from datetime import time
from enum import Enum
from typing import Any, TypeVar

M = TypeVar("M", bound="BaseModel")
T = TypeVar("T")


class ValidationError(ValueError):
    """Invalid configuration. The message starts with the dotted path of the bad field."""


@dataclasses.dataclass(frozen=True)
class _Constraint:
    gt: float | None = None
    ge: float | None = None
    lt: float | None = None
    le: float | None = None
    pattern: str | None = None

    def check(self, value: Any) -> None:
        if self.gt is not None and not value > self.gt:
            raise ValueError(f"must be > {self.gt}, got {value!r}")
        if self.ge is not None and not value >= self.ge:
            raise ValueError(f"must be >= {self.ge}, got {value!r}")
        if self.lt is not None and not value < self.lt:
            raise ValueError(f"must be < {self.lt}, got {value!r}")
        if self.le is not None and not value <= self.le:
            raise ValueError(f"must be <= {self.le}, got {value!r}")
        if self.pattern is not None and not re.fullmatch(self.pattern, str(value)):
            raise ValueError(f"must match {self.pattern!r}, got {value!r}")


def Field(
    *,
    gt: float | None = None,
    ge: float | None = None,
    lt: float | None = None,
    le: float | None = None,
    pattern: str | None = None,
) -> Any:
    return _Constraint(gt, ge, lt, le, pattern)


def ConfigDict(**_: Any) -> dict[str, Any]:
    return {}


def field_validator(*names: str) -> Callable[[T], T]:
    def mark(fn: T) -> T:
        target: Any = fn.__func__ if isinstance(fn, classmethod) else fn
        target.__field_validator__ = names
        return fn

    return mark


def model_validator(*, mode: str = "after") -> Callable[[T], T]:
    if mode != "after":
        raise NotImplementedError("only mode='after' is supported")

    def mark(fn: T) -> T:
        fn.__model_validator__ = True  # type: ignore[attr-defined]
        return fn

    return mark


def _err(path: str, msg: str) -> ValidationError:
    return ValidationError(f"{path}: {msg}" if path else msg)


def _coerce(value: Any, hint: Any, path: str) -> Any:
    origin = typing.get_origin(hint)
    if origin is typing.Annotated:
        base, *meta = typing.get_args(hint)
        out = _coerce(value, base, path)
        for m in meta:
            if isinstance(m, _Constraint):
                try:
                    m.check(out)
                except ValueError as exc:
                    raise _err(path, str(exc)) from None
        return out
    if origin in (typing.Union, types.UnionType):
        args = typing.get_args(hint)
        if value is None and type(None) in args:
            return None
        non_none = [a for a in args if a is not type(None)]
        if len(non_none) == 1:
            return _coerce(value, non_none[0], path)
        raise _err(path, f"unsupported union {hint}")
    if origin is list:
        if not isinstance(value, list | tuple):
            raise _err(path, f"expected a list, got {type(value).__name__}")
        (item,) = typing.get_args(hint) or (Any,)
        return [_coerce(v, item, f"{path}[{i}]") for i, v in enumerate(value)]
    if origin is dict:
        if not isinstance(value, dict):
            raise _err(path, f"expected a mapping, got {type(value).__name__}")
        k_hint, v_hint = typing.get_args(hint) or (Any, Any)
        return {
            _coerce(k, k_hint, f"{path}.<key>"): _coerce(v, v_hint, f"{path}.{k}")
            for k, v in value.items()
        }
    if hint is Any:
        return value
    if isinstance(hint, type):
        if issubclass(hint, BaseModel):
            if isinstance(value, hint):
                return value
            if not isinstance(value, dict):
                raise _err(path, f"expected a mapping, got {type(value).__name__}")
            return hint._validate(value, path)
        if issubclass(hint, Enum):
            if isinstance(value, hint):
                return value
            try:
                return hint(value)
            except ValueError:
                allowed = ", ".join(repr(m.value) for m in hint)
                raise _err(path, f"{value!r} is not one of {allowed}") from None
        if hint is bool:
            if not isinstance(value, bool):
                raise _err(path, f"expected true/false, got {value!r}")
            return value
        if hint is int:
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise _err(path, f"expected an integer, got {value!r}")
            if isinstance(value, float) and not value.is_integer():
                raise _err(path, f"expected an integer, got {value!r}")
            return int(value)
        if hint is float:
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise _err(path, f"expected a number, got {value!r}")
            return float(value)
        if hint is str:
            if not isinstance(value, str):
                raise _err(path, f"expected text, got {value!r}")
            return value
        if hint is time:
            if isinstance(value, time):
                return value
            if isinstance(value, str):
                try:
                    return time.fromisoformat(value)
                except ValueError:
                    pass
            raise _err(path, f'expected a time like "16:30" (quoted in YAML), got {value!r}')
    return value


_HINTS: dict[type, dict[str, Any]] = {}


class BaseModel:
    """Frozen, keyword-only, validated dataclass base."""

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        dataclasses.dataclass(frozen=True, kw_only=True)(cls)

    @classmethod
    def _type_hints(cls) -> dict[str, Any]:
        hints = _HINTS.get(cls)
        if hints is None:
            module = vars(sys.modules[cls.__module__])
            hints = {}
            for f in dataclasses.fields(cls):  # type: ignore[arg-type]
                ann = f.type
                hints[f.name] = eval(ann, module) if isinstance(ann, str) else ann
            _HINTS[cls] = hints
        return hints

    def __post_init__(self) -> None:
        self._check("")

    def _check(self, path: str) -> None:
        cls = type(self)
        hints = cls._type_hints()
        for f in dataclasses.fields(self):  # type: ignore[arg-type]
            sub = f"{path}.{f.name}" if path else f.name
            object.__setattr__(self, f.name, _coerce(getattr(self, f.name), hints[f.name], sub))
        for attr in dir(cls):
            fn: Any = getattr(cls, attr, None)
            names = getattr(getattr(fn, "__func__", fn), "__field_validator__", None)
            if not names:
                continue
            for name in names:
                sub = f"{path}.{name}" if path else name
                try:
                    object.__setattr__(self, name, fn(getattr(self, name)))
                except ValueError as exc:
                    raise _err(sub, str(exc)) from None
        for attr in dir(cls):
            check: Any = getattr(cls, attr, None)
            if getattr(check, "__model_validator__", False):
                try:
                    check(self)
                except ValueError as exc:
                    if isinstance(exc, ValidationError):
                        raise
                    raise _err(path, str(exc)) from None

    @classmethod
    def _validate(cls, data: dict[str, Any], path: str) -> typing.Self:
        names = {f.name for f in dataclasses.fields(cls)}  # type: ignore[arg-type]
        extra = sorted(set(data) - names)
        if extra:
            raise _err(path, f"unknown field(s) {extra}")
        missing = sorted(
            f.name
            for f in dataclasses.fields(cls)  # type: ignore[arg-type]
            if f.name not in data
            and f.default is dataclasses.MISSING
            and f.default_factory is dataclasses.MISSING
        )
        if missing:
            raise _err(path, f"missing field(s) {missing}")
        obj = cls.__new__(cls)
        for k, v in data.items():
            object.__setattr__(obj, k, v)
        for f in dataclasses.fields(cls):  # type: ignore[arg-type]
            if f.name not in data:
                default = f.default if f.default is not dataclasses.MISSING else f.default_factory()  # type: ignore[misc]
                object.__setattr__(obj, f.name, default)
        obj._check(path)
        return obj

    @classmethod
    def model_validate(cls, data: Any) -> typing.Self:
        if not isinstance(data, dict):
            raise ValidationError(f"expected a mapping for {cls.__name__}")
        return cls._validate(data, "")

    def model_copy(self, update: dict[str, Any] | None = None) -> typing.Self:
        return dataclasses.replace(self, **(update or {}))  # type: ignore[type-var]

    def model_dump(self) -> dict[str, Any]:
        return dataclasses.asdict(self)  # type: ignore[call-overload,no-any-return]
