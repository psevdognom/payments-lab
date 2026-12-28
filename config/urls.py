from django.conf import settings
from django.contrib import admin
from django.contrib.staticfiles.views import serve
from django.urls import path
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_safe

from payments import views

cached_static = require_safe(cache_control(public=True, max_age=300)(serve))

urlpatterns = [
    path(
        f"{settings.STATIC_URL.lstrip('/')}<path:path>",
        cached_static,
        {"insecure": True},
    ),
    path("admin/", admin.site.urls),
    path("", views.panel, name="panel"),
    path("monitor/", views.panel, name="monitor"),
    path("monitor/topups/", views.topup_page, {"lab": True}, name="topup_monitor"),
    path("api/monitor/", views.MonitorAPIView.as_view(), name="monitor_api"),
    path(
        "api/monitor/topups/",
        views.TopUpMonitorAPIView.as_view(),
        name="topup_monitor_api",
    ),
    path("topups/", views.topup_page, name="topup_page"),
    path("topups/lab/", views.topup_page, {"lab": True}, name="topup_lab"),
    path("login/", views.SPALoginView.as_view(), name="login"),
    path("logout/", views.SPALogoutView.as_view(), name="logout"),
    path("profile/", views.profile, name="profile"),
    path(
        "merchant-accounts/",
        views.merchant_accounts_page,
        name="merchant_accounts_page",
    ),
    path("statistics/", views.statistics, name="statistics"),
    path(
        "payments/<uuid:payment_id>/diagnostics/",
        views.payment_diagnostics,
        name="payment_diagnostics",
    ),
    path("health/", views.health),
    path("api/session/", views.session_status, name="session_status"),
    path("api/profile/", views.ProfileAPIView.as_view(), name="profile_api"),
    path(
        "api/service-faults/",
        views.ServiceFaultsAPIView.as_view(),
        name="service_faults",
    ),
    path(
        "api/merchant-accounts/",
        views.MerchantAccountsAPIView.as_view(),
        name="merchant_accounts",
    ),
    path(
        "api/merchant-accounts/merchants/",
        views.MerchantOptionsAPIView.as_view(),
        name="merchant_options",
    ),
    path(
        "api/merchant-accounts/<uuid:account_id>/",
        views.MerchantAccountDetailAPIView.as_view(),
        name="merchant_account",
    ),
    path("api/panel/", views.PanelAPIView.as_view(), name="panel_api"),
    path("api/statistics/", views.StatisticsAPIView.as_view(), name="statistics_api"),
    path(
        "api/topup-options/", views.TopUpOptionsAPIView.as_view(), name="topup_options"
    ),
    path("api/balances/", views.BalancesAPIView.as_view(), name="balances"),
    path("api/topups/", views.TopUpsAPIView.as_view(), name="topups"),
    path(
        "api/topups/<uuid:topup_id>/",
        views.TopUpDetailAPIView.as_view(),
        name="topup_detail",
    ),
    path(
        "api/topups/<uuid:topup_id>/flow/",
        views.TopUpFlowAPIView.as_view(),
        name="topup_flow",
    ),
    path(
        "api/topups/<uuid:topup_id>/wallet-activity/",
        views.WalletActivityAPIView.as_view(),
        name="wallet_activity",
    ),
    path(
        "api/topups/<uuid:topup_id>/simulate-transfer/",
        views.SimulatedTransferAPIView.as_view(),
        name="simulate_transfer",
    ),
    path("api/payments/", views.PaymentsAPIView.as_view()),
    path("api/payments/<uuid:payment_id>/", views.PaymentDetailAPIView.as_view()),
    path(
        "api/payments/<uuid:payment_id>/flow/",
        views.PaymentFlowAPIView.as_view(),
        name="payment_flow",
    ),
    path(
        "api/payments/<uuid:payment_id>/reconcile/",
        views.PaymentReconcileAPIView.as_view(),
    ),
    path(
        "api/payments/<uuid:payment_id>/diagnostics/",
        views.PaymentDiagnosticsAPIView.as_view(),
        name="diagnostics_api",
    ),
    path("api/webhooks/psp/", views.PSPWebhookAPIView.as_view()),
]
