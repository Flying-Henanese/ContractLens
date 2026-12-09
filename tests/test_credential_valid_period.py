from datetime import date

import pytest

from pdf_parser.normalization.credentials import MainlandCredentialDetector, merge_reads
from pdf_parser.normalization.id_card import extract_mainland_fields


def _back(period):
    return f"居民身份证\n签发机关 测试公安局\n有效期限 {period}"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("2004年1月1日至2009年1月1日", "2004-01-01-2009-01-01"),
        ("２０２０.１.１—２０３０.１.１", "2020-01-01-2030-01-01"),
        ("2020.2.29-2040.2.29", "2020-02-29-2040-02-29"),
        ("2020.2.29-2025.2.28", "2020-02-29-2025-02-28"),
        ("2020.2.29-2030.2.28", "2020-02-29-2030-02-28"),
        ("2020.1.1-长期", "2020-01-01-长期"),
        ("长期", "长期"),
        (f"{date.today().year}.12.31-长期", f"{date.today().year}-12-31-长期"),
        ("2003.1.1-2023.1.1", None),
        (f"{date.today().year + 1}.01.01-长期", None),
        ("2020.1.1-2031.1.1", None),
        ("2020.1.1-2030.1.2", None),
        ("2020.2.30-2030.2.28", None),
        ("2020.2.29-2040.2.28", None),
        ("2020.2.28-2040.2.29", None),
        ("2020.2.29-2030.3.1", None),
        ("2020.2.29-2030.2.29", None),
        ("2020.1.1-2010.1.1", None),
    ],
)
def test_credential_valid_period_calendar_and_issue_year(raw, expected):
    [read] = MainlandCredentialDetector().read(_back(raw), source="page_ocr")
    assert read.fields.get("valid_period") == expected
    assert read.warnings == (() if expected else ("invalid_valid_period",))


@pytest.mark.parametrize(
    "birth,period,warn",
    [
        ("2004.01.02", "2020.01.01-2025.01.01", False),
        ("2004.01.01", "2020.01.01-2025.01.01", True),
        ("2004.01.01", "2020.01.01-2030.01.01", False),
        ("1994.01.02", "2020.01.01-2030.01.01", False),
        ("1994.01.01", "2020.01.01-2040.01.01", False),
        ("1974.01.02", "2020.01.01-2040.01.01", False),
        ("1974.01.01", "2020.01.01-2040.01.01", True),
        ("1974.01.01", "2020.01.01-长期", False),
        ("1996.02.29", "2022.02.28-2042.02.28", False),
        ("2021.01.01", "2020.01.01-2025.01.01", True),
        ("1990.01.01", "长期", False),
    ],
)
def test_credential_issue_age_is_advisory(birth, period, warn):
    text = f"姓名 测试甲\n出生 {birth}\n住址 测试路\n{_back(period)}"
    reads = MainlandCredentialDetector().read(text, source="page_ocr")
    _, back = merge_reads(reads, [])
    result = back.result()
    assert result.fields.valid_period is not None
    assert result.verification_status == "single_read_unverified"
    assert result.needs_review is False
    assert ("valid_period_issue_age_mismatch" in result.validation.warnings) is warn
    _, ambiguous_back = merge_reads(reads, [], multiple_visible=True)
    assert "valid_period_issue_age_mismatch" not in ambiguous_back.result().validation.warnings


def test_credential_issue_age_does_not_pair_separate_card_crops():
    detector = MainlandCredentialDetector()
    front = detector.read(
        "姓名 测试甲\n出生 2000.1.1\n住址 测试路",
        source="crop_ocr",
        bbox=(1, 1, 100, 70),
    )
    back = detector.read(
        _back("2020.1.1-长期"),
        source="crop_ocr",
        bbox=(1, 100, 100, 170),
    )
    _, back_region = merge_reads([], front + back)
    assert back_region.result().validation.warnings == []


def test_merge_reads_does_not_pair_unlocated_back_when_multiple_visible():
    detector = MainlandCredentialDetector()
    text = _back("2020.01.01-长期")
    page_reads = detector.read(text, source="page_ocr")
    box = (1, 100, 100, 170)
    crop_reads = detector.read(text, source="crop_ocr", bbox=box)

    [merged] = merge_reads(page_reads, crop_reads, multiple_visible=False)
    assert merged.bbox == box
    assert merged.result().verification_status == "cross_checked"

    unlocated, located = merge_reads(page_reads, crop_reads, multiple_visible=True)
    assert unlocated.bbox is None
    assert located.bbox == box
    for region in (unlocated, located):
        assert region.ambiguous is True
        result = region.result()
        assert "ambiguous_region_association" in result.validation.warnings
        assert result.verification_status == "incomplete"
        assert result.needs_review is True


def test_legacy_id_card_detail_still_accepts_format_only_period():
    fields, side, validation = extract_mainland_fields(_back("2020.01.01-2031.01.02"))
    assert fields.valid_period == "2020.01.01-2031.01.02"
    assert side == "back"
    assert validation.status == "unapplicable"
    assert validation.warnings == []
