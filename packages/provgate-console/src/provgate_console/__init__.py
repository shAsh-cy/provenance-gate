"""The local web console of Provenance Gate.

Responsibility: serve the built web app and a small API for one operator on
this machine, hold the operator token, and relay the gateway's live events and
approvals (ADR 0078). It must not import the gateway's code, decide or approve
anything on its own, or let the token reach the browser.
"""

__version__ = "0.1.0"
