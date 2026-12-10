"""Classify contiguous lines of existing page OCR text for offline comparison."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass
from itertools import accumulate, pairwise
from typing import Literal

from pdf_parser.models import PageLabel, PageOcrContent
from pdf_parser.normalization.credentials import (
    _CARD_TITLE,
    _OFFICIAL_ID_NUMBER,
    _finished_numeric_field,
)
from pdf_parser.normalization.id_card import _BACK_FIELDS, _MAINLAND_LABELS, _split_fields

DocumentType = Literal["id_card", "certificate"]

_CERTIFICATE_TITLE_PREFIX = re.compile(r"普通高等学校|成人高等教育|高等教育自学考试")
_CERTIFICATE_TITLE = re.compile(
    rf"(?:{_CERTIFICATE_TITLE_PREFIX.pattern})?毕业证书|"
    r"(?:学士|硕士|博士)?学位证书|(?:职业|专业技术)?资格证书|资质证书|结业证书|营业执照"
)
_CERTIFICATE_EVIDENCE = re.compile(
    r"修完.{0,40}(?:课程|学业).{0,20}准予(?:毕业|结业)[。.]?$|授予.{0,12}学位[。.]?$|"
    r"^(?:证书\s*(?:编号|号)|毕[业業]证号|统一社会信用代码|注册号)"
    r"\s*:?\s*(?:[A-Z0-9-]*|[一-鿿]{1,3}-)[0-9]",
    re.IGNORECASE,
)
_CERTIFICATE_CONTEXT = re.compile(
    r"准予(?:毕业|结业)|毕业于|修完.{0,40}(?:课程|学业)|"
    r"^(?:学生|学员|姓名|性别|出生日期|名称[:：]|法定代表人|"
    r"资格名称|资质等级|"
    r"住所[:：]|经营范围|登记机关|注册资本|成立日期|营业期限)|"
    r"^.{1,24}(?:专业|学制).{0,24}(?:学习|修业|课程)$"
)
_CERTIFICATE_FOOTER = re.compile(
    r"^[^。！？；]{1,24}(?:大学|学院|学校)(?:\s*\(公章\))?$|"
    r"(?:^|\s)(?:校\s*\(院\)\s*长|校长|院长)\s*(?:[:：]|签名|盖章)|"
    r"^(?:发证单位|颁发机构|发证日期|颁发日期|签章)\s*:\s*\S|"
    r"^[0-9〇○零一二三四五六七八九十]{2,4}年[0-9一二三四五六七八九十]{1,3}月"
    r"(?:[0-9一二三四五六七八九十]{1,3}日)?$"
)
_COLUMN_LAYOUT = re.compile(r"</?(?:table|tr|td|th)\b|\|.+\|", re.IGNORECASE)
_COLUMN_GAP = re.compile(r"[ \t]*\t[ \t]*| {2,}")
_CARD_TITLE_PREFIX = re.compile(r"^(?:中华人民共和国\s*)?居民身份证")
_CERTIFICATE_NUMBER_FIELD = re.compile(r"(?:证书\s*(?:编号|号)|毕[业業]证号)\s*:")


@dataclass(frozen=True)
class _Span:
    start: int
    end: int
    kind: DocumentType


def segment_credential_text(
    raw_text: str, page_labels: Collection[PageLabel]
) -> list[PageOcrContent]:
    """Return whole-line slices of the original text, in its original order."""
    original = [PageOcrContent(text=raw_text)] if raw_text else []
    if not original or "electronic_credential" in page_labels:
        return original
    kinds = {"id_card", "certificate"}.intersection(page_labels)
    if not kinds:
        return original

    raw_lines = raw_text.splitlines(keepends=True)
    lines = [unicodedata.normalize("NFKC", line).strip().strip("#*").strip() for line in raw_lines]
    if any(_has_interleaved_columns(line) for line in lines):
        return original

    cards = _card_spans(lines)
    if cards is None:
        return original
    certificates = _certificate_spans(lines, cards)
    if certificates is None:
        return original
    spans = sorted(
        (span for span in cards + certificates if span.kind in kinds), key=lambda s: s.start
    )

    offsets = list(accumulate(map(len, raw_lines), initial=0))
    items: list[PageOcrContent] = []
    cursor = 0
    for span in spans:
        start, end = offsets[span.start], offsets[span.end]
        if not cursor <= start < end:
            return original
        if cursor < start:
            items.append(PageOcrContent(text=raw_text[cursor:start]))
        items.append(PageOcrContent(text=raw_text[start:end], document_type=span.kind))
        cursor = end
    if cursor < len(raw_text):
        items.append(PageOcrContent(text=raw_text[cursor:]))
    return items if "".join(item.text for item in items) == raw_text else original


def _has_interleaved_columns(line: str) -> bool:
    if _COLUMN_LAYOUT.search(line):
        return True
    card_title = _CARD_TITLE_PREFIX.match(line)
    certificate_title = _CERTIFICATE_TITLE.match(line)
    card_field = _MAINLAND_LABELS.match(line)
    if (card_title or certificate_title) and _COLUMN_GAP.search(line):
        return True
    if card_field and any(
        _split_fields(left, _MAINLAND_LABELS) and not _MAINLAND_LABELS.match(right)
        for left, right in pairwise(_COLUMN_GAP.split(line))
    ):
        return True
    if card_title and _CERTIFICATE_TITLE.search(line):
        return True
    if certificate_title:
        remainder = line[certificate_title.end() :].lstrip()
        if _CARD_TITLE_PREFIX.match(remainder) or _MAINLAND_LABELS.match(remainder):
            return True
    return bool(
        card_field
        and _CERTIFICATE_NUMBER_FIELD.search(line)
        or _CERTIFICATE_NUMBER_FIELD.match(line)
        and _MAINLAND_LABELS.search(line)
    )


def _skip_blanks(lines: list[str], index: int) -> int:
    while index < len(lines) and not lines[index]:
        index += 1
    return index


def _card_title_end(lines: list[str], index: int) -> int:
    if _CARD_TITLE.fullmatch(lines[index]):
        return index + 1
    if lines[index] == "中华人民共和国":
        following = _skip_blanks(lines, index + 1)
        if following < len(lines) and lines[following] == "居民身份证":
            return following + 1
    return index


def _card_spans(lines: list[str]) -> list[_Span] | None:
    spans: list[_Span] = []
    index = 0
    while index < len(lines):
        start = index
        title_end = _card_title_end(lines, index)
        has_title = title_end > index
        if has_title:
            index = _skip_blanks(lines, title_end)
        fields: dict[str, str] = {}
        official_number = False
        while index < len(lines):
            line = lines[index]
            matches = list(_MAINLAND_LABELS.finditer(line))
            if not matches or matches[0].start() != 0:
                break
            names = {match.lastgroup for match in matches if match.lastgroup}
            back = names.intersection(_BACK_FIELDS)
            if (back and back != names) or len(names) != len(matches):
                return None
            if _CERTIFICATE_EVIDENCE.search(line) or _CERTIFICATE_TITLE.search(line):
                return None
            if fields and (
                bool(fields.keys() & _BACK_FIELDS) != bool(back) or fields.keys() & names
            ):
                break
            if any(not line[match.end() :].startswith((" ", ":")) for match in matches):
                break
            fields.update(_split_fields(line, _MAINLAND_LABELS))
            official_number |= bool(_OFFICIAL_ID_NUMBER.search(line))
            index = _skip_blanks(lines, index + 1)

        complete_back = bool(fields.get("issuing_authority")) and _finished_numeric_field(
            "valid_period", fields.get("valid_period", "")
        )
        complete_front = (
            bool(fields.get("name"))
            and _finished_numeric_field("id_number", fields.get("id_number", ""))
            and (
                has_title
                or (official_number and fields.keys() & {"address", "ethnicity", "birth_date"})
            )
        )
        if complete_back or complete_front:
            spans.append(_Span(start, index, "id_card"))
        elif has_title or official_number:
            return None
        index = max(index, start + 1)
    return spans


def _certificate_spans(lines: list[str], cards: list[_Span]) -> list[_Span] | None:
    titles: dict[int, int] = {}
    previous_nonempty = -1
    for index, line in enumerate(lines):
        if not line:
            continue
        if _CERTIFICATE_TITLE.fullmatch(line):
            start = index
            if (
                line == "毕业证书"
                and previous_nonempty >= 0
                and _CERTIFICATE_TITLE_PREFIX.fullmatch(lines[previous_nonempty])
                and not any(card.start <= previous_nonempty < card.end for card in cards)
            ):
                start = previous_nonempty
            titles[start] = index
        previous_nonempty = index

    boundaries = sorted([*titles, *(card.start for card in cards), len(lines)])
    spans: list[_Span] = []
    for start, limit in pairwise(boundaries):
        title = titles.get(start)
        if title is None:
            continue
        body_start = title + 1
        evidence = [
            index
            for index in range(body_start, limit)
            if _CERTIFICATE_EVIDENCE.search(lines[index])
        ]
        if not evidence or any(
            line
            and not (
                _CERTIFICATE_EVIDENCE.search(line)
                or _CERTIFICATE_CONTEXT.search(line)
                or _CERTIFICATE_FOOTER.search(line)
            )
            for line in lines[body_start : evidence[-1]]
        ):
            return None
        end = _skip_blanks(lines, evidence[-1] + 1)
        while end < limit and _CERTIFICATE_FOOTER.search(lines[end]):
            end = _skip_blanks(lines, end + 1)
        spans.append(_Span(start, end, "certificate"))
    return spans
