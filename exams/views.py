from rest_framework import generics, permissions, status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.response import Response
from rest_framework.pagination import PageNumberPagination
from django.db.models import Q, Count, Avg, Sum
from django.utils import timezone
from django.core.mail import send_mail
from django.conf import settings
from .models import *
from .serializers import *
from users.models import UserProfile, UserActivity
from django.contrib.auth import authenticate, login, logout
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods
from django.contrib.auth.decorators import login_required
from django.middleware.csrf import get_token
import json
import random
import tempfile
import os
from .bulk_upload_utils import process_excel_upload, auto_create_question_banks, generate_bulk_upload_template
from datetime import datetime
from .serializers import QuestionBankListSerializer, QuestionBankSerializer
from django.http import JsonResponse
from exams.models import PracticeSession, UserPerformance, FreeTrialUsage
from utils.admin_access import admin_or_premium_required, admin_or_login_required, auto_set_admin_premium, is_admin
from utils.rate_limit import rate_limit
from utils.access import (
    FREE_QUESTION_LIMIT, can_answer_question, free_question_status, free_questions_remaining,
    subscription_payload, has_full_access as has_platform_access,
)

# Payment integration import
try:
    from payments.utils import check_user_access
except ImportError:
    check_user_access = None



_THEORY_STOPWORDS = {
    'the', 'a', 'an', 'and', 'or', 'of', 'to', 'in', 'on', 'for', 'is', 'are', 'was',
    'were', 'be', 'by', 'with', 'as', 'at', 'it', 'its', 'this', 'that', 'which', 'from',
    'into', 'their', 'they', 'them', 'he', 'she', 'his', 'her', 'can', 'will', 'also',
}


def theory_answer_matches(answer, model_answer, threshold=0.5):
    """True when `answer` contains at least `threshold` of the model answer's key words."""
    import re as _re

    def words(text):
        return {w for w in _re.findall(r'[a-z0-9]+', str(text or '').lower())
                if len(w) > 2 and w not in _THEORY_STOPWORDS}

    key = words(model_answer)
    if not key:
        return False
    given = words(answer)
    return len(key & given) / len(key) >= threshold

class StandardResultsSetPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100


class ExamCategoryViewSet(viewsets.ModelViewSet):
    queryset = ExamCategory.objects.filter(is_active=True)
    serializer_class = ExamCategorySerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    pagination_class = StandardResultsSetPagination


class SubjectViewSet(viewsets.ModelViewSet):
    queryset = Subject.objects.filter(is_active=True)
    serializer_class = SubjectSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    filterset_fields = []
    search_fields = ['name', 'code']
    pagination_class = StandardResultsSetPagination
    
    def get_queryset(self):
        queryset = super().get_queryset()
        exam_category_param = self.request.query_params.get('exam_categories')
        if exam_category_param:
            if exam_category_param.isdigit():
                queryset = queryset.filter(exam_categories__id=exam_category_param)
            else:
                queryset = queryset.filter(
                    Q(exam_categories__name__iexact=exam_category_param) |
                    Q(exam_categories__display_name__iexact=exam_category_param)
                )
        return queryset.distinct()


class QuestionViewSet(viewsets.ModelViewSet):
    queryset = Question.objects.filter(is_published=True)
    serializer_class = QuestionSerializer
    filterset_fields = ['subject', 'exam_category', 'difficulty', 'question_type']
    search_fields = ['question_text']
    pagination_class = StandardResultsSetPagination

    def get_permissions(self):
        # SECURITY: creating/editing/deleting questions must be admin-only.
        # IsAuthenticatedOrReadOnly previously let ANY logged-in user write.
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            return [permissions.IsAdminUser()]
        return [permissions.IsAuthenticatedOrReadOnly()]

    @action(detail=True, methods=['post'])
    def increment_usage(self, request, pk=None):
        question = self.get_object()
        question.times_used += 1
        question.save()
        return Response({'status': 'usage count incremented'})


def _get_user_full_access(user):
    """Helper to check if user has full access via paid plan, bank subscription, or admin status"""
    # ============================================================
    # ADMIN BYPASS
    # ============================================================
    if user.is_staff or user.is_superuser:
        return True
    
    try:
        from payments.models import UserPlanSubscription
        has_paid_plan = UserPlanSubscription.objects.filter(
            user=user,
            is_active=True,
            end_date__gte=timezone.now()
        ).exists()
    except (ImportError, Exception):
        has_paid_plan = False
    
    has_bank_subscription = UserSubscription.objects.filter(
        user=user,
        is_active=True
    ).exists()
    
    has_premium_profile = (
        hasattr(user, 'profile') and 
        user.profile.is_premium and 
        user.profile.premium_expiry and 
        user.profile.premium_expiry > timezone.now()
    )
    
    return has_paid_plan or has_bank_subscription or has_premium_profile


class QuestionBankViewSet(viewsets.ModelViewSet):
    queryset = QuestionBank.objects.filter(is_active=True)
    serializer_class = QuestionBankSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    filterset_fields = ['subject', 'exam_year', 'is_free']
    search_fields = ['name', 'description']
    pagination_class = StandardResultsSetPagination
    
    def get_serializer_class(self):
        if self.action == 'list':
            return QuestionBankListSerializer
        return QuestionBankSerializer
    
    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['request'] = self.request
        return context
    
    def get_queryset(self):
        queryset = super().get_queryset()
        # Banks created on the fly by the Practice Portal / Main Exam engine
        # are internal; listing them here would duplicate subjects in the
        # existing practice pages. ?bank_type=PRACTICE opts in explicitly.
        bank_type = (self.request.query_params.get('bank_type') or '').upper()
        if self.action == 'list':
            queryset = queryset.filter(is_auto_generated=False)
            if bank_type in dict(QuestionBank.BANK_TYPES):
                queryset = queryset.filter(bank_type=bank_type)
            else:
                queryset = queryset.filter(bank_type=QuestionBank.BANK_TYPE_EXAM)
        exam_category_param = self.request.query_params.get('exam_category')
        if exam_category_param:
            if exam_category_param.isdigit():
                queryset = queryset.filter(exam_category__id=exam_category_param)
            else:
                queryset = queryset.filter(
                    Q(exam_category__name__iexact=exam_category_param) |
                    Q(exam_category__display_name__iexact=exam_category_param)
                )
        subject_param = self.request.query_params.get('subject')
        if subject_param:
            if subject_param.isdigit():
                queryset = queryset.filter(subject__id=subject_param)
            else:
                queryset = queryset.filter(
                    Q(subject__name__iexact=subject_param) |
                    Q(subject__code__iexact=subject_param)
                )
        return queryset.distinct()
    
    @action(detail=True, methods=['get'])
    def questions(self, request, pk=None):
        """Get questions from a question bank (with free trial limits - admin bypass)"""
        question_bank = self.get_object()
        
        # Admin bypass
        if is_admin(request.user):
            questions = question_bank.questions.order_by('id')
            if request.query_params.get('randomize') == 'true':
                questions = list(questions)
                random.shuffle(questions)
            limit = request.query_params.get('limit')
            if limit:
                questions = questions[:int(limit)]
            serializer = QuestionSerializer(questions, many=True, context={'request': request})
            return Response({
                'questions': serializer.data,
                'admin_bypass': True,
                'message': 'Admin access: Full question bank unlocked'
            })
        
        if not request.user.is_authenticated:
            return Response(
                {'error': 'Please login to access questions'}, 
                status=status.HTTP_401_UNAUTHORIZED
            )
        
        # ============================================================
        # UPDATED: Check both paid plan AND bank subscription
        # ============================================================
        has_full_access = _get_user_full_access(request.user)
        # ============================================================
        
        questions = question_bank.questions.order_by('id')
        
        if request.query_params.get('randomize') == 'true':
            questions = list(questions)
            random.shuffle(questions)
        
        if not has_full_access:
            # Free users: 10 questions in total across Practice and Exams.
            remaining = free_questions_remaining(request.user)
            if remaining <= 0:
                return Response(subscription_payload(
                    'questions', subject=question_bank.subject.name,
                    free_questions_limit=FREE_QUESTION_LIMIT),
                    status=status.HTTP_402_PAYMENT_REQUIRED)
            questions = questions[:remaining]
            return Response({
                'questions': QuestionSerializer(questions, many=True, context={'request': request}).data,
                'trial_info': {
                    'total_free': FREE_QUESTION_LIMIT,
                    'used': FREE_QUESTION_LIMIT - remaining,
                    'remaining': remaining,
                    'subject': question_bank.subject.name,
                },
            })

        limit = request.query_params.get('limit')
        if limit:
            questions = questions[:int(limit)]
        serializer = QuestionSerializer(questions, many=True, context={'request': request})
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    def submit_answer_trial(self, request, pk=None):
        """Submit answer for trial question and track usage"""
        question_bank = self.get_object()
        
        user = None
        if request.user.is_authenticated:
            user = request.user
        else:
            auth_header = request.headers.get('Authorization', '')
            if auth_header.startswith('Bearer '):
                token_key = auth_header[7:]
                from rest_framework.authtoken.models import Token
                try:
                    token = Token.objects.get(key=token_key)
                    user = token.user
                except Token.DoesNotExist:
                    pass
        
        if not user:
            return Response(
                {'error': 'Please login to submit answers'}, 
                status=status.HTTP_401_UNAUTHORIZED
            )
        
        question_id = request.data.get('question_id')
        selected_answer = request.data.get('selected_answer')
        time_spent = request.data.get('time_spent_seconds', 0)
        session_id = request.data.get('session_id')
        
        try:
            question = Question.objects.get(id=question_id)
        except Question.DoesNotExist:
            return Response({'error': 'Question not found'}, status=status.HTTP_404_NOT_FOUND)
        
        # Free users: 10 questions in total across Practice and Exams. Checked
        # before anything is saved; the answer is not revealed when blocked.
        if not can_answer_question(user, question.id):
            return Response(subscription_payload(
                'questions', upgrade_prompt={'message': f"You've used your {FREE_QUESTION_LIMIT} free questions.",
                                             'upgrade_url': '/payment-plans'}),
                status=status.HTTP_402_PAYMENT_REQUIRED)

        is_correct = False
        if question.question_type == 'OBJECTIVE' and selected_answer and question.correct_answer:
            is_correct = (question.correct_answer.upper() == selected_answer.upper())
        
        # Save to UserAnswer
        if session_id:
            try:
                active_session = PracticeSession.objects.get(id=int(session_id), user=user)
                if active_session.status != 'COMPLETED':
                    UserAnswer.objects.update_or_create(
                        session=active_session,
                        question=question,
                        defaults={
                            'selected_answer': selected_answer,
                            'is_correct': is_correct,
                            'time_spent_seconds': time_spent,
                            'feedback_shown': True,
                            'feedback_viewed_at': timezone.now()
                        }
                    )
                    correct_count = UserAnswer.objects.filter(session=active_session, is_correct=True).count()
                    wrong_count = UserAnswer.objects.filter(session=active_session, is_correct=False).count()
                    active_session.answered_questions = correct_count + wrong_count
                    active_session.correct_answers = correct_count
                    active_session.wrong_answers = wrong_count
                    active_session.time_spent_seconds = (active_session.time_spent_seconds or 0) + time_spent
                    if active_session.total_questions > 0:
                        active_session.percentage = (correct_count / active_session.total_questions) * 100
                    active_session.save()
            except PracticeSession.DoesNotExist:
                pass
            except Exception:
                pass
        
        # Admin bypass
        if is_admin(user):
            return Response({
                'is_correct': is_correct,
                'correct_answer': question.get_correct_answer_display() if question.question_type == 'OBJECTIVE' else question.model_answer,
                'explanation': question.explanation,
                'admin_bypass': True,
                'message': 'Admin access: No trial limits'
            })
        
        # ============================================================
        # UPDATED: Check both paid plan AND bank subscription
        # ============================================================
        has_full_access = _get_user_full_access(user)
        # ============================================================
        
        if has_full_access:
            return Response({
                'is_correct': is_correct,
                'correct_answer': question.get_correct_answer_display() if question.question_type == 'OBJECTIVE' else question.model_answer,
                'explanation': question.explanation,
                'message': 'Answer submitted successfully',
                'has_full_access': True
            })
        
        # Per-subject counter kept for reporting; the limit itself is the
        # global one (utils.access).
        trial, _ = FreeTrialUsage.objects.get_or_create(
            user=user, subject=question_bank.subject, defaults={'questions_answered': 0})
        trial.questions_answered += 1
        trial.save(update_fields=['questions_answered', 'last_answered_date'])

        remaining = free_questions_remaining(user)
        response_data = {
            'is_correct': is_correct,
            'correct_answer': question.get_correct_answer_display() if question.question_type == 'OBJECTIVE' else question.model_answer,
            'explanation': question.explanation,
            'trial_remaining': remaining,
            'trial_total': FREE_QUESTION_LIMIT,
        }
        if remaining <= 0:
            response_data['upgrade_prompt'] = {
                'message': f"You've used all {FREE_QUESTION_LIMIT} free questions. Subscribe for unlimited "
                           "practice, exams, notes, syllabuses and past questions!",
                'upgrade_url': '/payment-plans',
            }
        return Response(response_data)


class FreeTrialViewSet(viewsets.ViewSet):
    permission_classes = [permissions.IsAuthenticated]
    
    @action(detail=False, methods=['get'])
    def status(self, request):
        if is_admin(request.user):
            return Response([{
                'subject': 'Admin Access',
                'subject_id': 0,
                'questions_answered': 0,
                'total_free': 999999,
                'remaining': 999999,
                'has_upgraded': True,
                'bank_id': 0,
                'bank_name': 'Admin Unlimited Access',
                'admin_bypass': True
            }])
        
        # Check for full access
        if _get_user_full_access(request.user):
            subjects = Subject.objects.filter(is_active=True)
            data = []
            for subject in subjects:
                data.append({
                    'subject': subject.name,
                    'subject_id': subject.id,
                    'questions_answered': 0,
                    'total_free': 'unlimited',
                    'remaining': 'unlimited',
                    'has_upgraded': True,
                    'bank_id': 0,
                    'bank_name': 'Full Access',
                    'is_premium': True
                })
            return Response(data)
        
        remaining = free_questions_remaining(request.user)
        data = [{
            'subject': subject.name,
            'subject_id': subject.id,
            'questions_answered': FREE_QUESTION_LIMIT - remaining,
            'total_free': FREE_QUESTION_LIMIT,
            'remaining': remaining,
            'has_upgraded': False,
            'bank_id': 0,
            'bank_name': 'Free questions (all subjects)',
            'shared_allowance': True,
        } for subject in Subject.objects.filter(is_active=True)]
        return Response(data)
    
    @action(detail=True, methods=['get'])
    def subject_status(self, request, pk=None):
        if is_admin(request.user):
            return Response({
                'subject': 'Admin Access',
                'total_questions_answered': 0,
                'total_remaining': 999999,
                'banks': [{
                    'bank_id': 0,
                    'bank_name': 'Admin Unlimited Access',
                    'questions_answered': 0,
                    'total_free': 999999,
                    'remaining': 999999
                }],
                'has_upgraded': True,
                'admin_bypass': True
            })
        
        try:
            subject = Subject.objects.get(id=pk)
        except Subject.DoesNotExist:
            return Response({'error': 'Subject not found'}, status=status.HTTP_404_NOT_FOUND)
        
        if _get_user_full_access(request.user):
            banks = QuestionBank.objects.filter(subject=subject)
            bank_data = []
            for bank in banks:
                bank_data.append({
                    'bank_id': bank.id,
                    'bank_name': bank.name,
                    'questions_answered': 0,
                    'total_free': 'unlimited',
                    'remaining': 'unlimited'
                })
            return Response({
                'subject': subject.name,
                'total_questions_answered': 0,
                'total_remaining': 'unlimited',
                'banks': bank_data,
                'has_upgraded': True
            })
        
        remaining = free_questions_remaining(request.user)
        banks = QuestionBank.objects.filter(subject=subject, is_auto_generated=False)
        return Response({
            'subject': subject.name,
            'total_questions_answered': FREE_QUESTION_LIMIT - remaining,
            'total_remaining': remaining,
            'banks': [{
                'bank_id': bank.id,
                'bank_name': bank.name,
                'questions_answered': FREE_QUESTION_LIMIT - remaining,
                'total_free': FREE_QUESTION_LIMIT,
                'remaining': remaining,
            } for bank in banks],
            'has_upgraded': False,
            'shared_allowance': True,
        })


class SessionError(Exception):
    """Raised inside session actions; rendered as {'error', 'code'} JSON."""

    def __init__(self, message, code, http_status):
        super().__init__(message)
        self.message, self.code, self.http_status = message, code, http_status


class PracticeSessionViewSet(viewsets.ModelViewSet):
    serializer_class = PracticeSessionSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardResultsSetPagination
    
    def get_queryset(self):
        return PracticeSession.objects.filter(user=self.request.user)

    def get_object(self):
        """
        Structured 404 instead of DRF's bare {"detail": "Not found."}: the
        session id may be wrong, deleted, or belong to another account (e.g.
        after logging in as someone else in the same browser).
        """
        lookup = self.kwargs.get(self.lookup_field)
        session = PracticeSession.objects.filter(pk=lookup).select_related(
            'question_bank__subject', 'question_bank__exam_category').first() \
            if str(lookup).isdigit() else None
        if session is None or session.user_id != self.request.user.id:
            raise SessionError(
                'This practice session could not be found for your account. '
                'Please start a new session.',
                'session_not_found', status.HTTP_404_NOT_FOUND)
        self.check_object_permissions(self.request, session)
        return session

    def handle_exception(self, exc):
        if isinstance(exc, SessionError):
            return Response({'error': exc.message, 'code': exc.code}, status=exc.http_status)
        return super().handle_exception(exc)

    def create(self, request, *args, **kwargs):
        """
        Validate before creating: unknown bank -> 404, empty bank -> 400
        (an empty session is what produced the 404 on current_question), and
        Main Exam / timed sessions need a paid plan -> 402.
        """
        from .views_portal import has_main_exam_access, upgrade_required_response
        bank_id = request.data.get('question_bank')
        bank = QuestionBank.objects.filter(id=bank_id).first() if str(bank_id).isdigit() else None
        if bank is None:
            return Response({'error': 'Question bank not found', 'code': 'bank_not_found'},
                            status=status.HTTP_404_NOT_FOUND)
        if not bank.questions.exists():
            return Response({
                'error': f'"{bank.name}" has no questions yet. Please choose another subject.',
                'code': 'no_questions'}, status=status.HTTP_400_BAD_REQUEST)
        session_type = str(request.data.get('session_type') or 'PRACTICE').upper()
        # Main Exam banks built by /main-exam/start/ hold the paid papers;
        # they cannot be opened through this endpoint under another type.
        main_exam_bank = bank.is_auto_generated and bank.bank_type == QuestionBank.BANK_TYPE_EXAM
        if (session_type in ('EXAM', 'TIMED') or main_exam_bank) and not has_main_exam_access(request.user):
            return upgrade_required_response()
        return super().create(request, *args, **kwargs)
    
    def perform_create(self, serializer):
        question_bank = QuestionBank.objects.get(id=self.request.data.get('question_bank'))
        questions = list(question_bank.questions.all())
        random.shuffle(questions)
        questions_order = [q.id for q in questions]
        serializer.save(
            user=self.request.user,
            total_questions=len(questions),
            questions_order=questions_order
        )

    def _current_question_or_error(self, session):
        """
        Current question, skipping ids whose Question was deleted after the
        session started. Raises SessionError with a code the frontend acts on.
        """
        if session.status == 'COMPLETED':
            raise SessionError('Session already completed', 'session_completed',
                               status.HTTP_400_BAD_REQUEST)
        order = session.questions_order or []
        if not order:
            raise SessionError('This session has no questions. Please start a new session.',
                               'no_questions', status.HTTP_400_BAD_REQUEST)
        existing = set(Question.objects.filter(id__in=order).values_list('id', flat=True))
        index = session.current_question_index
        while index < len(order) and order[index] not in existing:
            index += 1
        if index >= len(order):
            # Nothing left to answer: the frontend shows the summary.
            raise SessionError('Session already completed', 'session_finished',
                               status.HTTP_400_BAD_REQUEST)
        if index != session.current_question_index:
            session.current_question_index = index
            session.save(update_fields=['current_question_index'])
        return Question.objects.get(id=order[index])

    def _session_info(self, session):
        from .views_portal import session_time_remaining
        from .category_utils import category_slug
        bank = session.question_bank
        return {
            'id': session.id,
            'session_type': session.session_type,
            'status': session.status,
            'total_questions': session.total_questions,
            'correct_answers': session.correct_answers,
            'wrong_answers': session.wrong_answers,
            'question_bank_name': bank.name,
            'bank_type': bank.bank_type,
            'subject_id': bank.subject_id,
            'subject_name': bank.subject.name,
            'exam_category': category_slug(bank.exam_category),
            'duration_minutes': bank.duration_minutes if session.session_type == 'EXAM' else None,
            'time_remaining_seconds': session_time_remaining(session),
        }

    @action(detail=True, methods=['post'])
    def check_answer(self, request, pk=None):
        session = self.get_object()
        
        if request.user.is_authenticated and session.user != request.user:
            return Response(
                {'error': 'You do not have permission to answer this session'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        if not request.user.is_authenticated:
            auth_header = request.headers.get('Authorization', '')
            if auth_header.startswith('Bearer '):
                token_key = auth_header[7:]
                from rest_framework.authtoken.models import Token
                try:
                    token = Token.objects.get(key=token_key)
                    if session.user != token.user:
                        return Response(
                            {'error': 'You do not have permission to answer this session'},
                            status=status.HTTP_403_FORBIDDEN
                        )
                except Token.DoesNotExist:
                    return Response(
                        {'error': 'Invalid authentication'},
                        status=status.HTTP_401_UNAUTHORIZED
                    )
            else:
                return Response(
                    {'error': 'Please login to check answers'},
                    status=status.HTTP_401_UNAUTHORIZED
                )
        
        question_id = request.data.get('question_id')
        selected_answer = str(request.data.get('selected_answer') or '').strip()
        try:
            time_spent = max(0, int(request.data.get('time_spent_seconds', 0) or 0))
        except (TypeError, ValueError):
            time_spent = 0

        if session.status == 'COMPLETED':
            return Response({'error': 'Session already completed', 'code': 'session_completed'},
                            status=status.HTTP_400_BAD_REQUEST)
        if not selected_answer:
            return Response({'error': 'Please select an answer first', 'code': 'answer_required'},
                            status=status.HTTP_400_BAD_REQUEST)

        from .views_portal import session_time_remaining
        remaining = session_time_remaining(session)
        # 60s grace for network latency on the last answer.
        if remaining == 0 and (timezone.now() - session.started_at).total_seconds() > \
                session.question_bank.duration_minutes * 60 + 60:
            return Response({'error': "Time is up for this exam. Submit to see your result.",
                             'code': 'time_up'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            question = Question.objects.get(id=question_id)
        except (Question.DoesNotExist, ValueError, TypeError):
            return Response({'error': 'Question not found', 'code': 'question_not_found'},
                            status=status.HTTP_404_NOT_FOUND)

        # Free users: 10 questions in total across Practice and Exams.
        if not can_answer_question(request.user, question.id):
            return Response(subscription_payload('questions'), status=status.HTTP_402_PAYMENT_REQUIRED)
        
        current_question = session.get_next_question()
        if not current_question or current_question.id != question.id:
            return Response(
                {'error': 'This is not the current question'}, 
                status=status.HTTP_400_BAD_REQUEST
            )
        
        is_correct = False
        points_earned = 0
        if question.question_type == 'OBJECTIVE':
            is_correct = bool(question.correct_answer) and \
                question.correct_answer.upper() == selected_answer.upper()
            if is_correct:
                points_earned = 25
        elif question.model_answer:
            # Theory: accept when the answer covers at least half of the
            # model answer's key words (the student also sees the model
            # answer, so this is a guide rather than final marking).
            is_correct = theory_answer_matches(selected_answer, question.model_answer)
            if is_correct:
                points_earned = 25
        
        answer, created = UserAnswer.objects.update_or_create(
            session=session,
            question=question,
            defaults={
                'selected_answer': selected_answer,
                'is_correct': is_correct,
                'time_spent_seconds': time_spent,
                'feedback_shown': True,
                'feedback_viewed_at': timezone.now()
            }
        )
        
        if is_correct:
            try:
                profile = request.user.profile
                profile.total_points = (profile.total_points or 0) + points_earned
                profile.total_questions_answered = (profile.total_questions_answered or 0) + 1
                profile.save()
            except Exception:
                pass
        
        correct_count = UserAnswer.objects.filter(session=session, is_correct=True).count()
        wrong_count = UserAnswer.objects.filter(session=session, is_correct=False).count()
        
        session.answered_questions = correct_count + wrong_count
        session.correct_answers = correct_count
        session.wrong_answers = wrong_count
        session.time_spent_seconds = (session.time_spent_seconds or 0) + time_spent
        
        if session.total_questions > 0 and (correct_count + wrong_count) > 0:
            session.percentage = (correct_count / session.total_questions) * 100
        else:
            session.percentage = 0
        
        session.save()
        
        response_data = {
            'is_correct': is_correct,
            'correct_option': question.correct_answer if question.question_type == 'OBJECTIVE' else None,
            'correct_answer': question.get_correct_answer_display() if question.question_type == 'OBJECTIVE' else question.model_answer,
            'explanation': question.explanation,
            'points_earned': points_earned,
            'next_question_available': session.current_question_index < len(session.questions_order) - 1,
            'question_id': question.id,
            'reference': question.reference,
            'question_type': question.question_type,
            'session_stats': {
                'correct': session.correct_answers,
                'wrong': session.wrong_answers,
                'answered': session.answered_questions,
                'percentage': session.percentage
            }
        }
        return Response(response_data)

    @action(detail=True, methods=['post'])
    def next_question(self, request, pk=None):
        session = self.get_object()
        
        if session.status == 'COMPLETED':
            return Response({
                'status': 'completed',
                'session': {
                    'id': session.id,
                    'status': session.status,
                    'total_questions': session.total_questions,
                    'correct_answers': session.correct_answers,
                    'wrong_answers': session.wrong_answers,
                    'answered_questions': session.answered_questions,
                    'percentage': session.percentage,
                    'time_spent_seconds': session.time_spent_seconds,
                    'question_bank_name': session.question_bank.name,
                },
                'total_questions': session.total_questions,
                'correct': session.correct_answers,
                'wrong': session.wrong_answers,
                'skipped': session.total_questions - session.answered_questions,
                'answered': session.answered_questions,
                'percentage': session.percentage,
                'time_spent_seconds': session.time_spent_seconds
            }, status=status.HTTP_200_OK)
        
        is_trial = request.data.get('is_trial', False)
        current_question = session.get_next_question()
        
        if current_question and not is_trial:
            answer_exists = UserAnswer.objects.filter(session=session, question=current_question).exists()
            if not answer_exists:
                return Response(
                    {'error': 'Please answer the current question first'},
                    status=status.HTTP_400_BAD_REQUEST
                )
        
        if session.current_question_index < len(session.questions_order) - 1:
            session.current_question_index += 1
            session.save()
            next_question = session.get_next_question()
            serializer = QuestionWithExplanationSerializer(next_question, context={'request': request})
            return Response({
                'status': 'moving to next question',
                'question': serializer.data,
                'question_index': session.current_question_index,
                'total_questions': len(session.questions_order)
            })
        else:
            return self.complete_session(request, pk)

    @action(detail=True, methods=['get'])
    def current_question(self, request, pk=None):
        """
        Errors are structured {'error', 'code'} so the session page can react:
        session_not_found (404), session_completed / session_finished (400 ->
        show summary), no_questions (400 -> back to subject list).
        """
        session = self.get_object()
        question = self._current_question_or_error(session)
        answer = UserAnswer.objects.filter(session=session, question=question).first()
        response_data = {
            'question': QuestionWithExplanationSerializer(question, context={'request': request}).data,
            'question_index': session.current_question_index,
            'total_questions': len(session.questions_order),
            'has_been_answered': answer is not None,
            'previous_answer': answer.selected_answer if answer else None,
            'was_correct': answer.is_correct if answer else None,
            'session': self._session_info(session),
        }
        return Response(response_data)
    
    @action(detail=True, methods=['post'])
    def goto_question(self, request, pk=None):
        """
        Jump directly to any question by its index in the session.

        Random access is a full-access feature: subscribed users (and admins)
        can open a bank and answer questions in any order. Trial users stay on
        the sequential, capped flow, so this returns 402 for them.
        """
        session = self.get_object()

        if session.status == 'COMPLETED':
            return Response(
                {'error': 'Session already completed'},
                status=status.HTTP_400_BAD_REQUEST
            )

        if not _get_user_full_access(request.user):
            return Response(
                {'error': 'Upgrade to jump between questions.'},
                status=status.HTTP_402_PAYMENT_REQUIRED
            )

        try:
            index = int(request.data.get('question_index'))
        except (TypeError, ValueError):
            return Response(
                {'error': 'question_index must be an integer'},
                status=status.HTTP_400_BAD_REQUEST
            )

        total = len(session.questions_order or [])
        if index < 0 or index >= total:
            return Response(
                {'error': f'question_index out of range (0-{max(total - 1, 0)})'},
                status=status.HTTP_400_BAD_REQUEST
            )

        session.current_question_index = index
        session.save(update_fields=['current_question_index'])

        question = session.get_next_question()
        answer = UserAnswer.objects.filter(session=session, question=question).first()
        return Response({
            'question': QuestionWithExplanationSerializer(question, context={'request': request}).data,
            'question_index': session.current_question_index,
            'total_questions': total,
            'has_been_answered': answer is not None,
            'previous_answer': answer.selected_answer if answer else None,
            'was_correct': answer.is_correct if answer else None,
        })
    
    @action(detail=True, methods=['post'])
    def skip_question(self, request, pk=None):
        session = self.get_object()
        if session.status == 'COMPLETED':
            return Response({'error': 'Session already completed'}, status=status.HTTP_400_BAD_REQUEST)
        current_question = session.get_next_question()
        if current_question:
            UserAnswer.objects.create(
                session=session,
                question=current_question,
                selected_answer='SKIPPED',
                is_correct=None,
                feedback_shown=False
            )
        has_next = session.move_to_next_question()
        return Response({
            'status': 'question skipped',
            'has_next': has_next,
            'next_question_available': has_next
        })
    
    @action(detail=True, methods=['get'])
    def review_wrong_answers(self, request, pk=None):
        session = self.get_object()
        wrong_answers = session.answers.filter(is_correct=False).select_related('question')
        review_data = []
        for answer in wrong_answers:
            review_data.append({
                'question': QuestionWithExplanationSerializer(answer.question, context={'request': request}).data,
                'user_answer': answer.selected_answer,
                'correct_answer': answer.question.get_correct_answer_display(),
                'explanation': answer.question.explanation,
                'answered_at': answer.answered_at
            })
        return Response({'total_wrong': len(review_data), 'questions': review_data})

    @action(detail=True, methods=['post'])
    def complete_session(self, request, pk=None):
        session = self.get_object()
        
        for question_id in session.questions_order:
            if not UserAnswer.objects.filter(session=session, question_id=question_id).exists():
                try:
                    question = Question.objects.get(id=question_id)
                    UserAnswer.objects.create(
                        session=session,
                        question=question,
                        selected_answer='NOT_ANSWERED',
                        is_correct=None,
                        feedback_shown=False
                    )
                except Question.DoesNotExist:
                    continue
        
        all_answers = UserAnswer.objects.filter(session=session)
        correct_count = all_answers.filter(is_correct=True).count()
        wrong_count = all_answers.filter(is_correct=False).count()
        answered_count = correct_count + wrong_count
        
        session.status = 'COMPLETED'
        session.answered_questions = answered_count
        session.correct_answers = correct_count
        session.wrong_answers = wrong_count
        session.completed_at = timezone.now()
        session.is_submitted = True
        
        if session.total_questions > 0:
            session.percentage = (correct_count / session.total_questions) * 100
            session.score = correct_count
        else:
            session.percentage = 0.0
            session.score = 0
        
        session.save()
        
        try:
            ExamResult.objects.get_or_create(
                session=session,
                defaults={'time_taken': str(session.time_spent_seconds // 60) + ' minutes'}
            )
        except Exception:
            pass
        
        try:
            update_user_performance(request.user, session)
        except Exception:
            pass
        
        if session.session_type == 'EXAM':
            try:
                send_result_email(request.user, session)
            except Exception:
                pass
        
        response_data = {
            'session': {
                'id': session.id,
                'status': session.status,
                'total_questions': session.total_questions,
                'correct_answers': session.correct_answers,
                'wrong_answers': session.wrong_answers,
                'answered_questions': session.answered_questions,
                'percentage': session.percentage,
                'time_spent_seconds': session.time_spent_seconds,
                'question_bank_name': session.question_bank.name,
            },
            'total_questions': session.total_questions,
            'correct': session.correct_answers,
            'wrong': session.wrong_answers,
            'skipped': session.total_questions - answered_count,
            'answered': answered_count,
            'percentage': session.percentage,
            'time_spent_seconds': session.time_spent_seconds
        }
        return Response(response_data, status=status.HTTP_200_OK)


def update_user_performance(user, session):
    performance, created = UserPerformance.objects.get_or_create(
        user=user,
        subject=session.question_bank.subject,
        exam_category=session.question_bank.exam_category,
        defaults={
            'total_practices': 0,
            'total_questions_attempted': 0,
            'total_correct': 0
        }
    )
    performance.total_practices += 1
    performance.total_questions_attempted += session.total_questions
    performance.total_correct += session.correct_answers
    performance.average_score = (performance.total_correct / performance.total_questions_attempted) * 100 if performance.total_questions_attempted > 0 else 0
    if session.percentage > performance.best_score:
        performance.best_score = session.percentage
    performance.last_practiced = timezone.now()
    performance.total_time_spent_minutes += session.time_spent_seconds // 60
    performance.save()


def send_result_email(user, session):
    subject = f"Your {session.question_bank.name} Exam Results"
    message = f"""
    Dear {user.username},
    
    Thank you for completing the {session.question_bank.name} exam.
    
    Your Results:
    - Score: {session.score}/{session.total_questions}
    - Percentage: {session.percentage:.2f}%
    - Correct Answers: {session.correct_answers}
    - Wrong Answers: {session.wrong_answers}
    - Time Spent: {session.time_spent_seconds // 60} minutes
    
    Keep practicing to improve your score!
    
    Best regards,
    Your Exam Platform Team
    """
    try:
        send_mail(subject, message, settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=False)
        if hasattr(session, 'exam_result'):
            session.exam_result.email_sent = True
            session.exam_result.email_sent_at = timezone.now()
            session.exam_result.save()
    except Exception:
        pass


class UserPerformanceViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = UserPerformanceSerializer
    permission_classes = [permissions.IsAuthenticated]
    
    def get_queryset(self):
        return UserPerformance.objects.filter(user=self.request.user)
    
    @action(detail=False, methods=['get'])
    def dashboard(self, request):
        performances = self.get_queryset()
        total_exams = PracticeSession.objects.filter(user=request.user).count()
        completed_exams = PracticeSession.objects.filter(user=request.user, status='COMPLETED').count()
        avg_score = performances.aggregate(Avg('average_score'))['average_score__avg'] or 0
        recent_sessions = PracticeSession.objects.filter(
            user=request.user, status='COMPLETED'
        ).order_by('-completed_at')[:5]
        recent_data = []
        for session in recent_sessions:
            recent_data.append({
                'date': session.completed_at,
                'exam': session.question_bank.name,
                'score': session.score,
                'percentage': session.percentage
            })
        return Response({
            'total_exams_taken': total_exams,
            'completed_exams': completed_exams,
            'average_score': round(avg_score, 2),
            'subject_performance': UserPerformanceSerializer(performances, many=True).data,
            'recent_activities': recent_data
        })


class BookmarkViewSet(viewsets.ModelViewSet):
    serializer_class = serializers.ModelSerializer
    permission_classes = [permissions.IsAuthenticated]
    
    def get_serializer_class(self):
        from .serializers import QuestionSerializer
        if self.action == 'list':
            return serializers.ModelSerializer
        return super().get_serializer_class()
    
    def get_queryset(self):
        return Bookmark.objects.filter(user=self.request.user)
    
    def perform_create(self, serializer):
        serializer.save(user=self.request.user)
    
    @action(detail=False, methods=['get'])
    def questions(self, request):
        bookmarks = self.get_queryset().select_related('question')
        questions = [b.question for b in bookmarks]
        serializer = QuestionSerializer(questions, many=True, context={'request': request})
        return Response(serializer.data)


# ============================================================
# CSRF, AUTH, AND PROFILE ENDPOINTS
# ============================================================
@ensure_csrf_cookie
@require_http_methods(["GET"])
def get_csrf_token(request):
    csrf_token = get_token(request)
    return JsonResponse({'csrfToken': csrf_token, 'success': True})


@rate_limit('login', limit=10, period_seconds=300)
def api_login(request):
    if request.method == 'POST':
        data = json.loads(request.body)
        username = data.get('username')
        password = data.get('password')
        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            UserActivity.objects.create(user=user, activity_type='LOGIN', description='User logged in via API')
            return JsonResponse({
                'success': True,
                'user': {
                    'id': user.id, 'username': user.username, 'email': user.email,
                    'first_name': user.first_name, 'last_name': user.last_name,
                    'is_premium': user.profile.is_premium or is_admin(user)
                }
            })
        else:
            return JsonResponse({'success': False, 'message': 'Invalid credentials'}, status=400)


@login_required
def api_logout(request):
    if request.method == 'POST':
        logout(request)
        return JsonResponse({'success': True})


@login_required
def api_auth_status(request):
    return JsonResponse({
        'is_authenticated': True,
        'user': {
            'id': request.user.id, 'username': request.user.username,
            'email': request.user.email, 'first_name': request.user.first_name,
            'last_name': request.user.last_name,
            'is_premium': request.user.profile.is_premium or is_admin(request.user)
        }
    })


# Was @admin_or_premium_required — same bug as api_user_stats below: this
# returns only request.user's own profile, so paywalling it locked free
# users out of their own account details. Note the payload even includes
# `is_premium`, which a non-premium user could never read while gated.
# (api_update_profile immediately below is correctly @login_required.)
@admin_or_login_required
def api_get_profile(request):
    profile = request.user.profile
    return JsonResponse({
        'user': {
            'id': request.user.id, 'username': request.user.username,
            'email': request.user.email, 'first_name': request.user.first_name,
            'last_name': request.user.last_name,
        },
        'phone_number': profile.phone_number, 'location': profile.location,
        'bio': profile.bio, 'preferred_exam_type': profile.preferred_exam_type,
        'profile_picture': profile.profile_picture.url if profile.profile_picture else None,
        'is_premium': profile.is_premium or is_admin(request.user),
        'total_practices': profile.total_practices,
        'total_questions': profile.total_questions_answered,
        'average_score': profile.average_score
    })


@login_required
def api_update_profile(request):
    if request.method == 'PUT' or request.method == 'POST':
        user = request.user
        profile = user.profile
        user.first_name = request.POST.get('first_name', user.first_name)
        user.last_name = request.POST.get('last_name', user.last_name)
        user.email = request.POST.get('email', user.email)
        user.save()
        profile.phone_number = request.POST.get('phone_number', profile.phone_number)
        profile.location = request.POST.get('location', profile.location)
        profile.bio = request.POST.get('bio', profile.bio)
        profile.preferred_exam_type = request.POST.get('preferred_exam_type', profile.preferred_exam_type)
        if 'profile_picture' in request.FILES:
            profile.profile_picture = request.FILES['profile_picture']
        profile.save()
        return JsonResponse({
            'success': True,
            'user': {
                'id': user.id, 'username': user.username, 'email': user.email,
                'first_name': user.first_name, 'last_name': user.last_name,
            }
        })


# Was @admin_or_premium_required, which returned HTTP 402 to any user
# without a subscription — so every newly-registered user hit a broken
# dashboard immediately after verifying their email. Every query below is
# scoped to request.user: this is the caller's own practice history, plus
# their free-trial usage, which by definition matters most to people who
# have NOT paid. Own-account data is not premium content.
@admin_or_login_required
def api_user_stats(request):
    completed_sessions = PracticeSession.objects.filter(
        user=request.user,
        status='COMPLETED'
    )

    total_sessions = PracticeSession.objects.filter(
        user=request.user
    ).count()

    completed_count = completed_sessions.count()

    total_questions = (
        completed_sessions.aggregate(
            total=Sum('total_questions')
        )['total'] or 0
    )

    average_score = (
        completed_sessions.aggregate(
            avg=Avg('percentage')
        )['avg'] or 0
    )

    recent_sessions = completed_sessions.order_by(
        '-completed_at'
    )[:5]

    recent_data = []

    for session in recent_sessions:
        recent_data.append({
            'id': session.id,
            'question_bank_name': session.question_bank.name,
            'percentage': session.percentage,
            'score': float(session.score),
            'completed_at': session.completed_at,
            'correct_answers': session.correct_answers,
            'wrong_answers': session.wrong_answers,
        })

    trials = FreeTrialUsage.objects.filter(
        user=request.user
    ).select_related('subject')

    trial_data = []

    for trial in trials:
        trial_data.append({
            'subject': trial.subject.name,
            'questions_answered': trial.questions_answered,
            # One shared allowance across all subjects (utils.access).
            'remaining': free_questions_remaining(request.user),
            'total_free': FREE_QUESTION_LIMIT
        })

    return JsonResponse({
        'stats': {
            'totalSessions': total_sessions,
            'completedSessions': completed_count,
            'totalQuestions': total_questions,
            'averageScore': round(float(average_score), 1),
        },
        'recentSessions': recent_data,
        'freeTrials': trial_data,
        'freeQuestions': free_question_status(request.user),
    })


@auto_set_admin_premium
@admin_or_premium_required
def get_questions_from_bank(request, bank_id):
    try:
        question_bank = QuestionBank.objects.get(id=bank_id, is_active=True)
    except QuestionBank.DoesNotExist:
        return JsonResponse({'error': 'Question bank not found'}, status=404)
    
    questions = question_bank.questions.filter(is_published=True)
    randomize = request.GET.get('randomize', 'false').lower() == 'true'
    if randomize:
        questions = list(questions)
        random.shuffle(questions)
    limit = request.GET.get('limit')
    if limit:
        try:
            limit = int(limit)
            questions = questions[:limit]
        except ValueError:
            return JsonResponse({'error': 'Invalid limit parameter'}, status=400)
    
    subscription_info = None
    if not is_admin(request.user):
        has_subscription = _get_user_full_access(request.user)
        subscription_info = {
            'has_active_subscription': has_subscription,
            'is_free': question_bank.is_free,
            'has_free_trial': question_bank.has_free_trial
        }
    
    serializer = QuestionSerializer(questions, many=True)
    response_data = {
        'questions': serializer.data,
        'total': len(questions),
        'question_bank': {
            'id': question_bank.id, 'name': question_bank.name,
            'subject': question_bank.subject.name,
            'exam_category': question_bank.exam_category.display_name if question_bank.exam_category else None,
            'exam_year': question_bank.exam_year.year if question_bank.exam_year else None,
            'total_marks': question_bank.total_marks,
            'duration_minutes': question_bank.duration_minutes
        },
        'admin_access': is_admin(request.user)
    }
    if subscription_info:
        response_data['subscription'] = subscription_info
    return JsonResponse(response_data)


# Add these view classes and endpoints at the end of exams/views.py (before the bulk upload section)

# ============================================================
# STUDY NOTES VIEWS
# ============================================================
class StudyNotesViewSet(viewsets.ReadOnlyModelViewSet):
    """ViewSet for study notes"""
    serializer_class = StudyNotesSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    pagination_class = StandardResultsSetPagination
    

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        from utils.access import require_subscription
        require_subscription(request.user, 'exams')

    def get_queryset(self):
        queryset = StudyNotes.objects.filter(is_active=True)
        subject_id = self.request.query_params.get('subject_id')
        if subject_id:
            queryset = queryset.filter(subject_id=subject_id)
        return queryset
    
    @action(detail=False, methods=['get'], url_path='by-subject/(?P<subject_id>[^/.]+)')
    def by_subject(self, request, subject_id=None):
        """Get study notes for a specific subject"""
        try:
            subject = Subject.objects.get(id=subject_id, is_active=True)
        except Subject.DoesNotExist:
            return Response({'error': 'Subject not found'}, status=status.HTTP_404_NOT_FOUND)
        
        notes = StudyNotes.objects.filter(subject=subject, is_active=True)
        
        if not notes.exists():
            # Return empty structure if no notes exist
            return Response({
                'subject_id': subject.id,
                'subject_name': subject.name,
                'topics': [],
                'formulas': [],
                'content': '',
                'references': [],
                'message': 'Study notes for this subject are coming soon!'
            })
        
        # Combine all notes for the subject
        combined_data = {
            'subject_id': subject.id,
            'subject_name': subject.name,
            'topics': [],
            'formulas': [],
            'content': '',
            'references': [],
            'notes_count': notes.count()
        }
        
        for note in notes:
            if note.topics:
                combined_data['topics'].extend(note.topics if isinstance(note.topics, list) else [])
            if note.formulas:
                combined_data['formulas'].extend(note.formulas if isinstance(note.formulas, list) else [])
            if note.content:
                combined_data['content'] += ('' if not combined_data['content'] else '\n\n') + note.content
            if note.references:
                combined_data['references'].extend(note.references if isinstance(note.references, list) else [])
        
        return Response(combined_data)


# ============================================================
# PAST QUESTIONS VIEWS
# ============================================================
class PastQuestionsViewSet(viewsets.ReadOnlyModelViewSet):
    """ViewSet for past questions"""
    serializer_class = PastQuestionCollectionSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    pagination_class = StandardResultsSetPagination
    

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        from utils.access import require_subscription
        require_subscription(request.user, 'exams')

    def get_queryset(self):
        queryset = PastQuestionCollection.objects.filter(is_active=True)
        subject_id = self.request.query_params.get('subject_id')
        exam_category = self.request.query_params.get('exam_category')
        
        if subject_id:
            queryset = queryset.filter(subject_id=subject_id)
        if exam_category:
            queryset = queryset.filter(exam_category__name=exam_category)
        
        return queryset
    
    @action(detail=False, methods=['get'], url_path='by-subject/(?P<subject_id>[^/.]+)')
    def by_subject(self, request, subject_id=None):
        """Get past questions for a specific subject"""
        try:
            subject = Subject.objects.get(id=subject_id, is_active=True)
        except Subject.DoesNotExist:
            return Response({'error': 'Subject not found'}, status=status.HTTP_404_NOT_FOUND)
        
        exam_category_param = request.query_params.get('exam_category')
        
        # Get past question collections for this subject
        collections = PastQuestionCollection.objects.filter(
            subject=subject, 
            is_active=True
        )
        
        if exam_category_param:
            collections = collections.filter(exam_category__name=exam_category_param)
        
        # If no collections exist, get questions directly
        if not collections.exists():
            questions = Question.objects.filter(
                subject=subject,
                is_published=True,
                question_type='OBJECTIVE'
            )
            
            if exam_category_param:
                questions = questions.filter(exam_category__name=exam_category_param)
            
            # Question 1 first within each year.
            questions = questions.order_by('-exam_year__year', 'id')[:50]  # Limit to 50 questions
            
            serializer = PastQuestionSerializer(questions, many=True)
            
            # Get available years
            years = list(set(
                questions.exclude(exam_year__isnull=True)
                .values_list('exam_year__year', flat=True)
            ))
            years.sort(reverse=True)
            
            return Response({
                'subject_id': subject.id,
                'subject_name': subject.name,
                'questions': serializer.data,
                'total_questions': questions.count(),
                'available_years': years
            })
        
        # Combine questions from all collections
        all_questions = []
        for collection in collections:
            questions = collection.questions.filter(is_published=True)
            all_questions.extend(questions)
        
        # Remove duplicates
        unique_questions = list({q.id: q for q in all_questions}.values())
        unique_questions.sort(key=lambda q: (-(q.exam_year.year if q.exam_year else 0), q.id))
        
        serializer = PastQuestionSerializer(unique_questions[:50], many=True)
        
        # Get available years
        years = list(set(
            q.exam_year.year for q in unique_questions if q.exam_year
        ))
        years.sort(reverse=True)
        
        return Response({
            'subject_id': subject.id,
            'subject_name': subject.name,
            'questions': serializer.data,
            'total_questions': len(unique_questions),
            'available_years': years,
            'collections_count': collections.count()
        })
    
    @action(detail=True, methods=['get'])
    def questions(self, request, pk=None):
        """Get questions from a specific past question collection"""
        collection = self.get_object()
        questions = collection.questions.filter(is_published=True).order_by('-exam_year__year', 'id')
        
        year = request.query_params.get('year')
        if year:
            questions = questions.filter(exam_year__year=year)
        
        serializer = PastQuestionSerializer(questions, many=True)
        return Response({
            'collection': PastQuestionCollectionSerializer(collection).data,
            'questions': serializer.data,
            'total_questions': questions.count()
        })


# ============================================================
# SIMPLE FUNCTION-BASED VIEWS FOR STUDY NOTES AND PAST QUESTIONS
# (These are the endpoints called by the frontend)
# ============================================================
@api_view(['GET'])
@permission_classes([permissions.IsAuthenticatedOrReadOnly])
def get_study_notes(request, subject_id):
    """Get study notes for a subject (subscribers only)."""
    try:
        subject = Subject.objects.get(id=subject_id, is_active=True)
    except Subject.DoesNotExist:
        return Response({'error': 'Subject not found'}, status=status.HTTP_404_NOT_FOUND)

    if not has_platform_access(request.user, 'exams'):
        return Response(subscription_payload(
            'exams', message='Study Notes are for subscribers. Subscribe to unlock all notes.',
            subject_name=subject.name,
            notes_available=StudyNotes.objects.filter(subject=subject, is_active=True).exists()),
            status=status.HTTP_402_PAYMENT_REQUIRED)
    
    notes = StudyNotes.objects.filter(subject=subject, is_active=True)
    
    if not notes.exists():
        return Response({
            'subject_id': subject.id,
            'subject_name': subject.name,
            'topics': [],
            'formulas': [],
            'content': '',
            'references': [],
            'message': 'Study notes for this subject are coming soon!'
        })
    
    # Combine all notes
    combined_topics = []
    combined_formulas = []
    combined_content = ''
    combined_references = []
    
    for note in notes:
        if note.topics:
            if isinstance(note.topics, list):
                combined_topics.extend(note.topics)
        if note.formulas:
            if isinstance(note.formulas, list):
                combined_formulas.extend(note.formulas)
        if note.content:
            combined_content += ('\n\n' if combined_content else '') + note.content
        if note.references:
            if isinstance(note.references, list):
                combined_references.extend(note.references)
    
    return Response({
        'subject_id': subject.id,
        'subject_name': subject.name,
        'topics': combined_topics,
        'formulas': combined_formulas,
        'content': combined_content,
        'references': combined_references,
        'notes_count': notes.count()
    })


PAST_QUESTIONS_LIMIT = 500


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticatedOrReadOnly])
def get_past_questions(request, subject_id):
    """Get past questions for a subject (subscribers only)."""
    try:
        subject = Subject.objects.get(id=subject_id, is_active=True)
    except Subject.DoesNotExist:
        return Response({'error': 'Subject not found'}, status=status.HTTP_404_NOT_FOUND)

    if not has_platform_access(request.user, 'exams'):
        return Response(subscription_payload(
            'exams', message='Past Questions are for subscribers. Subscribe to unlock every year.',
            subject_name=subject.name),
            status=status.HTTP_402_PAYMENT_REQUIRED)

    exam_category_param = request.query_params.get('exam_category')

    # Resolve whatever form the frontend sent (URL slug like 'waec', numeric
    # id, name, or display_name) into an actual ExamCategory. The old code
    # filtered with exam_category__name__iexact=<param>, which silently
    # matched nothing for slugs such as 'waec' (real name 'WASSCE'), 'jamb'
    # ('UTME') and 'jssce' ('JSS') - the direct cause of past questions not
    # showing even though they existed in the DB. If the param is present but
    # unresolvable we leave exam_category as None (no category filter) rather
    # than forcing an empty result set.
    from .category_utils import resolve_exam_category
    exam_category = resolve_exam_category(exam_category_param) if exam_category_param else None

    # ?year=2023 filters on the server so the Year Picker shows every
    # question for that year, not just those inside the first page.
    year = request.query_params.get('year')
    year = int(year) if year and str(year).isdigit() else None

    # Get past question collections
    collections = PastQuestionCollection.objects.filter(
        subject=subject,
        is_active=True
    )

    if exam_category:
        collections = collections.filter(exam_category=exam_category)

    collection_question_ids = set()
    for collection in collections:
        collection_question_ids.update(
            collection.questions.filter(is_published=True).values_list('id', flat=True))

    if collection_question_ids:
        base = Question.objects.filter(id__in=collection_question_ids)
    else:
        # Fall back to questions tagged with a year for this subject - i.e.
        # past exam questions uploaded without being put in a collection.
        base = Question.objects.filter(
            subject=subject,
            is_published=True,
            exam_year__isnull=False,
        )
        if exam_category:
            base = base.filter(exam_category=exam_category)

    # Years come from the full set (before the year filter and the limit),
    # otherwise the picker would only offer the years on the first page.
    years = sorted(
        set(base.exclude(exam_year=None).values_list('exam_year__year', flat=True)),
        reverse=True
    )

    questions = base
    if year:
        questions = questions.filter(exam_year__year=year)
    total = questions.count()
    questions = list(
        questions.select_related('exam_year', 'subject', 'exam_category')
        .order_by('-exam_year__year', 'id')[:PAST_QUESTIONS_LIMIT]
    )

    serializer = PastQuestionSerializer(questions, many=True)

    return Response({
        'subject_id': subject.id,
        'subject_name': subject.name,
        'questions': serializer.data,
        'total_questions': total,
        'returned_questions': len(questions),
        'available_years': years,
        'year': year,
    })


# ============================================================
# BULK UPLOAD AND AUTO-CREATE ENDPOINTS
# ============================================================
@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated, permissions.IsAdminUser])
def bulk_upload_questions_api(request):
    if 'file' not in request.FILES:
        return Response({'error': 'No file provided', 'success': False}, status=status.HTTP_400_BAD_REQUEST)
    excel_file = request.FILES['file']
    if not excel_file.name.endswith(('.xlsx', '.xls')):
        return Response({'error': 'Invalid file format', 'success': False}, status=status.HTTP_400_BAD_REQUEST)
    if excel_file.size > 10 * 1024 * 1024:
        return Response({'error': 'File too large. Maximum size is 10MB', 'success': False}, status=status.HTTP_400_BAD_REQUEST)
    temp_file_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix='.xlsx') as tmp_file:
            for chunk in excel_file.chunks():
                tmp_file.write(chunk)
            temp_file_path = tmp_file.name
        options = {'create_question_banks': request.data.get('create_question_banks', False)}
        results = process_excel_upload(temp_file_path, request.user, options)
        return Response({'success': True, **results})
    except Exception as e:
        import traceback
        return Response({'error': str(e), 'success': False, 'traceback': traceback.format_exc() if settings.DEBUG else None}, status=status.HTTP_400_BAD_REQUEST)
    finally:
        if temp_file_path and os.path.exists(temp_file_path):
            try:
                os.unlink(temp_file_path)
            except Exception:
                pass


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated, permissions.IsAdminUser])
def auto_create_banks_api(request):
    grouping_strategy = request.data.get('grouping_strategy', 'auto')
    filter_params = request.data.get('filters', {})
    valid_strategies = ['auto', 'exam_category', 'subject', 'exam_year', 'exam_category_subject_year']
    if grouping_strategy not in valid_strategies:
        return Response({'error': f'Invalid grouping strategy', 'success': False}, status=status.HTTP_400_BAD_REQUEST)
    question_ids = None
    try:
        if filter_params.get('exam_category'):
            question_ids = Question.objects.filter(exam_category_id=filter_params['exam_category'], is_published=True).values_list('id', flat=True)
        elif filter_params.get('subject'):
            question_ids = Question.objects.filter(subject_id=filter_params['subject'], is_published=True).values_list('id', flat=True)
        elif filter_params.get('exam_year'):
            question_ids = Question.objects.filter(exam_year_id=filter_params['exam_year'], is_published=True).values_list('id', flat=True)
        elif filter_params.get('unassigned_only'):
            assigned_question_ids = QuestionBank.questions.through.objects.values_list('question_id', flat=True).distinct()
            question_ids = Question.objects.filter(is_published=True).exclude(id__in=assigned_question_ids).values_list('id', flat=True)
        question_id_list = list(question_ids) if question_ids is not None else None
        if question_id_list is not None and len(question_id_list) == 0:
            return Response({'success': True, 'banks_created': 0, 'banks': [], 'message': 'No questions found'})
        results = auto_create_question_banks(question_ids=question_id_list, grouping_strategy=grouping_strategy)
        return Response({'success': True, 'banks_created': len(results), 'banks': results, 'message': f'Successfully created/updated {len(results)} question banks'})
    except Exception as e:
        import traceback
        return Response({'error': str(e), 'success': False, 'traceback': traceback.format_exc() if settings.DEBUG else None}, status=status.HTTP_400_BAD_REQUEST)


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated, permissions.IsAdminUser])
def download_template_api(request):
    try:
        import pandas as pd
        from io import BytesIO
        from django.http import HttpResponse
        df = generate_bulk_upload_template()
        output = BytesIO()
        with pd.ExcelWriter(output, engine='openpyxl') as writer:
            df.to_excel(writer, sheet_name='Questions', index=False)
            instructions_data = {
                'Field': ['question_text', 'subject', 'exam_category', 'question_type', 'difficulty', 'marks', 'option_a', 'option_b', 'option_c', 'option_d', 'option_e', 'correct_answer', 'model_answer', 'marking_guide', 'explanation', 'reference', 'exam_year', 'time_limit_seconds'],
                'Required': ['YES', 'YES', 'YES', 'YES', 'YES', 'No', 'For OBJECTIVE', 'For OBJECTIVE', 'For OBJECTIVE', 'For OBJECTIVE', 'For OBJECTIVE', 'For OBJECTIVE', 'For THEORY', 'For THEORY', 'No', 'No', 'No', 'No'],
                'Example': ['What is the capital of France?', 'Geography', 'WAEC', 'OBJECTIVE', 'EASY', '5', 'Paris', 'London', 'Berlin', 'Madrid', 'Rome', 'A', '', '', 'Paris is the capital of France', 'World Geography Textbook', '2023', '120']
            }
            instructions_df = pd.DataFrame(instructions_data)
            instructions_df.to_excel(writer, sheet_name='Instructions', index=False)
        output.seek(0)
        response = HttpResponse(output.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition'] = 'attachment; filename="bulk_question_template.xlsx"'
        return response
    except Exception as e:
        return Response({'error': f'Error generating template: {str(e)}', 'success': False}, status=status.HTTP_400_BAD_REQUEST)


# ============================================================
# TRIAL STATUS AND ACCESS CHECK ENDPOINTS
# ============================================================
@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def trial_status_api(request):
    """Get comprehensive trial and subscription status"""
    has_full_access = _get_user_full_access(request.user) or is_admin(request.user)
    
    if has_full_access:
        subjects = Subject.objects.filter(is_active=True)
        trial_data = []
        for subject in subjects:
            trial_data.append({
                'subject': subject.name,
                'subject_id': subject.id,
                'questions_answered': 0,
                'total_free': 'unlimited',
                'remaining': 'unlimited',
                'has_upgraded': True,
                'bank_id': 0,
                'bank_name': 'Full Access',
                'is_premium': True
            })
    else:
        remaining = free_questions_remaining(request.user)
        trial_data = [{
            'subject': subject.name,
            'subject_id': subject.id,
            'questions_answered': FREE_QUESTION_LIMIT - remaining,
            'total_free': FREE_QUESTION_LIMIT,
            'remaining': remaining,
            'has_upgraded': False,
            'bank_id': 0,
            'bank_name': 'Free questions (all subjects)',
            'shared_allowance': True,
        } for subject in Subject.objects.filter(is_active=True)]
    
    return Response({
        'success': True,
        'has_full_access': has_full_access,
        'is_premium': hasattr(request.user, 'profile') and request.user.profile.is_premium,
        'is_admin': is_admin(request.user),
        'trials': trial_data,
        **free_question_status(request.user),
    })


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def check_access_api(request):
    """Check if user can access a specific question bank"""
    bank_id = request.query_params.get('bank_id')
    question_bank = None
    if bank_id:
        try:
            question_bank = QuestionBank.objects.get(id=bank_id, is_active=True)
        except QuestionBank.DoesNotExist:
            return Response({'error': 'Question bank not found'}, status=404)
    
    if is_admin(request.user):
        return Response({
            'success': True,
            'has_access': True,
            'message': 'Admin access',
            'access_data': {'is_admin': True}
        })
    
    has_full_access = _get_user_full_access(request.user)
    
    if has_full_access:
        return Response({
            'success': True,
            'has_access': True,
            'message': 'Full access granted',
            'access_data': {'has_subscription': True}
        })
    
    if question_bank and question_bank.is_free:
        return Response({
            'success': True,
            'has_access': True,
            'message': 'Free content',
            'access_data': {'is_free': True}
        })
    
    if question_bank and question_bank.has_free_trial:
        trial, created = FreeTrialUsage.objects.get_or_create(
            user=request.user,
            subject=question_bank.subject,
            defaults={'questions_answered': 0}
        )
        remaining = question_bank.free_trial_questions - trial.questions_answered
        if remaining > 0:
            return Response({
                'success': True,
                'has_access': True,
                'message': f'{remaining} free trials remaining',
                'access_data': {
                    'is_trial': True,
                    'remaining': remaining,
                    'total': question_bank.free_trial_questions,
                    'used': trial.questions_answered
                }
            })
        else:
            return Response({
                'success': True,
                'has_access': False,
                'message': 'Free trials exhausted',
                'access_data': {
                    'trial_exhausted': True,
                    'requires_payment': True,
                    'upgrade_url': '/api/payments/initialize/'
                }
            })
    
    return Response({
        'success': True,
        'has_access': False,
        'message': 'Subscription required',
        'access_data': {
            'requires_payment': True,
            'upgrade_url': '/api/payments/initialize/'
        }
    });