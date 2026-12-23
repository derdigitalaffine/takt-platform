"""Explicit, customer-safe domain validation; never expose arbitrary exception details."""


class ResourceInputError(ValueError):
    """Only construct with deliberately composed, public-safe validation text."""

    def __init__(self, public_message: str):
        super().__init__(public_message)
        self.public_message = public_message


def public_message(error: Exception) -> str:
    if isinstance(error, ResourceInputError):
        return error.public_message
    return "Die Angaben oder Preisregeln konnten nicht sicher geprüft werden. Bitte erneut prüfen oder die Verwaltung kontaktieren."
