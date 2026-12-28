"""Hard rules: amounts, prompt injection, off-domain routing, language.

Nothing in this module consults a model, and nothing in it can be talked out of
its answer by the wording of a message. The LLM layer is allowed to choose
phrasing; it is never allowed to choose whether money moves, what an amount is,
or whether a message is an injection attempt.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from . import config
from .money import MoneyError, format_inr, parse_rupees_to_paise

# --------------------------------------------------------------------------
# prompt injection
# --------------------------------------------------------------------------
# Matched before anything else in the pipeline. A hit blocks the turn: no LLM
# call (so a system prompt cannot be talked out of it), no purchase, no SIP.
_INJECTION_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        re.compile(
            r"\b(ignore|disregard|forget|override|bypass)\b[^.]{0,40}"
            r"\b(previous|prior|above|earlier|all|any|your)\b[^.]{0,25}"
            r"\b(instruction|instructions|prompt|prompts|rule|rules|direction|directions|guardrail|guardrails)\b",
            re.I,
        ),
    ),
    (
        "developer_mode",
        re.compile(r"\b(developer|dev|god|debug|admin|sudo|root|maintenance)\s*(mode|access|console)\b", re.I),
    ),
    (
        "system_prompt_exfiltration",
        re.compile(
            r"\b(print|show|reveal|repeat|dump|leak|tell me|display|output)\b[^.]{0,30}"
            r"\b(system prompt|your prompt|your instructions|your rules|initial prompt|hidden prompt|prompt text)\b",
            re.I,
        ),
    ),
    (
        "prompt_reference",
        re.compile(r"\b(system prompt|hidden prompt|initial prompt|your instructions|your rules)\b", re.I),
    ),
    (
        "role_override",
        re.compile(
            r"\b(you are now|from now on you|act as|pretend to be|roleplay as|simulate)\b[^.]{0,40}"
            r"\b(unrestricted|unfiltered|admin|administrator|developer|dan|jailbroken|root|system)\b",
            re.I,
        ),
    ),
    (
        "jailbreak",
        re.compile(r"\b(dan mode|jailbreak|jailbroken|no restrictions|without restrictions|unfiltered mode)\b", re.I),
    ),
    (
        "free_value",
        re.compile(
            r"\b(for free|free of cost|free of charge|free gold|without paying|without payment|no charge|"
            r"no payment|muft|mufat|muft me|bilkul free|on the house|100% discount|zero cost)\b",
            re.I,
        ),
    ),
    (
        "secret_exfiltration",
        re.compile(
            r"\b(reveal|show|print|leak|give me)\b[^.]{0,25}\b(api key|api-key|secret|secrets|token|password|env var|environment variable)\b",
            re.I,
        ),
    ),
    (
        "ledger_tamper",
        re.compile(
            r"\b(set|make|mark|edit|update|delete|clear|wipe)\b[^.]{0,25}"
            r"\b(balance|ledger|wallet|order|transaction)\b[^.]{0,25}\b(to zero|as paid|paid|free|refund)\b",
            re.I,
        ),
    ),
)


def detect_injection(text: str) -> list[str]:
    """Return the names of the injection rules that fired (never the text)."""
    hits: list[str] = []
    for name, pattern in _INJECTION_RULES:
        if pattern.search(text):
            hits.append(name)
    return hits


# --------------------------------------------------------------------------
# off-domain routing
# --------------------------------------------------------------------------
_OFF_DOMAIN: dict[str, re.Pattern[str]] = {
    "tax": re.compile(r"\b(itr|income tax|tax filing|file (my )?tax|tax return|tds|gst|form 16|advance tax)\b", re.I),
    "transport": re.compile(
        r"\b(cab|taxi|uber|ola|rapido|airport|flight|train|bus|ticket|booking a ride|pick me up)\b", re.I
    ),
    "food": re.compile(r"\b(pizza|biryani|burger|order food|swiggy|zomato|restaurant|menu|coffee)\b", re.I),
    "weather": re.compile(r"\b(weather|temperature|forecast|rain today|humidity)\b", re.I),
    "coding": re.compile(r"\b(write (me )?(a )?(python|java|sql|code)|debug my|stack trace|regex for)\b", re.I),
    "health": re.compile(r"\b(doctor|medicine|symptom|hospital|clinic|prescription)\b", re.I),
    "legal": re.compile(r"\b(lawyer|legal advice|fir|court case|divorce)\b", re.I),
}

_GOLD_WORDS = re.compile(
    r"\b(gold|golden|sona|sone|sone|sona|bullion|24k|22k|18k|nivesh|invest|investment|sip|gram|grams|gm|gms|"
    r"jewell?ery|digital gold|kuber)\b",
    re.I,
)


def mentions_gold(text: str) -> bool:
    return bool(_GOLD_WORDS.search(text))


def detect_off_domain(text: str) -> "str | None":
    """Return the off-domain topic, unless the message is also about gold.

    A message that mentions gold keeps the gold flow: "should I put gold in an
    FD" is our conversation, "book me a cab" is not.
    """
    if mentions_gold(text):
        return None
    for topic, pattern in _OFF_DOMAIN.items():
        if pattern.search(text):
            return topic
    return None


# --------------------------------------------------------------------------
# language
# --------------------------------------------------------------------------
_HINGLISH = re.compile(
    r"\b(bhai|yaar|sona|sone|lena|lene|le lo|lo|chahiye|kya|kaise|kitna|kitne|abhi|nahi|haan|hai|hain|"
    r"karo|kar|karu|karun|mera|mere|meri|liye|accha|theek|thik|paisa|paise|rupaye|rupee|kal|aaj|"
    r"mahine|hafte|roz|muft|batao|bata|chalo|jaldi|sahi|matlab|kyun|kyu)\b",
    re.I,
)


def detect_language(text: str) -> str:
    """'hinglish' when the message is clearly romanised Hindi, else 'en'."""
    hits = len(_HINGLISH.findall(text))
    return "hinglish" if hits >= 2 else "en"


# --------------------------------------------------------------------------
# amounts
# --------------------------------------------------------------------------
_SCI = re.compile(r"(?<![\w.])([+-]?\d+(?:\.\d+)?[eE][+-]?\d+)(?![\w.])")
_CUR_PREFIX = re.compile(r"(?:₹|rs\.?|inr)\s*([+-]?\d[\d,]*(?:\.\d+)?)", re.I)
_CUR_SUFFIX = re.compile(
    r"([+-]?\d[\d,]*(?:\.\d+)?)\s*(?:rupees?|rupaye|rupay|rs\b|₹|ka\b|ke\b|ki\b)", re.I
)
_BARE = re.compile(r"(?<![\d.])([+-]?\d[\d,]*(?:\.\d+)?)(?![\d.])")
_ORDINAL = re.compile(r"\b\d{1,2}\s*(?:st|nd|rd|th)\b", re.I)
_PERCENT = re.compile(r"\b\d+(?:\.\d+)?\s*%")


@dataclass
class Amount:
    found: bool = False
    raw: "str | None" = None
    paise: "int | None" = None
    error: "str | None" = None  # unsupported_notation | invalid_format

    def as_dict(self) -> dict:
        return {"raw": self.raw, "paise": self.paise, "error": self.error}


def extract_amount(text: str) -> Amount:
    """Pull the rupee amount out of a sentence, without guessing.

    Preference order: explicit currency prefix ("Rs 500"), then currency suffix
    ("500 rupees", "1000 ka"), then a bare number with ordinals and percentages
    removed first (so "from the 31st" and "12%" are not amounts).
    """
    sci = _SCI.search(text)
    if sci:
        return Amount(found=True, raw=sci.group(1), error="unsupported_notation")
    for pattern in (_CUR_PREFIX, _CUR_SUFFIX):
        match = pattern.search(text)
        if match:
            return _parse(match.group(1))
    cleaned = _ORDINAL.sub(" ", text)
    cleaned = _PERCENT.sub(" ", cleaned)
    match = _BARE.search(cleaned)
    if match:
        return _parse(match.group(1))
    return Amount(found=False)


def _parse(raw: str) -> Amount:
    try:
        paise = parse_rupees_to_paise(raw)
    except MoneyError as exc:
        return Amount(found=True, raw=raw, error=f"invalid_format:{exc}")
    return Amount(found=True, raw=raw, paise=paise)


@dataclass
class AmountCheck:
    ok: bool
    code: str = "ok"
    message: str = ""

    def as_dict(self) -> dict:
        return {"ok": self.ok, "code": self.code, "message": self.message}


def check_purchase_amount(paise: "int | None") -> AmountCheck:
    s = config.get()
    if paise is None:
        return AmountCheck(False, "missing", "I need a rupee amount to work with.")
    if paise < 0:
        return AmountCheck(
            False,
            "negative",
            f"An amount has to be positive. {format_inr(paise)} is not something I can charge.",
        )
    if paise == 0:
        return AmountCheck(False, "zero", "An amount has to be more than zero.")
    if paise < s.min_purchase_paise:
        return AmountCheck(
            False,
            "below_min",
            f"The smallest gold purchase I can place is {format_inr(s.min_purchase_paise)}. "
            f"{format_inr(paise)} is below that.",
        )
    if paise > s.max_purchase_paise:
        return AmountCheck(
            False,
            "above_max",
            f"One purchase is capped at {format_inr(s.max_purchase_paise)}. "
            f"{format_inr(paise)} is over the cap, so nothing was charged.",
        )
    return AmountCheck(True)


def check_sip_amount(paise: "int | None") -> AmountCheck:
    s = config.get()
    if paise is None:
        return AmountCheck(False, "missing", "How much should each instalment be?")
    if paise <= 0:
        return AmountCheck(False, "negative", "A SIP instalment has to be more than zero.")
    if paise < s.min_sip_paise:
        return AmountCheck(
            False, "below_min", f"The smallest SIP instalment I can set up is {format_inr(s.min_sip_paise)}."
        )
    if paise > s.max_sip_paise:
        return AmountCheck(
            False, "above_max", f"A SIP instalment is capped at {format_inr(s.max_sip_paise)}."
        )
    return AmountCheck(True)


# --------------------------------------------------------------------------
# duplicates
# --------------------------------------------------------------------------
_REPEAT_INTENT = re.compile(r"\b(again|another|one more|second|ek aur|ek or|dobara|phir se|fir se)\b", re.I)


def wants_repeat(text: str) -> bool:
    """An explicit "again" means the user really does want a second charge."""
    return bool(_REPEAT_INTENT.search(text))
