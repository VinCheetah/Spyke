from typing import Generic, TypeVar

from spyke.infrastructure.ffvb.dto import Record

T_RecordType = TypeVar("T_RecordType", bound=Record)

class ValidationError(Exception):
    """Custom exception for validation errors."""

    def __init__(self, message: str, errors: list[str] | None = None):
        super().__init__(message)
        self.errors = errors or []


class ValidationResult:
    """Class to hold the result of a validation."""

    def __init__(self, is_valid: bool, errors: list[str] | None = None):
        self.is_valid = is_valid
        self.errors = errors or []


class BaseValidator():
    """Base class for validators."""

    def validate(self, *records: Record) -> ValidationResult:
        """Validate a record.

        Args:
            *records (Record): The records to validate.

        Returns:
            ValidationResult: The result of the validation.
        """
        raise NotImplementedError("Subclasses must implement the validate method.")
