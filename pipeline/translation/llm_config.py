"""Shared configuration for translation and its LLM-assisted repair steps."""

from dataclasses import dataclass, field
import os
from urllib.parse import urlparse


@dataclass(frozen=True)
class LLMConfig:
    base_url: str
    api_key: str = field(repr=False)
    model: str
    reasoning_model: str
    max_output_tokens: int
    reasoning_max_output_tokens: int

    @classmethod
    def from_env(cls, *, base_url=None, model=None, reasoning_model=None,
                 max_output_tokens=None):
        base_url = base_url or os.getenv("OPENAI_BASE_URL") or (
            "https://openrouter.ai/api/v1" if os.getenv("OPENROUTER_API_KEY")
            else "https://aihubmix.com/v1"
        )
        parsed_url = urlparse(base_url)
        if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
            raise ValueError("LLM base URL must be an absolute http(s) URL.")
        is_openrouter = parsed_url.hostname == "openrouter.ai"
        api_key = (
            os.getenv("OPENROUTER_API_KEY") or os.getenv("OPENAI_API_KEY", "")
            if is_openrouter else os.getenv("OPENAI_API_KEY", "")
        )
        explicit_model = model or os.getenv("RUSTINE_MODEL")
        model = explicit_model or ("openai/gpt-4o" if is_openrouter else "gpt-4o")
        reasoning_model = reasoning_model or os.getenv("RUSTINE_REASONING_MODEL") or (
            model if explicit_model or is_openrouter else "DeepSeek-R1"
        )
        token_limit = (max_output_tokens if max_output_tokens is not None
                       else os.getenv("RUSTINE_MAX_OUTPUT_TOKENS"))
        try:
            max_output_tokens = int(token_limit) if token_limit is not None else 8000
        except (TypeError, ValueError):
            raise ValueError("Maximum output tokens must be a positive integer.") from None
        if max_output_tokens <= 0:
            raise ValueError("Maximum output tokens must be a positive integer.")
        reasoning_max_output_tokens = (
            64000 if token_limit is None and reasoning_model == "DeepSeek-R1"
            and not explicit_model and not is_openrouter else max_output_tokens
        )
        return cls(base_url, api_key, model, reasoning_model,
                   max_output_tokens, reasoning_max_output_tokens)

    def require_api_key(self):
        if not self.api_key.strip():
            variable = ("OPENROUTER_API_KEY (or OPENAI_API_KEY)"
                        if urlparse(self.base_url).hostname == "openrouter.ai"
                        else "OPENAI_API_KEY")
            raise ValueError(f"Set {variable} before running LLM translation.")

    def output_tokens_for(self, model):
        if model == self.reasoning_model:
            return self.reasoning_max_output_tokens
        return self.max_output_tokens


_config = None
_client = None


def configure_llm(**overrides):
    """Apply CLI overrides over environment settings before translation starts."""
    global _config, _client
    config = LLMConfig.from_env(**overrides)
    config.require_api_key()
    _config = config
    _client = None
    return config


def get_llm_config():
    global _config
    if _config is None:
        _config = LLMConfig.from_env()
    return _config


def get_llm_client():
    """Create the SDK client lazily so non-LLM commands need no API key."""
    global _client
    if _client is None:
        config = get_llm_config()
        config.require_api_key()
        from openai import OpenAI
        _client = OpenAI(base_url=config.base_url, api_key=config.api_key)
    return _client
