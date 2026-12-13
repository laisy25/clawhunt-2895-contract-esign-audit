"""Pydantic v2 request schemas.

Every free-text field is length bounded and control-character screened, so a
payload containing NUL (``\\u0000``) or a 10 kB string is rejected with a JSON
422 instead of reaching the database and blowing up.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .config import MAX_INT64

CONTRACT_STATUSES = ("draft", "pending_sign", "active", "expired", "terminated")
ESIGN_STATUSES = (
    "none",
    "draft",
    "sent",
    "viewed",
    "signed",
    "rejected",
    "expired",
    "canceled",
)

ContractStatus = Literal[
    "draft", "pending_sign", "active", "expired", "terminated"
]
EsignStatus = Literal[
    "none", "draft", "sent", "viewed", "signed", "rejected", "expired", "canceled"
]


def _reject_control_chars(name: str, value: str) -> None:
    for char in value:
        code = ord(char)
        if code < 0x20 or code == 0x7F:
            raise ValueError(
                f"{name} must not contain control characters (found U+{code:04X})"
            )


class _Request(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        str_max_length=1024,
        validate_assignment=True,
    )

    @model_validator(mode="after")
    def _screen_strings(self) -> Any:
        for name, value in self.__dict__.items():
            if isinstance(value, str):
                _reject_control_chars(name, value)
        return self


class ContractCreate(_Request):
    contract_no: str = Field(min_length=1, max_length=64)
    amount_fen: int = Field(default=0, ge=0, le=MAX_INT64)
    party_a_name: str | None = Field(default=None, max_length=200)
    party_a_uscc: str | None = Field(default=None, max_length=32)
    party_b_name: str | None = Field(default=None, max_length=200)
    party_b_uscc: str | None = Field(default=None, max_length=32)
    sign_date: date | None = None
    start_date: date | None = None
    end_date: date | None = None
    status: ContractStatus = "draft"
    esign_status: EsignStatus = "none"
    esign_flow_id: str | None = Field(default=None, max_length=128)
    file_key: str | None = Field(default=None, max_length=512)
    site_id: uuid.UUID | None = None
    change_reason: str | None = Field(default=None, max_length=200)


class ContractUpdate(_Request):
    contract_no: str | None = Field(default=None, min_length=1, max_length=64)
    amount_fen: int | None = Field(default=None, ge=0, le=MAX_INT64)
    party_a_name: str | None = Field(default=None, max_length=200)
    party_a_uscc: str | None = Field(default=None, max_length=32)
    party_b_name: str | None = Field(default=None, max_length=200)
    party_b_uscc: str | None = Field(default=None, max_length=32)
    sign_date: date | None = None
    start_date: date | None = None
    end_date: date | None = None
    status: ContractStatus | None = None
    esign_status: EsignStatus | None = None
    esign_flow_id: str | None = Field(default=None, max_length=128)
    file_key: str | None = Field(default=None, max_length=512)
    change_reason: str | None = Field(default=None, max_length=200)

    @field_validator("contract_no", "amount_fen", "status", "esign_status", mode="before")
    @classmethod
    def _reject_null_for_not_null_columns(cls, value: Any, info: Any) -> Any:
        """Columns that are NOT NULL in the schema cannot be cleared by PATCH.

        Omitting the key means "leave it alone"; sending ``null`` explicitly is a
        client error and must be a 422 before it reaches the database (where it
        used to surface as an IntegrityError / 500 on commit).
        """
        if value is None:
            raise ValueError(
                f"{info.field_name} is required and must not be null "
                "(omit the field to leave it unchanged)"
            )
        return value


class ContractTerminate(_Request):
    terminate_reason: str = Field(min_length=1, max_length=500)
    terminated_at: datetime | None = None


class EsignEventIn(_Request):
    """Payload pushed by the e-sign platform (external, hence extra = ignore)."""

    model_config = ConfigDict(
        extra="ignore",
        str_strip_whitespace=True,
        str_max_length=1024,
    )

    event_id: str = Field(min_length=1, max_length=64)
    flow_id: str = Field(min_length=1, max_length=128)
    to_status: EsignStatus
    seq: int | None = Field(default=None, ge=0, le=MAX_INT64)
    occurred_at: datetime | None = None
    file_key: str | None = Field(default=None, max_length=512)
    sign_date: date | None = None
    reason: str | None = Field(default=None, max_length=200)
