from django.contrib import admin
from django.contrib.auth.views import LoginView, LogoutView
from django.urls import path

from payments import views

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", views.panel, name="panel"),
    path("login/", LoginView.as_view(template_name="payments/login.html"), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("profile/", views.profile, name="profile"),
    path("statistics/", views.statistics, name="statistics"),
    path("payments/<uuid:payment_id>/diagnostics/", views.payment_diagnostics, name="payment_diagnostics"),
    path("health/", views.health),
    path("api/payments/", views.PaymentsAPIView.as_view()),
    path("api/payments/<uuid:payment_id>/", views.PaymentDetailAPIView.as_view()),
    path("api/payments/<uuid:payment_id>/reconcile/", views.PaymentReconcileAPIView.as_view()),
    path("api/webhooks/psp/", views.PSPWebhookAPIView.as_view()),
]
