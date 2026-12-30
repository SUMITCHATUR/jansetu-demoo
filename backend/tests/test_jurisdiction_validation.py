from jurisdiction_validation import (
    parse_jurisdictions,
    validate_jurisdiction_datasets,
)


def _category(jurisdiction, **overrides):
    row = {
        "category_id": "CAT-1",
        "department_id": "DEPT-1",
        "department": "Public Works",
        "jurisdiction": jurisdiction,
    }
    row.update(overrides)
    return row


def _directory(jurisdiction, **overrides):
    row = {
        "department_id": "DEPT-1",
        "department_name": "Public Works",
        "jurisdiction": jurisdiction,
    }
    row.update(overrides)
    return row


def test_reports_missing_jurisdiction_values():
    report = validate_jurisdiction_datasets(
        [_category(None)],
        [_directory("")],
    )

    assert report["issue_counts"]["missing_jurisdiction"] == 2
    assert report["valid"] is False


def test_reports_category_coverage_not_present_in_department_directory():
    report = validate_jurisdiction_datasets(
        [_category(["Ward 7"])],
        [_directory(["Ward 3"])],
    )

    assert report["issue_counts"]["unmatched_jurisdiction"] == 1
    assert report["valid"] is False


def test_reports_lexically_ambiguous_jurisdiction_labels():
    report = validate_jurisdiction_datasets(
        [_category(["Ward 3", "Ward 3 North"])],
        [_directory(["Ward 3", "Ward 3 North"])],
    )

    assert report["issue_counts"]["ambiguous_jurisdiction"] >= 1
    assert report["valid"] is False


def test_district_wide_coverage_must_be_explicit_in_both_datasets():
    valid = validate_jurisdiction_datasets(
        [_category(["All"])],
        [_directory(["All"])],
    )
    missing_directory_wildcard = validate_jurisdiction_datasets(
        [_category(["All"])],
        [_directory(["Ward 1", "Ward 2"])],
    )
    mixed_category_wildcard = validate_jurisdiction_datasets(
        [_category(["All", "Ward 1"])],
        [_directory(["All"])],
    )

    assert valid["valid"] is True
    assert valid["explicit_district_wide_category_records"] == 1
    assert valid["explicit_district_wide_directory_records"] == 1
    assert missing_directory_wildcard["issue_counts"]["unmatched_jurisdiction"] == 1
    assert mixed_category_wildcard["issue_counts"]["invalid_district_wide"] == 1


def test_district_directory_wildcard_covers_explicit_category_area():
    report = validate_jurisdiction_datasets(
        [_category(["Ward 3"])],
        [_directory(["district-wide"])],
    )

    assert report["valid"] is True


def test_jurisdiction_parser_accepts_json_lists_and_case_insensitive_headers():
    assert parse_jurisdictions(["Ward 2", "Ward 3"]) == ["Ward 2", "Ward 3"]
    assert parse_jurisdictions('["Ward 2", "Ward 3"]') == ["Ward 2", "Ward 3"]

    report = validate_jurisdiction_datasets(
        [
            {
                "CATEGORY_ID": "CAT-1",
                "DEPARTMENT_ID": "DEPT-1",
                "DEPARTMENT": "Public Works",
                "JURISDICTION": ["Ward 2"],
            }
        ],
        [
            {
                "DEPARTMENT_ID": "DEPT-1",
                "DEPARTMENT_NAME": "Public Works",
                "JURISDICTION_MAPPING": ["Ward 2"],
            }
        ],
    )
    assert report["valid"] is True
