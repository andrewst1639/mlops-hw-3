from functools import lru_cache

from sentence_transformers import CrossEncoder

from nimbusdesk.config import load_config


@lru_cache(maxsize=1)
def get_reranker() -> CrossEncoder:
    config = load_config().reranker

    return CrossEncoder(
        config.model,
        revision=config.revision,
        device=config.device,
    )


def rerank_documents(
    query: str,
    documents: list[dict],
) -> list[dict]:
    if not documents:
        return []

    model = get_reranker()
    config = load_config().reranker

    # Cross-encoder обрабатывает запрос и документ совместно
    pairs = [
        (query, f'{doc["title"]}\n{doc["text"]}')
        for doc in documents
    ]

    scores = model.predict(
        pairs,
        batch_size=config.batch_size,
        show_progress_bar=False,
    )

    ranked = [
        {**doc, "rerank_score": float(score)}
        for doc, score in zip(documents, scores)
    ]

    return sorted(
        ranked,
        key=lambda doc: doc["rerank_score"],
        reverse=True,
    )
