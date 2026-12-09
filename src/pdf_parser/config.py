from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PDF_PARSER_",
        env_file=".env",
        extra="ignore",
    )

    endpoint: str = "http://192.168.0.194:8080"
    timeout_seconds: float = Field(default=120.0, gt=0)
    retries: int = Field(default=2, ge=0, le=10)
    concurrency: int = Field(default=1, ge=1, le=16)
    use_layout_detection: bool = True
    layout_threshold: float = Field(default=0.5, ge=0, le=1)
    trust_env: bool = False
    id_card_enabled: bool = False
    systemone_endpoint: str = ""
    systemone_model: str = "vllm-sr/d3-flash"
    systemone_threshold: float = Field(default=0.5, ge=0, le=1)
    systemone_concurrency: int = Field(default=8, ge=1, le=32)
    systemone_max_image_side: int = Field(default=336, ge=128, le=2000)
    systemone_timeout_seconds: float = Field(default=5.0, gt=0)
    id_card_min_long_side: int = Field(default=150, ge=0)
    id_card_min_short_side: int = Field(default=80, ge=0)
    vlm_endpoint: str = ""
    vlm_model: str = "PaddleOCR-VL-1.8-0.9B"
    id_card_ocr_concurrency: int = Field(default=4, ge=1, le=16)
    id_card_ocr_timeout_seconds: float = Field(default=15.0, gt=0)
    id_card_max_tokens: int = Field(default=512, ge=64, le=4096)
    page_ocr_enabled: bool = False
    page_ocr_render_dpi: int = Field(default=180, ge=72, le=300)
    page_ocr_render_concurrency: int = Field(default=2, ge=1, le=8)
    page_ocr_classification_max_image_side: int = Field(default=1536, ge=256, le=4096)
    page_ocr_classification_concurrency: int = Field(default=4, ge=1, le=16)
    page_ocr_classification_timeout_seconds: float = Field(default=10.0, gt=0)
    page_ocr_identity_threshold: float = Field(default=0.75, ge=0, le=1)
    page_ocr_electronic_threshold: float = Field(default=0.60, ge=0, le=1)
    page_ocr_certificate_threshold: float = Field(default=0.80, ge=0, le=1)
    page_ocr_max_image_side: int = Field(default=2048, ge=256, le=4096)
    page_ocr_concurrency: int = Field(default=2, ge=1, le=16)
    page_ocr_timeout_seconds: float = Field(default=100, gt=0)
    page_ocr_retries: int = Field(default=1, ge=0, le=3)
    page_ocr_max_tokens: int = Field(default=4096, ge=64, le=8192)

    page_ocr_credential_fallback_enabled: bool = True
    page_ocr_fallback_layout_threshold: float = Field(default=0.4, ge=0, le=1)
    page_ocr_fallback_layout_timeout_seconds: float = Field(default=30, gt=0)
    page_ocr_fallback_max_pages: int = Field(default=8, ge=0, le=100)
    page_ocr_fallback_crop_timeout_seconds: float = Field(default=20, gt=0)
    page_ocr_fallback_crop_max_tokens: int = Field(default=768, ge=64, le=4096)

    page_ocr_credential_verification_enabled: bool = False
    page_ocr_verification_max_image_side: int = Field(default=1024, ge=512, le=4096)
    page_ocr_verification_threshold: float = Field(default=0.75, ge=0, le=1)
    page_ocr_verification_timeout_seconds: float = Field(default=10, gt=0)
    page_ocr_verification_retries: int = Field(default=1, ge=0, le=1)
    page_ocr_verification_max_pages: int = Field(default=8, ge=0, le=100)
    page_ocr_verification_max_crops_per_page: int = Field(default=4, ge=0, le=16)

    @property
    def inference_url(self) -> str:
        return f"{self.endpoint.rstrip('/')}/layout-parsing"

    @property
    def health_url(self) -> str:
        return f"{self.endpoint.rstrip('/')}/health"
