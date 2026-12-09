from __future__ import annotations

import re
import unicodedata
from calendar import monthrange
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from html import unescape
from typing import Literal, Protocol

from pdf_parser.models import (
    CredentialConflictValue,
    CredentialEvidence,
    CredentialFields,
    CredentialReadSource,
    CredentialSide,
    CredentialType,
    IdCardValidation,
    PageCredential,
)
from pdf_parser.normalization.credential_crops import BBox, same_region
from pdf_parser.normalization.id_card import (
    _BACK_FIELDS,
    _FRONT_FIELDS,
    _MAINLAND_LABELS,
    extract_offshore_fields,
    id_number_checksum_matches,
)

_DATE_TEXT = r"(\d{4})\s*[年./-]\s*(\d{1,2})\s*[月./-]\s*(\d{1,2})\s*日?"
_DATE = re.compile(_DATE_TEXT)
_ID_NUMBER_SHAPE = re.compile(r"[0-9]{17}[0-9Xx]")
_COMPACT_DATE = re.compile(r"(\d{4})(\d{2})(\d{2})")
_PERIOD = re.compile(rf"{_DATE_TEXT}\s*(?:[-–—~～至到]\s*)?(?:{_DATE_TEXT}|(长期))")
_FIRST_SECOND_GENERATION_ISSUE_YEAR = 2004
_VALID_PERIOD_YEARS = (5, 10, 20)
_CARD_TITLE = re.compile(r"^(?:中华人民共和国\s*)?居民身份证\s*$")
_OTHER_DOCUMENT = re.compile(
    r"^(?:.*(?:毕业证书|资格证书|资质证书|营业执照|学位证书|证明书)|证书|执照)\s*$"
)
_HTML_BREAK = re.compile(r"</?(?:tr|p|div|br|li)\b[^>]*>", re.IGNORECASE)
_HTML_CELL = re.compile(r"</?(?:td|th)\b[^>]*>", re.IGNORECASE)
_HTML_TAG = re.compile(r"</?[a-z][^<>]*>", re.IGNORECASE)
_OFFSHORE_TITLE = re.compile(r"^(?:.*(?:护照|台[湾灣]居民来往大陆通行证)|PASSPORT)\s*$", re.I)
_OFFICIAL_ID_NUMBER = re.compile(r"公民\s*身份\s*号码")
_DocumentKind = Literal["mainland_id_card", "offshore_id_card", "other"]


@dataclass(frozen=True)
class CredentialRead:
    credential_type: CredentialType
    side: CredentialSide
    evidence: CredentialEvidence
    fields: dict[str, str] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    region_bbox: BBox | None = None


class CredentialDetector(Protocol):
    def read(
        self,
        text: str,
        *,
        source: CredentialReadSource,
        bbox: BBox | None = None,
        credential_type: CredentialType | None = None,
    ) -> list[CredentialRead]: ...


class MainlandCredentialDetector:
    def read(
        self,
        text: str,
        *,
        source: CredentialReadSource,
        bbox: BBox | None = None,
        credential_type: CredentialType | None = None,
    ) -> list[CredentialRead]:
        evidence = CredentialEvidence(source=source, bbox=bbox)
        text = unicodedata.normalize("NFKC", unescape(text))
        text = _HTML_TAG.sub("", _HTML_CELL.sub(" ", _HTML_BREAK.sub("\n", text)))
        initial_kind: _DocumentKind = (
            "offshore_id_card" if credential_type == "offshore_id_card" else "mainland_id_card"
        )
        reads: list[CredentialRead] = []
        saw_back_title = False
        for kind, section, has_back_title in _document_sections(text, initial_kind):
            if kind == "other":
                continue
            if kind == "offshore_id_card":
                fields = extract_offshore_fields(section).model_dump(
                    exclude_none=True, exclude_defaults=True
                )
                if "mrz_lines" in fields:
                    fields["mrz_lines"] = "\n".join(fields["mrz_lines"])
                reads.append(CredentialRead(kind, "unknown", evidence, fields, region_bbox=bbox))
                continue
            saw_back_title |= has_back_title
            for side, labels in _label_groups(section):
                if source == "page_ocr" and not _is_card_read(side, labels, has_back_title):
                    continue
                fields, warnings = _checked_fields(labels)
                reads.append(CredentialRead(kind, side, evidence, fields, warnings, bbox))
        if not reads and credential_type is not None:
            reads.append(CredentialRead(credential_type, "unknown", evidence, region_bbox=bbox))
        # One exported image can contain a pair of cards. Its frame does not
        # localize either face individually.
        if bbox and len(reads) > 1:
            return [replace(read, region_bbox=None) for read in reads]
        mainland_sides = {read.side for read in reads if read.credential_type == "mainland_id_card"}
        if source == "page_ocr" and mainland_sides == {"front"} and saw_back_title:
            reads.append(CredentialRead("mainland_id_card", "back", evidence))
        return reads


def _label_groups(section: str) -> Iterator[tuple[CredentialSide, dict[str, str]]]:
    matches = list(_MAINLAND_LABELS.finditer(section))
    fields: dict[str, str] = {}
    side: CredentialSide = "unknown"
    for index, match in enumerate(matches):
        name = match.lastgroup
        assert name is not None
        next_side: CredentialSide = "front" if name in _FRONT_FIELDS else "back"
        if fields and (next_side != side or name in fields):
            yield side, fields
            fields = {}
        side = next_side
        end = matches[index + 1].start() if index + 1 < len(matches) else len(section)
        value = section[match.end() : end].strip(" \t\n:_")
        fields[name] = _field_text(name, value.splitlines())
    if fields:
        yield side, fields


def _document_sections(
    text: str, initial_kind: _DocumentKind
) -> Iterator[tuple[_DocumentKind, str, bool]]:
    lines: list[str] = []
    kind = initial_kind
    card_title = False
    front_start = 0
    front_labels: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip().strip("#*").strip()
        if not line:
            continue
        heading = _card_heading(line)
        if heading is not None:
            if lines or card_title:
                yield kind, "\n".join(lines), card_title
            kind = heading
            card_title = heading == "mainland_id_card"
            lines = [line] if heading == "offshore_id_card" else []
            front_start = len(lines)
            front_labels.clear()
            continue
        lines.append(line)
        if kind == "mainland_id_card":
            continue

        # Name and gender also appear on certificates. Keep a contiguous run
        # available until a card-specific label establishes the boundary.
        matches = list(_MAINLAND_LABELS.finditer(line))
        labels = {match.lastgroup for match in matches if match.lastgroup is not None}
        if not matches or matches[0].start() != 0 or not labels.issubset(_FRONT_FIELDS):
            front_start = len(lines)
            front_labels.clear()
            continue
        if "name" in labels and "name" in front_labels:
            front_start = len(lines) - 1
            front_labels.clear()
        front_labels.update(labels)
        if _OFFICIAL_ID_NUMBER.search(line) and {"name", "id_number"} < front_labels:
            yield kind, "\n".join(lines[:front_start]), card_title
            lines = lines[front_start:]
            kind = "mainland_id_card"
            card_title = False

    if lines or card_title:
        yield kind, "\n".join(lines), card_title


def _card_heading(line: str) -> _DocumentKind | None:
    if _CARD_TITLE.fullmatch(line):
        return "mainland_id_card"
    if _OTHER_DOCUMENT.fullmatch(line):
        return "other"
    if _OFFSHORE_TITLE.fullmatch(line):
        return "offshore_id_card"
    return None


def _field_text(name: str, lines: list[str]) -> str:
    if not lines:
        return ""
    first, *rest = lines
    if name == "birth_date":
        first = re.sub(r"^日期\s*:?\s*", "", first)
    if name in {"birth_date", "id_number", "valid_period"}:
        continuation = re.compile(r"[\dXx年月日. /年至到~～—–-]+|长期")
        for line in rest[:2]:
            if _finished_numeric_field(name, first) or not continuation.fullmatch(line.strip()):
                break
            first += " " + line
    if name == "address":
        for line in rest[:2]:
            if not re.fullmatch(r"[\w·-]+(?:号|栋|幢|单元|室|村|组|街|路|弄|区|楼)[\d\w·-]*", line):
                break
            first += line
    return first.strip()


def _finished_numeric_field(name: str, value: str) -> bool:
    compact = re.sub(r"\s+", "", value)
    if name == "id_number":
        return bool(_ID_NUMBER_SHAPE.fullmatch(compact))
    if name == "birth_date":
        return bool(_DATE.fullmatch(value) or _COMPACT_DATE.fullmatch(compact))
    return bool(value.strip() == "长期" or _PERIOD.fullmatch(value))


def _is_card_read(side: CredentialSide, labels: dict[str, str], card_title: bool) -> bool:
    if side == "back":
        return (card_title or "issuing_authority" in labels) and (
            len(labels) >= 2 or card_title or "公安" in labels.get("issuing_authority", "")
        )
    return (
        "id_number" in labels
        and (len(labels) >= 2 or card_title)
        or len(labels) >= 2
        and bool({"address", "ethnicity"} & labels.keys())
    )


def _checked_fields(labels: dict[str, str]) -> tuple[dict[str, str], tuple[str, ...]]:
    fields: dict[str, str] = {}
    warnings: list[str] = []
    for name, raw in labels.items():
        if not raw:
            continue
        value, warning = _check_field(name, raw)
        if value is not None:
            fields[name] = value
        if warning:
            warnings.append(warning)
    for name in _inconsistent_fields(fields):
        warnings.append(f"{name}_mismatch")
        del fields[name]
    return fields, tuple(warnings)


def _inconsistent_fields(fields: Mapping[str, str | list[str]]) -> Iterator[str]:
    number = fields.get("id_number")
    if not isinstance(number, str):
        return
    birth_date = fields.get("birth_date")
    gender = fields.get("gender")
    if isinstance(birth_date, str) and birth_date.replace("-", "") != number[6:14]:
        yield "birth_date"
    if gender and (gender == "男") != (int(number[16]) % 2 == 1):
        yield "gender"


def _check_field(name: str, raw: str) -> tuple[str | None, str | None]:
    compact = re.sub(r"\s+", "", raw)
    if name == "id_number":
        value = compact.upper()
        if not _ID_NUMBER_SHAPE.fullmatch(value):
            return None, "invalid_id_number_format"
        if not id_number_checksum_matches(value):
            return None, "checksum_mismatch"
        if _calendar_date((value[6:10], value[10:12], value[12:14])) is None:
            return None, "invalid_id_number_birth_date"
        return value, None
    if name == "birth_date":
        match = _DATE.fullmatch(raw) or _COMPACT_DATE.fullmatch(compact)
        value = _calendar_date(match.groups()) if match else None
    elif name == "valid_period":
        value = _valid_period(raw)
    elif name == "gender":
        value = {"男": "男", "女": "女"}.get(compact)
    elif name == "name":
        value = " ".join(raw.split()) if re.fullmatch(r"[^\W\d_][^\d:：]{0,39}", raw) else None
    elif name == "ethnicity":
        value = compact if re.fullmatch(r"[\u3400-\u9fff]{1,7}", compact) else None
    else:
        value = compact if len(compact) <= 120 and any(char.isalpha() for char in compact) else None
    return (value, None) if value else (None, f"invalid_{name}")


def _valid_period(raw: str) -> str | None:
    if raw.strip() == "长期":
        return "长期"
    match = _PERIOD.fullmatch(raw)
    if match is None:
        return None
    start_text = _calendar_date(match.groups()[:3])
    if not start_text:
        return None
    start = date.fromisoformat(start_text)
    if not _FIRST_SECOND_GENERATION_ISSUE_YEAR <= start.year <= date.today().year:
        return None
    if match[7]:
        return f"{start_text}-长期"
    end_text = _calendar_date(match.groups()[3:6])
    if not end_text:
        return None
    end = date.fromisoformat(end_text)
    if end.year - start.year not in _VALID_PERIOD_YEARS or end != _anniversary(start, end.year):
        return None
    return f"{start_text}-{end_text}"


def _anniversary(day: date, year: int) -> date:
    return day.replace(year=year, day=min(day.day, monthrange(year, day.month)[1]))


def _period_matches_issue_age(period: str, birth: date) -> bool:
    if period == "长期":
        return True  # No starting date to compare with the birth date.
    start = date.fromisoformat(period[:10])
    if start < birth:
        return False
    age = start.year - birth.year - (start < _anniversary(birth, start.year))
    end = period[11:]
    if age >= 46:
        return end == "长期"
    years = 5 if age < 16 else 10 if age < 26 else 20
    return end != "长期" and date.fromisoformat(end).year - start.year == years


def _calendar_date(parts: tuple[str, ...]) -> str | None:
    try:
        return date(*(int(part) for part in parts)).isoformat()
    except ValueError:
        return None


def _canonical(value: str) -> str:
    return re.sub(r"\s+", "", value)


@dataclass
class CredentialRegion:
    reads: list[CredentialRead]
    ambiguous: bool = False
    issue_age_mismatch: bool = False

    @property
    def side(self) -> CredentialSide:
        return self.reads[0].side

    @property
    def bbox(self) -> BBox | None:
        return next((read.region_bbox for read in self.reads if read.region_bbox), None)

    def result(self) -> PageCredential:
        first = self.reads[0]
        fields: dict[str, str | list[str]] = {}
        field_sources: dict[str, list[CredentialEvidence]] = {}
        conflicts: dict[str, list[CredentialConflictValue]] = {}
        warnings = list(dict.fromkeys(warning for read in self.reads for warning in read.warnings))
        if self.ambiguous:
            warnings.append("ambiguous_region_association")
        if self.issue_age_mismatch:
            warnings.append("valid_period_issue_age_mismatch")
        names = dict.fromkeys(name for read in self.reads for name in read.fields)
        for name in names:
            values = [
                (read.fields[name], read.evidence) for read in self.reads if name in read.fields
            ]
            if len({_canonical(value) for value, _ in values}) > 1:
                conflicts[name] = [
                    CredentialConflictValue(value=value, source=item.source, bbox=item.bbox)
                    for value, item in values
                ]
                continue
            value = values[0][0]
            fields[name] = value.splitlines() if name == "mrz_lines" else value
            field_sources[name] = [
                CredentialEvidence(source=source, bbox=bbox)
                for source, bbox in dict.fromkeys((item.source, item.bbox) for _, item in values)
            ]
        for name in _inconsistent_fields(fields):
            warnings.append(f"{name}_mismatch")
            del fields[name], field_sources[name]
        required = {"front": _FRONT_FIELDS, "back": _BACK_FIELDS}.get(self.side, ())
        missing = [name for name in required if name not in fields and name not in conflicts]
        warnings.extend(f"missing_{name}" for name in missing)
        if conflicts:
            status = "conflict"
        elif missing or self.side == "unknown" or self.ambiguous:
            status = "incomplete"
        elif any(len({item.source for item in items}) > 1 for items in field_sources.values()):
            status = "cross_checked"
        else:
            status = "single_read_unverified"
        if "id_number" not in fields and {"checksum_mismatch", "invalid_id_number_format"} & set(
            warnings
        ):
            validation = "invalid_checksum"
        elif status in {"incomplete", "conflict"}:
            validation = "incomplete"
        elif self.side == "front":
            validation = "valid"
        else:
            validation = "unapplicable"
        read_sources = {read.evidence.source for read in self.reads}
        return PageCredential(
            credential_type=first.credential_type,
            card_side=self.side,
            source="mixed" if len(read_sources) > 1 else first.evidence.source,
            bbox=self.bbox,
            fields=CredentialFields.model_validate(fields),
            field_sources=field_sources,
            validation=IdCardValidation(status=validation, warnings=warnings),
            verification_status=status,
            needs_review=status in {"incomplete", "conflict"},
            conflicts=conflicts,
        )


def merge_reads(
    page_reads: list[CredentialRead],
    crop_reads: list[CredentialRead],
    *,
    multiple_visible: bool = False,
    keep_unlocated_backs: bool = False,
) -> list[CredentialRegion]:
    regions = [CredentialRegion([read]) for read in page_reads]
    for read in crop_reads:
        peers = [
            region
            for region in regions
            if region.side == read.side and region.reads[0].credential_type == read.credential_type
        ]
        located = [
            region
            for region in peers
            if region.bbox and read.region_bbox and same_region(region.bbox, read.region_bbox)
        ]
        unlocated = [
            region for region in peers if len(region.reads) == 1 and region.reads[0] in page_reads
        ]
        allow_unlocated_pair = not keep_unlocated_backs or read.side != "back"
        verified = [
            region
            for region in unlocated
            if allow_unlocated_pair
            and _shared_identity(region.reads[0].fields, read.fields, read.side)
        ]
        same_side_crops = sum(
            item.side == read.side and item.credential_type == read.credential_type
            for item in crop_reads
        )
        unique_pair = (
            allow_unlocated_pair
            and not multiple_visible
            and same_side_crops == len(peers) == 1
            and len(unlocated) == 1
        )
        matches = located or verified
        if not matches and unique_pair:
            other = unlocated[0].reads[0]
            if read.side == "back" or not (other.fields and read.fields):
                matches = unlocated
            elif _shared_identity(other.fields, read.fields, read.side, allow_number_conflict=True):
                matches = unlocated
        if len(matches) == 1:
            matches[0].reads.append(read)
        else:
            for region in unlocated:
                region.ambiguous = True
            regions.append(CredentialRegion([read], ambiguous=bool(unlocated)))
    if not multiple_visible:
        _check_issue_age(regions)
    return regions


def merge_valid_period_recheck(result: PageCredential, read: CredentialRead) -> None:
    """Record the isolated recheck without overriding a visual mismatch."""
    period = read.fields.get("valid_period")
    original = result.fields.valid_period
    assert original is not None
    if not period:
        return
    result.source = "mixed"
    sources = result.field_sources["valid_period"]
    if period == original:
        sources.append(read.evidence)
        return
    result.conflicts["valid_period"] = [
        CredentialConflictValue(value=original, source=evidence.source, bbox=evidence.bbox)
        for evidence in sources
    ] + [
        CredentialConflictValue(value=period, source=read.evidence.source, bbox=read.evidence.bbox)
    ]
    result.fields.valid_period = None
    del result.field_sources["valid_period"]
    result.verification_status = "conflict"
    result.validation.status = "incomplete"


def _check_issue_age(regions: list[CredentialRegion]) -> None:
    # Pair only a single front and back with common read evidence. Separate
    # crops on a page do not establish that the sides belong to the same card.
    if len(regions) != 2 or {region.side for region in regions} != {"front", "back"}:
        return
    front, back = regions if regions[0].side == "front" else regions[::-1]
    if any(region.ambiguous for region in (front, back)) or not any(
        left.evidence == right.evidence for left in front.reads for right in back.reads
    ):
        return
    births = {read.fields["birth_date"] for read in front.reads if "birth_date" in read.fields}
    numbers = {read.fields["id_number"] for read in front.reads if "id_number" in read.fields}
    periods = {read.fields["valid_period"] for read in back.reads if "valid_period" in read.fields}
    if len(births) != 1 or len(periods) != 1 or len(numbers) > 1:
        return
    birth = date.fromisoformat(next(iter(births)))
    if numbers and birth.isoformat().replace("-", "") != next(iter(numbers))[6:14]:
        return
    back.issue_age_mismatch = not _period_matches_issue_age(next(iter(periods)), birth)


def _shared_identity(
    first: dict[str, str],
    second: dict[str, str],
    side: CredentialSide,
    *,
    allow_number_conflict: bool = False,
) -> bool:
    shared = {
        name
        for name in first.keys() & second.keys()
        if _canonical(first[name]) == _canonical(second[name])
    }
    if side == "front":
        if first.get("id_number") and second.get("id_number"):
            if first["id_number"] == second["id_number"]:
                return True
            if not allow_number_conflict:
                return False
            return "name" in shared and bool({"address", "birth_date"} & shared)
        return bool({"name", "address"} & shared)
    return len(shared) >= 2


def unknown_credential() -> PageCredential:
    return PageCredential(
        credential_type="unknown",
        card_side="unknown",
        source="none",
        validation=IdCardValidation(status="incomplete"),
        verification_status="incomplete",
        needs_review=True,
    )
