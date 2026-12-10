import pytest

from pdf_parser.normalization.credential_segments import segment_credential_text

FRONT = "姓名：示例人员\n性别：女  民族：汉\n公民身份号码：00000020000101001X\n"
BACK = "中华人民共和国\n居民身份证\n\n签发机关：示例机关\n有效期限：2020.01.01–2040.01.01\n"
CERTIFICATE = "毕业证书\n示例人员修完规定课程，准予毕业。\n证书编号：甲-01\n"


def test_clear_mixed_page_uses_original_whole_lines():
    header = "人员资格附件\r\n\r\n"
    front = "居民身份证\r\n姓名：示例人员\r\n公民身份号码：00000020000101001X\r\n\r\n"
    certificate = "## 毕业证书\r\n示例人员修完规定课程，准予毕业。\r\n证书编号：甲-01"
    raw = header + front + certificate

    items = segment_credential_text(raw, ["id_card", "certificate"])

    assert [(item.document_type, item.text) for item in items] == [
        (None, header),
        ("id_card", front),
        ("certificate", certificate),
    ]
    assert all(item.type == "text" and item.source == "ocr" for item in items)
    assert "document_type" not in items[0].model_dump()
    assert "".join(item.text for item in items) == raw


def test_certificate_between_card_faces_yields_three_documents():
    raw = FRONT + CERTIFICATE + BACK

    items = segment_credential_text(raw, ["id_card", "certificate"])

    assert [(item.document_type, item.text) for item in items] == [
        ("id_card", FRONT),
        ("certificate", CERTIFICATE),
        ("id_card", BACK),
    ]


def test_graduation_certificate_keeps_school_and_signatory_together():
    certificate = (
        "毕业证书\n\n学生 示例人员\n性别 女\n修完规定课程，准予毕业。\n\n"
        "示例大学 校（院）长：示例签名\n证书编号：甲-01\n二〇二〇年六月一日\n\n"
    )
    footer = "5\n"

    items = segment_credential_text(BACK + FRONT + certificate + footer, ["id_card", "certificate"])

    assert [(item.document_type, item.text) for item in items] == [
        ("id_card", BACK),
        ("id_card", FRONT),
        ("certificate", certificate),
        (None, footer),
    ]


@pytest.mark.parametrize("prefix", ["普通高等学校", "成人高等教育", "高等教育自学考试"])
def test_graduation_certificate_absorbs_adjacent_standard_prefix(prefix):
    header = "资质材料\r\n"
    certificate = f"## {prefix}\r\n \r\n" + CERTIFICATE
    raw = header + FRONT + certificate

    items = segment_credential_text(raw, ["id_card", "certificate"])

    assert [(item.document_type, item.text) for item in items] == [
        (None, header),
        ("id_card", FRONT),
        ("certificate", certificate),
    ]
    assert "".join(item.text for item in items) == raw


def test_graduation_certificate_leaves_prefix_separated_by_prose_untyped():
    header = "普通高等学校\n\n附件说明\n\n"
    raw = header + CERTIFICATE

    items = segment_credential_text(raw, ["certificate"])

    assert [(item.document_type, item.text) for item in items] == [
        (None, header),
        ("certificate", CERTIFICATE),
    ]
    assert "".join(item.text for item in items) == raw


@pytest.mark.parametrize("prefix", ["", "普通高等学校\n\n"])
def test_separate_certificates_of_the_same_type_do_not_merge(prefix):
    second = prefix + "毕业证书\n另一位示例人员修完规定课程，准予毕业。\n证书编号：乙-02\n"

    items = segment_credential_text(CERTIFICATE + second, ["certificate"])

    assert [(item.document_type, item.text) for item in items] == [
        ("certificate", CERTIFICATE),
        ("certificate", second),
    ]


def test_prose_mentions_on_a_page_with_documents_stay_untyped():
    intro = "请核查身份证号码：以原件为准。证书编号：请查阅附件。\n\n"
    note = "相关说明：毕业证书复印件应存档。\n\n"
    postscript = "学生可在教务系统查询申请进度。\n"
    raw = intro + FRONT + note + CERTIFICATE + "\n" + postscript

    items = segment_credential_text(raw, ["id_card", "certificate"])

    assert [(item.document_type, item.text) for item in items] == [
        (None, intro),
        ("id_card", FRONT),
        (None, note),
        ("certificate", CERTIFICATE + "\n"),
        (None, postscript),
    ]


@pytest.mark.parametrize(
    "raw",
    [
        "请提交身份证和毕业证书。证书编号请以原件为准。\n",
        "毕业证书\n证书编号请以原件为准。\n",
        "毕业证书\n以下毕业于我校的同学请到教务处办理手续。\n",
        "毕业证书\n已修完规定课程并准予毕业的学生请携带材料到教务处。\n",
        "毕业证书\n证书编号：请以原件为准。\n",
        "签发机关应当依法核验材料。\n有效期限以原件为准。\n",
        "居民身份证\n姓名：\n公民身份号码：\n",
        "居民身份证 | 毕业证书\n姓名：示例人员 | 证书编号：甲-01\n",
        "居民身份证      毕业证书\n姓名：示例人员      证书编号：甲-01\n" + BACK,
        "毕业证书      居民身份证\n证书编号：甲-01      姓名：示例人员\n" + BACK,
        "毕业证书  签发机关：示例机关\n证书编号：甲-01\n" + FRONT,
        ("居民身份证\n姓名：示例人员  学生乙\n公民身份号码：00000020000101001X\n" + CERTIFICATE),
        "姓名：示例人员 签发机关：示例机关\n" + CERTIFICATE,
        "毕业证书\n归属不明的一行\n证书编号：甲-01\n" + FRONT,
        "居民身份证\n姓名：示例人员\n" + CERTIFICATE,
    ],
    ids=[
        "body-mentions-only",
        "section-heading-without-issuance-evidence",
        "graduation-mention-under-heading",
        "graduation-instructions-under-heading",
        "certificate-number-instruction",
        "back-field-mentions-in-prose",
        "empty-card-template",
        "table-columns",
        "inline-id-and-certificate",
        "inline-certificate-and-id",
        "certificate-heading-and-card-field-same-line",
        "field-row-mixes-columns",
        "inline-front-and-back",
        "uncertain-certificate-line",
        "incomplete-card",
    ],
)
def test_ambiguous_or_prose_only_page_returns_the_exact_original(raw):
    [item] = segment_credential_text(raw, ["id_card", "certificate"])

    assert item.model_dump() == {"type": "text", "source": "ocr", "text": raw}


def test_document_type_requires_the_matching_page_label():
    items = segment_credential_text(FRONT + CERTIFICATE, ["id_card"])

    assert [(item.document_type, item.text) for item in items] == [
        ("id_card", FRONT),
        (None, CERTIFICATE),
    ]


def test_electronic_credential_label_prevents_segmentation():
    raw = FRONT + CERTIFICATE

    [item] = segment_credential_text(raw, ["electronic_credential", "id_card", "certificate"])

    assert item.document_type is None
    assert item.text == raw


def test_empty_input_cannot_create_an_empty_fragment():
    assert segment_credential_text("", ["id_card", "certificate"]) == []
