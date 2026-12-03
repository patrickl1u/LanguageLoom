"""Safe, typed errors exposed by administrator application services."""

from __future__ import annotations


class AdministrationError(Exception):
    """Base class for failures safe to map at transport boundaries."""


class AdministrationValidationError(AdministrationError):
    """Administrator input failed validation."""


class AdministrationNotFoundError(AdministrationError):
    """The requested canonical resource does not exist."""


class AdministrationConflictError(AdministrationError):
    """The requested mutation conflicts with current state."""


class AdministrationForbiddenError(AdministrationError):
    """The actual administrator may not perform the requested mutation."""


class AdministrationBusyError(AdministrationError):
    """A concurrent owner must finish before the mutation can proceed."""
