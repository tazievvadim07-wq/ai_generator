import json
import os
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .generator import QuestionGenerationError, generate_questions
from .models import Question, Result, Test as StudyTest, UserAnswer


class GeneratorTests(TestCase):
    def test_structured_gemini_response_is_validated_and_converted(self):
        payload = {
            "questions": [{
                "text": "Какой ответ верен?",
                "options": ["А", "Б", "В", "Г"],
                "correct_answers": ["А", "В"],
                "explanation": "А и В подходят.",
            }]
        }
        fake_client = SimpleNamespace(models=SimpleNamespace(
            generate_content=lambda **kwargs: SimpleNamespace(text=json.dumps(payload, ensure_ascii=False))
        ))
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch(
            "main.generator.genai.Client", return_value=fake_client
        ) as client_class:
            result = generate_questions("Тема", 1, difficulty="Сложный", question_type="multi")

        self.assertEqual(result[0]["question_type"], "multi")
        self.assertEqual(result[0]["correct_answer"], ["А", "В"])
        self.assertEqual(result[0]["ideal_answer"], "А, В")
        self.assertEqual(client_class.call_args.kwargs["api_key"], "test-key")

    def test_invalid_generated_answers_raise_safe_error(self):
        payload = {
            "questions": [{
                "text": "Вопрос",
                "options": ["А", "Б", "В", "Г"],
                "correct_answers": ["Нет такого варианта"],
                "explanation": "Пояснение",
            }]
        }
        fake_client = SimpleNamespace(models=SimpleNamespace(
            generate_content=lambda **kwargs: SimpleNamespace(text=json.dumps(payload))
        ))
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch(
            "main.generator.genai.Client", return_value=fake_client
        ):
            with self.assertRaises(QuestionGenerationError):
                generate_questions("Тема", 1)

    def test_rate_limit_has_clear_user_message(self):
        class RateLimitError(Exception):
            code = 429

        fake_client = SimpleNamespace(models=SimpleNamespace(
            generate_content=lambda **kwargs: (_ for _ in ()).throw(RateLimitError())
        ))
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch(
            "main.generator.genai.Client", return_value=fake_client
        ):
            with self.assertRaisesRegex(QuestionGenerationError, "ограничил запросы"):
                generate_questions("Тема", 1)


class TestWorkflowTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(username="student", password="pass12345")
        self.client.force_login(self.user)
        self.study_test = StudyTest.objects.create(
            name="Основы Python",
            difficulty="Средний",
            questions_count=1,
            max_score=1,
        )
        self.question = Question.objects.create(
            test=self.study_test,
            text="Какой тип хранит целое число?",
            question_type="single",
            options=["str", "int", "list", "dict"],
            correct_answer=["int"],
            max_score=1,
            difficulty="Средний",
            explanation="int хранит целые числа.",
        )

    def test_multi_choice_submission_saves_result_and_explanation(self):
        multi_test = StudyTest.objects.create(
            name="Несколько ответов", difficulty="Сложный", questions_count=1, max_score=1
        )
        q = Question.objects.create(
            test=multi_test,
            text="Выберите два варианта",
            question_type="multi",
            options=["А", "Б", "В", "Г"],
            correct_answer=["А", "В"],
            max_score=1,
            difficulty="Сложный",
            explanation="А и В верны.",
        )
        response = self.client.post(reverse("take_test", args=[multi_test.id]), {
            f"question_{q.id}": ["А", "В"],
        })
        self.assertEqual(response.status_code, 302)
        result = Result.objects.get(test=multi_test, user=self.user)
        self.assertEqual(result.score, 1)
        self.assertEqual(UserAnswer.objects.get(result=result).answer, ["А", "В"])
        page = self.client.get(reverse("test_result", args=[result.id]))
        self.assertContains(page, "А и В верны.")
        self.assertContains(page, "А, В")

    def test_history_and_statistics_only_include_current_user(self):
        own_result = Result.objects.create(user=self.user, test=self.study_test, score=1)
        other = get_user_model().objects.create_user(username="other", password="pass12345")
        foreign_test = StudyTest.objects.create(
            name="Чужая тема", difficulty="Лёгкий", questions_count=1, max_score=1
        )
        Result.objects.create(user=other, test=foreign_test, score=0)

        history_page = self.client.get(reverse("history"))
        stats_page = self.client.get(reverse("statistics"))
        self.assertContains(history_page, "Основы Python")
        self.assertNotContains(history_page, "Чужая тема")
        self.assertContains(stats_page, "100%")
        self.assertEqual(history_page.context["results"][0].id, own_result.id)

    @patch("main.views.generate_questions")
    def test_generation_settings_are_passed_and_saved(self, generate_mock):
        generate_mock.return_value = [{
            "text": "Вопрос",
            "question_type": "multi",
            "options": ["А", "Б", "В", "Г"],
            "correct_answer": ["А", "В"],
            "max_score": 1,
            "ideal_answer": "А, В",
            "explanation": "Пояснение",
        }]
        response = self.client.post(reverse("home"), {
            "topic": "Биология",
            "question_count": "1",
            "difficulty": "hard",
            "question_type": "multi",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(generate_mock.call_args.kwargs["difficulty"], "Сложный")
        self.assertEqual(generate_mock.call_args.kwargs["question_type"], "multi")
        created_test = StudyTest.objects.get(name="Биология")
        self.assertEqual(created_test.difficulty, "Сложный")
        self.assertEqual(created_test.questions.first().question_type, "multi")

    @patch("main.views.generate_questions", side_effect=QuestionGenerationError("Gemini временно недоступен."))
    def test_generation_errors_are_shown_without_creating_test(self, generate_mock):
        response = self.client.post(reverse("home"), {"topic": "Биология", "question_count": "1"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Gemini временно недоступен.")
        self.assertFalse(StudyTest.objects.filter(name="Биология").exists())

