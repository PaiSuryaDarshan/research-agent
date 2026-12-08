"""Draft evidence record schema. Keep v0 fields and defaults here."""

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

Text = Annotated[str, StringConstraints(min_length=1)]
Check = Literal["quote_found", "numbers_in_quote", "units_valid", "location_resolved"]
BBox = tuple[float, float, float, float]


def _hash(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Heading(Schema):
    title: Text
    level: int


class QuoteLocation(Schema):
    md_start: int | None = None
    md_end: int | None = None
    match: Literal["exact", "normalised"] | None = None
    block_ids: list[str] = []
    pages: list[int] = []
    heading_path: list[Heading] = []
    bbox_norm: dict[str, BBox | None] = {}


class Number(Schema):
    value: Decimal
    unit: str
    quantity: Text
    uncertainty: Decimal | str | None = None


class Conditions(Schema):
    model_config = ConfigDict(extra="allow")

    method_level: str | None = None
    phase: Literal["gas", "solvent", "solid"] | None = None
    solvent: str | None = None
    temperature_K: Decimal | None = None
    pressure: str | None = None
    energy_type: str | None = None
    computed_or_experimental: Literal["computed", "experimental"] | None = None
    system: str | None = None


class Extractor(Schema):
    model: Text
    quantisation: str | None = None
    prompt_sha: Text
    run_at: datetime

    @property
    def extractor_id(self) -> str:
        return _hash(self.model, self.quantisation or "", self.prompt_sha)[:16]


class Checks(Schema):
    quote_found: bool = False
    numbers_in_quote: bool = False
    units_valid: bool = False
    location_resolved: bool = False


class LedgerRecord(Schema):
    schema_version: Literal["ledger-v0"] = "ledger-v0"
    record_id: str = ""
    paper_key: Text
    doi: str | None = None
    claim: Text
    claim_type: Literal["finding", "method", "value", "comparison", "limitation"]
    quote: Text
    quote_location: QuoteLocation = QuoteLocation()
    numbers: list[Number] = []
    conditions: Conditions = Conditions()
    method: str = ""
    extractor: Extractor
    checks: Checks = Checks()
    flags: list[Check] = ["quote_found", "numbers_in_quote", "units_valid", "location_resolved"]
    status: Literal["ok", "flagged"] = "flagged"

    @model_validator(mode="after")
    def set_record_id(self) -> "LedgerRecord":
        if not self.claim.strip() or not self.quote.strip():
            raise ValueError("A claim and quote must contain text.")
        identifier = f"{self.paper_key}-{_hash(self.quote, self.claim)}"
        if self.record_id and self.record_id != identifier:
            raise ValueError("record_id does not match the paper key, quote and claim.")
        self.record_id = identifier
        return self
