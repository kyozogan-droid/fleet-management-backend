from django.core.exceptions import ValidationError

MAX_BYTES = 10 * 1024 * 1024
ALLOWED = {"pdf", "png", "jpg", "jpeg", "webp", "heic"}


def validate_upload(f):
    ext = f.name.rsplit(".", 1)[-1].lower() if "." in f.name else ""
    if ext not in ALLOWED:
        raise ValidationError("Unsupported file type. Upload a PDF or an image.")
    if f.size > MAX_BYTES:
        raise ValidationError("File is too large (maximum 10 MB).")
