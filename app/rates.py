"""Public exchange rate fetcher (no API key required) for converting spending totals."""

from __future__ import annotations

from datetime import datetime
import math

import httpx

from app.schemas import DEFAULT_EXCHANGE_RATES, SUPPORTED_CURRENCIES

EXCHANGE_RATE_API_URL = "https://open.er-api.com/v6/latest/TWD"
REQUEST_TIMEOUT_SECONDS = 10.0
USER_AGENT = "VinylArchiveLocalApp/1.0"


class ExchangeRateAPIError(Exception):
    """Structured error raised when fetching live exchange rates fails."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def fetch_latest_rates_to_twd() -> tuple[dict[str, float], str]:
    """Fetch live reference rates from open.er-api.com and convert to `1 <CODE> = X TWD`.

    Returns `(rates_dict, updated_at_str)`.
    """
    try:
        with httpx.Client(
            timeout=REQUEST_TIMEOUT_SECONDS,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        ) as client:
            response = client.get(EXCHANGE_RATE_API_URL)
            response.raise_for_status()
            payload = response.json()
    except httpx.TimeoutException as exc:
        raise ExchangeRateAPIError(504, "連線匯率 API 逾時，請稍後再試（已保留原設定匯率）。") from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise ExchangeRateAPIError(502, f"無法取得最新匯率（已保留原設定匯率）：{exc}") from exc

    raw_rates = payload.get("rates")
    if not isinstance(raw_rates, dict):
        raise ExchangeRateAPIError(502, "匯率 API 回傳格式異常，請稍後再試。")

    rates_to_twd = dict(DEFAULT_EXCHANGE_RATES)
    rates_to_twd["TWD"] = 1.0
    for code in SUPPORTED_CURRENCIES:
        if code == "TWD":
            continue
        per_twd = raw_rates.get(code)
        try:
            val = float(per_twd)
        except (TypeError, ValueError):
            continue
        if math.isfinite(val) and val > 0:
            # API returns `1 TWD = val <CODE>`; invert to `1 <CODE> = X TWD`
            rates_to_twd[code] = round(1.0 / val, 4)

    updated_at = datetime.now().strftime("%Y-%m-%d %H:%M")
    return rates_to_twd, updated_at
