import asyncio

from nimbusdesk.api.auth import Principal


RequestKey = tuple[str, str, str, str, str]

_active_requests: dict[RequestKey, asyncio.Task] = {}


def request_key(
    user: Principal,
    request_id: str,
) -> RequestKey:

    return (
        user.namespace,
        user.tenant_id,
        user.user_id,
        user.role,
        request_id,
    )


def register_task(
    user: Principal,
    request_id: str,
    task: asyncio.Task,
):

    key = request_key(user, request_id)
    _active_requests[key] = task


def unregister_task(
    user: Principal,
    request_id: str,
):

    key = request_key(user, request_id)
    _active_requests.pop(key, None)


def cancel_task(
    user: Principal,
    request_id: str,
) -> bool:

    key = request_key(user, request_id)

    task = _active_requests.get(key)

    if task is None or task.done():
        return False

    return task.cancel()