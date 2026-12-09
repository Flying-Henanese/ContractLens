from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError as PydanticValidationError

from pdf_parser.models import ParseResponse


class ContractValidationError(ValueError):
    """The normalized parser result violates the public output contract."""


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise ContractValidationError(message)


def _validate_bbox(value: Any, width: int, height: int, path: str) -> None:
    if value == []:
        return
    _expect(
        isinstance(value, list) and len(value) == 4,
        f"{path} must be [] or [x0,y0,x1,y1]",
    )
    _expect(all(isinstance(item, (int, float)) for item in value), f"{path} must be numeric")
    x0, y0, x1, y1 = value
    _expect(0 <= x0 <= x1 <= width, f"{path} x coordinates exceed width {width}: {value}")
    _expect(0 <= y0 <= y1 <= height, f"{path} y coordinates exceed height {height}: {value}")


def _validate_positions(value: Any, width: int, height: int, path: str) -> None:
    _expect(isinstance(value, list), f"{path} must be a list")
    for position_index, position in enumerate(value):
        position_path = f"{path}[{position_index}]"
        _expect(isinstance(position, dict), f"{position_path} must be an object")
        points = position.get("points")
        _expect(isinstance(points, list) and points, f"{position_path}.points must be non-empty")
        for point_index, point in enumerate(points):
            point_path = f"{position_path}.points[{point_index}]"
            _expect(isinstance(point, dict), f"{point_path} must be an object")
            x, y = point.get("x"), point.get("y")
            _expect(isinstance(x, (int, float)), f"{point_path}.x must be numeric")
            _expect(isinstance(y, (int, float)), f"{point_path}.y must be numeric")
            _expect(0 <= x <= width and 0 <= y <= height, f"{point_path} is outside the page")


def _validate_credentials(page: dict[str, Any], width: int, height: int, path: str) -> None:
    if "page_credentials" not in page:
        return
    credentials = page["page_credentials"]
    labels = page.get("page_labels")
    _expect(labels is not None, f"{path}.page_credentials requires page OCR")
    _expect(
        bool(credentials) == ("id_card" in labels),
        f"{path}.page_credentials must be non-empty exactly on id_card pages",
    )
    for index, credential in enumerate(credentials):
        item_path = f"{path}.page_credentials[{index}]"
        fields = credential["fields"]
        status = credential["verification_status"]
        conflicts = credential.get("conflicts", {})
        sources = credential["field_sources"]
        verifications = credential.get("field_verifications", {})
        if verifications:
            _expect(
                credential["credential_type"] == "mainland_id_card"
                and credential["card_side"] == "back"
                and verifications.keys() == {"valid_period"},
                f"{item_path}.field_verifications requires a mainland back validity period",
            )
            decision = verifications["valid_period"]["decision"]
            if decision in {"unlocated", "ambiguous"}:
                _expect(
                    "bbox" not in credential
                    and (
                        status == "single_read_unverified"
                        or (decision == "ambiguous" and status == "incomplete")
                    )
                    and credential["source"] == "page_ocr"
                    and bool(fields.get("valid_period")),
                    f"{item_path}.field_verifications requires an unlocated page OCR candidate",
                )
            elif status == "conflict":
                period_conflicts = conflicts.get("valid_period", [])
                located = credential.get("bbox")
                _expect(
                    decision == "mismatch"
                    and located is not None
                    and credential["source"] == "mixed"
                    and conflicts.keys() == {"valid_period"}
                    and len(period_conflicts) == 2
                    and {(item["source"], tuple(item.get("bbox", []))) for item in period_conflicts}
                    == {("page_ocr", ()), ("crop_ocr", tuple(located))},
                    f"{item_path}.field_verifications requires a located validity-period conflict",
                )
            else:
                period_source_kinds = {entry["source"] for entry in sources.get("valid_period", [])}
                _expect(
                    "bbox" in credential
                    and bool(fields.get("valid_period"))
                    and (
                        status == "single_read_unverified"
                        or (status == "cross_checked" and len(period_source_kinds) == 1)
                    ),
                    f"{item_path}.field_verifications requires a located single-read period",
                )
        _expect(
            credential["needs_review"]
            == (
                status in {"incomplete", "conflict"}
                or any(
                    item["decision"] in {"mismatch", "unclear", "ambiguous"}
                    for item in verifications.values()
                )
            ),
            f"{item_path}.needs_review does not match OCR and visual verification",
        )
        _expect(bool(conflicts) == (status == "conflict"), f"{item_path}.conflicts status mismatch")
        _expect(
            {name for name, value in fields.items() if value} == sources.keys(),
            f"{item_path}.field_sources must cover populated fields",
        )
        if credential["source"] == "none":
            _expect(
                len(credentials) == 1
                and credential["credential_type"] == credential["card_side"] == "unknown"
                and status == "incomplete"
                and not sources,
                f"{item_path} must be an unknown credential placeholder",
            )
        if "bbox" in credential:
            _validate_bbox(credential["bbox"], width, height, f"{item_path}.bbox")
        for name, entries in sources.items():
            _expect(bool(entries), f"{item_path}.field_sources.{name} must contain evidence")
            for entry in entries:
                if "bbox" in entry:
                    _validate_bbox(
                        entry["bbox"], width, height, f"{item_path}.field_sources.{name}.bbox"
                    )
        for name, entries in conflicts.items():
            _expect(
                name in fields
                and fields[name] is None
                and len({item["value"] for item in entries}) >= 2,
                f"{item_path}.conflicts.{name} requires a null field and distinct candidates",
            )
            for entry in entries:
                if "bbox" in entry:
                    _validate_bbox(
                        entry["bbox"], width, height, f"{item_path}.conflicts.{name}.bbox"
                    )


def _validate_page(page: Any, page_index: int) -> int:
    path = f"data.doc_recognize_result[{page_index}]"
    _expect(isinstance(page, dict), f"{path} must be an object")

    page_num = page.get("page_num")
    _expect(isinstance(page_num, int) and page_num >= 1, f"{path}.page_num must be positive")
    content = page.get("document_content")
    page_labels = page.get("page_labels")
    page_ocr_contents = page.get("page_ocr_contents")
    _expect(
        (page_labels is None) == (page_ocr_contents is None),
        f"{path}.page_labels and page_ocr_contents must appear together",
    )
    if page_labels is not None:
        _expect(len(set(page_labels)) == len(page_labels), f"{path}.page_labels must be unique")
        _expect(
            not page_ocr_contents or bool(page_labels), f"{path}.page_ocr_contents requires labels"
        )
        if page_ocr_contents:
            _expect(
                all(item["text"] for item in page_ocr_contents)
                and any(item["text"].strip() for item in page_ocr_contents),
                f"{path}.page_ocr_contents must contain text",
            )
            for index, item in enumerate(page_ocr_contents):
                document_type = item.get("document_type")
                _expect(
                    document_type is None
                    or (
                        document_type in page_labels and "electronic_credential" not in page_labels
                    ),
                    f"{path}.page_ocr_contents[{index}].document_type must match page_labels "
                    "without electronic_credential",
                )
    _expect(
        isinstance(content, str) and bool(content.strip() or page_ocr_contents),
        f"{path}.document_content or page_ocr_contents must be non-empty",
    )
    width, height = page.get("image_width"), page.get("image_height")
    _expect(isinstance(width, int) and width > 0, f"{path}.image_width must be positive")
    _expect(isinstance(height, int) and height > 0, f"{path}.image_height must be positive")
    _expect(isinstance(page.get("parse_time"), (int, float)), f"{path}.parse_time must be numeric")
    _validate_credentials(page, width, height, path)

    details = page.get("document_details")
    references = page.get("content_references")
    _expect(isinstance(details, list), f"{path}.document_details must be a list")
    _expect(isinstance(references, list), f"{path}.content_references must be a list")

    reference_targets: dict[str, tuple[str, str]] = {}
    for detail_index, detail in enumerate(details):
        detail_path = f"{path}.document_details[{detail_index}]"
        _expect(isinstance(detail, dict), f"{detail_path} must be an object")
        _validate_bbox(detail.get("layout_bbox"), width, height, f"{detail_path}.layout_bbox")
        _validate_positions(detail.get("position", []), width, height, f"{detail_path}.position")
        detail_type = detail.get("type")
        if detail_type not in {"Seal", "IdCard", "IdCardOffshore"}:
            continue

        id_field = "seal_id" if detail_type == "Seal" else "id_card_id"
        detail_id = detail.get(id_field)
        token = detail.get("reference_token")
        _expect(isinstance(detail_id, str) and detail_id, f"{detail_path}.{id_field} is required")
        _expect(detail_id not in reference_targets, f"{detail_path}.{id_field} must be unique")
        _expect(isinstance(token, str) and token, f"{detail_path}.reference_token is required")
        reference_targets[detail_id] = (detail_type, token)
        if detail_type != "Seal":
            index = detail["id_card_index"]
            label = "身份证" if detail_type == "IdCard" else "境外证件"
            _expect(
                index >= 1 and token == f"[{label}{index}]",
                f"{detail_path}.reference_token must match the ID document type and index",
            )
            continue
        _expect(
            detail.get("coordinate_space") == "page_pixels_top_left",
            f"{detail_path}.coordinate_space is invalid",
        )
        _validate_bbox(
            detail.get("seal_region_bbox"),
            width,
            height,
            f"{detail_path}.seal_region_bbox",
        )
        texts = detail.get("texts")
        _expect(isinstance(texts, list), f"{detail_path}.texts must be a list")
        for text_index, seal_text in enumerate(texts):
            text_path = f"{detail_path}.texts[{text_index}]"
            _expect(isinstance(seal_text, dict), f"{text_path} must be an object")
            _validate_bbox(seal_text.get("layout_bbox"), width, height, f"{text_path}.layout_bbox")
            _validate_positions(
                seal_text.get("position", []), width, height, f"{text_path}.position"
            )

    referenced_ids: set[str] = set()
    for reference_index, reference in enumerate(references):
        reference_path = f"{path}.content_references[{reference_index}]"
        _expect(isinstance(reference, dict), f"{reference_path} must be an object")
        token = reference.get("token")
        target_id = reference.get("target_id")
        start, end = reference.get("start_offset"), reference.get("end_offset")
        target = reference_targets.get(target_id)
        _expect(target is not None, f"{reference_path}.target_id does not identify a page detail")
        _expect(
            target == (reference.get("target_type"), token), f"{reference_path} target mismatch"
        )
        _expect(
            isinstance(start, int) and isinstance(end, int),
            f"{reference_path} offsets must be integers",
        )
        _expect(0 <= start < end <= len(content), f"{reference_path} offsets are outside content")
        _expect(content[start:end] == token, f"{reference_path} offsets do not select the token")
        _expect(target_id not in referenced_ids, f"{reference_path} has a duplicate target")
        referenced_ids.add(target_id)

    _expect(
        referenced_ids == reference_targets.keys(),
        f"{path} must reference every seal and ID document exactly once",
    )
    return page_num


def validate(payload: Any) -> None:
    _expect(isinstance(payload, dict), "top-level JSON must be an object")
    _expect(
        all(key in payload for key in ("code", "message", "tips", "data")),
        "top-level fields are required",
    )
    raw_data = payload.get("data")
    _expect(isinstance(raw_data, dict), "data must be an object")
    _expect(
        "status" in raw_data and "doc_recognize_result" in raw_data,
        "data status and pages are required",
    )

    try:
        payload = ParseResponse.model_validate(payload).model_dump(mode="json")
    except PydanticValidationError as exc:
        error = exc.errors(include_input=False, include_context=False, include_url=False)[0]
        raise ContractValidationError(
            f"output structure is invalid at {error['loc']}: {error['type']}"
        ) from None

    _expect(isinstance(payload, dict), "top-level JSON must be an object")
    _expect(payload.get("code") == "success", "top-level code must be success")
    _expect(payload.get("message") == "", "top-level message must be empty on success")
    _expect(payload.get("tips") is None, "top-level tips must be null on success")
    data = payload.get("data")
    _expect(isinstance(data, dict), "data must be an object")
    _expect(data.get("status") == 4, "data.status must be 4 on success")
    pages = data.get("doc_recognize_result")
    _expect(isinstance(pages, list) and pages, "data.doc_recognize_result must be non-empty")
    page_numbers = [_validate_page(page, index) for index, page in enumerate(pages)]
    _expect(
        page_numbers == sorted(set(page_numbers)), "pages must be unique and sorted by page_num"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate a normalized pdf-parser result JSON.")
    parser.add_argument("result", type=Path, help="Path to *_result.json")
    args = parser.parse_args()

    try:
        with args.result.open("r", encoding="utf-8") as stream:
            payload = json.load(stream)
        validate(payload)
    except (OSError, json.JSONDecodeError, ContractValidationError) as exc:
        parser.exit(1, f"validation failed: {exc}\n")

    print(f"validation passed: {args.result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
