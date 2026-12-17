"""Order-intent detection for live comments (pure functions, no database)."""
import re

DEFAULT_KEYWORDS = [
    "+1", "order", "buy", "i want",
    "យក", "ចង់បាន", "កុម្ម៉ង់", "កម្ម៉ង់", "កុម្ម៉ង់", "ទិញ", "ត្រូវការ",
]

QUESTION_HINTS = [
    "?", "price", "how much", "size", "color", "colour", "available", "ship", "delivery",
    "តម្លៃ", "ប៉ុន្មាន", "ទំហំ", "ពណ៌", "នៅមាន", "ដឹកជញ្ជូន", "ផ្ញើ",
]

_QTY_PATTERNS = [
    re.compile(r"\+\s*(\d{1,3})"),
    re.compile(r"(?<![A-Za-z])[x×*]\s*(\d{1,3})(?!\d)", re.I),
    re.compile(r"(?<!\d)(\d{1,3})\s*(?:pcs?|pieces?|ឈុត|ដុំ|គ្រឿង|កញ្ចប់|ប្រអប់)", re.I),
]


def parse_keywords(raw) -> list[str]:
    if isinstance(raw, str):
        raw = re.split(r"[,\n]+", raw)
    seen, out = set(), []
    for k in raw or []:
        k = str(k).strip()
        if k and k.lower() not in seen:
            seen.add(k.lower())
            out.append(k)
    return out


def extract_quantity(text: str) -> int:
    for pattern in _QTY_PATTERNS:
        m = pattern.search(text)
        if m:
            return max(1, min(int(m.group(1)), 999))
    return 1


_KHMER_DIGITS = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")
# product code such as K01, A-12, B 7, KS005  (1-4 letters + digits)
_CODE_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{1,4}[-_ ]?\d{1,5}(?:(?![A-Za-z0-9])|(?=[x×*]\s*\d))")
# a bare number as the whole comment: "5", "12"
_NUMBER_ONLY_RE = re.compile(r"^[\W_]*\d{1,4}[\W_]*$")
_PLUS_RE = re.compile(r"(?<![\w.])[+#@]\s*\d{1,4}(?!\d)")


def classify(text: str, keywords: list[str] | None = None, auto_detect: bool = True) -> tuple[str, int]:
    """Returns (comment_type, quantity) where type is 'order', 'question' or 'other'.

    Order if: it contains a keyword, OR (auto_detect) it looks like an order code: a code
    like K01 / A-12, a bare number, or +2 / #5 / @7 — unless it reads like a question.
    """
    text = (text or "").strip().translate(_KHMER_DIGITS)
    low = text.lower()
    keywords = keywords if keywords else DEFAULT_KEYWORDS
    is_question = any(h in low for h in QUESTION_HINTS)
    if any(k.lower() in low for k in keywords) or _PLUS_RE.search(text):
        return "order", extract_quantity(text)
    if auto_detect and not is_question and (_CODE_RE.search(text) or _NUMBER_ONLY_RE.match(text)):
        return "order", extract_quantity(text)
    if is_question:
        return "question", 1
    return "other", 1


def match_product(text: str, products) -> object | None:
    """products: iterable of objects with a .sku attribute. Matches the SKU as a whole token."""
    for p in products:
        sku = (p.sku or "").strip()
        if sku and re.search(rf"(?<![A-Za-z0-9]){re.escape(sku)}(?![A-Za-z0-9])", text, re.I):
            return p
    return None


# Clear question signals only. Words such as size / color / ពណ៌ / ទំហំ are NOT here: buyers write
# "+1 ពណ៌ក្រហម" or "K01 size M" as part of a real order.
STRONG_QUESTION_HINTS = ["?", "？", "how much", "price", "available", "តម្លៃ", "ប៉ុន្មាន", "នៅមាន"]


def is_question(text: str) -> bool:
    low = (text or "").lower()
    return any(h in low for h in STRONG_QUESTION_HINTS)


def should_auto_reply(text: str, comment_type: str) -> bool:
    """Auto message goes only to customers who really ordered: an order comment that is not a question."""
    return comment_type == "order" and not is_question(text)
