"""Answer scoring rules for the study tests."""


OPEN_ANSWER_MESSAGE = 'Проверка открытого ответа ещё не подключена.'


class QuestionScorer:
    """Compares a student's answer with the expected answer."""

    @staticmethod
    def normalize(value):
        """Convert one answer or a list of answers into a normalized set."""
        if value is None:
            return set()
        if isinstance(value, (str, bytes)):
            value = [value]

        normalized = set()
        for item in value:
            if isinstance(item, bytes):
                item = item.decode("utf-8", errors="ignore")
            if isinstance(item, str) and item.strip():
                normalized.add(item.strip().casefold())
        return normalized

    @classmethod
    def score_multiple_choice(cls, student_answer, correct_answer, max_score):
        if max_score <= 0:
            return 0

        selected = cls.normalize(student_answer)
        correct = cls.normalize(correct_answer)
        if not selected or not correct or selected - correct:
            return 0
        if selected == correct:
            return max_score
        return max_score * len(selected & correct) // len(correct)

    @classmethod
    def score_single_choice(cls, student_answer, correct_answer, max_score):
        selected = cls.normalize(student_answer)
        correct = cls.normalize(correct_answer)
        return max_score if selected and selected == correct else 0

    @classmethod
    def score(cls, question, student_answer):
        question_type = (question.question_type or "").strip().lower()
        if question_type in {"single", "true_false"}:
            points = cls.score_single_choice(
                student_answer, question.correct_answer, question.max_score
            )
            return points, ""
        if question_type == "multi":
            points = cls.score_multiple_choice(
                student_answer, question.correct_answer, question.max_score
            )
            return points, ""
        return 0, OPEN_ANSWER_MESSAGE


def score_question(question, student_answer):
    """Keep the original function for existing view code."""
    return QuestionScorer.score(question, student_answer)
