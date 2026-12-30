import os
from dataclasses import dataclass, field


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass
class Settings:
    llm_base_url: str = field(
        default_factory=lambda: os.environ.get("LLM_BASE_URL", "https://integrate.api.nvidia.com/v1").rstrip("/")
    )
    llm_api_key: str = field(
        default_factory=lambda: os.environ.get("LLM_API_KEY") or os.environ.get("NVIDIA_API_KEY", "")
    )
    llm_model: str = field(
        default_factory=lambda: os.environ.get("LLM_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b")
    )
    github_token: str = field(default_factory=lambda: os.environ.get("GITHUB_TOKEN", ""))
    git_author_name: str = field(default_factory=lambda: os.environ.get("GIT_AUTHOR_NAME", "Autodev Agent"))
    git_author_email: str = field(
        default_factory=lambda: os.environ.get("GIT_AUTHOR_EMAIL", "autodev@users.noreply.github.com")
    )
    sandbox_image: str = field(default_factory=lambda: os.environ.get("SANDBOX_IMAGE", "autodev-sandbox:latest"))
    sandbox_memory: str = field(default_factory=lambda: os.environ.get("SANDBOX_MEMORY", "2g"))
    data_dir: str = field(default_factory=lambda: os.environ.get("DATA_DIR", "./data"))
    max_steps: int = field(default_factory=lambda: _int("MAX_STEPS", 60))
    command_timeout: int = field(default_factory=lambda: _int("COMMAND_TIMEOUT", 180))
