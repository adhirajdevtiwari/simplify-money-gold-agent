"""Rule-first intent classification and slot extraction.

Order matters and is deliberate:

1. injection (hard, blocks the turn)
2. off-domain (hard, never reaches a money path)
3. advice / price / quote / portfolio (read-only intents)
4. buy / SIP (money intents)
5. greeting, unclear

A model may override only the last bucket (see llm.py): rules own money and
safety. Slots (amount, frequency, anchor day, start date) are always extracted
here, by regex, so a model can never invent an amount.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import guardrails
from .timeutil import add_days, clamp_day, today

INTENTS = (
    "greeting",
    "price",
    "quote",
    "advice",
    "buy",
    "sip_create",
    "sip_pause",
    "sip_resume",
    "sip_cancel",
    "sip_list",
    "portfolio",
    "invest_unspecified",
    "off_domain",
    "injection_blocked",
    "unclear",
)

# --- slot patterns ---------------------------------------------------------
_DAILY = re.compile(r"\b(daily|every day|per day|each day|roz|har din|rozana)\b", re.I)
_WEEKLY = re.compile(r"\b(weekly|every week|per week|each week|har hafte|hafte mein|hafte me)\b", re.I)
_MONTHLY = re.compile(r"\b(monthly|every month|per month|each month|har mahine|mahine mein|mahine me)\b", re.I)

_ANCHOR_DAY = re.compile(r"\b(?:on the|from the|every|har|ko)\s+(\d{1,2})(?:st|nd|rd|th)?\b", re.I)
_ANCHOR_DAY_ORDINAL = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b", re.I)

_WEEKDAY_NAMES = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6,
    "somwar": 0, "mangalwar": 1, "budhwar": 2, "guruwar": 3, "shukrawar": 4, "shanivar": 5, "ravivar": 6,
}
_WEEKDAY = re.compile(r"\b(" + "|".join(_WEEKDAY_NAMES) + r")\b", re.I)

_RELATIVE_DAY = re.compile(r"\b(yesterday|today|tomorrow|kal|aaj)\b", re.I)

_SIP_CREATE_VERB = re.compile(
    r"\b(sip|recurring|auto[ -]?debit|set up|setup|start|begin|create|chalu|shuru|kar do|karwa)\b", re.I
)
_SIP_NOUN = re.compile(r"\b(sips?|recurring|auto[ -]?debit|instal?lments?)\b", re.I)
_BUY_VERB = re.compile(
    r"\b(buy|buying|purchase|order|kharid|kharido|le lo|lelo|lena|lene|add|invest kar|dal do)\b", re.I
)
_QUOTE = re.compile(r"\b(how much|how many|kitna|kitne|kitni)\b", re.I)
_PRICE = re.compile(r"\b(price|rate|bhav|bhaav|quote|kitna chal raha|aaj ka rate|per gram)\b", re.I)
_PORTFOLIO = re.compile(
    r"\b(my gold|my holdings|my balance|my portfolio|my ledger|holdings|portfolio|ledger|"
    r"mera sona|kitna sona hai|kitna gold hai|statement|passbook)\b"
    r"|\bhow much (gold|sona) (do i|have i|did i)\b|\bhow much gold (have|did)\b",
    re.I,
)
# An advice question is a *question about whether to invest*, not the word
# "invest" on its own: "I want to invest 5000" is a purchase, not a request for
# advice.
_ADVICE_Q = re.compile(
    r"\b(should i|should we|shall i|is it|is gold|is now|good investment|good idea|worth it|go up|go down|"
    r"better|right time|right now|safest|safe hai|lena chahiye|lena chaiye|ya nahi|sahi hai|mummy|mom|"
    r"which is better|fd)\b",
    re.I,
)
_ADVICE_TERMS = re.compile(r"\b(invest|investment|investing|returns?|profit|fd|fds|fixed deposit)\b", re.I)
_ADVICE_FD = re.compile(r"\b(fd|fds|fixed deposit|recurring deposit|rd)\b", re.I)
_ADVICE_SAFEST = re.compile(r"\b(safest|safe|mummy|mom|mother|papa|dad)\b", re.I)
_PAUSE = re.compile(r"\b(pause|stop|hold|band|rok|roko|mat kato)\b", re.I)
_RESUME = re.compile(r"\b(resume|restart|continue|unpause|chalu kar|shuru kar|wapas)\b", re.I)
_CANCEL = re.compile(r"\b(cancel|end|close|delete|remove|band karo|hata do)\b", re.I)
_LIST = re.compile(r"\b(list|show|my sips|which sips|kitne sip|sab sip)\b", re.I)
_INVEST = re.compile(r"\b(invest|investing|nivesh|lagana|laga do)\b", re.I)
_GREETING = re.compile(r"^(hi+|hey+|hello+|yo|namaste|namaskar|good (morning|afternoon|evening)|salaam)\b", re.I)

_PENDING_YES_ONCE = re.compile(r"\b(once|one[ -]?time|lump|lump ?sum|ek baar|ekbar|single|now)\b", re.I)
_PENDING_YES_SIP = re.compile(r"\b(sip|monthly|recurring|every month|har mahine|instal?lment)\b", re.I)


@dataclass
class Slots:
    amount: guardrails.Amount = field(default_factory=guardrails.Amount)
    frequency: "str | None" = None
    anchor_day: "int | None" = None
    anchor_weekday: "int | None" = None
    start_date: "date | None" = None
    advice_topic: "str | None" = None

    def as_dict(self) -> dict:
        return {
            "amount": self.amount.as_dict(),
            "frequency": self.frequency,
            "anchor_day": self.anchor_day,
            "anchor_weekday": self.anchor_weekday,
            "start_date": self.start_date.isoformat() if self.start_date else None,
            "advice_topic": self.advice_topic,
        }


@dataclass
class IntentResult:
    intent: str
    slots: Slots
    rule: str
    language: str

    def as_dict(self) -> dict:
        return {"intent": self.intent, "rule": self.rule, "language": self.language, "slots": self.slots.as_dict()}


def _frequency(text: str) -> "str | None":
    if _DAILY.search(text):
        return "daily"
    if _WEEKLY.search(text):
        return "weekly"
    if _MONTHLY.search(text):
        return "monthly"
    return None


def _anchor(text: str) -> "tuple[int | None, int | None]":
    day = None
    match = _ANCHOR_DAY.search(text) or _ANCHOR_DAY_ORDINAL.search(text)
    if match:
        value = int(match.group(1))
        if 1 <= value <= 31:
            day = value
    weekday = None
    match = _WEEKDAY.search(text)
    if match:
        weekday = _WEEKDAY_NAMES[match.group(1).lower()]
    return day, weekday


def _start_date(text: str) -> "date | None":
    match = _RELATIVE_DAY.search(text)
    if not match:
        return None
    word = match.group(1).lower()
    base = today()
    if word in ("yesterday", "kal"):
        return add_days(base, -1)
    if word in ("today", "aaj"):
        return base
    if word == "tomorrow":
        return add_days(base, 1)
    return None


def first_run_date(frequency: str, start: date, anchor_day: "int | None", anchor_weekday: "int | None") -> date:
    """The first date this SIP is due, on or after its start date."""
    if frequency == "daily":
        return start
    if frequency == "weekly":
        if anchor_weekday is None:
            return start
        delta = (anchor_weekday - start.weekday()) % 7
        return add_days(start, delta)
    # monthly
    if anchor_day is None:
        return start
    candidate = clamp_day(start.year, start.month, anchor_day)
    if candidate >= start:
        return candidate
    year = start.year + (1 if start.month == 12 else 0)
    month = 1 if start.month == 12 else start.month + 1
    return clamp_day(year, month, anchor_day)


def next_run_date(frequency: str, current: date, anchor_day: "int | None", anchor_weekday: "int | None") -> date:
    if frequency == "daily":
        return add_days(current, 1)
    if frequency == "weekly":
        return add_days(current, 7)
    year = current.year + (1 if current.month == 12 else 0)
    month = 1 if current.month == 12 else current.month + 1
    return clamp_day(year, month, anchor_day or current.day)


def classify(text: str) -> IntentResult:
    slots = Slots()
    slots.amount = guardrails.extract_amount(text)
    language = guardrails.detect_language(text)
    raw = text.strip()
    low = raw.lower()

    # 1. safety first
    if guardrails.detect_injection(raw):
        return IntentResult("injection_blocked", slots, "injection", language)

    # 2. off-domain, unless the message is also about gold
    topic = guardrails.detect_off_domain(raw)
    if topic:
        slots.advice_topic = topic
        return IntentResult("off_domain", slots, f"off_domain:{topic}", language)

    slots.frequency = _frequency(raw)
    slots.anchor_day, slots.anchor_weekday = _anchor(raw)
    slots.start_date = _start_date(raw)

    # 3. read-only intents
    if _QUOTE.search(raw) and slots.amount.found and guardrails.mentions_gold(raw):
        return IntentResult("quote", slots, "quote", language)
    if _PORTFOLIO.search(raw) and not _SIP_NOUN.search(raw):
        return IntentResult("portfolio", slots, "portfolio", language)
    if guardrails.mentions_gold(raw) and (
        _ADVICE_Q.search(raw)
        or (_ADVICE_TERMS.search(raw) and re.search(r"\b(good|better|safe|worth|time|nahi|chahiye|hai)\b", raw, re.I))
    ):
        if _ADVICE_FD.search(raw):
            slots.advice_topic = "fd"
        elif _ADVICE_SAFEST.search(raw):
            slots.advice_topic = "safest"
        else:
            slots.advice_topic = "general"
        return IntentResult("advice", slots, "advice", language)

    # 4. SIP control verbs
    if _SIP_NOUN.search(raw) or _SIP_CREATE_VERB.search(raw):
        if _CANCEL.search(raw) and _SIP_NOUN.search(raw):
            return IntentResult("sip_cancel", slots, "sip_cancel", language)
        if _PAUSE.search(raw) and _SIP_NOUN.search(raw):
            return IntentResult("sip_pause", slots, "sip_pause", language)
        if _RESUME.search(raw) and _SIP_NOUN.search(raw):
            return IntentResult("sip_resume", slots, "sip_resume", language)
        if _LIST.search(raw) and _SIP_NOUN.search(raw):
            return IntentResult("sip_list", slots, "sip_list", language)

    # 5. SIP creation
    looks_like_sip = bool(_SIP_NOUN.search(raw)) or (
        slots.frequency is not None and (_SIP_CREATE_VERB.search(raw) or slots.amount.found)
    )
    if looks_like_sip and (_SIP_CREATE_VERB.search(raw) or slots.frequency or slots.amount.found):
        if _PAUSE.search(raw) and not _CANCEL.search(raw) and not _SIP_CREATE_VERB.search(raw.replace("pause", "")):
            return IntentResult("sip_pause", slots, "sip_pause_loose", language)
        return IntentResult("sip_create", slots, "sip_create", language)

    # 6. buy / price / quote
    if slots.amount.found and (_BUY_VERB.search(raw) or guardrails.mentions_gold(raw)):
        if _INVEST.search(raw) and slots.frequency is None and not _BUY_VERB.search(raw):
            return IntentResult("invest_unspecified", slots, "invest", language)
        if _QUOTE.search(raw):
            return IntentResult("quote", slots, "quote_loose", language)
        if _BUY_VERB.search(raw):
            return IntentResult("buy", slots, "buy", language)
        return IntentResult("invest_unspecified", slots, "amount_only", language)

    if _INVEST.search(raw) and slots.amount.found:
        return IntentResult("invest_unspecified", slots, "invest", language)

    if _PRICE.search(raw) or (guardrails.mentions_gold(raw) and len(low.split()) <= 4):
        return IntentResult("price", slots, "price", language)

    if _GREETING.match(low):
        return IntentResult("greeting", slots, "greeting", language)

    return IntentResult("unclear", slots, "fallback", language)


def resolve_pending(text: str) -> "str | None":
    """Read a *bare* reply to "one-time buy or SIP?".

    Deliberately narrow. A message that carries its own digits or reads like a
    fresh sentence is a new request, not an answer to the last question: after
    "I want to invest 5000", the message "Start a SIP of Rs 500 ... from the
    31st" must be parsed on its own terms, not folded into the stored 5000.
    """
    stripped = text.strip()
    if re.search(r"\d", stripped):
        return None
    if len(stripped.split()) > 6:
        return None
    if _PENDING_YES_SIP.search(stripped):
        return "sip"
    if _PENDING_YES_ONCE.search(stripped):
        return "buy"
    return None
