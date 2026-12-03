"""
Careers question sections (Aptitude, Promotion, Civil Service), past
question ordering and theory answers.
"""
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from exams.bulk_upload_utils import generate_bulk_upload_template
from exams.models import (AptitudeQuestion, CivilServiceQuestion, ExamCategory, ExamYear,
                          PastQuestionCollection, PromotionQuestion, Question, Subject)
from exams.views import theory_answer_matches
from utils.factories import (make_admin, make_exam_category, make_question, make_subject,
                             make_subscriber, make_user)


def career_csv(rows, header='question_text,subject,question_type,difficulty,'
                            'option_a,option_b,option_c,option_d,correct_answer'):
    body = header + '\n' + '\n'.join(rows) + '\n'
    return SimpleUploadedFile('career.csv', body.encode(), content_type='text/csv')


class CareerAdminTests(TestCase):
    def setUp(self):
        self.admin = make_admin(superuser=True)
        self.client.force_login(self.admin)

    def test_seeded_categories_and_topics(self):
        for name, topic in (('APTITUDE', 'Numerical Reasoning'), ('PROMOTION', 'Leadership Assessment'),
                            ('CIVIL', 'General Paper')):
            cat = ExamCategory.objects.get(name=name)
            self.assertTrue(Subject.objects.filter(exam_categories=cat, name=topic).exists(), name)

    def test_sections_listed_with_bulk_buttons(self):
        res = self.client.get('/admin/exams/')
        for label in ('Aptitude Test Questions', 'Promotion Exam Questions', 'Civil Service Exam Questions'):
            self.assertContains(res, label)
        for model in ('aptitudequestion', 'promotionquestion', 'civilservicequestion'):
            res = self.client.get(f'/admin/exams/{model}/')
            self.assertEqual(res.status_code, 200, model)
            self.assertContains(res, f'/admin/exams/{model}/bulk-upload/')
            tpl = self.client.get(f'/admin/exams/{model}/download-template/')
            self.assertEqual(tpl.status_code, 200, model)
            self.assertEqual(self.client.get(f'/admin/exams/{model}/add/').status_code, 200, model)

    def test_bulk_upload_forces_category_and_creates_topics(self):
        res = self.client.post('/admin/exams/aptitudequestion/bulk-upload/', {
            'excel_file': career_csv([
                'Next in 2 4 8?,Numerical Reasoning,OBJECTIVE,EASY,10,16,12,14,B',
                'Odd one out?,Spatial Reasoning,OBJECTIVE,MEDIUM,a,b,c,d,C',
            ]),
        })
        self.assertRedirects(res, '/admin/exams/aptitudequestion/', fetch_redirect_response=False)
        self.assertEqual(AptitudeQuestion.objects.count(), 2)
        self.assertEqual(PromotionQuestion.objects.count(), 0)
        aptitude = ExamCategory.objects.get(name='APTITUDE')
        new_topic = Subject.objects.get(name='Spatial Reasoning')
        self.assertIn(aptitude, new_topic.exam_categories.all())
        self.assertTrue(all(q.exam_category == aptitude for q in Question.objects.all()))

    def test_civil_upload_does_not_reuse_school_subject(self):
        school = make_subject(name='English Language', code='ENG',
                              categories=[make_exam_category('WASSCE', 'WAEC/NECO')])
        self.client.post('/admin/exams/civilservicequestion/bulk-upload/', {
            'excel_file': career_csv(['Synonym of big?,English Language,OBJECTIVE,EASY,large,tiny,thin,low,A']),
        })
        q = CivilServiceQuestion.objects.get()
        self.assertNotEqual(q.subject_id, school.id)
        self.assertIn(ExamCategory.objects.get(name='CIVIL'), q.subject.exam_categories.all())

    def test_add_form_sets_category(self):
        topic = Subject.objects.get(name='Case Studies')
        res = self.client.post('/admin/exams/promotionquestion/add/', {
            'subject': topic.id, 'question_text': 'A case?', 'question_type': 'OBJECTIVE',
            'difficulty': 'MEDIUM', 'marks': 1, 'usage': 'BOTH', 'option_a': 'x', 'option_b': 'y',
            'option_c': '', 'option_d': '', 'option_e': '', 'correct_answer': 'A',
            'model_answer': '', 'marking_guide': '', 'explanation': '', 'reference': '',
            'diagram_url': '', 'essay_paragraph': '', 'is_published': 'on',
        })
        self.assertEqual(res.status_code, 302, res.content[:2000])
        self.assertEqual(PromotionQuestion.objects.get().exam_category.name, 'PROMOTION')

    def test_template_is_career_specific(self):
        df = generate_bulk_upload_template('career', career_category='CIVIL')
        self.assertNotIn('exam_category', df.columns)
        self.assertIn('General Paper', list(df['subject']))


class CareerStudentFlowTests(TestCase):
    def setUp(self):
        self.api = APIClient()
        self.cat = ExamCategory.objects.get(name='APTITUDE')
        self.topic = Subject.objects.get(name='Verbal Reasoning')
        for i in range(3):
            make_question(self.topic, self.cat, question_text=f'Verbal {i}')

    def test_topics_listed_and_practice_starts(self):
        res = self.api.get('/api/exams/portal/subjects/', {'exam_category': 'aptitude'})
        self.assertEqual(res.status_code, 200)
        verbal = next(s for s in res.data['subjects'] if s['name'] == 'Verbal Reasoning')
        self.assertEqual(verbal['practice_questions'], 3)

        self.api.force_authenticate(make_user())
        res = self.api.post('/api/exams/practice/start/',
                            {'subject_id': self.topic.id, 'exam_category': 'aptitude'}, format='json')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data['exam_category'], 'aptitude')

    def test_timed_test_for_subscriber(self):
        self.api.force_authenticate(make_subscriber())
        res = self.api.post('/api/exams/main-exam/start/',
                            {'subject_id': self.topic.id, 'exam_category': 'aptitude'}, format='json')
        self.assertEqual(res.status_code, 201, res.data)


class PastQuestionOrderTests(TestCase):
    def setUp(self):
        self.cat = make_exam_category()
        self.subject = make_subject(categories=[self.cat])
        self.year = ExamYear.objects.create(exam_category=self.cat, year=2023)
        self.questions = [make_question(self.subject, self.cat, question_text=f'Q{i}', exam_year=self.year)
                          for i in range(1, 6)]
        self.collection = PastQuestionCollection.objects.create(
            subject=self.subject, exam_category=self.cat, exam_year=self.year, name='WAEC Maths 2023')
        # Added out of order on purpose.
        self.collection.questions.add(*reversed(self.questions))

    def test_student_view_starts_from_question_one(self):
        api = APIClient()
        api.force_authenticate(make_subscriber())
        res = api.get(f'/api/exams/past-questions/{self.subject.id}/', {'year': 2023})
        self.assertEqual(res.status_code, 200)
        self.assertEqual([q['question_text'] for q in res.data['questions']], ['Q1', 'Q2', 'Q3', 'Q4', 'Q5'])

    def test_admin_question_link_filters_and_orders(self):
        self.client.force_login(make_admin(superuser=True))
        res = self.client.get('/admin/exams/pastquestioncollection/')
        self.assertContains(res, f'past_question_collections__id__exact={self.collection.id}')
        other = make_question(self.subject, self.cat, question_text='Not in collection')
        res = self.client.get(f'/admin/exams/question/?past_question_collections__id__exact={self.collection.id}')
        self.assertEqual(res.status_code, 200)
        ids = [q.id for q in res.context['cl'].result_list]
        self.assertEqual(ids, [q.id for q in self.questions])
        self.assertNotIn(other.id, ids)
        change = self.client.get(f'/admin/exams/pastquestioncollection/{self.collection.id}/change/')
        self.assertContains(change, 'Questions in order')


class TheoryAnswerTests(TestCase):
    def test_keyword_match(self):
        model = 'Photosynthesis uses sunlight, water and carbon dioxide to make glucose and oxygen.'
        self.assertTrue(theory_answer_matches(
            'Plants use sunlight water and carbon dioxide to produce glucose', model))
        self.assertFalse(theory_answer_matches('I do not know', model))

    def test_past_questions_include_theory_with_model_answer(self):
        cat = make_exam_category()
        subject = make_subject(categories=[cat])
        year = ExamYear.objects.create(exam_category=cat, year=2022)
        Question.objects.create(question_text='Explain osmosis.', question_type='THEORY', subject=subject,
                                exam_category=cat, exam_year=year, model_answer='Movement of water...',
                                is_published=True)
        api = APIClient()
        api.force_authenticate(make_subscriber())
        res = api.get(f'/api/exams/past-questions/{subject.id}/')
        self.assertEqual(res.status_code, 200)
        q = res.data['questions'][0]
        self.assertEqual(q['question_type'], 'THEORY')
        self.assertEqual(q['model_answer'], 'Movement of water...')
