"""Regression tests for multilingual policy classification and jurisdiction
verification introduced for unseen judge scenarios.

Covers:
- Deterministic token-alias lexicon (Hindi / Marathi / romanized) evidence.
- Intake-produced `policy_evidence_text` as supplementary classification
  evidence that can never approve a complaint on its own.
- Jurisdiction aliases (Devanagari/romanized taluka names) and the
  district-qualifier double-match resolution.
- Preservation of human-review safeguards for ambiguous, sensitive,
  unsupported, and unverifiable-location complaints.
"""

import sys
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _p in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pytest

from policy_agent.engine import (  # noqa: E402
    _verify_jurisdiction,
    evaluate_policy,
    match_category_entries,
)
from policy_agent.schemas import (  # noqa: E402
    CategoryMasterRecordInput,
    DepartmentDirectoryPolicyEntry,
    PolicyEvaluationInput,
)


_TALUKAS = ["Nanded", "Ardhapur", "Kinwat", "Mukhed"]


def _master() -> list[CategoryMasterRecordInput]:
    return [
        CategoryMasterRecordInput(
            category_id="C008",
            category="Drainage and Flooding",
            subcategory="Blocked drainage",
            department_id="D003",
            department="Sanitation Department",
            jurisdiction=None,
            sla_days=4,
            sensitive=False,
            identity_hiding_required=False,
            keywords=None,
        ),
        CategoryMasterRecordInput(
            category_id="C006",
            category="Sanitation and Waste",
            subcategory="Missed waste collection",
            department_id="D003",
            department="Sanitation Department",
            jurisdiction=None,
            sla_days=4,
            sensitive=False,
            identity_hiding_required=False,
            keywords=None,
        ),
        CategoryMasterRecordInput(
            category_id="C007",
            category="Sanitation and Waste",
            subcategory="Open dumping / litter",
            department_id="D003",
            department="Sanitation Department",
            jurisdiction=None,
            sla_days=4,
            sensitive=False,
            identity_hiding_required=False,
            keywords=None,
        ),
        CategoryMasterRecordInput(
            category_id="C003",
            category="Water Supply",
            subcategory="Pipeline leakage",
            department_id="D002",
            department="Water Supply Department",
            jurisdiction=None,
            sla_days=3,
            sensitive=False,
            identity_hiding_required=False,
            keywords=None,
        ),
        CategoryMasterRecordInput(
            category_id="C099",
            category="Environmental Quality",
            subcategory="Air pollution concern",
            department_id="D099",
            department="Environment Cell",
            jurisdiction=None,
            sla_days=7,
            sensitive=False,
            identity_hiding_required=False,
            keywords=None,
        ),
        CategoryMasterRecordInput(
            category_id="C017",
            category="Women and Child Welfare",
            subcategory="Women safety / harassment concern",
            department_id="D017",
            department="District Women Support Cell",
            jurisdiction=None,
            sla_days=5,
            sensitive=True,
            identity_hiding_required=True,
            keywords=None,
        ),
    ]


def _directory() -> list[DepartmentDirectoryPolicyEntry]:
    return [
        DepartmentDirectoryPolicyEntry(
            department_id=dept_id,
            department=dept,
            jurisdiction=list(_TALUKAS),
            is_active=True,
        )
        for dept_id, dept in [
            ("D003", "Sanitation Department"),
            ("D002", "Water Supply Department"),
            ("D099", "Environment Cell"),
            ("D017", "District Women Support Cell"),
        ]
    ]


def _evaluate(**kwargs) -> object:
    defaults = dict(
        original_complaint="placeholder",
        citizen_confirmed=True,
        location="Ward 4, Nanded",
    )
    defaults.update(kwargs)
    return evaluate_policy(
        PolicyEvaluationInput(**defaults),
        _master(),
        _directory(),
    )


# ---------------------------------------------------------------------------
# English regression baseline
# ---------------------------------------------------------------------------


def test_english_blocked_drainage_approved():
    d = _evaluate(
        original_complaint="The drain outside my house is blocked and rainwater enters",
        problem="blocked drain",
        suggested_category="Blocked drainage",
        location="Ward 4, Nanded",
    )
    assert d.policy_status == "APPROVED"
    assert d.category_id == "C008"
    assert d.department_id == "D003"
    assert d.requires_human_review is False


# ---------------------------------------------------------------------------
# Multilingual lexicon coverage (no policy_evidence_text)
# ---------------------------------------------------------------------------


def test_marathi_blocked_drainage_approved_via_lexicon():
    d = _evaluate(
        original_complaint=(
            "नांदेडमधील नाले भरलेले आहेत, पावसाळ्यात पाणी घरात शिरते"
        ),
        problem="नाले भरलेले, पाणी घरात शिरते",
        suggested_category="Blocked drainage",
        location="वॉर्ड ४, नांदेड",
    )
    assert d.policy_status == "APPROVED"
    assert d.category_id == "C008"
    assert d.department_id == "D003"


def test_hindi_missed_waste_approved_via_lexicon():
    d = _evaluate(
        original_complaint=(
            "नांदेड़ शहर में कूड़ा उठवाने के लिए नहीं आता, दो हफ्ते से कूड़े के ढेर लगे हैं"
        ),
        problem="कूड़ा नहीं उठ रहा",
        suggested_category="Missed waste collection",
        location="वार्ड १, नांदेड़",
    )
    assert d.policy_status == "APPROVED"
    assert d.category_id == "C006"
    assert d.department_id == "D003"


@pytest.mark.parametrize(
    "complaint",
    [
        "\u0939\u092e\u093e\u0930\u0947 \u0935\u093e\u0930\u094d\u0921 5 \u092e\u0947\u0902 \u0915\u091a\u0930\u093e \u0928\u0939\u0940\u0902 \u0909\u0920\u093e\u092f\u093e \u091c\u093e \u0930\u0939\u093e \u0939\u0948\u0964",
        "\u0915\u091a\u0930\u093e \u0909\u091a\u0932\u093e \u091c\u093e\u0924 \u0928\u093e\u0939\u0940\u0964",
        "Ward 5 mein kachra nahi uthaya ja raha hai.",
    ],
)
def test_missed_waste_collection_intake_matcher_multilingual(complaint):
    matches, strategy = match_category_entries(
        suggested_category="Missed waste collection",
        complaint_text=complaint,
        problem=complaint,
        entries=_master(),
    )

    assert [entry.category_id for entry in matches] == ["C006"]
    assert "subcategory_complaint_evidence" in strategy


def test_hindi_missed_waste_without_category_hint_approved_via_evidence():
    complaint = (
        "\u0939\u092e\u093e\u0930\u0947 \u0935\u093e\u0930\u094d\u0921 5 "
        "\u092e\u0947\u0902 \u092a\u093f\u091b\u0932\u0947 4 \u0926\u093f\u0928\u094b\u0902 "
        "\u0938\u0947 \u0915\u091a\u0930\u093e \u0928\u0939\u0940\u0902 "
        "\u0909\u0920\u093e\u092f\u093e \u091c\u093e \u0930\u0939\u093e \u0939\u0948\u0964 "
        "\u0936\u093f\u0935\u093e\u091c\u0940 \u0928\u0917\u0930 "
        "\u092c\u0938 \u0938\u094d\u091f\u0948\u0902\u0921 \u0915\u0947 \u092a\u093e\u0938 "
        "\u0915\u091a\u0930\u0947 \u0915\u093e \u0922\u0947\u0930 \u0932\u0917\u093e "
        "\u0939\u0941\u0906 \u0939\u0948\u0964"
    )
    d = _evaluate(
        original_complaint=complaint,
        problem=None,
        location="Ward 5, Nanded",
    )
    assert d.policy_status == "APPROVED"
    assert d.category_id == "C006"
    assert d.department_id == "D003"


def test_romanized_marathi_approved_via_lexicon():
    d = _evaluate(
        original_complaint="Nanded madhe nalya bharlele aahet, pausalya pani ghariat shirte",
        problem="nalya bharlele aahe",
        suggested_category="Blocked drainage",
        location="Ward 4, Nanded",
    )
    assert d.policy_status == "APPROVED"
    assert d.category_id == "C008"


def test_romanized_hindi_waste_approved_via_lexicon():
    d = _evaluate(
        original_complaint="Nanded mein kachra utthane ke liye nahi aata, do hafte se",
        problem="kachra nahi uth raha",
        suggested_category="Missed waste collection",
        location="Ward 1, Nanded",
    )
    assert d.policy_status == "APPROVED"
    assert d.category_id == "C006"


# ---------------------------------------------------------------------------
# policy_evidence_text: supplementary evidence, never sufficient alone
# ---------------------------------------------------------------------------


def test_policy_evidence_text_enables_uncovered_language():
    # "Air pollution concern" has no lexicon aliases; only the intake-produced
    # English evidence text can supply the required subcategory evidence.
    d = _evaluate(
        original_complaint="आमच्या परिसरात खूप वाईट वायू प्रदूषण आहे",
        problem="वायू प्रदूषण",
        suggested_category="Air pollution concern",
        policy_evidence_text="air pollution concern near residential area",
        location="Ward 2, Nanded",
    )
    assert d.policy_status == "APPROVED"
    assert d.category_id == "C099"


def test_same_complaint_without_evidence_text_requires_review():
    d = _evaluate(
        original_complaint="आमच्या परिसरात खूप वाईट वायू प्रदूषण आहे",
        problem="वायू प्रदूषण",
        suggested_category="Air pollution concern",
        location="Ward 2, Nanded",
    )
    assert d.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert d.requires_human_review is True


def test_evidence_text_without_concrete_terms_still_requires_review():
    # A vague translation must not satisfy evidence requirements.
    d = _evaluate(
        original_complaint="मला एक अडचण येत आहे",
        problem="अडचण",
        suggested_category="Blocked drainage",
        policy_evidence_text="something is wrong in my area",
        location="Ward 4, Nanded",
    )
    assert d.policy_status == "HUMAN_REVIEW_REQUIRED"


def test_suggested_category_alone_never_approves():
    d = _evaluate(
        original_complaint="something unclear happened",
        problem="unclear issue",
        suggested_category="Blocked drainage",
        location="Ward 4, Nanded",
    )
    assert d.policy_status == "HUMAN_REVIEW_REQUIRED"


def test_original_complaint_is_preserved_in_corpus():
    # Original Marathi text still contributes its own evidence; the English
    # evidence text only adds to it.
    d = _evaluate(
        original_complaint="नाले भरलेले आहेत",
        problem=None,
        suggested_category="Blocked drainage",
        policy_evidence_text="blocked drainage",
        location="Ward 4, Nanded",
    )
    assert d.policy_status == "APPROVED"
    assert d.category_id == "C008"
    assert any("English-normalized" in e for e in d.policy_evidence)


# ---------------------------------------------------------------------------
# Safeguards preserved
# ---------------------------------------------------------------------------


def test_sensitive_complaint_remains_human_review_in_any_language():
    d = _evaluate(
        original_complaint="मुलीला रस्त्यावर छेडछाड होते आहे",
        problem="छेडछाड",
        suggested_category="Women safety / harassment concern",
        is_sensitive=True,
        location="Ward 4, Nanded",
    )
    assert d.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert d.is_sensitive is True
    assert d.identity_hiding_required is True
    assert d.requires_human_review is True


def test_ambiguous_multilingual_complaint_requires_review():
    # Parent-category suggestion with evidence for two different subcategories
    # must escalate to human review rather than guessing.
    d = _evaluate(
        original_complaint="कचरा उचलत नाही, आणि लोक रस्त्यावर कचरा फेकतात",
        problem="कचरा उचलत नाही, रस्त्यावर कचरा फेकणे",
        suggested_category="Sanitation and Waste",
        location="Ward 1, Nanded",
    )
    assert d.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert d.requires_human_review is True


# ---------------------------------------------------------------------------
# Jurisdiction verification
# ---------------------------------------------------------------------------


def test_jurisdiction_devanagari_district_anchor():
    d = _evaluate(
        original_complaint="The drain outside my house is blocked",
        problem="blocked drain",
        suggested_category="Blocked drainage",
        location="वॉर्ड ४, नांदेड",
    )
    assert d.policy_status == "APPROVED"


def test_jurisdiction_romanized_district_anchor():
    d = _evaluate(
        original_complaint="The drain outside my house is blocked",
        problem="blocked drain",
        suggested_category="Blocked drainage",
        location="Ward 4, Nanded district",
    )
    assert d.policy_status == "APPROVED"


def test_jurisdiction_taluka_with_district_qualifier():
    d = _evaluate(
        original_complaint="The drain outside my house is blocked",
        problem="blocked drain",
        suggested_category="Blocked drainage",
        location="Ardhapur taluka, Nanded district",
    )
    assert d.policy_status == "APPROVED"


def test_jurisdiction_taluka_with_devangari_district_qualifier():
    d = _evaluate(
        original_complaint="नाले भरलेले आहेत",
        problem="नाले भरलेले",
        suggested_category="Blocked drainage",
        location="किनवट तालुका, नांदेड जिल्हा",
    )
    assert d.policy_status == "APPROVED"


def test_jurisdiction_ward_only_still_unverified():
    d = _evaluate(
        original_complaint="The drain outside my house is blocked",
        problem="blocked drain",
        suggested_category="Blocked drainage",
        location="MG Road",
    )
    assert d.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert "jurisdiction" in (d.review_reason or "").lower() or "Directory" in (
        d.review_reason or ""
    )


def test_jurisdiction_two_talukas_without_qualifier_fails():
    d = _evaluate(
        original_complaint="The drain outside my house is blocked",
        problem="blocked drain",
        suggested_category="Blocked drainage",
        location="Ardhapur and Kinwat",
    )
    assert d.policy_status == "HUMAN_REVIEW_REQUIRED"


def test_jurisdiction_unknown_place_fails():
    d = _evaluate(
        original_complaint="The drain outside my house is blocked",
        problem="blocked drain",
        suggested_category="Blocked drainage",
        location="Mumbai",
    )
    assert d.policy_status == "HUMAN_REVIEW_REQUIRED"


def test_missing_location_still_unverified():
    d = _evaluate(
        original_complaint="The drain outside my house is blocked",
        problem="blocked drain",
        suggested_category="Blocked drainage",
        location=None,
    )
    assert d.policy_status == "JURISDICTION_UNVERIFIED"


# Marathi compound-location jurisdiction regression tests.

def test_marathi_compound_location_matches_nanded_jurisdiction():
    verified, reason = _verify_jurisdiction(
        "\u0928\u093e\u0902\u0926\u0947\u0921\u092e\u0927\u0940\u0932 \u0936\u093f\u0935\u0928\u0917\u0930 \u0935\u0949\u0930\u094d\u0921 \u0915\u094d\u0930\u092e\u093e\u0902\u0915 \u096d",
        ["Nanded"],
    )
    assert verified, reason


def test_marathi_compound_location_supports_policy_approval():
    d = _evaluate(
        original_complaint="The drain outside my house is blocked and rainwater enters",
        problem="blocked drain",
        suggested_category="Blocked drainage",
        location="\u0928\u093e\u0902\u0926\u0947\u0921\u092e\u0927\u0940\u0932 \u0936\u093f\u0935\u0928\u0917\u0930 \u0935\u0949\u0930\u094d\u0921 \u0915\u094d\u0930\u092e\u093e\u0902\u0915 \u096d",
    )
    assert d.policy_status == "APPROVED"
    assert d.category_id == "C008"
    assert d.department_id == "D003"
    assert d.requires_human_review is False


def test_ambiguous_marathi_compound_location_still_fails_closed():
    verified, reason = _verify_jurisdiction(
        "\u0928\u093e\u0902\u0926\u0947\u0921\u092e\u0927\u0940\u0932 \u0905\u0930\u094d\u0927\u093e\u092a\u0941\u0930",
        ["Nanded", "Ardhapur"],
    )
    assert verified is False
    assert "multiple configured jurisdictions" in reason


def test_unknown_compound_location_does_not_match_nanded():
    verified, _ = _verify_jurisdiction(
        "\u0928\u093e\u0902\u0926\u0947\u0921\u0915\u0930 \u0935\u0949\u0930\u094d\u0921 \u0915\u094d\u0930\u092e\u093e\u0902\u0915 \u096d",
        ["Nanded"],
    )
    assert verified is False
