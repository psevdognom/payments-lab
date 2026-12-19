import hashlib
import hmac
import json
import logging
import re
import time
from datetime import UTC, datetime
from decimal import Decimal

from django.conf import settings
from django.contrib.postgres.expressions import ArraySubquery
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, LogoutView
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.core.paginator import InvalidPage, Paginator
from django.db.models import Count, OuterRef, Sum
from django.db.models.functions import JSONObject
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_http_methods
from redis.exceptions import RedisError
from rest_framework.exceptions import ParseError, UnsupportedMediaType, ValidationError
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from infrastructure.observability import log_event

from . import balances, crypto, crypto_gateway, diagnostics, flow, flow_report, services, topups, wallet_activity
from .forms import ProfileForm, StatisticsFilter
from .models import (
    AccountBalance, BrokerFault, CURRENCIES, Payment, Profile, Role, Scenario, State, TopUp, TopUpState, TopUpStep,
    WalletActivity,
)
from .permissions import is_buyer, is_lab_admin
from .provider_codes import TOPUP_PROVIDER_LABELS
from .serializers import (
    AdminOrder, AdminTopUpOrder, BuyerSelection, Callback, Order, PaymentView, SimulatedTransfer, TopUpOrder, TopUpView,
    WalletDialogEvent,
)
from .throttles import MerchantThrottle

log = logging.getLogger("payments.panel")
PAYMENTS_PAGE_SIZE = 100
IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9_.:-]{1,96}")
INVALID_KEY = "Нужен Idempotency-Key из 1–96 символов A–Z, a–z, 0–9, _, ., :, -"
TOPUP_CASES = (
    (Scenario.SUCCESS, BrokerFault.NONE, "Успех", "После подтверждения и сверки сумма поступает на баланс."),
    (Scenario.DECLINE, BrokerFault.NONE, "Отказ", "Оплата отклонена. Баланс остаётся прежним."),
    (Scenario.TIMEOUT, BrokerFault.NONE, "Таймаут после оплаты", "Ответ на POST теряется. Воркер проверяет поступление отдельным GET."),
)
TOPUP_BROKER_CASES = (
    (Scenario.SUCCESS, BrokerFault.SUBMIT, BrokerFault.SUBMIT.label,
     "Заявка остаётся в очереди. Через шесть секунд relay сможет отправить задание на оплату."),
    (Scenario.SUCCESS, BrokerFault.VERIFY, BrokerFault.VERIFY.label,
     "Оплата принята. Через шесть секунд relay сможет отправить задание на сверку и зачисление."),
)


class HasPaymentAccess(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        return is_lab_admin(user) or (user is not None and hasattr(user, "profile"))


class HasTopUpAccess(BasePermission):
    message = "Пополнение доступно покупателю и администратору"

    def has_permission(self, request, view):
        return is_buyer(request.user) or is_lab_admin(request.user)


def balance_owner(request):
    if not is_lab_admin(request.user):
        return request.user.profile
    selection = BuyerSelection(data=request.query_params)
    selection.is_valid(raise_exception=True)
    return selection.validated_data["buyer"]


def payments_for_profile(account):
    if account.role == Role.BUYER:
        return Payment.objects.filter(buyer=account)
    return Payment.objects.filter(merchant=account)


def visible_payments(user):
    if is_lab_admin(user):
        return Payment.objects.all()
    return payments_for_profile(user.profile)


def ordered_payments(rows):
    return rows.select_related("buyer", "merchant").order_by("-created", "-pk")


def payment_page(rows, number):
    try:
        return Paginator(rows, PAYMENTS_PAGE_SIZE).page(number)
    except InvalidPage as error:
        raise Http404("Страница платежей не найдена") from error


def recent_count(account, rows, trace):
    key = f"lab:payments:total:{account.pk}"
    try:
        value = cache.get(key)
    except RedisError as error:
        trace["result"] = "fallback"
        log_event(log, logging.WARNING, "redis_unavailable", "Redis panel cache read failed",
                  action="panel_count_read", error_type=type(error).__name__)
        return rows.count()
    if value is not None:
        trace["result"] = "hit"
        return value

    trace.update(result="miss", ttl=5)
    total = rows.count()
    try:
        cache.set(key, total, timeout=5)
    except RedisError as error:
        trace["result"] = "write_failed"
        log_event(log, logging.WARNING, "redis_unavailable", "Redis panel cache write failed",
                  action="panel_count_write", error_type=type(error).__name__)
    return total


def spa_shell():
    try:
        index = (settings.SPA_BUILD_DIR / "index.html").open("rb")
    except FileNotFoundError:
        return JsonResponse({"detail": "Соберите интерфейс командой npm --prefix frontend run build."}, status=503)
    return FileResponse(index, content_type="text/html; charset=utf-8")


class SPALoginView(LoginView):
    @method_decorator(ensure_csrf_cookie)
    def get(self, request, *args, **kwargs):
        return spa_shell()

    def post(self, request, *args, **kwargs):
        if request.content_type != "application/json":
            return super().post(request, *args, **kwargs)
        try:
            data = json.loads(request.body)
        except ValueError:
            data = None
        if not isinstance(data, dict) or any(not isinstance(data.get(field), str) for field in ("username", "password")):
            return JsonResponse({"detail": "Введите имя пользователя и пароль."}, status=400)
        form = self.get_form_class()(request, data=data)
        return self.form_valid(form) if form.is_valid() else self.form_invalid(form)

    def form_valid(self, form):
        response = super().form_valid(form)
        if self.request.content_type == "application/json":
            return JsonResponse({"redirect": response.url})
        return response

    def form_invalid(self, form):
        return JsonResponse({"errors": form.errors}, status=400)


class SPALogoutView(LogoutView):
    def post(self, request, *args, **kwargs):
        response = super().post(request, *args, **kwargs)
        if request.content_type == "application/json":
            return JsonResponse({"redirect": response.url})
        return response


def account_data(account):
    return {"id": account.pk, "display_name": account.display_name, "role": account.role,
            "role_label": account.get_role_display(), "username": account.user.get_username()}


@never_cache
@ensure_csrf_cookie
@require_GET
def session_status(request):
    user = request.user
    account = getattr(user, "profile", None)
    return JsonResponse({
        "authenticated": user.is_authenticated,
        "username": user.get_username() if user.is_authenticated else None,
        "administrator": is_lab_admin(user),
        "account": account_data(account) if account is not None else None,
    })


@never_cache
@login_required
@require_GET
def panel(request):
    if not is_lab_admin(request.user) and not hasattr(request.user, "profile"):
        raise Http404
    return spa_shell()


@never_cache
@login_required
@require_GET
def topup_page(request, lab=False):
    if not (lab and is_lab_admin(request.user)) and not is_buyer(request.user):
        raise PermissionDenied
    return spa_shell()


def save_profile(form):
    account = form.instance
    account.display_name = form.cleaned_data["display_name"]
    account.save(update_fields=["display_name"])
    return account


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def profile(request):
    account = get_object_or_404(Profile, user=request.user)
    if request.method == "POST":
        form = ProfileForm(request.POST, instance=account)
        if not form.is_valid():
            return JsonResponse({"errors": form.errors}, status=400)
        save_profile(form)
        return redirect("profile")
    return spa_shell()


def breakdown(rows, field, choices):
    counts = {row[field]: row["count"] for row in rows.order_by().values(field).annotate(count=Count("pk"))}
    return [{"value": value, "label": label, "count": counts.get(value, 0)} for value, label in choices]


@never_cache
@login_required
@require_GET
def statistics(request):
    if not is_lab_admin(request.user):
        if not hasattr(request.user, "profile"):
            raise Http404
        if "profile" in request.GET:
            raise PermissionDenied
    return spa_shell()


@never_cache
@login_required
@require_GET
def payment_diagnostics(request, payment_id):
    if not is_lab_admin(request.user):
        raise PermissionDenied
    return spa_shell()


def active_accounts(role):
    return Profile.objects.filter(role=role, user__is_active=True).select_related("user").order_by("display_name", "pk")


class SPAAPIView(APIView):
    permission_classes = [HasPaymentAccess]

    @method_decorator(never_cache)
    def dispatch(self, request, *args, **kwargs):
        return super().dispatch(request, *args, **kwargs)


class ProfileAPIView(SPAAPIView):
    def get(self, request):
        return Response(account_data(get_object_or_404(Profile, user=request.user)))

    def post(self, request):
        account = get_object_or_404(Profile, user=request.user)
        if not isinstance(request.data, dict):
            return Response({"detail": "Укажите отображаемое имя."}, status=400)
        form = ProfileForm(request.data, instance=account)
        if not form.is_valid():
            return Response({"errors": form.errors}, status=400)
        return Response(account_data(save_profile(form)))


class PanelAPIView(SPAAPIView):
    def get(self, request):
        administrator = is_lab_admin(request.user)
        can_create = administrator or is_buyer(request.user)
        rows = visible_payments(request.user)
        page = payment_page(ordered_payments(rows), request.query_params.get("page", 1)) if administrator else None
        cache_trace = {}
        return Response({
            "total": page.paginator.count if page is not None else recent_count(request.user.profile, rows, cache_trace),
            "cache": cache_trace,
            "page": {"number": page.number, "pages": page.paginator.num_pages} if page is not None else None,
            "scenarios": dict(Scenario.choices),
            "states": dict(State.choices),
            "currencies": CURRENCIES,
            "can_create": can_create,
            "buyers": [account_data(item) for item in active_accounts(Role.BUYER)] if administrator else [],
            "merchants": [{"id": item.pk, "display_name": item.display_name}
                          for item in active_accounts(Role.MERCHANT)] if can_create else [],
        })


class TopUpOptionsAPIView(SPAAPIView):
    permission_classes = [HasTopUpAccess]

    def get(self, request):
        lab = request.query_params.get("lab") == "1"
        administrator = is_lab_admin(request.user)
        if administrator and not lab:
            raise PermissionDenied
        return Response({
            "buyers": [account_data(item) for item in active_accounts(Role.BUYER)] if administrator else [],
            "currencies": CURRENCIES,
            "cases": [{"scenario": scenario, "fault": fault, "label": label, "help": help_text}
                      for scenario, fault, label, help_text in TOPUP_CASES + (TOPUP_BROKER_CASES if lab else ())],
            "scenarios": {value: label for value, _, label, _ in TOPUP_CASES},
            "providers": TOPUP_PROVIDER_LABELS,
            "crypto_asset_labels": crypto.ASSET_LABELS,
            "crypto_networks": crypto.NETWORKS_BY_ASSET,
            "crypto_network_labels": crypto.NETWORK_LABELS,
            "broker_faults": dict(BrokerFault.choices),
            "states": dict(TopUpState.choices),
            "steps": dict(TopUpStep.Kind.choices),
        })


class StatisticsAPIView(SPAAPIView):
    def get(self, request):
        administrator = is_lab_admin(request.user)
        if not administrator and "profile" in request.query_params:
            raise PermissionDenied
        profiles = []
        if administrator:
            filters = StatisticsFilter(request.query_params)
            field = filters.fields["profile"]
            profiles = [{"id": item.pk, "label": field.label_from_instance(item)} for item in field.queryset]
            if not filters.is_valid():
                return Response({"errors": filters.errors, "profiles": profiles}, status=400)
            selected = filters.cleaned_data["profile"]
        else:
            selected = request.user.profile
        rows = payments_for_profile(selected) if selected is not None else Payment.objects.all()
        states = breakdown(rows, "state", State.choices)
        counts = {row["value"]: row["count"] for row in states}
        succeeded, declined = counts[State.SUCCEEDED], counts[State.DECLINED]
        finalized = succeeded + declined
        amounts = {
            row["currency"]: row["amount"]
            for row in rows.filter(state=State.SUCCEEDED).order_by().values("currency").annotate(amount=Sum("amount"))
        }
        return Response({
            "profiles": profiles, "selected_profile": account_data(selected) if selected else None,
            "total": sum(counts.values()), "succeeded": succeeded, "declined": declined,
            "success_rate": str(Decimal(succeeded) * 100 / finalized) if finalized else None,
            "states": states, "scenarios": breakdown(rows, "scenario", Scenario.choices),
            "amounts": {currency: str(Decimal(amounts.get(currency, 0)).scaleb(-2)) for currency in CURRENCIES},
        })


class PaymentDiagnosticsAPIView(SPAAPIView):
    def get(self, request, payment_id):
        if not is_lab_admin(request.user):
            raise PermissionDenied
        payment = get_object_or_404(Payment.objects.select_related("buyer", "merchant"), pk=payment_id)
        psp_status, psp = diagnostics.psp_record(payment.pk)
        audit_status, audit = diagnostics.audit_records(payment.pk)
        return Response({
            "payment": {**PaymentView(payment).data, "key": payment.key,
                        "state_label": payment.get_state_display(), "scenario_label": payment.get_scenario_display()},
            "entries": list(payment.entries.order_by("pk").values("id", "state", "reason", "created")),
            "receipts": list(payment.receipt_set.order_by("created", "pk").values("event_id", "state", "deliveries", "created")),
            "jobs": list(payment.job_set.order_by("pk").values("id", "kind", "generation", "done", "due", "publish_after")),
            "psp_status": psp_status, "psp": psp, "audit_status": audit_status, "audit": audit,
        })


def order_response(operation, created, serializer, started):
    status = 201 if created else 200
    data = serializer(operation).data
    flow.record(operation, "web", "client", "response", status_code=status, state=operation.state,
                duration_ms=round((timezone.now() - started).total_seconds() * 1000))
    return Response(data, status=status)


def conflict_response(error, order, started):
    operation = error.operation
    data = {"code": "idempotency_conflict", "detail": str(error)}
    if operation is not None:
        # The service resolved this operation inside the caller's buyer/key scope.
        data["operation_id"] = str(operation.pk)
        detail = {k: v for k, v in order.items() if k in ("amount", "currency", "scenario", "provider", "broker_fault")}
        flow.record(operation, "client", "web", "request", at=started, method="POST", **detail)
        flow.record(operation, "web", "postgres", "conflict", "error", idempotency="conflict",
                    changed_fields=", ".join(k for k, v in detail.items() if getattr(operation, k) != v))
        flow.record(operation, "web", "client", "response", "error", status_code=409, state=operation.state)
    return Response(data, status=409)


class PaymentFlowAPIView(SPAAPIView):
    def get(self, request, payment_id):
        payment = get_object_or_404(visible_payments(request.user), pk=payment_id)
        return Response(flow_report.report(payment, request.query_params.get("cursor")))


class TopUpFlowAPIView(SPAAPIView):
    permission_classes = [HasTopUpAccess]

    def get(self, request, topup_id):
        topup = get_object_or_404(TopUp.objects.select_related("crypto_invoice"),
                                  pk=topup_id, buyer=balance_owner(request))
        return Response(flow_report.report(topup, request.query_params.get("cursor")))


@method_decorator(never_cache, name="dispatch")
class PaymentsAPIView(APIView):
    name = "Payments"
    http_method_names = ["get", "post", "options"]
    permission_classes = [HasPaymentAccess]
    throttle_classes = [MerchantThrottle]

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        if hasattr(request, "limit_trace"):
            response["X-Lab-Limit"] = json.dumps(request.limit_trace)
        return response

    def get(self, request):
        rows = ordered_payments(visible_payments(request.user))
        if is_lab_admin(request.user):
            rows = payment_page(rows, request.query_params.get("page", 1)).object_list
        else:
            rows = rows[:PAYMENTS_PAGE_SIZE]
        return Response(PaymentView(rows, many=True).data)

    def post(self, request):
        started = timezone.now()
        administrator = is_lab_admin(request.user)
        if not administrator and request.user.profile.role != Role.BUYER:
            return Response({"detail": "Создание платежа доступно покупателю"}, status=403)
        key = request.headers.get("Idempotency-Key", "")
        if not IDEMPOTENCY_KEY.fullmatch(key):
            return Response({"detail": INVALID_KEY}, status=400)
        form = (AdminOrder if administrator else Order)(data=request.data)
        form.is_valid(raise_exception=True)
        order = dict(form.validated_data)
        if not administrator:
            order["buyer"] = request.user.profile
        try:
            payment, created = services.create_payment(key, submitted_at=started, **order)
        except balances.InsufficientFunds as error:
            log_event(log, logging.INFO, "payment_insufficient_funds", "Payment rejected for insufficient funds")
            return Response({"code": "insufficient_funds", "detail": str(error)}, status=409)
        except services.Conflict as error:
            log_event(log, logging.WARNING, "payment_idempotency_conflict", "Payment idempotency conflict")
            return conflict_response(error, order, started)
        if not created:
            log_event(log, logging.INFO, "payment_replayed", "Payment request replayed", payment_id=str(payment.pk))
        return order_response(payment, created, PaymentView, started)


@method_decorator(never_cache, name="dispatch")
class BalancesAPIView(APIView):
    http_method_names = ["get", "options"]
    permission_classes = [HasPaymentAccess]

    def get(self, request):
        account = balance_owner(request)
        if account.role not in (Role.BUYER, Role.MERCHANT):
            raise PermissionDenied
        rows = {row.currency: row for row in AccountBalance.objects.filter(profile=account)}
        return Response([
            {"currency": currency, "available": str(rows[currency].available), "reserved": str(rows[currency].reserved)}
            if currency in rows else {"currency": currency, "available": "0", "reserved": "0"}
            for currency in CURRENCIES
        ])


@method_decorator(never_cache, name="dispatch")
class TopUpsAPIView(APIView):
    http_method_names = ["get", "post", "options"]
    permission_classes = [HasTopUpAccess]

    def get(self, request):
        rows = TopUp.objects.filter(buyer=balance_owner(request)).select_related("crypto_invoice").order_by("-created", "-pk")
        return Response(TopUpView(rows[:PAYMENTS_PAGE_SIZE], many=True).data)

    def post(self, request):
        started = timezone.now()
        key = request.headers.get("Idempotency-Key", "")
        if not IDEMPOTENCY_KEY.fullmatch(key):
            return Response({"detail": INVALID_KEY}, status=400)
        administrator = is_lab_admin(request.user)
        form = (AdminTopUpOrder if administrator else TopUpOrder)(data=request.data)
        form.is_valid(raise_exception=True)
        order = dict(form.validated_data)
        if not administrator:
            order["buyer"] = request.user.profile
        try:
            topup, created = topups.create_topup(key, submitted_at=started, **order)
        except topups.InvalidCryptoTopUp as error:
            return Response({"detail": str(error)}, status=400)
        except services.Conflict as error:
            log_event(log, logging.WARNING, "topup_idempotency_conflict", "Top-up idempotency conflict")
            return conflict_response(error, order, started)
        if not created:
            log_event(log, logging.INFO, "topup_replayed", "Top-up request replayed", topup_id=str(topup.pk))
        return order_response(topup, created, TopUpView, started)


@method_decorator(never_cache, name="dispatch")
class TopUpDetailAPIView(APIView):
    http_method_names = ["get", "options"]
    permission_classes = [HasTopUpAccess]
    throttle_classes = [MerchantThrottle]

    def get(self, request, topup_id):
        buyer = balance_owner(request)
        steps = TopUpStep.objects.filter(topup_id=OuterRef("pk")).order_by("pk")
        history = ArraySubquery(steps.values(step=JSONObject(kind="kind", reason="reason", created="created")))
        rows = TopUp.objects.select_related("crypto_invoice").annotate(history=history)
        topup = get_object_or_404(rows, buyer=buyer, pk=topup_id)
        data = TopUpView(topup).data
        data["key"] = topup.key
        data["history"] = topup.history
        for step in data["history"]:
            step["reason"] = topup.display_reason(step["reason"])
            if step["kind"] == TopUpStep.Kind.SUBMIT:
                step["label"] = f"Запрос к {topup.provider_name}"
            elif step["kind"] == TopUpStep.Kind.VERIFY:
                step["label"] = f"Сверка с {topup.provider_name}"
        invoice = getattr(topup, "crypto_invoice", None)
        if invoice:
            data["crypto_invoice"] = {
                "asset": invoice.asset,
                "network": invoice.network,
                "amount": crypto.format_amount(invoice.units, invoice.asset),
                "destination": invoice.destination if invoice.expires_at is not None else None,
                "expires_at": datetime.fromtimestamp(invoice.expires_at, UTC).isoformat() if invoice.expires_at else None,
                "transfer_id": invoice.transfer_id or None,
                "confirmations": invoice.confirmations,
                "required_confirmations": crypto.REQUIRED_CONFIRMATIONS[invoice.network],
                "status": crypto.invoice_status(
                    invoice.expires_at, invoice.transfer_id, invoice.confirmations, invoice.network,
                    expired=topup.state == TopUpState.EXPIRED,
                ),
            }
        return Response(data)


@method_decorator(never_cache, name="dispatch")
class CryptoWalletAPIView(APIView):
    http_method_names = ["post", "options"]
    permission_classes = [HasTopUpAccess]
    throttle_classes = [MerchantThrottle]

    def get_topup(self, request, topup_id):
        buyer = balance_owner(request)
        return get_object_or_404(TopUp.objects.select_related("crypto_invoice"), buyer=buyer, pk=topup_id)

    def post(self, request, topup_id):
        topup = self.get_topup(request, topup_id)
        invoice = getattr(topup, "crypto_invoice", None)
        if invoice is None or invoice.expires_at is None:
            return Response({"code": "invoice_pending", "detail": "Криптосчёт ещё недоступен"}, status=409)
        return self.handle_wallet_request(request, topup)


class WalletActivityAPIView(CryptoWalletAPIView):
    def handle_wallet_request(self, request, topup):
        event = WalletDialogEvent(data=request.data)
        event.is_valid(raise_exception=True)
        wallet_activity.record(topup, request.user.pk, **event.validated_data)
        return Response(status=202)


class SimulatedTransferAPIView(CryptoWalletAPIView):
    def handle_wallet_request(self, request, topup):
        kind = WalletActivity.Kind.TRANSFER
        try:
            form = SimulatedTransfer(data=request.data)
            form.is_valid(raise_exception=True)
        except (ParseError, UnsupportedMediaType, ValidationError) as error:
            wallet_activity.record(topup, request.user.pk, kind, http_status=error.status_code,
                                   outcome="invalid_request")
            raise
        status, result = crypto_gateway.send_transfer(topup, form.validated_data)
        if status in (200, 201):
            wallet_activity.record(topup, request.user.pk, kind, http_status=status,
                                   outcome="accepted" if status == 201 else "replayed", transfer_id=result)
            return Response({"transfer_id": result}, status=status)
        wallet_activity.record(topup, request.user.pk, kind, http_status=status, outcome=result)
        messages = {
            "invoice_missing": f"{topup.provider_name} · счёт не найден",
            "invoice_expired": "Срок счёта истёк",
            "transfer_mismatch": "Актив, сеть, адрес или сумма не совпадают со счётом",
            "unavailable": f"{topup.provider_name} · нет связи. Повторите перевод с теми же реквизитами",
        }
        return Response({"code": result, "detail": messages[result]}, status=status)


@method_decorator(never_cache, name="dispatch")
class PaymentDetailAPIView(APIView):
    name = "Detail"
    http_method_names = ["get", "options"]
    permission_classes = [HasPaymentAccess]

    def get(self, request, payment_id):
        payment = get_object_or_404(visible_payments(request.user).select_related("buyer", "merchant"), pk=payment_id)
        data = PaymentView(payment).data
        data["history"] = list(payment.entries.order_by("id").values("state", "reason", "created"))
        data["webhooks"] = list(payment.receipt_set.order_by("created").values("event_id", "deliveries"))
        if is_lab_admin(request.user):
            data["diagnostics_url"] = reverse("payment_diagnostics", args=[payment.pk])
        return Response(data)


@method_decorator(never_cache, name="dispatch")
class PaymentReconcileAPIView(APIView):
    name = "Reconcile"
    http_method_names = ["post", "options"]
    permission_classes = [HasPaymentAccess]

    def post(self, request, payment_id):
        if is_lab_admin(request.user):
            return Response({"detail": "Сверка доступна мерчанту"}, status=403)
        account = request.user.profile
        get_object_or_404(payments_for_profile(account), pk=payment_id)
        if account.role == Role.BUYER:
            return Response({"detail": "Сверка доступна мерчанту"}, status=403)
        try:
            services.reconcile(payment_id)
        except services.Conflict as error:
            return Response({"detail": str(error)}, status=409)
        log_event(log, logging.INFO, "payment_reconcile_requested", "Payment reconciliation requested",
                  payment_id=str(payment_id))
        return Response({"detail": "Сверка поставлена в очередь"}, status=202)


class PSPWebhookAPIView(APIView):
    name = "Webhook"
    http_method_names = ["post", "options"]
    authentication_classes = []

    def post(self, request):
        stamp = request.headers.get("X-Timestamp", "")
        if not re.fullmatch(r"[0-9]{1,12}", stamp) or abs(time.time() - int(stamp)) > 300:
            log_event(log, logging.WARNING, "webhook_rejected", "Webhook timestamp rejected", reason="invalid_timestamp")
            return Response(status=403)
        expected = hmac.new(settings.WEBHOOK_SECRET.encode(), stamp.encode() + b"." + request.body, hashlib.sha256)
        if not hmac.compare_digest(expected.hexdigest().encode(), request.headers.get("X-Signature", "").encode()):
            log_event(log, logging.WARNING, "webhook_rejected", "Webhook signature rejected", reason="invalid_signature")
            return Response(status=403)
        form = Callback(data=request.data)
        form.is_valid(raise_exception=True)
        flow.record({"payment_id": form.validated_data["payment_id"]}, "psp", "web", "webhook",
                    signature_valid=True, event_id=str(form.validated_data["event_id"]),
                    state=form.validated_data["state"], method="POST", route="/api/webhooks/psp/")
        try:
            fresh = services.accept_event(form.validated_data)
        except Payment.DoesNotExist:
            return Response(status=404)
        except services.Conflict as error:
            flow.record({"payment_id": form.validated_data["payment_id"]}, "web", "psp", "webhook_conflict",
                        "error", status_code=409, reason=str(error))
            log_event(log, logging.WARNING, "webhook_conflict", "Webhook delivery conflicted with payment state",
                      event_id=str(form.validated_data["event_id"]), payment_id=str(form.validated_data["payment_id"]),
                      state=str(form.validated_data["state"]), reason=str(error))
            return Response({"detail": str(error)}, status=409)
        return Response({"duplicate": not fresh})


def health(request):
    return JsonResponse({"ok": True})
