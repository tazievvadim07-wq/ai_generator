import os
from collections import defaultdict
from io import BytesIO
from time import perf_counter

from docx import Document as WordDocument
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from .extractors import MAX_FILE_SIZE_BYTES, UnsupportedFileError, extract_text_from_upload
from .generator import (
    QuestionGenerationError,
    generate_questions,
    generate_review_lesson,
    generate_tutor_reply,
)
from .models import (
    Question,
    Result,
    Tag,
    Test,
    TutorConversation,
    TutorMessage,
    UserAnswer,
    UserGeminiSettings,
)
from .scoring import score_question
from .secure_keys import KeyEncryptionError
from .services import (
    AdaptiveDifficultyService,
    AnswerHistoryService,
    LearningTestService,
    ReviewScheduleService,
)


def get_user_api_key(user):
    try:
        return user.gemini_settings.get_api_key()
    except UserGeminiSettings.DoesNotExist:
        return None


def learning_test_service_for(user):
    return LearningTestService(generate_review_lesson, get_user_api_key(user))


def create_learning_test(user, source_questions, name):
    return learning_test_service_for(user).create(source_questions, name)


def create_remediation_test(user, missed_answers, name):
    return learning_test_service_for(user).create_from_missed_answers(missed_answers, name)


@login_required
def take_test(request, test_id):
    test = get_object_or_404(Test, id=test_id)
    if test.lesson and request.session.get("lesson_completed_test_id") != test.id:
        return redirect("review_lesson", test_id=test.id)

    questions = list(test.questions.select_related("source_question"))
    if request.method == "POST":
        with transaction.atomic():
            result = Result.objects.create(user=request.user, test=test)
            saved_answers = []

            for question in questions:
                field_name = f"question_{question.id}"
                if (question.question_type or "").strip().lower() == "multi":
                    student_answer = request.POST.getlist(field_name)
                else:
                    student_answer = (request.POST.get(field_name) or "").strip()

                score, feedback = score_question(question, student_answer)
                saved_answers.append(UserAnswer(
                    result=result,
                    question=question,
                    answer=student_answer,
                    score=score,
                    feedback=feedback,
                ))

            UserAnswer.objects.bulk_create(saved_answers)
            for answer in saved_answers:
                ReviewScheduleService.record_answer(
                    request.user, answer.question, answer.score
                )

            result.score = sum(answer.score for answer in saved_answers)
            result.save(update_fields=["score"])

        request.session.pop("lesson_completed_test_id", None)
        return redirect("test_result", result_id=result.id)

    generation_seconds = request.session.pop("last_generation_seconds", None)
    return render(request, "main/take_test.html", {
        "test": test,
        "questions": questions,
        "generation_seconds": generation_seconds,
    })


@login_required
def test_result(request, result_id):
    result = get_object_or_404(Result, id=result_id, user=request.user)
    user_answers = list(result.user_answers.select_related('question').all())
    for item in user_answers:
        correct_answer = item.question.correct_answer
        item.correct_answer_display = ", ".join(correct_answer) if isinstance(correct_answer, list) else correct_answer
        answer = item.answer
        item.answer_display = ", ".join(answer) if isinstance(answer, list) and answer else answer or "—"
    percentage = round(result.score * 100 / result.test.max_score) if result.test.max_score else 0
    return render(request, 'main/test_result.html', {
        'result': result,
        'user_answers': user_answers,
        'percentage': percentage,
        'has_missed': any(item.score < item.question.max_score for item in user_answers),
        'review_lesson_error': request.session.pop("review_lesson_error", ""),
    })


@login_required
@require_POST
def retry_missed(request, result_id):
    result = get_object_or_404(Result, id=result_id, user=request.user)
    missed_answers = AnswerHistoryService.find_unmastered(request.user, result_id=result.id)
    if not missed_answers:
        return redirect("test_result", result_id=result.id)
    try:
        retry_test = create_remediation_test(
            request.user,
            missed_answers,
            f"Повтор ошибок: {result.test.name}",
        )
    except (QuestionGenerationError, KeyEncryptionError) as exc:
        request.session["review_lesson_error"] = str(exc)
        return redirect("test_result", result_id=result.id)
    return redirect("review_lesson", test_id=retry_test.id)


@login_required
@require_POST
def practice_missed(request):
    missed_answers = AnswerHistoryService.find_unmastered(request.user)
    if not missed_answers:
        return redirect("statistics")
    try:
        retry_test = create_remediation_test(
            request.user,
            missed_answers,
            "Повторение вопросов с ошибками",
        )
    except (QuestionGenerationError, KeyEncryptionError) as exc:
        request.session["review_lesson_error"] = str(exc)
        return redirect("statistics")
    return redirect("review_lesson", test_id=retry_test.id)


@login_required
@require_POST
def practice_due(request):
    due_reviews = ReviewScheduleService.due_for(request.user)
    if not due_reviews:
        return redirect("statistics")
    try:
        learning_test = create_learning_test(
            request.user,
            [review.question for review in due_reviews],
            "Повторение по расписанию",
        )
    except (QuestionGenerationError, KeyEncryptionError) as exc:
        request.session["review_lesson_error"] = str(exc)
        return redirect("statistics")
    return redirect("review_lesson", test_id=learning_test.id)


@login_required
def review_lesson(request, test_id):
    test = get_object_or_404(Test, id=test_id)
    if not test.lesson:
        return redirect("take_test", test_id=test.id)
    if request.method == "POST":
        request.session["lesson_completed_test_id"] = test.id
        return redirect("take_test", test_id=test.id)
    return render(request, "main/review_lesson.html", {"test": test})


@login_required
def tutor_chat(request, result_id, question_id):
    result = get_object_or_404(Result, id=result_id, user=request.user)
    answer = get_object_or_404(
        UserAnswer.objects.select_related("question"),
        result=result,
        question_id=question_id,
    )
    answer.student_answer_display = (
        ", ".join(answer.answer)
        if isinstance(answer.answer, list) and answer.answer
        else answer.answer or "—"
    )
    conversation, _ = TutorConversation.objects.get_or_create(
        user=request.user,
        result=result,
        question=answer.question,
    )
    error = ""
    if request.method == "POST":
        user_message = (request.POST.get("message") or "").strip()
        if not user_message:
            error = "Напиши вопрос учителю."
        elif len(user_message) > 2000:
            error = "Сообщение должно быть не длиннее 2000 символов."
        else:
            history = list(
                conversation.messages.order_by("-id").values("role", "content")[:8]
            )
            history.reverse()
            correct_answer = answer.question.correct_answer
            if isinstance(correct_answer, list):
                correct_answer = ", ".join(str(item) for item in correct_answer)
            try:
                reply = generate_tutor_reply(
                    question=answer.question.text,
                    student_answer=answer.answer if isinstance(answer.answer, str) else ", ".join(answer.answer or []),
                    correct_answer=correct_answer or "",
                    explanation=answer.question.explanation or "",
                    history=history,
                    user_message=user_message,
                    api_key=get_user_api_key(request.user),
                )
            except (QuestionGenerationError, KeyEncryptionError) as exc:
                error = str(exc)
            else:
                with transaction.atomic():
                    TutorMessage.objects.create(conversation=conversation, role="student", content=user_message)
                    TutorMessage.objects.create(conversation=conversation, role="teacher", content=reply)
                    conversation.save(update_fields=["updated_at"])
                return redirect("tutor_chat", result_id=result.id, question_id=answer.question_id)
    return render(request, "main/tutor_chat.html", {
        "result": result,
        "answer": answer,
        "conversation": conversation,
        "messages": conversation.messages.all(),
        "error": error,
    })

@login_required
def export_test_docx(request, test_id):
    test = get_object_or_404(Test.objects.prefetch_related("questions", "tags"), id=test_id)
    output = BytesIO()
    document = WordDocument()
    section = document.sections[0]
    section.top_margin = section.bottom_margin = Pt(56.7)
    section.left_margin = Pt(85)
    section.right_margin = Pt(42.5)
    normal = document.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(12)

    title = document.add_heading(test.name, level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    meta = document.add_paragraph()
    meta.add_run(f"Сложность: {test.difficulty} · Вопросов: {test.questions_count}")
    if test.tags.exists():
        meta.add_run(" · Теги: " + ", ".join(test.tags.values_list("name", flat=True)))

    questions = list(test.questions.all())
    document.add_heading("Вопросы", level=1)
    for index, question in enumerate(questions, start=1):
        document.add_heading(f"{index}. {question.text}", level=2)
        for option in question.options or []:
            document.add_paragraph(option, style="List Bullet")

    document.add_page_break()
    document.add_heading("Ключ ответов и пояснения", level=1)
    for index, question in enumerate(questions, start=1):
        document.add_heading(f"{index}. {question.text}", level=2)
        answer = question.correct_answer
        if isinstance(answer, list):
            answer = ", ".join(str(item) for item in answer)
        document.add_paragraph(f"Правильный ответ: {answer or 'не указан'}")
        if question.explanation:
            document.add_paragraph(f"Пояснение: {question.explanation}")

    document.save(output)
    output.seek(0)
    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    response["Content-Disposition"] = f'attachment; filename="test-{test.id}.docx"'
    return response


@login_required
def print_test(request, test_id):
    test = get_object_or_404(Test.objects.prefetch_related("questions", "tags"), id=test_id)
    questions = list(test.questions.all())
    for question in questions:
        answer = question.correct_answer
        question.correct_answer_display = ", ".join(str(item) for item in answer) if isinstance(answer, list) else answer or "не указан"
    return render(request, "main/print_test.html", {
        "test": test,
        "questions": questions,
        "test_tags": list(test.tags.all()),
    })


@login_required
def history(request):
    results_query = (
        Result.objects.filter(user=request.user)
        .select_related("test")
        .prefetch_related("test__tags")
        .order_by("-completed_at")
    )
    search = (request.GET.get("q") or "").strip()
    tag_id = (request.GET.get("tag") or "").strip()
    date_from = parse_date(request.GET.get("date_from", ""))
    date_to = parse_date(request.GET.get("date_to", ""))
    if search:
        results_query = results_query.filter(test__name__icontains=search)
    if tag_id.isdigit():
        results_query = results_query.filter(test__tags__id=int(tag_id))
    if date_from:
        results_query = results_query.filter(completed_at__date__gte=date_from)
    if date_to:
        results_query = results_query.filter(completed_at__date__lte=date_to)
    results = list(results_query.distinct())
    for result in results:
        result.percentage = round(result.score * 100 / result.test.max_score) if result.test.max_score else 0
    test_ids = Result.objects.filter(user=request.user).values_list("test_id", flat=True).distinct()
    tags = Tag.objects.filter(tests__id__in=test_ids).distinct().order_by("name")
    return render(request, "main/history.html", {
        "results": results,
        "tags": tags,
        "filters": {
            "q": search,
            "tag": tag_id,
            "date_from": request.GET.get("date_from", ""),
            "date_to": request.GET.get("date_to", ""),
        },
    })


@login_required
def statistics(request):
    results = list(
        Result.objects.filter(user=request.user)
        .select_related("test")
        .prefetch_related("test__tags")
        .order_by("-completed_at")
    )
    percentages_by_topic = defaultdict(list)
    percentages_by_tag = defaultdict(list)
    seen_test_ids = set()
    percentages = []
    for result in results:
        percentage = round(result.score * 100 / result.test.max_score) if result.test.max_score else 0
        percentages.append(percentage)
        topic_key = result.test.name.strip().casefold()
        percentages_by_topic[topic_key].append((result.test.name, percentage))
        seen_test_ids.add(result.test_id)
        for tag_name in result.test.tags.values_list("name", flat=True):
            percentages_by_tag[tag_name].append(percentage)

    recent_attempts = [
        {
            "test_name": result.test.name,
            "percentage": round(result.score * 100 / result.test.max_score) if result.test.max_score else 0,
            "completed_at": result.completed_at,
        }
        for result in reversed(results[:10])
    ]
    progress_change = (
        recent_attempts[-1]["percentage"] - recent_attempts[0]["percentage"]
        if len(recent_attempts) > 1 else None
    )
    topic_stats = [
        {
            "name": attempts[0][0],
            "average": round(sum(value for _, value in attempts) / len(attempts)),
            "attempts": len(attempts),
        }
        for attempts in percentages_by_topic.values()
    ]
    topic_stats.sort(key=lambda item: item["average"])
    tag_stats = [
        {"name": name, "average": round(sum(values) / len(values)), "attempts": len(values)}
        for name, values in percentages_by_tag.items()
    ]
    tag_stats.sort(key=lambda item: item["average"])
    missed_answers = sum(
        1
        for item in UserAnswer.objects.filter(result__user=request.user).select_related("question")
        if item.score < item.question.max_score
    )
    practice_answers = AnswerHistoryService.find_unmastered(request.user)
    ReviewScheduleService.backfill_from_history(request.user)
    due_reviews = ReviewScheduleService.due_for(request.user)
    upcoming_reviews = ReviewScheduleService.upcoming_for(request.user)
    context = {
        "attempt_count": len(results),
        "test_count": len(seen_test_ids),
        "average_percentage": round(sum(percentages) / len(percentages)) if percentages else 0,
        "best_percentage": max(percentages, default=0),
        "missed_answers": missed_answers,
        "practice_question_count": len(practice_answers),
        "due_reviews": due_reviews,
        "due_review_count": len(due_reviews),
        "upcoming_reviews": upcoming_reviews,
        "topic_stats": topic_stats,
        "tag_stats": tag_stats,
        "recent_attempts": recent_attempts,
        "progress_change": progress_change,
        "review_lesson_error": request.session.pop("review_lesson_error", ""),
    }
    return render(request, "main/statistics.html", context)

@login_required
def home(request):
    if request.method == "POST":
        topic = (request.POST.get("topic") or "").strip()
        raw_tags = (request.POST.get("tags") or "").split(",")
        tag_names = list(dict.fromkeys(tag.strip() for tag in raw_tags if tag.strip()))
        if len(tag_names) > 10 or any(len(tag) > 40 for tag in tag_names):
            return render(request, "main/home.html", {
                "error": "Укажите не более 10 тегов, каждый длиной до 40 символов.",
                "form_tags": request.POST.get("tags", ""),
            })
        uploaded_file = request.FILES.get("document")
        raw_count = request.POST.get("question_count", "5")
        difficulty_values = {
            "easy": "Лёгкий",
            "medium": "Средний",
            "hard": "Сложный",
        }
        difficulty_key = request.POST.get("difficulty", "medium")
        difficulty = difficulty_values.get(difficulty_key, "Средний")
        question_type = request.POST.get("question_type", "single")
        if question_type not in {"single", "multi", "true_false"}:
            question_type = "single"

        try:
            count = max(1, min(30, int(raw_count)))
        except (TypeError, ValueError):
            count = 5

        if not topic and not uploaded_file:
            return render(
                request,
                "main/home.html",
                {"error": "Укажите тему или прикрепите документ."},
            )

        source_text = ""
        image_bytes = None
        image_mime_type = None
        if uploaded_file:
            if uploaded_file.size > MAX_FILE_SIZE_BYTES:
                return render(request, "main/home.html", {"error": "Файл слишком большой (максимум 5 МБ)."})

            image_types = {
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".webp": "image/webp",
            }
            image_mime_type = image_types.get("." + uploaded_file.name.lower().rsplit(".", 1)[-1])
            if image_mime_type:
                image_bytes = uploaded_file.read()
            else:
                try:
                    source_text = extract_text_from_upload(uploaded_file)
                except UnsupportedFileError as exc:
                    return render(
                        request,
                        "main/home.html",
                        {"error": str(exc)},
                    )

        test_title = topic or uploaded_file.name
        adaptive_difficulty = AdaptiveDifficultyService.choose_level(request.user, test_title, difficulty)
        try:
            user_api_key = get_user_api_key(request.user)
        except KeyEncryptionError as exc:
            return render(request, "main/home.html", {"error": str(exc)})
        generation_started_at = perf_counter()
        try:
            draft_questions = generate_questions(
                topic=topic,
                count=count,
                source_text=source_text,
                image_bytes=image_bytes,
                image_mime_type=image_mime_type,
                difficulty=difficulty,
                question_type=question_type,
                api_key=user_api_key,
                adaptive_difficulty=adaptive_difficulty,
            )
        except QuestionGenerationError as exc:
            return render(request, "main/home.html", {"error": str(exc)})
        generation_seconds = round(perf_counter() - generation_started_at, 2)

        with transaction.atomic():
            test = Test.objects.create(
                name=test_title[:100],
                difficulty=difficulty,
                adaptive_difficulty=adaptive_difficulty,
                questions_count=len(draft_questions),
                max_score=sum(item["max_score"] for item in draft_questions),
            )
            Question.objects.bulk_create([
                Question(
                    test=test,
                    text=item["text"],
                    question_type=item["question_type"],
                    options=item["options"],
                    correct_answer=item["correct_answer"],
                    max_score=item["max_score"],
                    ideal_answer=item["ideal_answer"],
                    explanation=item["explanation"],
                    difficulty=adaptive_difficulty,
                )
                for item in draft_questions
            ])
            test.tags.set([
                Tag.objects.get_or_create(name__iexact=tag, defaults={"name": tag})[0]
                for tag in tag_names
            ])

        request.session["last_generation_seconds"] = generation_seconds
        return redirect("take_test", test_id=test.id)

    return render(request, "main/home.html")


@login_required
def api_key_settings(request):
    setting = UserGeminiSettings.objects.filter(user=request.user).first()
    success = ""
    error = ""
    if request.method == "POST":
        action = request.POST.get("action", "save")
        if action == "delete":
            if setting:
                setting.delete()
            success = "Личный ключ удалён. Будет использоваться общий ключ сайта, если он настроен."
            setting = None
        else:
            api_key = (request.POST.get("api_key") or "").strip()
            if not api_key:
                error = "Вставь API-ключ перед сохранением."
            elif len(api_key) > 1000:
                error = "Ключ слишком длинный. Проверь, что скопировал его без лишнего текста."
            else:
                try:
                    if setting is None:
                        setting = UserGeminiSettings(user=request.user)
                    setting.set_api_key(api_key)
                    setting.save()
                    success = "Личный ключ сохранён и зашифрован."
                except KeyEncryptionError as exc:
                    error = str(exc)

    return render(request, "main/api_key_settings.html", {
        "has_custom_key": setting is not None,
        "using_env_fallback": bool(os.getenv("GEMINI_API_KEY", "").strip()),
        "success": success,
        "error": error,
    })
