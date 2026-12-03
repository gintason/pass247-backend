import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate, useParams, useSearchParams, Link } from 'react-router-dom';
import api, { fetchCSRFToken } from '../../api/client';
import UpgradeCTA from '../Practice/UpgradeCTA';
import LockedContent from '../Practice/LockedContent';

/**
 * Careers practice hub - /careers/:category/practice[?topic=<name>&start=practice|test]
 *
 * category: aptitude | promotion | civil
 * Lists the topics (subjects) the admin has uploaded questions for, with:
 *   - Practice   free for signed-up users (10 free questions), instant feedback
 *   - Timed Test objective questions under exam conditions (paid plan)
 * Topic pages (Aptitude / Promotion / Civil Service) deep-link here with
 * ?topic=...&start=practice so "Start Practice" opens a session directly.
 */

const CAREER_CATEGORIES = {
  aptitude: {
    title: 'Aptitude Tests',
    icon: 'bi-lightbulb-fill',
    color: '#4400ff',
    back: '/careers/aptitude',
    blurb: 'Verbal, numerical and abstract reasoning tests used in graduate and job recruitment.',
  },
  promotion: {
    title: 'Promotion Exams',
    icon: 'bi-graph-up-arrow',
    color: '#28a745',
    back: '/careers/promotion',
    blurb: 'Leadership, management and case-study questions for promotion exams.',
  },
  civil: {
    title: 'Civil Service Exams',
    icon: 'bi-bank2',
    color: '#ff6b35',
    back: '/careers/civil',
    blurb: 'General paper, current affairs and public administration for civil service exams.',
  },
};

const redirectToLogin = (navigate) => {
  sessionStorage.setItem('redirectAfterLogin', window.location.pathname + window.location.search);
  navigate(`/login?redirect=${encodeURIComponent(window.location.pathname + window.location.search)}`);
};

const CareerPractice = () => {
  const { category } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();
  const meta = CAREER_CATEGORIES[category];

  const [subjects, setSubjects] = useState([]);
  const [access, setAccess] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [starting, setStarting] = useState(null);
  const [outOfFree, setOutOfFree] = useState(false);
  const [upgrade, setUpgrade] = useState(null);
  const autoStarted = useRef(false);

  const topicParam = searchParams.get('topic');
  const startParam = searchParams.get('start');

  useEffect(() => {
    window.scrollTo(0, 0);
  }, [category]);

  useEffect(() => {
    if (!meta) return undefined;
    let cancelled = false;
    (async () => {
      await Promise.resolve();
      setLoading(true);
      try {
        const [subjectsRes, accessRes] = await Promise.all([
          api.get('/api/exams/portal/subjects/', { params: { exam_category: category } }),
          api.get('/api/exams/portal/access/').catch(() => ({ data: null })),
        ]);
        if (cancelled) return;
        setSubjects(subjectsRes.data.subjects || []);
        setAccess(accessRes.data);
        setError(null);
      } catch {
        if (!cancelled) setError('Could not load topics. Please refresh the page.');
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [category, meta]);

  const start = useCallback(async (subject, mode) => {
    if (!access?.is_authenticated) { redirectToLogin(navigate); return; }
    setStarting(`${subject.id}-${mode}`);
    setError(null);
    try {
      await fetchCSRFToken();
      const url = mode === 'test' ? '/api/exams/main-exam/start/' : '/api/exams/practice/start/';
      const res = await api.post(url, { subject_id: subject.id, exam_category: category });
      const params = new URLSearchParams({
        mode: mode === 'test' ? 'exam' : 'practice',
        subject: res.data.subject_name || subject.name,
        subject_id: String(res.data.subject_id || subject.id),
        exam_category: category,
      });
      navigate(`/practice/session/${res.data.session_id}?${params.toString()}`);
    } catch (err) {
      const statusCode = err.response?.status;
      setStarting(null);
      if (statusCode === 401 || statusCode === 403) { redirectToLogin(navigate); return; }
      if (statusCode === 402) {
        if (mode === 'test') setUpgrade(err.response.data || {});
        else setOutOfFree(true);
        return;
      }
      setError(err.response?.data?.error || 'Could not start. Please try again.');
    }
  }, [access, category, navigate]);

  // Deep link from a topic page: ?topic=Numerical%20Reasoning&start=practice
  useEffect(() => {
    if (loading || autoStarted.current || !topicParam || !startParam || access === null) return;
    const match = subjects.find((s) => s.name.toLowerCase() === topicParam.toLowerCase());
    autoStarted.current = true;
    (async () => {
      await Promise.resolve();
      const next = new URLSearchParams(searchParams);
      next.delete('start');
      setSearchParams(next, { replace: true });
      if (!match) return;
      const available = startParam === 'test' ? match.main_exam_questions : match.practice_questions;
      if (available > 0) start(match, startParam === 'test' ? 'test' : 'practice');
    })();
  }, [loading, subjects, topicParam, startParam, access, searchParams, setSearchParams, start]);

  if (!meta) {
    return (
      <div className="container py-5 text-center">
        <h4>Unknown career category</h4>
        <Link to="/careers" className="btn btn-primary mt-3">Back to Careers</Link>
      </div>
    );
  }

  const freeLeft = access?.free_questions_remaining;
  const exhausted = outOfFree || (access?.is_authenticated && !access?.full_access && freeLeft === 0);
  const withQuestions = subjects.filter((s) => s.practice_questions > 0 || s.main_exam_questions > 0);
  const empty = subjects.filter((s) => !(s.practice_questions > 0 || s.main_exam_questions > 0));

  const renderTopic = (subject) => {
    const highlighted = topicParam && subject.name.toLowerCase() === topicParam.toLowerCase();
    const hasPractice = subject.practice_questions > 0;
    const hasTest = subject.main_exam_questions > 0;
    return (
      <div className="col-md-6 col-lg-4" key={subject.id}>
        <div className={`card h-100 border-0 shadow-sm ${highlighted ? 'border border-2 border-primary' : ''}`}
          style={{ borderRadius: 16, borderTop: `4px solid ${meta.color}` }}>
          <div className="card-body p-4 d-flex flex-column">
            <h5 className="fw-bold mb-2">{subject.name}</h5>
            <div className="small text-muted mb-3">
              <span className="me-3"><i className="bi bi-pencil-square me-1"></i>{subject.practice_questions} practice</span>
              <span><i className="bi bi-stopwatch me-1"></i>{subject.main_exam_questions} test</span>
            </div>
            {!hasPractice && !hasTest && (
              <p className="small text-muted mb-3">Questions for this topic are coming soon.</p>
            )}
            <div className="mt-auto d-flex flex-wrap gap-2">
              <button className="btn btn-primary btn-sm flex-grow-1"
                disabled={!hasPractice || exhausted || Boolean(starting)}
                onClick={() => start(subject, 'practice')}>
                {starting === `${subject.id}-practice`
                  ? <span className="spinner-border spinner-border-sm"></span>
                  : <><i className="bi bi-play-fill me-1"></i>Practice</>}
              </button>
              <button className="btn btn-outline-dark btn-sm flex-grow-1"
                disabled={!hasTest || Boolean(starting)}
                onClick={() => start(subject, 'test')}>
                {starting === `${subject.id}-test`
                  ? <span className="spinner-border spinner-border-sm"></span>
                  : <><i className={`bi ${access?.full_access ? 'bi-stopwatch' : 'bi-lock-fill'} me-1`}></i>Timed Test</>}
              </button>
            </div>
          </div>
        </div>
      </div>
    );
  };

  return (
    <div className="career-practice" style={{ background: '#f8f9fa', minHeight: '100vh' }}>
      <section className="py-5 text-white" style={{ background: `linear-gradient(135deg, ${meta.color} 0%, #1a1a2e 100%)` }}>
        <div className="container">
          <nav className="small mb-3">
            <Link to="/careers" className="text-white-50 text-decoration-none">Careers</Link>
            <span className="text-white-50 mx-2">/</span>
            <Link to={meta.back} className="text-white-50 text-decoration-none">{meta.title}</Link>
            <span className="text-white-50 mx-2">/</span>
            <span>Practice</span>
          </nav>
          <h1 className="fw-bold mb-2 text-white" style={{ color: '#fff' }}><i style={{ color: '#fff' }} className={`bi ${meta.icon} me-2`}></i>{meta.title}</h1>
          <p className="lead mb-0 opacity-75">{meta.blurb}</p>
        </div>
      </section>

      <section className="py-4">
        <div className="container">
          <div className="small text-muted mb-3">
            {access?.full_access
              ? <><i className="bi bi-unlock-fill me-1 text-success"></i>Unlimited practice and timed tests</>
              : access?.is_authenticated
                ? <><i className="bi bi-gift-fill me-1 text-warning"></i>Free account: <strong>{freeLeft ?? 0}</strong> of {access?.free_questions_limit ?? 10} free practice questions left. Timed tests need a subscription.</>
                : <>Sign in to answer up to 10 free practice questions.</>}
          </div>

          {error && <div className="alert alert-warning">{error}</div>}

          {exhausted && (
            <div className="mb-4">
              <LockedContent
                title="You've used your 10 free questions"
                message="Subscribe for unlimited practice and timed tests across all career exams." />
            </div>
          )}

          {upgrade && (
            <div className="mb-4">
              <UpgradeCTA plans={upgrade.plans?.length ? upgrade.plans : undefined}
                message={upgrade.error} onClose={() => setUpgrade(null)} />
            </div>
          )}

          {loading ? (
            <div className="text-center py-5"><span className="spinner-border text-primary"></span></div>
          ) : subjects.length === 0 ? (
            <div className="text-center py-5 text-muted">
              <i className="bi bi-journal-x display-4 d-block mb-3"></i>
              <h5 className="text-dark">No questions yet</h5>
              <p>{meta.title} questions will appear here once they are uploaded.</p>
            </div>
          ) : (
            <div className="row g-4">
              {withQuestions.map(renderTopic)}
              {empty.map(renderTopic)}
            </div>
          )}
        </div>
      </section>
    </div>
  );
};

export default CareerPractice;
