from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .canonical import canonical_hash
from .errors import LicenseError, StudioError


@dataclass(frozen=True)
class Contract:
    contract_id: str
    artist_id: str
    publication_id: str
    region: str
    page_quota: int
    active: bool = True
    signed_by: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_id": self.contract_id,
            "artist_id": self.artist_id,
            "publication_id": self.publication_id,
            "region": self.region,
            "page_quota": self.page_quota,
            "active": self.active,
            "signed_by": self.signed_by,
            "metadata": self.metadata,
        }


def contract_from_dict(raw: dict[str, Any]) -> Contract:
    try:
        quota = int(raw["page_quota"])
    except (KeyError, TypeError, ValueError) as exc:
        raise StudioError("contract page_quota must be an integer") from exc
    if quota < 0:
        raise StudioError("contract page_quota cannot be negative")
    contract_id = str(raw.get("contract_id") or canonical_hash(raw)[:20])
    return Contract(
        contract_id=contract_id,
        artist_id=str(raw["artist_id"]),
        publication_id=str(raw["publication_id"]),
        region=str(raw["region"]),
        page_quota=quota,
        active=bool(raw.get("active", True)),
        signed_by=(str(raw["signed_by"]) if raw.get("signed_by") is not None else None),
        metadata=dict(raw.get("metadata", {})),
    )


def require_artists(lock: dict[str, Any]) -> list[str]:
    artists = lock.get("rights_holders")
    if artists is None:
        artists = sorted((lock.get("artist_usage") or {}))
    if not artists:
        raise LicenseError("locked page has no attributable ink; cannot issue a page signature")
    return list(artists)


def evaluate_page_rights(
    lock: dict[str, Any],
    contracts: dict[str, Contract],
    *,
    publication_id: str,
    region: str,
    used_pages: dict[tuple[str, str, str], int],
) -> dict[str, Any]:
    """Check every final ink rights holder for one publication and region."""

    artists = require_artists(lock)
    statuses: list[dict[str, Any]] = []
    allowed = True
    for artist in artists:
        key = (artist, publication_id, region)
        contract = contracts.get(key)
        used = used_pages.get(key, 0)
        reasons: list[str] = []
        if contract is None:
            reasons.append("missing_contract")
        else:
            if not contract.active:
                reasons.append("license_revoked")
            if used >= contract.page_quota:
                reasons.append("page_quota_exhausted")
        ok = not reasons
        allowed = allowed and ok
        statuses.append(
            {
                "artist_id": artist,
                "ok": ok,
                "reasons": reasons,
                "used_pages": used,
                "page_quota": contract.page_quota if contract else 0,
                "contract_id": contract.contract_id if contract else None,
            }
        )
    return {
        "allowed": allowed,
        "publication_id": publication_id,
        "region": region,
        "lock_id": lock["lock_id"],
        "artists": statuses,
    }
