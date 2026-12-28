"""Resolve payment destinations once, before reserving the buyer's funds."""

from django.db.models import Exists, Func, OuterRef, Q, TextField
from django.db.models.functions import Cast

from .errors import Errors
from .models import MerchantAccount, Payment, Role
from .provider_codes import Provider


class InvalidAccount(ValueError):
    pass


def with_usage(merchant):
    # The current FK alone misses reserved destinations and earlier providers
    # after a failover. The frozen route contains the UUID for each provider.
    routed = Func(
        "account_route",
        OuterRef("provider"),
        function="jsonb_extract_path_text",
        output_field=TextField(),
    )
    payments = (
        Payment.objects.filter(merchant=merchant)
        .alias(routed=routed)
        .filter(
            Q(merchant_account_id=OuterRef("pk"))
            | Q(routed=Cast(OuterRef("pk"), TextField()))
        )
    )
    return merchant.provider_accounts.annotate(in_use=Exists(payments))


def bind_accounts(payment):
    if payment.merchant.role != Role.MERCHANT:
        raise InvalidAccount(Errors.INVALID_MERCHANT_ACCOUNT)
    route = payment.provider_route or [payment.provider]
    # Serialize the first assignment with corrections to an unused recipient.
    accounts = MerchantAccount.objects.select_for_update(no_key=True).filter(
        merchant=payment.merchant, provider__in=route
    )
    if payment.requested_account_id:
        # An explicit choice never falls back to another account of the same service.
        accounts = accounts.filter(
            Q(pk=payment.requested_account_id) | ~Q(provider=payment.provider)
        )
    candidates = {code: [] for code in route}
    configured = set()
    for account in accounts:
        configured.add(account.provider)
        if account.active and account.currency in ("", payment.currency):
            candidates[account.provider].append(account)

    for code in route:
        options = candidates[code]
        if code == payment.provider and payment.requested_account_id and not options:
            raise InvalidAccount(Errors.INVALID_MERCHANT_ACCOUNT)
        if options:
            payment.account_route[code] = str(options[0].pk)
            if code == payment.provider:
                payment.merchant_account = options[0]
        elif (
            code in configured or code == Provider.CRYPTO or payment.merchant_account_id
        ):
            # Disabling the last destination must not reopen the legacy charge path.
            raise InvalidAccount(Errors.NO_MERCHANT_ACCOUNT)


def public_options(merchant):
    options = {}
    for account in merchant.provider_accounts.all():
        entries = options.setdefault(account.provider, [])
        if account.active:
            entries.append(
                {
                    "id": str(account.pk),
                    "label": account.label,
                    "currency": account.currency,
                }
            )
    return {
        "id": merchant.pk,
        "display_name": merchant.display_name,
        "accounts": options,
    }
