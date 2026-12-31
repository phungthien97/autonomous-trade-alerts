from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


def compute_spendable(
    cash_usd: float,
    available_funds_usd: float | None,
    gross_position_value_usd: float | None = None,
) -> float:
    """Funds the bot may use for a BUY under never-borrow (Q1.2 / R4).

    - Prefer AvailableFunds when flat: allows same-day unsettled sell credit
      even if TotalCashValue briefly lags (Q2.5).
    - With open stock, AvailableFunds often exceeds cash by the loanable
      portion of those shares (margin). Cap at cash so we never size off
      borrowed buying power. Also min() with AF when AF < cash (cushion).
    - If gross is unknown (None), cap at cash — safer than allowing leverage.

    Amounts are in the broker account currency (see AccountSnapshot.account_currency).
    """
    cash = max(0.0, float(cash_usd))
    avail = cash if available_funds_usd is None else max(0.0, float(available_funds_usd))
    if gross_position_value_usd is None:
        return min(cash, avail)
    if float(gross_position_value_usd) > 1e-6:
        return min(cash, avail)
    return avail


def _norm_ccy(currency: str | None) -> str:
    return str(currency or "USD").upper()


def _rate_for(
    currency: str,
    fx_rates: Mapping[str, float] | None,
    *,
    account_currency: str | None = None,
) -> float | None:
    """BASE units per 1 unit of ``currency`` from the IBKR ledger map.

    Account currency and BASE are treated as 1.0 when they match the bookkeeping
    currency (IBKR quotes other currencies against BASE).
    """
    ccy = _norm_ccy(currency)
    acct = _norm_ccy(account_currency) if account_currency else None
    if ccy in {"BASE", ""} or (acct and ccy == acct):
        return 1.0
    if not fx_rates:
        return None
    raw = fx_rates.get(ccy)
    if raw is None:
        return None
    try:
        rate = float(raw)
    except (TypeError, ValueError):
        return None
    return rate if rate > 0 else None


def convert_amount(
    amount: float,
    *,
    from_currency: str,
    to_currency: str,
    fx_rates: Mapping[str, float] | None,
    account_currency: str | None = None,
) -> float:
    """Convert ``amount`` between currencies using IBKR BASE-per-unit rates.

    ``amount_to = amount_from * rate[from] / rate[to]``.

    Same currency → pass through. Missing either rate when currencies differ →
    return 0.0 (block sizing; never treat native cash as the target currency).
    """
    amt = max(0.0, float(amount))
    src = _norm_ccy(from_currency)
    dst = _norm_ccy(to_currency)
    if src == dst:
        return amt
    # BASE and the account bookkeeping currency are aliases when account is BASE.
    acct = _norm_ccy(account_currency) if account_currency else None
    if acct and {src, dst} <= {acct, "BASE"}:
        return amt
    rate_from = _rate_for(src, fx_rates, account_currency=account_currency)
    rate_to = _rate_for(dst, fx_rates, account_currency=account_currency)
    if rate_from is None or rate_to is None:
        return 0.0
    return amt * rate_from / rate_to


def to_usd(
    amount: float,
    *,
    account_currency: str,
    usd_cad_rate: float | None = None,
    fx_rates: Mapping[str, float] | None = None,
) -> float:
    """Convert account-currency amount to USD for US equity share sizing.

    Prefer ``fx_rates`` (full IBKR ledger map). ``usd_cad_rate`` remains as a
    compatibility shim when only the USD leg is known (CAD/BASE accounts).
    """
    ccy = _norm_ccy(account_currency)
    rates: dict[str, float] | None
    if fx_rates:
        rates = {str(k).upper(): float(v) for k, v in fx_rates.items() if float(v) > 0}
    elif usd_cad_rate is not None and float(usd_cad_rate) > 0 and ccy in {"CAD", "BASE"}:
        rates = {"USD": float(usd_cad_rate), "BASE": 1.0, ccy: 1.0}
    else:
        rates = None
    return convert_amount(
        amount,
        from_currency=ccy,
        to_currency="USD",
        fx_rates=rates,
        account_currency=ccy,
    )


def derive_usd_cad_rate(
    fx_rates: Mapping[str, float] | None,
    *,
    account_currency: str | None = None,
) -> float | None:
    """Compat: BASE (or CAD account) units per 1 USD from the ledger map."""
    if not fx_rates:
        return None
    usd = fx_rates.get("USD")
    if usd is None:
        return None
    try:
        rate = float(usd)
    except (TypeError, ValueError):
        return None
    return rate if rate > 0 else None


NATIVE_ACCOUNT_AMOUNT_FIELDS = (
    "cash_native",
    "buying_power_native",
    "available_funds_native",
    "spendable_native",
    "broker_equity_native",
    "gross_position_value_native",
    "accrued_cash_native",
)

LEGACY_USD_SUFFIXED_NATIVE_FIELDS = (
    "cash_usd",
    "buying_power_usd",
    "available_funds_usd",
    "equity_usd",
    "broker_equity_usd",
    "gross_position_value_usd",
    "accrued_cash_usd",
)

TRUE_USD_AMOUNT_FIELDS = (
    "spendable_usd",
    "trading_budget_usd",
    "invested_usd",
    "available_bot_usd",
    "effective_budget_usd",
    "unallocated_profit_usd",
)


def currency_field_semantics(account_currency: str | None) -> dict[str, object]:
    """Machine-readable meaning of legacy and explicit currency-labelled fields."""
    currency = _norm_ccy(account_currency)
    return {
        "account_currency": currency,
        "native_amount_fields": list(NATIVE_ACCOUNT_AMOUNT_FIELDS),
        "usd_amount_fields": list(TRUE_USD_AMOUNT_FIELDS),
        "legacy_usd_suffixed_native_fields": list(LEGACY_USD_SUFFIXED_NATIVE_FIELDS),
        "artifact_semantics": {
            "account_nav.csv": f"account-level NetLiquidation in native account currency ({currency})",
            "equity.csv": (
                "legacy per-sleeve diagnostic artifact; Portfolio_Value is not account NAV "
                "and may combine native sleeve cash with USD stock marks"
            ),
        },
    }


@dataclass(frozen=True)
class AccountSnapshot:
    """Broker balances used for sizing and never-borrow.

    Field names keep a ``_usd`` suffix for history, but cash/equity/gross/AF
    values are in ``account_currency`` from IBKR (often CAD on Canada paper).
    Do not convert those for display or the daily NAV log — that breaks Day P&L.

    For US equity buys, use ``spendable_usd`` which converts account currency→USD
    via ``fx_rates`` (IBKR ledger map) so share qty matches USD prices.
    """

    cash_usd: float
    buying_power_usd: float
    equity_usd: float
    available_funds_usd: float | None = None
    gross_position_value_usd: float | None = None
    accrued_cash_usd: float | None = None
    account_currency: str = "USD"
    usd_cad_rate: float | None = None
    fx_rates: dict[str, float] | None = None

    @property
    def cash_native(self) -> float:
        """Broker TotalCashValue in account currency despite the legacy field name."""
        return self.cash_usd

    @property
    def buying_power_native(self) -> float:
        """Broker BuyingPower in account currency despite the legacy field name."""
        return self.buying_power_usd

    @property
    def equity_native(self) -> float:
        """Broker NetLiquidation in account currency despite the legacy field name."""
        return self.equity_usd

    @property
    def available_funds_native(self) -> float | None:
        """Broker AvailableFunds in account currency despite the legacy field name."""
        return self.available_funds_usd

    @property
    def gross_position_value_native(self) -> float | None:
        """Broker GrossPositionValue in account currency despite the legacy field name."""
        return self.gross_position_value_usd

    @property
    def accrued_cash_native(self) -> float | None:
        """Broker AccruedCash in account currency despite the legacy field name."""
        return self.accrued_cash_usd

    @property
    def spendable_native(self) -> float:
        """Never-borrow pool in account currency (CAD on Canada paper)."""
        return compute_spendable(
            self.cash_usd,
            self.available_funds_usd,
            self.gross_position_value_usd,
        )

    @property
    def spendable_usd(self) -> float:
        """Never-borrow pool in USD for US share prices / debit checks."""
        return to_usd(
            self.spendable_native,
            account_currency=self.account_currency,
            usd_cad_rate=self.usd_cad_rate,
            fx_rates=self.fx_rates,
        )
