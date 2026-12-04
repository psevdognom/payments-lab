from django.urls import path

from payments import views

urlpatterns = [
    path("", views.panel),
    path("health/", views.health),
    path("api/payments/", views.payments),
    path("api/payments/<uuid:payment_id>/", views.detail),
    path("api/payments/<uuid:payment_id>/reconcile/", views.reconcile),
    path("api/webhooks/psp/", views.webhook),
]
