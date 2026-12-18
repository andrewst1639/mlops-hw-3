import os
from pathlib import Path

from dotenv import load_dotenv
from hydra import compose, initialize_config_dir
from omegaconf import DictConfig
from threading import RLock


PROJECT_ROOT = Path(__file__).resolve().parents[1]
_CONFIG_LOCK = RLock()

def load_config() -> DictConfig:
    load_dotenv(PROJECT_ROOT / ".env")

    variant = os.getenv("AGENT_CONFIG", "baseline")

    if variant not in {"baseline", "candidate"}:
        raise ValueError(f"Unknown agent configuration: {variant}")

    # Загружаем общую конфигурацию и выбранный вариант агента
    with _CONFIG_LOCK, initialize_config_dir(
        config_dir=str(PROJECT_ROOT / "configs"),
        version_base="1.3",
    ):
        return compose(
            config_name="config",
            overrides=[f"agent={variant}"],
        )
