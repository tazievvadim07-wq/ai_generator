from pathlib import Path

MAX_FILE_SIZE_BYTES = 5 * 1024 * 1024  # 5 МБ
MAX_TEXT_CHARS = 20_000


class UnsupportedFileError(ValueError):
    pass


def extract_text_from_upload(uploaded_file) -> str:
    if uploaded_file is None:
        return ""

    if uploaded_file.size > MAX_FILE_SIZE_BYTES:
        raise UnsupportedFileError("Файл слишком большой (максимум 5 МБ).")

    ext = Path(uploaded_file.name).suffix.lower()

    if ext in {".txt", ".md"}:
        raw = uploaded_file.read()
        text = raw.decode("utf-8", errors="ignore")
    elif ext == ".docx":
        text = _extract_docx(uploaded_file)
    elif ext == ".pdf":
        text = _extract_pdf(uploaded_file)
    else:
        raise UnsupportedFileError(f"Формат {ext or 'без расширения'} пока не поддерживается.")

    cleaned = " ".join(text.split())
    return cleaned[:MAX_TEXT_CHARS]


def _extract_docx(uploaded_file) -> str:
    try:
        from docx import Document
    except ImportError as exc:
        raise UnsupportedFileError("Для .docx установи пакет python-docx.") from exc

    doc = Document(uploaded_file)
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    return "\n".join(parts)


def _extract_pdf(uploaded_file) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise UnsupportedFileError("Для .pdf установи пакет pypdf.") from exc

    reader = PdfReader(uploaded_file)
    parts = [(page.extract_text() or "") for page in reader.pages]
    return "\n".join(parts)