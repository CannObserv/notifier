"""``client.templates.*`` — template CRUD + preview."""

from __future__ import annotations

from typing import TYPE_CHECKING

from notifier_client.expect import EMPTY, list_of, typed
from notifier_client.generated.models.template_create import TemplateCreate
from notifier_client.generated.models.template_create_sample_variables_type_0 import (
    TemplateCreateSampleVariablesType0,
)
from notifier_client.generated.models.template_create_variables_schema_type_0 import (
    TemplateCreateVariablesSchemaType0,
)
from notifier_client.generated.models.template_preview_request import TemplatePreviewRequest
from notifier_client.generated.models.template_preview_request_variables_type_0 import (
    TemplatePreviewRequestVariablesType0,
)
from notifier_client.generated.models.template_update import TemplateUpdate
from notifier_client.generated.models.template_update_sample_variables_type_0 import (
    TemplateUpdateSampleVariablesType0,
)
from notifier_client.generated.models.template_update_variables_schema_type_0 import (
    TemplateUpdateVariablesSchemaType0,
)
from notifier_client.generated.types import UNSET, Unset
from notifier_client.paths import segment
from notifier_client.types import TemplateOut, TemplatePreviewResponse

if TYPE_CHECKING:
    from notifier_client.client import NotifierClient


class TemplatesAPI:
    """Template CRUD + preview under ``/api/v1/templates``."""

    def __init__(self, client: NotifierClient) -> None:
        self._client = client

    async def list(self) -> list[TemplateOut]:
        """GET /api/v1/templates — all templates owned by the calling tenant."""
        return await self._client._request(
            "GET", "/api/v1/templates", expect=list_of(TemplateOut), retry_safe=True
        )

    async def create(
        self,
        *,
        name: str,
        title_template: str,
        body_template: str,
        variables_schema: dict | None | Unset = UNSET,
        sample_variables: dict | None | Unset = UNSET,
        tags: list[str] | None | Unset = UNSET,
    ) -> TemplateOut:
        """POST /api/v1/templates — create a new template."""
        vs = (
            TemplateCreateVariablesSchemaType0.from_dict(variables_schema)
            if isinstance(variables_schema, dict)
            else variables_schema
        )
        sv = (
            TemplateCreateSampleVariablesType0.from_dict(sample_variables)
            if isinstance(sample_variables, dict)
            else sample_variables
        )
        body = TemplateCreate(
            name=name,
            title_template=title_template,
            body_template=body_template,
            variables_schema=vs,
            sample_variables=sv,
            tags=tags,
        ).to_dict()
        return await self._client._request(
            "POST",
            "/api/v1/templates",
            expect=typed(TemplateOut),
            json=body,
            retry_safe=False,
        )

    async def get(self, template_id: str) -> TemplateOut:
        """GET /api/v1/templates/{id}."""
        return await self._client._request(
            "GET",
            f"/api/v1/templates/{segment(template_id)}",
            expect=typed(TemplateOut),
            retry_safe=True,
        )

    async def update(
        self,
        template_id: str,
        *,
        name: str | Unset = UNSET,
        title_template: str | Unset = UNSET,
        body_template: str | Unset = UNSET,
        variables_schema: dict | None | Unset = UNSET,
        sample_variables: dict | None | Unset = UNSET,
        tags: list[str] | None | Unset = UNSET,
    ) -> TemplateOut:
        """PATCH /api/v1/templates/{id} — partial update; only supplied fields are sent."""
        vs = (
            TemplateUpdateVariablesSchemaType0.from_dict(variables_schema)
            if isinstance(variables_schema, dict)
            else variables_schema
        )
        sv = (
            TemplateUpdateSampleVariablesType0.from_dict(sample_variables)
            if isinstance(sample_variables, dict)
            else sample_variables
        )
        body = TemplateUpdate(
            name=name,
            title_template=title_template,
            body_template=body_template,
            variables_schema=vs,
            sample_variables=sv,
            tags=tags,
        ).to_dict()
        return await self._client._request(
            "PATCH",
            f"/api/v1/templates/{segment(template_id)}",
            expect=typed(TemplateOut),
            json=body,
            retry_safe=False,
        )

    async def delete(self, template_id: str) -> None:
        """DELETE /api/v1/templates/{id}; 204 on success.

        Not auto-retried — DELETE is non-idempotent at the resource level
        (a 5xx may have already deleted the row; retrying would 404).

        Raises ``MalformedResponse`` for a 2xx that carries a body, which is
        not the 204 this expects. The delete may have happened all the same:
        check with ``get`` before trying again.
        """
        await self._client._request(
            "DELETE",
            f"/api/v1/templates/{segment(template_id)}",
            expect=EMPTY,
            retry_safe=False,
        )

    async def preview(
        self,
        template_id: str,
        *,
        variables: dict | None = None,
    ) -> TemplatePreviewResponse:
        """POST /api/v1/templates/{id}/preview — render with supplied or stored sample variables."""
        vars_field: TemplatePreviewRequestVariablesType0 | Unset
        if variables is not None:
            vars_field = TemplatePreviewRequestVariablesType0.from_dict(variables)
        else:
            vars_field = UNSET
        body = TemplatePreviewRequest(variables=vars_field).to_dict()
        return await self._client._request(
            "POST",
            f"/api/v1/templates/{segment(template_id)}/preview",
            expect=typed(TemplatePreviewResponse),
            json=body,
            retry_safe=False,
        )
