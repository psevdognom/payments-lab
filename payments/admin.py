from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html

from .messages import Labels
from .models import Entry, Job, Payment, Profile, Receipt
from .permissions import is_lab_admin


class PaymentDataAdmin(admin.ModelAdmin):
    actions = None

    def has_module_permission(self, request):
        return is_lab_admin(request.user)

    def has_view_permission(self, request, obj=None):
        return is_lab_admin(request.user)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return (
            tuple(field.name for field in self.model._meta.fields)
            + self.readonly_fields
        )


@admin.register(Profile)
class ProfileAdmin(PaymentDataAdmin):
    list_display = ("display_name", "role", "user")
    list_filter = ("role",)
    list_select_related = ("user",)
    search_fields = ("display_name", "user__username")


@admin.register(Payment)
class PaymentAdmin(PaymentDataAdmin):
    list_display = (
        "id",
        "buyer",
        "merchant",
        "amount",
        "currency",
        "scenario",
        "state",
        "created",
    )
    list_filter = ("state", "scenario", "merchant")
    list_select_related = ("buyer", "merchant")
    search_fields = ("=id",)
    ordering = ("-created", "-pk")
    readonly_fields = ("diagnostics_link",)

    @admin.display(description=Labels.DIAGNOSTICS)
    def diagnostics_link(self, payment):
        return format_html(
            '<a href="{}">{}</a>',
            reverse("payment_diagnostics", args=[payment.pk]),
            Labels.OPEN_DIAGNOSTICS,
        )


@admin.register(Entry)
class EntryAdmin(PaymentDataAdmin):
    list_display = ("id", "payment_id", "state", "reason", "created")
    search_fields = ("=payment__id",)
    list_filter = ("state",)


@admin.register(Receipt)
class ReceiptAdmin(PaymentDataAdmin):
    list_display = ("event_id", "payment_id", "state", "deliveries", "created")
    search_fields = ("=payment__id", "=event_id")


@admin.register(Job)
class JobAdmin(PaymentDataAdmin):
    list_display = (
        "id",
        "payment_id",
        "topup_id",
        "wallet_activity_id",
        "kind",
        "done",
        "due",
        "publish_after",
    )
    search_fields = ("=payment__id", "=topup__id", "=wallet_activity__topup__id")
    list_filter = ("kind", "done")
