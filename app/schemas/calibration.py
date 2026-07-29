"""Operator-supplied physical dimensions for exact WebAR scale."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class OperatorDimensions(BaseModel):
    """Authoritative product dimensions supplied in centimetres."""

    model_config = ConfigDict(
        extra="forbid", frozen=True, allow_inf_nan=False
    )

    length: float = Field(ge=0.1, le=10_000.0)
    width: float = Field(ge=0.1, le=10_000.0)
    height: float = Field(ge=0.1, le=10_000.0)
    unit: Literal["cm"] = "cm"

    @property
    def length_m(self) -> float:
        return self.length / 100.0

    @property
    def width_m(self) -> float:
        return self.width / 100.0

    @property
    def height_m(self) -> float:
        return self.height / 100.0


__all__ = ["OperatorDimensions"]
