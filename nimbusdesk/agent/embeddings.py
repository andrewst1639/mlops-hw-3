from functools import lru_cache

import numpy as np
from sentence_transformers import SentenceTransformer

from nimbusdesk.config import load_config


@lru_cache(maxsize=1)
def get_embedding_model() -> SentenceTransformer:
    config = load_config().embedding

    return SentenceTransformer(
        config.model,
        revision=config.revision,
        device=config.device,
    )


def embed_documents(texts: list[str]) -> np.ndarray:
    model = get_embedding_model()
    config = load_config().embedding

    return model.encode(
        [f"passage: {text}" for text in texts],
        batch_size=config.batch_size,
        normalize_embeddings=True,
        convert_to_numpy=True,
        show_progress_bar=False,
    )


def embed_query(query: str) -> np.ndarray:
    model = get_embedding_model()

    return model.encode(
        f"query: {query}",
        normalize_embeddings=True,
        convert_to_numpy=True,
        show_progress_bar=False,
    )
