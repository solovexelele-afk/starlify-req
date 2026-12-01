"""Личный бот реквизитов: /ru card кидает сохранённые реквизиты, /sp 3usdt выставляет счёт Starlify Pay.
Работает в чате с ботом, в группах, в личных чатах через Telegram Business и в любом чате через @имя_бота."""
import asyncio
import logging
import os
import re
import time
from decimal import Decimal
from html import escape

import aiohttp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.types import InlineQuery, InlineQueryResultArticle, InputTextMessageContent, Message
from aiohttp import web
from dotenv import load_dotenv

import db
import platega
import posting

load_dotenv()
log = logging.getLogger("req")
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
OWNERS = {int(x) for x in os.getenv("OWNER_IDS", "").replace(" ", "").split(",") if x.isdigit()}
PAY_KEY = os.getenv("STARLIFY_PAY_KEY", "").strip()
PAY_URL = os.getenv("STARLIFY_PAY_URL", "https://starlify.xyz").strip().rstrip("/")
RESERVED = {"start", "help", "set", "del", "list", "id", "sp", "post", "add", "cancel"}
HELP = ("<b>Реквизиты</b>\n\n"
        "Сохранить: <code>/set ru card</code>, а со следующей строки сам текст\n"
        "Отправить: <code>/ru card</code>\n"
        "Список: /list\nУдалить: <code>/del ru card</code>\n\n"
        "Рубли через Platega: <code>/ru card 500</code> или <code>/ru sbp 500 за звёзды</code>\n"
        "Пост в каналы с закреплением: /post, добавить канал: <code>/add @канал</code>\n"
        "Счёт Starlify Pay: <code>/sp 3usdt</code> или <code>/sp 1.5 gram за дизайн</code>\n\n"
        "В любом чате: напиши имя этого бота и название, например <code>ru card</code>.")
router = Router()
_invoices = {}          # (сумма, валюта, описание) -> (когда, счёт): чтобы не плодить счета
_links = {}             # запрос на оплату в рублях -> (когда, текст)
_waiting = {}           # транзакция Platega -> (когда, подпись); после перезапуска не отслеживаются


def key_of(text):
    """'/RU@bot  Card' -> 'ru card'"""
    words = text.strip().lstrip("/").lower().split()
    if words:
        words[0] = words[0].split("@")[0]
    return " ".join(words)[:60]


def parse_sp(args):
    """'3usdt за кофе' -> ('3', 'USDT', 'за кофе') или None."""
    m = re.fullmatch(r"(\d{1,9}(?:[.,]\d{1,9})?)\s*(usdt|gram|ton)(?:\s+(.{1,200}))?", args.strip(), re.I | re.S)
    if not m:
        return None
    amount = m[1].replace(",", ".")
    if Decimal(amount) <= 0:
        return None
    currency = "USDT" if m[2].lower() == "usdt" else "GRAM"
    return amount, currency, (m[3] or "").strip()


async def invoice(amount, currency, description):
    key = (amount, currency, description)
    cached = _invoices.get(key)
    if cached and time.time() - cached[0] < 600:
        return cached[1]
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        async with session.post(f"{PAY_URL}/pay/api/createInvoice", headers={"Starlify-Pay-API-Token": PAY_KEY},
                                json={"amount": amount, "currency": currency, "description": description,
                                      "expires_in": 86400}) as response:
            body = await response.json(content_type=None)
    if not body.get("ok"):
        raise RuntimeError(str(body.get("error")))
    _invoices[key] = (time.time(), body["result"])
    return body["result"]


def invoice_text(inv):
    about = f"\n{escape(inv['description'])}" if inv.get("description") else ""
    return (f"<b>Счёт на {inv['amount']} {inv['currency']}</b>{about}\n\n"
            f"Оплатить: {inv['bot_url']}\nДругим кошельком: {inv['pay_url']}")


async def rub_link(kind, amount, description, buyer_id):
    """Сообщение со ссылкой Platega. Повтор той же команды 10 минут отдаёт ту же ссылку."""
    key = (kind, amount, description, buyer_id)
    cached = _links.get(key)
    if cached and time.time() - cached[0] < 600:
        return cached[1]
    transaction, url = await platega.create(kind, amount, description, buyer_id)
    about = f"\n{escape(description)}" if description else ""
    text = f"<b>Оплата {platega.METHODS[kind][1]}: {amount} ₽</b>{about}\n\n{escape(url)}"
    _links[key] = (time.time(), text)
    _waiting[transaction] = (time.time(), f"{amount} ₽ {platega.METHODS[kind][1]}")
    return text


async def watch(bot: Bot):
    """Сообщает владельцу, когда оплата в рублях прошла или отменилась."""
    while True:
        await asyncio.sleep(20)
        for transaction, (since, label) in list(_waiting.items()):
            try:
                state = await platega.status(transaction)
            except Exception as error:
                log.warning("Статус %s: %r", transaction, error)
                state = None
            if state in (None, "PENDING") and time.time() - since < 7200:
                continue
            _waiting.pop(transaction, None)
            if state in (None, "PENDING"):
                continue
            mark = "Оплачено" if state == "CONFIRMED" else f"Статус {state}"
            for owner in OWNERS:
                try:
                    await bot.send_message(owner, f"{mark}: {label}\n<code>{escape(transaction)}</code>")
                except Exception:
                    log.warning("Не доставлено %s", owner, exc_info=True)


async def answer_for(text, buyer_id=0):
    """Текст ответа на команду-реквизит или None, если такой команды нет."""
    key = key_of(text)
    command, _, args = key.partition(" ")
    if command == "sp":
        parts = parse_sp(text.strip().partition(" ")[2])
        if not parts:
            return "Формат: <code>/sp 3usdt</code> или <code>/sp 1.5 gram за дизайн</code>"
        if not PAY_KEY:
            return "Не задан STARLIFY_PAY_KEY"
        try:
            return invoice_text(await invoice(*parts))
        except Exception as error:
            log.warning("Счёт не создан: %r", error)
            return "Не получилось выставить счёт, попробуй ещё раз"
    rub = platega.parse(text)
    if rub:
        if not platega.configured():
            return "Не заданы PLATEGA_MERCHANT_ID и PLATEGA_SECRET"
        try:
            return await rub_link(*rub, buyer_id or min(OWNERS, default=0))
        except Exception as error:
            log.warning("Platega: %r", error)
            return "Не получилось создать ссылку на оплату, попробуй ещё раз"
    saved = await db.get(key)
    if saved is None and key in ("ru card", "ru sbp"):
        return f"Укажи сумму: <code>/{key} 500</code>"
    return escape(saved) if saved is not None else None


# ---------------------------------------------------------------- чат с ботом и группы
@router.message(F.text.startswith("/"))
async def command(message: Message):
    if message.from_user.id not in OWNERS:
        if message.chat.type == "private":
            if key_of(message.text) == "id":
                await message.answer(f"Твой ID: <code>{message.from_user.id}</code>")
            else:
                await message.answer("Это личный бот.")
        return
    first, _, body = message.text.partition("\n")
    key = key_of(first)
    name = key.partition(" ")[0]
    private = message.chat.type == "private"
    if name in ("start", "help"):
        return await message.answer(HELP) if private else None
    if name == "id":
        return await message.answer(f"Твой ID: <code>{message.from_user.id}</code>")
    if name == "set":
        if not private:
            return await message.answer("Сохранять реквизиты можно только в личке с ботом.")
        target = key.partition(" ")[2]
        if not target or target.partition(" ")[0] in RESERVED or not body.strip():
            return await message.answer("Так:\n<code>/set ru card\nтекст реквизитов</code>")
        await db.put(target, body.strip()[:3500])
        return await message.answer(f"Сохранил. Отправить: <code>/{escape(target)}</code>")
    if name == "del":
        done = await db.delete(key.partition(" ")[2])
        return await message.answer("Удалил." if done else "Такого нет.")
    if name == "list":
        if not private:
            return None
        keys = await db.keys()
        return await message.answer("\n".join(f"<code>/{escape(k)}</code>" for k in keys) or "Пока пусто. /help")
    reply = await answer_for(message.text)
    if reply is not None:
        await message.answer(reply)
    elif private:
        await message.answer("Не знаю такой команды. /list")


# ---------------------------------------------------------------- личные чаты через Telegram Business
@router.business_message(F.text.startswith("/"))
async def business(message: Message, bot: Bot):
    if not message.from_user or message.from_user.id not in OWNERS:
        return          # команды собеседника игнорируются
    connection = await bot.get_business_connection(message.business_connection_id)
    if connection.user.id not in OWNERS:
        return
    reply = await answer_for(message.text, message.chat.id)      # в личном чате это покупатель
    if reply is not None:
        await message.answer(reply)


# ---------------------------------------------------------------- @имя_бота в любом чате
@router.inline_query()
async def inline(query: InlineQuery):
    results = []
    if query.from_user.id in OWNERS:
        text = query.query.strip().lstrip("/")
        if platega.parse(text) and text.lower().endswith(("р", "rub", "руб", "₽")):
            body = await answer_for(text)
            results.append(("rub", "Ссылка на оплату в рублях", body))
        elif text.lower().startswith("sp "):
            if PAY_KEY and parse_sp(text[3:]):
                try:
                    inv = await invoice(*parse_sp(text[3:]))
                    results.append(("pay", f"Счёт {inv['amount']} {inv['currency']}", invoice_text(inv)))
                except Exception as error:
                    log.warning("Счёт не создан: %r", error)
        else:
            found = [k for k in await db.keys() if text.lower() in k][:20]
            results = [(str(i), k, escape(await db.get(k))) for i, k in enumerate(found)]
    await query.answer(
        [InlineQueryResultArticle(id=i, title=title, input_message_content=InputTextMessageContent(
            message_text=body, parse_mode="HTML")) for i, title, body in results],
        cache_time=0, is_personal=True)


async def serve():
    """Нужно только на Render: открытый порт и самопинг, чтобы бесплатный сервис не засыпал."""
    app = web.Application()
    app.router.add_get("/", lambda _: web.Response(text="ok"))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.environ["PORT"])).start()
    url = os.getenv("RENDER_EXTERNAL_URL", "")
    while True:
        await asyncio.sleep(600)
        if url:
            try:
                async with aiohttp.ClientSession() as session:
                    await session.get(url)
            except Exception:
                log.warning("Самопинг не прошёл", exc_info=True)


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not BOT_TOKEN:
        raise SystemExit("Впиши BOT_TOKEN в .env")
    if not OWNERS:
        log.warning("OWNER_IDS пуст: напиши боту /id и впиши число")
    await db.init()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML", link_preview_is_disabled=True))
    dp = Dispatcher()
    dp.include_router(posting.build(OWNERS))      # раньше общего обработчика команд
    dp.include_router(router)
    tasks = [asyncio.create_task(watch(bot))]
    if os.getenv("PORT"):
        tasks.append(asyncio.create_task(serve()))
    try:
        await dp.start_polling(bot)
    finally:
        for task in tasks:
            task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
