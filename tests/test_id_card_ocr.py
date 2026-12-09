from __future__ import annotations

import asyncio
import base64
import json
from io import BytesIO

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter

from pdf_parser.api import app
from pdf_parser.clients.systemone import SystemOneClient
from pdf_parser.clients.vlm import VlmOcrClient
from pdf_parser.config import Settings
from pdf_parser.errors import SystemOneError, VlmOcrError
from pdf_parser.id_card_ocr import IdCardEnhancer
from pdf_parser.models import ParseResponse, ResultData

_SYSTEMONE = "http://classifier/v1/systemone"
_VLM = "http://ocr"
_VLM_COMPLETIONS = f"{_VLM}/v1/chat/completions"


def _image(width: int, height: int) -> bytes:
    with BytesIO() as stream:
        Image.new("RGB", (width, height), "white").save(stream, format="PNG")
        return stream.getvalue()


def _classification(choice: str, confidence: float = 0.95) -> httpx.Response:
    return httpx.Response(
        200, json={"answers": {"doc_type": {"choice": choice, "confidence": confidence}}}
    )


def _settings(**options) -> Settings:
    return Settings(systemone_endpoint=_SYSTEMONE, vlm_endpoint=_VLM, **options)


@pytest.mark.asyncio
async def test_enhancer_sends_small_jpeg_to_classifier_and_original_to_ocr():
    original = _image(640, 320)
    encoded = base64.b64encode(original).decode()
    tiny = base64.b64encode(_image(60, 30)).decode()
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        payload = json.loads(request.content)
        if str(request.url) == _SYSTEMONE:
            assert payload["state"]
            assert payload["request_id"]
            assert set(payload["questions"]["doc_type"]["criteria"]) == {
                "id_card",
                "id_card_offshore",
                "other",
            }
            image = payload["images"][0]
            assert image.startswith("data:image/jpeg;base64,")
            with Image.open(BytesIO(base64.b64decode(image.split(",", 1)[1]))) as thumbnail:
                assert thumbnail.format == "JPEG"
                assert thumbnail.size == (336, 168)
            return _classification("id_card")
        assert payload["max_completion_tokens"] == 512
        image_part, text_part = payload["messages"][0]["content"]
        assert image_part["image_url"]["url"] == f"data:image/png;base64,{encoded}"
        assert text_part["text"] == "OCR:"
        return httpx.Response(200, json={"choices": [{"message": {"content": "姓名样例"}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        enhancer = IdCardEnhancer(_settings(), client)
        cards = await enhancer.recognize_page(
            {
                "markdown": {
                    "images": {
                        "imgs/img_in_image_box_10_20_650_340.png": encoded,
                        "imgs/img_in_image_box_0_0_60_30.png": tiny,
                        "imgs/img_in_seal_box_0_0_200_100.png": encoded,
                    }
                }
            }
        )
    assert seen == [_SYSTEMONE, _VLM_COMPLETIONS]
    assert len(cards) == 1
    assert cards[0].bbox == (10, 20, 650, 340)


@pytest.mark.parametrize(("choice", "confidence"), [("other", 0.9), ("id_card", 0.49)])
@pytest.mark.asyncio
async def test_classifier_filters_other_and_low_confidence_images(choice, confidence):
    def handler(_request):
        return _classification(choice, confidence)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await SystemOneClient(_settings(), client).classify("synthetic") is None


@pytest.mark.asyncio
async def test_classifier_total_timeout_and_cancel_are_distinct():
    async def handler(_request):
        await asyncio.sleep(10)
        return _classification("other")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        classifier = SystemOneClient(_settings(systemone_timeout_seconds=0.01), client)
        with pytest.raises(SystemOneError, match="请求超时"):
            await classifier.classify("synthetic")
        task = asyncio.create_task(classifier.classify("synthetic"))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_visual_verification_sends_multiple_fields_in_one_request():
    questions = {"valid_period": "核对合成期限", "issuing_authority": "核对合成机构"}
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        payload = json.loads(request.content)
        assert payload["images"] == ["synthetic"]
        assert set(payload["questions"]) == set(questions)
        assert payload["questions"]["issuing_authority"]["instructions"] == "核对合成机构"
        return httpx.Response(
            200,
            json={
                "answers": {
                    "valid_period": {"choice": "match", "confidence": 0.90},
                    "issuing_authority": {"choice": "match", "confidence": 0.60},
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        answers = await SystemOneClient(_settings(), client).verify_credential_fields(
            "synthetic", questions, page_num=1, on_retry=lambda: pytest.fail("unexpected retry")
        )
    assert len(calls) == 1
    assert answers["valid_period"].decision == "match"
    assert answers["issuing_authority"].decision == "unclear"
    assert answers["issuing_authority"].confidence == 0.60


@pytest.mark.asyncio
async def test_ocr_retries_transport_failure_but_never_exposes_response_body():
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            raise httpx.ConnectError("synthetic transport failure")
        return httpx.Response(503, text="synthetic private response")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(VlmOcrError, match=r"HTTP 503") as error:
            await VlmOcrClient(_settings(retries=5), client).recognize("synthetic")
    assert len(requests) == 2
    assert "synthetic" not in str(error.value)


@pytest.mark.parametrize("route", ["parse", "parse-whole", "parse-split"])
@pytest.mark.parametrize(
    ("setting", "query", "enabled"),
    [("true", "false", False), ("false", "true", True), ("true", None, True), (None, None, False)],
)
def test_request_switch_overrides_environment_for_image_upload(
    monkeypatch, route, setting, query, enabled
):
    if setting is None:
        monkeypatch.delenv("PDF_PARSER_ID_CARD_ENABLED", raising=False)
    else:
        monkeypatch.setenv("PDF_PARSER_ID_CARD_ENABLED", setting)

    async def fake_parse_image(_path, settings):
        assert settings.id_card_enabled is enabled
        return ParseResponse(data=ResultData(doc_recognize_result=[]))

    monkeypatch.setattr("pdf_parser.api.parse_image", fake_parse_image)
    response = TestClient(app).post(
        f"/api/v1/documents/{route}",
        params={} if query is None else {"enable_id_card_ocr": query},
        files={"file": ("page.png", _image(20, 20), "image/png")},
    )
    assert response.status_code == 200


@pytest.mark.parametrize("fail_classifier", [False, True])
@respx.mock
def test_enabled_split_overlaps_pending_part_and_maps_classifier_timeout(
    monkeypatch, fail_classifier
):
    paddlex = "http://paddlex"
    monkeypatch.setenv("PDF_PARSER_ENDPOINT", paddlex)
    monkeypatch.setenv("PDF_PARSER_SYSTEMONE_ENDPOINT", _SYSTEMONE)
    monkeypatch.setenv("PDF_PARSER_VLM_ENDPOINT", _VLM)
    monkeypatch.setenv("PDF_PARSER_SYSTEMONE_TIMEOUT_SECONDS", "0.5")
    second_started = asyncio.Event()
    classification_started = asyncio.Event()
    cancelled = False
    encoded = base64.b64encode(_image(220, 120)).decode()

    async def parse_part(request: httpx.Request) -> httpx.Response:
        nonlocal cancelled
        payload = json.loads(request.content)
        page = {"prunedResult": {"width": 300, "height": 300}}
        if payload["logId"] == "pdf-parser-page-1":
            page["markdown"] = {"images": {"img_in_image_box_0_0_220_120.png": encoded}}
        else:
            second_started.set()
            try:
                await asyncio.wait_for(classification_started.wait(), timeout=2)
                if fail_classifier:
                    await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled = True
                raise
        return httpx.Response(
            200, json={"errorCode": 0, "result": {"layoutParsingResults": [page]}}
        )

    async def classify(_request):
        await asyncio.wait_for(second_started.wait(), timeout=2)
        classification_started.set()
        if fail_classifier:
            await asyncio.sleep(10)
        return _classification("id_card")

    respx.post(f"{paddlex}/layout-parsing").mock(side_effect=parse_part)
    respx.post(_SYSTEMONE).mock(side_effect=classify)
    ocr = respx.post(_VLM_COMPLETIONS).mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"content": "姓名样例"}}]})
    )
    writer = PdfWriter()
    writer.add_blank_page(width=300, height=300)
    writer.add_blank_page(width=300, height=300)
    with BytesIO() as stream:
        writer.write(stream)
        response = TestClient(app).post(
            "/api/v1/documents/parse-split?enable_id_card_ocr=true",
            files={"file": ("test.pdf", stream.getvalue(), "application/pdf")},
        )

    if fail_classifier:
        assert response.status_code == 502
        assert response.json() == {"detail": "systemone 请求超时"}
        assert cancelled
        assert not ocr.called
    else:
        assert response.status_code == 200
        pages = response.json()["data"]["doc_recognize_result"]
        assert [page["page_num"] for page in pages] == [1, 2]
        assert pages[0]["content_references"][0]["target_id"] == "page-1-id-card-1"
