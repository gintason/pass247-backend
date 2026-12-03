"""
Make sure the Careers exam categories (Aptitude, Promotion, Civil Service)
exist, each with the topics the Careers pages advertise, so admins can add
questions straight away and students see the topics. Idempotent: existing
rows are reused, nothing is deleted on reverse.
"""
from django.db import migrations

CAREERS = {
    'APTITUDE': ('Aptitude Tests', 'fa-brain', [
        ('Verbal Reasoning', 'APTVERBAL', 'fa-comment'),
        ('Numerical Reasoning', 'APTNUMERICAL', 'fa-calculator'),
        ('Abstract Reasoning', 'APTABSTRACT', 'fa-shapes'),
        ('Time Management', 'APTTIME', 'fa-clock'),
    ]),
    'PROMOTION': ('Promotion Exams', 'fa-chart-line', [
        ('Leadership Assessment', 'PROLEADERSHIP', 'fa-user-tie'),
        ('Management Skills', 'PROMANAGEMENT', 'fa-tasks'),
        ('Strategic Thinking', 'PROSTRATEGY', 'fa-chess'),
        ('Case Studies', 'PROCASESTUDY', 'fa-briefcase'),
    ]),
    'CIVIL': ('Civil Service Exams', 'fa-landmark', [
        ('General Paper', 'CIVGENERAL', 'fa-file-alt'),
        ('Current Affairs', 'CIVAFFAIRS', 'fa-newspaper'),
        ('Public Administration', 'CIVPUBADMIN', 'fa-building'),
        ('Interview Preparation', 'CIVINTERVIEW', 'fa-comments'),
        ('Quantitative Aptitude', 'CIVQUANT', 'fa-calculator'),
        ('English Language', 'CIVENGLISH', 'fa-spell-check'),
    ]),
}


def seed(apps, schema_editor):
    ExamCategory = apps.get_model('exams', 'ExamCategory')
    Subject = apps.get_model('exams', 'Subject')
    for order, (name, (display, icon, topics)) in enumerate(CAREERS.items(), start=20):
        category, _ = ExamCategory.objects.get_or_create(
            name=name,
            defaults={'display_name': display, 'icon': icon, 'order': order, 'is_active': True},
        )
        for topic_order, (topic, code, topic_icon) in enumerate(topics):
            subject = (Subject.objects.filter(exam_categories=category, name__iexact=topic).first()
                       or Subject.objects.filter(code__iexact=code).first())
            if subject is None:
                subject = Subject.objects.create(
                    name=topic, code=code, icon=topic_icon, order=topic_order, is_active=True)
            subject.exam_categories.add(category)


class Migration(migrations.Migration):

    dependencies = [
        ("exams", "0008_career_question_proxies"),
    ]

    operations = [
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
