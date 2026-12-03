import uuid

from django.conf import settings
from django.db import models


class ResultCheckerOrder(models.Model):
    """
    A student's purchase of a WAEC result checker PIN or a JAMB e-PIN.

    Flow: created (pending_payment) -> Paystack confirms (paid) -> bought from
    vtu.ng (processing) -> PINs delivered (completed). `vtu_idempotency_key`
    is fixed per order, so retries can never buy the same PIN twice.
    """
    PROVIDER_WAEC = 'waec'
    PROVIDER_JAMB = 'jamb'
    PROVIDERS = [(PROVIDER_WAEC, 'WAEC'), (PROVIDER_JAMB, 'JAMB')]

    STATUS_PENDING_PAYMENT = 'pending_payment'
    STATUS_PAID = 'paid'
    STATUS_PROCESSING = 'processing'
    STATUS_COMPLETED = 'completed'
    STATUS_FAILED = 'failed'            # vtu.ng could not deliver - needs a refund
    STATUS_PAYMENT_FAILED = 'payment_failed'
    STATUSES = [
        (STATUS_PENDING_PAYMENT, 'Awaiting payment'),
        (STATUS_PAID, 'Paid - buying PIN'),
        (STATUS_PROCESSING, 'PIN being generated'),
        (STATUS_COMPLETED, 'Completed'),
        (STATUS_FAILED, 'Failed - refund student'),
        (STATUS_PAYMENT_FAILED, 'Payment failed'),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name='result_checker_orders')
    reference = models.CharField(max_length=64, unique=True, help_text='Paystack reference (RCK-...)')
    provider = models.CharField(max_length=10, choices=PROVIDERS)
    service_type = models.CharField(max_length=30, blank=True)
    variation_code = models.CharField(max_length=60)
    plan_name = models.CharField(max_length=200)
    quantity = models.PositiveIntegerField(default=1)
    profile_id = models.CharField(max_length=40, blank=True, help_text='JAMB profile code')
    customer_name = models.CharField(max_length=200, blank=True)
    email = models.EmailField()

    unit_cost = models.DecimalField(max_digits=10, decimal_places=2, help_text='vtu.ng price per PIN')
    service_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    amount = models.DecimalField(max_digits=10, decimal_places=2, help_text='Total charged on Paystack (NGN)')

    status = models.CharField(max_length=20, choices=STATUSES, default=STATUS_PENDING_PAYMENT, db_index=True)
    vtu_idempotency_key = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    vtu_reference = models.CharField(max_length=80, blank=True)
    vtu_status = models.CharField(max_length=20, blank=True)
    pins = models.JSONField(default=list, blank=True)
    error = models.TextField(blank=True)
    email_sent = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Result checker order'
        verbose_name_plural = 'Result checker orders'

    def __str__(self):
        return f'{self.reference} · {self.get_provider_display()} · {self.get_status_display()}'

    @property
    def is_final(self):
        return self.status in (self.STATUS_COMPLETED, self.STATUS_FAILED, self.STATUS_PAYMENT_FAILED)
