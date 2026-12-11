from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from .models import Model, Rect
from .features import Features


class NetworkConfig(Model):
    mode: Literal["offline", "local_only"] = "offline"
    allow_external_network: Literal[False] = False
    allow_loopback: bool = False
    allow_cloud_fallback: Literal[False] = False
    telemetry_enabled: Literal[False] = False
    allowed_endpoints: list[str] = Field(default_factory=lambda: ["http://127.0.0.1:11434"])

    @model_validator(mode="after")
    def coherent(self):
        if self.allow_loopback != (self.mode == "local_only"):
            raise ValueError("Loopback must be explicitly enabled only in local_only mode")
        return self


class AgentConfig(Model):
    name: str = "Local Computer Agent"
    default_engine: Literal["rule_based", "local_ai"] = "rule_based"
    max_steps: int = Field(default=100, ge=1, le=10000)
    timeout: float = Field(default=120, gt=0, le=86400)
    history_limit: int = Field(default=200, ge=1, le=10000)


class LocalAIConfig(Model):
    enabled: bool = False
    endpoint: str = "http://127.0.0.1:11434"
    model: str | None = None
    timeout: float = Field(default=10, gt=0, le=300)
    # Required acknowledgement: the separately managed Ollama service is local-only.
    local_only_attested: bool = False


class ExecutionTimingConfig(Model):
    local_task_delay_seconds: float = Field(default=1, ge=0, le=60)
    network_poll_interval_seconds: float = Field(default=2, gt=0, le=60)
    build_poll_interval_seconds: float = Field(default=5, ge=3, le=60)
    max_poll_interval_seconds: float = Field(default=10, gt=0, le=120)
    vision_min_interval_seconds: float = Field(default=5, ge=0, le=120)
    adaptive_polling: bool = True


class VisionConfig(Model):
    provider: Literal["none", "ollama"] = "none"
    model: str = "qwen3-vl:4b"
    inference_timeout_seconds: float = Field(default=45, gt=0, le=120)
    network_stall_analysis_seconds: float = Field(default=15, gt=0, le=300)
    analyze_every_step: bool = False
    analyze_on_error: bool = True
    analyze_on_timeout: bool = True
    analyze_on_unknown_state: bool = True
    analyze_on_network_completion: bool = True
    skip_unchanged_screen: bool = True
    max_concurrent_requests: int = Field(default=1, ge=1, le=1)


class AutomationConfig(Model):
    movement_duration: float = Field(default=0.2, ge=0, le=5)
    click_interval: float = Field(default=0.12, ge=0, le=2)
    typing_interval: float = Field(default=0.02, ge=0, le=1)
    application_allowlist: list[str] = Field(default_factory=list)
    application_blocklist: list[str] = Field(default_factory=lambda: ["Terminal", "iTerm2", "Script Editor"])


class ObservationConfig(Model):
    enable_ocr: bool = True
    enable_accessibility: bool = True
    enable_template_matching: bool = True
    region: Rect | None = None
    max_image_width: int | None = Field(default=None, ge=320)


class OCRConfig(Model):
    provider: Literal["apple_vision", "tesseract", "none"] = "apple_vision"
    enabled: bool = True
    required: bool = True
    confidence_threshold: float = Field(default=0.8, ge=0, le=1)


class ExecutionConfig(Model):
    dry_run: bool = False
    verify_actions: Literal[True] = True
    save_screenshots: bool = False
    stop_on_repeated_failure: Literal[True] = True
    require_start_confirmation: bool = False


class SecurityConfig(Model):
    allow_shell_commands: Literal[False] = False
    allow_cloud_api: Literal[False] = False
    require_sensitive_confirmation: Literal[True] = True
    emergency_stop_enabled: Literal[True] = True


class LoggingConfig(Model):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    directory: str = "logs"
    redact_sensitive_data: Literal[True] = True


class ReportingConfig(Model):
    output_directory: str = "artifacts"


class Config(Model):
    features: Features = Field(default_factory=Features)
    flutter_ipa: dict = Field(default_factory=dict)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    network: NetworkConfig = Field(default_factory=NetworkConfig)
    local_ai: LocalAIConfig = Field(default_factory=LocalAIConfig)
    execution_timing: ExecutionTimingConfig = Field(default_factory=ExecutionTimingConfig)
    vision: VisionConfig = Field(default_factory=VisionConfig)
    automation: AutomationConfig = Field(default_factory=AutomationConfig)
    observation: ObservationConfig = Field(default_factory=ObservationConfig)
    ocr: OCRConfig = Field(default_factory=OCRConfig)
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    reporting: ReportingConfig = Field(default_factory=ReportingConfig)

    @model_validator(mode="after")
    def coherent(self):
        if self.agent.default_engine == "local_ai" and not self.local_ai.enabled:
            raise ValueError("Local AI must be explicitly enabled")
        if self.local_ai.enabled and self.network.mode != "local_only":
            raise ValueError("Local AI requires explicit local_only network policy")
        if self.vision.provider == "ollama" and self.network.mode != "local_only":
            raise ValueError("Ollama vision requires explicit local_only network policy")
        return self

    @classmethod
    def load(cls, path: Path | None = None):
        if path is None:
            return cls()
        import yaml
        return cls.model_validate(yaml.safe_load(path.read_text()) or {})
