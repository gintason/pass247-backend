import re
import os
import pandas as pd
from django.db import transaction
from django.db.models import Q
from .models import (
    ExamCategory, Subject, ExamYear, Question, QuestionBank, PracticeCategory
)


def read_tabular(file_path):
    """
    Read a bulk-upload file into a DataFrame, accepting BOTH Excel and CSV.

    The file type is chosen by extension so the same parser powers the
    ``.xlsx`` / ``.xls`` and ``.csv`` templates. Column names are normalised
    to lower-case + stripped so header casing/whitespace never breaks a match.
    """
    ext = os.path.splitext(file_path)[1].lower()
    if ext == '.csv':
        # keep_default_na=True so blank cells arrive as NaN (handled by cell()).
        df = pd.read_csv(file_path, dtype=str)
    else:
        df = pd.read_excel(file_path)

    df.columns = df.columns.str.lower().str.strip()
    return df


def cell(row, df, *names):
    """
    Return the first non-empty value found among ``names`` (column aliases),
    or ``None`` if none of the columns exist or all are blank.

    This lets a column be referenced by several accepted header spellings
    (e.g. ``diagram_url`` or ``diagram``) and treats empty/NaN cells as
    "not provided" so optional columns never break an import.
    """
    for name in names:
        if name in df.columns:
            value = row.get(name)
            if not pd.isna(value):
                text = str(value).strip()
                if text:
                    return text
    return None


def process_excel_upload(file_path, user, options=None):
    """
    Process Excel file for bulk question upload
    
    Expected Excel columns:
    - question_text (required)
    - subject (required)
    - exam_category (required)
    - question_type (OBJECTIVE/THEORY) (required)
    - difficulty (EASY/MEDIUM/HARD) (required)
    - marks (integer, optional, default 1)
    - option_a, option_b, option_c, option_d, option_e (for OBJECTIVE)
    - correct_answer (for OBJECTIVE: A/B/C/D/E)
    - model_answer (for THEORY)
    - marking_guide (for THEORY, optional)
    - explanation (optional)
    - reference (optional)
    - exam_year (optional)
    - time_limit_seconds (optional)
    - diagram_url / diagram (optional): image URL or file path for a figure
    - essay_paragraph / comprehension_text (optional): passage/essay body

    Accepts .xlsx, .xls and .csv. Optional/empty cells are handled gracefully
    and never abort an otherwise-valid row.
    """
    
    # Accepts .xlsx / .xls / .csv; column names already normalised.
    df = read_tabular(file_path)
    
    results = {
        'total_rows': len(df),
        'success_count': 0,
        'error_count': 0,
        'errors': [],
        'created_questions': [],
        'question_banks_created': []
    }
    
    # Process each row
    for index, row in df.iterrows():
        try:
            # Validate required fields
            forced_category = (options or {}).get('forced_exam_category')
            required_fields = ['question_text', 'subject', 'question_type', 'difficulty']
            if not forced_category:
                required_fields.insert(2, 'exam_category')
            
            missing_fields = []
            for field in required_fields:
                if field not in df.columns or pd.isna(row.get(field)):
                    missing_fields.append(field)
            
            if missing_fields:
                raise ValueError(f"Missing required fields: {', '.join(missing_fields)}")
            
            # Get or validate exam category. Career sections (Aptitude,
            # Promotion, Civil Service) force their own category, so the
            # column is optional there and ignored if present.
            if forced_category:
                exam_category = get_exam_category(forced_category)
                if not exam_category:
                    raise ValueError(f"Exam category '{forced_category}' not found. Please create it first.")
            else:
                exam_category = get_exam_category(row['exam_category'])
                if not exam_category:
                    raise ValueError(f"Exam category '{row['exam_category']}' not found. Please create it first.")

            # Get or validate subject. Career sections create the topic
            # (e.g. "Numerical Reasoning") on the fly and link it.
            subject = None
            if forced_category:
                # Prefer this section's own topic, so "English Language" in
                # Civil Service does not attach to the school subject.
                subject = Subject.objects.filter(
                    exam_categories=exam_category, name__iexact=str(row['subject']).strip(),
                    is_active=True).first()
            if not subject and not forced_category:
                subject = get_subject(row['subject'])
            if not subject and (options or {}).get('auto_create_subject'):
                subject = get_or_create_subject(row['subject'], exam_category)
            if not subject:
                raise ValueError(f"Subject '{row['subject']}' not found. Please create it first.")
            if forced_category and not subject.exam_categories.filter(pk=exam_category.pk).exists():
                subject.exam_categories.add(exam_category)
            
            # Validate question type
            question_type = str(row['question_type']).upper().strip()
            if question_type not in ['OBJECTIVE', 'THEORY']:
                raise ValueError(f"Invalid question_type: {question_type}. Must be OBJECTIVE or THEORY")
            
            # Validate difficulty
            difficulty = str(row['difficulty']).upper().strip()
            if difficulty not in ['EASY', 'MEDIUM', 'HARD']:
                raise ValueError(f"Invalid difficulty: {difficulty}. Must be EASY, MEDIUM, or HARD")
            
            # Handle exam year
            exam_year = None
            if 'exam_year' in df.columns and not pd.isna(row.get('exam_year')):
                exam_year = get_or_create_exam_year(row['exam_year'], exam_category)
            
            # Prepare question data
            question_data = {
                'question_text': str(row['question_text']),
                'subject': subject,
                'exam_category': exam_category,
                'question_type': question_type,
                'difficulty': difficulty,
                'marks': int(row.get('marks', 1)) if not pd.isna(row.get('marks')) else 1,
                'exam_year': exam_year,
                'is_published': True,
                'created_by': user
            }
            
            # Add optional fields
            if 'explanation' in df.columns and not pd.isna(row.get('explanation')):
                question_data['explanation'] = str(row['explanation'])
            
            if 'reference' in df.columns and not pd.isna(row.get('reference')):
                question_data['reference'] = str(row['reference'])
            
            if 'time_limit_seconds' in df.columns and not pd.isna(row.get('time_limit_seconds')):
                question_data['time_limit_seconds'] = int(row['time_limit_seconds'])

            # --- New optional columns (safe to omit / leave blank) ---
            # Diagram: accepted as `diagram_url` or `diagram`. Stores a remote
            # image URL or a relative media/file path.
            diagram = cell(row, df, 'diagram_url', 'diagram')
            if diagram is not None:
                question_data['diagram_url'] = diagram

            # Passage / essay body: accepted as `essay_paragraph` or
            # `comprehension_text`. Used for comprehension/passage/essay items.
            essay = cell(row, df, 'essay_paragraph', 'comprehension_text')
            if essay is not None:
                question_data['essay_paragraph'] = essay

            # Practice vs Main Exam (optional): `usage` = PRACTICE / EXAM /
            # BOTH (blank = BOTH), `practice_category` = practice set name,
            # created for this exam category + subject if it does not exist.
            usage = cell(row, df, 'usage', 'question_usage')
            if usage is None and options and options.get('default_usage'):
                # Practice Questions > Bulk upload: rows without a usage
                # column default to Practice.
                usage = options['default_usage']
            if usage is not None:
                usage = str(usage).strip().upper().replace('MAIN EXAM', 'EXAM').replace('MAIN_EXAM', 'EXAM')
                if usage not in dict(Question.USAGE_CHOICES):
                    raise ValueError(f"usage must be PRACTICE, EXAM or BOTH (got '{usage}')")
                question_data['usage'] = usage
            practice_set = cell(row, df, 'practice_category', 'practice_set')
            if practice_set is None and options and options.get('default_practice_category'):
                practice_set = options['default_practice_category']
            if practice_set is not None:
                question_data['practice_category'], _ = PracticeCategory.objects.get_or_create(
                    exam_category=exam_category, subject=subject, name=str(practice_set).strip()[:200])
            
            # Add options for objective questions
            if question_type == 'OBJECTIVE':
                for opt in ['a', 'b', 'c', 'd', 'e']:
                    field_name = f'option_{opt}'
                    if field_name in df.columns and not pd.isna(row.get(field_name)):
                        question_data[field_name] = str(row[field_name])
                    else:
                        question_data[field_name] = ''
                
                # Validate correct answer
                if 'correct_answer' not in df.columns or pd.isna(row.get('correct_answer')):
                    raise ValueError("correct_answer is required for OBJECTIVE questions")
                
                correct_answer = str(row['correct_answer']).upper().strip()
                if correct_answer not in ['A', 'B', 'C', 'D', 'E']:
                    raise ValueError(f"Invalid correct_answer: {correct_answer}. Must be A, B, C, D, or E")
                
                question_data['correct_answer'] = correct_answer
            
            else:  # THEORY
                if 'model_answer' in df.columns and not pd.isna(row.get('model_answer')):
                    question_data['model_answer'] = str(row['model_answer'])
                
                if 'marking_guide' in df.columns and not pd.isna(row.get('marking_guide')):
                    question_data['marking_guide'] = str(row['marking_guide'])
            
            # Create the question
            question = Question.objects.create(**question_data)
            
            results['success_count'] += 1
            results['created_questions'].append({
                'id': question.id,
                'question_text': question.question_text[:50],
                'subject': subject.name,
                'exam_category': exam_category.display_name
            })
            
        except Exception as e:
            results['error_count'] += 1
            results['errors'].append({
                'row': index + 2,  # +2 because Excel is 1-indexed and we have header
                'error': str(e)
            })
    
    # If specified in options, create question banks
    if options and options.get('create_question_banks', False) and results['success_count'] > 0:
        try:
            question_ids = [q['id'] for q in results['created_questions']]
            bank_results = auto_create_question_banks(question_ids)
            results['question_banks_created'] = bank_results
        except Exception as e:
            results['errors'].append({
                'row': 'N/A',
                'error': f'Error creating question banks: {str(e)}'
            })
    
    return results


def get_subject(subject_identifier):
    """Get subject by name, code, or ID"""
    if isinstance(subject_identifier, (int, float)):
        return Subject.objects.filter(id=int(subject_identifier), is_active=True).first()
    
    subject_str = str(subject_identifier).strip()
    return Subject.objects.filter(
        Q(name__iexact=subject_str) | Q(code__iexact=subject_str),
        is_active=True
    ).first()


def get_or_create_subject(name, exam_category):
    """Create a subject (topic) by name with a unique code and link it."""
    name = str(name).strip()[:100]
    base = re.sub(r'[^A-Z0-9]', '', name.upper())[:12] or 'TOPIC'
    prefix = (exam_category.name or '')[:3].upper()
    code = f"{prefix}{base}"[:20]
    n = 1
    while Subject.objects.filter(code__iexact=code).exists():
        n += 1
        suffix = str(n)
        code = f"{prefix}{base}"[:20 - len(suffix)] + suffix
    subject = Subject.objects.create(name=name, code=code, is_active=True)
    subject.exam_categories.add(exam_category)
    return subject


def get_exam_category(category_identifier):
    """Get exam category by name, display_name, or ID"""
    if isinstance(category_identifier, (int, float)):
        return ExamCategory.objects.filter(id=int(category_identifier), is_active=True).first()
    
    category_str = str(category_identifier).strip()
    return ExamCategory.objects.filter(
        Q(name__iexact=category_str) | Q(display_name__iexact=category_str),
        is_active=True
    ).first()


def get_or_create_exam_year(year, exam_category):
    """Get or create exam year"""
    try:
        year_int = int(year)
    except (ValueError, TypeError):
        from datetime import datetime
        year_int = datetime.now().year
    
    exam_year, created = ExamYear.objects.get_or_create(
        year=year_int,
        exam_category=exam_category,
        defaults={'is_active': True}
    )
    return exam_year


def auto_create_question_banks(question_ids=None, grouping_strategy='auto'):
    """
    Automatically create question banks based on questions
    
    Grouping strategies:
    - 'auto': Create banks based on exam_category + subject + exam_year
    - 'exam_category': Create banks by exam category
    - 'subject': Create banks by subject
    - 'exam_year': Create banks by exam year
    """
    
    # Get questions
    if question_ids:
        questions = Question.objects.filter(id__in=question_ids, is_published=True)
    else:
        questions = Question.objects.filter(is_published=True)
    
    if not questions.exists():
        return []
    
    created_banks = []
    
    with transaction.atomic():
        if grouping_strategy == 'auto' or grouping_strategy == 'exam_category_subject_year':
            # Group by exam_category + subject + exam_year
            groups = {}
            
            for question in questions:
                key = f"{question.exam_category.id}_{question.subject.id}_{question.exam_year.id if question.exam_year else 'no_year'}"
                
                if key not in groups:
                    groups[key] = {
                        'exam_category': question.exam_category,
                        'subject': question.subject,
                        'exam_year': question.exam_year,
                        'questions': []
                    }
                
                groups[key]['questions'].append(question)
            
            # Create question banks for each group
            for key, group in groups.items():
                bank_name = f"{group['exam_category'].display_name} - {group['subject'].name}"
                if group['exam_year']:
                    bank_name += f" ({group['exam_year'].year})"
                
                question_bank, created = QuestionBank.objects.get_or_create(
                    name=bank_name,
                    exam_category=group['exam_category'],
                    subject=group['subject'],
                    exam_year=group['exam_year'],
                    defaults={
                        'description': f"Question bank for {bank_name}",
                        'is_active': True,
                        'has_free_trial': True,
                        'free_trial_questions': min(10, len(group['questions']))
                    }
                )
                
                # Add questions to the bank
                question_bank.questions.add(*group['questions'])
                
                created_banks.append({
                    'id': question_bank.id,
                    'name': question_bank.name,
                    'question_count': len(group['questions']),
                    'created': created
                })
        
        elif grouping_strategy == 'exam_category':
            # Group by exam category
            for exam_category in ExamCategory.objects.filter(is_active=True):
                group_questions = questions.filter(exam_category=exam_category)
                
                if group_questions.exists():
                    bank_name = f"{exam_category.display_name} - All Subjects"
                    
                    question_bank, created = QuestionBank.objects.get_or_create(
                        name=bank_name,
                        exam_category=exam_category,
                        defaults={
                            'description': f"Question bank for all {exam_category.display_name} questions",
                            'is_active': True,
                            'has_free_trial': True,
                            'free_trial_questions': min(10, group_questions.count())
                        }
                    )
                    
                    question_bank.questions.add(*group_questions)
                    
                    created_banks.append({
                        'id': question_bank.id,
                        'name': question_bank.name,
                        'question_count': group_questions.count(),
                        'created': created
                    })
        
        elif grouping_strategy == 'subject':
            # Group by subject
            for subject in Subject.objects.filter(is_active=True):
                group_questions = questions.filter(subject=subject)
                
                if group_questions.exists():
                    bank_name = f"{subject.name} - All Exams"
                    
                    question_bank, created = QuestionBank.objects.get_or_create(
                        name=bank_name,
                        subject=subject,
                        defaults={
                            'description': f"Question bank for all {subject.name} questions",
                            'is_active': True,
                            'has_free_trial': True,
                            'free_trial_questions': min(10, group_questions.count())
                        }
                    )
                    
                    question_bank.questions.add(*group_questions)
                    
                    created_banks.append({
                        'id': question_bank.id,
                        'name': question_bank.name,
                        'question_count': group_questions.count(),
                        'created': created
                    })
        
        elif grouping_strategy == 'exam_year':
            # Group by exam year
            for exam_year in ExamYear.objects.filter(is_active=True):
                group_questions = questions.filter(exam_year=exam_year)
                
                if group_questions.exists():
                    bank_name = f"{exam_year.exam_category.display_name} {exam_year.year}"
                    
                    question_bank, created = QuestionBank.objects.get_or_create(
                        name=bank_name,
                        exam_year=exam_year,
                        exam_category=exam_year.exam_category,
                        defaults={
                            'description': f"Question bank for {exam_year.exam_category.display_name} {exam_year.year}",
                            'is_active': True,
                            'has_free_trial': True,
                            'free_trial_questions': min(10, group_questions.count())
                        }
                    )
                    
                    question_bank.questions.add(*group_questions)
                    
                    created_banks.append({
                        'id': question_bank.id,
                        'name': question_bank.name,
                        'question_count': group_questions.count(),
                        'created': created
                    })
    
    return created_banks


def generate_bulk_upload_template(mode='exam', career_category=None):
    """
    Generate a sample Excel template for bulk upload.

    mode='exam'     - Exam Questions (usage defaults to BOTH)
    mode='practice' - Practice Questions (usage PRACTICE + practice_category)
    """
    sample_data = {
        'question_text': [
            'What is the capital of Nigeria?',
            'Explain the process of photosynthesis.',
            'Solve the equation: 2x + 5 = 15'
        ],
        'subject': ['Social Studies', 'Biology', 'Mathematics'],
        'exam_category': ['WAEC', 'WAEC', 'JAMB'],
        'question_type': ['OBJECTIVE', 'THEORY', 'OBJECTIVE'],
        'difficulty': ['EASY', 'MEDIUM', 'MEDIUM'],
        'marks': [2, 5, 3],
        'option_a': ['Abuja', '', 'x = 5'],
        'option_b': ['Lagos', '', 'x = 10'],
        'option_c': ['Kano', '', 'x = 15'],
        'option_d': ['Port Harcourt', '', 'x = 20'],
        'option_e': ['Ibadan', '', 'x = 25'],
        'correct_answer': ['A', '', 'A'],
        'model_answer': ['', 'Photosynthesis is the process by which green plants convert light energy into chemical energy...', ''],
        'marking_guide': ['', 'Define photosynthesis (2 marks)\nExplain process (2 marks)\nMention importance (1 mark)', ''],
        'explanation': ['Abuja is the capital city of Nigeria since 1991.', 
                        'Plants use sunlight, water and CO2 to produce glucose and oxygen.',
                        'Subtract 5 from both sides: 2x = 10, then divide by 2: x = 5'],
        'reference': ['Nigerian Geography Textbook', 'Biology Textbook Ch.4', 'Mathematics Textbook Ch.2'],
        'exam_year': [2023, 2023, 2022],
        'time_limit_seconds': [120, 300, 180],
        # New OPTIONAL columns. Leave a cell blank when a question has no
        # diagram or is not passage/essay based - blanks are ignored.
        'diagram_url': [
            'https://example.com/media/questions/nigeria-map.png',
            '',
            'questions/images/triangle.png'
        ],
        # Optional: PRACTICE (free practice), EXAM (timed main exam) or BOTH.
        'usage': ['BOTH', 'EXAM', 'PRACTICE'],
        # Optional practice set / topic (created automatically).
        'practice_category': ['', '', 'Linear Equations'],
        'essay_paragraph': [
            '',
            'Read the passage below and answer the question that follows. '
            'Photosynthesis is the process by which green plants...',
            ''
        ],
    }
    
    if mode == 'practice':
        sample_data['usage'] = ['PRACTICE', 'PRACTICE', 'PRACTICE']
        sample_data['practice_category'] = ['Civic Education', 'Photosynthesis', 'Linear Equations']

    if mode == 'career' or career_category:
        return pd.DataFrame(CAREER_TEMPLATE_ROWS.get(career_category or 'APTITUDE'))

    df = pd.DataFrame(sample_data)
    return df


def _career_rows(rows):
    cols = ['question_text', 'subject', 'question_type', 'difficulty', 'marks',
            'option_a', 'option_b', 'option_c', 'option_d', 'option_e',
            'correct_answer', 'model_answer', 'marking_guide', 'explanation',
            'reference', 'time_limit_seconds', 'diagram_url', 'essay_paragraph', 'usage']
    data = {c: [] for c in cols}
    for row in rows:
        for c in cols:
            data[c].append(row.get(c, ''))
    return data


CAREER_TEMPLATE_ROWS = {
    'APTITUDE': _career_rows([
        {'question_text': 'Choose the word most similar in meaning to ABUNDANT.',
         'subject': 'Verbal Reasoning', 'question_type': 'OBJECTIVE', 'difficulty': 'EASY', 'marks': 1,
         'option_a': 'Scarce', 'option_b': 'Plentiful', 'option_c': 'Tiny', 'option_d': 'Hidden',
         'correct_answer': 'B', 'explanation': 'Abundant means existing in large quantities.',
         'time_limit_seconds': 60, 'usage': 'BOTH'},
        {'question_text': 'What is the next number in the series 2, 6, 12, 20, 30, ...?',
         'subject': 'Numerical Reasoning', 'question_type': 'OBJECTIVE', 'difficulty': 'MEDIUM', 'marks': 1,
         'option_a': '36', 'option_b': '40', 'option_c': '42', 'option_d': '44',
         'correct_answer': 'C', 'explanation': 'Differences are 4, 6, 8, 10, 12 so 30 + 12 = 42.',
         'time_limit_seconds': 90, 'usage': 'BOTH'},
        {'question_text': 'Describe how you would prioritise five urgent tasks due on the same day.',
         'subject': 'Time Management', 'question_type': 'THEORY', 'difficulty': 'MEDIUM', 'marks': 5,
         'model_answer': 'List the tasks, rank by impact and deadline, delegate where possible...',
         'marking_guide': 'Ranking method (2)\nDelegation (1)\nCommunication (2)', 'usage': 'PRACTICE'},
    ]),
    'PROMOTION': _career_rows([
        {'question_text': 'A team member repeatedly misses deadlines. What should a supervisor do first?',
         'subject': 'Leadership Assessment', 'question_type': 'OBJECTIVE', 'difficulty': 'MEDIUM', 'marks': 1,
         'option_a': 'Issue a query immediately', 'option_b': 'Discuss the cause privately with the staff',
         'option_c': 'Report to HR', 'option_d': 'Ignore it', 'correct_answer': 'B',
         'explanation': 'Understanding the cause comes before disciplinary steps.', 'usage': 'BOTH'},
        {'question_text': 'Which of these is a function of management?',
         'subject': 'Management Skills', 'question_type': 'OBJECTIVE', 'difficulty': 'EASY', 'marks': 1,
         'option_a': 'Planning', 'option_b': 'Gossiping', 'option_c': 'Absenteeism', 'option_d': 'Lateness',
         'correct_answer': 'A', 'usage': 'BOTH'},
        {'question_text': 'Outline a three-year strategy to improve service delivery in your department.',
         'subject': 'Strategic Thinking', 'question_type': 'THEORY', 'difficulty': 'HARD', 'marks': 10,
         'model_answer': 'Assess current state, set measurable goals, allocate resources...',
         'marking_guide': 'Analysis (3)\nGoals (3)\nImplementation (4)', 'usage': 'PRACTICE'},
    ]),
    'CIVIL': _career_rows([
        {'question_text': 'Nigeria operates which system of government?',
         'subject': 'General Paper', 'question_type': 'OBJECTIVE', 'difficulty': 'EASY', 'marks': 1,
         'option_a': 'Unitary', 'option_b': 'Federal', 'option_c': 'Confederal', 'option_d': 'Monarchy',
         'correct_answer': 'B', 'usage': 'BOTH'},
        {'question_text': 'The Public Service Rules are primarily administered by which office?',
         'subject': 'Public Administration', 'question_type': 'OBJECTIVE', 'difficulty': 'MEDIUM', 'marks': 1,
         'option_a': 'Office of the Head of Civil Service of the Federation', 'option_b': 'INEC',
         'option_c': 'CBN', 'option_d': 'NYSC', 'correct_answer': 'A', 'usage': 'BOTH'},
        {'question_text': 'Explain three qualities of a good civil servant.',
         'subject': 'General Paper', 'question_type': 'THEORY', 'difficulty': 'MEDIUM', 'marks': 6,
         'model_answer': 'Integrity, neutrality, accountability...',
         'marking_guide': '2 marks for each well explained quality', 'usage': 'PRACTICE'},
    ]),
}