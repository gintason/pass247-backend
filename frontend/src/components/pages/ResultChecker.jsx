import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate, useSearchParams, Link } from 'react-router-dom';
import api, { fetchCSRFToken } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';

/**
 * WAEC / JAMB Result Checker - /result-checker
 *
 * Students buy a WAEC result checker PIN (used on waecdirect.org) or a JAMB
 * e-PIN. They pay on Paystack; Paystack returns them here with ?reference=,
 * and the page polls /api/result-checker/orders/<ref>/ until the PIN is ready.
 * PINs are also emailed and listed under "My PINs".
 */

const PRODUCT_INFO = {
  waec: {
    label: 'WAEC Result Checker',
    icon: 'bi-award-fill',
    color: '#0b7a3e',
    blurb: 'Buy a WAEC result checker PIN and check your WASSCE result on waecdirect.org.',
  },
  jamb: {
    label: 'JAMB e-PIN',
    icon: 'bi-mortarboard-fill',
    color: '#1d4ed8',
    blurb: 'Buy a JAMB UTME / DE e-PIN linked to your JAMB profile code.',
  },
};

const formatNaira = (value) => `₦${Number(value || 0).toLocaleString('en-NG')}`;

const copyText = async (text) => {
  try { await navigator.clipboard.writeText(text); return true; } catch { return false; }
};

const PinCard = ({ order }) => {
  const [copied, setCopied] = useState(null);
  return (
    <div className="card border-0 shadow-sm mb-3" style={{ borderRadius: 14 }}>
      <div className="card-body p-4">
        <div className="d-flex flex-wrap justify-content-between align-items-start gap-2 mb-2">
          <div>
            <h6 className="fw-bold mb-1">{order.plan_name}{order.quantity > 1 ? ` × ${order.quantity}` : ''}</h6>
            <div className="small text-muted">
              Ref {order.reference}
              {order.profile_id && <> · Profile {order.profile_id}{order.customer_name ? ` (${order.customer_name})` : ''}</>}
            </div>
          </div>
          <span className={`badge ${order.status === 'completed' ? 'bg-success'
            : order.status === 'failed' || order.status === 'payment_failed' ? 'bg-danger' : 'bg-warning text-dark'}`}>
            {order.status_display}
          </span>
        </div>

        {order.pins?.length > 0 && (
          <div className="mt-3">
            {order.pins.map((pin, i) => (
              <div key={`${pin.pin}-${i}`} className="p-3 mb-2 rounded" style={{ background: '#f1f5f9' }}>
                {pin.serial && (
                  <div className="small text-muted">Serial number</div>
                )}
                {pin.serial && <div className="fw-semibold mb-2" style={{ fontFamily: 'monospace' }}>{pin.serial}</div>}
                <div className="small text-muted">PIN</div>
                <div className="d-flex align-items-center gap-2">
                  <span className="fs-5 fw-bold" style={{ fontFamily: 'monospace', letterSpacing: 1 }}>{pin.pin}</span>
                  <button type="button" className="btn btn-sm btn-outline-secondary"
                    onClick={async () => { if (await copyText(pin.pin)) { setCopied(i); setTimeout(() => setCopied(null), 1500); } }}>
                    <i className={`bi ${copied === i ? 'bi-check2' : 'bi-clipboard'}`}></i>
                  </button>
                </div>
              </div>
            ))}
            <div className="mt-3">
              <div className="fw-semibold small mb-1">How to use it</div>
              <ol className="small mb-0 ps-3">
                {order.instructions.map((step) => <li key={step}>{step}</li>)}
              </ol>
            </div>
            {order.email_sent && <div className="small text-muted mt-2"><i className="bi bi-envelope-check me-1"></i>Also sent to your email.</div>}
          </div>
        )}

        {order.status === 'failed' && (
          <div className="alert alert-danger small mt-3 mb-0">
            We received your payment but could not generate the PIN. Our team has been notified and will
            deliver it or refund you. Please contact support with reference <strong>{order.reference}</strong>.
          </div>
        )}
      </div>
    </div>
  );
};

const ResultChecker = () => {
  const { user } = useAuth();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const reference = searchParams.get('reference') || searchParams.get('trxref');

  const [products, setProducts] = useState(null);
  const [maxQuantity, setMaxQuantity] = useState(5);
  const [loadError, setLoadError] = useState(null);
  const [product, setProduct] = useState('waec');
  const [variation, setVariation] = useState('');
  const [quantity, setQuantity] = useState(1);
  const [profileId, setProfileId] = useState('');
  const [verified, setVerified] = useState(null);
  const [verifying, setVerifying] = useState(false);
  const [paying, setPaying] = useState(false);
  const [formError, setFormError] = useState(null);

  const [order, setOrder] = useState(null);
  const [orderError, setOrderError] = useState(null);
  const [history, setHistory] = useState([]);
  const pollTimer = useRef(null);

  useEffect(() => { window.scrollTo(0, 0); }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      await Promise.resolve();
      try {
        const res = await api.get('/api/result-checker/plans/');
        if (cancelled) return;
        setProducts(res.data.products);
        setMaxQuantity(res.data.max_quantity || 5);
      } catch (err) {
        if (!cancelled) setLoadError(err.response?.data?.error || 'The result checker is unavailable right now.');
      }
    })();
    return () => { cancelled = true; };
  }, []);

  const plans = products?.[product]?.plans || [];
  const selectedPlan = plans.find((p) => p.variation_code === variation) || plans[0];
  const needsProfile = products?.[product]?.needs_profile;

  const chooseProduct = (key) => {
    setProduct(key);
    setVariation('');
    setQuantity(1);
    setVerified(null);
    setFormError(null);
  };

  const loadHistory = useCallback(async () => {
    await Promise.resolve();
    if (!user) return;
    try {
      const res = await api.get('/api/result-checker/orders/');
      setHistory(res.data.orders || []);
    } catch { /* not critical */ }
  }, [user]);

  useEffect(() => {
    (async () => { await Promise.resolve(); await loadHistory(); })();
  }, [loadHistory]);

  // Returning from Paystack: poll until the PIN is ready.
  useEffect(() => {
    if (!reference || !user) return undefined;
    let attempts = 0;
    let stopped = false;
    const poll = async () => {
      attempts += 1;
      try {
        const res = await api.get(`/api/result-checker/orders/${encodeURIComponent(reference)}/`);
        if (stopped) return;
        setOrder(res.data.order);
        setOrderError(null);
        if (res.data.order.is_final || attempts >= 40) {
          if (res.data.order.is_final) loadHistory();
          return;
        }
      } catch (err) {
        if (stopped) return;
        if (err.response?.status === 404) { setOrderError('We could not find that order on your account.'); return; }
        setOrderError('Still checking your payment…');
        if (attempts >= 40) return;
      }
      pollTimer.current = setTimeout(poll, attempts < 10 ? 3000 : 6000);
    };
    poll();
    return () => { stopped = true; clearTimeout(pollTimer.current); };
  }, [reference, user, loadHistory]);

  const requireLogin = () => {
    navigate(`/login?redirect=${encodeURIComponent('/result-checker')}`);
  };

  const verifyProfile = async () => {
    if (!user) { requireLogin(); return; }
    if (!profileId.trim() || !selectedPlan) return;
    setVerifying(true);
    setFormError(null);
    setVerified(null);
    try {
      await fetchCSRFToken();
      const res = await api.post('/api/result-checker/verify-jamb/', {
        profile_id: profileId.trim(), variation_code: selectedPlan.variation_code,
      });
      setVerified(res.data);
    } catch (err) {
      setFormError(err.response?.data?.error || 'Could not verify that profile code.');
    } finally {
      setVerifying(false);
    }
  };

  const pay = async (e) => {
    e.preventDefault();
    if (!user) { requireLogin(); return; }
    if (!selectedPlan) return;
    if (needsProfile && !verified) { setFormError('Verify the JAMB profile code first.'); return; }
    setPaying(true);
    setFormError(null);
    try {
      await fetchCSRFToken();
      const res = await api.post('/api/result-checker/orders/', {
        product,
        variation_code: selectedPlan.variation_code,
        quantity,
        profile_id: needsProfile ? profileId.trim() : '',
        callback_url: `${window.location.origin}/result-checker`,
      });
      window.location.href = res.data.authorization_url;
    } catch (err) {
      if (err.response?.status === 401 || err.response?.status === 403) { requireLogin(); return; }
      const statusCode = err.response?.status;
      setFormError(err.response?.data?.error
        || (statusCode
          ? `Could not start payment (server error ${statusCode}). Please try again shortly.`
          : 'Could not reach the server. Check your connection and try again.'));
      setPaying(false);
    }
  };

  const info = PRODUCT_INFO[product];
  const otherOrders = history.filter((o) => o.reference !== order?.reference);
  const total = selectedPlan ? selectedPlan.price * quantity : 0;

  return (
    <div style={{ background: '#f8f9fa', minHeight: '100vh' }}>
      <section className="py-5 text-white" style={{ background: 'linear-gradient(135deg, #0b7a3e 0%, #1d4ed8 100%)' }}>
        <div className="container">
          <h1 className="fw-bold mb-2 text-white" style={{ color: '#fff' }}><i style={{ color: '#fff' }} className="bi bi-patch-check-fill me-2"></i>Result Checker</h1>
          <p className="lead mb-0 opacity-75">
            Get your WAEC result checker PIN or JAMB e-PIN instantly. Pay securely and see your PIN right here,
            with a copy sent to your email.
          </p>
        </div>
      </section>

      <section className="py-4">
        <div className="container">
          {reference && (
            <div className="mb-4">
              <div className="d-flex justify-content-between align-items-center mb-2">
                <h5 className="fw-bold mb-0">Your purchase</h5>
                <button className="btn btn-sm btn-link" onClick={() => { setSearchParams({}); setOrder(null); }}>
                  Buy another PIN
                </button>
              </div>
              {!user ? (
                <div className="alert alert-info">Please <Link to={`/login?redirect=${encodeURIComponent(`/result-checker?reference=${reference}`)}`}>sign in</Link> to see your PIN.</div>
              ) : order ? (
                <>
                  {!order.is_final && (
                    <div className="alert alert-info d-flex align-items-center gap-2">
                      <span className="spinner-border spinner-border-sm"></span>
                      {order.status === 'pending_payment'
                        ? 'Confirming your payment…'
                        : 'Payment received. Generating your PIN - this usually takes a few seconds…'}
                    </div>
                  )}
                  {order.status === 'payment_failed' && (
                    <div className="alert alert-danger">Your payment was not completed. You have not been charged for a PIN.</div>
                  )}
                  <PinCard order={order} />
                </>
              ) : (
                <div className="alert alert-info d-flex align-items-center gap-2">
                  <span className="spinner-border spinner-border-sm"></span>{orderError || 'Checking your payment…'}
                </div>
              )}
            </div>
          )}

          <div className="row g-4">
            <div className="col-lg-7">
              <div className="card border-0 shadow-sm" style={{ borderRadius: 16 }}>
                <div className="card-body p-4">
                  <div className="btn-group w-100 mb-4" role="group" aria-label="Choose exam body">
                    {Object.entries(PRODUCT_INFO).map(([key, p]) => (
                      <button key={key} type="button"
                        className={`btn ${product === key ? 'btn-dark' : 'btn-outline-dark'}`}
                        onClick={() => chooseProduct(key)}>
                        <i className={`bi ${p.icon} me-2`}></i>{p.label}
                      </button>
                    ))}
                  </div>

                  <p className="text-muted">{info.blurb}</p>

                  {loadError ? (
                    <div className="alert alert-warning mb-0">{loadError}</div>
                  ) : !products ? (
                    <div className="text-center py-4"><span className="spinner-border text-primary"></span></div>
                  ) : plans.length === 0 ? (
                    <div className="alert alert-warning mb-0">
                      {products[product]?.error || `${info.label} PINs are not available right now. Please try again later.`}
                    </div>
                  ) : (
                    <form onSubmit={pay}>
                      <div className="mb-3">
                        <label className="form-label fw-semibold" htmlFor="rc-plan">PIN type</label>
                        <select id="rc-plan" className="form-select" value={selectedPlan?.variation_code || ''}
                          onChange={(e) => { setVariation(e.target.value); setVerified(null); }}>
                          {plans.map((p) => (
                            <option key={p.variation_code} value={p.variation_code}>
                              {p.name} - {formatNaira(p.price)}
                            </option>
                          ))}
                        </select>
                      </div>

                      {needsProfile && (
                        <div className="mb-3">
                          <label className="form-label fw-semibold" htmlFor="rc-profile">JAMB profile code</label>
                          <div className="input-group">
                            <input id="rc-profile" className="form-control" value={profileId} maxLength={20}
                              inputMode="numeric" placeholder="e.g. 12345678901"
                              onChange={(e) => { setProfileId(e.target.value); setVerified(null); }} />
                            <button type="button" className="btn btn-outline-primary"
                              disabled={!profileId.trim() || verifying} onClick={verifyProfile}>
                              {verifying ? <span className="spinner-border spinner-border-sm"></span> : 'Verify'}
                            </button>
                          </div>
                          <div className="form-text">
                            Get your profile code by sending your NIN to 55019 or 66019 (e.g. NIN 12345678901).
                          </div>
                          {verified && (
                            <div className="alert alert-success small mt-2 mb-0">
                              <i className="bi bi-person-check-fill me-1"></i>
                              {verified.customer_name || 'Profile verified'}{verified.exam_type ? ` · ${verified.exam_type}` : ''}
                            </div>
                          )}
                        </div>
                      )}

                      <div className="mb-3">
                        <label className="form-label fw-semibold" htmlFor="rc-qty">Number of PINs</label>
                        <select id="rc-qty" className="form-select" value={quantity}
                          onChange={(e) => setQuantity(Number(e.target.value))}>
                          {Array.from({ length: needsProfile ? 1 : maxQuantity }, (_, i) => i + 1).map((n) => (
                            <option key={n} value={n}>{n}</option>
                          ))}
                        </select>
                      </div>

                      {formError && <div className="alert alert-warning small">{formError}</div>}

                      <div className="d-flex justify-content-between align-items-center p-3 rounded mb-3" style={{ background: '#f1f5f9' }}>
                        <span className="text-muted">Total</span>
                        <span className="fs-4 fw-bold">{formatNaira(total)}</span>
                      </div>

                      <button type="submit" className="btn btn-success btn-lg w-100"
                        disabled={paying || !selectedPlan || (needsProfile && !verified)}>
                        {paying
                          ? <><span className="spinner-border spinner-border-sm me-2"></span>Redirecting to Paystack…</>
                          : user ? <><i className="bi bi-lock-fill me-2"></i>Pay {formatNaira(total)}</>
                            : 'Sign in to buy'}
                      </button>
                      <div className="small text-muted text-center mt-2">
                        Secure payment by Paystack. PIN price includes a {formatNaira(selectedPlan?.service_fee)} service fee.
                      </div>
                    </form>
                  )}
                </div>
              </div>
            </div>

            <div className="col-lg-5">
              <div className="card border-0 shadow-sm mb-4" style={{ borderRadius: 16 }}>
                <div className="card-body p-4">
                  <h6 className="fw-bold">How it works</h6>
                  <ol className="small mb-0 ps-3">
                    <li>Choose WAEC or JAMB and pay with card, transfer or USSD.</li>
                    <li>Your PIN appears on this page within seconds and is emailed to you.</li>
                    <li>WAEC: visit <a href="https://www.waecdirect.org" target="_blank" rel="noreferrer">waecdirect.org</a>, enter your exam number, year, serial number and PIN.</li>
                    <li>JAMB results: text RESULT to 55019 / 66019 from your registered phone, or use the
                      {' '}<a href="https://efacility.jamb.gov.ng" target="_blank" rel="noreferrer">JAMB e-facility portal</a>.</li>
                  </ol>
                </div>
              </div>

              {user && otherOrders.length > 0 && (
                <div>
                  <h6 className="fw-bold mb-3">My PINs</h6>
                  {otherOrders.map((o) => <PinCard key={o.reference} order={o} />)}
                </div>
              )}
            </div>
          </div>
        </div>
      </section>
    </div>
  );
};

export default ResultChecker;
