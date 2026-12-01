"""/post: одно сообщение в выбранные каналы с закреплением. Только для владельца, только в личке с ботом."""
import asyncio
import logging
from html import escape

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, ChatMemberUpdated, InlineKeyboardButton, InlineKeyboardMarkup, Message

import db

log = logging.getLogger("posting")


class Post(StatesGroup):
    content = State()
    pick = State()


def build(owners):
    router = Router()
    mine = (F.chat.type == "private") & F.from_user.id.in_(owners)

    @router.my_chat_member(F.chat.type == "channel")
    async def added(event: ChatMemberUpdated, bot: Bot):
        if event.new_chat_member.status != "administrator":
            return await db.drop_channel(event.chat.id)
        if event.from_user.id not in owners:      # чужие каналы в список не попадают
            return
        await db.add_channel(event.chat.id, event.chat.title or "Канал")
        await bot.send_message(event.from_user.id, f"Канал «{escape(event.chat.title or '')}» добавлен. /post")

    @router.message(Command("add"), mine)
    async def add(message: Message, command: CommandObject, bot: Bot):
        """/add @channel — если бот уже был администратором."""
        try:
            chat = await bot.get_chat((command.args or "").strip().replace("https://t.me/", "@"))
            me = await bot.get_chat_member(chat.id, bot.id)
            you = await bot.get_chat_member(chat.id, message.from_user.id)
            assert chat.type == "channel" and me.status == "administrator" and you.status in ("creator", "administrator")
        except Exception:
            return await message.answer("Формат: <code>/add @канал</code>. Бот и ты должны быть админами канала.")
        await db.add_channel(chat.id, chat.title)
        await message.answer(f"Канал «{escape(chat.title)}» добавлен.")

    @router.message(Command("post"), mine)
    async def post(message: Message, state: FSMContext):
        await state.clear()
        if not await db.channels():
            return await message.answer("Сначала добавь бота админом в канал (права: публиковать и редактировать "
                                        "сообщения) или напиши <code>/add @канал</code>.")
        await state.set_state(Post.content)
        await message.answer("Пришли сообщение для публикации: текст, фото, видео или файл. Отмена: /cancel")

    @router.message(Command("cancel"), mine)
    async def cancel(message: Message, state: FSMContext):
        await state.clear()
        await message.answer("Отменил.")

    async def keyboard(picked):
        rows = [[InlineKeyboardButton(text=("✓ " if chat in picked else "") + title[:40], callback_data=f"p:{chat}")]
                for chat, title in await db.channels()]
        rows += [[InlineKeyboardButton(text="Выбрать все", callback_data="p:all")],
                 [InlineKeyboardButton(text="Опубликовать и закрепить", callback_data="p:pin")],
                 [InlineKeyboardButton(text="Только опубликовать", callback_data="p:send")],
                 [InlineKeyboardButton(text="Отмена", callback_data="p:no")]]
        return InlineKeyboardMarkup(inline_keyboard=rows)

    @router.message(Post.content, mine, ~F.text.startswith("/"))
    async def content(message: Message, state: FSMContext):
        if message.media_group_id:
            await state.clear()
            return await message.answer("Альбомы пока не поддерживаются: пришли одно фото или видео. /post")
        await state.set_state(Post.pick)
        await state.update_data(source=message.message_id, picked=[])
        await message.reply("Куда опубликовать?", reply_markup=await keyboard([]))

    @router.callback_query(Post.pick, F.data.startswith("p:"), F.from_user.id.in_(owners))
    async def pick(call: CallbackQuery, state: FSMContext, bot: Bot):
        action = call.data[2:]
        data = await state.get_data()
        picked = data["picked"]
        if action == "no":
            await state.clear()
            await call.message.edit_text("Отменил.")
            return await call.answer()
        if action not in ("pin", "send"):
            every = [chat for chat, _ in await db.channels()]
            if action == "all":
                new = [] if len(picked) == len(every) else every
            else:
                chat = int(action)
                new = [c for c in picked if c != chat] if chat in picked else picked + [chat]
            if new != picked:
                await state.update_data(picked=new)
                await call.message.edit_reply_markup(reply_markup=await keyboard(new))
            return await call.answer()
        if not picked:
            return await call.answer("Выбери хотя бы один канал", show_alert=True)
        await state.clear()      # повторное нажатие не отправит дважды
        await call.answer()
        await call.message.edit_text("Публикую…")
        titles = dict(await db.channels())
        lines = []
        for chat in picked:
            name = escape(titles.get(chat, str(chat)))
            try:
                sent = await bot.copy_message(chat, call.message.chat.id, data["source"])
            except Exception as error:
                log.warning("Публикация в %s: %r", chat, error)
                lines.append(f"✗ {name}: не опубликовано")
                continue
            if action == "pin":
                try:
                    await bot.pin_chat_message(chat, sent.message_id)
                except Exception as error:
                    log.warning("Закрепление в %s: %r", chat, error)
                    lines.append(f"✓ {name}: опубликовано, не закреплено (нужно право «редактировать сообщения»)")
                    continue
            lines.append(f"✓ {name}")
            await asyncio.sleep(0.5)
        await call.message.edit_text("\n".join(lines))

    return router
