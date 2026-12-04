import hashlib
import hmac
import logging
import re
import time
import uuid
from functools import lru_cache

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_GET
from redis import Redis
from redis.exceptions import RedisError
from rest_framework.decorators import api_view
from rest_framework.response import Response

from . import services
from .models import Payment, Scenario
from .serializers import Callback, Order, PaymentView

log = logging.getLogger("payments.panel")


@lru_cache(maxsize=1)
def cache():
    return Redis.from_url(settings.REDIS_URL, socket_timeout=0.25, socket_connect_timeout=0.25)


def recent_count():
    try:
        value = cache().get("lab:payments:total")
        if value is not None:
            return int(value)
        total = Payment.objects.count()
        cache().setex("lab:payments:total", 5, total)
        return total
    except RedisError:
        log.warning("redis_unavailable action=panel_count")
        return Payment.objects.count()


@require_GET
def panel(request):
    rows = Payment.objects.order_by("-created")[:30]
    return render(request, "payments/panel.html", {
        "rows": rows, "total": recent_count(), "scenarios": Scenario.choices, "key": uuid.uuid4(),
    })


@api_view(["GET", "POST"])
def payments(request):
    if request.method == "GET":
        return Response(PaymentView(Payment.objects.order_by("-created")[:100], many=True).data)
    key = request.headers.get("Idempotency-Key", "")
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", key):
        return Response({"detail": "Нужен Idempotency-Key из 1–96 символов A–Z, a–z, 0–9, _, ., :, -"}, status=400)
    form = Order(data=request.data)
    form.is_valid(raise_exception=True)
    try:
        payment, created = services.create_payment(key, **form.validated_data)
    except services.Conflict as error:
        return Response({"detail": str(error)}, status=409)
    return Response(PaymentView(payment).data, status=201 if created else 200)


@api_view(["GET"])
def detail(request, payment_id):
    payment = get_object_or_404(Payment, pk=payment_id)
    data = PaymentView(payment).data
    data["history"] = list(payment.entries.order_by("id").values("state", "reason", "created"))
    data["webhooks"] = list(payment.receipt_set.order_by("created").values("event_id", "deliveries"))
    return Response(data)


@api_view(["POST"])
def reconcile(request, payment_id):
    get_object_or_404(Payment, pk=payment_id)
    try:
        services.reconcile(payment_id)
    except services.Conflict as error:
        return Response({"detail": str(error)}, status=409)
    return Response({"detail": "Сверка поставлена в очередь"}, status=202)


@api_view(["POST"])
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
