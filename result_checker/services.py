"""
Result checker order lifecycle.

    create_order()      -> ResultCheckerOrder(pending_payment) + Paystack checkout
    confirm_payment()   -> verifies the Paystack reference (amount included)
    fulfil()            -> buys the PIN(s) from vtu.ng once, polls until ready,
                           stores them and emails the student

Every step is safe to call repeatedly (page refresh, Paystack webhook and the
browser redirect can all arrive at once): the row is locked while it changes,
and vtu.ng receives the same Idempotency-Key on every attempt for an order.
"""
import logging
import random
import string
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

import requests
from django.conf import settings
from django.core.cache import cache
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from . import vtu
from .models import ResultCheckerOrder

logger = logging.getLogger(__name__)

# What each product is called on vtu.ng. WAEC result checker PINs are the
# scratch-card PINs used on waecdirect.org; JAMB plans are UTME / DE e-PINs and
# need the candidate's JAMB profile code.
PRODUCTS = {
    'waec': {'provider': 'waec', 'service_type': 'result_checker',
             'title': 'WAEC Result Checker PIN', 'needs_profile': False},
    'jamb': {'provider': 'jamb', 'service_type': None,
             'title': 'JAMB e-PIN', 'needs_profile': True},
}
MAX_QUANTITY = 5
PLANS_CACHE_SECONDS = 600


class OrderError(Exception):
    def __init__(self, message, code, status=400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


def service_fee():
    """Our fee per PIN on top of the vtu.ng price (NGN). Env: RESULT_CHECKER_SERVICE_FEE."""
    return Decimal(str(getattr(settings, 'RESULT_CHECKER_SERVICE_FEE', 0) or 0)).quantize(Decimal('1'))


def _naira(value):
    return Decimal(str(value)).quantize(Decimal('1'), rounding=ROUND_HALF_UP)


def get_plans(product):
    """vtu.ng plans for a product, priced with our fee. Cached for 10 minutes."""
    meta = PRODUCTS[product]
    cache_key = f'result_checker:plans:{product}'
    plans = cache.get(cache_key)
    if plans is None:
        raw = vtu.education_plans(meta['provider'], meta['service_type'])
        plans = [{
            'variation_code': str(p.get('variation_code')),
            'name': p.get('name') or meta['title'],
            'unit_cost': float(p.get('amount') or 0),
            'fixed_price': bool(p.get('fixed_price', True)),
        } for p in raw if p.get('variation_code') and p.get('amount')]
        cache.set(cache_key, plans, PLANS_CACHE_SECONDS)
    fee = service_fee()
    return [{**p, 'service_fee': float(fee), 'price': float(_naira(p['unit_cost']) + fee)} for p in plans]


def _reference():
    stamp = datetime.now().strftime('%Y%m%d%H%M%S')
    return f"RCK-{stamp}-{''.join(random.choices(string.ascii_uppercase + string.digits, k=8))}"


def _callback_url(requested=None):
    from payments.views_api import _allowed_frontend_origins
    from urllib.parse import urlparse

    if requested:
        parsed = urlparse(str(requested))
        if parsed.scheme in ('http', 'https') and \
                f'{parsed.scheme}://{parsed.netloc}' in _allowed_frontend_origins():
            return str(requested)
    frontend = (getattr(settings, 'FRONTEND_URL', '') or '').rstrip('/')
    return f'{frontend}/result-checker'


def create_order(user, *, product, variation_code, quantity=1, profile_id='', callback_url=None):
    if product not in PRODUCTS:
        raise OrderError('Choose WAEC or JAMB.', 'invalid_product')
    meta = PRODUCTS[product]
    try:
        quantity = int(quantity or 1)
    except (TypeError, ValueError):
        raise OrderError('Quantity must be a number.', 'invalid_quantity')
    if not 1 <= quantity <= MAX_QUANTITY:
        raise OrderError(f'You can buy between 1 and {MAX_QUANTITY} PINs at a time.', 'invalid_quantity')

    email = (getattr(user, 'email', '') or '').strip()
    if not email:
        raise OrderError('Add an email address to your profile first - your PIN is sent there.',
                         'email_required')

    plan = next((p for p in get_plans(product) if p['variation_code'] == str(variation_code)), None)
    if plan is None:
        raise OrderError('That option is no longer available. Please refresh and choose again.',
                         'plan_not_found', 404)

    profile_id = (profile_id or '').strip()
    customer_name = ''
    if meta['needs_profile']:
        if not profile_id:
            raise OrderError('Enter the candidate\'s JAMB profile code.', 'profile_required')
        try:
            verification = vtu.verify_jamb(profile_id, plan['variation_code'])
        except vtu.VTUError as exc:
            raise OrderError(exc.message or 'Could not verify that JAMB profile code.',
                             'profile_invalid', 400)
        customer_name = verification.get('customer_name') or ''

    secret_key = getattr(settings, 'PAYSTACK_LIVE_SECRET_KEY', '') or ''
    if not secret_key:
        raise OrderError('Online payment is temporarily unavailable. Please try again later.',
                         'payment_not_configured', 503)

    unit_cost = _naira(plan['unit_cost'])
    fee = service_fee()
    amount = (unit_cost + fee) * quantity
    order = ResultCheckerOrder.objects.create(
        user=user, reference=_reference(), provider=meta['provider'],
        service_type=meta['service_type'] or '', variation_code=plan['variation_code'],
        plan_name=plan['name'], quantity=quantity, profile_id=profile_id,
        customer_name=customer_name, email=email, unit_cost=unit_cost, service_fee=fee,
        amount=amount,
    )

    payload = {
        'email': email,
        'amount': int(amount * 100),   # kobo
        'currency': 'NGN',
        'reference': order.reference,
        'callback_url': _callback_url(callback_url),
        'metadata': {'user_id': user.id, 'purpose': 'result_checker',
                     'product': product, 'plan': plan['name'], 'quantity': quantity},
    }
    try:
        response = requests.post(settings.PAYSTACK_INITIALIZE_PAYMENT_URL, json=payload,
                                 headers={'Authorization': f'Bearer {secret_key}'}, timeout=30)
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.error('Paystack initialize failed for %s: %s', order.reference, exc)
        order.status, order.error = ResultCheckerOrder.STATUS_PAYMENT_FAILED, 'Paystack unreachable'
        order.save(update_fields=['status', 'error', 'updated_at'])
        raise OrderError('Could not reach the payment provider. Please try again.', 'paystack_unreachable', 502)

    url = (data.get('data') or {}).get('authorization_url') if isinstance(data, dict) else None
    if not url:
        message = data.get('message') if isinstance(data, dict) else None
        order.status, order.error = ResultCheckerOrder.STATUS_PAYMENT_FAILED, message or 'Paystack rejected'
        order.save(update_fields=['status', 'error', 'updated_at'])
        raise OrderError(message or 'Payment could not be started. Please try again.', 'paystack_error', 502)
    return order, url


def confirm_payment(order):
    """Ask Paystack whether the order was paid in full. Marks it paid; returns True if paid."""
    if order.status != ResultCheckerOrder.STATUS_PENDING_PAYMENT:
        return order.status not in (ResultCheckerOrder.STATUS_PAYMENT_FAILED,)
    try:
        response = requests.get(f'{settings.PAYSTACK_VERIFY_URL}{order.reference}',
                                headers={'Authorization': f'Bearer {settings.PAYSTACK_LIVE_SECRET_KEY}'},
                                timeout=30)
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning('Paystack verify failed for %s: %s', order.reference, exc)
        return False
    tx = (data.get('data') or {}) if isinstance(data, dict) else {}
    if not (data.get('status') and tx.get('status') == 'success'):
        if tx.get('status') in ('failed', 'reversed'):
            mark_payment_failed(order)
        return False
    return mark_paid(order, paid_kobo=int(tx.get('amount') or 0))


def mark_paid(order, paid_kobo):
    """Record a successful Paystack charge (webhook or verify). Rejects underpayment."""
    with transaction.atomic():
        order = ResultCheckerOrder.objects.select_for_update().get(pk=order.pk)
        if order.status != ResultCheckerOrder.STATUS_PENDING_PAYMENT:
            return True
        if paid_kobo < int(order.amount * 100):
            order.status = ResultCheckerOrder.STATUS_PAYMENT_FAILED
            order.error = f'Underpaid: {paid_kobo} kobo received, {int(order.amount * 100)} expected.'
            order.save(update_fields=['status', 'error', 'updated_at'])
            logger.warning('Result checker %s underpaid', order.reference)
            return False
        order.status = ResultCheckerOrder.STATUS_PAID
        order.paid_at = timezone.now()
        order.save(update_fields=['status', 'paid_at', 'updated_at'])
    return True


def mark_payment_failed(order):
    ResultCheckerOrder.objects.filter(
        pk=order.pk, status=ResultCheckerOrder.STATUS_PENDING_PAYMENT,
    ).update(status=ResultCheckerOrder.STATUS_PAYMENT_FAILED, updated_at=timezone.now())


def _apply_transaction(order, tx):
    """Copy a vtu.ng transaction's state onto the (locked) order."""
    if tx.get('reference'):
        order.vtu_reference = tx['reference']
    state = vtu.transaction_status(tx)
    order.vtu_status = state
    pins = vtu.extract_pins(tx)
    if state == 'completed' and pins:
        order.pins = pins
        order.status = ResultCheckerOrder.STATUS_COMPLETED
        order.completed_at = timezone.now()
        order.error = ''
    elif state in ('failed', 'cancelled', 'refunded'):
        order.status = ResultCheckerOrder.STATUS_FAILED
        order.error = tx.get('failure_reason') or tx.get('cancellation_reason') or f'vtu.ng: {state}'
    else:
        order.status = ResultCheckerOrder.STATUS_PROCESSING


def fulfil(order):
    """
    Buy (or check on) the PINs for a paid order. Idempotent: the purchase is
    sent with the order's fixed Idempotency-Key, and once vtu.ng has a
    reference we only poll it.
    """
    with transaction.atomic():
        order = ResultCheckerOrder.objects.select_for_update().get(pk=order.pk)
        if order.status not in (ResultCheckerOrder.STATUS_PAID, ResultCheckerOrder.STATUS_PROCESSING):
            return order
        try:
            if order.vtu_reference:
                tx = vtu.get_transaction(order.vtu_reference)
            elif order.status == ResultCheckerOrder.STATUS_PROCESSING:
                # A previous purchase call may have timed out after vtu.ng
                # accepted it: look it up by our idempotency key first.
                tx = vtu.get_transaction(str(order.vtu_idempotency_key), by_idempotency_key=True)
            else:
                order.status = ResultCheckerOrder.STATUS_PROCESSING
                order.save(update_fields=['status', 'updated_at'])
                tx = vtu.buy_education(
                    provider=order.provider, variation_code=order.variation_code,
                    quantity=order.quantity, idempotency_key=order.vtu_idempotency_key,
                    service_type=order.service_type or None,
                    profile_id=order.profile_id or None,
                )
        except vtu.VTUError as exc:
            if exc.status == 404 and order.status == ResultCheckerOrder.STATUS_PROCESSING \
                    and not order.vtu_reference:
                # Never reached vtu.ng: safe to try the purchase again next time.
                order.status = ResultCheckerOrder.STATUS_PAID
            elif exc.status in (400, 403, 422):
                # Rejected outright (e.g. wallet balance, plan, KYC) - needs staff.
                order.status = ResultCheckerOrder.STATUS_FAILED
            order.error = exc.message
            order.save()
            logger.error('Result checker %s: vtu.ng error %s (%s)', order.reference, exc.code, exc.message)
            return order
        _apply_transaction(order, tx)
        order.save()

    if order.status == ResultCheckerOrder.STATUS_COMPLETED and not order.email_sent:
        send_pins_email(order)
    if order.status == ResultCheckerOrder.STATUS_FAILED:
        _alert_staff(order)
    return order


def instructions(order):
    if order.provider == 'waec':
        return [
            'Go to https://www.waecdirect.org',
            'Enter your WAEC examination number (10 digits, e.g. 4250101001)',
            'Select the examination year and type (e.g. MAY/JUNE or NOV/DEC)',
            'Enter the card serial number and the PIN (shown with this order), then click "Submit"',
            'A PIN can be used to check one result up to 5 times.',
        ]
    return [
        'This JAMB e-PIN is linked to the profile code you entered'
        + (f' ({order.profile_id})' if order.profile_id else '') + '.',
        'Take the PIN to an accredited CBT centre to complete your JAMB registration.',
        'To check a JAMB result: send RESULT to 55019 or 66019 from the phone number used for '
        'registration, or log in at https://efacility.jamb.gov.ng and choose "Check UTME Result".',
    ]


def send_pins_email(order):
    lines = [f'Hello {order.user.get_full_name() or order.user.username},', '',
             f'Thank you for your purchase on PASS 24/7. Here is your {order.plan_name}:', '']
    for i, pin in enumerate(order.pins, start=1):
        serial = f"Serial: {pin['serial']}   " if pin.get('serial') else ''
        lines.append(f"{i}. {serial}PIN: {pin['pin']}")
    lines += ['', 'How to use it:'] + [f'- {step}' for step in instructions(order)]
    lines += ['', f'Order reference: {order.reference}',
              'Keep this PIN private. You can always see it again under Result Checker on PASS 24/7.']
    try:
        send_mail(f'Your {order.plan_name}', '\n'.join(lines),
                  getattr(settings, 'DEFAULT_FROM_EMAIL', None), [order.email], fail_silently=False)
    except Exception as exc:  # email must never block PIN delivery on screen
        logger.error('Could not email PINs for %s: %s', order.reference, exc)
        return
    ResultCheckerOrder.objects.filter(pk=order.pk).update(email_sent=True)
    order.email_sent = True


def _alert_staff(order):
    admins = [email for _, email in getattr(settings, 'ADMINS', [])]
    if not admins:
        return
    try:
        send_mail(f'[PASS 24/7] Result checker order needs attention: {order.reference}',
                  f'Order {order.reference} ({order.plan_name} x{order.quantity}, NGN {order.amount}) '
                  f'was paid but vtu.ng did not deliver.\n\nError: {order.error}\n\n'
                  'Check the vtu.ng wallet, then retry from Django admin or refund the student.',
                  getattr(settings, 'DEFAULT_FROM_EMAIL', None), admins, fail_silently=True)
    except Exception:
        pass


def order_payload(order, include_pins=True):
    return {
        'reference': order.reference,
        'provider': order.provider,
        'plan_name': order.plan_name,
        'quantity': order.quantity,
        'profile_id': order.profile_id,
        'customer_name': order.customer_name,
        'amount': float(order.amount),
        'status': order.status,
        'status_display': order.get_status_display(),
        'is_final': order.is_final,
        'pins': order.pins if include_pins and order.status == ResultCheckerOrder.STATUS_COMPLETED else [],
        'instructions': instructions(order),
        'email_sent': order.email_sent,
        'error': order.error if order.status == ResultCheckerOrder.STATUS_FAILED else '',
        'created_at': order.created_at.isoformat(),
        'completed_at': order.completed_at.isoformat() if order.completed_at else None,
    }
