"""Read-only product catalog schemas backed by stored manifests."""

from typing import List

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.manifest import ConfiguratorManifest


class StoredProduct(BaseModel):
    """One immutable pipeline result available for reuse in the frontend."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    manifest: ConfiguratorManifest
    created_at: str = Field(min_length=1, max_length=64)
    manifest_size_bytes: int = Field(ge=1)


class ProductCatalogResponse(BaseModel):
    """Bounded newest-first page of reusable product manifests."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: List[StoredProduct]


__all__ = ["ProductCatalogResponse", "StoredProduct"]
