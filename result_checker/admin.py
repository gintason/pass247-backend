from django.contrib import admin, messages

from . import services
from .models import ResultCheckerOrder


@admin.register(ResultCheckerOrder)
class ResultCheckerOrderAdmin(admin.ModelAdmin):
    list_display = ['reference', 'user', 'provider', 'plan_name', 'quantity', 'amount',
                    'status', 'email_sent', 'created_at']
    list_filter = ['status', 'provider', 'email_sent', 'created_at']
    search_fields = ['reference', 'vtu_reference', 'user__username', 'user__email', 'email', 'profile_id']
    readonly_fields = [f.name for f in ResultCheckerOrder._meta.fields]
    actions = ['retry_fulfilment', 'resend_email']

    def has_add_permission(self, request):
        return False

    @admin.action(description='Retry: confirm payment / fetch PIN from vtu.ng')
    def retry_fulfilment(self, request, queryset):
        done = 0
        for order in queryset:
            if order.status == order.STATUS_PENDING_PAYMENT:
                services.confirm_payment(order)
                order.refresh_from_db()
            if order.status == order.STATUS_FAILED and not order.vtu_reference:
                # Rejected before vtu.ng created a transaction (e.g. low wallet
                # balance): safe to buy again with the same idempotency key.
                order.status = order.STATUS_PAID
                order.save(update_fields=['status'])
            order = services.fulfil(order)
            done += order.status == order.STATUS_COMPLETED
        messages.info(request, f'{done} of {queryset.count()} order(s) completed.')

    @admin.action(description='Re-send PIN email')
    def resend_email(self, request, queryset):
        sent = 0
        for order in queryset.filter(status=ResultCheckerOrder.STATUS_COMPLETED):
            services.send_pins_email(order)
            sent += 1
        messages.info(request, f'Sent {sent} email(s).')
