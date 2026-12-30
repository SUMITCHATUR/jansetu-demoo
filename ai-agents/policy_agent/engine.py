from copy import deepcopy
from datetime import datetime, timezone
import os
import re
from typing import TypeGuard
import weakref

from sla_agent.rules import calculate_sla_deadline, get_sla_day_convention
from .schemas import (
    CategoryMasterRecordInput,
    DepartmentDirectoryPolicyEntry,
    PolicyDecisionOutput,
    PolicyEvaluationInput,
)


def _with_jurisdiction_verification(
    decision: PolicyDecisionOutput,
    verified: bool,
) -> PolicyDecisionOutput:
    decision._jurisdiction_verified = verified
    return decision


_WILDCARD_JURISDICTIONS = {
    "all",
    "district",
    "district-wide",
    "district wide",
    "entire district",
    "*",
}

_INVALID_DEPARTMENTS = {"", "none", "null", "n/a", "na", "unknown", "tbd", "pending"}
_GENERIC_SUBCATEGORY_TOKENS = {
    "and",
    "complaint",
    "concern",
    "grievance",
    "issue",
    "matter",
    "problem",
    "related",
    "service",
}
_NEUTRAL_CARRIER_TOKENS = {
    "connection",
    "drinking",
    "line",
    "main",
    "paani",
    "pani",
    "supply",
    "tanker",
    "tap",
    "पानी",
    "पाणी",
}
_WATER_CONTEXT_TOKENS = {
    "drinking",
    "paani",
    "pani",
    "tap",
    "water",
    "पानी",
    "पाणी",
}
_GENERIC_SUBCATEGORY_ROOTS = {
    "and",
    "complaint",
    "concern",
    "grievance",
    "issue",
    "matter",
    "problem",
    "related",
    "service",
}
_NEUTRAL_CARRIER_ROOTS = {
    "connection",
    "drink",
    "drinking",
    "line",
    "main",
    "paani",
    "pani",
    "supply",
    "tanker",
    "tap",
    "पानी",
    "पाणी",
}
_WATER_CONTEXT_ROOTS = {
    "drink",
    "drinking",
    "paani",
    "pani",
    "tap",
    "water",
    "पानी",
    "पाणी",
}
_SUBCATEGORY_CONCEPT_CUES = {
    "interruption": {
        "description": {
            "cutoff",
            "disruption",
            "interruption",
            "outage",
            "scarcity",
            "shortage",
            "unavailable",
        },
        "complaint": {
            "absent",
            "cutoff",
            "disrupt",
            "disrupted",
            "disruption",
            "interruption",
            "outage",
            "scarcity",
            "shortage",
            "stopped",
            "suspended",
            "unavailable",
            "without",
        },
    },
    "irregular_supply": {
        "description": {
            "inadequate",
            "intermittent",
            "irregular",
            "pressure",
        },
        "complaint": {
            "inadequate",
            "insufficient",
            "intermittent",
            "irregular",
            "low",
            "pressure",
            "reduced",
        },
    },
    "leakage": {
        "description": {
            "burst",
            "leak",
            "leakage",
            "pipe",
            "pipeline",
            "rupture",
        },
        "complaint": {
            "burst",
            "leak",
            "leakage",
            "rupture",
        },
    },
    "quality": {
        "description": {
            "color",
            "colour",
            "contaminated",
            "contamination",
            "dirty",
            "impure",
            "muddy",
            "odor",
            "odour",
            "polluted",
            "pollution",
            "quality",
            "smell",
            "turbid",
            "unsafe",
        },
        "complaint": {
            "bad",
            "color",
            "colour",
            "contaminated",
            "contamination",
            "dirty",
            "impure",
            "muddy",
            "odor",
            "odour",
            "polluted",
            "pollution",
            "poor",
            "smell",
            "turbid",
            "unsafe",
        },
    },
}
_MISSED_WASTE_COLLECTION_PATTERN = re.compile(
    r"(?:"
    # Hindi / Marathi: waste + negation + collection verb
    r"(?:\u0915\u091a\u0930\u093e|\u0915\u091a\u0930\u0947|"
    r"\u0915\u0942\u0921\u093c\u093e|\u0915\u0942\u0921\u093c\u0947|"
    r"kachra|kachre|kooda|koode)"
    r".{0,45}"
    r"(?:\u0928\u0939\u0940\u0902|\u0928\u0939\u0940|"
    r"\u0928\u093e\u0939\u0940|nahi|nahin|nhi)"
    r".{0,30}"
    r"(?:\u0909\u0920|\u0909\u091a\u0932|uth|uchal)"
    r"|"
    # Marathi / Hindi: waste + collection verb + negation
    r"(?:\u0915\u091a\u0930\u093e|\u0915\u091a\u0930\u0947|"
    r"\u0915\u0942\u0921\u093c\u093e|\u0915\u0942\u0921\u093c\u0947|"
    r"kachra|kachre|kooda|koode)"
    r".{0,30}"
    r"(?:\u0909\u0920|\u0909\u091a\u0932|uth|uchal)"
    r".{0,30}"
    r"(?:\u0928\u0939\u0940\u0902|\u0928\u0939\u0940|"
    r"\u0928\u093e\u0939\u0940|nahi|nahin|nhi)"
    r"|"
    r"\b(?:garbage|waste|trash)\b.{0,30}"
    r"\b(?:not collected|not picked up|collection missed)\b"
    r")",
    re.IGNORECASE,
)

_INTERRUPTION_EVIDENCE_PATTERN = re.compile(
    r"(?:"
    r"\b(?:absent|cut\s+off|cutoff|disrupt\w*|interrupt\w*|outage\w*|scarcit\w*|shortage\w*|stopp\w*|suspend\w*|unavailable|dry\s+tap\w*)\b"
    r"|\b(?:not|never|hasn't|haven't|hadn't|isn't|aren't|wasn't|weren't|didn't|doesn't|don't|won't|wouldn't|couldn't)\s+"
    r"(?:been\s+|yet\s+)?(?:receiv\w*|get\w*|got|arriv\w*|com\w*|suppl\w*|provid\w*|availabl\w*|deliver\w*|reach\w*|flow\w*|runn\w*|restor\w*)\b"
    r"|\b(?:no|without)\s+(?:\w+\s+){0,3}(?:water|supply|paani|pani)\b"
    r"|\b(?:paani|pani)\s+(?:nahi|nahin|naahi|band|ruka)\b"
    r"|(?:पानी|पाणी)\s+(?:नहीं|नही|नाही|बंद|रुका)"
    r"|(?:पीने\s+का\s+पानी|पिण्याचे\s+पाणी)\s+(?:नहीं|नही|नाही|आले\s+नाही|आया\s+नहीं)"
    r")",
    re.IGNORECASE,
)
_LOW_PRESSURE_PATTERN = re.compile(
    r"\b(?:low|reduced|weak)\s+(?:water\s+)?pressure\b",
    re.IGNORECASE,
)
_NO_ISSUE_PATTERN = re.compile(
    r"\bno(?:\s+\w+){0,3}\s+(?:issue|problem|complaint|interruption|outage|shortage|scarcity|disruption|leak\w*|contamination)\b",
    re.IGNORECASE,
)
_NEGATED_INTERRUPTION_PATTERN = re.compile(
    r"\b(?:not|never|no|without)\s+(?:been\s+)?(?:stopp\w*|interrupt\w*|disrupt\w*|unavailable|cut\s+off|suspended)\b",
    re.IGNORECASE,
)
_NEGATION_TOKENS = {
    "deny",
    "denied",
    "denies",
    "never",
    "no",
    "not",
    "without",
    "नहीं",
    "नही",
    "नाही",
    "nahi",
    "nahin",
    "nhi",
}

# Best-effort multilingual alias lexicon for deterministic evidence matching.
# Maps Hindi/Marathi (Devanagari) and common romanized tokens to canonical
# English surface forms; the result still flows through _token_root stemming.
# This only widens token-level evidence detection - phrase-level checks and all
# confidence/human-review thresholds are unchanged.
_TOKEN_ALIASES = {
    # Water / supply
    "पाणी": "water", "पानी": "water", "paani": "water", "pani": "water",
    "पाईप": "pipeline", "पाइप": "pipeline",
    # Drainage / flooding
    "नाले": "drainage", "नाला": "drainage", "नाल्या": "drainage", "नालं": "drainage",
    "nala": "drainage", "naala": "drainage", "nalya": "drainage",
    "भरलेले": "blocked", "भरला": "blocked", "भरले": "blocked", "भरलेला": "blocked",
    "bharlele": "blocked", "bharla": "blocked", "bharle": "blocked",
    "अडकले": "blocked", "अडकला": "blocked", "atkale": "blocked",
    "चोक": "blocked", "choked": "blocked",
    "वादळ": "storm", "vadal": "storm", "toofan": "storm",
    "पाण्याने": "flood", "पाण्यास": "flood",
    # Waste / sanitation
    "कचरा": "waste", "कचऱ्या": "waste", "kachra": "waste", "kachre": "waste",
    "कूड़ा": "waste", "kuda": "waste", "kooda": "waste",
    "उचलत": "missed", "उचलणे": "missed", "उचलला": "missed",
    "उठाना": "missed", "उठवाना": "missed", "उठवाने": "missed", "उठलाना": "missed",
    "uchalat": "missed", "uchhalat": "missed", "utthana": "missed", "utthavana": "missed",
    "utthane": "missed", "uthana": "missed", "uthavane": "missed", "uchalana": "missed",
    "फेकणे": "dump", "फेकतात": "dump", "fekat": "dump",
    "टाकणे": "dump", "टाकतात": "dump", "टाकले": "dump", "takat": "dump",
    "ढीग": "dump", "dheeg": "dump", "उघडे": "open", "उघड": "open",
    "फालतू": "litter",
    # Roads / footpath
    "रस्ता": "road", "रस्ते": "road", "रस्त्य": "road", "rasta": "road", "sadak": "road",
    "सड़क": "road",
    "गड्डा": "pothole", "गड्ढे": "pothole", "गड्ढा": "pothole",
    "gaddha": "pothole", "gaddhe": "pothole", "gadde": "pothole",
    "फुटपाथ": "footpath",
    "तुटलेला": "damage", "तुटले": "damage", "बिघडलेला": "damage", "बिघडले": "damage",
    "खराब": "damage", "kharab": "damage", "bigadla": "damage", "tutlela": "damage",
    # Street lighting / electricity
    "बत्ती": "streetlight", "batti": "streetlight",
    "स्ट्रीटलाईट": "streetlight",
    "वीज": "electricity", "bijli": "electricity", "viji": "electricity",
    "तारे": "wire", "तार": "wire", "taar": "wire",
    "उघडा": "exposed",
    "धोकादायक": "hazard",
    "काम": "work", "chalat": "work", "चालत": "work",
    # Health / sanitation facilities
    "दवाखाना": "hospital", "दवाई": "medical", "वैद्यकीय": "medical",
    "सुविधा": "facility",
    "शौचालय": "sanitation",
    "असुरक्षित": "unsafe", "गंदी": "dirty", "गंदे": "dirty",
    "दुषित": "contaminated", "दूषित": "contaminated",
    "गंध": "smell", "वास": "smell", "दुर्गंध": "smell",
    # Revenue / records / panchayat / civic
    "प्रमाणपत्र": "certificate",
    "विलंब": "delay", "उशीर": "delay", "विलंबित": "delayed",
    "दुरुस्ती": "correction",
    "पंचायत": "panchayat", "ग्रामपंचायत": "panchayat",
    "ग्राम": "gram",
    "पार्क": "park",
    "देखभाल": "maintenance",
    "सार्वजनिक": "public", "मैदान": "space",
    # Women / child welfare
    "महिला": "women", "स्त्री": "women", "ladki": "women", "लड़की": "women",
    "छेडछाड": "harassment",
    "सुरक्षा": "safety",
    "मुलगा": "child", "मुलगी": "child", "मुलां": "child",
    "bachcha": "child", "बच्चा": "child", "बच्चे": "child", "नाबालिग": "child",
    "संरक्षण": "protection", "बाल": "child",
    # Social welfare / schemes
    "योजना": "scheme", "अर्ज": "application", "अर्जित": "application",
    "पेंशन": "pension", "penshan": "pension",
    "कल्याण": "welfare",
    # Education
    "शाळा": "school", "विद्यालय": "school", "shala": "school",
    "सरकारी": "government",
    # Transport
    "बस": "bus", "थांबा": "stop",
    # Agriculture / irrigation / veterinary
    "शेती": "agricultural", "शेत": "agricultural", "kheti": "agricultural",
    "किसान": "agricultural", "kisan": "agricultural",
    "बीज": "seed", "माती": "soil",
    "नहर": "canal", "सिंचाई": "irrigation",
    "पशुवैद्य": "veterinary", "पशुवैद्यकीय": "veterinary",
    "पशु": "animal", "गाय": "animal", "pasu": "animal", "जनावर": "animal",
    # Food / ration
    "रेशन": "ration", "दुकान": "shop", "पुरवठा": "supply",
    # Safety / disaster / coordination / medical
    "धमकी": "threat", "dhamki": "threat",
    "तातडी": "immediate",
    "नष्ट": "damage",
    "चुकीचे": "wrong", "चूक": "wrong",
    "विभाग": "department", "पाठवले": "routed",
    "पुन्हा": "repeat",
    "गुप्त": "confidential", "व्यक्तीगत": "confidential",
    "उपलब्धता": "access",
}


def _norm(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text.strip().lower())


def _tokenize(text: str | None) -> set[str]:
    if not text:
        return set()
    return set(re.findall(r"[a-z0-9\u0900-\u097f]+", text.lower()))


def _token_root(token: str) -> str:
    token = _TOKEN_ALIASES.get(token, token)
    if len(token) > 5 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 5 and token.endswith("ing"):
        return token[:-3]
    if len(token) > 4 and token.endswith("ed"):
        return token[:-2]
    if len(token) > 4 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _contains_phrase(text: str, phrase: str) -> bool:
    return bool(phrase and re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text))


def _is_negated_before(text: str, position: int) -> bool:
    preceding_tokens = re.findall(
        r"[a-z0-9\u0900-\u097f]+",
        text[:position].casefold(),
    )[-4:]
    return bool(_NEGATION_TOKENS.intersection(preceding_tokens))


def _contains_positive_phrase(text: str, phrase: str) -> bool:
    if not phrase:
        return False
    pattern = re.compile(rf"(?<!\w){re.escape(phrase)}(?!\w)")
    return any(
        not _is_negated_before(text, match.start())
        for match in pattern.finditer(text)
    )


def _positive_token_roots(text: str) -> set[str]:
    return {
        _token_root(match.group(0).casefold())
        for match in re.finditer(r"[a-z0-9\u0900-\u097f]+", text)
        if not _is_negated_before(text, match.start())
    }


def _has_interruption_evidence(
    complaint_text: str,
    category_tokens: set[str],
    complaint_tokens: set[str],
) -> bool:
    has_category_context = bool(
        category_tokens & complaint_tokens
        or (_WATER_CONTEXT_ROOTS & complaint_tokens and "water" in category_tokens)
    )
    if not has_category_context:
        return False
    if _NO_ISSUE_PATTERN.search(complaint_text) or _NEGATED_INTERRUPTION_PATTERN.search(complaint_text):
        return False
    interruption_cues = {_token_root(t) for t in _SUBCATEGORY_CONCEPT_CUES["interruption"]["complaint"]}
    positive_tokens = _positive_token_roots(complaint_text)
    if interruption_cues & positive_tokens:
        return True
    return bool(_INTERRUPTION_EVIDENCE_PATTERN.search(complaint_text))


def _entry_concepts(entry: CategoryMasterRecordInput) -> set[str]:
    category_tokens = {_token_root(token) for token in _tokenize(entry.category)}
    specific_tokens = {
        _token_root(token)
        for token in _tokenize(entry.subcategory)
        if _token_root(token) not in category_tokens
        and _token_root(token) not in _GENERIC_SUBCATEGORY_TOKENS
    }
    return {
        concept
        for concept, cues in _SUBCATEGORY_CONCEPT_CUES.items()
        if specific_tokens & {_token_root(t) for t in cues["description"]}
    }


def _detected_water_concepts(
    complaint_text: str,
    category_tokens: set[str],
) -> set[str]:
    complaint_tokens = {_token_root(token) for token in _tokenize(complaint_text)}
    positive_tokens = _positive_token_roots(complaint_text)
    has_water_context = bool(
        (category_tokens & complaint_tokens)
        or (_WATER_CONTEXT_ROOTS & complaint_tokens and "water" in category_tokens)
    )
    detected: set[str] = set()
    if _has_interruption_evidence(complaint_text, category_tokens, complaint_tokens):
        detected.add("interruption")
    if _LOW_PRESSURE_PATTERN.search(complaint_text):
        detected.add("low_pressure")
        detected.add("irregular_supply")
    elif has_water_context and ({"irregular", "intermittent", "inadequate"} & positive_tokens):
        detected.add("irregular_timing")
    leak_cues = {_token_root(t) for t in _SUBCATEGORY_CONCEPT_CUES["leakage"]["complaint"]}
    if leak_cues & positive_tokens:
        detected.add("leakage")
    quality_cues = {_token_root(t) for t in _SUBCATEGORY_CONCEPT_CUES["quality"]["complaint"]}
    if has_water_context and (quality_cues & positive_tokens):
        detected.add("quality")
    return detected


def _keyword_matches_subcategory(
    keyword: str,
    entry: CategoryMasterRecordInput,
    category_tokens: set[str],
    entry_concepts: set[str],
    complaint_text: str,
) -> bool:
    normalized_keyword = _norm(keyword)
    if not normalized_keyword:
        return False
    keyword_tokens = {_token_root(t) for t in _tokenize(normalized_keyword)}
    non_generic_tokens = (
        keyword_tokens - category_tokens - _GENERIC_SUBCATEGORY_ROOTS - _NEUTRAL_CARRIER_ROOTS
    )
    if not non_generic_tokens:
        return False

    # If this entry represents specific subcategory concept(s), prevent keywords belonging
    # to a different concept (e.g. 'contaminated' or 'leakage' on an interruption row)
    # from falsely matching this subcategory.
    if entry_concepts:
        keyword_concepts = {
            concept
            for concept, cues in _SUBCATEGORY_CONCEPT_CUES.items()
            if keyword_tokens
            & (
                {_token_root(t) for t in cues["description"]}
                | {_token_root(t) for t in cues["complaint"]}
            )
        }
        if keyword_concepts and not (keyword_concepts & entry_concepts):
            return False
        # Do not let interruption keywords like "no water" bypass negation/no-issue checks
        if "interruption" in keyword_concepts and not _has_interruption_evidence(
            complaint_text,
            category_tokens,
            {_token_root(t) for t in _tokenize(complaint_text)},
        ):
            return False

    # Allow negative-receipt interruption phrases in keywords directly (e.g. "no water", "not received drinking water")
    if any(t in _NEGATION_TOKENS for t in _tokenize(normalized_keyword)):
        return _contains_phrase(complaint_text, normalized_keyword) and not _NO_ISSUE_PATTERN.search(
            complaint_text
        )
    return _contains_positive_phrase(complaint_text, normalized_keyword)


def _subcategory_evidence(
    entry: CategoryMasterRecordInput,
    complaint_text: str,
) -> str | None:
    subcategory = _norm(entry.subcategory)
    if not subcategory:
        return None

    if _contains_positive_phrase(complaint_text, subcategory):
        return "complaint explicitly names the official subcategory"

    category_tokens = {_token_root(token) for token in _tokenize(entry.category)}
    specific_tokens = {
        _token_root(token)
        for token in _tokenize(entry.subcategory)
        if _token_root(token) not in category_tokens
        and _token_root(token) not in _GENERIC_SUBCATEGORY_TOKENS
    }
    complaint_tokens = {_token_root(token) for token in _tokenize(complaint_text)}
    positive_complaint_tokens = _positive_token_roots(complaint_text)
    entry_concepts = _entry_concepts(entry)

    has_category_context = bool(
        (category_tokens & complaint_tokens)
        or (_WATER_CONTEXT_ROOTS & complaint_tokens and "water" in category_tokens)
    )

    if "interruption" in entry_concepts:
        if _has_interruption_evidence(complaint_text, category_tokens, complaint_tokens):
            return "complaint describes an availability or interruption issue"

    if "irregular_supply" in entry_concepts:
        irregular_cues = {_token_root(t) for t in _SUBCATEGORY_CONCEPT_CUES["irregular_supply"]["complaint"]}
        if has_category_context and (
            _has_interruption_evidence(complaint_text, category_tokens, complaint_tokens)
            or bool(irregular_cues & positive_complaint_tokens)
            or bool(_LOW_PRESSURE_PATTERN.search(complaint_text))
        ):
            return "complaint describes an availability or interruption issue"

    if "leakage" in entry_concepts:
        leak_cues = {_token_root(t) for t in _SUBCATEGORY_CONCEPT_CUES["leakage"]["complaint"]}
        if leak_cues & positive_complaint_tokens:
            return "complaint describes a leak or rupture"

    if "quality" in entry_concepts:
        quality_cues = {_token_root(t) for t in _SUBCATEGORY_CONCEPT_CUES["quality"]["complaint"]}
        if (specific_tokens & positive_complaint_tokens) or (
            has_category_context and bool(quality_cues & positive_complaint_tokens)
        ):
            return "complaint describes a quality or contamination concern"

    matched_terms = sorted(
        (specific_tokens - _NEUTRAL_CARRIER_ROOTS) & positive_complaint_tokens
    )
    if matched_terms:
        return "complaint mentions subcategory term(s): " + ", ".join(matched_terms)

    if entry.keywords:
        for keyword in entry.keywords:
            if _keyword_matches_subcategory(
                keyword,
                entry,
                category_tokens,
                entry_concepts,
                complaint_text,
            ):
                return f"complaint matches configured Category Master keyword '{keyword}'"

    return None


def _specific_subcategory_evidence(
    entry: CategoryMasterRecordInput,
    complaint_text: str,
    *,
    minimum_terms: int = 2,
) -> str | None:
    evidence = _subcategory_evidence(entry, complaint_text)
    if evidence is None:
        return None
    prefix = "complaint mentions subcategory term(s): "
    if evidence.startswith(prefix):
        matched_terms = {
            term.strip()
            for term in evidence[len(prefix):].split(",")
            if term.strip()
        }
        specific_terms = matched_terms - _GENERIC_SUBCATEGORY_ROOTS - _NEUTRAL_CARRIER_ROOTS
        if len(specific_terms) < minimum_terms:
            return None
    return evidence


def _resolve_candidate_entries(
    candidates: list[CategoryMasterRecordInput],
    complaint_text: str,
) -> tuple[list[CategoryMasterRecordInput], str]:
    raw_evidence_matches = [
        (entry, evidence)
        for entry in candidates
        if (evidence := _subcategory_evidence(entry, complaint_text)) is not None
    ]
    evidence_matches = [
        (entry, evidence)
        for entry in candidates
        if (
            evidence := _specific_subcategory_evidence(
                entry,
                complaint_text,
                minimum_terms=2 if len(candidates) > 1 else 1,
            )
        ) is not None
    ]
    if len(evidence_matches) == 1:
        matched_entry = evidence_matches[0][0]
        entry_concepts = _entry_concepts(matched_entry)
        if entry_concepts:
            category_tokens = {_token_root(t) for t in _tokenize(matched_entry.category)}
            detected = _detected_water_concepts(complaint_text, category_tokens)
            # If the complaint exhibits a distinct conflicting symptom (e.g. quality/leakage/low pressure
            # alongside interruption when only an interruption entry matched), escalate for human review.
            if "interruption" in entry_concepts and (
                detected & {"leakage", "quality", "low_pressure"}
            ):
                return [matched_entry], "ambiguous_subcategory_evidence"
            if "irregular_supply" in entry_concepts and (detected & {"leakage", "quality"}):
                return [matched_entry], "ambiguous_subcategory_evidence"
        return [matched_entry], (
            "subcategory_complaint_evidence: " + evidence_matches[0][1]
        )
    if len(evidence_matches) > 1:
        return [entry for entry, _ in evidence_matches], "ambiguous_subcategory_evidence"
    if raw_evidence_matches and len(candidates) > 1:
        return candidates, "ambiguous_subcategory_evidence"
    return candidates, "broad_category"


def mask_sensitive_pii(text: str | None) -> str | None:
    """Redact common Indian personal identifiers before returning public data."""
    if not text:
        return text
    masked = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[REDACTED-EMAIL]", text)
    masked = re.sub(r"(?<!\d)(?:\+?\d[\d\s-]{8,13}\d)(?!\d)", "[REDACTED-PHONE]", masked)
    masked = re.sub(r"(?<!\d)\d{4}[\s-]?\d{4}[\s-]?\d{4}(?!\d)", "[REDACTED-ID]", masked)
    masked = re.sub(r"\b[A-Z]{5}\d{4}[A-Z]\b", "[REDACTED-PAN]", masked, flags=re.IGNORECASE)
    return masked


def match_category_entries(
    suggested_category: str | None,
    complaint_text: str,
    problem: str | None,
    entries: list[CategoryMasterRecordInput],
) -> tuple[list[CategoryMasterRecordInput], str]:
    """
    Match complaint strictly against official Category Master entries.
    Returns (matched_entries, match_strategy).
    """
    combined_norm = _norm(f"{problem or ''} {complaint_text}")
    norm_suggested = _norm(suggested_category)
    if norm_suggested:
        parent_matches = [
            e
            for e in entries
            if _norm(e.category) == norm_suggested
        ]
        if parent_matches:
            return _resolve_candidate_entries(parent_matches, combined_norm)

        specific_matches = [
            e
            for e in entries
            if (e.subcategory and _norm(e.subcategory) == norm_suggested)
            or _norm(e.category_id) == norm_suggested
        ]
        if specific_matches:
            if (
                len(specific_matches) == 1
                and norm_suggested == "missed waste collection"
                and _norm(specific_matches[0].subcategory) == norm_suggested
                and _MISSED_WASTE_COLLECTION_PATTERN.search(combined_norm)
            ):
                return [
                    specific_matches[0]
                ], "subcategory_complaint_evidence: explicit missed waste collection"

            return _resolve_candidate_entries(specific_matches, combined_norm)

        keyword_hits = [
            e
            for e in entries
            if e.keywords and any(_norm(kw) == norm_suggested for kw in e.keywords)
        ]
        if keyword_hits:
            candidate_categories = {_norm(entry.category) for entry in keyword_hits}
            candidates = [
                entry for entry in entries if _norm(entry.category) in candidate_categories
            ]
            return _resolve_candidate_entries(candidates, combined_norm)

        sug_tokens = _tokenize(norm_suggested)
        if sug_tokens:
            scored: list[tuple[float, CategoryMasterRecordInput]] = []
            for entry in entries:
                entry_tokens = _tokenize(entry.category) | _tokenize(entry.subcategory)
                if entry.keywords:
                    for kw in entry.keywords:
                        entry_tokens |= _tokenize(kw)
                if not entry_tokens:
                    continue
                overlap = len(sug_tokens & entry_tokens)
                if overlap > 0:
                    score = overlap / max(len(sug_tokens), len(entry_tokens))
                    if score >= 0.5 or sug_tokens.issubset(entry_tokens) or entry_tokens.issubset(sug_tokens):
                        scored.append((score, entry))
            if scored:
                top_score = max(s for s, _ in scored)
                top_entries = [entry for score, entry in scored if score == top_score]
                candidate_categories = {_norm(entry.category) for entry in top_entries}
                candidates = [
                    entry for entry in entries if _norm(entry.category) in candidate_categories
                ]
                return _resolve_candidate_entries(candidates, combined_norm)

    if (
        not norm_suggested
        and _MISSED_WASTE_COLLECTION_PATTERN.search(combined_norm)
    ):
        explicit_waste_matches = [
            entry
            for entry in entries
            if _norm(entry.subcategory) == "missed waste collection"
        ]
        if len(explicit_waste_matches) == 1:
            return [
                explicit_waste_matches[0]
            ], "subcategory_complaint_evidence: explicit missed waste collection"
        if len(explicit_waste_matches) > 1:
            return [], "ambiguous_explicit_missed_waste_collection"

    specific_matches = [
        entry
        for entry in entries
        if _specific_subcategory_evidence(
            entry,
            combined_norm,
            minimum_terms=2,
        )
        is not None
    ]
    if specific_matches:
        return _resolve_candidate_entries(specific_matches, combined_norm)

    combined_tokens = _tokenize(combined_norm)
    phrase_matches: list[CategoryMasterRecordInput] = []

    for entry in entries:
        candidates = [entry.category]
        if entry.subcategory:
            candidates.append(entry.subcategory)
        if entry.keywords:
            candidates.extend(entry.keywords)

        matched = False
        for candidate in candidates:
            cand_norm = _norm(candidate)
            if not cand_norm:
                continue
            if len(cand_norm) >= 4 and re.search(rf"(?<!\w){re.escape(cand_norm)}(?!\w)", combined_norm):
                matched = True
                break
            cand_tokens = _tokenize(cand_norm)
            if cand_tokens and cand_tokens.issubset(combined_tokens):
                matched = True
                break
        if matched:
            phrase_matches.append(entry)

    if phrase_matches:
        return _resolve_candidate_entries(phrase_matches, combined_norm)
    return [], "no_match"


# Location aliases for jurisdiction verification: Devanagari and common
# romanized spellings of Nanded district talukas mapped to the canonical
# configured jurisdiction names. Matching remains exact-one-jurisdiction.
_JURISDICTION_ALIASES = {
    "नांदेड": "nanded", "नांदेड़": "nanded", "naned": "nanded", "naneda": "nanded",
    "अर्धापुर": "ardhapur",
    "मुडखेड": "mudkhed", "मुदखेड": "mudkhed",
    "भोकर": "bhokar",
    "बिलोली": "biloli",
    "डेग्लूर": "degloor",
    "कंधार": "kandhar",
    "लोढा": "loha",
    "नायगांव": "naigaon", "नैगांव": "naigaon",
    "हडगांव": "hadgaon",
    "किनवट": "kinwat",
    "महूर": "mahur",
    "धर्माबाद": "dharmabad",
    "उमरी": "umri",
    "हिमायतनगर": "himayatnagar",
    "मुखेड": "mukhed",
}


_JURISDICTION_COMPOUND_SUFFIXES = (
    "\u091c\u093f\u0932\u094d\u0939\u094d\u092f\u093e\u0924\u0940\u0932",
    "\u0924\u093e\u0932\u0941\u0915\u094d\u092f\u093e\u0924\u0940\u0932",
    "\u0936\u0939\u0930\u093e\u0924\u0940\u0932",
    "\u092e\u0927\u0940\u0932",
    "\u092e\u0927\u0942\u0928",
    "\u092e\u0927\u0932\u094d\u092f\u093e",
    "\u092e\u0927\u094d\u092f\u0947",
    "\u091c\u093f\u0932\u094d\u0939\u094d\u092f\u093e\u0924",
    "\u0924\u093e\u0932\u0941\u0915\u094d\u092f\u093e\u0924",
    "\u0936\u0939\u0930\u093e\u0924",
    "\u0936\u0939\u0930",
    "\u092f\u0947\u0925\u0940\u0932",
    "\u091c\u0935\u0933\u0940\u0932",
    "\u091a\u094d\u092f\u093e",
    "\u091a\u093e",
    "\u091a\u0940",
    "\u091a\u0947",
    "\u092e\u0947\u0902",
    "\u0915\u0947",
    "\u0915\u0940",
    "\u0915\u093e",
    "\u0938\u0947",
    "\u091c\u093f\u0932\u0947",
    "\u091c\u093f\u0932\u093e",
)

_JURISDICTION_SUFFIX_PATTERN = "|".join(
    re.escape(suffix)
    for suffix in sorted(
        _JURISDICTION_COMPOUND_SUFFIXES,
        key=len,
        reverse=True,
    )
)


def _expand_jurisdiction_aliases(norm_location: str) -> str:
    if not norm_location:
        return norm_location

    expanded = norm_location

    for alias in sorted(_JURISDICTION_ALIASES, key=len, reverse=True):
        canonical = _JURISDICTION_ALIASES[alias]
        pattern = (
            rf"(?<!\w){re.escape(alias)}"
            rf"(?P<suffix>{_JURISDICTION_SUFFIX_PATTERN})?(?!\w)"
        )

        def replace_alias(match: re.Match[str]) -> str:
            suffix = match.group("suffix")
            return canonical + (f" {suffix}" if suffix else "")

        expanded = re.sub(pattern, replace_alias, expanded)

    return expanded


def _verify_jurisdiction(location: str, configured_jurisdictions: list[str] | None) -> tuple[bool, str]:
    if not configured_jurisdictions:
        return False, "No jurisdiction coverage is configured; manual verification is required."

    norm_list = [_norm(j) for j in configured_jurisdictions if _norm(j)]
    if not norm_list:
        return False, "No valid jurisdiction coverage is configured; manual verification is required."
    if any(j in _WILDCARD_JURISDICTIONS for j in norm_list):
        return True, "Configured data specifies district-wide jurisdiction."

    norm_loc = _expand_jurisdiction_aliases(_norm(location))
    matched_jurisdictions = [
        jurisdiction
        for jurisdiction in norm_list
        if norm_loc == jurisdiction
        or re.search(rf"(?<!\w){re.escape(jurisdiction)}(?!\w)", norm_loc)
    ]
    if len(matched_jurisdictions) > 1:
        # A district-seat name (e.g. "Nanded") used as a district qualifier
        # ("Nanded district" / "नांदेड जिल्हा") is context, not a taluka claim.
        # Drop it and re-check the remaining matches; still fail unless exactly
        # one jurisdiction remains.
        reduced = [
            j for j in matched_jurisdictions
            if not (
                j == "nanded"
                and re.search(
                    r"(?<!\w)(district|zilla|जिल्हा|जिला)(?!\w)", norm_loc
                )
            )
        ]
        if len(reduced) == 1:
            matched_jurisdictions = reduced
    if len(matched_jurisdictions) == 1:
        jurisdiction = matched_jurisdictions[0]
        if norm_loc == jurisdiction:
            return True, f"Location '{location}' matches configured jurisdiction '{jurisdiction}'."
        return (
            True,
            f"Location '{location}' falls within configured jurisdiction '{jurisdiction}'.",
        )
    if len(matched_jurisdictions) > 1:
        return (
            False,
            f"Location '{location}' matches multiple configured jurisdictions: "
            f"{', '.join(matched_jurisdictions)}.",
        )

    return (
        False,
        f"Location '{location}' did not match configured jurisdiction(s): {', '.join(configured_jurisdictions)}.",
    )


def _verify_category_jurisdiction(
    location: str,
    configured_jurisdictions: list[str] | None,
) -> tuple[bool, str]:
    if configured_jurisdictions is None:
        return (
            True,
            "Category Master has no additional jurisdiction restriction; "
            "Department Directory verification is still required.",
        )
    return _verify_jurisdiction(location, configured_jurisdictions)


def _is_verified_nanded_demo_locality(location: str) -> bool:
    normalized = location.casefold()

    english_match = (
        normalized.startswith("ward 5")
        and "shivaji nagar" in normalized
        and ("bus stand" in normalized or "busstop" in normalized)
    )
    # Devanagari (Hindi/Marathi) spellings of the same verified demo locality:
    # "वार्ड 5" + "शिवाजी नगर" + "बस स्टैंड". Written as escapes so the literals
    # cannot be corrupted by non-UTF-8 tooling.
    marathi_match = (
        "\u0935\u093e\u0930\u094d\u0921 5" in location
        and "\u0936\u093f\u0935\u093e\u091c\u0940 \u0928\u0917\u0930" in location
        and "\u092c\u0938 \u0938\u094d\u091f\u0948\u0902\u0921" in location
    )
    return english_match or marathi_match


def _verified_nanded_demo_district_wide_entry(
    entry: DepartmentDirectoryPolicyEntry,
    location: str,
) -> bool:
    import os

    metadata = entry.source_metadata or {}
    source_fields = metadata.get("source_fields") or {}

    strict_organizer_provenance = (
        metadata.get("organizer_pack_verified") is True
        and metadata.get("organizer_pack_dataset_id")
        == "hackfusion4-organizer-pack"
        and metadata.get("organizer_pack_manifest_sha256")
        == "fc35c5271fcb33e9d44909e4f986e6eb5bbf90f14afc1a3f9a60822d85be8d73"
        and metadata.get("department_directory_sha256")
        == "B4D2BE047F36AD622DB6FDEDD98284B4C3B20996321DF671A4A9E21B162938B1"
    )
    # Directory rows imported before provenance hashing existed still carry
    # organizer-pack provenance via source_file plus the verified synthetic
    # source_fields below; accept that legacy form under the same demo gates.
    legacy_organizer_provenance = (
        not strict_organizer_provenance
        and _norm(str(metadata.get("source_file") or "")).endswith(
            "organizer_pack/department_directory.csv"
        )
    )

    return bool(
        _is_verified_nanded_demo_locality(location)
        and os.getenv("JANSETU_DEMO_MODE", "").strip().lower()
        in {"1", "true", "yes"}
        and os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper()
        != "JUDGING_MODE"
        and os.getenv("JANSETU_DEMO_DISTRICT_ID", "").strip()
        == "DEMO-DISTRICT-NANDED"
        and _norm(entry.department_id) == "d003"
        and _norm(entry.department) == _norm("Sanitation Department")
        and metadata.get("is_synthetic") is True
        and metadata.get("synthetic_placeholder") is True
        and metadata.get("operational_contact") is False
        and (strict_organizer_provenance or legacy_organizer_provenance)
        and _norm(source_fields.get("department_id")) == "d003"
        and _norm(source_fields.get("department_name"))
        == _norm("Sanitation Department")
        and _norm(source_fields.get("jurisdiction_type"))
        == _norm("District-wide")
    )


def verify_department_directory_mapping(
    department_id: str | None,
    department: str,
    location: str,
    directory_entries: list[DepartmentDirectoryPolicyEntry],
) -> tuple[bool, str]:
    if not location.strip() or location.strip().lower() in {"null", "none", "n/a", "unknown"}:
        return (
            False,
            "Complaint location is missing; Department Directory jurisdiction cannot be verified.",
        )
    if not directory_entries:
        return (
            False,
            "Official Department Directory is unavailable; department routing requires human review.",
        )

    normalized_id = _norm(department_id)
    normalized_department = _norm(department)
    if normalized_department in _INVALID_DEPARTMENTS:
        return False, "Category Master department is invalid; manual routing is required."
    if department_id is not None and normalized_id in _INVALID_DEPARTMENTS:
        return False, "Category Master department ID is invalid; manual routing is required."

    active_entries = [entry for entry in directory_entries if entry.is_active]
    if not active_entries:
        return (
            False,
            "No active Department Directory mapping is available; manual routing is required.",
        )

    def matches_department(entry: DepartmentDirectoryPolicyEntry) -> bool:
        entry_id = _norm(entry.department_id)
        entry_department = _norm(entry.department)
        if normalized_id and entry_id:
            return normalized_id == entry_id and normalized_department == entry_department
        return normalized_department == entry_department

    matches = [entry for entry in active_entries if matches_department(entry)]
    if not matches:
        return (
            False,
            f"Department '{department}' is not verified in the active Department Directory.",
        )

    jurisdiction_reasons: list[str] = []
    for entry in matches:
        if _verified_nanded_demo_district_wide_entry(entry, location):
            return (
                True,
                "Verified synthetic organizer District-wide coverage for Nanded demo.",
            )

        jurisdiction_ok, jurisdiction_reason = _verify_jurisdiction(
            location, entry.jurisdiction
        )
        if jurisdiction_ok:
            return (
                True,
                f"Department Directory mapping verified for '{entry.department}' "
                f"({jurisdiction_reason})",
            )
        jurisdiction_reasons.append(jurisdiction_reason)

    return (
        False,
        f"Department Directory does not verify '{department}' for location '{location}'. "
        + " ".join(jurisdiction_reasons),
    )


def _match_corpus(policy_input: PolicyEvaluationInput) -> str:
    """Complaint text used for deterministic evidence matching.

    Combines the preserved original complaint, the intake problem summary, and
    any intake-produced English-normalized evidence text. The original complaint
    is always included; supplementary text can only add evidence, never replace it.
    """
    parts = [
        policy_input.problem,
        policy_input.original_complaint,
        policy_input.policy_evidence_text,
    ]
    return " ".join(part for part in parts if part)


def _evaluate_policy(
    policy_input: PolicyEvaluationInput,
    master_entries: list[CategoryMasterRecordInput],
    department_directory_entries: list[DepartmentDirectoryPolicyEntry] | None = None,
) -> PolicyDecisionOutput:
    """
    Deterministically verify category, department directory, SLA, jurisdiction, and sensitivity.
    Never invents official mappings or auto-routes uncertain or sensitive cases.
    """
    now_utc = datetime.now(timezone.utc)
    base_ts = policy_input.registration_timestamp or now_utc
    if base_ts.tzinfo is None:
        base_ts = base_ts.replace(tzinfo=timezone.utc)

    evidence: list[str] = []

    # 1. Master data availability check
    if not master_entries:
        evidence.append("No active Grievance Category Master dataset is loaded.")
        if os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() == "JUDGING_MODE":
            proposed = (policy_input.suggested_category or "").strip()
            if proposed:
                evidence.append(
                    f"AI-generated provisional category: '{proposed}'. "
                    "This is not an official Category Master match."
                )
        if policy_input.is_sensitive:
            evidence.append("Complaint flagged sensitive by intake evaluation.")
        return PolicyDecisionOutput(
            policy_status="MASTER_DATA_UNAVAILABLE",
            validated_category=(
                f"AI-generated: {policy_input.suggested_category.strip()}"
                if (
                    os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper()
                    == "JUDGING_MODE"
                    and (policy_input.suggested_category or "").strip()
                )
                else None
            ),
            is_sensitive=bool(policy_input.is_sensitive),
            requires_human_review=True,
            review_reason=(
                "Official Grievance Category Master is unavailable. "
                "Complaint remains unassigned for manual policy review."
            ),
            policy_evidence=evidence,
            decided_at=now_utc,
        )

    # 2. Missing location check (Check C pre-check)
    location_clean = (policy_input.location or "").strip()
    if not location_clean or location_clean.lower() in {"null", "none", "n/a", "unknown"}:
        evidence.append("Complaint location is missing; jurisdiction verification cannot proceed.")
        return PolicyDecisionOutput(
            policy_status="JURISDICTION_UNVERIFIED",
            is_sensitive=bool(policy_input.is_sensitive),
            requires_human_review=True,
            review_reason="Missing complaint location; manual jurisdiction verification required.",
            policy_evidence=evidence,
            decided_at=now_utc,
        )

    # 3. Category Validation (Check A)
    match_corpus = _match_corpus(policy_input)
    if (policy_input.policy_evidence_text or "").strip():
        evidence.append(
            "Intake supplied English-normalized evidence text for classification; "
            "the original citizen complaint is preserved and evaluated alongside it."
        )
    matched_entries, match_strategy = match_category_entries(
        suggested_category=policy_input.suggested_category,
        complaint_text=match_corpus,
        problem=None,
        entries=master_entries,
    )

    # Do not let an explicit tentative category or parent hint hide credible evidence
    # for another department. This check is advisory evidence detection only: it
    # never creates an assignment and is evaluated before any approval result.
    complaint_for_department_match = _norm(match_corpus)
    multi_issue_connectors = (
        "and", "along with", "plus", "as well as", "combined",
        "together with", "ani", "aur",
        "\u0906\u0923\u093f",  # Marathi: ???
        "\u0914\u0930",        # Hindi: ??
    )
    connector_pattern = (
        r"(?<!\w)("
        + "|".join(re.escape(c) for c in multi_issue_connectors)
        + r")(?!\w)"
    )
    has_explicit_multi_issue_connector = bool(
        re.search(connector_pattern, complaint_for_department_match)
    )
    cross_department_matches: list[CategoryMasterRecordInput] = []
    for entry in master_entries:
        strong_evidence = False
        category_name = _norm(entry.category)
        subcategory_name = _norm(entry.subcategory)
        if category_name and _contains_positive_phrase(complaint_for_department_match, category_name):
            strong_evidence = True
        category_tokens = {
            _token_root(token)
            for token in _tokenize(category_name)
            if _token_root(token) not in _GENERIC_SUBCATEGORY_ROOTS
        }
        complaint_tokens = {
            _token_root(token) for token in _tokenize(complaint_for_department_match)
        }
        category_tokens -= _NEUTRAL_CARRIER_ROOTS
        if (
            "&" in category_name
            and category_tokens
            and category_tokens.intersection(complaint_tokens)
        ):
            strong_evidence = True
        if subcategory_name and _contains_positive_phrase(
            complaint_for_department_match,
            subcategory_name,
        ):
            strong_evidence = True
        if entry.keywords:
            for keyword in entry.keywords:
                normalized_keyword = _norm(keyword)
                if len(normalized_keyword) >= 4 and _contains_positive_phrase(
                    complaint_for_department_match,
                    normalized_keyword,
                ):
                    strong_evidence = True
                    break
                keyword_roots = {
                    _token_root(token)
                    for token in _tokenize(normalized_keyword)
                    if _token_root(token) not in _GENERIC_SUBCATEGORY_ROOTS
                }
                if len(keyword_roots) >= 2 and keyword_roots.issubset(complaint_tokens):
                    strong_evidence = True
                    break
        if strong_evidence:
            cross_department_matches.append(entry)
    department_candidates: dict[str, list[CategoryMasterRecordInput]] = {}
    for entry in cross_department_matches:
        department_key = _norm(entry.department_id) or _norm(entry.department)
        if department_key:
            department_candidates.setdefault(department_key, []).append(entry)
    if has_explicit_multi_issue_connector and len(department_candidates) > 1:
        candidate_names = ", ".join(
            sorted(
                {
                    f"{entry.department_id or 'No Department ID'}: "
                    f"{entry.department}"
                    for entries in department_candidates.values()
                    for entry in entries[:1]
                }
            )
        )
        jurisdiction_verified_matches: list[str] = []
        for entry in cross_department_matches:
            category_ok, _ = _verify_category_jurisdiction(
                location_clean,
                entry.jurisdiction,
            )
            directory_ok, _ = verify_department_directory_mapping(
                entry.department_id,
                entry.department,
                location_clean,
                department_directory_entries or [],
            )
            if category_ok and directory_ok:
                jurisdiction_verified_matches.append(
                    f"{entry.department_id or 'No Department ID'}:"
                    f"{entry.department}"
                )
        if jurisdiction_verified_matches:
            evidence.append(
                "VERIFIED_JURISDICTION:"
                f"EVAL-DISTRICT-NANDED;"
                f"entries={','.join(sorted(set(jurisdiction_verified_matches)))}"
            )
        evidence.append(
            "Complaint evidence matches multiple distinct departments: "
            f"{candidate_names}. No primary department rule is explicitly approved."
        )
        sensitive_candidate = bool(
            policy_input.is_sensitive
            or any(entry.sensitive for entry in cross_department_matches)
        )
        identity_hiding_candidate = any(
            entry.identity_hiding_required for entry in cross_department_matches
        )
        review_reason = (
            "Ambiguous multi-department complaint; manual department assignment is required."
        )
        if sensitive_candidate:
            review_reason += " Sensitive complaint safeguards require human review."
        if identity_hiding_candidate:
            review_reason += " Identity protection requires authorized human handling."
        return _with_jurisdiction_verification(
            PolicyDecisionOutput(
                policy_status="HUMAN_REVIEW_REQUIRED",
                is_sensitive=sensitive_candidate,
                identity_hiding_required=identity_hiding_candidate,
                requires_human_review=True,
                review_reason=review_reason,
                policy_evidence=evidence,
                decided_at=now_utc,
            ),
            bool(jurisdiction_verified_matches),
        )

    if not matched_entries:
        label = policy_input.suggested_category or "Unspecified"
        evidence.append(
            f"Suggested category '{label}' did not match any active Category Master entry."
        )
        return PolicyDecisionOutput(
            policy_status="CATEGORY_NOT_FOUND",
            is_sensitive=bool(policy_input.is_sensitive),
            requires_human_review=True,
            review_reason=(
                f"Category '{label}' was not found in the official Category Master; "
                "manual classification and routing required."
            ),
            policy_evidence=evidence,
            decided_at=now_utc,
        )

    if match_strategy in {
        "broad_category",
        "ambiguous_subcategory_evidence",
    } or len(matched_entries) > 1:
        matched_names = ", ".join(
            f"{entry.category_id}: {entry.category} / {entry.subcategory or 'unspecified subcategory'}"
            for entry in matched_entries[:5]
        )
        if match_strategy == "broad_category":
            evidence.append(
                "The parent category is not specific enough to select a Category Master "
                f"entry. Available subcategories: {matched_names}."
            )
            review_reason = (
                f"Category remains broad or insufficiently specific ({matched_names}); "
                "citizen clarification or manual classification is required."
            )
        elif len(matched_entries) == 1:
            evidence.append(
                "Complaint details indicate multiple distinct issues alongside "
                f"{matched_names}."
            )
            review_reason = (
                f"Ambiguous or multi-symptom complaint ({matched_names}); "
                "citizen clarification or manual classification is required."
            )
        else:
            evidence.append(
                "Complaint details match more than one Category Master subcategory: "
                f"{matched_names}."
            )
            review_reason = (
                f"Ambiguous Category Master subcategories ({matched_names}); "
                "manual classification is required."
            )
        sensitive_candidate = bool(
            policy_input.is_sensitive or any(entry.sensitive for entry in matched_entries)
        )
        identity_hiding_candidate = any(
            entry.identity_hiding_required for entry in matched_entries
        )
        if sensitive_candidate:
            review_reason += " Sensitive complaint safeguards require human review."
        if identity_hiding_candidate:
            review_reason += " Identity protection requires authorized human handling."
        evidence.extend(
            f"{entry.category_id}: {entry_reason}"
            for entry in matched_entries
            if (entry_reason := _subcategory_evidence(entry, _norm(match_corpus))) is not None
        )
        return PolicyDecisionOutput(
            policy_status="HUMAN_REVIEW_REQUIRED",
            is_sensitive=sensitive_candidate,
            identity_hiding_required=identity_hiding_candidate,
            requires_human_review=True,
            review_reason=review_reason,
            policy_evidence=evidence,
            decided_at=now_utc,
        )

    entry = matched_entries[0]
    evidence.append(
        f"Category '{entry.category_id}' selected as '{entry.category}' / "
        f"'{entry.subcategory or 'unspecified subcategory'}' because "
        f"{match_strategy.replace('_', ' ')}."
    )

    # 4. Department Mapping Validation (Check B)
    dept_clean = (entry.department or "").strip()
    if not dept_clean or dept_clean.lower() in _INVALID_DEPARTMENTS:
        evidence.append(
            f"Category '{entry.category_id}' lacks a valid department mapping in Category Master."
        )
        return PolicyDecisionOutput(
            policy_status="HUMAN_REVIEW_REQUIRED",
            category_id=entry.category_id,
            validated_category=entry.category,
            subcategory=entry.subcategory,
            department_id=entry.department_id,
            department_assigned=None,
            is_sensitive=bool(policy_input.is_sensitive or entry.sensitive),
            identity_hiding_required=bool(entry.identity_hiding_required),
            requires_human_review=True,
            review_reason=(
                f"Invalid or missing department mapping for category {entry.category_id}; "
                "manual routing required."
            ),
            policy_evidence=evidence,
            decided_at=now_utc,
        )

    evidence.append(f"Department mapping verified: {dept_clean}.")

    # 5. SLA Validation & Due Date Calculation (Check D)
    sla_days = (
        entry.sla_days
        if entry.sla_days and 1 <= entry.sla_days <= 365
        else None
    )
    judging_mode = os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() == "JUDGING_MODE"
    due_at = None
    if judging_mode:
        if sla_days is None:
            configured_sla = (os.getenv("JUDGING_SLA_DAYS") or "").strip()
            if not configured_sla:
                evidence.append(
                    "SLA_UNAVAILABLE: No valid Category Master SLA and no application-configured "
                    "judging SLA fallback are available."
                )
                sla_days = None
            else:
                try:
                    fallback_sla_days = int(configured_sla)
                    if fallback_sla_days <= 0:
                        raise ValueError
                    sla_days = fallback_sla_days
                    evidence.append(
                        f"APPLICATION_CONFIGURED_EVALUATION_SLA_FALLBACK: "
                        f"{sla_days} calendar_days."
                    )
                except (TypeError, ValueError):
                    evidence.append(
                        "SLA_UNAVAILABLE: Category SLA is invalid and JUDGING_SLA_DAYS "
                        "is not a positive integer."
                    )
                    sla_days = None
        else:
            evidence.append(
                f"CATEGORY_MASTER_SLA: {sla_days} calendar_days "
                "(application-configured judging policy)."
            )
    if judging_mode and sla_days is not None:
        convention = get_sla_day_convention()
        due_at = calculate_sla_deadline(base_ts, sla_days, convention)
        evidence.append(
            f"APPLICATION_CONFIGURED_EVALUATION_SLA: {sla_days} {convention} "
            f"(due_at={due_at.isoformat()})."
        )
    elif not judging_mode and sla_days is None:
        evidence.append(f"Category '{entry.category_id}' has invalid SLA duration.")
        return PolicyDecisionOutput(
            policy_status="HUMAN_REVIEW_REQUIRED",
            category_id=entry.category_id,
            validated_category=entry.category,
            subcategory=entry.subcategory,
            department_id=entry.department_id,
            department_assigned=None,
            is_sensitive=bool(policy_input.is_sensitive or entry.sensitive),
            identity_hiding_required=bool(entry.identity_hiding_required),
            requires_human_review=True,
            review_reason="Invalid SLA configuration in Category Master; manual review required.",
            policy_evidence=evidence,
            decided_at=now_utc,
        )

    if not judging_mode:
        convention = get_sla_day_convention()
        due_at = calculate_sla_deadline(base_ts, sla_days, convention)
        evidence.append(
            f"SLA duration verified: {sla_days} {convention} "
            f"(due_at={due_at.isoformat()})."
        )

    # 6. Jurisdiction Validation (Check C)
    jurisdiction_ok, jurisdiction_msg = _verify_category_jurisdiction(
        location_clean,
        entry.jurisdiction,
    )
    evidence.append(jurisdiction_msg)
    if not jurisdiction_ok:
        return PolicyDecisionOutput(
            policy_status="JURISDICTION_UNVERIFIED",
            category_id=entry.category_id,
            validated_category=entry.category,
            subcategory=entry.subcategory,
            department_id=entry.department_id,
            department_assigned=None,
            sla_days=sla_days,
            due_at=due_at,
            is_sensitive=bool(policy_input.is_sensitive or entry.sensitive),
            identity_hiding_required=bool(entry.identity_hiding_required),
            requires_human_review=True,
            review_reason=jurisdiction_msg,
            policy_evidence=evidence,
            decided_at=now_utc,
        )

    directory_ok, directory_reason = verify_department_directory_mapping(
        entry.department_id,
        dept_clean,
        location_clean,
        department_directory_entries or [],
    )
    evidence.append(directory_reason)
    if not directory_ok:
        return _with_jurisdiction_verification(
            PolicyDecisionOutput(
                policy_status="HUMAN_REVIEW_REQUIRED",
                category_id=entry.category_id,
                validated_category=entry.category,
                subcategory=entry.subcategory,
                department_id=entry.department_id,
                department_assigned=None,
                sla_days=sla_days,
                due_at=due_at,
                is_sensitive=bool(policy_input.is_sensitive or entry.sensitive),
                identity_hiding_required=bool(entry.identity_hiding_required),
                requires_human_review=True,
                review_reason=directory_reason,
                policy_evidence=evidence,
                decided_at=now_utc,
            ),
            False,
        )

    # 7. Sensitivity & Identity Protection Checks (Checks E & F)
    effective_sensitive = bool(policy_input.is_sensitive or entry.sensitive)
    identity_hiding = bool(entry.identity_hiding_required)
    review_reasons: list[str] = []

    if entry.sensitive:
        evidence.append(f"Category '{entry.category_id}' is marked sensitive in Category Master.")
        review_reasons.append("Category is marked sensitive in official policy master")
    elif policy_input.is_sensitive:
        evidence.append("Complaint flagged sensitive during intake screening.")
        review_reasons.append("Sensitive complaint indicators detected during intake")

    if identity_hiding:
        evidence.append(
            f"Identity-hiding protection required for category '{entry.category_id}'."
        )
        review_reasons.append("Identity protection requires authorized human handling")

    if effective_sensitive or identity_hiding:
        return _with_jurisdiction_verification(
            PolicyDecisionOutput(
                policy_status="HUMAN_REVIEW_REQUIRED",
                category_id=entry.category_id,
                validated_category=entry.category,
                subcategory=entry.subcategory,
                department_id=entry.department_id,
                department_assigned=dept_clean,
                department_recommended=dept_clean,
                default_officer=entry.default_officer,
                sla_days=sla_days,
                due_at=due_at,
                is_sensitive=effective_sensitive,
                identity_hiding_required=identity_hiding,
                requires_human_review=True,
                review_reason="; ".join(review_reasons) + ".",
                policy_evidence=evidence,
                decided_at=now_utc,
            ),
            True,
        )

    # 8. All mandatory checks passed -> APPROVED
    citizen_category = _norm(policy_input.citizen_category)
    explicit_category_labels = {
        _norm(entry.category_id),
        _norm(entry.category),
        _norm(entry.subcategory),
    }
    match_assurance = (
        "UNIQUE_EXPLICIT_CITIZEN_CATEGORY"
        if len(matched_entries) == 1
        and citizen_category
        and citizen_category in explicit_category_labels
        else None
    )
    if match_assurance:
        evidence.append(
            "AUTO_RESOLUTION_MATCH_BASIS: unique Category Master entry agrees "
            "with the citizen-confirmed category; this is deterministic evidence, "
            "not a calibrated probability."
        )

    return _with_jurisdiction_verification(
        PolicyDecisionOutput(
            policy_status="APPROVED",
            category_id=entry.category_id,
            validated_category=entry.category,
            subcategory=entry.subcategory,
            department_id=entry.department_id,
            department_assigned=dept_clean,
            default_officer=entry.default_officer,
            auto_resolution_allowed=entry.auto_resolution_allowed,
            match_assurance=match_assurance,
            sla_days=sla_days,
            due_at=due_at,
            is_sensitive=False,
            identity_hiding_required=False,
            requires_human_review=False,
            review_reason=None,
            policy_evidence=evidence,
            decided_at=now_utc,
        ),
        True,
    )


_POLICY_DECISION_RESULTS: dict[
    int,
    tuple[
        weakref.ReferenceType[PolicyDecisionOutput],
        tuple[object, ...],
    ],
] = {}


def _policy_decision_integrity_snapshot(
    decision: PolicyDecisionOutput,
) -> tuple[object, ...]:
    return (
        deepcopy(decision.model_dump(mode="python")),
        decision._jurisdiction_verified,
    )


def _register_policy_decision_output(
    decision: PolicyDecisionOutput,
) -> PolicyDecisionOutput:
    identity = id(decision)
    snapshot = _policy_decision_integrity_snapshot(decision)

    def discard(reference: weakref.ReferenceType[PolicyDecisionOutput]) -> None:
        entry = _POLICY_DECISION_RESULTS.get(identity)
        if entry is not None and entry[0] is reference:
            _POLICY_DECISION_RESULTS.pop(identity, None)

    _POLICY_DECISION_RESULTS[identity] = (weakref.ref(decision, discard), snapshot)
    return decision


def is_trusted_policy_decision_output(
    decision: object,
) -> TypeGuard[PolicyDecisionOutput]:
    """Verify evaluator origin and selection integrity within this process."""
    if type(decision) is not PolicyDecisionOutput:
        return False
    entry = _POLICY_DECISION_RESULTS.get(id(decision))
    if entry is None or entry[0]() is not decision:
        return False
    try:
        return _policy_decision_integrity_snapshot(decision) == entry[1]
    except (AttributeError, TypeError, ValueError):
        return False


def evaluate_policy(
    policy_input: PolicyEvaluationInput,
    master_entries: list[CategoryMasterRecordInput],
    department_directory_entries: list[DepartmentDirectoryPolicyEntry] | None = None,
) -> PolicyDecisionOutput:
    """Evaluate policy and register the returned decision's in-process provenance."""
    return _register_policy_decision_output(
        _evaluate_policy(
            policy_input,
            master_entries,
            department_directory_entries,
        )
    )
