"""Discord Activity input for a linked deck review."""

from pydantic import BaseModel, Field


class LinkedReviewInput(BaseModel):
    token: str | None = Field(default=None, min_length=1, max_length=128)
    rating: int | None = Field(default=None, strict=True, ge=1, le=4)
    media: str | None = Field(default=None, min_length=1, max_length=255)
