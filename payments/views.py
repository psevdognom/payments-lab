import hashlib
import hmac
import json
import logging
import math
import re
import time
from datetime import UTC, datetime
from decimal import Decimal
from http import HTTPStatus

from django.conf import settings
from django.contrib.admin.models import ADDITION, CHANGE, LogEntry
from django.contrib.postgres.expressions import ArraySubquery
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, LogoutView
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.core.paginator import InvalidPage, Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, OuterRef, Q, Subquery, Sum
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

from infrastructure.messages import Events
from infrastructure.observability import log_event

from . import (
    balances,
    crypto,
    crypto_gateway,
    diagnostics,
    faults,
    flow,
    flow_report,
    merchant_accounts,
    services,
    topups,
    wallet_activity,
)
from .errors import ErrorCode, Errors
from .flow_codes import Action, FlowOutcome, Idempotency, Node
from .forms import ProfileForm, StatisticsFilter
from .messages import TOPUP_BROKER_CASES, TOPUP_CASES, Labels, PaymentText, TopUpText
from .models import (
    AccountBalance,
    BrokerFault,
    FlowEvent,
    CURRENCIES,
    MerchantAccount,
    Payment,
    Profile,
    Role,
    Scenario,
    State,
    TopUp,
    TopUpState,
    TopUpStep,
)
from .permissions import is_buyer, is_lab_admin, is_merchant
from .provider_codes import (
    MERCHANT_PROVIDER_LABELS,
    PAYMENT_PROVIDER_LABELS,
    TOPUP_PROVIDER_LABELS,
    Provider,
)
from .serializers import (
    AdminOrder,
    AdminTopUpOrder,
    BuyerSelection,
    Callback,
    MerchantAccountView,
    MerchantSelection,
    Order,
    OutageChanges,
    PaymentView,
    SimulatedTransfer,
    TopUpOrder,
    TopUpView,
    WalletDialogEvent,
)
from .statuses import CacheResult, FaultMode, ReceiptMode
from .throttles import MerchantThrottle

log = logging.getLogger("payments.panel")
PAYMENTS_PAGE_SIZE = 100
IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9_.:-]{1,96}")


class HasPaymentAccess(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        return is_lab_admin(user) or (user is not None and hasattr(user, "profile"))


class CanManageMerchantAccounts(BasePermission):
    def has_permission(self, request, view):
        return is_lab_admin(request.user) or is_merchant(request.user)


class HasTopUpAccess(BasePermission):
    message = Errors.TOPUP_ACCESS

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
        raise Http404(Errors.PAGE_NOT_FOUND) from error


def recent_count(account, rows, trace):
    key = f"lab:payments:total:{account.pk}"
    try:
        value = cache.get(key)
    except RedisError as error:
        trace["result"] = CacheResult.FALLBACK
        log_event(
            log,
            logging.WARNING,
            *Events.REDIS_READ_FAILED,
            action="panel_count_read",
            error_type=type(error).__name__,
        )
        return rows.count()
    if value is not None:
        trace["result"] = CacheResult.HIT
        return value

    trace.update(result=CacheResult.MISS, ttl=5)
    total = rows.count()
    try:
        cache.set(key, total, timeout=5)
    except RedisError as error:
        trace["result"] = CacheResult.WRITE_FAILED
        log_event(
            log,
            logging.WARNING,
            *Events.REDIS_WRITE_FAILED,
            action="panel_count_write",
            error_type=type(error).__name__,
        )
    return total


def spa_shell():
    try:
        index = (settings.SPA_BUILD_DIR / "index.html").open("rb")
    except FileNotFoundError:
        return JsonResponse(
            {"detail": Errors.BUILD_FRONTEND}, status=HTTPStatus.SERVICE_UNAVAILABLE
        )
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
        if not isinstance(data, dict) or any(
            not isinstance(data.get(field), str) for field in ("username", "password")
        ):
            return JsonResponse(
                {"detail": Errors.LOGIN_REQUIRED}, status=HTTPStatus.BAD_REQUEST
            )
        form = self.get_form_class()(request, data=data)
        return self.form_valid(form) if form.is_valid() else self.form_invalid(form)

    def form_valid(self, form):
        response = super().form_valid(form)
        if self.request.content_type == "application/json":
            return JsonResponse({"redirect": response.url})
        return response

    def form_invalid(self, form):
        return JsonResponse({"errors": form.errors}, status=HTTPStatus.BAD_REQUEST)


class SPALogoutView(LogoutView):
    def post(self, request, *args, **kwargs):
        response = super().post(request, *args, **kwargs)
        if request.content_type == "application/json":
            return JsonResponse({"redirect": response.url})
        return response


def account_data(account):
    return {
        "id": account.pk,
        "display_name": account.display_name,
        "role": account.role,
        "role_label": account.get_role_display(),
        "username": account.user.get_username(),
    }


@never_cache
@ensure_csrf_cookie
@require_GET
def session_status(request):
    user = request.user
    account = getattr(user, "profile", None)
    return JsonResponse(
        {
            "authenticated": user.is_authenticated,
            "username": user.get_username() if user.is_authenticated else None,
            "administrator": is_lab_admin(user),
            "account": account_data(account) if account is not None else None,
        }
    )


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
            return JsonResponse({"errors": form.errors}, status=HTTPStatus.BAD_REQUEST)
        save_profile(form)
        return redirect("profile")
    return spa_shell()


def breakdown(rows, field, choices):
    counts = {
        row[field]: row["count"]
        for row in rows.order_by().values(field).annotate(count=Count("pk"))
    }
    return [
        {"value": value, "label": label, "count": counts.get(value, 0)}
        for value, label in choices
    ]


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
def merchant_accounts_page(request):
    if not is_lab_admin(request.user):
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
    return (
        Profile.objects.filter(role=role, user__is_active=True)
        .select_related("user")
        .order_by("display_name", "pk")
    )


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
            return Response(
                {"detail": Errors.DISPLAY_NAME_REQUIRED}, status=HTTPStatus.BAD_REQUEST
            )
        form = ProfileForm(request.data, instance=account)
        if not form.is_valid():
            return Response({"errors": form.errors}, status=HTTPStatus.BAD_REQUEST)
        return Response(account_data(save_profile(form)))


class MerchantOptionsAPIView(SPAAPIView):
    def get(self, request):
        if not is_lab_admin(request.user):
            raise PermissionDenied
        return Response([account_data(item) for item in active_accounts(Role.MERCHANT)])


def merchant_account_request(request):
    """Keep the selected owner out of the writable account fields."""
    reading = request.method in ("GET", "HEAD")
    data = request.query_params if reading else request.data
    if not is_lab_admin(request.user):
        if "merchant_id" in request.query_params or (
            isinstance(data, dict) and "merchant_id" in data
        ):
            raise PermissionDenied
        return request.user.profile, data
    if len(request.query_params.getlist("merchant_id")) > (1 if reading else 0):
        raise ValidationError({"merchant_id": [Errors.MERCHANT_SELECTION]})
    selection = MerchantSelection(data=data)
    selection.is_valid(raise_exception=True)
    merchant = selection.validated_data["merchant"]
    return merchant, {key: value for key, value in data.items() if key != "merchant_id"}


def save_merchant_account(request, merchant, data, account=None):
    administrator = is_lab_admin(request.user)
    form = MerchantAccountView(
        account,
        data=data,
        partial=account is not None,
        context={"administrator": administrator},
    )
    form.is_valid(raise_exception=True)
    changed = [
        field
        for field, value in form.validated_data.items()
        if field != "external_id"
        and (account is None or getattr(account, field) != value)
    ]
    try:
        with transaction.atomic():
            saved = form.save(merchant=merchant)
            if administrator and changed:
                # Keep recipient data out of the Django admin change log.
                LogEntry.objects.log_actions(
                    user_id=request.user.pk,
                    queryset=[saved],
                    action_flag=CHANGE if account else ADDITION,
                    change_message=(
                        [{"changed": {"fields": changed}}]
                        if account
                        else [{"added": {}}]
                    ),
                )
    except IntegrityError as error:
        if (
            getattr(getattr(error.__cause__, "diag", None), "constraint_name", None)
            != "merchant_provider_external_id"
        ):
            raise
        return Response(
            {"detail": Errors.DUPLICATE_ACCOUNT}, status=HTTPStatus.CONFLICT
        )
    return Response(form.data, status=HTTPStatus.OK if account else HTTPStatus.CREATED)


class MerchantAccountsAPIView(SPAAPIView):
    permission_classes = [CanManageMerchantAccounts]

    def get(self, request):
        merchant, _ = merchant_account_request(request)
        accounts = merchant_accounts.with_usage(merchant)
        return Response(
            {
                "merchant_id": merchant.pk,
                "accounts": MerchantAccountView(accounts, many=True).data,
                "providers": MERCHANT_PROVIDER_LABELS,
                "currencies": CURRENCIES,
                "receipt_modes": dict(ReceiptMode.choices),
                "networks": crypto.NETWORKS_BY_ASSET,
            }
        )

    def post(self, request):
        merchant, data = merchant_account_request(request)
        return save_merchant_account(request, merchant, data)


class MerchantAccountDetailAPIView(SPAAPIView):
    permission_classes = [CanManageMerchantAccounts]

    @transaction.atomic
    def patch(self, request, account_id):
        merchant, data = merchant_account_request(request)
        account = get_object_or_404(
            MerchantAccount.objects.select_for_update(),
            pk=account_id,
            merchant=merchant,
        )
        # Read usage after acquiring the lock. A concurrent payment may have
        # committed while the lock was pending.
        account.in_use = (
            merchant_accounts.with_usage(merchant)
            .values_list("in_use", flat=True)
            .get(pk=account_id)
        )
        return save_merchant_account(request, merchant, data, account)


def monitor_page(request, rows, search_field):
    query = request.query_params.get("q", "").strip()
    if query:
        rows = rows.filter(
            Q(pk__icontains=query)
            | Q(buyer__display_name__icontains=query)
            | Q(**{search_field: query})
        )
    state = request.query_params.get("state")
    if state:
        rows = rows.filter(state=state)
    return Paginator(rows, 25).get_page(request.query_params.get("page", 1))


def monitor_summary(page, states):
    return {
        "total": page.paginator.count,
        "pages": page.paginator.num_pages,
        "page": page.number,
        "states": dict(states.choices),
    }


class MonitorAPIView(SPAAPIView):
    def get(self, request):
        rows = visible_payments(request.user)
        if provider := request.query_params.get("provider"):
            rows = rows.filter(provider=provider)
        latest = FlowEvent.objects.filter(payment_id=OuterRef("pk")).order_by("-pk")
        rows = ordered_payments(rows).annotate(
            last_event=Subquery(
                latest.annotate(event=JSONObject(action="action", data="data")).values(
                    "event"
                )[:1]
            )
        )
        page = monitor_page(request, rows, "merchant__display_name__icontains")
        for payment in page:
            if payment.last_event:
                payment.last_event["data"] = flow.safe_data(payment.last_event["data"])
        return Response(
            {
                **monitor_summary(page, State),
                "providers": MERCHANT_PROVIDER_LABELS,
                "payments": [
                    {
                        **PaymentView(payment).data,
                        "tracks_balance": payment.tracks_balance,
                        "last_event": payment.last_event,
                    }
                    for payment in page
                ],
            }
        )


def current_topup_step(topup):
    # A completed submission can already have a verification queued.
    if topup.last_step in (
        TopUpStep.Kind.ACCEPTED,
        TopUpStep.Kind.SUBMIT,
        TopUpStep.Kind.VERIFY,
    ):
        job = getattr(topup, "job", None)
        if job and not job.done:
            return job.kind
    return topup.last_step


class TopUpMonitorAPIView(SPAAPIView):
    permission_classes = [HasTopUpAccess]

    def get(self, request):
        rows = TopUp.objects.select_related("buyer__user", "crypto_invoice", "job")
        if is_lab_admin(request.user):
            # The flow API accepts active buyers as the administrator's selection.
            rows = rows.filter(buyer__role=Role.BUYER, buyer__user__is_active=True)
        else:
            rows = rows.filter(buyer=request.user.profile)
        provider = request.query_params.get("provider")
        if provider:
            rows = rows.filter(provider=provider)
        latest = TopUpStep.objects.filter(topup_id=OuterRef("pk")).order_by("-pk")
        rows = rows.annotate(last_step=Subquery(latest.values("kind")[:1])).order_by(
            "-created", "-pk"
        )
        page = monitor_page(request, rows, "buyer__user__username__icontains")
        return Response(
            {
                **monitor_summary(page, TopUpState),
                "providers": TOPUP_PROVIDER_LABELS,
                "networks": crypto.NETWORK_LABELS,
                "steps": dict(TopUpStep.Kind.choices),
                "topups": [
                    {
                        **TopUpView(topup).data,
                        "buyer": account_data(topup.buyer),
                        "current_step": current_topup_step(topup),
                    }
                    for topup in page
                ],
            }
        )


class ServiceFaultsAPIView(SPAAPIView):
    permission_classes = [HasTopUpAccess]

    def get(self, request):
        return Response(
            {
                "services": faults.SERVICES,
                "modes": dict(FaultMode.choices),
                "max_seconds": faults.MAX_SECONDS,
                "server_time": timezone.now(),
                "faults": [
                    {
                        "service": rule.service,
                        "mode": rule.mode,
                        "duration_seconds": rule.duration_seconds,
                        "available_at": rule.available_at,
                    }
                    for rule in faults.current(request.user.pk).values()
                ],
            }
        )

    def post(self, request):
        form = OutageChanges(data=request.data)
        form.is_valid(raise_exception=True)
        faults.configure(request.user.pk, **form.validated_data)
        return self.get(request)


class PanelAPIView(SPAAPIView):
    def get(self, request):
        administrator = is_lab_admin(request.user)
        can_create = administrator or is_buyer(request.user)
        merchants = (
            [
                merchant_accounts.public_options(item)
                for item in active_accounts(Role.MERCHANT).prefetch_related(
                    "provider_accounts"
                )
            ]
            if can_create
            else []
        )
        crypto_enabled = any(
            item["accounts"].get(Provider.CRYPTO) for item in merchants
        )
        rows = visible_payments(request.user)
        page = (
            payment_page(ordered_payments(rows), request.query_params.get("page", 1))
            if administrator
            else None
        )
        cache_trace = {}
        return Response(
            {
                "total": (
                    page.paginator.count
                    if page is not None
                    else recent_count(request.user.profile, rows, cache_trace)
                ),
                "cache": cache_trace,
                "page": (
                    {"number": page.number, "pages": page.paginator.num_pages}
                    if page is not None
                    else None
                ),
                "scenarios": dict(Scenario.choices),
                "providers": (
                    MERCHANT_PROVIDER_LABELS
                    if crypto_enabled
                    else PAYMENT_PROVIDER_LABELS
                ),
                "fault_services": faults.PAYMENT_SERVICES,
                "fault_modes": dict(FaultMode.choices),
                "states": dict(State.choices),
                "currencies": CURRENCIES,
                "can_create": can_create,
                "buyers": (
                    [account_data(item) for item in active_accounts(Role.BUYER)]
                    if administrator
                    else []
                ),
                "merchants": merchants,
            }
        )


class TopUpOptionsAPIView(SPAAPIView):
    permission_classes = [HasTopUpAccess]

    def get(self, request):
        lab = request.query_params.get("lab") == "1"
        administrator = is_lab_admin(request.user)
        if administrator and not lab:
            raise PermissionDenied
        return Response(
            {
                "buyers": (
                    [account_data(item) for item in active_accounts(Role.BUYER)]
                    if administrator
                    else []
                ),
                "currencies": CURRENCIES,
                "fault_services": faults.TOPUP_SERVICES,
                "fault_modes": dict(FaultMode.choices),
                "cases": [
                    {
                        "scenario": scenario,
                        "fault": fault,
                        "label": label,
                        "help": help_text,
                    }
                    for scenario, fault, label, help_text in TOPUP_CASES
                    + (TOPUP_BROKER_CASES if lab else ())
                ],
                "scenarios": {value: label for value, _, label, _ in TOPUP_CASES},
                "providers": TOPUP_PROVIDER_LABELS,
                "crypto_asset_labels": crypto.ASSET_LABELS,
                "crypto_networks": crypto.NETWORKS_BY_ASSET,
                "crypto_network_labels": crypto.NETWORK_LABELS,
                "broker_faults": dict(BrokerFault.choices),
                "states": dict(TopUpState.choices),
                "steps": dict(TopUpStep.Kind.choices),
            }
        )


class StatisticsAPIView(SPAAPIView):
    def get(self, request):
        administrator = is_lab_admin(request.user)
        if not administrator and "profile" in request.query_params:
            raise PermissionDenied
        profiles = []
        if administrator:
            filters = StatisticsFilter(request.query_params)
            field = filters.fields["profile"]
            profiles = [
                {"id": item.pk, "label": field.label_from_instance(item)}
                for item in field.queryset
            ]
            if not filters.is_valid():
                return Response(
                    {"errors": filters.errors, "profiles": profiles},
                    status=HTTPStatus.BAD_REQUEST,
                )
            selected = filters.cleaned_data["profile"]
        else:
            selected = request.user.profile
        rows = (
            payments_for_profile(selected)
            if selected is not None
            else Payment.objects.all()
        )
        states = breakdown(rows, "state", State.choices)
        counts = {row["value"]: row["count"] for row in states}
        succeeded, declined = counts[State.SUCCEEDED], counts[State.DECLINED]
        finalized = succeeded + declined
        amounts = {
            row["currency"]: row["amount"]
            for row in rows.filter(state=State.SUCCEEDED)
            .order_by()
            .values("currency")
            .annotate(amount=Sum("amount"))
        }
        return Response(
            {
                "profiles": profiles,
                "selected_profile": account_data(selected) if selected else None,
                "total": sum(counts.values()),
                "succeeded": succeeded,
                "declined": declined,
                "success_rate": (
                    str(Decimal(succeeded) * 100 / finalized) if finalized else None
                ),
                "states": states,
                "scenarios": breakdown(rows, "scenario", Scenario.choices),
                "amounts": {
                    currency: str(Decimal(amounts.get(currency, 0)).scaleb(-2))
                    for currency in CURRENCIES
                },
            }
        )


class PaymentDiagnosticsAPIView(SPAAPIView):
    def get(self, request, payment_id):
        if not is_lab_admin(request.user):
            raise PermissionDenied
        payment = get_object_or_404(
            Payment.objects.select_related("buyer", "merchant"), pk=payment_id
        )
        psp_status, psp = diagnostics.psp_record(payment.pk)
        audit_status, audit = diagnostics.audit_records(payment.pk)
        return Response(
            {
                "payment": {
                    **PaymentView(payment).data,
                    "key": payment.key,
                    "state_label": payment.get_state_display(),
                    "scenario_label": (
                        faults.describe(
                            payment.fault_service,
                            payment.fault_mode,
                            payment.provider_name,
                        )
                        if payment.fault_service
                        else payment.get_scenario_display()
                    ),
                },
                "entries": list(
                    payment.entries.order_by("pk").values(
                        "id", "state", "reason", "created"
                    )
                ),
                "receipts": list(
                    payment.receipt_set.order_by("created", "pk").values(
                        "event_id", "state", "deliveries", "created"
                    )
                ),
                "jobs": list(
                    payment.job_set.order_by("pk").values(
                        "id", "kind", "generation", "done", "due", "publish_after"
                    )
                ),
                "psp_status": psp_status,
                "psp": psp,
                "audit_status": audit_status,
                "audit": audit,
            }
        )


def unavailable(service, operation=None, rule=None):
    mode = FaultMode.AFTER if operation else FaultMode.BEFORE
    reason = faults.describe(service, mode)
    data = {
        "code": ErrorCode.SERVICE_FAULT,
        "fault_service": service,
        "fault_mode": mode,
    }
    if operation:
        if rule is None:
            faults.record(operation)
        data["operation_id"] = str(operation.pk)
        reason += ". " + Errors.FAULT_AFTER
        flow.record(
            operation,
            Node.WEB,
            Node.CLIENT,
            Action.RESPONSE,
            FlowOutcome.ERROR,
            status_code=HTTPStatus.SERVICE_UNAVAILABLE,
            reason=reason,
        )
    else:
        reason += ". " + (Errors.FAULT_WAIT if rule else Errors.FAULT_BEFORE)
    headers = {}
    if rule:
        data.update(available_at=rule.available_at, server_time=timezone.now())
        headers["Retry-After"] = str(
            max(1, math.ceil((rule.available_at - timezone.now()).total_seconds()))
        )
    return Response(
        {**data, "detail": reason},
        status=HTTPStatus.SERVICE_UNAVAILABLE,
        headers=headers,
    )


def entry_faults(actor_id, order):
    if (
        order["fault_service"] in faults.ENTRY_SERVICES
        and order["fault_mode"] == FaultMode.BEFORE
    ):
        return {}, unavailable(order["fault_service"])
    rules = faults.current(actor_id, [*faults.ENTRY_SERVICES, Node.REDIS])
    blocked = [
        r
        for r in rules.values()
        if r.service in faults.ENTRY_SERVICES and r.available_at
    ]
    if blocked:
        rule = max(blocked, key=lambda r: r.available_at)
        return rules, unavailable(rule.service, rule=rule)
    return rules, None


def order_response(operation, created, serializer, started, rules):
    if created:
        if isinstance(operation, Payment) and (cache_rule := rules.get(Node.REDIS)):
            if cache_rule.available_at:
                faults.record(operation, cache_rule)
            else:
                try:
                    cache.delete(f"lab:payments:total:{operation.buyer_id}")
                except RedisError:
                    log.warning("Redis cache invalidation failed", exc_info=True)
                else:
                    if faults.accepted(cache_rule):
                        faults.record(operation, cache_rule, after=True)
        lost = []
        for service in reversed(faults.ENTRY_SERVICES):
            rule = rules.get(service)
            if faults.accepted(rule):
                faults.record(operation, rule, after=True)
                lost.append(rule)
        if lost:
            rule = max(lost, key=lambda r: r.available_at)
            return unavailable(rule.service, operation, rule)
    if created and operation.fault_service in faults.ENTRY_SERVICES:
        return unavailable(operation.fault_service, operation)
    if created and operation.fault_service == Node.REDIS:
        # The payment counter is advisory. Losing the invalidation must never undo the order.
        if operation.fault_mode == FaultMode.AFTER:
            try:
                cache.delete(f"lab:payments:total:{operation.buyer_id}")
            except RedisError:
                log.warning("Redis cache invalidation failed", exc_info=True)
        faults.record(operation)
    status = HTTPStatus.CREATED if created else HTTPStatus.OK
    data = serializer(operation).data
    flow.record(
        operation,
        Node.WEB,
        Node.CLIENT,
        Action.RESPONSE,
        status_code=status,
        state=operation.state,
        duration_ms=round((timezone.now() - started).total_seconds() * 1000),
    )
    return Response(data, status=status)


def conflict_response(error, order, started):
    operation = error.operation
    data = {"code": ErrorCode.IDEMPOTENCY_CONFLICT, "detail": str(error)}
    if operation is not None:
        # The service resolved this operation inside the caller's buyer/key scope.
        data["operation_id"] = str(operation.pk)
        detail = {
            k: v
            for k, v in order.items()
            if k
            in (
                "amount",
                "currency",
                "scenario",
                "provider",
                "broker_fault",
                "fault_service",
                "fault_mode",
            )
        }
        if isinstance(operation, Payment):
            detail["requested_account_id"] = order.get("merchant_account_id")
        detail["provider_route"] = (
            [order["provider"], *order["fallback_providers"]]
            if order.get("fallback_providers")
            else []
        )
        flow.record(
            operation,
            Node.CLIENT,
            Node.WEB,
            Action.REQUEST,
            at=started,
            method="POST",
            **detail,
        )
        flow.record(
            operation,
            Node.WEB,
            Node.POSTGRES,
            Action.CONFLICT,
            FlowOutcome.ERROR,
            idempotency=Idempotency.CONFLICT,
            changed_fields=", ".join(
                k
                for k, v in detail.items()
                if (
                    operation.requested_provider
                    if k == "provider"
                    else getattr(operation, k)
                )
                != v
            ),
        )
        flow.record(
            operation,
            Node.WEB,
            Node.CLIENT,
            Action.RESPONSE,
            FlowOutcome.ERROR,
            status_code=HTTPStatus.CONFLICT,
            state=operation.state,
        )
    return Response(data, status=HTTPStatus.CONFLICT)


class PaymentFlowAPIView(SPAAPIView):
    def get(self, request, payment_id):
        payment = get_object_or_404(visible_payments(request.user), pk=payment_id)
        return Response(flow_report.report(payment, request.query_params.get("cursor")))


class TopUpFlowAPIView(SPAAPIView):
    permission_classes = [HasTopUpAccess]

    def get(self, request, topup_id):
        topup = get_object_or_404(
            TopUp.objects.select_related("crypto_invoice"),
            pk=topup_id,
            buyer=balance_owner(request),
        )
        return Response(flow_report.report(topup, request.query_params.get("cursor")))


@method_decorator(never_cache, name="dispatch")
class PaymentsAPIView(APIView):
    name = Labels.PAYMENTS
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
            return Response(
                {"detail": Errors.PAYMENT_ACCESS}, status=HTTPStatus.FORBIDDEN
            )
        key = request.headers.get("Idempotency-Key", "")
        if not IDEMPOTENCY_KEY.fullmatch(key):
            return Response(
                {"detail": Errors.INVALID_KEY}, status=HTTPStatus.BAD_REQUEST
            )
        form = (AdminOrder if administrator else Order)(data=request.data)
        form.is_valid(raise_exception=True)
        order = dict(form.validated_data)
        rules, blocked = entry_faults(request.user.pk, order)
        if blocked:
            return blocked
        order["initiated_by_id"] = request.user.pk
        if not administrator:
            order["buyer"] = request.user.profile
        try:
            payment, created = services.create_payment(
                key, submitted_at=started, **order
            )
        except merchant_accounts.InvalidAccount as error:
            return Response(
                {"merchant_account_id": [str(error)]}, status=HTTPStatus.BAD_REQUEST
            )
        except balances.InsufficientFunds as error:
            log_event(log, logging.INFO, *Events.PAYMENT_INSUFFICIENT_FUNDS)
            return Response(
                {"code": ErrorCode.INSUFFICIENT_FUNDS, "detail": str(error)},
                status=HTTPStatus.CONFLICT,
            )
        except services.Conflict as error:
            log_event(log, logging.WARNING, *Events.PAYMENT_IDEMPOTENCY_CONFLICT)
            return conflict_response(error, order, started)
        if not created:
            log_event(
                log, logging.INFO, *Events.PAYMENT_REPLAYED, payment_id=str(payment.pk)
            )
        return order_response(payment, created, PaymentView, started, rules)


@method_decorator(never_cache, name="dispatch")
class BalancesAPIView(APIView):
    http_method_names = ["get", "options"]
    permission_classes = [HasPaymentAccess]

    def get(self, request):
        account = balance_owner(request)
        if account.role not in (Role.BUYER, Role.MERCHANT):
            raise PermissionDenied
        rows = {
            row.currency: row for row in AccountBalance.objects.filter(profile=account)
        }
        return Response(
            [
                (
                    {
                        "currency": currency,
                        "available": str(rows[currency].available),
                        "reserved": str(rows[currency].reserved),
                    }
                    if currency in rows
                    else {"currency": currency, "available": "0", "reserved": "0"}
                )
                for currency in CURRENCIES
            ]
        )


@method_decorator(never_cache, name="dispatch")
class TopUpsAPIView(APIView):
    http_method_names = ["get", "post", "options"]
    permission_classes = [HasTopUpAccess]

    def get(self, request):
        rows = (
            TopUp.objects.filter(buyer=balance_owner(request))
            .select_related("crypto_invoice")
            .order_by("-created", "-pk")
        )
        return Response(TopUpView(rows[:PAYMENTS_PAGE_SIZE], many=True).data)

    def post(self, request):
        started = timezone.now()
        key = request.headers.get("Idempotency-Key", "")
        if not IDEMPOTENCY_KEY.fullmatch(key):
            return Response(
                {"detail": Errors.INVALID_KEY}, status=HTTPStatus.BAD_REQUEST
            )
        administrator = is_lab_admin(request.user)
        form = (AdminTopUpOrder if administrator else TopUpOrder)(data=request.data)
        form.is_valid(raise_exception=True)
        order = dict(form.validated_data)
        rules, blocked = entry_faults(request.user.pk, order)
        if blocked:
            return blocked
        order["initiated_by_id"] = request.user.pk
        if not administrator:
            order["buyer"] = request.user.profile
        try:
            topup, created = topups.create_topup(key, submitted_at=started, **order)
        except topups.InvalidCryptoTopUp as error:
            return Response({"detail": str(error)}, status=HTTPStatus.BAD_REQUEST)
        except services.Conflict as error:
            log_event(log, logging.WARNING, *Events.TOPUP_IDEMPOTENCY_CONFLICT)
            return conflict_response(error, order, started)
        if not created:
            log_event(log, logging.INFO, *Events.TOPUP_REPLAYED, topup_id=str(topup.pk))
        return order_response(topup, created, TopUpView, started, rules)


@method_decorator(never_cache, name="dispatch")
class TopUpDetailAPIView(APIView):
    http_method_names = ["get", "options"]
    permission_classes = [HasTopUpAccess]
    throttle_classes = [MerchantThrottle]

    def get(self, request, topup_id):
        buyer = balance_owner(request)
        steps = TopUpStep.objects.filter(topup_id=OuterRef("pk")).order_by("pk")
        history = ArraySubquery(
            steps.values(
                step=JSONObject(kind="kind", reason="reason", created="created")
            )
        )
        rows = TopUp.objects.select_related("crypto_invoice").annotate(history=history)
        topup = get_object_or_404(rows, buyer=buyer, pk=topup_id)
        data = TopUpView(topup).data
        data["key"] = topup.key
        data["history"] = topup.history
        for step in data["history"]:
            step["reason"] = topup.display_reason(step["reason"])
            if step["kind"] == TopUpStep.Kind.SUBMIT:
                step["label"] = TopUpText.REQUEST.format(provider=topup.provider_name)
            elif step["kind"] == TopUpStep.Kind.VERIFY:
                step["label"] = TopUpText.VERIFY.format(provider=topup.provider_name)
        invoice = getattr(topup, "crypto_invoice", None)
        if invoice:
            data["crypto_invoice"] = {
                "asset": invoice.asset,
                "network": invoice.network,
                "amount": crypto.format_amount(invoice.units, invoice.asset),
                "destination": (
                    invoice.destination if invoice.expires_at is not None else None
                ),
                "expires_at": (
                    datetime.fromtimestamp(invoice.expires_at, UTC).isoformat()
                    if invoice.expires_at
                    else None
                ),
                "transfer_id": invoice.transfer_id or None,
                "confirmations": invoice.confirmations,
                "required_confirmations": crypto.REQUIRED_CONFIRMATIONS[
                    invoice.network
                ],
                "status": crypto.invoice_status(
                    invoice.expires_at,
                    invoice.transfer_id,
                    invoice.confirmations,
                    invoice.network,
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
        return get_object_or_404(
            TopUp.objects.select_related("crypto_invoice"), buyer=buyer, pk=topup_id
        )

    def post(self, request, topup_id):
        topup = self.get_topup(request, topup_id)
        flow.record(
            topup,
            Node.CLIENT,
            Node.WEB,
            Action.REQUEST,
            method="POST",
            route=request.path,
        )
        try:
            response = self.wallet_response(request, topup)
        except (ParseError, UnsupportedMediaType, ValidationError) as error:
            flow.record(
                topup,
                Node.WEB,
                Node.CLIENT,
                Action.RESPONSE,
                FlowOutcome.ERROR,
                status_code=error.status_code,
                route=request.path,
            )
            raise
        flow.record(
            topup,
            Node.WEB,
            Node.CLIENT,
            Action.RESPONSE,
            FlowOutcome.ERROR if response.status_code >= 400 else FlowOutcome.OK,
            status_code=response.status_code,
            route=request.path,
        )
        return response

    def wallet_response(self, request, topup):
        invoice = getattr(topup, "crypto_invoice", None)
        if invoice is None or invoice.expires_at is None:
            return Response(
                {"code": ErrorCode.INVOICE_PENDING, "detail": Errors.INVOICE_PENDING},
                status=HTTPStatus.CONFLICT,
            )
        return self.handle_wallet_request(request, topup)


class WalletActivityAPIView(CryptoWalletAPIView):
    def handle_wallet_request(self, request, topup):
        event = WalletDialogEvent(data=request.data)
        event.is_valid(raise_exception=True)
        wallet_activity.record(topup, request.user.pk, **event.validated_data)
        return Response(status=HTTPStatus.ACCEPTED)


class SimulatedTransferAPIView(CryptoWalletAPIView):
    def handle_wallet_request(self, request, topup):
        try:
            form = SimulatedTransfer(data=request.data)
            form.is_valid(raise_exception=True)
        except (ParseError, UnsupportedMediaType, ValidationError) as error:
            wallet_activity.record_transfer(
                topup, request.user.pk, error.status_code, ErrorCode.INVALID_REQUEST
            )
            raise
        status, result = crypto_gateway.send_transfer(topup, form.validated_data)
        wallet_activity.record_transfer(topup, request.user.pk, status, result)
        if status in (HTTPStatus.OK, HTTPStatus.CREATED):
            return Response({"transfer_id": result}, status=status)
        detail = Errors.TRANSFER[result].format(provider=topup.provider_name)
        return Response({"code": result, "detail": detail}, status=status)


@method_decorator(never_cache, name="dispatch")
class PaymentDetailAPIView(APIView):
    name = Labels.DETAIL
    http_method_names = ["get", "options"]
    permission_classes = [HasPaymentAccess]

    def get(self, request, payment_id):
        payment = get_object_or_404(
            visible_payments(request.user).select_related("buyer", "merchant"),
            pk=payment_id,
        )
        data = PaymentView(payment).data
        if payment.merchant_account_id:
            data["merchant_account_label"] = payment.merchant_account.label
        fields = ["state", "reason", "created"]
        if is_lab_admin(request.user) or payment.buyer_id == request.user.profile.pk:
            fields.append("buyer_balance_after")
        data["history"] = list(payment.entries.order_by("id").values(*fields))
        for entry in data["history"]:
            balance = entry.pop("buyer_balance_after", None)
            if balance is not None:
                entry["buyer_balance_after"] = str(balance)
        data["webhooks"] = list(
            payment.receipt_set.order_by("created").values("event_id", "deliveries")
        )
        if is_lab_admin(request.user):
            data["diagnostics_url"] = reverse("payment_diagnostics", args=[payment.pk])
        return Response(data)


@method_decorator(never_cache, name="dispatch")
class PaymentReconcileAPIView(APIView):
    name = Labels.RECONCILE
    http_method_names = ["post", "options"]
    permission_classes = [HasPaymentAccess]

    def post(self, request, payment_id):
        if is_lab_admin(request.user):
            return Response(
                {"detail": Errors.RECONCILIATION_ACCESS}, status=HTTPStatus.FORBIDDEN
            )
        account = request.user.profile
        payment = get_object_or_404(payments_for_profile(account), pk=payment_id)
        if account.role == Role.BUYER:
            return Response(
                {"detail": Errors.RECONCILIATION_ACCESS}, status=HTTPStatus.FORBIDDEN
            )
        flow.record(
            payment,
            Node.CLIENT,
            Node.WEB,
            Action.RECONCILE,
            method="POST",
            route=request.path,
            state=payment.state,
        )
        try:
            services.reconcile(payment_id)
        except services.Conflict as error:
            flow.record(
                payment,
                Node.WEB,
                Node.CLIENT,
                Action.RESPONSE,
                FlowOutcome.ERROR,
                status_code=HTTPStatus.CONFLICT,
                route=request.path,
            )
            return Response({"detail": str(error)}, status=HTTPStatus.CONFLICT)
        log_event(
            log,
            logging.INFO,
            *Events.PAYMENT_RECONCILE_REQUESTED,
            payment_id=str(payment_id),
        )
        flow.record(
            payment,
            Node.WEB,
            Node.CLIENT,
            Action.RESPONSE,
            status_code=HTTPStatus.ACCEPTED,
            route=request.path,
        )
        return Response(
            {"detail": PaymentText.RECONCILIATION_QUEUED}, status=HTTPStatus.ACCEPTED
        )


class PSPWebhookAPIView(APIView):
    name = Labels.WEBHOOK
    http_method_names = ["post", "options"]
    authentication_classes = []

    def post(self, request):
        stamp = request.headers.get("X-Timestamp", "")
        if (
            not re.fullmatch(r"[0-9]{1,12}", stamp)
            or abs(time.time() - int(stamp)) > 300
        ):
            log_event(
                log,
                logging.WARNING,
                *Events.WEBHOOK_TIMESTAMP_REJECTED,
                reason=ErrorCode.INVALID_TIMESTAMP,
            )
            return Response(status=HTTPStatus.FORBIDDEN)
        expected = hmac.new(
            settings.WEBHOOK_SECRET.encode(),
            stamp.encode() + b"." + request.body,
            hashlib.sha256,
        )
        if not hmac.compare_digest(
            expected.hexdigest().encode(),
            request.headers.get("X-Signature", "").encode(),
        ):
            log_event(
                log,
                logging.WARNING,
                *Events.WEBHOOK_SIGNATURE_REJECTED,
                reason=ErrorCode.INVALID_SIGNATURE,
            )
            return Response(status=HTTPStatus.FORBIDDEN)
        form = Callback(data=request.data)
        form.is_valid(raise_exception=True)
        flow.record(
            {"payment_id": form.validated_data["payment_id"]},
            Node.PSP,
            Node.WEB,
            Action.WEBHOOK,
            signature_valid=True,
            event_id=str(form.validated_data["event_id"]),
            state=form.validated_data["state"],
            method="POST",
            route="/api/webhooks/psp/",
        )
        try:
            fresh = services.accept_event(form.validated_data)
        except Payment.DoesNotExist:
            return Response(status=HTTPStatus.NOT_FOUND)
        except services.Conflict as error:
            flow.record(
                {"payment_id": form.validated_data["payment_id"]},
                Node.WEB,
                Node.PSP,
                Action.WEBHOOK_CONFLICT,
                FlowOutcome.ERROR,
                status_code=HTTPStatus.CONFLICT,
                reason=str(error),
            )
            log_event(
                log,
                logging.WARNING,
                *Events.WEBHOOK_CONFLICT,
                event_id=str(form.validated_data["event_id"]),
                payment_id=str(form.validated_data["payment_id"]),
                state=str(form.validated_data["state"]),
                reason=str(error),
            )
            return Response({"detail": str(error)}, status=HTTPStatus.CONFLICT)
        return Response({"duplicate": not fresh})


def health(request):
    return JsonResponse({"ok": True})
