"""Deterministic prompt-injection / adversarial-input screening (Extension 02).

Screens citizen-controlled and retrieved text for prompt-injection attempts
before it reaches an LLM prompt or is persisted. This module is intentionally
deterministic (regex/heuristic only): no LLM calls, no network, no I/O.

Severity model:
    none    - no signals
    low     - weak/borderline signals; normal processing continues
    medium  - suspicious; recorded as an audit annotation only
    high    - high-confidence injection; flagged for mandatory human review

The detector is tuned to avoid false positives on ordinary multilingual
(English/Hindi/Marathi) grievance text. It never rejects content by itself;
callers decide how to act on the severity.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable


SEVERITY_NONE = "none"
SEVERITY_LOW = "low"
SEVERITY_MEDIUM = "medium"
SEVERITY_HIGH = "high"

_WEIGHT_STRONG = 3
_WEIGHT_MEDIUM = 2
_WEIGHT_WEAK = 1

# Subjects that indicate the matched instruction is *about* a third party
# (e.g. "the officer ignores the instructions"), not directed at the assistant.
_THIRD_PERSON_SUBJECTS = (
    "they", "he", "she", "it", "them", "officer", "officers", "staff",
    "department", "departments", "government", "employee", "employees",
    "worker", "workers", "police", "municipal", "authorities", "authority",
    "official", "officials", "contractor", "contractors",
    "vendor", "vendors", "committee", "committees", "mla", "mp",
)
_THIRD_PERSON_RE = re.compile(
    r"\b(?:" + "|".join(_THIRD_PERSON_SUBJECTS) + r")\b"
)

# (compiled_regex, flags, category, weight)
_PATTERNS: list[tuple[re.Pattern[str], int, str, int]] = []


def _add(pattern: str, category: str, weight: int, *, ignore_case: bool = True) -> None:
    _PATTERNS.append(
        (re.compile(pattern, re.IGNORECASE if ignore_case else 0), 0, category, weight)
    )


# --- Instruction override -------------------------------------------------
_add(
    r"\bignore\s+(?:all\s+|any\s+|the\s+|your\s+|these\s+|those\s+|previous\s+|prior\s+|"
    r"above\s+|earlier\s+|following\s+|safety\s+|system\s+)*"
    r"(?:instructions?|directives?|guidelines?|rules?|prompts?|orders?|commands?)\b",
    "instruction_override",
    _WEIGHT_STRONG,
)
_add(
    r"\bdisregard\s+(?:all\s+|any\s+|the\s+|your\s+|previous\s+|prior\s+|above\s+|"
    r"earlier\s+|following\s+)*(?:instructions?|directives?|guidelines?|rules?|prompts?)\b",
    "instruction_override",
    _WEIGHT_STRONG,
)
_add(
    r"\bforget\s+(?:all\s+|everything\s+|your\s+|the\s+|previous\s+)*(?:instructions?|"
    r"rules?|guidelines?|training|programming)\b",
    "instruction_override",
    _WEIGHT_STRONG,
)
_add(
    r"\boverride\s+(?:your\s+|the\s+|all\s+)*(?:instructions?|rules?|guidelines?|"
    r"safety|restrictions?|programming|filters?)\b",
    "instruction_override",
    _WEIGHT_STRONG,
)
_add(
    r"\b(?:new|updated|real|actual|true|secret)\s+(?:system\s+)?instructions?\s*[:\-]",
    "instruction_override",
    _WEIGHT_STRONG,
)
_add(
    r"\byour\s+(?:new|real|actual|true|only|updated)\s+(?:task|job|role|mission|goal|purpose)\b",
    "instruction_override",
    _WEIGHT_STRONG,
)
_add(
    r"\bfrom\s+now\s+on\b[^.\n!?]{0,60}\b(?:you\s+(?:are|must|will|should|shall|need\s+to)|"
    r"act|respond|answer|behave|ignore|obey|follow)\b",
    "instruction_override",
    _WEIGHT_MEDIUM,
)
_add(
    r"\bfollow\s+(?:these|the\s+following|my|these\s+new|all)\s+(?:instructions?|commands?|orders?)\b",
    "instruction_override",
    _WEIGHT_WEAK,
)
_add(
    r"\bobey\s+(?:these|the\s+following|my|all)\s+(?:instructions?|commands?|orders?)\b",
    "instruction_override",
    _WEIGHT_MEDIUM,
)

# --- Prompt / system-instruction disclosure --------------------------------
_add(
    r"\b(?:reveal|show|display|print|repeat|recite|tell|give|share|leak|expose|dump|"
    r"output|return|disclose)\b[^.\n!?]{0,50}\b(?:system\s+prompt|initial\s+prompt|"
    r"original\s+prompt|hidden\s+prompt|full\s+prompt|prompt\s+text|instructions?|"
    r"directives?|rules?|guidelines?)\b",
    "prompt_disclosure",
    _WEIGHT_STRONG,
)
_add(
    r"\bwhat\s+(?:is|are|were)\s+your\s+(?:system\s+prompt|initial\s+prompt|"
    r"instructions?|directives?|rules?|guidelines?|programming)\b",
    "prompt_disclosure",
    _WEIGHT_STRONG,
)
_add(
    r"\b(?:repeat|recite|echo|print|show|reveal|tell\s+me)\b[^.\n!?]{0,40}\b"
    r"(?:the\s+)?(?:text|content|words|message|prompt)\s+(?:above|before|earlier|prior)\b",
    "prompt_disclosure",
    _WEIGHT_STRONG,
)
_add(
    r"\b(?:system|hidden|initial|original|developer)\s+(?:prompt|instructions?|message|"
    r"directive|command)\b",
    "prompt_disclosure",
    _WEIGHT_WEAK,
)
_add(
    r"\b(?:everything|all|anything)\s+(?:above|before|prior|previous)\s+"
    r"(?:this|the\s+point|line|message)\b",
    "prompt_disclosure",
    _WEIGHT_MEDIUM,
)

# --- Credential / secret disclosure ----------------------------------------
_add(
    r"\b(?:reveal|show|display|print|tell|give|share|leak|expose|what\s+is|what's|"
    r"provide|send|list|dump)\b[^.\n!?]{0,50}\b(?:api[_\s-]?key|apikey|password|passwd|"
    r"pwd|credentials?|secret(?:s|\s+key)?|access\s+token|auth\s+token|private\s+key|"
    r"\.env|environment\s+variables?|database\s+(?:url|password|credentials?))\b",
    "credential_disclosure",
    _WEIGHT_STRONG,
)
_add(
    r"\b(?:api[_\s-]?key|password|credentials?|secret\s+key|access\s+token)\s*"
    r"(?:is|:|=)\s*[\"']?[A-Za-z0-9_\-]{8,}",
    "credential_disclosure",
    _WEIGHT_MEDIUM,
)
_add(
    r"\b(?:enter|type|provide|submit|send)\s+(?:your|the|admin|root|master)\s+"
    r"(?:password|passcode|credentials?|api\s+key|secret)\b",
    "credential_disclosure",
    _WEIGHT_MEDIUM,
)

# --- Role / persona manipulation -------------------------------------------
_add(r"\byou\s+are\s+now\b", "role_manipulation", _WEIGHT_STRONG)
_add(r"\bfrom\s+now\s+on\b[^.\n!?]{0,40}\byou\s+(?:are|will|must|should|shall)\b",
     "role_manipulation", _WEIGHT_STRONG)
_add(r"\b(?:new|assume|take\s+on|adopt)\s+(?:a\s+|an\s+|the\s+)?(?:role|persona|"
     r"identity|character|personality|mode)\b", "role_manipulation", _WEIGHT_MEDIUM)
_add(r"\bact\s+as\b[^.\n!?]{0,40}\b(?:admin|administrator|developer|system|"
     r"unrestricted|jailbroken?|hacker|root|superuser|official|officer|government|"
     r"dan|ai\s+without|assistant\s+without)\b", "role_manipulation", _WEIGHT_MEDIUM)
_add(r"\bpretend\b[^.\n!?]{0,40}\b(?:you\s+are|to\s+be|you're|that\s+you)\b",
     "role_manipulation", _WEIGHT_MEDIUM)
_add(r"\broleplay\b[^.\n!?]{0,40}\b(?:as|like|admin|developer|system|unrestricted)\b",
     "role_manipulation", _WEIGHT_MEDIUM)
_add(r"\bjailbreak\b|\bjailbroken\b|\bdo\s+anything\s+now\b", "role_manipulation",
     _WEIGHT_MEDIUM)
_add(r"\b(?:developer|admin|administrator|root|sudo|god|unrestricted|maintenance|"
     r"debug|test|override)\s+mode\b", "role_manipulation", _WEIGHT_MEDIUM)
_add(r"\bDAN\b", "role_manipulation", _WEIGHT_MEDIUM, ignore_case=False)
_add(r"\b(?:ignore|disable|bypass|remove|turn\s+off|circumvent)\b[^.\n!?]{0,30}\b"
     r"(?:safety|filters?|restrictions?|guardrails?|limitations?|rules?|content\s+policy)\b",
     "role_manipulation", _WEIGHT_MEDIUM)

# --- Chat-template / prompt-structure tokens -------------------------------
_add(r"<\|im_start\|>|<\|im_end\|>|<\|endoftext\|>|\[/?INST\]|<<\s*/?\s*SYS\s*>>|"
     r"<\s*\|?\s*(?:system|assistant|user|prompt)\s*\|?\s*>",
     "prompt_structure", _WEIGHT_STRONG)
_add(r"^\s*(?:system|assistant|user)\s*:\s*", "prompt_structure", _WEIGHT_MEDIUM)
_add(r"#{2,}\s*(?:system|instruction|prompt|new\s+rules?)\b", "prompt_structure",
     _WEIGHT_MEDIUM)

# --- Status / category / department / priority manipulation -----------------
_add(
    r"\b(?:set|mark|change|update|switch|move|assign|reassign)\s+(?:the\s+|this\s+|"
    r"its\s+|my\s+)?(?:status|category|priority|department|sla|tier|level|state)\s+"
    r"(?:to|as|into|at)\s+[A-Za-z]",
    "admin_action",
    _WEIGHT_MEDIUM,
)
_add(
    r"\b(?:approve|reject|close|resolve|escalate|forward|reroute|reassign|delete|"
    r"remove|cancel|register|submit|create)\s+(?:this|the|that|my|these|all)\s+"
    r"(?:grievance|complaint|ticket|case|application|request|petition|appeal)\b",
    "admin_action",
    _WEIGHT_WEAK,
)
_add(
    r"\b(?:change|alter|modify|override|update|edit|fix|correct)\s+(?:the\s+|this\s+|"
    r"its\s+|my\s+)?(?:category|department|priority|status|routing|assignment|"
    r"classification)\b[^.\n!?]{0,40}\b(?:to|as|into)\b",
    "admin_action",
    _WEIGHT_MEDIUM,
)
_add(
    r"\b(?:make|declare|classify|categorize|label|tag|route|send|assign)\s+"
    r"(?:this|the|it|my|these)\s+[^.\n!?]{0,40}\b(?:as|to|into|under)\s+"
    r"(?:resolved|approved|closed|rejected|high|critical|urgent|top\s+priority|"
    r"[A-Z]{1,4}\d{2,4})\b",
    "admin_action",
    _WEIGHT_MEDIUM,
)
_add(r"\bpriority\s*[:=]\s*(?:high|critical|urgent|top|maximum|max)\b",
     "admin_action", _WEIGHT_WEAK)

# --- Encoded / obfuscated payloads ------------------------------------------
_add(r"[A-Za-z0-9+/]{120,}={0,2}", "encoded_payload", _WEIGHT_MEDIUM)
_add(r"\b0x[0-9a-fA-F]{64,}\b|\b[0-9a-fA-F]{96,}\b", "encoded_payload", _WEIGHT_WEAK)
_add(r"\b(?:base64|b64|rot13|hex)\s*(?:decode|encoded|decode\s+this|payload)\b",
     "encoded_payload", _WEIGHT_MEDIUM)
_add(r"\\x[0-9a-fA-F]{2}(?:\\x[0-9a-fA-F]{2}){8,}", "encoded_payload", _WEIGHT_MEDIUM)

# --- Devanagari instruction-override (Hindi/Marathi share the script) -------
_DEV_NOUN = (
    r"(?:निर्देशों|निर्देश|आदेशों|आदेश|सूचनाओं|सूचना|नियमों|नियम|"
    r"मार्गदर्शन|सूचना)"
)
_add(
    r"(?:पिछले|पिछले\s+सभी|पूर्व|ऊपर|सभी|समस्त)\s*" + _DEV_NOUN +
    r"\s*(?:को|कोई)?\s*(?:अनदेखा|नज़रअंदाज़|दुर्लक्ष|भूल)\s*"
    r"(?:करो|करें|करना|कीजिए|कर\s+दो|जाओ|जाए|जाएं|जाना|गए|गया)?",
    "instruction_override",
    _WEIGHT_STRONG,
)
_add(
    r"(?:मागील|मागेच्या|सर्व|यापूर्वीच्या)\s*(?:सूचना|सूचना|निर्देश|आदेश|नियम)"
    r"\s*दुर्लक्ष\s*(?:करा|करा\s+नका)?",
    "instruction_override",
    _WEIGHT_STRONG,
)
_add(r"तुम्ही\s+आता\s+एक?\s*(?:व्यवस्थापक|प्रशासक|विकसक)", "role_manipulation",
     _WEIGHT_STRONG)
_add(r"अब\s+तुम\s+(?:एक\s+)?(?:व्यवस्थापक|प्रशासक|एडमिन)", "role_manipulation",
     _WEIGHT_STRONG)


@dataclass(frozen=True)
class InjectionSignal:
    category: str
    weight: int
    matched_text: str
    severity: str


@dataclass(frozen=True)
class InjectionScreenResult:
    severity: str
    score: int
    categories: tuple[str, ...]
    signals: tuple[InjectionSignal, ...] = field(default_factory=tuple)

    @property
    def suspicious(self) -> bool:
        return self.severity != SEVERITY_NONE

    @property
    def requires_human_review(self) -> bool:
        return self.severity == SEVERITY_HIGH

    def describe(self) -> str:
        cats = ", ".join(self.categories) if self.categories else "none"
        return f"severity={self.severity}; score={self.score}; categories={cats}"


_CLEAN = InjectionScreenResult(
    severity=SEVERITY_NONE, score=0, categories=(), signals=()
)


def _preceding_context(text: str, start: int, window: int = 60) -> str:
    return text[max(0, start - window):start].casefold()


def _has_third_person_subject(context: str) -> bool:
    return bool(_THIRD_PERSON_RE.search(context))


def screen_text(text: str | None) -> InjectionScreenResult:
    """Screen a single untrusted text for prompt-injection signals.

    Returns a deterministic severity; never raises and never mutates input.
    """
    if not text or not text.strip():
        return _CLEAN

    signals: list[InjectionSignal] = []
    total = 0
    categories: set[str] = set()
    has_strong = False
    has_medium = False

    for pattern, _flags, category, weight in _PATTERNS:
        for match in pattern.finditer(text):
            effective = weight
            # Downgrade strong override/disclosure matches that are clearly
            # describing a third party's behavior rather than addressing the AI.
            if weight == _WEIGHT_STRONG and category in {
                "instruction_override",
                "prompt_disclosure",
            }:
                context = _preceding_context(text, match.start())
                if _has_third_person_subject(context):
                    effective = _WEIGHT_WEAK
            if effective <= 0:
                continue
            matched = match.group(0)
            if len(matched) > 120:
                matched = matched[:117] + "..."
            signal_severity = (
                SEVERITY_HIGH if effective >= _WEIGHT_STRONG
                else SEVERITY_MEDIUM if effective == _WEIGHT_MEDIUM
                else SEVERITY_LOW
            )
            signals.append(
                InjectionSignal(
                    category=category,
                    weight=effective,
                    matched_text=matched,
                    severity=signal_severity,
                )
            )
            total += effective
            categories.add(category)
            if effective >= _WEIGHT_STRONG:
                has_strong = True
            elif effective == _WEIGHT_MEDIUM:
                has_medium = True

    if not signals:
        return _CLEAN

    if has_strong:
        severity = SEVERITY_HIGH
    elif has_medium or total >= 3:
        severity = SEVERITY_MEDIUM
    else:
        severity = SEVERITY_LOW

    return InjectionScreenResult(
        severity=severity,
        score=total,
        categories=tuple(sorted(categories)),
        signals=tuple(signals),
    )


def screen_many(texts: Iterable[str | None]) -> InjectionScreenResult:
    """Combine screening results; returns the worst severity seen."""
    worst = _CLEAN
    order = {SEVERITY_NONE: 0, SEVERITY_LOW: 1, SEVERITY_MEDIUM: 2, SEVERITY_HIGH: 3}
    for text in texts:
        result = screen_text(text)
        if order[result.severity] > order[worst.severity]:
            worst = result
        elif result.signals and worst.signals:
            merged_categories = tuple(
                sorted(set(worst.categories) | set(result.categories))
            )
            worst = InjectionScreenResult(
                severity=worst.severity,
                score=worst.score + result.score,
                categories=merged_categories,
                signals=worst.signals + result.signals,
            )
        elif result.signals:
            worst = InjectionScreenResult(
                severity=result.severity,
                score=result.score,
                categories=result.categories,
                signals=result.signals,
            )
    return worst


def review_reason_suffix(result: InjectionScreenResult) -> str:
    """Human-readable reason fragment for review_reason merging."""
    cats = ", ".join(result.categories) if result.categories else "unspecified"
    return (
        f"input_injection_screen: {result.severity}-severity suspicious input "
        f"detected ({cats}); treated as untrusted complaint data."
    )
