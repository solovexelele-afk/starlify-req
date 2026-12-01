"""Platega (docs.platega.com): ссылка на оплату в рублях и проверка статуса."""
import os
import re
from decimal import Decimal

import aiohttp

METHODS = {"card": (11, "картой"), "sbp": (2, "по СБП")}


def _env(name, default=""):
    return os.getenv(name, default).strip()


def configured():
    return bool(_env("PLATEGA_MERCHANT_ID") and _env("PLATEGA_SECRET"))


def parse(text):
    """'ru card 500 за звёзды' -> ('card', Decimal('500'), 'за звёзды') или None."""
    m = re.fullmatch(r"/?ru(?:@\w+)?\s+(card|sbp)\s+(\d{1,7}(?:[.,]\d{1,2})?)\s*(?:rub|руб\.?|р\.?|₽)?(?:\s+(.{1,200}))?",
                     text.strip(), re.I | re.S)
    if not m:
        return None
    amount = Decimal(m[2].replace(",", "."))
    return (m[1].lower(), amount, (m[3] or "").strip()) if amount > 0 else None


async def _call(method, path, **kwargs):
    url = _env("PLATEGA_URL", "https://api.payplatform.cc").rstrip("/") + path
    headers = {"X-MerchantId": _env("PLATEGA_MERCHANT_ID"), "X-Secret": _env("PLATEGA_SECRET")}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        async with session.request(method, url, headers=headers, **kwargs) as response:
            body = await response.json(content_type=None)
            if response.status != 200:
                raise RuntimeError(f"Platega {response.status}: {(body or {}).get('message')}")
    return body


async def create(kind, amount, description, buyer_id):
    """Возвращает (номер транзакции, ссылка на оплату)."""
    back = _env("PLATEGA_RETURN_URL", "https://starlify.xyz")
    body = await _call("POST", "/transaction/process", json={
        "paymentMethod": METHODS[kind][0],
        "paymentDetails": {"amount": float(amount), "currency": "RUB"},
        "description": description or "Оплата Starlify",
        "return": back, "failedUrl": back,
        "metadata": {"userId": str(buyer_id), "user_email": f"{buyer_id}@telegram.org"},
    })
    return body["transactionId"], body["redirect"]


async def status(transaction_id):
    return (await _call("GET", f"/transaction/{transaction_id}"))["status"]
