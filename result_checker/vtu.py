"""
Minimal client for the vtu.ng Partner API (education endpoints only).

Settings / environment:
    VTU_SECRET_KEY   vtu_sk_live_... (required; never hard-code it)
    VTU_BASE_URL     defaults to https://api.vtu.ng/v1
                     (sandbox: https://sandbox.vtu.ng/v1)
"""
import logging

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = 'https://api.vtu.ng/v1'
TIMEOUT = 30


class VTUError(Exception):
    def __init__(self, message, code=None, status=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


class VTUNotConfigured(VTUError):
    pass


def _base_url():
    return (getattr(settings, 'VTU_BASE_URL', '') or DEFAULT_BASE_URL).rstrip('/')


def _headers(extra=None):
    key = getattr(settings, 'VTU_SECRET_KEY', '') or ''
    if not key:
        raise VTUNotConfigured('VTU_SECRET_KEY is not set.', code='not_configured')
    headers = {
        'Authorization': f'Bearer {key}',
        'Accept': 'application/json',
        'Content-Type': 'application/json',
    }
    headers.update(extra or {})
    return headers


def _request(method, path, *, params=None, json=None, headers=None):
    url = f'{_base_url()}{path}'
    try:
        response = requests.request(method, url, params=params, json=json,
                                    headers=_headers(headers), timeout=TIMEOUT)
    except requests.RequestException as exc:
        logger.error('vtu.ng %s %s failed: %s', method, path, exc)
        raise VTUError('Could not reach the PIN provider. Please try again shortly.',
                       code='unreachable') from exc
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code >= 400:
        err = body.get('error') if isinstance(body, dict) else None
        if isinstance(err, dict):
            message, code = err.get('message'), err.get('code')
        else:
            message, code = (body.get('message') if isinstance(body, dict) else None), None
        logger.warning('vtu.ng %s %s -> %s %s', method, path, response.status_code, code or message)
        raise VTUError(message or 'The PIN provider rejected the request.',
                       code=code, status=response.status_code)
    return body if isinstance(body, dict) else {}


def education_plans(provider, service_type=None):
    params = {'provider': provider}
    if service_type:
        params['service_type'] = service_type
    return _request('GET', '/bills/education-plans', params=params).get('data') or []


def verify_jamb(profile_id, variation_code):
    body = _request('POST', '/bills/education/verify-jamb',
                    json={'profile_id': profile_id, 'variation_code': variation_code})
    return body.get('verification') or {}


def buy_education(*, provider, variation_code, quantity, idempotency_key,
                  service_type=None, profile_id=None, amount=None):
    payload = {'provider': provider, 'variation_code': variation_code, 'quantity': quantity}
    if service_type:
        payload['service_type'] = service_type
    if profile_id:
        payload['profile_id'] = profile_id
    if amount is not None:
        payload['amount'] = amount
    body = _request('POST', '/bills/education', json=payload,
                    headers={'Idempotency-Key': str(idempotency_key)})
    return body.get('transaction') or body.get('data') or {}


def get_transaction(reference, *, by_idempotency_key=False):
    """Fetch a transaction. With by_idempotency_key, `reference` may be our key."""
    params = {'type': 'bill_payment'} if by_idempotency_key else None
    body = _request('GET', f'/transactions/{reference}', params=params)
    return body.get('data') or body.get('transaction') or {}


def transaction_status(tx):
    status = tx.get('status')
    if isinstance(status, dict):
        return status.get('value') or ''
    return status or ''


def extract_pins(tx):
    """Normalise PINs from education_exam_pins / epin_cards into [{serial, pin}]."""
    pins = []
    for source in (tx.get('education_exam_pins'), tx.get('epin_cards')):
        if not source:
            continue
        items = source if isinstance(source, list) else (
            source.get('pins') or source.get('cards') or [source]) if isinstance(source, dict) else []
        for item in items:
            if isinstance(item, dict):
                pin = item.get('pin') or item.get('Pin') or item.get('token') or item.get('code')
                serial = item.get('serial') or item.get('serial_number') or item.get('Serial') or ''
                if pin:
                    pins.append({'serial': str(serial), 'pin': str(pin)})
            elif item:
                pins.append({'serial': '', 'pin': str(item)})
        if pins:
            break
    return pins
