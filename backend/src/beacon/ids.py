"""The one id generator for rows whose ids appear in URLs."""

import secrets


def new_id() -> str:
    """Return 16 hex characters: unguessable enough for ids that appear in URLs."""
    return secrets.token_hex(8)
