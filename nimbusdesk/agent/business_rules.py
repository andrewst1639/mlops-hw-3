import re
from decimal import Decimal


SIZE_PATTERN = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(ГиБ|МиБ|GiB|MiB)\b",
    re.IGNORECASE,
)


def to_mib(value: str, unit: str) -> Decimal:
    amount = Decimal(value.replace(",", "."))

    if unit.lower() in {"гиб", "gib"}:
        return amount * 1024

    return amount


def check_upload_feasibility(
    query: str,
    account: dict | None,
    documents: list[dict],
) -> str | None:
    if account is None:
        return None

    text = query.lower()

    # Обрабатываем только явные вопросы о возможности загрузки.
    if "загруз" not in text:
        return None

    if not any(
        word in text
        for word in (
            "могу", "можно", "получится",
            "допустимо", "возможно",
        )
    ):
        return None

    # Составные запросы оставляем языковой модели.
    if query.count("?") > 1 or any(
        phrase in text
        for phrase in (
            "а также", "и почему", "и какой",
            "и сколько", "инцидент", "обращение",
        )
    ):
        return None

    sizes = SIZE_PATTERN.findall(query)

    if len(sizes) != 1:
        return None

    file_size = to_mib(*sizes[0])
    plan = account.get("plan")

    if not plan:
        return None

    limit_doc = next(
        (
            doc for doc in documents
            if doc["document_id"] == "upload_limits"
            and doc.get("source_kind") == "manual"
        ),
        None,
    )

    if limit_doc is None:
        return None

    # Получаем ограничение из найденного документа,
    # а не из заранее заданной таблицы тарифов.
    pattern = (
        rf"\b{re.escape(plan)}\s*[—–:-]\s*"
        r"(\d+(?:[.,]\d+)?)\s*(ГиБ|МиБ|GiB|MiB)\b"
    )

    limit_match = re.search(
        pattern,
        limit_doc["text"],
        re.IGNORECASE,
    )

    if limit_match is None:
        return None

    file_limit = to_mib(*limit_match.groups())

    free_space = (
        Decimal(str(account["storage_limit_gib"]))
        - Decimal(str(account["storage_used_gib"]))
    ) * 1024

    free_space = max(Decimal(0), free_space)

    within_file_limit = file_size <= file_limit
    within_storage_quota = file_size <= free_space

    citation = (
        f"[doc:{limit_doc['document_id']}:"
        f"{limit_doc['version']}:"
        f"{limit_doc['chunk_id']}]"
    )

    details = (
        f"Ваш тариф: {plan}. "
        f"Размер файла: {file_size:f} МиБ. "
        f"Максимальный размер одного файла: "
        f"{file_limit:f} МиБ {citation}. "
        f"Свободное место: {free_space / 1024:f} ГиБ."
    )

    if not within_file_limit:
        return (
            "Нет, размер файла превышает допустимый лимит. "
            + details
        )

    if not within_storage_quota:
        return (
            "Нет, недостаточно свободного места в хранилище. "
            + details
        )

    return (
        "Да, файл соответствует ограничениям размера и квоты. "
        + details
        + " Текущий статус сервиса проверяется отдельно."
    )