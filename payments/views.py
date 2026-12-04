import hashlib
import hmac
import logging
import re
import time
import uuid
from decimal import Decimal
from functools import lru_cache

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods
from redis import Redis
from redis.exceptions import RedisError
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from . import services
from .forms import ProfileForm
from .models import CURRENCIES, Payment, Profile, Role, Scenario, State
from .serializers import Callback, Order, PaymentView

log = logging.getLogger("payments.panel")


@lru_cache(maxsize=1)
def cache():
    return Redis.from_url(settings.REDIS_URL, socket_timeout=0.25, socket_connect_timeout=0.25)


class HasProfile(BasePermission):
    def has_permission(self, request, view):
        return request.user is not None and hasattr(request.user, "profile")


def visible_payments(account):
    if account.role == Role.BUYER:
        return Payment.objects.filter(buyer=account)
    return Payment.objects.filter(merchant=account)


def recent_count(account, rows):
    key = f"lab:payments:total:{account.pk}"
    try:
        value = cache().get(key)
        if value is not None:
            return int(value)
        total = rows.count()
        cache().setex(key, 5, total)
        return total
    except RedisError:
        log.warning("redis_unavailable action=panel_count")
        return rows.count()


@never_cache
@login_required
@require_GET
def panel(request):
    account = get_object_or_404(Profile, user=request.user)
    rows = visible_payments(account)
    return render(request, "payments/panel.html", {
        "account": account, "rows": rows.select_related("buyer", "merchant").order_by("-created", "-pk")[:100],
        "total": recent_count(account, rows), "scenarios": Scenario.choices, "states": State.choices,
        "currencies": CURRENCIES, "key": uuid.uuid4(),
        "merchants": Profile.objects.filter(role=Role.MERCHANT, user__is_active=True).order_by("display_name", "pk")
        if account.role == Role.BUYER else (),
    })


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def profile(request):
    account = get_object_or_404(Profile, user=request.user)
    form = ProfileForm(request.POST if request.method == "POST" else None, instance=account)
    if request.method == "POST" and form.is_valid():
        account.display_name = form.cleaned_data["display_name"]
        account.save(update_fields=["display_name"])
        request.session["profile_saved"] = True
        return redirect("profile")
    return render(request, "payments/profile.html", {
        "account": account, "form": form, "saved": request.session.pop("profile_saved", False),
    })


def breakdown(rows, field, choices):
    counts = {row[field]: row["count"] for row in rows.order_by().values(field).annotate(count=Count("pk"))}
    return [(label, counts.get(value, 0)) for value, label in choices]


@never_cache
@login_required
@require_GET
def statistics(request):
    account = get_object_or_404(Profile, user=request.user)
    rows = visible_payments(account)
    states = breakdown(rows, "state", State.choices)
    state_counts = dict(states)
    succeeded = state_counts[State.SUCCEEDED.label]
    declined = state_counts[State.DECLINED.label]
    finalized = succeeded + declined
    amounts = {
        row["currency"]: row["amount"]
        for row in rows.filter(state=State.SUCCEEDED).order_by().values("currency").annotate(amount=Sum("amount"))
    }
    return render(request, "payments/statistics.html", {
        "account": account, "total": sum(state_counts.values()), "succeeded": succeeded, "declined": declined,
        "success_rate": Decimal(succeeded) * 100 / finalized if finalized else None,
        "states": states, "scenarios": breakdown(rows, "scenario", Scenario.choices),
        "amounts": [(currency, Decimal(amounts.get(currency, 0)).scaleb(-2)) for currency in CURRENCIES],
    })


@never_cache
@api_view(["GET", "POST"])
@permission_classes([HasProfile])
def payments(request):
    account = request.user.profile
    if request.method == "GET":
        rows = visible_payments(account).select_related("buyer", "merchant").order_by("-created", "-pk")[:100]
        return Response(PaymentView(rows, many=True).data)
    if account.role != Role.BUYER:
        return Response({"detail": "Создание платежа доступно покупателю"}, status=403)
    key = request.headers.get("Idempotency-Key", "")
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", key):
        return Response({"detail": "Нужен Idempotency-Key из 1–96 символов A–Z, a–z, 0–9, _, ., :, -"}, status=400)
    form = Order(data=request.data)
    form.is_valid(raise_exception=True)
    try:
        payment, created = services.create_payment(key, buyer=account, **form.validated_data)
    except services.Conflict as error:
        return Response({"detail": str(error)}, status=409)
    return Response(PaymentView(payment).data, status=201 if created else 200)


@never_cache
@api_view(["GET"])
@permission_classes([HasProfile])
def detail(request, payment_id):
    payment = get_object_or_404(visible_payments(request.user.profile).select_related("buyer", "merchant"), pk=payment_id)
    data = PaymentView(payment).data
    data["history"] = list(payment.entries.order_by("id").values("state", "reason", "created"))
    data["webhooks"] = list(payment.receipt_set.order_by("created").values("event_id", "deliveries"))
    return Response(data)


@never_cache
@api_view(["POST"])
@permission_classes([HasProfile])
def reconcile(request, payment_id):
    account = request.user.profile
    get_object_or_404(visible_payments(account), pk=payment_id)
    if account.role == Role.BUYER:
        return Response({"detail": "Сверка доступна мерчанту"}, status=403)
    try:
        services.reconcile(payment_id)
    except services.Conflict as error:
        return Response({"detail": str(error)}, status=409)
    return Response({"detail": "Сверка поставлена в очередь"}, status=202)


@api_view(["POST"])
@authentication_classes([])
def webhook(request):
    stamp = request.headers.get("X-Timestamp", "")
    if not re.fullmatch(r"[0-9]{1,12}", stamp) or abs(time.time() - int(stamp)) > 300:
        return Response(status=403)
    expected = hmac.new(settings.WEBHOOK_SECRET.encode(), stamp.encode() + b"." + request.body, hashlib.sha256)
    if not hmac.compare_digest(expected.hexdigest().encode(), request.headers.get("X-Signature", "").encode()):
        return Response(status=403)
    form = Callback(data=request.data)
    form.is_valid(raise_exception=True)
    try:
        fresh = services.accept_event(form.validated_data)
    except Payment.DoesNotExist:
        return Response(status=404)
    except services.Conflict as error:
        log.warning("webhook_conflict event=%s reason=%s", form.validated_data["event_id"], error)
        return Response({"detail": str(error)}, status=409)
    return Response({"duplicate": not fresh})


def health(request):
    return JsonResponse({"ok": True})
