"""The errors of the Grohe cloud client.

The client tells apart what the caller has to react to differently: credentials that are
no longer valid (log in again), a request the cloud slows down (keep what is known and
wait), a cloud that cannot be reached (try again later), and a request it refuses.
"""

from __future__ import annotations


class CloudError(Exception):
    """Base class of everything the client raises."""


class CloudAuthError(CloudError):
    """The cloud does not accept the credentials: a wrong password, or a refresh token that is no longer valid."""


class CloudThrottledError(CloudError):
    """The cloud slows this client down although the request and the token are fine (HTTP 429, or a 403 deny)."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        """Keep the wait the cloud asked for, in seconds, when it named one."""
        super().__init__(message)
        self.retry_after = retry_after


class CloudConnectionError(CloudError):
    """The cloud could not be reached, did not answer in time, or has a problem of its own (HTTP 5xx)."""


class CloudResponseError(CloudError):
    """The cloud answered something that this client does not understand."""


class CloudRejectedError(CloudResponseError):
    """The cloud refused a request with an HTTP 4xx status that is neither about the login nor about throttling."""

    def __init__(self, message: str, status: int) -> None:
        """Keep the HTTP status that the cloud answered."""
        super().__init__(message)
        self.status = status


class ApplianceNotFoundError(CloudError):
    """The dashboard of the account has no appliance with the given id."""
