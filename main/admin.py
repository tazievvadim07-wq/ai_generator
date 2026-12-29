from django.contrib import admin
from .models import Question, QuestionReview, Result, Tag, Test, TutorConversation, TutorMessage, UserAnswer


class QuestionInline(admin.TabularInline):
    model = Question
    extra = 1


@admin.register(Test)
class TestAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "difficulty")
    filter_horizontal = ("tags",)
    inlines = [QuestionInline]


@admin.register(Tag)
class TagAdmin(admin.ModelAdmin):
    search_fields = ("name",)
    ordering = ("name",)


@admin.register(Result)
class ResultAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "test", "score")


@admin.register(UserAnswer)
class UserAnswerAdmin(admin.ModelAdmin):
    list_display = ("id", "result", "question", "score")


@admin.register(QuestionReview)
class QuestionReviewAdmin(admin.ModelAdmin):
    list_display = ("user", "question", "due_at", "interval_days", "consecutive_correct")
    list_filter = ("due_at",)


@admin.register(TutorConversation)
class TutorConversationAdmin(admin.ModelAdmin):
    list_display = ("user", "result", "question", "updated_at")


@admin.register(TutorMessage)
class TutorMessageAdmin(admin.ModelAdmin):
    list_display = ("conversation", "role", "created_at")
