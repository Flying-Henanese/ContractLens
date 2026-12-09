from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from time import perf_counter

import pytest

from pdf_parser.models import ParseResponse, ResultData
from pdf_parser.normalization.id_card import RecognizedIdCard
from pdf_parser.normalization.paddlex import normalize_page

REPO_ROOT = Path(__file__).resolve().parents[1]
HARNESS_LINT_PATH = REPO_ROOT / ".harness" / "scripts" / "harness_lint.py"
VALIDATOR_PATH = REPO_ROOT / ".harness" / "scripts" / "validate_result.py"


def _load_validator():
    spec = importlib.util.spec_from_file_location("harness_validate_result", VALIDATOR_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _valid_payload() -> dict:
    token = "[印章1]"
    return {
        "code": "success",
        "message": "",
        "tips": None,
        "data": {
            "task_id": "",
            "file_url": "",
            "status": 4,
            "message": "",
            "doc_recognize_result": [
                {
                    "page_num": 1,
                    "document_content": token,
                    "image_width": 100,
                    "image_height": 200,
                    "document_details": [
                        {
                            "type": "Seal",
                            "text": "测试章",
                            "position": [],
                            "layout_label": "seal",
                            "layout_mapped_type": "Seal",
                            "layout_score": 0.9,
                            "layout_order": 0,
                            "layout_reading_index": 0,
                            "layout_bbox": [10, 20, 40, 50],
                            "seal_id": "page-1-seal-1",
                            "seal_index": 1,
                            "reference_token": token,
                            "seal_region_bbox": [10, 20, 40, 50],
                            "coordinate_space": "page_pixels_top_left",
                            "texts": [],
                        }
                    ],
                    "content_references": [
                        {
                            "token": token,
                            "target_type": "Seal",
                            "target_id": "page-1-seal-1",
                            "start_offset": 0,
                            "end_offset": len(token),
                        }
                    ],
                    "parse_time": 0.1,
                }
            ],
            "aigc": {
                "Label": "AIGCLabelType.AI_GENERATED",
                "ProcessingTypes": ["ocr"],
            },
        },
    }


def _id_card_payload() -> dict:
    page = normalize_page(
        {"prunedResult": {"width": 300, "height": 300}},
        1,
        perf_counter(),
        id_cards=[
            RecognizedIdCard((5, 10, 180, 95), "id_card", 0.9, "姓名：合成样本"),
            RecognizedIdCard((5, 100, 180, 185), "id_card_offshore", 0.9, "护照号码：SAMPLE"),
        ],
    )
    return ParseResponse(data=ResultData(doc_recognize_result=[page])).model_dump(mode="json")


def test_result_validator_reuses_models_and_accepts_cross_field_invariants():
    validator = _load_validator()
    validator.validate(_valid_payload())


def test_result_validator_accepts_normalized_id_cards():
    _load_validator().validate(_id_card_payload())


def test_result_validator_accepts_page_ocr_when_layout_text_is_empty():
    validator = _load_validator()
    payload = _valid_payload()
    page = payload["data"]["doc_recognize_result"][0]
    page.update(
        document_content="",
        document_details=[],
        content_references=[],
        page_labels=["certificate"],
        page_ocr_contents=[{"type": "text", "source": "ocr", "text": "合成证书"}],
    )

    validator.validate(payload)

    page["page_ocr_contents"] = []
    with pytest.raises(validator.ContractValidationError, match="must be non-empty"):
        validator.validate(payload)


@pytest.mark.parametrize(
    ("labels", "accepted"),
    [
        (["certificate"], True),
        (["id_card"], False),
        (["certificate", "electronic_credential"], False),
    ],
)
def test_result_validator_checks_credential_segment_label(labels, accepted):
    validator = _load_validator()
    payload = _valid_payload()
    page = payload["data"]["doc_recognize_result"][0]
    page.update(
        page_labels=labels,
        page_ocr_contents=[
            {"type": "text", "source": "ocr", "text": "附页\n"},
            {"type": "text", "source": "ocr", "text": "合成证书", "document_type": "certificate"},
        ],
    )

    if accepted:
        validator.validate(payload)
    else:
        with pytest.raises(validator.ContractValidationError, match="document_type"):
            validator.validate(payload)


@pytest.mark.parametrize(
    ("status", "decision", "review_expected"),
    [
        ("single_read_unverified", None, False),
        ("incomplete", None, True),
        ("single_read_unverified", "match", False),
        ("single_read_unverified", "mismatch", True),
        ("single_read_unverified", "unclear", True),
    ],
)
def test_result_validator_enforces_review_for_ocr_and_visual_decisions(
    status, decision, review_expected
):
    validator = _load_validator()
    payload = _valid_payload()
    credential = {
        "credential_type": "mainland_id_card",
        "card_side": "back",
        "source": "crop_ocr",
        "bbox": [5, 10, 80, 60],
        "fields": {"issuing_authority": "测试机构", "valid_period": "2020-01-01-长期"},
        "field_sources": {
            "issuing_authority": [{"source": "crop_ocr"}],
            "valid_period": [{"source": "crop_ocr"}],
        },
        "validation": {"status": "unapplicable"},
        "verification_status": status,
        "needs_review": review_expected,
    }
    if decision is not None:
        credential["field_verifications"] = {
            "valid_period": {"decision": decision, "confidence": 0.97}
        }
    page = payload["data"]["doc_recognize_result"][0]
    page.update(
        page_labels=["id_card"],
        page_ocr_contents=[{"text": "合成证件"}],
        page_credentials=[credential],
    )
    validator.validate(payload)
    credential["needs_review"] = not review_expected
    with pytest.raises(validator.ContractValidationError, match="needs_review"):
        validator.validate(payload)
    if decision is not None:
        credential["needs_review"] = review_expected
        evidence = credential["field_verifications"]
        credential["field_verifications"] = {}
        with pytest.raises(validator.ContractValidationError, match="field_verifications"):
            validator.validate(payload)
        credential["field_verifications"] = evidence
        del credential["bbox"]
        with pytest.raises(validator.ContractValidationError, match="located"):
            validator.validate(payload)


def test_result_validator_requires_single_read_period_for_cross_checked_visual_verification():
    validator = _load_validator()
    payload = _valid_payload()
    bbox = [5, 10, 80, 60]
    page_source = {"source": "page_ocr"}
    crop_source = {"source": "crop_ocr", "bbox": bbox}
    credential = {
        "credential_type": "mainland_id_card",
        "card_side": "back",
        "source": "mixed",
        "bbox": bbox,
        "fields": {"issuing_authority": "测试机构", "valid_period": "2020-01-01-长期"},
        "field_sources": {
            "issuing_authority": [page_source, crop_source],
            "valid_period": [crop_source],
        },
        "validation": {"status": "unapplicable"},
        "verification_status": "cross_checked",
        "field_verifications": {"valid_period": {"decision": "mismatch", "confidence": 0.95}},
        "needs_review": True,
    }
    [page] = payload["data"]["doc_recognize_result"]
    page.update(
        page_labels=["id_card"],
        page_ocr_contents=[{"text": "合成证件"}],
        page_credentials=[credential],
    )
    validator.validate(payload)

    credential["needs_review"] = False
    with pytest.raises(validator.ContractValidationError, match="needs_review"):
        validator.validate(payload)

    credential["needs_review"] = True
    credential["field_sources"]["valid_period"] = [page_source, crop_source]
    with pytest.raises(validator.ContractValidationError, match="field_verifications"):
        validator.validate(payload)


@pytest.mark.parametrize("decision", ["ambiguous", "unlocated", "mismatch"])
def test_result_validator_checks_visual_attribution_and_conflict(decision):
    validator = _load_validator()
    payload = _valid_payload()
    conflict = decision == "mismatch"
    bbox = [5, 10, 80, 60]
    credential = {
        "credential_type": "mainland_id_card",
        "card_side": "back",
        "source": "mixed" if conflict else "page_ocr",
        "fields": {
            "issuing_authority": "测试机构",
            "valid_period": None if conflict else "2020-01-01-长期",
        },
        "field_sources": {"issuing_authority": [{"source": "page_ocr"}]},
        "validation": {"status": "incomplete" if conflict else "unapplicable"},
        "verification_status": "conflict" if conflict else "single_read_unverified",
        "needs_review": decision != "unlocated",
        "field_verifications": {"valid_period": {"decision": decision}},
    }
    if conflict:
        credential["bbox"] = bbox
        credential["conflicts"] = {
            "valid_period": [
                {"value": "2020-01-01-长期", "source": "page_ocr"},
                {"value": "2021-01-01-长期", "source": "crop_ocr", "bbox": bbox},
            ]
        }
        credential["field_verifications"]["valid_period"]["confidence"] = 0.95
    else:
        credential["field_sources"]["valid_period"] = [{"source": "page_ocr"}]
    [page] = payload["data"]["doc_recognize_result"]
    page.update(
        page_labels=["id_card"],
        page_ocr_contents=[{"text": "合成证件"}],
        page_credentials=[credential],
    )
    validator.validate(payload)
    if conflict:
        credential["conflicts"]["valid_period"][1]["source"] = "page_ocr"
    else:
        credential["bbox"] = bbox
    with pytest.raises(validator.ContractValidationError, match="field_verifications"):
        validator.validate(payload)


@pytest.mark.parametrize("token", ["[身份证1]", "[境外证件2]"])
def test_result_validator_rejects_incorrect_offshore_reference_token(token):
    validator = _load_validator()
    payload = _id_card_payload()
    page = payload["data"]["doc_recognize_result"][0]
    detail = page["document_details"][1]
    reference = page["content_references"][1]
    original_token = reference["token"]
    detail["reference_token"] = reference["token"] = token
    detail["text"] = detail["text"].replace(original_token, token)
    page["document_content"] = page["document_content"].replace(original_token, token)
    reference["end_offset"] = reference["start_offset"] + len(token)

    with pytest.raises(
        validator.ContractValidationError, match="match the ID document type and index"
    ):
        validator.validate(payload)


@pytest.mark.parametrize(
    ("duplicate", "message"),
    [(False, "reference every seal and ID document"), (True, "duplicate target")],
)
def test_result_validator_requires_one_reference_per_id_card(duplicate, message):
    validator = _load_validator()
    payload = _id_card_payload()
    references = payload["data"]["doc_recognize_result"][0]["content_references"]
    if duplicate:
        references.append(references[1].copy())
    else:
        references.pop()

    with pytest.raises(validator.ContractValidationError, match=message):
        validator.validate(payload)


def test_result_validator_rejects_invalid_reference_offset():
    validator = _load_validator()
    payload = _valid_payload()
    payload["data"]["doc_recognize_result"][0]["content_references"][0]["end_offset"] = 3

    with pytest.raises(validator.ContractValidationError, match="offsets do not select"):
        validator.validate(payload)


def test_result_validator_rejects_invalid_model_shape():
    validator = _load_validator()
    payload = _valid_payload()
    payload["data"]["doc_recognize_result"][0]["image_width"] = "wide"

    with pytest.raises(validator.ContractValidationError, match="output structure is invalid"):
        validator.validate(payload)


def test_harness_lint_passes_for_repository_structure():
    result = subprocess.run(
        [sys.executable, str(HARNESS_LINT_PATH)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "harness validation passed" in result.stdout


@pytest.mark.parametrize(
    ("opening", "inner", "closing"),
    [
        ("~~~markdown", "```", "~~~"),
        ("````markdown", "```", "`````"),
        ("```markdown", "```text", "```"),
    ],
)
def test_harness_lint_rejects_anchor_to_heading_inside_fence(
    tmp_path: Path, opening: str, inner: str, closing: str
):
    lint_path = tmp_path / HARNESS_LINT_PATH.relative_to(REPO_ROOT)
    lint_path.parent.mkdir(parents=True)
    lint_path.write_bytes(HARNESS_LINT_PATH.read_bytes())
    active_root = tmp_path / ".harness" / "plans" / "active"
    active_root.mkdir(parents=True)
    (active_root / "README.md").write_text("# Active Plans\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(
        f"{opening}\n{inner}\n## Fenced\n{inner}\n{closing}\n\n"
        "## Visible\n\n[valid](#visible) and [invalid](#fenced)\n",
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, str(lint_path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert result.stderr.splitlines() == [
        "harness validation failed: AGENTS.md: broken local anchor '#fenced'"
    ]


def test_result_validator_cli(tmp_path: Path):
    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(_valid_payload(), ensure_ascii=False), encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(VALIDATOR_PATH), str(result_path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "validation passed" in result.stdout


def test_result_validator_checks_credential_conflict_evidence():
    validator = _load_validator()
    payload = _valid_payload()
    page = payload["data"]["doc_recognize_result"][0]
    credential = {
        "credential_type": "mainland_id_card",
        "card_side": "back",
        "source": "mixed",
        "fields": {"valid_period": None},
        "validation": {"status": "incomplete"},
        "verification_status": "conflict",
        "needs_review": True,
        "conflicts": {
            "valid_period": [
                {"source": "page_ocr", "value": "2020-01-01-2030-01-01"},
                {
                    "source": "crop_ocr",
                    "value": "2020-01-01-2031-01-01",
                    "bbox": [10, 20, 60, 50],
                },
            ]
        },
    }
    page.update(page_labels=["id_card"], page_ocr_contents=[], page_credentials=[credential])
    validator.validate(payload)
    credential["conflicts"]["valid_period"][1]["bbox"] = [10, 20, 120, 50]
    with pytest.raises(validator.ContractValidationError, match=r"conflicts\.valid_period\.bbox"):
        validator.validate(payload)
