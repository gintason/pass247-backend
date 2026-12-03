import logging

from django.shortcuts import get_object_or_404
from rest_framework import permissions, status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle

from . import services, vtu
from .models import ResultCheckerOrder

logger = logging.getLogger(__name__)


class ResultCheckerThrottle(UserRateThrottle):
    rate = '30/min'


def _error(message, code, http_status):
    return Response({'success': False, 'code': code, 'error': message}, status=http_status)


def _vtu_error(exc):
    if isinstance(exc, vtu.VTUNotConfigured):
        logger.error('VTU_SECRET_KEY is not set - result checker unavailable')
        return _error('The result checker is temporarily unavailable. Please try again later.',
                      'not_configured', status.HTTP_503_SERVICE_UNAVAILABLE)
    return _error(exc.message or 'The PIN provider is unavailable. Please try again shortly.',
                  exc.code or 'provider_error', status.HTTP_502_BAD_GATEWAY)


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
def plans(request):
    """GET /api/result-checker/plans/  -> {"products": {"waec": {...}, "jamb": {...}}}"""
    products = {}
    for key, meta in services.PRODUCTS.items():
        try:
            items = services.get_plans(key)
            error = None
        except vtu.VTUNotConfigured as exc:
            return _vtu_error(exc)
        except vtu.VTUError as exc:
            items, error = [], exc.message
        products[key] = {'title': meta['title'], 'needs_profile': meta['needs_profile'],
                         'plans': items, 'error': error}
    return Response({'success': True, 'products': products,
                     'max_quantity': services.MAX_QUANTITY})


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
@throttle_classes([ResultCheckerThrottle])
def verify_jamb(request):
    """POST {"profile_id": "...", "variation_code": "utme"} -> candidate name."""
    profile_id = str(request.data.get('profile_id') or '').strip()
    variation_code = str(request.data.get('variation_code') or '').strip()
    if not profile_id or not variation_code:
        return _error('Enter the JAMB profile code and choose the PIN type.', 'profile_required',
                      status.HTTP_400_BAD_REQUEST)
    try:
        verification = vtu.verify_jamb(profile_id, variation_code)
    except vtu.VTUNotConfigured as exc:
        return _vtu_error(exc)
    except vtu.VTUError as exc:
        return _error(exc.message or 'That JAMB profile code could not be verified.', 'profile_invalid',
                      status.HTTP_400_BAD_REQUEST)
    return Response({'success': True, 'profile_id': profile_id,
                     'customer_name': verification.get('customer_name', ''),
                     'exam_type': verification.get('exam_type', '')})


@api_view(['GET', 'POST'])
@permission_classes([permissions.IsAuthenticated])
@throttle_classes([ResultCheckerThrottle])
def orders(request):
    """
    GET  -> the signed-in student's orders (PINs included for completed ones).
    POST {"product": "waec"|"jamb", "variation_code": "...", "quantity": 1,
          "profile_id": "..." (JAMB), "callback_url": optional}
         -> {"authorization_url": "...", "reference": "RCK-..."} (pay on Paystack)
    """
    if request.method == 'GET':
        items = ResultCheckerOrder.objects.filter(user=request.user).exclude(
            status=ResultCheckerOrder.STATUS_PENDING_PAYMENT)[:50]
        return Response({'success': True, 'orders': [services.order_payload(o) for o in items]})

    data = request.data
    try:
        order, url = services.create_order(
            request.user, product=str(data.get('product') or '').lower(),
            variation_code=str(data.get('variation_code') or ''),
            quantity=data.get('quantity') or 1, profile_id=str(data.get('profile_id') or ''),
            callback_url=data.get('callback_url'),
        )
    except services.OrderError as exc:
        return _error(exc.message, exc.code, exc.status)
    except vtu.VTUError as exc:
        return _vtu_error(exc)
    except Exception as exc:  # show the cause instead of a bare 500 page
        logger.exception('Result checker order could not be created')
        return _error(f'Payment could not be started ({type(exc).__name__}: {str(exc)[:200]}). '
                      'Please try again or contact support.', 'server_error',
                      status.HTTP_500_INTERNAL_SERVER_ERROR)
    return Response({'success': True, 'authorization_url': url, 'reference': order.reference,
                     'amount': float(order.amount)}, status=status.HTTP_201_CREATED)


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
@throttle_classes([ResultCheckerThrottle])
def order_detail(request, reference):
    """
    GET /api/result-checker/orders/<reference>/
    Confirms the Paystack payment if needed, buys / checks the PIN and returns
    the order. The page polls this until `is_final` is true.
    """
    order = get_object_or_404(ResultCheckerOrder, reference=reference, user=request.user)
    if order.status == ResultCheckerOrder.STATUS_PENDING_PAYMENT:
        services.confirm_payment(order)
        order.refresh_from_db()
    if order.status in (ResultCheckerOrder.STATUS_PAID, ResultCheckerOrder.STATUS_PROCESSING):
        order = services.fulfil(order)
    return Response({'success': True, 'order': services.order_payload(order)})
