"""Custom exception types used by the LaMetric Python client."""


class LaMetricApiError(Exception):
    """Base exception for all errors raised by this LaMetric client."""


class LaMetricConnectionError(LaMetricApiError):
    """Raised when the client cannot connect to the LaMetric device or API."""


class LaMetricAuthenticationError(LaMetricApiError):
    """Raised when authentication with the LaMetric API fails."""


class LaMetricUnsupportedError(LaMetricApiError):
    """Raised when an operation is not supported by the target device or API."""


class LaMetricNotFoundError(LaMetricUnsupportedError):
    """Requested resource does not exist."""


class LaMetricPrivateApiError(LaMetricApiError):
    """Raised for errors from the undocumented local private API (``/api/v1``)."""

    def __init__(self, message: str, status: int | None = None) -> None:
        """Keep the HTTP status (if any) alongside the error message."""
        super().__init__(message)
        self.status = status


class LaMetricPrivateApiAuthError(LaMetricPrivateApiError, LaMetricAuthenticationError):
    """Raised when the private API rejects the configured key/password."""


class LaMetricPrivateApiConnectionError(
    LaMetricPrivateApiError, LaMetricConnectionError
):
    """Raised when the private API device cannot be reached or times out."""
