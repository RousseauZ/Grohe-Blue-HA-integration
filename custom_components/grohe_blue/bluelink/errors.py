"""Errors of the bluelink package."""

from __future__ import annotations


class BluelinkError(Exception):
    """Base class of every error the package raises."""


class DeviceNotFoundError(BluelinkError):
    """No Bluetooth adapter or proxy sees the appliance right now."""


class ConnectError(BluelinkError):
    """The appliance was seen but did not accept a connection.

    The appliance takes one connection at a time, so the most common cause is
    the Grohe app on a phone being connected to it.
    """


class ConnectionLostError(BluelinkError):
    """The connection broke while a command was underway."""


class NoResponseError(BluelinkError):
    """The command was written but the appliance did not answer in time."""


class CredentialsError(BluelinkError):
    """The stored user id or preshared key cannot sign a command."""


class BusyError(BluelinkError):
    """A dispense was refused, not sent: another command is on its way.

    As in grohe_blue_dial, one command is in flight at a time, and a second
    dispense is refused rather than queued. A stop is never refused.
    """


class StillPouringError(BusyError):
    """A dispense was refused, not sent: the last one is predicted to be still pouring."""
