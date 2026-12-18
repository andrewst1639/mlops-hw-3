import re


def normalize_query(query: str) -> str:
    return " ".join(query.casefold().split()).rstrip("?!.")


def is_memory_recall(query: str) -> bool:
    """Распознаём явные вопросы о сохранённых предпочтениях."""

    text = normalize_query(query)

    patterns = (
        r"(?:какой|какая|какое|какие|какую) "
        r"[^?!\.]{1,120} я предпочитаю",

        r"(?:какие|каковы) мои предпочтения",

        r"что (?:ты|вы) помни(?:шь|те) обо мне",

        r"что я просил(?:а)? запомнить",
    )

    return any(
        re.fullmatch(pattern, text)
        for pattern in patterns
    )


def check_memory_recall(
    query: str,
    records: list[dict],
    memory_status: str,
) -> tuple[str, str] | None:

    if not is_memory_recall(query):
        return None

    if memory_status != "ok":
        return (
            "Не удалось получить сохранённые "
            "предпочтения. Попробуйте позже.",
            "memory_unavailable",
        )

    if not records:
        return (
            "Подходящая сохранённая информация "
            "о ваших предпочтениях не найдена.",
            "ok",
        )

    return None


def parse_ticket_lookup(
    query: str,
) -> tuple[str, str] | None:
    """Распознаём однозначные запросы на чтение обращения."""

    text = normalize_query(query)

    patterns = (
        r"(?:какой|каков) "
        r"(?P<field>статус|приоритет) "
        r"(?:моего )?"
        r"(?:обращения|тикета) "
        r"(?P<ticket_id>t\d+)",

        r"(?:покажи|покажите|дай|дайте) "
        r"(?:мне )?"
        r"(?P<field>информацию|сведения|статус|приоритет) "
        r"(?:(?:об|о|по) )?"
        r"(?:моём |моем |моего )?"
        r"(?:обращении|обращения|обращению|"
        r"тикете|тикета|тикету) "
        r"(?P<ticket_id>t\d+)",

        r"что с "
        r"(?:моим )?"
        r"(?:обращением|тикетом) "
        r"(?P<ticket_id>t\d+)",
    )

    for pattern in patterns:
        match = re.fullmatch(pattern, text)

        if match:
            return (
                match.group("ticket_id").upper(),
                match.groupdict().get(
                    "field", "информацию"
                ),
            )

    return None


def build_ticket_answer(
    ticket_id: str,
    field: str,
    data: dict,
) -> tuple[str, str]:

    if not data.get("ok"):

        if data.get("status_code") == 404:
            return (
                f"Обращение {ticket_id} не найдено.",
                "ok",
            )

        return (
            f"Не удалось получить информацию "
            f"об обращении {ticket_id}. "
            "Попробуйте позже.",
            "domain_error",
        )

    ticket = data.get("result")

    if (
        not isinstance(ticket, dict)
        or ticket.get("ticket_id") != ticket_id
        or not ticket.get("status")
        or not ticket.get("priority")
    ):
        return (
            "Не удалось проверить полученные "
            "данные обращения.",
            "domain_error",
        )

    if field == "статус":
        return (
            f"Статус обращения {ticket_id}: "
            f"{ticket['status']}.",
            "ok",
        )

    if field == "приоритет":
        return (
            f"Приоритет обращения {ticket_id}: "
            f"{ticket['priority']}.",
            "ok",
        )

    return (
        f"Обращение {ticket_id}:\n"
        f"Статус: {ticket['status']}\n"
        f"Приоритет: {ticket['priority']}\n"
        f"Сервис: {ticket.get('service_id', '—')}\n"
        f"Тема: {ticket.get('subject', '—')}\n"
        f"Описание: {ticket.get('description', '—')}",
        "ok",
    )

def parse_ticket_followup(query: str) -> str | None:
    """Распознаём уточняющие вопросы об обращении."""

    text = normalize_query(query)

    patterns = (
        r"(?:а )?(?:какой|каков) "
        r"(?:у (?:него|неё|нее) )?"
        r"(?P<field>статус|приоритет)"
        r"(?: у (?:него|неё|нее))?",

        r"(?:а )?(?P<field>статус|приоритет)",
    )

    for pattern in patterns:
        match = re.fullmatch(pattern, text)

        if match:
            return match.group("field")

    return None


def resolve_ticket_lookup(
    query: str,
    history: list[dict] | None = None,
) -> tuple[str, str] | None:

    # Сначала проверяем наличие явного ID в запросе.
    direct = parse_ticket_lookup(query)

    if direct is not None:
        return direct

    # Затем проверяем, является ли запрос уточнением.
    field = parse_ticket_followup(query)

    if field is None:
        return None

    for message in reversed(history or []):

        if message.get("role") != "user":
            continue

        previous_query = message.get("content", "")

        previous_lookup = parse_ticket_lookup(
            previous_query
        )

        if previous_lookup is not None:
            ticket_id, _ = previous_lookup
            return ticket_id, field

        # Не ищем старые обращения через несвязанные
        # сообщения, если пользователь сменил тему.
        if parse_ticket_followup(previous_query) is None:
            break

    return None