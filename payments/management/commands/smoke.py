import os
import time
import uuid
from getpass import getpass
from http import HTTPStatus

import requests
from django.conf import settings
from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError

from payments.flow_codes import Action
from payments.management.messages import CommandErrors, CommandText
from payments.models import FlowEvent, Profile, Role, Scenario, State
from payments.provider_codes import Outcome
from payments.statuses import DOUBLE_DELIVERY
from payments.tasks import audit_client


def early_webhook_complete(payment_id, view):
    events = FlowEvent.objects.filter(payment_id=payment_id)
    if view.get("merchant_account_id"):
        if not events.filter(action=Action.DUPLICATE).exists():
            return False
        if (
            not view["checks"]
            or not view["provider_status"]
            or events.filter(action=Action.SETTLED).count() != 1
            or sum("buyer_balance_after" in entry for entry in view["history"]) != 1
        ):
            raise CommandError(CommandErrors.EARLY_WEBHOOK)
        return True
    if not events.filter(action=Action.STALE).exists():
        return False
    actions = [Action.SETTLED, Action.DUPLICATE, Action.PSP_RESULT]
    trace = list(
        events.filter(action__in=actions)
        .order_by("created", "pk")
        .values_list("action", flat=True)
    )
    if (
        trace != actions
        or not events.filter(
            action=Action.PSP_RESULT, data__result=Outcome.TIMEOUT
        ).exists()
        or view["checks"] != 0
        or sum("buyer_balance_after" in entry for entry in view["history"]) != 1
    ):
        raise CommandError(CommandErrors.EARLY_WEBHOOK)
    return True


class Command(BaseCommand):
    help = CommandText.SMOKE

    def add_arguments(self, parser):
        parser.add_argument("--buyer", default="demo-buyer-1")
        parser.add_argument("--merchant", default="demo-merchant-1")

    def handle(self, *args, **options):
        root = "http://web:8000"
        session = requests.Session()
        try:
            buyer = Profile.objects.get(
                user__username=options["buyer"], role=Role.BUYER
            )
            merchant = Profile.objects.get(
                user__username=options["merchant"], role=Role.MERCHANT
            )
        except Profile.DoesNotExist as error:
            raise CommandError(CommandErrors.ACCOUNTS_REQUIRED) from error
        prompt = CommandText.PASSWORD_PROMPT.format(username=buyer.user.username)
        password = os.getenv("LAB_SMOKE_PASSWORD") or getpass(prompt)
        login = root + "/login/"
        session.get(login, timeout=5).raise_for_status()
        signed_in = session.post(
            login,
            data={
                "username": buyer.user.username,
                "password": password,
                "csrfmiddlewaretoken": session.cookies["csrftoken"],
            },
            timeout=5,
        )
        signed_in.raise_for_status()
        identity = session.get(root + "/api/session/", timeout=5)
        identity.raise_for_status()
        panel = session.get(root + "/api/panel/", timeout=5)
        panel.raise_for_status()
        if (
            identity.json()["account"]["id"] != buyer.pk
            or not panel.json()["can_create"]
            or cache.get(f"lab:payments:total:{buyer.pk}") is None
        ):
            raise CommandError(CommandErrors.PANEL_UNAVAILABLE)
        session.headers["X-CSRFToken"] = session.cookies["csrftoken"]
        payments = {}
        for scenario in Scenario.values:
            data = dict(
                amount=12500, currency="RUB", scenario=scenario, merchant_id=merchant.pk
            )
            headers = {"Idempotency-Key": str(uuid.uuid4())}
            url = root + "/api/payments/"
            first = session.post(url, json=data, headers=headers, timeout=5)
            first.raise_for_status()
            replay = session.post(url, json=data, headers=headers, timeout=5)
            conflict = session.post(
                url, json={**data, "amount": 100}, headers=headers, timeout=5
            )
            payment_id = first.json()["id"]
            expected = (
                HTTPStatus.CREATED,
                HTTPStatus.OK,
                payment_id,
                HTTPStatus.CONFLICT,
            )
            if (
                first.status_code,
                replay.status_code,
                replay.json()["id"],
                conflict.status_code,
            ) != expected:
                raise CommandError(CommandErrors.IDEMPOTENCY)
            payments[scenario] = payment_id
        end = time.monotonic() + 90
        while payments and time.monotonic() < end:
            for scenario, payment_id in list(payments.items()):
                view = session.get(
                    f"{root}/api/payments/{payment_id}/", timeout=5
                ).json()
                expected = (
                    State.DECLINED if scenario == Scenario.DECLINE else State.SUCCEEDED
                )
                if view["state"] != expected:
                    continue
                if (
                    scenario in DOUBLE_DELIVERY
                    and sum(hook["deliveries"] for hook in view["webhooks"]) < 2
                ):
                    continue
                response = session.get(
                    f"{settings.PSP_URL}/charges/{payment_id}", timeout=3
                )
                response.raise_for_status()
                ledger = response.json()
                posts = 2 if scenario in (Scenario.ERROR, Scenario.LIMIT) else 1
                if (
                    ledger["debits"] != int(expected == State.SUCCEEDED)
                    or ledger["posts"] != posts
                ):
                    raise CommandError(
                        CommandErrors.COUNTER_MISMATCH.format(
                            scenario=scenario, ledger=ledger
                        )
                    )
                if (
                    scenario in (Scenario.TIMEOUT, Scenario.ERROR)
                    and view["checks"] < 1
                ):
                    raise CommandError(
                        CommandErrors.NO_CHECK.format(operation=scenario)
                    )
                if scenario in DOUBLE_DELIVERY and len(view["webhooks"]) != 1:
                    raise CommandError(CommandErrors.DUPLICATE_WEBHOOK)
                if scenario == Scenario.EARLY_WEBHOOK and not early_webhook_complete(
                    payment_id, view
                ):
                    continue
                collection = audit_client().payments.audit
                if collection.count_documents({"payment_id": payment_id}) != len(
                    view["history"]
                ):
                    continue
                self.stdout.write(
                    CommandText.RESULT.format(
                        scenario=scenario,
                        state=expected,
                        posts=posts,
                        debits=ledger["debits"],
                        checks=view["checks"],
                        payment_id=payment_id,
                    )
                )
                del payments[scenario]
            if payments:
                time.sleep(0.6)
        if payments:
            raise CommandError(CommandErrors.TIMEOUT.format(payments=payments))
