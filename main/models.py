from django.conf import settings
from django.db import models


class Test(models.Model):
    """A study test and its questions."""

    name = models.CharField(max_length=100)
    difficulty = models.CharField(max_length=50)
    adaptive_difficulty = models.CharField(max_length=50, blank=True, default="")
    lesson = models.TextField(blank=True, default="")
    questions_count = models.IntegerField(default=0)
    max_score = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    tags = models.ManyToManyField("Tag", blank=True, related_name="tests")

    def __str__(self):
        return self.name


class Tag(models.Model):
    """A reusable label for tests."""

    name = models.CharField(max_length=40, unique=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class UserGeminiSettings(models.Model):
    """An encrypted Gemini API key belonging to one user."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="gemini_settings",
    )
    encrypted_api_key = models.TextField()
    updated_at = models.DateTimeField(auto_now=True)

    def set_api_key(self, api_key):
        from .secure_keys import encrypt_api_key

        self.encrypted_api_key = encrypt_api_key(api_key)

    def get_api_key(self):
        from .secure_keys import decrypt_api_key

        return decrypt_api_key(self.encrypted_api_key)

    def __str__(self):
        return f"Gemini settings for user {self.user_id}"


class Question(models.Model):
    """A question, its choices, and its explanation."""

    test = models.ForeignKey(Test, on_delete=models.CASCADE, related_name="questions")
    source_question = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="review_copies",
    )
    text = models.TextField()
    question_type = models.CharField(max_length=50)
    options = models.JSONField(blank=True, null=True)
    max_score = models.IntegerField(default=0)
    explanation = models.TextField(blank=True, null=True)
    correct_answer = models.JSONField(blank=True, null=True)
    difficulty = models.CharField(max_length=50)
    ideal_answer = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.text[:80]


class Result(models.Model):
    """A user's completed attempt at a test."""

    user = models.ForeignKey("auth.User", on_delete=models.CASCADE)
    test = models.ForeignKey(Test, on_delete=models.CASCADE)
    score = models.IntegerField(default=0)
    completed_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user} - {self.test} ({self.score}/{self.test.max_score})"


class UserAnswer(models.Model):
    """A submitted answer and the score it received."""

    result = models.ForeignKey("Result", on_delete=models.CASCADE, related_name="user_answers")
    question = models.ForeignKey(Question, on_delete=models.CASCADE)
    answer = models.JSONField(blank=True, null=True)
    score = models.IntegerField(default=0)
    feedback = models.TextField(blank=True, null=True)

    def __str__(self):
        return f"Answer to question {self.question_id}: {self.score} points"


class QuestionReview(models.Model):
    """The next review date and interval for one user's question."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="question_reviews",
    )
    question = models.ForeignKey(
        Question,
        on_delete=models.CASCADE,
        related_name="review_schedules",
    )
    due_at = models.DateTimeField()
    interval_days = models.PositiveSmallIntegerField(default=1)
    consecutive_correct = models.PositiveSmallIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "question"],
                name="unique_user_question_review",
            )
        ]
        ordering = ["due_at"]

    def __str__(self):
        return f"Review question {self.question_id} for {self.user}"


class TutorConversation(models.Model):
    """A tutoring conversation about one submitted answer."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="tutor_conversations",
    )
    result = models.ForeignKey(
        Result,
        on_delete=models.CASCADE,
        related_name="tutor_conversations",
    )
    question = models.ForeignKey(
        Question,
        on_delete=models.CASCADE,
        related_name="tutor_conversations",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "result", "question"],
                name="unique_tutor_conversation_context",
            )
        ]

    def __str__(self):
        return f"Conversation for question {self.question_id} with {self.user}"


class TutorMessage(models.Model):
    """One message in a tutoring conversation."""

    ROLE_CHOICES = [("student", "Student"), ("teacher", "Teacher")]

    conversation = models.ForeignKey(
        TutorConversation,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    role = models.CharField(max_length=10, choices=ROLE_CHOICES)
    content = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.get_role_display()}: {self.content[:60]}"
