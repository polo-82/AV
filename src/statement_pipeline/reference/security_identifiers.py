"""ISIN / CUSIP format and check-digit validation with AV-gated OCR repair."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import combinations
from collections.abc import Callable, Collection
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from statement_pipeline.av_snapshot.models import AvSnapshot
    from statement_pipeline.reference.av_secmaster import AvSecurityMaster

_ISIN_BODY_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}$")
_CUSIP_FULL_RE = re.compile(r"^[0-9A-Z]{9}$")

_OCR_TO_DIGIT = {"O": "0", "I": "1", "S": "5", "B": "8"}
_OCR_FROM_DIGIT = {v: k for k, v in _OCR_TO_DIGIT.items()}
_OCR_AMBIGUOUS = set(_OCR_TO_DIGIT) | set(_OCR_FROM_DIGIT)


@dataclass(frozen=True)
class IdentifierOutcome:
    raw: str
    value: str | None
    repaired: bool
    valid: bool
    invalid: bool
    ambiguous: bool
    unverified: bool = False


@dataclass(frozen=True)
class IdentifierAvLookup:
    """Client AV snapshot + SecMaster keys for identifier repair gating."""

    snapshot_isins: frozenset[str]
    secmaster_isins: frozenset[str]
    secmaster_cusips: frozenset[str]

    def isin_known(self, isin: str) -> bool:
        isin = isin.strip().upper()
        return isin in self.secmaster_isins or isin in self.snapshot_isins

    def cusip_known(self, cusip: str) -> bool:
        return cusip.strip().upper() in self.secmaster_cusips

    @classmethod
    def from_sources(
        cls,
        secmaster: AvSecurityMaster | None,
        snapshot: AvSnapshot | None,
    ) -> IdentifierAvLookup:
        from statement_pipeline.reference.de_snapshot_isin_review import (
            _snapshot_de_isins,
        )

        snap = frozenset(_snapshot_de_isins(snapshot))
        if secmaster is None:
            return cls(snap, frozenset(), frozenset())
        return cls(
            snap,
            frozenset(secmaster.idx_i.keys()),
            frozenset(secmaster.idx_c.keys()),
        )


def _char_numeric_value(ch: str) -> str:
    if ch.isdigit():
        return ch
    return str(ord(ch.upper()) - 55)


def _luhn_check_digit(digits: str) -> int:
    """Check digit for Luhn (ISIN expanded body + trailing 0; double every 2nd from right)."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return (10 - (total % 10)) % 10


def isin_check_digit(isin11: str) -> int:
    expanded = "".join(_char_numeric_value(c) for c in isin11.upper()) + "0"
    return _luhn_check_digit(expanded)


def isin_is_valid(isin: str) -> bool:
    isin = isin.strip().upper()
    if len(isin) != 12:
        return False
    if not re.match(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$", isin):
        return False
    try:
        expected = isin_check_digit(isin[:11])
    except ValueError:
        return False
    return expected == int(isin[11])


def _cusip_value(ch: str) -> int:
    if ch.isdigit():
        return int(ch)
    return ord(ch.upper()) - 55


def cusip_check_digit(cusip8: str) -> int:
    cusip8 = cusip8.upper()
    digits: list[int] = []
    for i, ch in enumerate(cusip8):
        v = _cusip_value(ch)
        if i % 2 == 1:
            v *= 2
        for d in str(v):
            digits.append(int(d))
    total = sum(digits)
    return (10 - (total % 10)) % 10


def cusip_is_valid(cusip: str) -> bool:
    cusip = cusip.strip().upper()
    if not _CUSIP_FULL_RE.match(cusip):
        return False
    try:
        expected = cusip_check_digit(cusip[:8])
    except ValueError:
        return False
    return expected == int(cusip[8])


def _ocr_repair_positions_isin(isin: str) -> list[int]:
    isin = isin.upper()
    return [i for i, ch in enumerate(isin) if i >= 2 and ch in _OCR_TO_DIGIT]


def _ocr_repair_positions_cusip(cusip: str) -> list[int]:
    """CUSIP check digit is position 9 (index 8); only that slot is digit-expected."""
    cusip = cusip.upper()
    if len(cusip) == 9 and cusip[8] in _OCR_TO_DIGIT:
        return [8]
    return []


def _apply_digit_corrections(token: str, positions: tuple[int, ...]) -> str:
    chars = list(token.upper())
    for i in positions:
        ch = chars[i]
        if ch in _OCR_TO_DIGIT:
            chars[i] = _OCR_TO_DIGIT[ch]
    return "".join(chars)


def _isin_ocr_repairs(token: str) -> set[str]:
    token = token.upper()
    pos = _ocr_repair_positions_isin(token)
    found: set[str] = set()
    for i in pos:
        candidate = _apply_digit_corrections(token, (i,))
        if isin_is_valid(candidate):
            found.add(candidate)
    for pair in combinations(pos, 2):
        candidate = _apply_digit_corrections(token, pair)
        if isin_is_valid(candidate):
            found.add(candidate)
    return found


def _cusip_ocr_repairs_for_av(token: str) -> set[str]:
    """OCR repairs on CUSIP body + check digit, AV-gated at resolve time."""
    token = token.upper()
    pos = [
        i
        for i, ch in enumerate(token)
        if i < 9 and ch in _OCR_TO_DIGIT
    ] + _ocr_repair_positions_cusip(token)
    pos = sorted(set(pos))
    found: set[str] = set()
    for i in pos:
        candidate = _apply_digit_corrections(token, (i,))
        if cusip_is_valid(candidate):
            found.add(candidate)
    for pair in combinations(pos, 2):
        candidate = _apply_digit_corrections(token, pair)
        if cusip_is_valid(candidate):
            found.add(candidate)
    return found


def _qualified_av_repairs(
    token: str,
    repairs: set[str],
    *,
    known: Collection[str],
    is_valid: Callable[[str], bool],
) -> set[str]:
    return {
        c
        for c in repairs
        if c != token and is_valid(c) and c in known and token not in known
    }


def _av_resolve_isin(token: str, raw: str, lookup: IdentifierAvLookup) -> IdentifierOutcome:
    raw_ok = isin_is_valid(token)
    raw_in_av = lookup.isin_known(token)

    if raw_ok and raw_in_av:
        return IdentifierOutcome(
            raw=raw,
            value=token,
            repaired=False,
            valid=True,
            invalid=False,
            ambiguous=False,
            unverified=False,
        )

    need_repair = (not raw_ok) or not raw_in_av
    if not need_repair:
        return IdentifierOutcome(
            raw=raw,
            value=token,
            repaired=False,
            valid=raw_ok,
            invalid=not raw_ok,
            ambiguous=False,
            unverified=False,
        )

    known = lookup.secmaster_isins | lookup.snapshot_isins
    repairs = _isin_ocr_repairs(token)
    qualified = _qualified_av_repairs(token, repairs, known=known, is_valid=isin_is_valid)

    if len(qualified) == 1:
        fixed = next(iter(qualified))
        return IdentifierOutcome(
            raw=raw,
            value=fixed,
            repaired=True,
            valid=True,
            invalid=False,
            ambiguous=False,
            unverified=False,
        )

    if raw_ok:
        return IdentifierOutcome(
            raw=raw,
            value=token,
            repaired=False,
            valid=True,
            invalid=False,
            ambiguous=len(qualified) > 1,
            unverified=True,
        )

    return IdentifierOutcome(
        raw=raw,
        value=None,
        repaired=False,
        valid=False,
        invalid=True,
        ambiguous=len(qualified) > 1,
        unverified=False,
    )


def validate_isin(
    raw: str,
    *,
    lookup: IdentifierAvLookup | None = None,
) -> IdentifierOutcome:
    token = raw.strip().upper()
    if len(token) != 12 or not re.match(r"^[A-Z0-9]{12}$", token):
        return IdentifierOutcome(
            raw=raw,
            value=None,
            repaired=False,
            valid=False,
            invalid=True,
            ambiguous=False,
        )

    if lookup is None:
        if isin_is_valid(token):
            return IdentifierOutcome(
                raw=raw,
                value=token,
                repaired=False,
                valid=True,
                invalid=False,
                ambiguous=False,
            )
        repairs = _isin_ocr_repairs(token)
        return IdentifierOutcome(
            raw=raw,
            value=None,
            repaired=False,
            valid=False,
            invalid=True,
            ambiguous=len(repairs) > 1,
        )

    return _av_resolve_isin(token, raw, lookup)


def _av_resolve_cusip(token: str, raw: str, lookup: IdentifierAvLookup) -> IdentifierOutcome:
    raw_ok = cusip_is_valid(token)
    raw_in_av = lookup.cusip_known(token)

    if raw_ok and raw_in_av:
        return IdentifierOutcome(
            raw=raw,
            value=token,
            repaired=False,
            valid=True,
            invalid=False,
            ambiguous=False,
            unverified=False,
        )

    need_repair = (not raw_ok) or not raw_in_av
    if not need_repair:
        return IdentifierOutcome(
            raw=raw,
            value=token,
            repaired=False,
            valid=raw_ok,
            invalid=not raw_ok,
            ambiguous=False,
            unverified=False,
        )

    known = lookup.secmaster_cusips
    repairs = _cusip_ocr_repairs_for_av(token)
    qualified = _qualified_av_repairs(token, repairs, known=known, is_valid=cusip_is_valid)

    if len(qualified) == 1:
        fixed = next(iter(qualified))
        return IdentifierOutcome(
            raw=raw,
            value=fixed,
            repaired=True,
            valid=True,
            invalid=False,
            ambiguous=False,
            unverified=False,
        )

    if raw_ok:
        return IdentifierOutcome(
            raw=raw,
            value=token,
            repaired=False,
            valid=True,
            invalid=False,
            ambiguous=len(qualified) > 1,
            unverified=True,
        )

    return IdentifierOutcome(
        raw=raw,
        value=None,
        repaired=False,
        valid=False,
        invalid=True,
        ambiguous=len(qualified) > 1,
        unverified=False,
    )


def validate_cusip(
    raw: str,
    *,
    lookup: IdentifierAvLookup | None = None,
) -> IdentifierOutcome:
    token = raw.strip().upper()
    if len(token) != 9 or not re.match(r"^[0-9A-Z]{9}$", token):
        return IdentifierOutcome(
            raw=raw,
            value=None,
            repaired=False,
            valid=False,
            invalid=True,
            ambiguous=False,
        )

    if lookup is None:
        if cusip_is_valid(token):
            return IdentifierOutcome(
                raw=raw,
                value=token,
                repaired=False,
                valid=True,
                invalid=False,
                ambiguous=False,
            )
        return IdentifierOutcome(
            raw=raw,
            value=None,
            repaired=False,
            valid=False,
            invalid=True,
            ambiguous=False,
        )

    return _av_resolve_cusip(token, raw, lookup)


@dataclass
class IdentifierExtractionStats:
    isin_repaired: int = 0
    isin_invalid: int = 0
    isin_unverified: int = 0
    cusip_repaired: int = 0
    cusip_invalid: int = 0
    cusip_unverified: int = 0
    cusip_unverified_suppressed: int = 0
    isin_repairs: list[tuple[str, str]] = field(default_factory=list)
    isin_invalid_raw: list[str] = field(default_factory=list)
    isin_unverified_raw: list[str] = field(default_factory=list)
    cusip_repairs: list[tuple[str, str]] = field(default_factory=list)
    cusip_invalid_raw: list[str] = field(default_factory=list)
    cusip_unverified_raw: list[str] = field(default_factory=list)
    extraction_issues: list[object] = field(default_factory=list)

    def merge(self, other: IdentifierExtractionStats) -> None:
        self.isin_repaired += other.isin_repaired
        self.isin_invalid += other.isin_invalid
        self.isin_unverified += other.isin_unverified
        self.cusip_repaired += other.cusip_repaired
        self.cusip_invalid += other.cusip_invalid
        self.cusip_unverified += other.cusip_unverified
        self.cusip_unverified_suppressed += other.cusip_unverified_suppressed
        self.isin_repairs.extend(other.isin_repairs)
        self.isin_invalid_raw.extend(other.isin_invalid_raw)
        self.isin_unverified_raw.extend(other.isin_unverified_raw)
        self.cusip_repairs.extend(other.cusip_repairs)
        self.cusip_invalid_raw.extend(other.cusip_invalid_raw)
        self.cusip_unverified_raw.extend(other.cusip_unverified_raw)
        self.extraction_issues.extend(other.extraction_issues)

    def record_isin(self, outcome: IdentifierOutcome, *, issue: object | None = None) -> None:
        if outcome.valid and outcome.repaired and outcome.value:
            self.isin_repaired += 1
            self.isin_repairs.append((outcome.raw, outcome.value))
        elif outcome.unverified:
            self.isin_unverified += 1
            self.isin_unverified_raw.append(outcome.raw)
            if issue is not None:
                self.extraction_issues.append(issue)
        elif outcome.invalid:
            self.isin_invalid += 1
            self.isin_invalid_raw.append(outcome.raw)
            if issue is not None:
                self.extraction_issues.append(issue)

    def record_cusip(
        self,
        outcome: IdentifierOutcome,
        *,
        issue: object | None = None,
        review_issue: bool = True,
    ) -> None:
        if outcome.valid and outcome.repaired and outcome.value:
            self.cusip_repaired += 1
            self.cusip_repairs.append((outcome.raw, outcome.value))
        elif outcome.unverified:
            self.cusip_unverified += 1
            self.cusip_unverified_raw.append(outcome.raw)
            if review_issue and issue is not None:
                self.extraction_issues.append(issue)
            elif not review_issue:
                self.cusip_unverified_suppressed += 1
        elif outcome.invalid:
            self.cusip_invalid += 1
            self.cusip_invalid_raw.append(outcome.raw)
            if issue is not None:
                self.extraction_issues.append(issue)


_PERSHING_ID_STATS: IdentifierExtractionStats | None = None
_PERSHING_AV_LOOKUP: IdentifierAvLookup | None = None


def reset_pershing_identifier_stats() -> IdentifierExtractionStats:
    global _PERSHING_ID_STATS
    _PERSHING_ID_STATS = IdentifierExtractionStats()
    return _PERSHING_ID_STATS


def pershing_identifier_stats() -> IdentifierExtractionStats:
    global _PERSHING_ID_STATS
    if _PERSHING_ID_STATS is None:
        _PERSHING_ID_STATS = IdentifierExtractionStats()
    return _PERSHING_ID_STATS


def set_pershing_identifier_av_lookup(lookup: IdentifierAvLookup | None) -> None:
    global _PERSHING_AV_LOOKUP
    _PERSHING_AV_LOOKUP = lookup


def pershing_identifier_av_lookup() -> IdentifierAvLookup | None:
    return _PERSHING_AV_LOOKUP