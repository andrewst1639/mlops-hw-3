from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Header
from fastapi.security import (
    HTTPBearer,
    HTTPAuthorizationCredentials,
)
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from nimbusdesk.api.auth import Principal, get_principal
from nimbusdesk.agent.confirmation import (
    confirm_ticket,
    ConfirmationError,
)
from nimbusdesk.storage.proposals import ProposalError


router = APIRouter()

bearer = HTTPBearer()


class ConfirmationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: UUID
    proposal_id: UUID

    proposal_digest: str = Field(
        pattern=r"^[a-f0-9]{64}$"
    )

    approved: StrictBool


@router.post("/confirm")
async def confirm(
    body: ConfirmationRequest,
    user: Annotated[Principal, Depends(get_principal)],
    credentials: Annotated[
        HTTPAuthorizationCredentials,
        Depends(bearer),
    ],
    fail_after_commit: Annotated[bool, Header(alias="X-Test-Fail-After-Commit")] = False,
):
    if fail_after_commit and not user.namespace.startswith("test-"):
        raise HTTPException(status_code=403, detail="Fault injection is not allowed")
    try:
        return await confirm_ticket(
            user=user,
            token=credentials.credentials,
            session_id=str(body.session_id),
            proposal_id=str(body.proposal_id),
            digest=body.proposal_digest,
            approved=body.approved,
            fail_after_commit=fail_after_commit,
        )

    except ProposalError as exc:
        error = str(exc)

        status_code = {
            "proposal_unavailable": 404,
            "proposal_expired": 410,
            "proposal_digest_mismatch": 409,
            "proposal_already_rejected": 409,
            "proposal_already_approved": 409,
        }.get(error, 400)

        raise HTTPException(
            status_code=status_code,
            detail=error,
        ) from exc

    except ConfirmationError as exc:
        error = str(exc)

        status_code = {
            "confirmation_pending_retry": 503,
            "domain_write_not_configured": 503,
            "domain_idempotency_conflict": 409,
        }.get(error, 502)

        raise HTTPException(
            status_code=status_code,
            detail=error,
        ) from exc