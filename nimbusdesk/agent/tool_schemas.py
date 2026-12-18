from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ServiceId = Literal["upload", "search", "auth"]

class ToolArguments(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        str_strip_whitespace=True,
    )


class SearchKnowledgeArgs(ToolArguments):
    query: str = Field(min_length=1, max_length=1200)


class GetAccountArgs(ToolArguments):
    pass


class GetServiceStatusArgs(ToolArguments):
    service_id: ServiceId = Field(
        description=(
            "Идентификатор сервиса: "
            "upload — загрузка файлов; "
            "search — поиск файлов; "
            "auth — вход и авторизация."
        )
    )

    region: str | None = Field(
        default=None,
        pattern=r"^[a-zA-Z0-9_-]+$",
        max_length=64,
    )


class GetTicketArgs(ToolArguments):
    ticket_id: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[a-zA-Z0-9_-]+$",
    )

class CreateTicketArgs(ToolArguments):
    service_id: ServiceId = Field(
        description=(
            "Сервис, к которому относится обращение: "
            "upload, search или auth."
        )
    )

    subject: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=2000)

    priority: Literal["P1", "P2", "P3"]


TOOL_MODELS = {
    "search_knowledge": SearchKnowledgeArgs,
    "get_account": GetAccountArgs,
    "get_service_status": GetServiceStatusArgs,
    "get_ticket": GetTicketArgs,
    "create_ticket": CreateTicketArgs,
}


TOOL_DESCRIPTIONS = {
    "search_knowledge": (
        "Найти актуальную информацию в документации NimbusDesk: "
        "тарифы, ограничения размера одного файла, "
        "квоты, правила, инструкции и возможности. "
        "Используй совместно с get_account, когда необходимо "
        "проверить применимость ограничений к аккаунту пользователя."
    ),

    "get_account": (
        "Получить текущий тариф, регион, квоту и занятость "
        "хранилища аккаунта пользователя. "
        "Не содержит максимального размера одного файла. "
        "Для получения ограничений тарифа используй "
        "search_knowledge."
    ),

    "get_service_status": (
        "Получить текущий статус сервиса и сведения об инциденте. "
        "Допустимые сервисы: upload — загрузка файлов, "
        "search — поиск файлов, auth — авторизация. "
        "Если регион не указан, используется регион аккаунта."
    ),

    "get_ticket": (
        "Получить информацию об обращении по его идентификатору. "
        "Доступ ограничен правами текущего пользователя."
    ),

    "create_ticket": (
        "Подготовить предложение о создании нового обращения. "
        "Фактическое создание требует подтверждения пользователя."
    ),
}


def get_tool_definitions() -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": TOOL_DESCRIPTIONS[name],
                "parameters": model.model_json_schema(),
            },
        }
        for name, model in TOOL_MODELS.items()
    ]