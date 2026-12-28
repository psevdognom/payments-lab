"""Synthetic, account-scoped credentials for the local PSP only."""

import hmac


def lab_token(secret, provider, account_id, *, purpose="receipt"):
    scope = f"lab-receipts/v1/{purpose}/{provider}/{account_id}"
    return hmac.digest(secret.encode(), scope.encode(), "sha256").hex()
