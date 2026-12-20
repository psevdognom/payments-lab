from django.db import transaction

from .errors import Errors
from .models import AccountBalance, State

MAX_BALANCE = 2**63 - 1


class InsufficientFunds(Exception):
    pass


class BalanceLimitExceeded(ValueError):
    pass


def _lock_balance(profile_id, currency):
    balance, _ = AccountBalance.objects.select_for_update().get_or_create(
        profile_id=profile_id,
        currency=currency,
    )
    return balance


@transaction.atomic
def fund(profile, currency, amount):
    if amount < 1:
        raise ValueError(Errors.INVALID_FUNDING_AMOUNT)
    balance = _lock_balance(profile.pk, currency)
    if balance.available + balance.reserved + amount > MAX_BALANCE:
        raise BalanceLimitExceeded(Errors.BALANCE_LIMIT)
    balance.available += amount
    balance.save(update_fields=["available"])
    return balance.available


def reserve(payment):
    buyer = _lock_balance(payment.buyer_id, payment.currency)
    if buyer.available < payment.amount:
        raise InsufficientFunds(Errors.INSUFFICIENT_FUNDS)
    buyer.available -= payment.amount
    buyer.reserved += payment.amount
    buyer.save(update_fields=["available", "reserved"])


def settle(payment, state):
    if state == State.DECLINED:
        buyer = _lock_balance(payment.buyer_id, payment.currency)
        buyer.reserved -= payment.amount
        buyer.available += payment.amount
        buyer.save(update_fields=["available", "reserved"])
        return

    # Acquire both account locks in the same order for every transfer.
    rows = {
        profile_id: _lock_balance(profile_id, payment.currency)
        for profile_id in sorted({payment.buyer_id, payment.merchant_id})
    }
    buyer = rows[payment.buyer_id]
    merchant = rows[payment.merchant_id]
    buyer.reserved -= payment.amount
    buyer.save(update_fields=["reserved"])
    merchant.available += payment.amount
    merchant.save(update_fields=["available"])
    return buyer.available + buyer.reserved
