"""Domain errors. Their messages are safe to show to the client (and the LLM).

Anything that is *not* a BankError is treated as an internal error: it is logged with a
stack trace server-side and the client only sees a generic message, so SQL, hostnames or
other internals never leak into a model's context.
"""


class BankError(Exception):
    """An expected, client-facing error (validation, not found, refused)."""


class NotFoundError(BankError):
    pass


class ValidationError(BankError):
    pass


class PaymentRefusedError(BankError):
    """A payment action was refused by policy (e.g. executing an unapproved draft)."""
