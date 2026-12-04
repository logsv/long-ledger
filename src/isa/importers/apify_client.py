"""The only code that calls Apify: a fixed https host and a fixed set of actors.

tools/security_guards.py checks that ALLOWED_ACTORS matches its own list and
that no other module talks to api.apify.com. The token comes from the macOS
Keychain (APIFY_TOKEN_ITEM) and goes in a header, never in the URL.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

API_HOST = "api.apify.com"
APIFY_TOKEN_ITEM = "apify_api_token"
ALLOWED_ACTORS = frozenset({
    "fascinating_lentil/india-stock-fundamentals-scraper",  # Moneycontrol + Screener.in (CLAUDE.md rule 4 exception)
    "scrapix/tradingview-screener",                         # TradingView's public screener (cross-check + prices)
})


class ApifyError(RuntimeError):
    pass


def run_url(actor: str) -> str:
    if actor not in ALLOWED_ACTORS:
        raise ApifyError(f"actor {actor!r} is not allowed")
    return f"https://{API_HOST}/v2/acts/{actor.replace('/', '~')}/run-sync-get-dataset-items"


def run_sync(actor: str, actor_input: dict, token: str, timeout_secs: int, max_charge_usd: float,
             opener: Callable = urllib.request.urlopen) -> list[dict]:
    """Run an allowed actor synchronously and return its dataset items (objects only)."""
    query = urllib.parse.urlencode({"timeout": int(timeout_secs), "maxTotalChargeUsd": float(max_charge_usd),
                                    "format": "json", "clean": "true"})
    req = urllib.request.Request(
        f"{run_url(actor)}?{query}", data=json.dumps(actor_input).encode("utf-8"), method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with opener(req, timeout=int(timeout_secs) + 30) as resp:  # noqa: S310 (fixed https host)
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise ApifyError("Apify rejected the token (401); store a new one with: isa.py apify-token set") from exc
        if exc.code == 402:
            raise ApifyError("Apify says the account has no usage left (402)") from exc
        raise ApifyError(f"Apify HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise ApifyError(f"could not reach Apify: {exc.reason}") from exc
    try:
        items = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ApifyError("Apify returned something that is not JSON") from exc
    if not isinstance(items, list):
        raise ApifyError("Apify returned an unexpected shape (expected a list of items)")
    return [i for i in items if isinstance(i, dict)]
