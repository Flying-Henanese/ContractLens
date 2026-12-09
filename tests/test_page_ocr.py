from __future__ import annotations

import asyncio
import base64
import json
from io import BytesIO
from threading import Event

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, NameObject, NumberObject
from test_harness import _load_validator

from pdf_parser.api import app

_LAYOUT = "http://layout/layout-parsing"
_CLASSIFIER = "http://classifier/page"
_OCR = "http://vlm/v1/chat/completions"


@pytest.fixture(autouse=True)
def _endpoints(monkeypatch):
    monkeypatch.setenv("PDF_PARSER_ENDPOINT", "http://layout")
    monkeypatch.setenv("PDF_PARSER_SYSTEMONE_ENDPOINT", _CLASSIFIER)
    monkeypatch.setenv("PDF_PARSER_VLM_ENDPOINT", "http://vlm")
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_ENABLED", "false")
    monkeypatch.setenv("PDF_PARSER_ID_CARD_ENABLED", "false")
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_CREDENTIAL_VERIFICATION_ENABLED", "false")


def _pdf(page_count: int, *, height: int = 300) -> bytes:
    writer = PdfWriter()
    for index in range(page_count):
        writer.add_blank_page(width=200 + index * 10, height=height)
    stream = BytesIO()
    writer.write(stream)
    return stream.getvalue()


def _layout_response(page_count: int = 1) -> httpx.Response:
    page = {
        "prunedResult": {
            "width": 200,
            "height": 300,
            "parsing_res_list": [
                {"block_label": "text", "block_content": "常规正文", "block_bbox": [0, 0, 10, 10]}
            ],
        },
    }
    return httpx.Response(
        200, json={"errorCode": 0, "result": {"layoutParsingResults": [page] * page_count}}
    )


def _layout_with_crops(crops, *, page_width=200, page_height=300):
    result = _layout_response().json()
    page = result["result"]["layoutParsingResults"][0]
    page["prunedResult"].update(width=page_width, height=page_height)
    images = {}
    for bbox, color in crops:
        x0, y0, x1, y1 = bbox
        with BytesIO() as stream:
            Image.new("RGB", (x1 - x0, y1 - y0), color).save(stream, "PNG")
            images[f"img_in_image_box_{x0}_{y0}_{x1}_{y1}.png"] = base64.b64encode(
                stream.getvalue()
            ).decode()
        page["prunedResult"]["parsing_res_list"].append(
            {"block_label": "image", "block_bbox": list(bbox)}
        )
    page["markdown"] = {"images": images}
    return httpx.Response(200, json=result)


def _classify_credential(request):
    if "doc_type" not in json.loads(request.content)["questions"]:
        return _classifier_response("yes", "no")
    return httpx.Response(
        200, json={"answers": {"doc_type": {"choice": "id_card", "confidence": 0.95}}}
    )


def _classifier_response(identity: str, certificate: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "answers": {
                "id_card": {"choice": identity, "confidence": 0.95},
                "electronic_credential": {"choice": "no", "confidence": 0.95},
                "certificate": {"choice": certificate, "confidence": 0.96},
                "visible_front": {"choice": "no", "confidence": 0.5},
                "visible_back": {"choice": "no", "confidence": 0.5},
                "credential_subtype": {"choice": "unknown", "confidence": 0.5},
                "multiple": {"choice": "no", "confidence": 0.5},
            }
        },
    )


def _ocr_response(text: str, *, finish_reason: str = "stop") -> httpx.Response:
    return httpx.Response(
        200, json={"choices": [{"message": {"content": text}, "finish_reason": finish_reason}]}
    )


def _post(route: str, content: bytes, page_ocr: bool | None = True, **filters) -> httpx.Response:
    if page_ocr is not None:
        filters["enable_page_ocr"] = page_ocr
    return TestClient(app).post(
        f"/api/v1/documents/{route}",
        params=filters,
        files={"file": ("sample.pdf", content, "application/pdf")},
    )


def _validated_pages(response: httpx.Response) -> list[dict]:
    assert response.status_code == 200
    payload = response.json()
    _load_validator().validate(payload)
    return payload["data"]["doc_recognize_result"]


@respx.mock
@pytest.mark.parametrize("route", ["parse", "parse-whole", "parse-split"])
def test_document_page_ocr_starts_in_parallel_and_keeps_base_layout(route, monkeypatch):
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_CLASSIFICATION_CONCURRENCY", "1")
    layout_started = asyncio.Event()
    classification_started = asyncio.Event()

    async def layout(request):
        layout_started.set()
        await asyncio.wait_for(classification_started.wait(), timeout=1)
        pdf = base64.b64decode(json.loads(request.content)["file"])
        return _layout_response(len(PdfReader(BytesIO(pdf)).pages))

    async def classify(request):
        classification_started.set()
        await asyncio.wait_for(layout_started.wait(), timeout=1)
        payload = json.loads(request.content)
        if "visible_front" in payload["questions"]:
            return _classifier_response("yes", "yes")
        assert set(payload["questions"]) == {"id_card", "electronic_credential", "certificate"}
        image = base64.b64decode(payload["images"][0].split(",", 1)[1])
        with Image.open(BytesIO(image)) as page:
            assert page.format == "JPEG"
            choice = "yes" if page.width == 500 else "no"
        return _classifier_response(choice, choice)

    respx.post(_LAYOUT).mock(side_effect=layout)
    classifier = respx.post(_CLASSIFIER).mock(side_effect=classify)
    ocr = respx.post(_OCR).mock(return_value=_ocr_response("整页 OCR\n模拟样例"))
    response = _post(route, _pdf(2))

    assert response.status_code == 200
    assert classifier.call_count == 3
    assert ocr.call_count == 1
    payload = response.json()
    assert payload["tips"] is None
    first, second = payload["data"]["doc_recognize_result"]
    assert (first["page_num"], second["page_num"]) == (1, 2)
    assert first["document_content"] == second["document_content"] == "常规正文"
    assert first["page_labels"] == ["id_card", "certificate"]
    assert first["page_ocr_contents"] == [
        {"type": "text", "source": "ocr", "text": "整页 OCR\n模拟样例"}
    ]
    assert second["page_labels"] == second["page_ocr_contents"] == []
    assert first["page_credentials"][0]["source"] == "none"
    assert second["page_credentials"] == []
    assert len(first["document_details"]) == len(second["document_details"]) == 1


@respx.mock
@pytest.mark.parametrize(("env", "query"), [("false", None), ("true", False)])
def test_disabled_page_ocr_preserves_legacy_response(env, query, monkeypatch):
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_ENABLED", env)
    respx.post(_LAYOUT).mock(return_value=_layout_response())
    response = _post("parse", _pdf(1), query)
    assert response.status_code == 200
    payload = response.json()
    assert payload["tips"] is None
    page = payload["data"]["doc_recognize_result"][0]
    assert "page_ocr_contents" not in page
    assert "page_labels" not in page


@respx.mock
def test_enabled_environment_and_blank_ocr_keep_labels_and_warn(monkeypatch, caplog):
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_ENABLED", "true")
    respx.post(_LAYOUT).mock(return_value=_layout_response())
    respx.post(_CLASSIFIER).mock(return_value=_classifier_response("no", "yes"))
    respx.post(_OCR).mock(return_value=_ocr_response(" \n "))
    response = _post("parse", _pdf(1), None)
    assert response.status_code == 200
    page = response.json()["data"]["doc_recognize_result"][0]
    assert page["page_labels"] == ["certificate"]
    assert page["page_ocr_contents"] == []
    assert "empty_text page=1" in caplog.text


@respx.mock
@pytest.mark.parametrize("variable", ["PDF_PARSER_SYSTEMONE_ENDPOINT", "PDF_PARSER_VLM_ENDPOINT"])
def test_missing_page_ocr_configuration_fails_before_layout(variable, monkeypatch):
    monkeypatch.setenv(variable, "")
    response = _post("parse", _pdf(1))
    assert response.status_code == 502
    assert variable in response.json()["detail"]


@respx.mock
def test_malformed_classification_cancels_layout_and_hides_response():
    layout_started = asyncio.Event()
    cancelled = []

    async def layout(_request):
        layout_started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    async def classify(_request):
        await asyncio.wait_for(layout_started.wait(), timeout=2)
        return httpx.Response(200, json={"answers": {"id_card": "敏感诊断模拟文本"}})

    respx.post(_LAYOUT).mock(side_effect=layout)
    respx.post(_CLASSIFIER).mock(side_effect=classify)
    response = _post("parse", _pdf(1))
    assert response.status_code == 502
    assert cancelled == [True]
    assert "敏感诊断模拟文本" not in response.text
    assert "格式无效" in response.json()["detail"]


@respx.mock
def test_layout_failure_cancels_classification_and_hides_response():
    classification_started = asyncio.Event()
    cancelled = []

    async def layout(_request):
        await asyncio.wait_for(classification_started.wait(), timeout=2)
        return httpx.Response(502, json={"errorCode": 123, "errorMsg": "敏感诊断模拟文本"})

    async def classify(_request):
        classification_started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    respx.post(_LAYOUT).mock(side_effect=layout)
    respx.post(_CLASSIFIER).mock(side_effect=classify)
    response = _post("parse", _pdf(1))
    assert response.status_code == 502
    assert cancelled == [True]
    assert "敏感诊断模拟文本" not in response.text
    assert "第 1 页" in response.json()["detail"]
    assert "errorCode=123" in response.json()["detail"]


@respx.mock
def test_page_ocr_transport_retry_and_business_error_are_counted_separately(caplog):
    caplog.set_level("INFO", logger="uvicorn.error.pdf_parser.page_ocr")
    respx.post(_LAYOUT).mock(return_value=_layout_response())
    respx.post(_CLASSIFIER).mock(return_value=_classifier_response("yes", "no"))
    ocr = respx.post(_OCR).mock(
        side_effect=[httpx.ConnectError("synthetic"), httpx.Response(503, text="敏感模拟文本")]
    )
    response = _post("parse", _pdf(1))
    assert response.status_code == 502
    assert ocr.call_count == 2
    assert "敏感模拟文本" not in response.text
    assert "hits=1 ocr_calls=1" in caplog.text
    assert "ocr_retries=1" in caplog.text


@respx.mock
def test_both_switches_preserve_subimage_details_and_page_ocr():
    image = BytesIO()
    Image.new("RGB", (210, 160), "white").save(image, "PNG")
    raw_image = base64.b64encode(image.getvalue()).decode()
    layout = _layout_response().json()
    page = layout["result"]["layoutParsingResults"][0]
    page["markdown"] = {"images": {"img_in_image_box_10_10_100_100.png": raw_image}}
    page["prunedResult"]["parsing_res_list"].append(
        {"block_label": "image", "block_content": "", "block_bbox": [10, 10, 100, 100]}
    )

    def classify(request):
        questions = json.loads(request.content)["questions"]
        if "doc_type" in questions:
            return httpx.Response(
                200, json={"answers": {"doc_type": {"choice": "id_card", "confidence": 0.95}}}
            )
        return _classifier_response("yes", "yes")

    def recognize(request):
        limit = json.loads(request.content)["max_completion_tokens"]
        if limit == 512:
            return _ocr_response("姓名 测试甲")
        assert limit == 4096
        return _ocr_response("整页证件及证书")

    respx.post(_LAYOUT).mock(return_value=httpx.Response(200, json=layout))
    respx.post(_CLASSIFIER).mock(side_effect=classify)
    ocr = respx.post(_OCR).mock(side_effect=recognize)
    response = TestClient(app).post(
        "/api/v1/documents/parse?enable_page_ocr=true&enable_id_card_ocr=true",
        files={"file": ("sample.pdf", _pdf(1), "application/pdf")},
    )
    assert response.status_code == 200
    assert ocr.call_count == 2
    page = response.json()["data"]["doc_recognize_result"][0]
    assert page["page_labels"] == ["id_card", "certificate"]
    assert page["page_ocr_contents"][0]["text"] == "整页证件及证书"
    assert any(detail["type"] == "IdCard" for detail in page["document_details"])
    assert page["content_references"][0]["token"] == "[身份证1]"
    assert page["page_credentials"][0]["field_sources"]["name"] == [
        {"source": "crop_ocr", "bbox": [10, 10, 100, 100]}
    ]


@respx.mock
def test_image_ocr_normalizes_exif_and_alpha():
    im = Image.new("RGBA", (300, 170), (0, 0, 0, 0))
    exif = im.getexif()
    exif[274] = 6
    data = BytesIO()
    im.save(data, "PNG", exif=exif)

    def classify(request):
        url = json.loads(request.content)["images"][0]
        with Image.open(BytesIO(base64.b64decode(url.split(",", 1)[1]))) as jpeg:
            assert jpeg.size == (170, 300)
            assert jpeg.mode == "RGB"
            assert jpeg.getpixel((0, 0)) == (255, 255, 255)
        return _classifier_response("no", "no")

    respx.post(_LAYOUT).mock(return_value=_layout_response())
    respx.post(_CLASSIFIER).mock(side_effect=classify)
    response = TestClient(app).post(
        "/api/v1/documents/parse-whole?enable_page_ocr=true",
        files={"file": ("sample.png", data.getvalue(), "image/png")},
    )
    assert response.status_code == 200
    page = response.json()["data"]["doc_recognize_result"][0]
    assert page["page_num"] == 1
    assert page["page_ocr_contents"] == page["page_labels"] == []


@respx.mock
def test_page_ocr_uses_first_frame_of_16_bit_tiff():
    im = Image.new("I;16", (200, 140), 32768)
    second = Image.new("I;16", (200, 140), 65535)
    data = BytesIO()
    im.save(data, "TIFF", save_all=True, append_images=[second])

    def classify(request):
        url = json.loads(request.content)["images"][0]
        with Image.open(BytesIO(base64.b64decode(url.split(",", 1)[1]))) as jpeg:
            assert jpeg.mode == "RGB"
            assert jpeg.getpixel((40, 40)) == (127, 127, 127)
        return _classifier_response("no", "no")

    respx.post(_LAYOUT).mock(return_value=_layout_response())
    respx.post(_CLASSIFIER).mock(side_effect=classify)
    response = TestClient(app).post(
        "/api/v1/documents/parse?enable_page_ocr=true",
        files={"file": ("sample.tiff", data.getvalue(), "image/tiff")},
    )
    assert response.status_code == 200


@respx.mock
def test_waits_for_in_flight_renderer_before_removing_upload(monkeypatch):
    render_started, layout_failed = Event(), Event()
    observed = []
    preview = BytesIO()
    Image.new("RGB", (120, 120), "white").save(preview, "JPEG")

    def render(path, *_args, **_kwargs):
        render_started.set()
        assert layout_failed.wait(2)
        observed.append(path.exists())
        return preview.getvalue()

    async def layout(_request):
        assert await asyncio.to_thread(render_started.wait, 2)
        layout_failed.set()
        return httpx.Response(502, json={"errorCode": 123})

    monkeypatch.setattr("pdf_parser.page_ocr.render_pdf_page", render)
    respx.post(_LAYOUT).mock(side_effect=layout)
    respx.post(_CLASSIFIER).mock(return_value=_classifier_response("no", "no"))
    response = _post("parse", _pdf(1))
    assert response.status_code == 502
    assert observed == [True]


@respx.mock
def test_classifier_timeout_is_502(monkeypatch):
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_CLASSIFICATION_TIMEOUT_SECONDS", "0.01")

    async def classify(_request):
        await asyncio.sleep(60)

    respx.post(_LAYOUT).mock(return_value=_layout_response())
    respx.post(_CLASSIFIER).mock(side_effect=classify)
    response = _post("parse", _pdf(1))
    assert response.status_code == 502
    assert "请求超时" in response.json()["detail"]


@respx.mock
def test_pdf_render_input_failure_returns_400():
    response = _post("parse", b"%PDF-invalid")
    assert response.status_code == 400


@respx.mock
@pytest.mark.parametrize("route", ["parse", "parse-whole", "parse-split"])
def test_malformed_pdf_page_tree_returns_400(route):
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=300)
    tree = writer.pages[0]["/Parent"]
    tree[NameObject("/Kids")] = ArrayObject([NumberObject(42)])
    stream = BytesIO()
    writer.write(stream)
    assert _post(route, stream.getvalue()).status_code == 400


@respx.mock
@pytest.mark.parametrize(
    "finish_reason,choice_count", [("stop", 2), ("content_filter", 1), ("length", 1)]
)
def test_incomplete_page_ocr_result_fails_before_delivery(finish_reason, choice_count):
    respx.post(_LAYOUT).mock(return_value=_layout_response())
    respx.post(_CLASSIFIER).mock(return_value=_classifier_response("yes", "no"))
    choice = {"message": {"content": "敏感模拟文本"}, "finish_reason": finish_reason}
    ocr = respx.post(_OCR).mock(
        return_value=httpx.Response(200, json={"choices": [choice] * choice_count})
    )
    response = _post("parse", _pdf(1, height=900))
    assert response.status_code == 502
    assert ocr.call_count == 1
    assert "敏感模拟文本" not in response.text


@respx.mock
def test_nonrepetitive_length_limit_fails_without_recovery():
    respx.post(_LAYOUT).mock(return_value=_layout_response())
    respx.post(_CLASSIFIER).mock(return_value=_classifier_response("no", "yes"))
    long_text = "\n".join(f"合成条目 {number:04d}。" for number in range(1200))
    ocr = respx.post(_OCR).mock(return_value=_ocr_response(long_text, finish_reason="length"))
    response = _post("parse-split", _pdf(1, height=900))
    assert response.status_code == 502
    assert ocr.call_count == 1
    assert "合成条目" not in response.text


@respx.mock
def test_repetitive_truncation_rerenders_page_once_and_keeps_layout(caplog):
    caplog.set_level("INFO", logger="uvicorn.error.pdf_parser.page_ocr")
    layout = respx.post(_LAYOUT).mock(return_value=_layout_response())
    classifier = respx.post(_CLASSIFIER).mock(return_value=_classifier_response("no", "yes"))
    repeated_text = "模拟重复OCR内容\n" * 300
    ocr = respx.post(_OCR).mock(
        side_effect=[
            _ocr_response(repeated_text, finish_reason="length"),
            _ocr_response("合成证书"),
        ]
    )

    response = _post("parse-split", _pdf(1, height=900))

    assert response.status_code == 200
    page = response.json()["data"]["doc_recognize_result"][0]
    assert page["document_content"] == "常规正文"
    assert page["page_labels"] == ["certificate"]
    assert page["page_ocr_contents"] == [{"type": "text", "source": "ocr", "text": "合成证书"}]
    assert layout.call_count == classifier.call_count == 1
    assert ocr.call_count == 2
    for call, long_side in zip(ocr.calls, [2048, 1800], strict=True):
        payload = json.loads(call.request.content)
        image = payload["messages"][0]["content"][0]["image_url"]["url"]
        with Image.open(BytesIO(base64.b64decode(image.split(",", 1)[1]))) as jpeg:
            assert max(jpeg.size) == long_side
        assert payload["max_completion_tokens"] == 4096
    assert "ocr_calls=1" in caplog.text
    assert "ocr_recoveries=1" in caplog.text
    assert "模拟重复OCR内容" not in caplog.text


@respx.mock
@pytest.mark.parametrize("result", ["length", "repeated_stop", "blank_stop", "transport_failure"])
def test_failed_recovery_returns_502_without_another_ocr_call(result):
    respx.post(_LAYOUT).mock(return_value=_layout_response())
    respx.post(_CLASSIFIER).mock(return_value=_classifier_response("no", "yes"))
    repeated_text = "模拟重复OCR内容\n" * 300
    recovery = {
        "length": _ocr_response(repeated_text, finish_reason="length"),
        "repeated_stop": _ocr_response(repeated_text),
        "blank_stop": _ocr_response("\n "),
        "transport_failure": httpx.ConnectError("敏感模拟传输错误"),
    }
    ocr = respx.post(_OCR).mock(
        side_effect=[_ocr_response(repeated_text, finish_reason="length"), recovery[result]]
    )
    response = _post("parse-split", _pdf(1, height=900))
    assert response.status_code == 502
    assert ocr.call_count == 2
    assert "模拟重复OCR内容" not in response.text
    assert "敏感模拟传输错误" not in response.text


@respx.mock
@pytest.mark.parametrize("classification_side", [1536, 2200])
def test_repetitive_truncation_does_not_resend_an_equally_sized_render(
    monkeypatch, classification_side
):
    monkeypatch.setenv(
        "PDF_PARSER_PAGE_OCR_CLASSIFICATION_MAX_IMAGE_SIDE", str(classification_side)
    )
    respx.post(_LAYOUT).mock(return_value=_layout_response())
    respx.post(_CLASSIFIER).mock(return_value=_classifier_response("no", "yes"))
    ocr = respx.post(_OCR).mock(
        return_value=_ocr_response("模拟重复OCR内容\n" * 300, finish_reason="length")
    )
    response = _post("parse-split", _pdf(1))
    assert response.status_code == 502
    assert ocr.call_count == 1


@respx.mock
def test_shrink_recovery_uses_the_remaining_page_ocr_deadline(monkeypatch):
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_TIMEOUT_SECONDS", "0.5")
    respx.post(_LAYOUT).mock(return_value=_layout_response())
    respx.post(_CLASSIFIER).mock(return_value=_classifier_response("no", "yes"))
    calls = 0

    async def recognize(_request):
        nonlocal calls
        calls += 1
        if calls == 1:
            await asyncio.sleep(0.2)
            return _ocr_response("合成重复内容\n" * 300, finish_reason="length")
        await asyncio.sleep(0.4)
        return _ocr_response("迟到的 OCR 文本")

    respx.post(_OCR).mock(side_effect=recognize)
    response = _post("parse-split", _pdf(1, height=900))
    assert response.status_code == 502
    assert calls == 2
    assert "请求超时" in response.json()["detail"]


_SYNTHETIC_FRONT = (
    "姓名 测试甲 性别 女 民族 汉 出生 2000年1月1日 住址 测试路1号 公民身份号码 110000200001010027"
)
_SYNTHETIC_BACK = "中华人民共和国居民身份证\n签发机关 测试公安局\n有效期限 2020.01.01-长期"
_SYNTHETIC_PAIR = f"{_SYNTHETIC_FRONT}\n{_SYNTHETIC_BACK}"


def _crop_verification(face, decision, *, face_confidence=0.95, field_confidence=0.90):
    return httpx.Response(
        200,
        json={
            "answers": {
                "card_face": {"choice": face, "confidence": face_confidence},
                "valid_period_match": {"choice": decision, "confidence": field_confidence},
            }
        },
    )


@respx.mock
def test_complete_page_verifies_the_unique_back_crop_in_one_request():
    front = (10, 30, 180, 120)
    back = (10, 150, 180, 240)
    layout = respx.post(_LAYOUT).mock(
        return_value=_layout_with_crops([(front, "red"), (back, "blue")])
    )
    faces = iter(["front", "back"])
    requests = []

    def classify(request):
        questions = json.loads(request.content)["questions"]
        if "card_face" not in questions:
            return _classifier_response("yes", "no")
        requests.append(set(questions))
        face = next(faces)
        return _crop_verification(face, "match")

    respx.post(_CLASSIFIER).mock(side_effect=classify)
    ocr = respx.post(_OCR).mock(return_value=_ocr_response(_SYNTHETIC_PAIR))
    response = _post("parse-split", _pdf(1), enable_credential_verification=True)

    assert response.status_code == 200
    [page] = response.json()["data"]["doc_recognize_result"]
    front_card, back_card = page["page_credentials"]
    assert "field_verifications" not in front_card
    assert back_card["bbox"] == list(back)
    assert back_card["field_sources"]["valid_period"] == [{"source": "page_ocr"}]
    assert back_card["field_verifications"] == {
        "valid_period": {"decision": "match", "confidence": 0.90}
    }
    assert back_card["verification_status"] == "single_read_unverified"
    assert back_card["needs_review"] is False
    assert requests == [{"card_face", "valid_period_match"}] * 2
    assert page["page_ocr_contents"][0]["text"] == _SYNTHETIC_PAIR
    assert layout.call_count == ocr.call_count == 1


@respx.mock
@pytest.mark.parametrize(
    ("votes", "cap", "multiple", "expected", "calls"),
    [
        ([], 4, False, None, 0),
        ([("front", 0.99)], 4, False, "unlocated", 1),
        ([("back", 0.74)], 4, False, "unlocated", 1),
        ([("both", 0.50)], 4, False, "ambiguous", 1),
        ([("back", 0.99), ("back", 0.99)], 4, False, "ambiguous", 2),
        ([("back", 0.99), ("both", 0.50)], 4, False, "ambiguous", 2),
        ([("back", 0.99), ("other", 0.99)], 1, False, "unlocated", 0),
        ([("back", 0.99)], 4, True, "ambiguous", 0),
        ([("back", 0.99)], 0, False, None, 0),
    ],
)
def test_complete_page_needs_unique_back_attribution(
    votes, cap, multiple, expected, calls, monkeypatch
):
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_VERIFICATION_MAX_CROPS_PER_PAGE", str(cap))
    crops = [
        ((10, y, 180, y + 80), color)
        for y, color in zip((10, 100, 190), ("blue", "red", "yellow"), strict=True)
    ][: len(votes)]
    layout = respx.post(_LAYOUT).mock(return_value=_layout_with_crops(crops))
    votes = iter(votes)
    verified = []

    def classify(request):
        questions = json.loads(request.content)["questions"]
        if "card_face" in questions:
            face, confidence = next(votes)
            verified.append(face)
            return _crop_verification(face, "match", face_confidence=confidence)
        if "doc_type" in questions:
            return httpx.Response(
                200, json={"answers": {"doc_type": {"choice": "other", "confidence": 0.99}}}
            )
        response = _classifier_response("yes", "no")
        if "multiple" not in questions or not multiple:
            return response
        body = response.json()
        body["answers"]["multiple"] = {"choice": "yes", "confidence": 0.99}
        return httpx.Response(200, json=body)

    respx.post(_CLASSIFIER).mock(side_effect=classify)
    text = _SYNTHETIC_BACK if multiple else _SYNTHETIC_PAIR
    ocr = respx.post(_OCR).mock(return_value=_ocr_response(text))
    response = _post("parse-whole", _pdf(1), enable_credential_verification=True)

    assert response.status_code == 200
    [page] = response.json()["data"]["doc_recognize_result"]
    [back] = [card for card in page["page_credentials"] if card["card_side"] == "back"]
    assert "bbox" not in back
    assert back["fields"]["valid_period"] == "2020-01-01-长期"
    assert back["needs_review"] == (expected == "ambiguous")
    assert back.get("field_verifications") == (
        {"valid_period": {"decision": expected}} if expected else None
    )
    assert len(verified) == calls
    assert layout.call_count == ocr.call_count == 1


@respx.mock
@pytest.mark.parametrize("known_multiple", [False, True])
def test_visual_verification_preserves_additional_cards_recovered_by_crop_ocr(known_multiple):
    crops = [
        ((10, 10, 180, 90), "red"),
        ((10, 100, 180, 180), "blue"),
        ((10, 190, 180, 270), "yellow"),
    ]
    layout = respx.post(_LAYOUT).mock(return_value=_layout_with_crops(crops))
    second_back = _SYNTHETIC_BACK.replace("2020", "2021").replace("测试公安局", "其他公安分局")

    def classify(request):
        questions = json.loads(request.content)["questions"]
        if "valid_period" in questions:
            return httpx.Response(
                200, json={"answers": {"valid_period": {"choice": "match", "confidence": 0.99}}}
            )
        if "multiple" in questions and known_multiple:
            body = _classifier_response("yes", "no").json()
            body["answers"]["multiple"] = {"choice": "yes", "confidence": 0.99}
            return httpx.Response(200, json=body)
        assert "card_face" not in questions
        return _classify_credential(request)

    def recognize(request):
        payload = json.loads(request.content)
        if payload["max_completion_tokens"] == 4096:
            return _ocr_response(_SYNTHETIC_PAIR)
        data_url = payload["messages"][0]["content"][0]["image_url"]["url"]
        with Image.open(BytesIO(base64.b64decode(data_url.split(",", 1)[1]))) as crop:
            red, green, blue = crop.convert("RGB").getpixel((0, 0))
        text = second_back if green > 200 else _SYNTHETIC_BACK if blue > red else _SYNTHETIC_FRONT
        return _ocr_response(text)

    respx.post(_CLASSIFIER).mock(side_effect=classify)
    ocr = respx.post(_OCR).mock(side_effect=recognize)
    response = _post("parse-split", _pdf(1), enable_credential_verification=True)

    assert response.status_code == 200
    [page] = response.json()["data"]["doc_recognize_result"]
    backs = [card for card in page["page_credentials"] if card["card_side"] == "back"]
    assert {card["fields"]["valid_period"] for card in backs} == {
        "2020-01-01-长期",
        "2021-01-01-长期",
    }
    assert any(
        card["source"] == "crop_ocr" and card["bbox"] == list(crops[-1][0]) for card in backs
    )
    if known_multiple:
        [unlocated] = [card for card in backs if card["source"] == "page_ocr"]
        assert unlocated["field_verifications"]["valid_period"] == {"decision": "ambiguous"}
        assert unlocated["needs_review"] is True
        assert not any(card["verification_status"] == "cross_checked" for card in backs)
    else:
        assert any(card["verification_status"] == "cross_checked" for card in backs)
    assert ocr.call_count == 4
    assert layout.call_count == 1


@respx.mock
@pytest.mark.parametrize(
    ("low_threshold", "verification", "max_crops"),
    [(False, True, 4), (True, True, 4), (False, True, 0), (False, False, 4)],
    ids=["partial-read", "low-threshold", "located-only", "verification-disabled"],
)
def test_multi_card_page_never_merges_unlocated_back_into_cross_checked(
    low_threshold, verification, max_crops, monkeypatch, caplog
):
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_VERIFICATION_MAX_CROPS_PER_PAGE", str(max_crops))
    caplog.set_level("INFO", logger="uvicorn.error.pdf_parser.page_ocr")
    crops = [((10, 100, 180, 180), "blue")]
    crop_texts = [_SYNTHETIC_BACK]
    if not low_threshold:
        crops.append(((10, 190, 180, 270), "red"))
        crop_texts.append(_SYNTHETIC_BACK.replace("2020", "2021"))

    def layout(request):
        threshold = json.loads(request.content)["layoutThreshold"]
        return _layout_with_crops(crops if threshold == (0.4 if low_threshold else 0.5) else [])

    def classify(request):
        questions = json.loads(request.content)["questions"]
        assert "card_face" not in questions and "valid_period" not in questions
        response = _classify_credential(request)
        if "multiple" not in questions:
            return response
        body = response.json()
        body["answers"]["multiple"] = {"choice": "yes", "confidence": 0.99}
        return httpx.Response(200, json=body)

    incomplete_pair = _SYNTHETIC_PAIR.replace("住址 测试路1号 ", "")
    layout_route = respx.post(_LAYOUT).mock(side_effect=layout)
    respx.post(_CLASSIFIER).mock(side_effect=classify)
    respx.post(_OCR).mock(
        side_effect=[_ocr_response(text) for text in [incomplete_pair, *crop_texts]]
    )
    response = _post("parse", _pdf(1), enable_credential_verification=verification)

    [page] = _validated_pages(response)
    assert [json.loads(call.request.content)["layoutThreshold"] for call in layout_route.calls] == [
        0.5,
        0.4,
    ]
    [front] = [card for card in page["page_credentials"] if card["card_side"] == "front"]
    assert "missing_address" in front["validation"]["warnings"]
    backs = [card for card in page["page_credentials"] if card["card_side"] == "back"]
    assert all(card["verification_status"] != "cross_checked" for card in backs)
    assert [card["bbox"] for card in backs if card["source"] == "crop_ocr"] == [
        list(box) for box, _ in crops
    ]
    [unlocated] = [card for card in backs if card["source"] == "page_ocr"]
    assert "bbox" not in unlocated
    assert unlocated["needs_review"] is True
    assert "ambiguous_region_association" in unlocated["validation"]["warnings"]
    assert "verification_pages=0" in caplog.text
    if verification and max_crops:
        assert unlocated["field_verifications"] == {"valid_period": {"decision": "ambiguous"}}
    else:
        assert "field_verifications" not in unlocated


@respx.mock
@pytest.mark.parametrize(
    ("decision", "confidence", "crop_text", "legacy", "status", "source"),
    [
        ("mismatch", 0.95, _SYNTHETIC_BACK.replace("2020", "2021"), False, "conflict", "mixed"),
        ("mismatch", 0.95, _SYNTHETIC_BACK, False, "single_read_unverified", "mixed"),
        ("mismatch", 0.95, " ", False, "single_read_unverified", "page_ocr"),
        (
            "mismatch",
            0.95,
            _SYNTHETIC_BACK.replace("01.01", "02.31"),
            False,
            "single_read_unverified",
            "page_ocr",
        ),
        ("mismatch", 0.95, _SYNTHETIC_PAIR, False, "single_read_unverified", "page_ocr"),
        ("mismatch", 0.95, _SYNTHETIC_BACK.replace("2020", "2021"), True, "conflict", "mixed"),
        ("mismatch", 0.95, _SYNTHETIC_BACK, True, "single_read_unverified", "mixed"),
        ("unclear", 0.95, None, False, "single_read_unverified", "page_ocr"),
        ("mismatch", 0.74, None, False, "single_read_unverified", "page_ocr"),
    ],
)
def test_complete_page_rechecks_only_a_mismatching_back(
    decision, confidence, crop_text, legacy, status, source
):
    front = (10, 30, 180, 120)
    back = (10, 150, 180, 240)
    layout = respx.post(_LAYOUT).mock(
        return_value=_layout_with_crops([(front, "red"), (back, "blue")])
    )

    def classify(request):
        payload = json.loads(request.content)
        if "card_face" not in payload["questions"]:
            return _classify_credential(request)
        image = base64.b64decode(payload["images"][0].split(",", 1)[1])
        with Image.open(BytesIO(image)) as crop:
            red, _, blue = crop.getpixel((0, 0))
        if red > blue:
            return _crop_verification("front", "mismatch")
        return _crop_verification("back", decision, field_confidence=confidence)

    crop_calls = []

    def recognize(request):
        payload = json.loads(request.content)
        if payload["max_completion_tokens"] == 4096:
            return _ocr_response(_SYNTHETIC_PAIR)
        image = payload["messages"][0]["content"][0]["image_url"]["url"]
        with Image.open(BytesIO(base64.b64decode(image.split(",", 1)[1]))) as crop:
            red, _, blue = crop.convert("RGB").getpixel((0, 0))
        crop_calls.append((red > blue, payload["max_completion_tokens"]))
        return _ocr_response(_SYNTHETIC_FRONT if red > blue else crop_text)

    respx.post(_CLASSIFIER).mock(side_effect=classify)
    respx.post(_OCR).mock(side_effect=recognize)
    response = _post(
        "parse-split", _pdf(1), enable_credential_verification=True, enable_id_card_ocr=legacy
    )

    assert response.status_code == 200
    [page] = response.json()["data"]["doc_recognize_result"]
    cards = page["page_credentials"]
    assert [card["card_side"] for card in cards] == ["front", "back"]
    result = cards[1]
    assert result["bbox"] == list(back)
    assert result["source"] == source
    assert result["verification_status"] == status
    assert result["needs_review"] is True
    assert result["field_verifications"]["valid_period"] == {
        "decision": "unclear" if confidence < 0.75 else decision,
        "confidence": confidence,
    }
    if status == "conflict":
        assert result["fields"]["valid_period"] is None
        assert "valid_period" not in result["field_sources"]
        assert result["conflicts"]["valid_period"] == [
            {"value": "2020-01-01-长期", "source": "page_ocr"},
            {"value": "2021-01-01-长期", "source": "crop_ocr", "bbox": list(back)},
        ]
    else:
        assert result["fields"]["valid_period"] == "2020-01-01-长期"
        expected_sources = [{"source": "page_ocr"}]
        if source == "mixed":
            expected_sources.append({"source": "crop_ocr", "bbox": list(back)})
        assert result["field_sources"]["valid_period"] == expected_sources
    if legacy:
        assert sorted(crop_calls) == [(False, 512), (True, 512)]
    else:
        assert crop_calls == ([(False, 768)] if crop_text is not None else [])
    assert layout.call_count == 1


@respx.mock
def test_target_ocr_retry_and_blank_text_log_under_verification_metrics(caplog):
    caplog.set_level("INFO", logger="uvicorn.error.pdf_parser.page_ocr")
    box = (10, 150, 180, 240)
    respx.post(_LAYOUT).mock(return_value=_layout_with_crops([(box, "blue")]))

    def classify(request):
        if "card_face" in json.loads(request.content)["questions"]:
            return _crop_verification("back", "mismatch", field_confidence=0.95)
        return _classify_credential(request)

    respx.post(_CLASSIFIER).mock(side_effect=classify)
    ocr = respx.post(_OCR).mock(
        side_effect=[
            _ocr_response(_SYNTHETIC_PAIR),
            httpx.ConnectError("synthetic"),
            _ocr_response("   "),
        ]
    )
    response = _post("parse", _pdf(1), enable_credential_verification=True)

    [page] = _validated_pages(response)
    [back] = [card for card in page["page_credentials"] if card["card_side"] == "back"]
    assert back["bbox"] == list(box)
    assert back["fields"]["valid_period"] == "2020-01-01-长期"
    assert back["source"] == "page_ocr"
    assert back["needs_review"] is True
    assert back["field_verifications"] == {
        "valid_period": {"decision": "mismatch", "confidence": 0.95}
    }
    assert ocr.call_count == 3
    assert "verification_retries=1" in caplog.text
    assert "fallback_retries=0" in caplog.text
    assert "verification_target_ocr_calls=1" in caplog.text
    assert "empty_crop_text page=1" in caplog.text


@respx.mock
def test_verification_image_failure_does_not_count_as_a_reviewed_page(caplog):
    caplog.set_level("INFO", logger="uvicorn.error.pdf_parser.page_ocr")
    payload = _layout_with_crops([((10, 150, 180, 240), "blue")]).json()
    [page] = payload["result"]["layoutParsingResults"]
    images = page["markdown"]["images"]
    [key] = images
    png = base64.b64decode(images[key])
    # Preserve the PNG header for crop discovery, but omit the image data.
    images[key] = base64.b64encode(png[: png.index(b"IDAT") + len(b"IDAT")]).decode()
    respx.post(_LAYOUT).mock(return_value=httpx.Response(200, json=payload))
    classifier = respx.post(_CLASSIFIER).mock(side_effect=_classify_credential)
    respx.post(_OCR).mock(return_value=_ocr_response(_SYNTHETIC_PAIR))

    response = _post("parse", _pdf(1), enable_credential_verification=True)

    assert response.status_code == 502
    assert classifier.call_count == 1  # Only page classification ran.
    assert "verification_pages=0" in caplog.text
    assert "verification_calls=0" in caplog.text


@respx.mock
@pytest.mark.parametrize(
    ("stage", "failure", "status"),
    [
        ("location", "malformed", 502),
        ("location", "transport", 502),
        ("location", "subrequest_timeout", 502),
        ("location", "document_timeout", 504),
        ("target_ocr", "malformed", 502),
        ("target_ocr", "transport", 502),
        ("target_ocr", "subrequest_timeout", 502),
        ("target_ocr", "document_timeout", 504),
    ],
)
def test_complete_page_verification_failure_aborts_document(stage, failure, status, monkeypatch):
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_VERIFICATION_RETRIES", "0")
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_RETRIES", "0")
    if failure == "subrequest_timeout":
        monkeypatch.setenv("PDF_PARSER_PAGE_OCR_VERIFICATION_TIMEOUT_SECONDS", "0.04")
        monkeypatch.setenv("PDF_PARSER_PAGE_OCR_FALLBACK_CROP_TIMEOUT_SECONDS", "0.04")
    elif failure == "document_timeout":
        monkeypatch.setattr("pdf_parser.api.DOCUMENT_TIMEOUT_SECONDS", 0.5)
    layout = respx.post(_LAYOUT).mock(
        return_value=_layout_with_crops([((10, 150, 180, 240), "blue")])
    )
    failed_calls = []

    async def fail(request):
        failed_calls.append(True)
        if failure == "malformed":
            return httpx.Response(200, json={"unexpected": "不得输出的敏感占位符"})
        if failure == "transport":
            raise httpx.ConnectError("不得输出的敏感占位符", request=request)
        await asyncio.sleep(5)
        pytest.fail("upstream work was not cancelled")

    async def classify(request):
        if "card_face" not in json.loads(request.content)["questions"]:
            return _classifier_response("yes", "no")
        if stage == "location":
            return await fail(request)
        return _crop_verification("back", "mismatch")

    async def recognize(request):
        if json.loads(request.content)["max_completion_tokens"] == 4096:
            return _ocr_response(_SYNTHETIC_PAIR)
        assert stage == "target_ocr"
        return await fail(request)

    respx.post(_CLASSIFIER).mock(side_effect=classify)
    respx.post(_OCR).mock(side_effect=recognize)
    response = _post("parse-split", _pdf(1), enable_credential_verification=True)
    assert response.status_code == status
    assert len(failed_calls) == layout.call_count == 1
    assert "doc_recognize_result" not in response.text
    assert "不得输出的敏感占位符" not in response.text


@respx.mock
@pytest.mark.parametrize(
    ("query", "environment", "decision", "confidence", "expected"),
    [
        ({}, "false", "match", 0.90, None),
        ({"enable_credential_verification": False}, "true", "match", 0.90, None),
        ({}, "true", "match", 0.75, "match"),
        ({"enable_credential_verification": True}, "false", "mismatch", 0.92, "mismatch"),
        ({"enable_credential_verification": True}, "false", "unclear", 0.90, "unclear"),
        ({"enable_credential_verification": True}, "false", "match", 0.74, "unclear"),
        ({"enable_credential_verification": True}, "false", "mismatch", 0.74, "unclear"),
    ],
)
def test_credential_visual_verification_preserves_ocr_evidence(
    query, environment, decision, confidence, expected, monkeypatch, caplog
):
    caplog.set_level("INFO", logger="uvicorn.error.pdf_parser.page_ocr")
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_CREDENTIAL_VERIFICATION_ENABLED", environment)
    box = (10, 100, 1210, 700)
    respx.post(_LAYOUT).mock(
        return_value=_layout_with_crops([(box, "blue")], page_width=1250, page_height=800)
    )
    verification_calls = []

    def classify(request):
        payload = json.loads(request.content)
        if "valid_period" not in payload["questions"]:
            return _classify_credential(request)
        verification_calls.append(payload)
        return httpx.Response(
            200, json={"answers": {"valid_period": {"choice": decision, "confidence": confidence}}}
        )

    respx.post(_CLASSIFIER).mock(side_effect=classify)
    ocr = respx.post(_OCR).mock(
        side_effect=[_ocr_response("附件 标题"), _ocr_response(_SYNTHETIC_BACK)]
    )
    response = _post("parse-split", _pdf(1), **query)
    assert response.status_code == 200
    assert ocr.call_count == 2
    [card] = response.json()["data"]["doc_recognize_result"][0]["page_credentials"]
    assert card["verification_status"] == "single_read_unverified"
    assert card["bbox"] == list(box)
    assert card["fields"]["valid_period"] == "2020-01-01-长期"
    assert card["field_sources"]["valid_period"] == [{"source": "crop_ocr", "bbox": list(box)}]
    assert card["needs_review"] == (expected in {"mismatch", "unclear"})
    assert "2020-01-01-长期" not in caplog.text
    if expected is None:
        assert "field_verifications" not in card
        assert not verification_calls
        assert "verification_calls=0" in caplog.text
        return
    assert card["field_verifications"] == {
        "valid_period": {"decision": expected, "confidence": confidence}
    }
    [payload] = verification_calls
    assert "verification_calls=1" in caplog.text
    assert f"verification_{expected}=1" in caplog.text
    assert set(payload["questions"]) == {"valid_period"}
    assert "2020-01-01-长期" in payload["questions"]["valid_period"]["instructions"]
    [data_url] = payload["images"]
    assert data_url.startswith("data:image/jpeg;base64,")
    with Image.open(BytesIO(base64.b64decode(data_url.split(",", 1)[1]))) as crop:
        assert crop.mode == "RGB"
        assert crop.size == (1024, 512)


@respx.mock
@pytest.mark.parametrize(
    ("whole_period", "crop_period", "period_sources", "decision", "confidence"),
    [
        ("2020.02.30-2030.01.01", "2021.01.01-2031.01.01", ("crop_ocr",), "mismatch", 0.95),
        ("2020.02.30-2030.01.01", "2021.01.01-2031.01.01", ("crop_ocr",), "match", 0.96),
        ("2021.01.01-2031.01.01", "2020.02.30-2030.01.01", ("page_ocr",), "mismatch", 0.94),
        ("2021.01.01-2031.01.01", "2021.01.01-2031.01.01", ("page_ocr", "crop_ocr"), None, None),
    ],
)
def test_visual_verification_still_runs_when_other_back_field_is_cross_checked(
    whole_period, crop_period, period_sources, decision, confidence
):
    box = (10, 100, 180, 200)
    crops = [(box, "blue")]
    reads = [
        _SYNTHETIC_BACK.replace("2020.01.01-长期", period) for period in (whole_period, crop_period)
    ]
    if whole_period == "2021.01.01-2031.01.01":
        # An additional candidate prevents the complete page from taking the shortcut.
        crops.append(((10, 10, 180, 90), "red"))
        reads.insert(1, "附件 标题")
    respx.post(_LAYOUT).mock(return_value=_layout_with_crops(crops))
    verification_calls = []

    def classify(request):
        questions = json.loads(request.content)["questions"]
        if "valid_period" not in questions:
            return _classify_credential(request)
        verification_calls.append(set(questions))
        return httpx.Response(
            200, json={"answers": {"valid_period": {"choice": decision, "confidence": confidence}}}
        )

    respx.post(_CLASSIFIER).mock(side_effect=classify)
    ocr = respx.post(_OCR).mock(side_effect=[_ocr_response(text) for text in reads])
    response = _post("parse", _pdf(1), enable_credential_verification=True)

    [page] = _validated_pages(response)
    [card] = [item for item in page["page_credentials"] if item["card_side"] == "back"]
    assert card["bbox"] == list(box)
    assert card["verification_status"] == "cross_checked"
    assert card["field_sources"]["issuing_authority"] == [
        {"source": "page_ocr"},
        {"source": "crop_ocr", "bbox": list(box)},
    ]
    assert [entry["source"] for entry in card["field_sources"]["valid_period"]] == list(
        period_sources
    )
    assert card["fields"]["valid_period"] == "2021-01-01-2031-01-01"
    assert card["needs_review"] == (decision == "mismatch")
    assert card.get("field_verifications") == (
        {"valid_period": {"decision": decision, "confidence": confidence}} if decision else None
    )
    assert verification_calls == ([{"valid_period"}] if decision else [])
    assert ocr.call_count == len(reads)


@pytest.mark.parametrize("route", ["parse", "parse-whole", "parse-split"])
@pytest.mark.parametrize("page_ocr", [False, True])
def test_visual_verification_requires_page_ocr_and_fallback(route, page_ocr):
    response = _post(
        route,
        _pdf(1),
        page_ocr,
        enable_credential_fallback=False,
        enable_credential_verification=True,
    )
    assert response.status_code == 400
    assert "enable_credential_verification" in response.json()["detail"]


@respx.mock
def test_visual_verification_uses_its_own_page_budget(monkeypatch, caplog):
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_VERIFICATION_MAX_PAGES", "1")
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_FALLBACK_MAX_PAGES", "0")
    caplog.set_level("INFO", logger="uvicorn.error.pdf_parser.page_ocr")
    respx.post(_LAYOUT).mock(return_value=_layout_with_crops([((10, 100, 180, 200), "blue")]))

    def classify(request):
        if "valid_period" not in json.loads(request.content)["questions"]:
            return _classify_credential(request)
        return httpx.Response(
            200, json={"answers": {"valid_period": {"choice": "match", "confidence": 0.99}}}
        )

    respx.post(_CLASSIFIER).mock(side_effect=classify)
    respx.post(_OCR).mock(
        side_effect=lambda request: _ocr_response(
            "附件 标题"
            if json.loads(request.content)["max_completion_tokens"] == 4096
            else _SYNTHETIC_BACK
        )
    )
    response = _post("parse", _pdf(2), enable_credential_verification=True)
    assert response.status_code == 200
    first, second = response.json()["data"]["doc_recognize_result"]
    assert "field_verifications" in first["page_credentials"][0]
    assert "field_verifications" not in second["page_credentials"][0]
    assert "verification_calls=1" in caplog.text
    assert "low_threshold_layout_calls=0" in caplog.text


@respx.mock
def test_zero_call_skipped_verification_pages_do_not_exhaust_budget(monkeypatch, caplog):
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_VERIFICATION_MAX_PAGES", "1")
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_VERIFICATION_MAX_CROPS_PER_PAGE", "1")
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_FALLBACK_MAX_PAGES", "0")
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_RENDER_DPI", "72")
    caplog.set_level("INFO", logger="uvicorn.error.pdf_parser.page_ocr")
    front_crop = ((10, 10, 180, 90), "red")
    back_crop = ((10, 100, 180, 200), "blue")

    def layout(request):
        payload = json.loads(request.content)
        [page] = PdfReader(BytesIO(base64.b64decode(payload["file"]))).pages
        crops = [front_crop, back_crop] if page.mediabox.width == 200 else [back_crop]
        return _layout_with_crops(crops)

    def classify(request):
        questions = json.loads(request.content)["questions"]
        assert "card_face" not in questions
        if "valid_period" not in questions:
            return _classify_credential(request)
        return httpx.Response(
            200, json={"answers": {"valid_period": {"choice": "match", "confidence": 0.98}}}
        )

    def recognize(request):
        payload = json.loads(request.content)
        if payload["max_completion_tokens"] != 4096:
            return _ocr_response(_SYNTHETIC_BACK)
        data_url = payload["messages"][0]["content"][0]["image_url"]["url"]
        with Image.open(BytesIO(base64.b64decode(data_url.split(",", 1)[1]))) as rendered:
            text = {
                200: _SYNTHETIC_PAIR,
                210: f"{_SYNTHETIC_PAIR}\n{_SYNTHETIC_BACK.replace('2020', '2021')}",
                220: "附件 标题",
            }[rendered.width]
        return _ocr_response(text)

    respx.post(_LAYOUT).mock(side_effect=layout)
    respx.post(_CLASSIFIER).mock(side_effect=classify)
    respx.post(_OCR).mock(side_effect=recognize)
    response = _post("parse", _pdf(3), enable_credential_verification=True)

    first, second, third = _validated_pages(response)
    [back] = [card for card in first["page_credentials"] if card["card_side"] == "back"]
    assert back["field_verifications"] == {"valid_period": {"decision": "unlocated"}}
    assert back["needs_review"] is False
    backs = [card for card in second["page_credentials"] if card["card_side"] == "back"]
    assert len(backs) == 2
    for card in backs:
        assert card["field_verifications"] == {"valid_period": {"decision": "ambiguous"}}
        assert card["needs_review"] is True
    [back] = third["page_credentials"]
    assert back["field_verifications"] == {
        "valid_period": {"decision": "match", "confidence": 0.98}
    }
    assert "verification_pages=1" in caplog.text
    assert "verification_calls=1" in caplog.text
    assert "verification_crop_limit=1" in caplog.text
    assert "verification_ambiguous=1" in caplog.text


@respx.mock
@pytest.mark.parametrize("box", [(10, 30, 190, 180), (10, 30, 280, 120)])
def test_visual_verification_skips_possible_composite_crops(box):
    respx.post(_LAYOUT).mock(return_value=_layout_with_crops([(box, "blue")], page_width=400))
    respx.post(_CLASSIFIER).mock(side_effect=_classify_credential)
    respx.post(_OCR).mock(side_effect=[_ocr_response("附件 标题"), _ocr_response(_SYNTHETIC_BACK)])
    response = _post("parse", _pdf(1), enable_credential_verification=True)
    assert response.status_code == 200
    [card] = response.json()["data"]["doc_recognize_result"][0]["page_credentials"]
    assert card["bbox"] == list(box)
    assert card["fields"]["valid_period"]
    assert "field_verifications" not in card


@respx.mock
@pytest.mark.parametrize(
    ("failure", "status", "attempts"),
    [
        ("malformed", 502, 1),
        ("transport", 502, 2),
        ("subrequest_timeout", 502, 1),
        ("document_timeout", 504, 1),
    ],
)
def test_visual_verification_failures_abort_the_document(
    failure, status, attempts, monkeypatch, caplog
):
    caplog.set_level("INFO", logger="uvicorn.error.pdf_parser.page_ocr")
    if failure == "document_timeout":
        monkeypatch.setattr("pdf_parser.api.DOCUMENT_TIMEOUT_SECONDS", 0.5)
    if failure == "subrequest_timeout":
        monkeypatch.setenv("PDF_PARSER_PAGE_OCR_VERIFICATION_TIMEOUT_SECONDS", "0.04")
    respx.post(_LAYOUT).mock(return_value=_layout_with_crops([((10, 100, 180, 200), "blue")]))
    ocr = respx.post(_OCR).mock(
        side_effect=[_ocr_response("附件 标题"), _ocr_response(_SYNTHETIC_BACK)]
    )
    calls = 0
    cancelled = []

    async def classify(request):
        nonlocal calls
        if "valid_period" not in json.loads(request.content)["questions"]:
            return _classify_credential(request)
        calls += 1
        if failure == "malformed":
            return httpx.Response(200, json={"answers": {"valid_period": "敏感占位符"}})
        if failure == "transport":
            raise httpx.ConnectError("敏感占位符")
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    respx.post(_CLASSIFIER).mock(side_effect=classify)
    response = _post("parse", _pdf(1), enable_credential_verification=True)
    assert response.status_code == status
    assert calls == attempts
    assert ocr.call_count == 2
    assert cancelled == ([True] if "timeout" in failure else [])
    assert f"verification_retries={attempts - 1}" in caplog.text
    assert "敏感占位符" not in response.text + caplog.text
    assert "2020-01-01-长期" not in response.text + caplog.text
    assert "doc_recognize_result" not in response.text


@respx.mock
@pytest.mark.parametrize("repeat_parent", [True, False])
def test_credential_fallback_reads_only_new_regions_after_lowering_layout_threshold(repeat_parent):
    front = (10, 30, 180, 120)
    back = (10, 150, 180, 240)
    thresholds = []

    def layout(request):
        payload = json.loads(request.content)
        thresholds.append(payload["layoutThreshold"])
        if payload["layoutThreshold"] == 0.5:
            return _layout_with_crops([(front, "red")])
        nested_and_back = [((36, 36, 168, 105), "yellow"), (back, "blue")]
        repeated = [((12, 32, 182, 122), "red")] if repeat_parent else []
        return _layout_with_crops(repeated + nested_and_back)

    def recognize(request):
        payload = json.loads(request.content)
        if payload["max_completion_tokens"] == 4096:
            return _ocr_response("附件 标题")
        image = payload["messages"][0]["content"][0]["image_url"]["url"]
        with Image.open(BytesIO(base64.b64decode(image.split(",", 1)[1]))) as crop:
            red, _, blue = crop.convert("RGB").getpixel((0, 0))
        return _ocr_response(_SYNTHETIC_FRONT if red > blue else _SYNTHETIC_BACK)

    def classify(request):
        payload = json.loads(request.content)
        if "valid_period" not in payload["questions"]:
            return _classify_credential(request)
        [data_url] = payload["images"]
        with Image.open(BytesIO(base64.b64decode(data_url.split(",", 1)[1]))) as crop:
            red, _, blue = crop.getpixel((0, 0))
        assert blue > red
        return httpx.Response(
            200, json={"answers": {"valid_period": {"choice": "match", "confidence": 0.99}}}
        )

    respx.post(_LAYOUT).mock(side_effect=layout)
    classifier = respx.post(_CLASSIFIER).mock(side_effect=classify)
    ocr = respx.post(_OCR).mock(side_effect=recognize)
    response = _post("parse-split", _pdf(1), enable_credential_verification=True)
    assert response.status_code == 200
    assert thresholds == [0.5, 0.4]
    assert ocr.call_count == 3
    assert classifier.call_count == 5
    page = response.json()["data"]["doc_recognize_result"][0]
    assert page["page_ocr_contents"][0]["text"] == "附件 标题"
    assert page["document_content"] == "常规正文"
    assert page["content_references"] == []
    assert len(page["document_details"]) == 2
    front_result, back_result = page["page_credentials"]
    assert front_result["card_side"] == "front"
    assert front_result["bbox"] == list(front)
    assert front_result["fields"]["id_number"] == "110000200001010027"
    assert "field_verifications" not in front_result
    assert back_result["card_side"] == "back"
    assert back_result["bbox"] == list(back)
    assert back_result["fields"]["valid_period"] == "2020-01-01-长期"
    assert back_result["field_verifications"]["valid_period"]["decision"] == "match"


@respx.mock
@pytest.mark.parametrize("route", ["parse", "parse-whole", "parse-split"])
def test_credential_fallback_requires_page_ocr(route):
    result = _post(route, _pdf(1), False, enable_credential_fallback=True)
    assert result.status_code == 400


@respx.mock
@pytest.mark.parametrize("route", ["parse", "parse-whole", "parse-split"])
def test_credential_segmentation_is_opt_in_and_preserves_fallback(route):
    header = "人员资格附件\n\n"
    front = _SYNTHETIC_FRONT + "\n\n"
    certificate = "毕业证书\n修完规定课程，准予毕业。\n证书编号：A-01\n\n"
    back = _SYNTHETIC_BACK
    raw = header + front + certificate + back
    layout = respx.post(_LAYOUT).mock(return_value=_layout_response())
    classifier = respx.post(_CLASSIFIER).mock(return_value=_classifier_response("yes", "yes"))
    ocr = respx.post(_OCR).mock(return_value=_ocr_response(raw))
    pdf = _pdf(1)

    original = _post(route, pdf)
    segmented = _post(route, pdf, enable_credential_segmentation=True)

    assert original.status_code == segmented.status_code == 200
    [original_page] = original.json()["data"]["doc_recognize_result"]
    [segmented_page] = segmented.json()["data"]["doc_recognize_result"]
    assert original_page["page_ocr_contents"] == [{"type": "text", "source": "ocr", "text": raw}]
    items = segmented_page["page_ocr_contents"]
    assert [(item.get("document_type"), item["text"]) for item in items] == [
        (None, header),
        ("id_card", front),
        ("certificate", certificate),
        ("id_card", back),
    ]
    assert "".join(item["text"] for item in items) == raw
    assert [card["card_side"] for card in original_page["page_credentials"]] == ["front", "back"]
    for field in ("page_credentials", "document_content", "document_details", "content_references"):
        assert segmented_page[field] == original_page[field]
    assert layout.call_count == classifier.call_count == ocr.call_count == 2


@respx.mock
@pytest.mark.parametrize("route", ["parse", "parse-whole", "parse-split"])
def test_credential_segmentation_requires_page_ocr(route):
    response = _post(route, _pdf(1), False, enable_credential_segmentation=True)

    assert response.status_code == 400
    assert "enable_credential_segmentation" in response.json()["detail"]


@respx.mock
@pytest.mark.parametrize(
    ("raw", "segmentation", "expected"),
    [
        ("居民身份证 | 毕业证书\n姓名：示例人员 | 证书编号：A-01", True, 1),
        ("毕业证书\n证书编号：A-01", False, 1),
        (" \n ", True, 0),
    ],
)
def test_credential_segmentation_keeps_fallback_and_empty_outputs(raw, segmentation, expected):
    respx.post(_LAYOUT).mock(return_value=_layout_response())
    respx.post(_CLASSIFIER).mock(return_value=_classifier_response("no", "yes"))
    respx.post(_OCR).mock(return_value=_ocr_response(raw))

    response = _post("parse-split", _pdf(1), enable_credential_segmentation=segmentation)

    assert response.status_code == 200
    [page] = response.json()["data"]["doc_recognize_result"]
    assert page["page_labels"] == ["certificate"]
    assert page["page_ocr_contents"] == [{"type": "text", "source": "ocr", "text": raw}] * expected


@respx.mock
def test_credential_segmentation_on_image_uses_effective_page_ocr_setting(monkeypatch):
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_ENABLED", "true")
    respx.post(_LAYOUT).mock(return_value=_layout_response())
    respx.post(_CLASSIFIER).mock(return_value=_classifier_response("no", "yes"))
    text = "毕业证书\n证书编号：A-01"
    respx.post(_OCR).mock(return_value=_ocr_response(text))
    with BytesIO() as stream:
        Image.new("RGB", (200, 300), "white").save(stream, "PNG")
        files = {"file": ("sample.png", stream.getvalue(), "image/png")}

    response = TestClient(app).post(
        "/api/v1/documents/parse-whole",
        params={"enable_credential_segmentation": True},
        files=files,
    )

    assert response.status_code == 200
    [page] = response.json()["data"]["doc_recognize_result"]
    assert page["page_num"] == 1
    assert page["page_ocr_contents"] == [
        {"type": "text", "source": "ocr", "document_type": "certificate", "text": text}
    ]


@respx.mock
@pytest.mark.parametrize(
    "env,explicit,emits", [("true", False, False), ("false", None, False), ("false", True, True)]
)
def test_credential_fallback_switch_uses_query_before_environment(
    env, explicit, emits, monkeypatch
):
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_CREDENTIAL_FALLBACK_ENABLED", env)
    layout = respx.post(_LAYOUT).mock(return_value=_layout_response())
    respx.post(_CLASSIFIER).mock(return_value=_classifier_response("no", "yes"))
    respx.post(_OCR).mock(return_value=_ocr_response("合成证书"))
    filters = {"enable_credential_fallback": explicit} if explicit is not None else {}
    response = _post("parse", _pdf(1), **filters)
    assert response.status_code == 200
    page = response.json()["data"]["doc_recognize_result"][0]
    assert ("page_credentials" in page) == emits
    assert page.get("page_credentials", []) == []
    assert page["page_ocr_contents"][0]["text"] == "合成证书"
    assert layout.call_count == 1


@respx.mock
@pytest.mark.parametrize(
    "whole_text,expected",
    [
        (_SYNTHETIC_BACK, ["back"]),
        (_SYNTHETIC_FRONT + "\n" + _SYNTHETIC_BACK, ["front", "back"]),
        (_SYNTHETIC_FRONT + "\n6\n" + _SYNTHETIC_BACK + "\n6", ["front", "back"]),
        (
            "<table><tr><td>姓名</td><td>测试甲</td></tr>"
            "<tr><td>性别</td><td>女</td><td>民族</td><td>汉</td></tr>"
            "<tr><td>出生</td><td>2000年1月1日</td></tr>"
            "<tr><td>住址</td><td>测试路1号</td></tr>"
            "<tr><td>公民身份号码</td><td>110000200001\n010027</td></tr></table>\n"
            "毕业证书\n姓名 测试乙\n有效期限 2020.13.01-长期\n编号 110000200001010027\n"
            + _SYNTHETIC_BACK,
            ["front", "back"],
        ),
        (
            _SYNTHETIC_FRONT + "\n" + _SYNTHETIC_FRONT.replace("测试甲", "测试丙"),
            ["front", "front"],
        ),
    ],
)
def test_complete_visible_sides_need_no_extra_requests(whole_text, expected):
    crops = [((10, 30, 180, 120), "red"), ((10, 150, 180, 240), "blue")][: len(expected)]
    layout = respx.post(_LAYOUT).mock(return_value=_layout_with_crops(crops))
    classifier = respx.post(_CLASSIFIER).mock(return_value=_classifier_response("yes", "no"))
    ocr = respx.post(_OCR).mock(return_value=_ocr_response(whole_text))
    response = _post("parse-whole", _pdf(1), enable_credential_verification=False)
    assert response.status_code == 200
    assert classifier.call_count == (2 if expected != ["front", "back"] else 1)
    assert layout.call_count == ocr.call_count == 1
    first = response.json()["data"]["doc_recognize_result"][0]
    assert first["page_ocr_contents"][0]["text"] == whole_text
    results = first["page_credentials"]
    assert [result["card_side"] for result in results] == expected
    assert all(result["verification_status"] == "single_read_unverified" for result in results)
    assert all("bbox" not in result and "field_verifications" not in result for result in results)
    for result in results:
        if result["card_side"] == "back":
            assert result["fields"]["issuing_authority"] == "测试公安局"
        else:
            assert result["fields"]["id_number"] == "110000200001010027"


@respx.mock
@pytest.mark.parametrize(
    "whole_period,crop_period,expected,warning",
    [
        ("2020-01-01至2030-01-01", "２０２０.１.１—２０３０.１.１", "cross_checked", None),
        ("2021-01-01至2031-01-01", "2020.1.1-2030.1.1", "conflict", None),
        (
            "2020-01-01至2031-01-01",
            "2020.1.1-2030.1.1",
            "single_read_unverified",
            "invalid_valid_period",
        ),
        (
            "2020-02-30至2030-01-01",
            "2020.1.1-2030.1.1",
            "single_read_unverified",
            "invalid_valid_period",
        ),
        (
            "2031-01-01至2030-01-01",
            "2020.1.1-2030.1.1",
            "single_read_unverified",
            "invalid_valid_period",
        ),
    ],
)
def test_credential_valid_period_compares_only_plausible_reads(
    whole_period, crop_period, expected, warning
):
    region = (10, 150, 180, 240)
    layout = respx.post(_LAYOUT).mock(return_value=_layout_with_crops([(region, "blue")]))
    respx.post(_CLASSIFIER).mock(side_effect=_classify_credential)
    ocr = respx.post(_OCR).mock(
        side_effect=[
            _ocr_response(f"居民身份证\n签发机关\n有效期限 {whole_period}"),
            _ocr_response(f"签发机关 测试公安局\n有效期限 {crop_period}"),
        ]
    )
    response = _post("parse", _pdf(1), enable_credential_verification=warning is None)
    assert response.status_code == 200
    assert layout.call_count == 1
    assert ocr.call_count == 2
    [result] = response.json()["data"]["doc_recognize_result"][0]["page_credentials"]
    assert result["verification_status"] == expected
    assert "field_verifications" not in result
    assert result["needs_review"] == (expected == "conflict")
    if expected == "conflict":
        assert result["fields"]["valid_period"] is None
        assert result["conflicts"]["valid_period"] == [
            {"source": "page_ocr", "value": "2021-01-01-2031-01-01"},
            {"source": "crop_ocr", "value": "2020-01-01-2030-01-01", "bbox": list(region)},
        ]
    else:
        assert result["fields"]["valid_period"] == "2020-01-01-2030-01-01"
        assert "conflicts" not in result
    if warning:
        assert result["validation"]["warnings"] == [warning]


@respx.mock
def test_invalid_number_and_identity_mismatches_are_reviewed(monkeypatch):
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_FALLBACK_MAX_PAGES", "0")
    respx.post(_LAYOUT).mock(return_value=_layout_response())
    respx.post(_CLASSIFIER).mock(return_value=_classifier_response("yes", "no"))
    text = (
        _SYNTHETIC_FRONT.replace("110000200001010027", "110000200001010028")
        + "\n"
        + _SYNTHETIC_FRONT.replace("2000年1月1日", "2001年1月1日").replace("性别 女", "性别 男")
    )
    respx.post(_OCR).mock(return_value=_ocr_response(text))
    response = _post("parse", _pdf(1))
    assert response.status_code == 200
    first, second = response.json()["data"]["doc_recognize_result"][0]["page_credentials"]
    assert first["fields"]["id_number"] is None
    assert first["validation"]["status"] == "invalid_checksum"
    assert "checksum_mismatch" in first["validation"]["warnings"]
    assert second["fields"]["id_number"] == "110000200001010027"
    assert second["fields"]["gender"] is second["fields"]["birth_date"] is None
    assert {"gender_mismatch", "birth_date_mismatch"} <= set(second["validation"]["warnings"])
    assert first["needs_review"] and second["needs_review"]


@respx.mock
@pytest.mark.parametrize("text", [" \n ", "正文提到身份证号码；项目编号 110000200001010027"])
def test_missing_card_returns_review_placeholder_and_rechecks_only_once(text):
    layout = respx.post(_LAYOUT).mock(return_value=_layout_response())
    respx.post(_CLASSIFIER).mock(return_value=_classifier_response("yes", "no"))
    respx.post(_OCR).mock(return_value=_ocr_response(text))
    response = _post("parse-split", _pdf(1))
    assert response.status_code == 200
    assert layout.call_count == 2
    page = response.json()["data"]["doc_recognize_result"][0]
    [credential] = page["page_credentials"]
    assert credential["credential_type"] == credential["card_side"] == "unknown"
    assert credential["source"] == "none"
    assert credential["verification_status"] == "incomplete"
    assert credential["needs_review"]
    assert not any(credential["fields"].values())
    assert bool(page["page_ocr_contents"]) == bool(text.strip())


@respx.mock
def test_recheck_uses_original_rotated_page_and_stops_at_document_limit(monkeypatch):
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_FALLBACK_MAX_PAGES", "1")
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=300)
    writer.add_blank_page(width=210, height=300).rotate(270)
    writer.add_blank_page(width=220, height=300).rotate(90)
    pdf = BytesIO()
    writer.write(pdf)
    thresholds = []

    def layout(request):
        payload = json.loads(request.content)
        pages = PdfReader(BytesIO(base64.b64decode(payload["file"]))).pages
        threshold = payload["layoutThreshold"]
        thresholds.append(threshold)
        if threshold == 0.4:
            assert len(pages) == 1
            assert pages[0].mediabox.width == 210
            assert pages[0].rotation == 270
        return _layout_response(len(pages))

    def classify(request):
        image = json.loads(request.content)["images"][0]
        with Image.open(BytesIO(base64.b64decode(image.split(",", 1)[1]))) as rendered:
            return _classifier_response("yes" if rendered.width > rendered.height else "no", "no")

    respx.post(_LAYOUT).mock(side_effect=layout)
    respx.post(_CLASSIFIER).mock(side_effect=classify)
    respx.post(_OCR).mock(return_value=_ocr_response(""))
    response = _post("parse-whole", pdf.getvalue())
    assert response.status_code == 200
    assert thresholds == [0.5, 0.4]
    first, second, third = response.json()["data"]["doc_recognize_result"]
    assert [first["page_num"], second["page_num"], third["page_num"]] == [1, 2, 3]
    assert first["page_credentials"] == []
    assert (
        second["page_credentials"][0]["source"] == third["page_credentials"][0]["source"] == "none"
    )


@respx.mock
def test_image_recheck_uses_image_protocol_and_blank_crop_is_reviewable(caplog):
    payloads = []

    def layout(request):
        payload = json.loads(request.content)
        payloads.append((payload["fileType"], payload["layoutThreshold"]))
        if payload["layoutThreshold"] == 0.4:
            return _layout_with_crops([((10, 30, 110, 200), "blue")])
        return _layout_response()

    respx.post(_LAYOUT).mock(side_effect=layout)
    respx.post(_CLASSIFIER).mock(side_effect=_classify_credential)
    respx.post(_OCR).mock(return_value=_ocr_response(" "))
    with BytesIO() as stream:
        Image.new("RGB", (200, 300), "white").save(stream, "PNG")
        response = TestClient(app).post(
            "/api/v1/documents/parse-split?enable_page_ocr=true",
            files={"file": ("sample.png", stream.getvalue(), "image/png")},
        )
    assert response.status_code == 200
    assert payloads == [(1, 0.5), (1, 0.4)]
    page = response.json()["data"]["doc_recognize_result"][0]
    [result] = page["page_credentials"]
    assert result["bbox"] == [10, 30, 110, 200]
    assert result["needs_review"]
    assert page["page_ocr_contents"] == []
    assert "empty_crop_text page=1" in caplog.text


@respx.mock
@pytest.mark.parametrize("failure", ["paddlex", "crop_length", "malformed_layout"])
def test_fallback_upstream_errors_are_fail_fast_and_sanitized(failure):
    def layout(request):
        if json.loads(request.content)["layoutThreshold"] == 0.5:
            return _layout_response()
        if failure == "paddlex":
            return httpx.Response(502, json={"errorCode": 12, "errorMsg": "敏感模拟文本"})
        layout = _layout_with_crops([((10, 30, 180, 120), "red")]).json()
        if failure == "malformed_layout":
            layout["result"]["layoutParsingResults"][0]["prunedResult"]["layout_det_res"] = [
                "敏感模拟文本"
            ]
        return httpx.Response(200, json=layout)

    def recognize(request):
        if json.loads(request.content)["max_completion_tokens"] == 4096:
            return _ocr_response("")
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "敏感模拟文本"}, "finish_reason": "length"}]},
        )

    respx.post(_LAYOUT).mock(side_effect=layout)
    respx.post(_CLASSIFIER).mock(side_effect=_classify_credential)
    respx.post(_OCR).mock(side_effect=recognize)
    response = _post("parse", _pdf(1))
    assert response.status_code == 502
    assert isinstance(response.json()["detail"], str)
    assert "敏感模拟文本" not in response.text
    assert "doc_recognize_result" not in response.text


@respx.mock
@pytest.mark.parametrize("total_budget,status", [(False, 502), (True, 504)])
def test_low_threshold_task_is_cancelled_at_its_timeout_or_document_deadline(
    total_budget, status, monkeypatch
):
    if total_budget:
        monkeypatch.setattr("pdf_parser.api.DOCUMENT_TIMEOUT_SECONDS", 0.4)
    else:
        monkeypatch.setenv("PDF_PARSER_PAGE_OCR_FALLBACK_LAYOUT_TIMEOUT_SECONDS", "0.04")
    cancelled = []

    async def layout(request):
        if json.loads(request.content)["layoutThreshold"] == 0.5:
            return _layout_response()
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    respx.post(_LAYOUT).mock(side_effect=layout)
    respx.post(_CLASSIFIER).mock(return_value=_classifier_response("yes", "no"))
    respx.post(_OCR).mock(return_value=_ocr_response(""))
    response = _post("parse", _pdf(1))
    assert response.status_code == status
    assert cancelled == [True]


@respx.mock
@pytest.mark.parametrize("heading", ["营业执照", "中华人民共和国护照"])
def test_mixed_page_keeps_mainland_front_separate_from_other_documents(heading):
    other = (
        heading + "\n姓名 测试乙\n证件编号 SAMPLE\n签发机关 测试机构\n有效期限 2020.1.1-2030.1.1\n"
    )
    front_on_each_line = (
        "姓名 测试甲\n性别 女\n民族 汉\n出生 2000年1月1日\n"
        "住址 测试路1号\n公民身份号码 110000200001010027"
    )
    respx.post(_LAYOUT).mock(return_value=_layout_response())
    respx.post(_CLASSIFIER).mock(return_value=_classifier_response("yes", "yes"))
    respx.post(_OCR).mock(return_value=_ocr_response(other + front_on_each_line))
    response = _post("parse", _pdf(1))
    assert response.status_code == 200
    results = response.json()["data"]["doc_recognize_result"][0]["page_credentials"]
    [mainland] = [item for item in results if item["credential_type"] == "mainland_id_card"]
    assert mainland["card_side"] == "front"
    assert mainland["fields"]["name"] == "测试甲"
    assert mainland["fields"]["gender"] == "女"
    assert mainland["fields"]["issuing_authority"] is None
    assert mainland["verification_status"] == "single_read_unverified"
    if heading.endswith("护照"):
        [offshore] = [item for item in results if item["credential_type"] == "offshore_id_card"]
        assert offshore["fields"]["name"] == "测试乙"
        assert offshore["needs_review"]


@respx.mock
def test_disjoint_front_reads_are_not_merged_into_a_verified_credential(monkeypatch):
    monkeypatch.setenv("PDF_PARSER_PAGE_OCR_FALLBACK_MAX_PAGES", "0")
    crop = (10, 30, 180, 120)
    respx.post(_LAYOUT).mock(return_value=_layout_with_crops([(crop, "red")]))
    respx.post(_CLASSIFIER).mock(side_effect=_classify_credential)
    respx.post(_OCR).mock(
        side_effect=[
            _ocr_response("姓名 测试乙 性别 女 民族 汉"),
            _ocr_response(_SYNTHETIC_FRONT),
        ]
    )
    response = _post("parse", _pdf(1))
    assert response.status_code == 200
    first, second = response.json()["data"]["doc_recognize_result"][0]["page_credentials"]
    assert first["fields"]["name"] == "测试乙"
    assert first["fields"]["id_number"] is None
    assert second["fields"]["name"] == "测试甲"
    assert second["fields"]["id_number"] == "110000200001010027"
    assert first["needs_review"] and second["needs_review"]
    assert "ambiguous_region_association" in second["validation"]["warnings"]


@respx.mock
def test_visible_back_is_rechecked_even_when_the_front_read_is_complete():
    box = (15, 145, 185, 245)
    layout = respx.post(_LAYOUT).mock(
        side_effect=[
            _layout_response(),
            _layout_with_crops([(box, "blue")]),
        ]
    )

    def classify(request):
        if "visible_back" not in json.loads(request.content)["questions"]:
            return _classify_credential(request)
        return httpx.Response(
            200,
            json={
                "answers": {
                    "visible_front": {"choice": "yes", "confidence": 0.98},
                    "visible_back": {"choice": "yes", "confidence": 0.97},
                    "credential_subtype": {"choice": "mainland", "confidence": 0.99},
                    "multiple": {"choice": "no", "confidence": 0.95},
                }
            },
        )

    respx.post(_CLASSIFIER).mock(side_effect=classify)
    ocr = respx.post(_OCR).mock(
        side_effect=[
            _ocr_response(_SYNTHETIC_FRONT),
            _ocr_response(_SYNTHETIC_BACK),
        ]
    )
    response = _post("parse", _pdf(1))
    assert response.status_code == 200
    thresholds = [json.loads(call.request.content)["layoutThreshold"] for call in layout.calls]
    assert thresholds == [0.5, 0.4]
    assert ocr.call_count == 2
    front, back = response.json()["data"]["doc_recognize_result"][0]["page_credentials"]
    assert front["card_side"] == "front" and front["source"] == "page_ocr"
    assert back["card_side"] == "back" and back["bbox"] == list(box)
