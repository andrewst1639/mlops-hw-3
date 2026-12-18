import json
import os
import re
import secrets
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from nimbusdesk.storage.db import fetch_one


bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Principal:
    namespace: str
    user_id: str
    tenant_id: str
    role: str


async def get_principal(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(bearer),
    ],
    namespace: Annotated[
        str, Header(alias="X-Namespace")
    ] = "default",
) -> Principal:

    if credentials is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
        )

    if namespace != "default":
        test_mode = (
            os.getenv("ALLOW_TEST_NAMESPACES", "false").lower()
            == "true"
        )

        if not test_mode or not re.fullmatch(
            r"test-[a-zA-Z0-9_-]{1,64}", namespace
        ):
            raise HTTPException(
                status_code=403,
                detail="Namespace is not allowed",
            )

    tokens = json.loads(
        os.getenv("AUTH_TOKENS_JSON") or "{}"
    )

    user_id = next(
        (
            uid for uid, token in tokens.items()
            if token and secrets.compare_digest(
                credentials.credentials.encode("utf-8"),
                token.encode("utf-8"),
            )
        ),
        None,
    )

    if user_id is None:
        raise HTTPException(
            status_code=401,
            detail="Invalid token",
        )

    identity = await fetch_one(
        """
        SELECT user_id, tenant_id, role
        FROM domain_identities
        WHERE namespace = %s AND user_id = %s
        """,
        (namespace, user_id),
    )

    if identity is None:
        raise HTTPException(
            status_code=401,
            detail="Unknown identity",
        )

    return Principal(
        namespace=namespace,
        **identity,
    )
