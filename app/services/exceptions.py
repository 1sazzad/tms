class ServiceError(Exception):
    """Base exception for business service errors."""


class NotFoundError(ServiceError):
    """Requested entity does not exist."""


class ValidationError(ServiceError):
    """Business validation failed."""


class ConflictError(ServiceError):
    """Operation conflicts with the current entity state."""