import calendar
import re
from datetime import datetime
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter, ImageOps
import pymupdf as fitz
import pytesseract

TESSERACT_PATH = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
if TESSERACT_PATH.exists():
    pytesseract.pytesseract.tesseract_cmd = str(TESSERACT_PATH)

MAX_FILE_SIZE = 10 * 1024 * 1024  # 10 MB
MAX_PDF_PAGES = 3


def _preprocess_image(image: Image.Image) -> Image.Image:
    """Improve contrast and legibility before running Tesseract OCR."""
    gray = ImageOps.grayscale(image)
    width, height = gray.size
    if max(width, height) < 1400:
        gray = gray.resize((width * 2, height * 2), Image.Resampling.LANCZOS)
    gray = ImageOps.autocontrast(gray, cutoff=1)
    gray = ImageEnhance.Contrast(gray).enhance(1.6)
    gray = gray.filter(ImageFilter.SHARPEN)
    return gray


def _ocr_image(image: Image.Image) -> str:
    """Read text from an image using Tesseract with fallback PSM modes."""
    processed = _preprocess_image(image)
    text_psm6 = pytesseract.image_to_string(processed, lang="eng", config="--psm 6")
    if len(text_psm6.strip()) >= 25:
        return text_psm6
    return pytesseract.image_to_string(processed, lang="eng", config="--psm 4")


def extract_text(file_bytes: bytes, filename: str) -> str:
    if not file_bytes:
        raise ValueError("Uploaded file is empty.")
    if len(file_bytes) > MAX_FILE_SIZE:
        raise ValueError("File size exceeds the 10 MB limit.")

    extension = Path(filename).suffix.lower()

    if extension == ".pdf":
        chunks: list[str] = []
        with fitz.open(stream=file_bytes, filetype="pdf") as doc:
            pages = min(len(doc), MAX_PDF_PAGES)
            for page_index in range(pages):
                page = doc[page_index]
                direct_text = page.get_text("text").strip()
                if direct_text:
                    chunks.append(direct_text)
                else:
                    pix = page.get_pixmap(dpi=250)
                    img = Image.open(BytesIO(pix.tobytes("png")))
                    chunks.append(_ocr_image(img))
        return "\n".join(chunks).strip()

    image = Image.open(BytesIO(file_bytes))
    return _ocr_image(image).strip()


def _parse_service_number(text: str) -> str:
    patterns = [
        r"(?:usc\s*(?:no|number)?|service\s*(?:no|number)|sc\s*no|consumer\s*(?:no|id)|account\s*(?:no|number))[:\s\-#]*([A-Z0-9\-\/]{5,25})",
        r"\b(TG-[A-Z]{2,5}-\d{4,10})\b",
        r"\b(\d{9,13})\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return match.group(1).strip()
    return "TG-HYD-UNKNOWN"


def _parse_billing_month(text: str) -> str:
    month_names = "|".join(
        list(calendar.month_name)[1:] + list(calendar.month_abbr)[1:]
    )
    labeled_pattern = rf"(?:billing\s*(?:month|period)|bill\s*(?:month|date)|for\s*the\s*month\s*of|month)[:\s\-]*((?:{month_names})[\s\-\/,]*20\d{{2}})"
    match = re.search(labeled_pattern, text, flags=re.IGNORECASE)
    if match:
        return " ".join(match.group(1).replace(",", " ").split())

    generic_match = re.search(
        rf"\b((?:{month_names})[\s\-\/]+20\d{{2}})\b", text, flags=re.IGNORECASE
    )
    if generic_match:
        return " ".join(generic_match.group(1).split())

    numeric_match = re.search(r"\b(0?[1-9]|1[0-2])[/\-](20\d{2})\b", text)
    if numeric_match:
        month_num = int(numeric_match.group(1))
        year_str = numeric_match.group(2)
        return f"{calendar.month_abbr[month_num]} {year_str}"

    return datetime.now().strftime("%b %Y")


def _parse_units_consumed(text: str, bill_amount: float | None = None) -> float | None:
    # 1. Strip lines that represent cumulative meter readings so they don't match as units
    filtered_lines = [
        line
        for line in text.splitlines()
        if not re.search(
            r"(?:present|previous|prev|initial|final|closing|opening|meter)\s*(?:kwh\s*)?reading",
            line,
            flags=re.IGNORECASE,
        )
    ]
    cleaned_text = "\n".join(filtered_lines)

    # 2. Match explicit billed/consumed unit labels first
    strict_patterns = [
        r"(?:units\s*consumed|billed\s*units|net\s*units|units\s*billed|total\s*units|kwh\s*consumed|recorded\s*units|consumption)[:\s\-\|=]*(\d+(?:\.\d{1,2})?)",
        r"\bunits\b[:\s\-\|=]+(\d+(?:\.\d{1,2})?)",
    ]
    for pattern in strict_patterns:
        match = re.search(pattern, cleaned_text, flags=re.IGNORECASE)
        if match:
            value = float(match.group(1))
            if 0 < value < 10000:
                return value

    # 3. Fallback: "<number> kWh / units", filtering out unrealistic meter readings
    candidates: list[float] = []
    for match in re.finditer(
        r"\b(\d+(?:\.\d{1,2})?)\s*(?:kwh|units)\b",
        cleaned_text,
        flags=re.IGNORECASE,
    ):
        val = float(match.group(1))
        if 0 < val < 5000:
            candidates.append(val)

    if candidates:
        if bill_amount and bill_amount > 0:
            plausible = [u for u in candidates if (bill_amount / 15) <= u <= (bill_amount / 2)]
            if plausible:
                return plausible[0]
        return candidates[0]

    return None


def _parse_bill_amount(text: str) -> float | None:
    patterns = [
        r"(?:net\s*(?:bill\s*)?payable|total\s*(?:bill\s*)?amount|amount\s*payable|bill\s*amount|total\s*payable|amount\s*due|total\s*due|grand\s*total)[:\s\-\n]*(?:rs\.?|inr|₹)?\s*(\d[\d,]*(?:\.\d{1,2})?)",
        r"(?:rs\.?|inr|₹)\s*(\d[\d,]*(?:\.\d{1,2})?)",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            cleaned = match.group(1).replace(",", "")
            return float(cleaned)
    return None


def scan_electricity_bill(file_bytes: bytes, filename: str) -> dict:
    raw_text = extract_text(file_bytes, filename)
    print("=== OCR EXTRACTED TEXT START ===")
    print(raw_text)
    print("=== OCR EXTRACTED TEXT END ===")

    if not raw_text:
        raise ValueError("Could not extract readable text from the uploaded file.")

    amount = _parse_bill_amount(raw_text)
    units = _parse_units_consumed(raw_text, bill_amount=amount)

    if units is None and amount is None:
        raise ValueError(
            "Could not detect units consumed or bill amount from the document."
        )

    return {
        "service_number": _parse_service_number(raw_text),
        "billing_month": _parse_billing_month(raw_text),
        "units_consumed": round(units, 2) if units is not None else 0.0,
        "bill_amount": round(amount, 2) if amount is not None else 0.0,
    }