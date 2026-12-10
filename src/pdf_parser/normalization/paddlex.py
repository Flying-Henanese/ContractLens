from __future__ import annotations

import re
import time
from collections.abc import Iterable
from itertools import pairwise
from typing import Any

from pdf_parser.models import DocumentDetail, PageResult, Point, Position
from pdf_parser.normalization.id_card import RecognizedIdCard, make_id_card_detail
from pdf_parser.normalization.seal import append_seal_details, build_content

_HTML_TAG_PART = r"""(?:[^<>"']|"[^"]*"|'[^']*')"""
_HTML_TEXT_ELEMENTS = r"textarea|title|script|style|xmp|iframe|noembed|noframes|noscript"
# Consume comments and literal text elements whole, so image-shaped text stays intact.
_TABLE_HTML_TOKEN = re.compile(
    r"<!--.*?-->|<!\[CDATA\[.*?\]\]>|"
    rf"(?i:<(?P<text_element>{_HTML_TEXT_ELEMENTS})(?=[\s/>]){_HTML_TAG_PART}*>"
    r".*?</(?P=text_element)\s*>)|"
    rf'''(?P<img_prefix><img(?=\s){_HTML_TAG_PART}*?\salt="Image")"'''
    rf"(?P<img_suffix>(?=\s|/?>){_HTML_TAG_PART}*>)|"
    rf"</?[a-zA-Z]{_HTML_TAG_PART}*>",
    re.DOTALL,
)

LABEL_TYPE_MAP = {
    "doc_title": "Title",
    "title": "Title",
    "paragraph_title": "Section-header",
    "section_header": "Section-header",
    "table": "Table",
    "image": "Picture",
    "figure": "Picture",
    "chart": "Picture",
    "formula": "Formula",
    "seal": "Seal",
}


def normalize_page(
    raw_page: dict[str, Any],
    page_num: int,
    started_at: float,
    *,
    id_cards: list[RecognizedIdCard] | None = None,
) -> PageResult:
    pruned = raw_page.get("prunedResult") or {}
    width = _positive_int(pruned.get("width"), default=0)
    height = _positive_int(pruned.get("height"), default=0)
    ocr_lines = _extract_ocr_lines(pruned.get("overall_ocr_res") or {})

    raw_blocks = pruned.get("parsing_res_list") or []
    blocks = [block for block in raw_blocks if isinstance(block, dict)]
    has_unordered_blocks = any(_float_or_none(block.get("block_order")) is None for block in blocks)
    seal_blocks = [
        block
        for block in blocks
        if str(block.get("block_label") or block.get("label") or "").lower() == "seal"
    ]
    blocks = [
        block
        for block in blocks
        if str(block.get("block_label") or block.get("label") or "").lower() != "seal"
    ]
    # PaddleX includes unnumbered blocks in reading order in the original list.
    if not has_unordered_blocks:
        blocks.sort(key=_block_sort_key)
    seal_blocks.sort(key=_block_sort_key)
    seal_results = pruned.get("seal_res_list") or []

    details: list[DocumentDetail] = []
    for index, block in enumerate(blocks):
        bbox = _bbox(block.get("block_bbox") or block.get("bbox"))
        label = str(block.get("block_label") or block.get("label") or "text")
        layout_fallback_text = _clean_text(block.get("block_content") or block.get("text"))
        if label.lower() == "table":
            layout_fallback_text = _TABLE_HTML_TOKEN.sub(
                lambda token: (
                    token["img_prefix"] + token["img_suffix"] if token["img_prefix"] else token[0]
                ),
                layout_fallback_text,
            )
        text = layout_fallback_text
        if not text and bbox:
            text = _text_inside_bbox(ocr_lines, bbox)
        details.append(
            _make_detail(
                block,
                index,
                label,
                text,
                bbox,
                layout_fallback_text=layout_fallback_text,
            )
        )

    if not details:
        details = _details_from_ocr(ocr_lines)

    append_seal_details(
        details,
        seal_results,
        pruned.get("layout_det_res") or {},
        raw_page.get("markdown") or {},
        page_num,
        width,
        height,
        seal_blocks,
    )
    markdown_prefix = ""
    if id_cards:
        if not any(detail.text.strip() for detail in details):
            markdown_prefix = _clean_text((raw_page.get("markdown") or {}).get("text"))
        _apply_id_cards(details, id_cards, page_num)

    # Appended seals and inserted cards can also collide with explicit PaddleX orders.
    if has_unordered_blocks or any(
        previous.layout_order >= current.layout_order for previous, current in pairwise(details)
    ):
        for index, detail in enumerate(details):
            detail.layout_order = float(index)
    content, content_references = build_content(details, prefix=markdown_prefix)

    if not content:
        markdown = raw_page.get("markdown") or {}
        content = _clean_text(markdown.get("text"))
        content_references = []

    if not width or not height:
        width, height = _infer_dimensions(details, width, height)

    return PageResult(
        page_num=page_num,
        document_content=content,
        image_width=width,
        image_height=height,
        document_details=details,
        content_references=content_references,
        parse_time=round(time.perf_counter() - started_at, 3),
    )


def _apply_id_cards(
    details: list[DocumentDetail], cards: list[RecognizedIdCard], page_num: int
) -> None:
    reserved_boxes = {card.bbox for card in cards}
    indices = {"id_card": 0, "id_card_offshore": 0}
    inserted = False
    for card in sorted(cards, key=lambda item: (item.bbox[1], item.bbox[0], item.bbox)):
        indices[card.choice] += 1
        index = indices[card.choice]
        match = _match_picture(details, card.bbox, reserved_boxes)
        if match is not None:
            details[match] = make_id_card_detail(card, details[match], page_num, index)
            continue
        inserted = True
        bbox = list(card.bbox)
        slot = next(
            (
                position
                for position, detail in enumerate(details)
                if detail.type == "Seal"
                or (
                    detail.layout_bbox
                    and (detail.layout_bbox[1], detail.layout_bbox[0]) > (bbox[1], bbox[0])
                )
            ),
            len(details),
        )
        layout = DocumentDetail(
            type="Picture",
            layout_label="image",
            layout_mapped_type="Picture",
            layout_bbox=bbox,
            position=_position(bbox),
            layout_order=details[slot].layout_order if slot < len(details) else float(slot),
            layout_reading_index=slot,
        )
        details.insert(slot, make_id_card_detail(card, layout, page_num, index))
    if inserted:
        for index, detail in enumerate(details):
            detail.layout_reading_index = index


def _match_picture(
    details: list[DocumentDetail],
    bbox: tuple[int, int, int, int],
    reserved_boxes: set[tuple[int, int, int, int]],
) -> int | None:
    candidates = [
        (index, tuple(detail.layout_bbox))
        for index, detail in enumerate(details)
        if detail.type == "Picture" and len(detail.layout_bbox) == 4
    ]
    exact = next((index for index, box in candidates if box == bbox), None)
    if exact is not None:
        return exact
    best = max(
        ((_iou(box, bbox), index) for index, box in candidates if box not in reserved_boxes),
        key=lambda candidate: candidate[0],
        default=(0.0, -1),
    )
    return best[1] if best[0] >= 0.8 else None


def _iou(left: tuple[int, ...], right: tuple[int, ...]) -> float:
    ax0, ay0, ax1, ay1 = left
    bx0, by0, bx1, by1 = right
    intersection = max(0, min(ax1, bx1) - max(ax0, bx0)) * max(0, min(ay1, by1) - max(ay0, by0))
    if not intersection:
        return 0.0
    union = (ax1 - ax0) * (ay1 - ay0) + (bx1 - bx0) * (by1 - by0) - intersection
    return intersection / union


def _extract_ocr_lines(ocr: dict[str, Any]) -> list[tuple[str, float | None, list[int]]]:
    texts = ocr.get("rec_texts") or []
    scores = ocr.get("rec_scores") or []
    boxes = ocr.get("rec_boxes") or ocr.get("rec_polys") or []
    lines: list[tuple[str, float | None, list[int]]] = []
    for index, value in enumerate(texts):
        text = _clean_text(value)
        if not text:
            continue
        score = _float_or_none(scores[index]) if index < len(scores) else None
        bbox = _bbox(boxes[index]) if index < len(boxes) else []
        lines.append((text, score, bbox))
    lines.sort(key=lambda item: (item[2][1], item[2][0]) if item[2] else (10**9, 10**9))
    return lines


def _details_from_ocr(
    lines: Iterable[tuple[str, float | None, list[int]]],
) -> list[DocumentDetail]:
    details = []
    for index, (text, score, bbox) in enumerate(lines):
        details.append(
            DocumentDetail(
                type="Text",
                text=text,
                position=_position(bbox),
                layout_label="text",
                layout_mapped_type="Text",
                layout_score=score,
                layout_order=float(index),
                layout_reading_index=index,
                layout_bbox=bbox,
            )
        )
    return details


def _make_detail(
    block: dict[str, Any],
    index: int,
    label: str,
    text: str,
    bbox: list[int],
    *,
    layout_fallback_text: str,
) -> DocumentDetail:
    mapped_type = LABEL_TYPE_MAP.get(label.lower(), "Text")
    order = _float_or_none(block.get("block_order"))
    score = _float_or_none(
        block.get("layout_score") or block.get("block_score") or block.get("score")
    )
    return DocumentDetail(
        type=mapped_type,
        text=text,
        position=_position(bbox),
        layout_label=label,
        layout_mapped_type=mapped_type,
        layout_score=score,
        layout_order=float(index) if order is None else order,
        layout_reading_index=index,
        layout_bbox=bbox,
        layout_fallback_text=layout_fallback_text,
    )


def _text_inside_bbox(
    lines: Iterable[tuple[str, float | None, list[int]]], block_bbox: list[int]
) -> str:
    selected = []
    x0, y0, x1, y1 = block_bbox
    for text, _, bbox in lines:
        if not bbox:
            continue
        cx = (bbox[0] + bbox[2]) / 2
        cy = (bbox[1] + bbox[3]) / 2
        if x0 <= cx <= x1 and y0 <= cy <= y1:
            selected.append(text)
    return "\n".join(selected)


def _block_sort_key(block: dict[str, Any]) -> tuple[float, float, float]:
    order = _float_or_none(block.get("block_order"))
    if order is not None:
        return (0, order, 0)
    bbox = _bbox(block.get("block_bbox") or block.get("bbox"))
    if bbox:
        return (1, bbox[1], bbox[0])
    return (2, _float_or_none(block.get("block_id")) or 0, 0)


def _bbox(value: Any) -> list[int]:
    if not isinstance(value, (list, tuple)):
        return []
    if len(value) == 4 and all(isinstance(item, (int, float)) for item in value):
        return [round(float(item)) for item in value]
    points = [item for item in value if isinstance(item, (list, tuple)) and len(item) >= 2]
    if points:
        xs = [float(point[0]) for point in points]
        ys = [float(point[1]) for point in points]
        return [round(min(xs)), round(min(ys)), round(max(xs)), round(max(ys))]
    return []


def _position(bbox: list[int]) -> list[Position]:
    if not bbox:
        return []
    x0, y0, x1, y1 = bbox
    return [
        Position(
            points=[
                Point(x=x0, y=y0),
                Point(x=x1, y=y0),
                Point(x=x1, y=y1),
                Point(x=x0, y=y1),
            ]
        )
    ]


def _infer_dimensions(
    details: Iterable[DocumentDetail], width: int, height: int
) -> tuple[int, int]:
    boxes = [detail.layout_bbox for detail in details if detail.layout_bbox]
    if not boxes:
        return width, height
    return width or max(box[2] for box in boxes), height or max(box[3] for box in boxes)


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).replace("\r\n", "\n").replace("\r", "\n").strip()


def _positive_int(value: Any, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None
