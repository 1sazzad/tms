"""Route policy questions and render facts from the local approval service."""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, cast
from unicodedata import category, normalize

from sqlalchemy.orm import Session

from app.repositories.knowledge_approval import FactType
from app.services import knowledge_approval
from app.services.exceptions import ConflictError, ValidationError
from app.services.knowledge_approval import ResolvedFact


Language = Literal["en", "bn"]
PolicyRoute = Literal[
    "answered", "greeting", "unknown_business", "ambiguous", "unrecognized",
    "policy_question", "missing_fact", "conflicting_facts",
]


@dataclass(frozen=True, slots=True)
class PolicyAnswer:
    route: PolicyRoute
    language: Language
    intent: FactType | None = None
    answer: str | None = None
    fact: ResolvedFact | None = None


def _words(value: str) -> str:
    normalized = normalize("NFKC", value).casefold()
    return " ".join("".join(
        character if category(character)[0] in "LNM" else " "
        for character in normalized if character not in "\u200c\u200d"
    ).split())


_RAW_POLICY_PHRASES: dict[FactType, tuple[str, ...]] = {
    "return_window_days": (
        "return policy", "returns policy", "return window", "return period", "days to return",
        "return a product", "return an item", "পণ্য ফেরত", "ফেরত নীতি", "ফেরত দেওয়ার সময়",
        "ফেরত দেওয়ার মেয়াদ", "ফেরতের সময়", "রিটার্ন পলিসি",
    ),
    "delivery_fee_bdt": (
        "delivery fee", "delivery fees", "delivery charge", "delivery charges", "delivery cost",
        "shipping fee", "shipping fees", "shipping charge", "shipping charges",
        "shipping cost", "charge for delivery", "delivery free", "ডেলিভারি চার্জ",
        "ডেলিভারি ফি", "ডেলিভারি খরচ", "সরবরাহ খরচ",
    ),
    "support_hours": (
        "support hours", "customer service hours", "support open", "customer service open",
        "সাপোর্টের সময়", "সাপোর্টের সময়সূচি", "সাপোর্ট সময়", "সাপোর্ট কখন", "সহায়তার সময়",
        "গ্রাহকসেবার সময়", "গ্রাহক সেবার সময়",
    ),
}
_POLICY_PHRASES = {
    intent: tuple(map(_words, phrases)) for intent, phrases in _RAW_POLICY_PHRASES.items()
}
_GREETINGS = frozenset(map(_words, (
    "hello", "hi", "hey", "good morning", "good afternoon", "good evening",
    "হ্যালো", "হাই", "নমস্কার", "আসসালামু আলাইকুম", "শুভ সকাল",
)))
_UNKNOWN_TOPICS = tuple(map(_words, (
    "warranty", "refund", "exchange", "payment", "stock", "order status",
    "ওয়ারেন্টি", "গ্যারান্টি", "মূল্য ফেরত", "রিফান্ড", "বিনিময়", "পেমেন্ট", "স্টক",
)))
_VAGUE_TOPICS = tuple(map(_words, (
    "policy", "delivery", "shipping", "returns", "support", "business hours",
    "নীতি", "ফেরত", "ডেলিভারি", "সাপোর্ট", "সহায়তা",
)))
_META_TOPICS = tuple(map(_words, (
    "translate", "translation", "define", "definition of", "meaning of",
    "example of", "summarize", "অনুবাদ", "সংজ্ঞা", "অর্থ কী",
)))
_QUESTION_STARTS = (
    "what is ", "what are ", "what s ", "how much ", "how many ", "how long ",
    "when is ", "when are ", "when does ", "when do ", "is ", "are ",
    "can you tell me ", "could you tell me ", "can i return ", "do you charge ",
)
_BANGLA_QUESTION_WORDS = tuple(map(_words, ("কত", "কখন", "কী", "কি", "কয়")))
_CLAUSE_BOUNDARY = re.compile(r"(?<=[?!।;])|\.(?=\s|$)|[\r\n]+")
_BANGLA_DIGITS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")

_CLARIFICATION = (
    "Please ask one specific business policy question at a time.",
    "অনুগ্রহ করে একবারে ব্যবসার নীতি সম্পর্কে একটি নির্দিষ্ট প্রশ্ন করুন।",
)
_INSUFFICIENT = (
    "I don't have verified information to answer that business question.",
    "এই ব্যবসায়িক প্রশ্নের উত্তর দেওয়ার মতো যাচাইকৃত তথ্য আমার কাছে নেই।",
)
_CONFLICT = (
    "The verified policy sources disagree. I can't confirm the answer.",
    "যাচাইকৃত নীতির উৎসগুলোতে ভিন্ন তথ্য আছে। আমি উত্তরটি নিশ্চিত করতে পারছি না।",
)


def classify_policy_question(user_text: str, *, language_hint: Language | None = None) -> PolicyAnswer:
    if not isinstance(user_text, str):
        raise ValidationError("Policy question must be text")
    normalized = _words(user_text)
    bangla = language_hint == "bn" or any(
        "\u0980" <= character <= "\u09ff" and category(character).startswith("L")
        for character in normalized
    )
    language: Language = "bn" if bangla else "en"

    if normalized in _GREETINGS:
        return PolicyAnswer("greeting", language)

    intents = [
        intent for intent, phrases in _POLICY_PHRASES.items() if _mentions(normalized, phrases)
    ]
    unknown = _mentions(normalized, _UNKNOWN_TOPICS)
    if not intents:
        if unknown:
            return PolicyAnswer("unknown_business", language, answer=_INSUFFICIENT[bangla])
        if _mentions(normalized, _VAGUE_TOPICS):
            return PolicyAnswer("ambiguous", language, answer=_CLARIFICATION[bangla])
        return PolicyAnswer("unrecognized", language)
    if len(intents) != 1 or unknown:
        return PolicyAnswer("ambiguous", language, answer=_CLARIFICATION[bangla])

    intent = intents[0]
    if _mentions(normalized, _META_TOPICS) or not _asks_about(user_text, _POLICY_PHRASES[intent]):
        return PolicyAnswer("ambiguous", language, answer=_CLARIFICATION[bangla])
    return PolicyAnswer("policy_question", language, intent)


def answer_policy_question(db: Session, user_text: str) -> PolicyAnswer:
    return resolve_policy_answer(db, classify_policy_question(user_text))


def resolve_policy_answer(db: Session, routing: PolicyAnswer) -> PolicyAnswer:
    intent, language = routing.intent, routing.language
    if routing.route != "policy_question" or intent is None:
        return routing
    bangla = language == "bn"
    try:
        fact = knowledge_approval.resolve_fact(db, intent)
    except ConflictError:
        return PolicyAnswer("conflicting_facts", language, intent, _CONFLICT[bangla])
    if fact is None:
        return PolicyAnswer("missing_fact", language, intent, _INSUFFICIENT[bangla])
    return PolicyAnswer("answered", language, intent, _format_answer(fact, bangla), fact)


def _mentions(words: str, phrases: tuple[str, ...]) -> bool:
    bounded = f" {words} "
    return any(f" {phrase} " in bounded for phrase in phrases)


def _asks_about(user_text: str, phrases: tuple[str, ...]) -> bool:
    for clause in _CLAUSE_BOUNDARY.split(normalize("NFKC", user_text)):
        words = _words(clause)
        if not _mentions(words, phrases):
            continue
        if (
            words in phrases
            or words.startswith(_QUESTION_STARTS)
            or _mentions(words, _BANGLA_QUESTION_WORDS)
            or (
                clause.rstrip().endswith("?")
                and any(words.startswith(f"{phrase} ") for phrase in phrases)
            )
        ):
            return True
    return False


def _format_answer(fact: ResolvedFact, bangla: bool) -> str:
    if fact.fact_type == "return_window_days":
        days = cast(int, fact.value)
        if bangla:
            return f"পণ্য ফেরত দেওয়ার সময় {str(days).translate(_BANGLA_DIGITS)} দিন।"
        unit = "day" if days == 1 else "days"
        return f"The return window is {days} {unit}."
    if fact.fact_type == "delivery_fee_bdt":
        fee = format(cast(Decimal, fact.value), "f")
        if bangla:
            return f"ডেলিভারি চার্জ {fee.translate(_BANGLA_DIGITS)} টাকা।"
        return f"The delivery fee is BDT {fee}."

    opens, closes = cast(tuple[int, int], fact.value)
    opening, closing = _clock(opens, bangla), _clock(closes, bangla)
    if bangla:
        next_day = "পরের দিন " if closes < opens else ""
        return f"সাপোর্টের সময় {opening} থেকে {next_day}{closing} পর্যন্ত।"
    next_day = " the following day" if closes < opens else ""
    return f"Support is available from {opening} to {closing}{next_day}."


def _clock(minutes: int, bangla: bool) -> str:
    hour, minute = divmod(minutes, 60)
    time = f"{hour % 12 or 12}:{minute:02d}"
    if bangla:
        period = "পূর্বাহ্ণ" if hour < 12 else "অপরাহ্ণ"
        return f"{time.translate(_BANGLA_DIGITS)} {period}"
    return f"{time} {'AM' if hour < 12 else 'PM'}"
