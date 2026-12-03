"""WAEC / JAMB result checker PINs via vtu.ng (all HTTP calls mocked)."""
import hashlib
import hmac
import json
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from result_checker import vtu
from result_checker.models import ResultCheckerOrder
from utils.factories import make_user

WAEC_PLANS = {'data': [{'variation_code': 'waecdirect', 'name': 'WAEC Result Checker PIN',
                        'amount': 5350, 'fixed_price': True}]}
JAMB_PLANS = {'data': [{'variation_code': 'utme', 'name': 'UTME e-PIN', 'amount': 6200, 'fixed_price': True}]}
PROCESSING_TX = {'reference': 'BILL123', 'status': {'value': 'processing', 'is_final': False},
                 'education_exam_pins': None}
COMPLETED_TX = {'reference': 'BILL123', 'status': {'value': 'completed', 'is_final': True},
                'education_exam_pins': [{'serial': 'WRN1234567', 'pin': '123456789012'}]}


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


class FakeVTU:
    """Routes requests.request(...) calls made by result_checker.vtu."""

    def __init__(self):
        self.calls = []
        self.buy_response = (201, {'message': 'Request received.', 'transaction': PROCESSING_TX})
        self.tx_response = (200, {'data': COMPLETED_TX})

    def __call__(self, method, url, params=None, json=None, headers=None, timeout=None):
        self.calls.append((method, url, params, json, headers))
        if url.endswith('/bills/education-plans'):
            return FakeResponse(200, WAEC_PLANS if params['provider'] == 'waec' else JAMB_PLANS)
        if url.endswith('/bills/education/verify-jamb'):
            if json['profile_id'] == 'BAD':
                return FakeResponse(422, {'error': {'code': 'invalid', 'message': 'Profile not found.'}})
            return FakeResponse(200, {'message': 'ok', 'verification': {
                'profile_id': json['profile_id'], 'customer_name': 'Ada Obi', 'exam_type': 'UTME',
                'variation_code': json['variation_code']}})
        if url.endswith('/bills/education'):
            return FakeResponse(*self.buy_response)
        if '/transactions/' in url:
            return FakeResponse(*self.tx_response)
        raise AssertionError(url)

    def purchases(self):
        return [c for c in self.calls if c[1].endswith('/bills/education')]


@override_settings(VTU_SECRET_KEY='vtu_sk_test_x', VTU_BASE_URL='https://sandbox.vtu.ng/v1',
                   PAYSTACK_LIVE_SECRET_KEY='sk_test_x', RESULT_CHECKER_SERVICE_FEE=200,
                   EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   FRONTEND_URL='https://pass247.net')
class ResultCheckerTests(TestCase):
    def setUp(self):
        cache.clear()
        self.fake = FakeVTU()
        patcher = mock.patch('result_checker.vtu.requests.request', side_effect=self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user = make_user()
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    def _paystack_init(self, *args, **kwargs):
        self.paystack_payload = kwargs['json']
        return FakeResponse(200, {'status': True, 'data': {'authorization_url': 'https://checkout.paystack.com/x'}})

    def _create(self, **body):
        body = {'product': 'waec', 'variation_code': 'waecdirect', 'quantity': 1, **body}
        with mock.patch('result_checker.services.requests.post', side_effect=self._paystack_init):
            return self.api.post('/api/result-checker/orders/', body, format='json')

    def _paystack_verified(self, amount_kobo):
        return mock.patch('result_checker.services.requests.get', return_value=FakeResponse(
            200, {'status': True, 'data': {'status': 'success', 'amount': amount_kobo}}))

    def test_plans_include_service_fee(self):
        res = APIClient().get('/api/result-checker/plans/')
        self.assertEqual(res.status_code, 200)
        waec = res.data['products']['waec']['plans'][0]
        self.assertEqual((waec['unit_cost'], waec['price']), (5350, 5550))
        self.assertTrue(res.data['products']['jamb']['needs_profile'])
        auth = self.fake.calls[0][4]['Authorization']
        self.assertEqual(auth, 'Bearer vtu_sk_test_x')

    @override_settings(VTU_SECRET_KEY='')
    def test_missing_key_is_reported(self):
        res = APIClient().get('/api/result-checker/plans/')
        self.assertEqual(res.status_code, 503)

    def test_full_waec_flow_buys_once_and_emails(self):
        res = self._create(quantity=2)
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(self.paystack_payload['amount'], 5550 * 2 * 100)
        ref = res.data['reference']
        self.assertTrue(ref.startswith('RCK-'))

        with self._paystack_verified(5550 * 2 * 100):
            res = self.api.get(f'/api/result-checker/orders/{ref}/')
        self.assertEqual(res.data['order']['status'], 'processing')
        purchase = self.fake.purchases()[0]
        self.assertEqual(purchase[3], {'provider': 'waec', 'variation_code': 'waecdirect', 'quantity': 2,
                                       'service_type': 'result_checker'})
        order = ResultCheckerOrder.objects.get(reference=ref)
        self.assertEqual(purchase[4]['Idempotency-Key'], str(order.vtu_idempotency_key))

        res = self.api.get(f'/api/result-checker/orders/{ref}/')
        self.assertEqual(res.data['order']['status'], 'completed')
        self.assertEqual(res.data['order']['pins'][0]['pin'], '123456789012')
        self.assertEqual(len(self.fake.purchases()), 1)   # never bought twice
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('123456789012', mail.outbox[0].body)
        self.assertIn('waecdirect.org', mail.outbox[0].body)

        # Polling again does not re-buy or re-send.
        self.api.get(f'/api/result-checker/orders/{ref}/')
        self.assertEqual(len(self.fake.purchases()), 1)
        self.assertEqual(len(mail.outbox), 1)

    def test_unpaid_order_is_not_bought(self):
        ref = self._create().data['reference']
        with mock.patch('result_checker.services.requests.get', return_value=FakeResponse(
                200, {'status': True, 'data': {'status': 'abandoned', 'amount': 0}})):
            res = self.api.get(f'/api/result-checker/orders/{ref}/')
        self.assertEqual(res.data['order']['status'], 'pending_payment')
        self.assertEqual(self.fake.purchases(), [])

    def test_underpayment_is_rejected(self):
        ref = self._create().data['reference']
        with self._paystack_verified(100):
            res = self.api.get(f'/api/result-checker/orders/{ref}/')
        self.assertEqual(res.data['order']['status'], 'payment_failed')
        self.assertEqual(self.fake.purchases(), [])

    def test_other_users_cannot_see_order(self):
        ref = self._create().data['reference']
        other = APIClient()
        other.force_authenticate(make_user('intruder'))
        self.assertEqual(other.get(f'/api/result-checker/orders/{ref}/').status_code, 404)

    def test_jamb_requires_verified_profile(self):
        res = self._create(product='jamb', variation_code='utme')
        self.assertEqual(res.data['code'], 'profile_required')
        res = self._create(product='jamb', variation_code='utme', profile_id='BAD')
        self.assertEqual(res.data['code'], 'profile_invalid')
        res = self._create(product='jamb', variation_code='utme', profile_id='12345678901')
        self.assertEqual(res.status_code, 201, res.data)
        order = ResultCheckerOrder.objects.get(reference=res.data['reference'])
        self.assertEqual(order.customer_name, 'Ada Obi')

        with self._paystack_verified(6400 * 100):
            self.api.get(f'/api/result-checker/orders/{order.reference}/')
        self.assertEqual(self.fake.purchases()[0][3]['profile_id'], '12345678901')
        self.assertNotIn('service_type', self.fake.purchases()[0][3])

    def test_rejected_purchase_marks_failed(self):
        self.fake.buy_response = (403, {'error': {'code': 'insufficient_balance', 'message': 'Low balance'}})
        ref = self._create().data['reference']
        with self._paystack_verified(5550 * 100):
            res = self.api.get(f'/api/result-checker/orders/{ref}/')
        self.assertEqual(res.data['order']['status'], 'failed')
        self.assertEqual(res.data['order']['pins'], [])

    def test_timeout_then_lookup_by_idempotency_key(self):
        ref = self._create().data['reference']
        with mock.patch('result_checker.vtu.requests.request',
                        side_effect=vtu.requests.ConnectionError('boom')), self._paystack_verified(5550 * 100):
            res = self.api.get(f'/api/result-checker/orders/{ref}/')
        self.assertEqual(res.data['order']['status'], 'processing')
        res = self.api.get(f'/api/result-checker/orders/{ref}/')
        self.assertEqual(res.data['order']['status'], 'completed')
        lookup = [c for c in self.fake.calls if '/transactions/' in c[1]][0]
        self.assertEqual(lookup[2], {'type': 'bill_payment'})
        self.assertEqual(self.fake.purchases(), [])

    def test_paystack_webhook_fulfils(self):
        ref = self._create().data['reference']
        body = json.dumps({'event': 'charge.success', 'data': {'reference': ref, 'amount': 5550 * 100}}).encode()
        sig = hmac.new(b'sk_test_x', body, hashlib.sha512).hexdigest()
        res = self.client.post('/api/payments/webhook/', body, content_type='application/json',
                               HTTP_X_PAYSTACK_SIGNATURE=sig)
        self.assertEqual(res.status_code, 200)
        order = ResultCheckerOrder.objects.get(reference=ref)
        self.assertEqual(order.status, 'processing')
        self.assertEqual(len(self.fake.purchases()), 1)
