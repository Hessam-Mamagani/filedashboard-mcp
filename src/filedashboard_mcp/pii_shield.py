from __future__ import annotations

import re
from collections import Counter

from .models import PiiFindingSample, PiiSummary

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
IBAN_RE = re.compile(
    r"\b(?:TR|DE|NL|IE|GB|FR|CH|AT|ES|IT|BE|PL|SE|DK|NO|FI)\d{2}(?:[ -]?[A-Z0-9]{4}){3,7}(?:[ -]?[A-Z0-9]{1,4})?\b"
)
PHONE_RE = re.compile(
    r"(?<!\w)(?:\+|00)(?:90|49|44|31|353|33|41|1)[\s.-]?(?:\(?\d{2,4}\)?[\s.-]?){2,4}\d{2,4}(?!\w)"
)
SECRET_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|Bearer\s+[A-Za-z0-9._-]{20,})\b"
)
CARD_CANDIDATE_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")
LABELED_TAX_RE = re.compile(
    r"\b(?:VKN|TCKN|SSN|TIN|Tax\s*ID|VAT)\s*[:#-]?\s*([A-Z]{0,2}\d{9,11})\b",
    re.IGNORECASE,
)
TCKN_CANDIDATE_RE = re.compile(r"\b[1-9]\d{10}\b")


def _luhn_valid(digits: str) -> bool:
    if not digits.isdigit() or not (13 <= len(digits) <= 19) or len(set(digits)) == 1:
        return False
    total = 0
    for i, ch in enumerate(digits[::-1]):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _tckn_valid(digits: str) -> bool:
    """Validate Turkish Republic 11-digit National ID checksum to prevent SKU false positives."""
    if not digits.isdigit() or len(digits) != 11 or digits[0] == "0":
        return False
    nums = [int(d) for d in digits]
    d10 = ((sum(nums[0:9:2]) * 7) - sum(nums[1:8:2])) % 10
    d11 = sum(nums[:10]) % 10
    return nums[9] == d10 and nums[10] == d11


def _iban_plausible(raw: str) -> bool:
    compact = re.sub(r"[\s-]+", "", raw)
    return 15 <= len(compact) <= 34 and compact[:2].isalpha() and compact[2:4].isdigit()


def _masked_preview(category: str, raw: str) -> str:
    clean = raw.strip()
    if len(clean) <= 6:
        return "***"
    if category == "EMAIL" and "@" in clean:
        local, domain = clean.split("@", 1)
        return f"{local[:2]}***@{domain[:2]}***"
    return f"{clean[:4]}***{clean[-2:]}"


class PiiShield:
    """Deterministic local GDPR/KVKK PII tokenizer.

    Maps identical sensitive values to the same token across all ingested files
    (e.g. `[IBAN_001]`, `[EMAIL_001]`), preserving cross-file joins and duplicate detection
    while keeping raw PII strictly off LLM prompts and external outputs.
    """

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self._value_to_token: dict[tuple[str, str], str] = {}
        self._token_to_value: dict[str, str] = {}
        self._category_seq: Counter[str] = Counter()
        self._category_hits: Counter[str] = Counter()
        self._samples: list[PiiFindingSample] = []

    def reset(self) -> None:
        self._value_to_token.clear()
        self._token_to_value.clear()
        self._category_seq.clear()
        self._category_hits.clear()
        self._samples.clear()

    def _tokenize(self, category: str, raw: str, source_hint: str) -> str:
        norm = re.sub(r"\s+", " ", raw.strip())
        key = (category, norm.lower())
        token = self._value_to_token.get(key)
        if token is None:
            self._category_seq[category] += 1
            token = f"[{category}_{self._category_seq[category]:03d}]"
            self._value_to_token[key] = token
            self._token_to_value[token] = norm
            if len(self._samples) < 30:
                self._samples.append(
                    PiiFindingSample(
                        category=category,
                        token=token,
                        column_or_source=source_hint,
                        masked_preview=_masked_preview(category, norm),
                    )
                )
        self._category_hits[category] += 1
        return token

    def scrub_text(self, text: str, source_hint: str = "document") -> str:
        if not self.enabled or not text:
            return text

        out = SECRET_RE.sub(
            lambda m: self._tokenize("API_SECRET", m.group(0), source_hint),
            text,
        )
        out = EMAIL_RE.sub(
            lambda m: self._tokenize("EMAIL", m.group(0), source_hint),
            out,
        )
        out = IBAN_RE.sub(
            lambda m: self._tokenize("IBAN", m.group(0), source_hint)
            if _iban_plausible(m.group(0))
            else m.group(0),
            out,
        )

        def _replace_tax(match: re.Match[str]) -> str:
            full, code = match.group(0), match.group(1)
            return full.replace(code, self._tokenize("TAX_ID", code, source_hint))

        out = LABELED_TAX_RE.sub(_replace_tax, out)
        out = CARD_CANDIDATE_RE.sub(
            lambda m: self._tokenize("CARD", m.group(0), source_hint)
            if ("-" in m.group(0) or " " in m.group(0) or len(re.sub(r"[\s-]+", "", m.group(0))) == 16)
            and _luhn_valid(re.sub(r"[\s-]+", "", m.group(0)))
            else m.group(0),
            out,
        )
        out = TCKN_CANDIDATE_RE.sub(
            lambda m: self._tokenize("NATIONAL_ID", m.group(0), source_hint)
            if _tckn_valid(m.group(0))
            else m.group(0),
            out,
        )
        out = PHONE_RE.sub(
            lambda m: self._tokenize("PHONE", m.group(0), source_hint),
            out,
        )
        return out

    def reveal_local(self, text: str) -> str:
        """Restore masked tokens strictly for local owner inspection."""
        out = text
        for token, original in self._token_to_value.items():
            out = out.replace(token, original)
        return out

    def summary(self) -> PiiSummary:
        return PiiSummary(
            enabled=self.enabled,
            total_masked=sum(self._category_hits.values()),
            unique_entities=len(self._value_to_token),
            by_category=dict(self._category_hits),
            samples=list(self._samples),
        )
