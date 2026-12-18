from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Final

from uyerip.services.errors import InvalidInputError

SCHEMA_VERSION: Final = 1


class _Required:
    """Marks a key without a default."""


REQUIRED: Final = _Required()


class Reader:
    """Read typed values from a JSON-compatible mapping and report bad input."""

    def __init__(self, data: object, what: str) -> None:
        if not isinstance(data, Mapping) or not all(isinstance(key, str) for key in data):
            raise InvalidInputError(f"{what}: expected an object, got {type(data).__name__}")
        self._data: Mapping[str, object] = data
        self._what = what

    def has(self, key: str) -> bool:
        """Report whether the key is present."""
        return key in self._data

    def get(self, key: str) -> object:
        """Return the raw value of a required key."""
        return self._value(key, REQUIRED)

    def check_schema(self) -> None:
        """Reject a missing or unsupported schema version."""
        version = self._value("schema_version", REQUIRED)
        if version != SCHEMA_VERSION or isinstance(version, bool):
            raise InvalidInputError(
                f"{self._what}: unsupported schema_version {version!r}, expected {SCHEMA_VERSION}"
            )

    def error(self, key: str, message: str) -> InvalidInputError:
        """Build an error for one key."""
        return InvalidInputError(f"{self._what}.{key}: {message}")

    def _value(self, key: str, default: object) -> object:
        if key in self._data:
            return self._data[key]
        if isinstance(default, _Required):
            raise self.error(key, "missing")
        return default

    def text(self, key: str, default: str | _Required = REQUIRED) -> str:
        """Read a string."""
        return self._as_text(key, self._value(key, default))

    def _as_text(self, key: str, value: object) -> str:
        if not isinstance(value, str):
            raise self.error(key, f"expected a string, got {value!r}")
        return value

    def optional_text(self, key: str, default: str | _Required | None = REQUIRED) -> str | None:
        """Read a string or null."""
        value = self._value(key, default)
        return None if value is None else self._as_text(key, value)

    def integer(self, key: str, default: int | _Required = REQUIRED) -> int:
        """Read an integer; booleans are rejected."""
        return self._as_integer(key, self._value(key, default))

    def _as_integer(self, key: str, value: object) -> int:
        if not isinstance(value, int) or isinstance(value, bool):
            raise self.error(key, f"expected an integer, got {value!r}")
        return value

    def optional_integer(self, key: str, default: int | _Required | None = REQUIRED) -> int | None:
        """Read an integer or null."""
        value = self._value(key, default)
        return None if value is None else self._as_integer(key, value)

    def flag(self, key: str, default: bool | _Required = REQUIRED) -> bool:
        """Read a boolean."""
        value = self._value(key, default)
        if not isinstance(value, bool):
            raise self.error(key, f"expected a boolean, got {value!r}")
        return value

    def items(self, key: str) -> list[object]:
        """Read a list."""
        value = self._value(key, REQUIRED)
        if not isinstance(value, list):
            raise self.error(key, f"expected a list, got {value!r}")
        return value

    def texts(self, key: str, default: tuple[str, ...] | _Required = REQUIRED) -> tuple[str, ...]:
        """Read a list of strings."""
        if not self.has(key) and not isinstance(default, _Required):
            return default
        values = self.items(key)
        if not all(isinstance(value, str) for value in values):
            raise self.error(key, f"expected a list of strings, got {values!r}")
        return tuple(str(value) for value in values)

    def child(self, key: str) -> Reader:
        """Read a nested object."""
        return Reader(self._value(key, REQUIRED), f"{self._what}.{key}")

    def choice[E: StrEnum](self, key: str, enum: type[E], default: E | _Required = REQUIRED) -> E:
        """Read a member of a string enum by value."""
        value = self._value(key, default)
        for member in enum:
            if value == member.value:
                return member
        allowed = ", ".join(member.value for member in enum)
        raise self.error(key, f"expected one of {allowed}, got {value!r}")

    def optional_choice[E: StrEnum](self, key: str, enum: type[E]) -> E | None:
        """Read a member of a string enum or null."""
        return None if self._value(key, REQUIRED) is None else self.choice(key, enum)

    def timestamp(self, key: str) -> datetime:
        """Read a timezone-aware ISO 8601 timestamp."""
        value = self.text(key)
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise self.error(key, f"expected an ISO 8601 timestamp, got {value!r}") from None
        if parsed.tzinfo is None:
            raise self.error(key, f"timestamp {value!r} has no time zone")
        return parsed

    def optional_path(self, key: str, default: Path | _Required | None = REQUIRED) -> Path | None:
        """Read a path or null."""
        value = self._value(key, default)
        if value is None or isinstance(value, Path):
            return value
        text = self._as_text(key, value)
        if not text:
            raise self.error(key, "expected a non-empty path")
        return Path(text)
