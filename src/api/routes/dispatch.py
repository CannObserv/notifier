"""Dispatch endpoint — the core consumer-facing surface.

Renders title + body, validates variables against the template schema (if a
template is referenced), inserts a Dispatch row, then fans out to each channel
synchronously and records DispatchAttempt rows. Returns the dispatch_id and
per-channel results.

Idempotency: if ``idempotency_key`` is supplied and a Dispatch already exists
for the same (tenant_id, idempotency_key), the existing record is returned
without re-rendering or re-dispatching. This makes consumer retries safe —
concurrent ones included: a retry that lands while the first call is still
sending waits for it, then gets the same replay (#115).

Redelivery: ``POST /dispatch/{id}/redeliver`` retries the channels whose latest
attempt failed, as the next attempt under the same dispatch (#96). A caller
cannot do this itself — replaying the key returns the stored failure, and a
new key resends to every channel, including those that already succeeded.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.api.deps import get_db_session, require_api_key
from src.api.schemas.dispatch import DispatchOut, DispatchRequest
from src.api.schemas.types import ULIDStr
from src.api.timing import RequestClock, clock_of
from src.core.models.channel import Channel
from src.core.models.dispatch import Dispatch, DispatchAttempt
from src.core.models.template import Template
from src.core.notifications.constants import MAX_ATTEMPTS_PER_CHANNEL
from src.core.notifications.delivery import (
    IdempotencyKeyTaken,
    RedeliveryExhausted,
    attempts_of,
    deliver,
    redeliver,
)
from src.core.notifications.render import TemplateRenderError, render_template
from src.core.notifications.validate import (
    SchemaDocumentError,
    VariablesValidationError,
    validate_variables,
)

router = APIRouter(prefix="/dispatch", tags=["dispatch"])


async def _load_owned_channels(
    session: AsyncSession, channel_ids: list[str], tenant_id: str
) -> list[Channel]:
    result = await session.execute(
        select(Channel).where(Channel.id.in_(channel_ids), Channel.tenant_id == tenant_id)
    )
    channels = list(result.scalars().all())
    found_ids = {str(c.id) for c in channels}
    missing = [cid for cid in channel_ids if cid not in found_ids]
    if missing:
        raise HTTPException(
            status_code=404,
            detail={"message": "channels not found or not owned by tenant", "channel_ids": missing},
        )
    return channels


async def _load_owned_template(session: AsyncSession, template_id: str, tenant_id: str) -> Template:
    result = await session.execute(
        select(Template).where(Template.id == template_id, Template.tenant_id == tenant_id)
    )
    template = result.scalar_one_or_none()
    if template is None:
        raise HTTPException(status_code=404, detail="Template not found")
    return template


def _delivered_at(created_at: datetime, attempts: list[DispatchAttempt]) -> datetime:
    """When the last channel finished, or the row's own time if none was sent."""
    return max((a.finished_at for a in attempts if a.finished_at), default=created_at)


def _by_key(tenant_id: str, idempotency_key: str) -> Select[Dispatch]:
    return select(Dispatch).where(
        Dispatch.tenant_id == tenant_id, Dispatch.idempotency_key == idempotency_key
    )


async def _replay(session: AsyncSession, dispatch: Dispatch, clock: RequestClock) -> DispatchOut:
    clock.dispatch_id = str(dispatch.id)
    clock.replayed = True
    return DispatchOut.from_models(dispatch, await attempts_of(session, dispatch.id))


@router.post("", status_code=202)
async def create_dispatch(
    body: DispatchRequest,
    tenant_id: Annotated[str, Depends(require_api_key)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    request: Request,
) -> DispatchOut:
    """Render, validate, dispatch, and log. Returns 202 with the dispatch record."""
    # Phase marks for the request's timing line (#200). `auth` runs from
    # arrival to here: the body read and validated, then the key checked.
    clock = clock_of(request)
    clock.tenant_id = tenant_id
    clock.mark("auth")

    if body.idempotency_key is not None:
        # The fast path only: a concurrent request's row is invisible here
        # until it commits, so `deliver` catches that case at the INSERT.
        prior = (
            await session.execute(_by_key(tenant_id, body.idempotency_key))
        ).scalar_one_or_none()
        if prior is not None:
            clock.mark("lookup")
            return await _replay(session, prior, clock)
    clock.mark("lookup")

    title_src = body.title_template
    body_src = body.body_template
    template: Template | None = None
    if body.template_id is not None:
        template = await _load_owned_template(session, body.template_id, tenant_id)
        title_src = title_src or template.title_template
        body_src = body_src or template.body_template
        try:
            validate_variables(body.variables, template.variables_schema)
        except SchemaDocumentError as exc:
            # The stored schema is at fault, not the bag the consumer sent —
            # only reachable for a row written before templates validated on
            # write (#28). Naming `variables` here would send them auditing
            # input that is fine.
            raise HTTPException(
                status_code=422,
                detail={"section": "variables_schema", "path": exc.path, "message": exc.message},
            ) from exc
        except VariablesValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail={"section": "variables", "path": exc.path, "message": exc.message},
            ) from exc

    try:
        rendered_title = render_template(title_src, body.variables)
    except TemplateRenderError as exc:
        raise HTTPException(
            status_code=422, detail={"section": "title", "message": str(exc)}
        ) from exc
    try:
        rendered_body = render_template(body_src, body.variables)
    except TemplateRenderError as exc:
        raise HTTPException(
            status_code=422, detail={"section": "body", "message": str(exc)}
        ) from exc

    clock.mark("render")

    channels = await _load_owned_channels(session, body.channel_ids, tenant_id)
    by_id = {str(c.id): c for c in channels}
    clock.mark("channels")

    try:
        delivery = await deliver(
            session,
            tenant_id=tenant_id,
            channels=[by_id[cid] for cid in body.channel_ids],
            rendered_title=rendered_title,
            rendered_body=rendered_body,
            variables=body.variables,
            metadata=body.metadata,
            template_id=template.id if template else None,
            idempotency_key=body.idempotency_key,
        )
    except IdempotencyKeyTaken:
        # The INSERT queued behind the winner's transaction; time that wait.
        clock.mark("key_wait")
        # The winner has committed, and READ COMMITTED gives this statement a
        # fresh snapshot, so its row is visible now.
        prior = (await session.execute(_by_key(tenant_id, body.idempotency_key))).scalar_one()
        return await _replay(session, prior, clock)

    # The rows already hold when the row was written and when the last
    # channel finished, both on this process's clock.
    clock.dispatch_id = str(delivery.dispatch.id)
    clock.mark("row", delivery.dispatch.created_at)
    clock.mark("delivery", _delivered_at(delivery.dispatch.created_at, delivery.attempts))
    await session.commit()
    await session.refresh(delivery.dispatch)
    clock.mark("commit")
    return DispatchOut.from_models(delivery.dispatch, delivery.attempts)


@router.get("/{dispatch_id}")
async def get_dispatch(
    dispatch_id: ULIDStr,
    tenant_id: Annotated[str, Depends(require_api_key)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> DispatchOut:
    """Fetch a single dispatch record with its per-channel attempts."""
    result = await session.execute(
        select(Dispatch)
        .where(Dispatch.id == dispatch_id, Dispatch.tenant_id == tenant_id)
        .options(selectinload("*"))
    )
    dispatch = result.scalar_one_or_none()
    if dispatch is None:
        raise HTTPException(status_code=404, detail="Dispatch not found")
    return DispatchOut.from_models(dispatch, await attempts_of(session, dispatch.id))


@router.post("/{dispatch_id}/redeliver", status_code=202)
async def redeliver_dispatch(
    dispatch_id: ULIDStr,
    tenant_id: Annotated[str, Depends(require_api_key)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    request: Request,
) -> DispatchOut:
    """Retry the channels whose latest attempt failed, as their next attempt.

    Channels that succeeded are not sent again; a dispatch with none failed
    is returned unchanged. 409 once every failed channel has used all
    ``MAX_ATTEMPTS_PER_CHANNEL`` attempts. The row is locked for the duration,
    so concurrent calls run one after the other rather than colliding on an
    attempt number.
    """
    clock = clock_of(request)
    clock.tenant_id = tenant_id
    clock.mark("auth")
    result = await session.execute(
        select(Dispatch)
        .where(Dispatch.id == dispatch_id, Dispatch.tenant_id == tenant_id)
        .with_for_update()
    )
    dispatch = result.scalar_one_or_none()
    if dispatch is None:
        raise HTTPException(status_code=404, detail="Dispatch not found")
    clock.dispatch_id = str(dispatch.id)
    clock.mark("lookup")
    try:
        delivery = await redeliver(session, dispatch)
    except RedeliveryExhausted as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "message": f"attempt cap of {MAX_ATTEMPTS_PER_CHANNEL} per channel reached",
                "channel_ids": exc.channel_ids,
            },
        ) from exc
    clock.mark("delivery")

    await session.commit()
    await session.refresh(dispatch)
    clock.mark("commit")
    return DispatchOut.from_models(dispatch, delivery.attempts)
