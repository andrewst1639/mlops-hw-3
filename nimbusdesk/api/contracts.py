from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class TicketCreate(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    service_id: str = Field(min_length=1, max_length=50)
    subject: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=5000)
    priority: Literal["P1", "P2", "P3"] = "P3"


class TicketResult(TicketCreate):
    ticket_id: str
    user_id: str
    tenant_id: str
    status: str
    replay: bool
