"""Currency-aware money formatting shared by the pipeline, policy engine, and reasoning."""

from typing import Optional

CURRENCY_SYMBOLS = {"USD": "$", "INR": "₹", "EUR": "€", "GBP": "£"}


def format_money(amount: Optional[float], currency: Optional[str] = "USD", signed: bool = False) -> str:
    code = (currency or "USD").upper()
    prefix = CURRENCY_SYMBOLS.get(code, f"{code} ")
    value = amount or 0.0
    sign = "-" if value < 0 else ("+" if signed else "")
    return f"{sign}{prefix}{abs(value):,.2f}"
