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


def _pdf(page_count: int) -> bytes:
    writer = PdfWriter()
    for index in range(page_count):
        writer.add_blank_page(width=200 + index * 10, height=300)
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


def _classifier_response(identity: str, certificate: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "answers": {
                "id_card": {"choice": identity, "confidence": 0.95},
                "electronic_credential": {"choice": "no", "confidence": 0.95},
                "certificate": {"choice": certificate, "confidence": 0.96},
            }
        },
    )


def _ocr_response(text: str) -> httpx.Response:
    return httpx.Response(
        200, json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}
    )


def _post(route: str, content: bytes, page_ocr: bool | None = True) -> httpx.Response:
    return TestClient(app).post(
        f"/api/v1/documents/{route}",
        params={} if page_ocr is None else {"enable_page_ocr": page_ocr},
        files={"file": ("sample.pdf", content, "application/pdf")},
    )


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
    assert classifier.call_count == 2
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
@pytest.mark.parametrize("finish_reason,choice_count", [("stop", 2), ("content_filter", 1)])
def test_incomplete_page_ocr_result_fails_before_delivery(finish_reason, choice_count):
    respx.post(_LAYOUT).mock(return_value=_layout_response())
    respx.post(_CLASSIFIER).mock(return_value=_classifier_response("yes", "no"))
    choice = {"message": {"content": "敏感模拟文本"}, "finish_reason": finish_reason}
    respx.post(_OCR).mock(
        return_value=httpx.Response(200, json={"choices": [choice] * choice_count})
    )
    response = _post("parse", _pdf(1))
    assert response.status_code == 502
    assert "敏感模拟文本" not in response.text
