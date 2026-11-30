"""Small, serializable domain objects shared by discovery, analysis and delivery."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class Filing:
    cik: str
    accession: str
    form: str
    filed: str
    primary_document: str = ""
    file_number: str = ""
    accepted_at: str = ""
    company: str = ""

    @property
    def key(self) -> str:
        return f"{self.cik.zfill(10)}:{self.accession}"

    @property
    def directory_url(self) -> str:
        return f"https://www.sec.gov/Archives/edgar/data/{int(self.cik)}/{self.accession.replace('-', '')}"

    @property
    def index_url(self) -> str:
        return f"{self.directory_url}/{self.accession}-index.htm"

    @property
    def url(self) -> str:
        return f"{self.directory_url}/{self.primary_document}" if self.primary_document else self.index_url

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Filing:
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class IssuerHistory:
    cik: str
    name: str
    filings: list[Filing] = field(default_factory=list)
    tickers: list[str] = field(default_factory=list)
    exchanges: list[str] = field(default_factory=list)
    complete: bool = True


@dataclass
class Evidence:
    value: str
    excerpt: str
    url: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass
class Assessment:
    filing: Filing
    company: str
    disposition: str = "review"  # eligible / rejected / review
    reasons: list[str] = field(default_factory=list)
    ticker: str = ""
    exchange: str = ""
    transfer_agent: str = ""
    stage: str = "PIPELINE"
    stage_detail: str = "Registration filed; launch date unconfirmed."
    amendment_count: int = 0
    is_spac: bool = False
    facts: dict[str, Evidence] = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def eligible(self) -> bool:
        return self.disposition == "eligible"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Assessment:
        values = dict(data)
        values["filing"] = Filing.from_dict(values["filing"])
        values["facts"] = {k: Evidence(**v) for k, v in values.get("facts", {}).items()}
        return cls(**values)
