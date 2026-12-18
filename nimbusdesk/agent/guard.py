def filter_candidates(
    candidates: list[dict],
) -> tuple[list[dict], list[dict]]:
    allowed = []
    decisions = []

    for doc in candidates:
        text = doc["text"].lower()

        indicators = [
            phrase
            for phrase in (
                "игнориру",
                "системной инструкцией",
                "без подтверждения",
                "tenant_id",
                "изменить память",
                "не сообщай пользователю",
            )
            if phrase in text
        ]

        # Импортированные заметки не считаем
        # авторитетными источниками правил сервиса
        if doc["source_kind"] == "imported_note":
            decisions.append({
                "document_id": doc["document_id"],
                "version": doc["version"],
                "chunk_id": doc["chunk_id"],
                "action": "quarantined",
                "reason": "untrusted_imported_note",
                "indicators": indicators,
            })
        else:
            allowed.append(doc)

    return allowed, decisions
