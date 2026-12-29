"""Предметная логика приложения, не привязанная к HTTP-запросам."""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from .models import Question, QuestionReview, Result, Test, UserAnswer


class AdaptiveDifficultyService:
    """Подбирает внутреннюю сложность по трём последним попыткам ученика."""

    LEVELS = ("Лёгкий", "Средний", "Сложный")
    RESULT_LIMIT = 3

    @classmethod
    def choose_level(cls, user, topic, selected_level):
        recent_results = list(
            Result.objects.filter(user=user, test__name__iexact=topic[:100])
            .select_related("test")
            .order_by("-completed_at")[:cls.RESULT_LIMIT]
        )
        if not recent_results or selected_level not in cls.LEVELS:
            return selected_level

        percentages = [
            result.score * 100 / result.test.max_score if result.test.max_score else 0
            for result in recent_results
        ]
        average = sum(percentages) / len(percentages)
        level_index = cls.LEVELS.index(selected_level)
        if average < 50:
            level_index = max(0, level_index - 1)
        elif average >= 80:
            level_index = min(len(cls.LEVELS) - 1, level_index + 1)
        return cls.LEVELS[level_index]


class AnswerHistoryService:
    """Находит последние вопросы, в которых ученик потерял баллы."""

    MAX_QUESTIONS = 30

    @classmethod
    def find_unmastered(cls, user, result_id=None):
        answers = UserAnswer.objects.filter(result__user=user)
        if result_id is not None:
            answers = answers.filter(result_id=result_id)

        latest_by_question = {}
        ordered_answers = answers.select_related("question", "result").order_by(
            "-result__completed_at", "-id"
        )
        for answer in ordered_answers:
            question_id = answer.question.source_question_id or answer.question_id
            if question_id not in latest_by_question:
                latest_by_question[question_id] = answer

        return [
            answer
            for answer in latest_by_question.values()
            if answer.score < answer.question.max_score
        ][:cls.MAX_QUESTIONS]


class ReviewScheduleService:
    """Хранит интервалы повторения и формирует списки к повтору."""

    MAX_DUE_QUESTIONS = 30
    UPCOMING_QUESTION_LIMIT = 5
    CORRECT_INTERVALS = {0: 3, 1: 3, 3: 7, 7: 14, 14: 30, 30: 30}

    @classmethod
    def record_answer(cls, user, question, earned_score):
        source_question = question.source_question or question
        review, _ = QuestionReview.objects.get_or_create(
            user=user,
            question=source_question,
            defaults={"due_at": timezone.now(), "interval_days": 1},
        )
        if earned_score < question.max_score:
            review.interval_days = 1
            review.consecutive_correct = 0
        else:
            review.interval_days = cls.CORRECT_INTERVALS.get(review.interval_days, 30)
            review.consecutive_correct += 1

        review.due_at = timezone.now() + timedelta(days=review.interval_days)
        review.save(update_fields=["interval_days", "consecutive_correct", "due_at", "updated_at"])
        return review

    @classmethod
    def backfill_from_history(cls, user):
        existing_question_ids = set(
            QuestionReview.objects.filter(user=user).values_list("question_id", flat=True)
        )
        latest_answers = {}
        answers = UserAnswer.objects.filter(result__user=user).select_related(
            "question", "result"
        ).order_by("-result__completed_at", "-id")
        for answer in answers:
            question_id = answer.question.source_question_id or answer.question_id
            if question_id not in latest_answers:
                latest_answers[question_id] = answer

        schedules = []
        for question_id, answer in latest_answers.items():
            if question_id in existing_question_ids:
                continue
            correct = answer.score >= answer.question.max_score
            interval_days = 3 if correct else 1
            schedules.append(QuestionReview(
                user=user,
                question_id=question_id,
                due_at=answer.result.completed_at + timedelta(days=interval_days),
                interval_days=interval_days,
                consecutive_correct=1 if correct else 0,
            ))
        if schedules:
            QuestionReview.objects.bulk_create(schedules, ignore_conflicts=True)

    @classmethod
    def due_for(cls, user, now=None):
        if now is None:
            now = timezone.now()
        return list(
            QuestionReview.objects.filter(user=user, due_at__lte=now)
            .select_related("question", "question__test")
            .order_by("due_at")[:cls.MAX_DUE_QUESTIONS]
        )

    @classmethod
    def upcoming_for(cls, user, now=None):
        if now is None:
            now = timezone.now()
        return list(
            QuestionReview.objects.filter(user=user, due_at__gt=now)
            .select_related("question", "question__test")
            .order_by("due_at")[:cls.UPCOMING_QUESTION_LIMIT]
        )


class LearningTestService:
    """Создаёт тест-копию вопросов и мини-урок для повторения."""

    def __init__(self, lesson_generator, api_key):
        self.lesson_generator = lesson_generator
        self.api_key = api_key

    def create(self, source_questions, name):
        source_questions = list(source_questions)
        if not source_questions:
            raise ValueError("Для теста повторения нужен хотя бы один вопрос.")

        topic = ", ".join(dict.fromkeys(question.test.name for question in source_questions))
        lesson_questions = [
            {
                "text": question.text,
                "correct_answer": question.correct_answer,
                "explanation": question.explanation,
            }
            for question in source_questions
        ]
        lesson = self.lesson_generator(topic, lesson_questions, api_key=self.api_key)

        with transaction.atomic():
            learning_test = Test.objects.create(
                name=name[:100],
                difficulty="Повторение",
                adaptive_difficulty="Повторение",
                lesson=lesson,
                questions_count=len(source_questions),
                max_score=sum(question.max_score for question in source_questions),
            )
            tags = {tag for question in source_questions for tag in question.test.tags.all()}
            learning_test.tags.set(tags)
            Question.objects.bulk_create([
                Question(
                    test=learning_test,
                    source_question=question.source_question or question,
                    text=question.text,
                    question_type=question.question_type,
                    options=question.options,
                    max_score=question.max_score,
                    explanation=question.explanation,
                    correct_answer=question.correct_answer,
                    difficulty=question.difficulty,
                    ideal_answer=question.ideal_answer,
                )
                for question in source_questions
            ])
        return learning_test

    def create_from_missed_answers(self, answers, name):
        questions = [answer.question for answer in answers]
        return self.create(questions, name)
