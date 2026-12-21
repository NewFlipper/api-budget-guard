"""Exact microdollar accounting and adapters for provider usage dictionaries."""
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction


def amount(value: int) -> int:
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError("Expected a non-negative 64-bit integer")
    return value


def usd(value: str | int | Decimal) -> int:
    """Convert dollars to integer microdollars without silently rounding."""
    if isinstance(value, (float, bool)) or not isinstance(value, (str, int, Decimal)):
        raise TypeError("Use a string, integer or Decimal for USD")
    try:
        dollars = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("Invalid USD amount") from exc
    if not dollars.is_finite() or dollars < 0 or dollars >= 10**13:
        raise ValueError("USD amount is out of range")
    if not dollars:
        return 0
    if dollars.adjusted() < -6 or len(dollars.as_tuple().digits) > 64:
        raise ValueError("Invalid USD precision")
    scaled = Fraction(dollars) * 1_000_000
    if scaled.denominator != 1:
        raise ValueError("USD precision is limited to six decimal places")
    return amount(int(scaled))


def money(micros: int) -> str:
    whole, fraction = divmod(abs(micros), 1_000_000)
    cents = f"{fraction:06d}".rstrip("0").ljust(2, "0")
    return f"{'-' if micros < 0 else ''}${whole:,}.{cents}"


@dataclass(frozen=True)
class Usage:
    """Disjoint token counts. Input excludes cache reads and writes."""

    input: int
    output: int
    cached: int = 0
    written: int = 0

    def __post_init__(self):
        for count in (self.input, self.output, self.cached, self.written):
            amount(count)


@dataclass(frozen=True)
class Rates:
    """User-supplied USD prices per million tokens, e.g. Rates("1.50", "5")."""

    input: str | int | Decimal
    output: str | int | Decimal
    cached: str | int | Decimal | None = None
    written: str | int | Decimal | None = None

    def __post_init__(self):
        usd(self.input)
        usd(self.output)
        for rate in (self.cached, self.written):
            if rate is not None:
                usd(rate)

    def cost(self, usage: Usage) -> int:
        """Round the combined charge up to one microdollar."""
        total = usage.input * usd(self.input) + usage.output * usd(self.output)
        for n, rate in ((usage.cached, self.cached), (usage.written, self.written)):
            if n:
                if rate is None:
                    raise ValueError("Supply the price for every cache category in use")
                total += n * usd(rate)
        return amount((total + 999_999) // 1_000_000)


def _optional_count(data: Mapping, key: str) -> int:
    """A missing or null count is zero; amount() validates everything else."""
    value = data.get(key)
    return 0 if value is None else value


def read_usage(provider: str, data: Mapping) -> Usage:
    """Normalize a final usage object from a provider's JSON response."""
    if not isinstance(data, Mapping):
        raise TypeError("Expected a usage dictionary")
    provider = provider.lower()
    if provider == "anthropic":
        return Usage(data["input_tokens"], data["output_tokens"],
                     _optional_count(data, "cache_read_input_tokens"),
                     _optional_count(data, "cache_creation_input_tokens"))
    if provider == "gemini":
        cached = amount(data.get("cachedContentTokenCount", 0))
        prompt = amount(data["promptTokenCount"])
        output = amount(data["candidatesTokenCount"]) + amount(data.get("thoughtsTokenCount", 0))
        return Usage(prompt - cached, output, cached)
    if provider in ("openai", "xai"):
        if "prompt_tokens" in data:
            key, out = "prompt_tokens", "completion_tokens"
        else:
            key, out = "input_tokens", "output_tokens"
        details = data.get(key + "_details") or {}
        if not isinstance(details, Mapping):
            raise ValueError("Invalid input token details")
        cached = amount(details.get("cached_tokens", 0))
        written = amount(details.get("cache_write_tokens", 0))
        prompt = amount(data[key])
        output = amount(data[out])
        if provider == "xai":
            extra = data.get(out + "_details") or {}
            reasoning = amount(extra.get("reasoning_tokens", 0))
            total = data.get("total_tokens")
            if total is None and reasoning:
                raise ValueError("Need total_tokens to reconcile xAI reasoning")
            if total is not None:
                difference = amount(total) - prompt - output
                if difference not in (0, reasoning):
                    raise ValueError("Unrecognized xAI usage breakdown")
                output += difference
        return Usage(prompt - cached - written, output, cached, written)
    raise ValueError("Choose openai, xai, anthropic or gemini")
