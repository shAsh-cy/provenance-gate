"""Errors of the console.

Responsibility: the exception types the console raises at its boundaries. A
``ConsoleError`` is shown to the person at the terminal; a ``GatewayError``
says how a request to the gateway ended. Texts are fixed. This module must not
carry the token, or text received from the gateway, in an exception.
"""

from __future__ import annotations


class ConsoleError(Exception):
    """One plain sentence and the next step, for the terminal."""

    def __init__(self, sentence: str, next_step: str) -> None:
        super().__init__(f"{sentence} {next_step}")
        self.sentence = sentence
        self.next_step = next_step


class GatewayError(Exception):
    """A request to the gateway did not give a usable answer."""


class GatewayUnreachableError(GatewayError):
    """No connection to the gateway: nothing listens, or it stopped answering."""


class GatewayAnswerError(GatewayError):
    """Something answered, but not as the contract says a gateway does."""


class TokenRejectedError(GatewayError):
    """The gateway refused the operator token."""


class UnknownApprovalError(GatewayError):
    """The gateway has no approval with this id."""


class ApprovalNotPendingError(GatewayError):
    """The approval was already resolved or has expired."""


class ApiError(Exception):
    """A refusal sent to the browser as ``{"error": code}``."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
