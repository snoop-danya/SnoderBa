# -*- coding: utf-8 -*-
import logging
import datetime
import asyncio
import aiohttp
import sqlite3
import os
import uuid
import random
from typing import Optional, List, Tuple

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.types import (
    InlineKeyboardMarkup, InlineKeyboardButton,
    Message, CallbackQuery, ContentType, FSInputFile
)
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.context import FSMContext

# ========== КОНФИГУРАЦИЯ ==========
API_TOKEN = "8902338562:AAF5uQYfNjYk4OBNkJyJji-qjgcUkyMQo_o"
CRYPTOBOT_TOKEN = "8727957543:AAHtKmtwT2LkdM1L6jBAnerFTd2Ey-UMcW4"
ADMIN_IDS = [8070273258]
PAYMENT_GROUP_ID = -1003792634725  # группа для чеков

# ========== ЦЕНЫ (ЛЕГКО РЕДАКТИРОВАТЬ) ==========
# Тарифы подписки
SUBSCRIPTION_PLANS = {
    "1": {"days": 1, "rub": 50, "usd": 3},
    "3": {"days": 3, "rub": 110, "usd": 4},
    "forever": {"days": 9999, "rub": 500, "usd": 6}
}

# Варианты пополнения баланса
DEPOSIT_AMOUNTS = [100, 200, 500, 1000]

# Реферальный бонус (в процентах)
REFERRAL_BONUS_PERCENT = 10


    # ========== ПОЧТЫ ДЛЯ РЕПОРТОВ (ТОЛЬКО TELEGRAM) ==========
REPORT_EMAILS = [
    "abuse@telegram.org",
    "dmca@telegram.org",
    "complaints@telegram.org",
    "copyright@telegram.org",
    "security@telegram.org",
    "support@telegram.org",
    "sticker@telegram.org",
    "abuse@mtprototest.com",
    "abuse@tdesktop.com",
    "reports@telegram.com"
]


# ========== ЛОГИ ==========
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ========== БОТ ==========
bot = Bot(token=API_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
storage = MemoryStorage()
dp = Dispatcher(storage=storage)

# ========== БАЗА ДАННЫХ ==========
DB = "bot_database.db"


def db_connect():
    conn = sqlite3.connect(DB, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def db_init():
    conn = db_connect()
    c = conn.cursor()

    # пользователи
    c.execute("""CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        name TEXT,
        username TEXT,
        registration_date TEXT,
        subscription_end TEXT,
        balance REAL DEFAULT 0,
        referrer INTEGER DEFAULT 0,
        last_report_ts INTEGER DEFAULT 0
    )""")

    # платежи на подписку (CryptoBot)
    c.execute("""CREATE TABLE IF NOT EXISTS payments (
        payment_id TEXT PRIMARY KEY,
        user_id INTEGER,
        days INTEGER,
        price_rub REAL,
        price_usd REAL,
        paid INTEGER DEFAULT 0,
        invoice_id TEXT,
        created_at TEXT
    )""")

    # заявки на пополнение баланса
    c.execute("""CREATE TABLE IF NOT EXISTS deposit_requests (
        request_id TEXT PRIMARY KEY,
        user_id INTEGER,
        amount REAL,
        status TEXT DEFAULT 'waiting',
        created_at TEXT,
        processed_at TEXT
    )""")

    # реквизиты карты
    c.execute("""CREATE TABLE IF NOT EXISTS card_info (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        card_text TEXT
    )""")

    # ПРОМОКОДЫ
    c.execute("""CREATE TABLE IF NOT EXISTS promocodes (
        code TEXT PRIMARY KEY,
        reward_type TEXT,  -- 'balance' или 'subscription'
        reward_value REAL,  -- сумма для balance, дни для subscription
        max_uses INTEGER DEFAULT 1,
        used_count INTEGER DEFAULT 0,
        created_by INTEGER,
        created_at TEXT
    )""")

    # ИСПОЛЬЗОВАННЫЕ ПРОМОКОДЫ ПОЛЬЗОВАТЕЛЯМИ
    c.execute("""CREATE TABLE IF NOT EXISTS promocode_usage (
        user_id INTEGER,
        code TEXT,
        used_at TEXT,
        PRIMARY KEY (user_id, code)
    )""")

    c.execute(
        "INSERT OR IGNORE INTO card_info (id, card_text) VALUES (1, '💳 Реквизиты для перевода(СБЕР):\n4279 3806 2622 2147\nПолучатель: Данил Вадимович Д.')")
    conn.commit()
    conn.close()


db_init()


# ========== FSM СОСТОЯНИЯ ==========
# ========== FSM СОСТОЯНИЯ (добавить новые состояния) ==========
class Form(StatesGroup):
    admin_broadcast = State()
    admin_set_card = State()
    admin_grant_balance = State()
    admin_check_balance = State()
    admin_grant_subscription = State()
    admin_create_promocode = State()  # общее состояние
    admin_create_promocode_type = State()  # для типа награды
    admin_create_promocode_value = State()  # для значения
    admin_create_promocode_code = State()  # для названия
    admin_create_promocode_max_uses = State()  # для лимита

    deposit_amount = State()
    deposit_proof = State()

    report_target = State()
    report_proof = State()

    enter_promocode = State()


# ========== ФУНКЦИИ БД ==========
def get_user(user_id: int):
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
    row = c.fetchone()
    conn.close()
    return row


def create_user(user_id: int, name: str, username: Optional[str], ref: int = 0):
    conn = db_connect()
    c = conn.cursor()
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c.execute(
        "INSERT OR IGNORE INTO users (user_id, name, username, registration_date, referrer) VALUES (?, ?, ?, ?, ?)",
        (user_id, name, username or "", now, ref if ref != user_id else 0)
    )
    conn.commit()
    conn.close()


def update_user_subscription(user_id: int, end_date: str):
    conn = db_connect()
    c = conn.cursor()
    c.execute("UPDATE users SET subscription_end = ? WHERE user_id = ?", (end_date, user_id))
    conn.commit()
    conn.close()


def update_balance(user_id: int, amount: float):
    conn = db_connect()
    c = conn.cursor()
    c.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (amount, user_id))
    conn.commit()
    conn.close()


def set_balance(user_id: int, amount: float):
    conn = db_connect()
    c = conn.cursor()
    c.execute("UPDATE users SET balance = ? WHERE user_id = ?", (amount, user_id))
    conn.commit()
    conn.close()


def get_balance(user_id: int) -> float:
    user = get_user(user_id)
    return user["balance"] if user else 0.0


def get_referrals_count(user_id: int) -> int:
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) AS cnt FROM users WHERE referrer = ?", (user_id,))
    row = c.fetchone()
    conn.close()
    return row["cnt"] if row else 0


def get_card_text():
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT card_text FROM card_info WHERE id = 1")
    row = c.fetchone()
    conn.close()
    return row["card_text"] if row else "Карта не указана."


def set_card_text(text: str):
    conn = db_connect()
    c = conn.cursor()
    c.execute("UPDATE card_info SET card_text = ? WHERE id = 1", (text,))
    conn.commit()
    conn.close()


# заявки на пополнение
def create_deposit_request(user_id: int, amount: float) -> str:
    req_id = str(uuid.uuid4())[:8]
    conn = db_connect()
    c = conn.cursor()
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c.execute(
        "INSERT INTO deposit_requests (request_id, user_id, amount, status, created_at) VALUES (?, ?, ?, 'waiting', ?)",
        (req_id, user_id, amount, now)
    )
    conn.commit()
    conn.close()
    return req_id


def get_deposit_requests(status: Optional[str] = None):
    conn = db_connect()
    c = conn.cursor()
    if status:
        c.execute("SELECT * FROM deposit_requests WHERE status = ? ORDER BY created_at DESC", (status,))
    else:
        c.execute("SELECT * FROM deposit_requests ORDER BY created_at DESC")
    rows = c.fetchall()
    conn.close()
    return rows


def update_deposit_request_status(req_id: str, status: str):
    conn = db_connect()
    c = conn.cursor()
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c.execute("UPDATE deposit_requests SET status = ?, processed_at = ? WHERE request_id = ?", (status, now, req_id))
    conn.commit()
    conn.close()


# платежи на подписку
def create_payment(payment_id: str, user_id: int, days: int, price_rub: float, price_usd: float,
                   invoice_id: str = None):
    conn = db_connect()
    c = conn.cursor()
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c.execute(
        "INSERT INTO payments (payment_id, user_id, days, price_rub, price_usd, paid, invoice_id, created_at) VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
        (payment_id, user_id, days, price_rub, price_usd, invoice_id, now)
    )
    conn.commit()
    conn.close()


def get_payment(payment_id: str):
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT * FROM payments WHERE payment_id = ?", (payment_id,))
    row = c.fetchone()
    conn.close()
    return row


def mark_payment_paid(payment_id: str):
    conn = db_connect()
    c = conn.cursor()
    c.execute("UPDATE payments SET paid = 1 WHERE payment_id = ?", (payment_id,))
    conn.commit()
    conn.close()


def update_payment_invoice_id(payment_id: str, invoice_id: str):
    conn = db_connect()
    c = conn.cursor()
    c.execute("UPDATE payments SET invoice_id = ? WHERE payment_id = ?", (invoice_id, payment_id))
    conn.commit()
    conn.close()


# реферальное вознаграждение
def give_referral_bonus(user_id: int, amount_rub: float):
    user = get_user(user_id)
    if user and user["referrer"]:
        bonus = amount_rub * (REFERRAL_BONUS_PERCENT / 100)
        update_balance(user["referrer"], bonus)
        try:
            bot.send_message(user["referrer"],
                             f"🎉 Ваш реферал совершил оплату на {amount_rub}₽!\n💰 Вы получили {bonus:.2f}₽ на баланс.")
        except:
            pass


# антиспам на репорты
REPORT_COOLDOWN = 60


def can_report(user_id: int) -> Tuple[bool, int]:
    user = get_user(user_id)
    if not user:
        return True, 0
    last = user["last_report_ts"] or 0
    now = int(datetime.datetime.now().timestamp())
    if now - last >= REPORT_COOLDOWN:
        return True, 0
    else:
        return False, REPORT_COOLDOWN - (now - last)


def update_last_report(user_id: int):
    conn = db_connect()
    c = conn.cursor()
    now = int(datetime.datetime.now().timestamp())
    c.execute("UPDATE users SET last_report_ts = ? WHERE user_id = ?", (now, user_id))
    conn.commit()
    conn.close()


# ========== ФУНКЦИИ ДЛЯ ПРОМОКОДОВ ==========
def create_promocode(code: str, reward_type: str, reward_value: float, max_uses: int, admin_id: int) -> bool:
    conn = db_connect()
    c = conn.cursor()
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        c.execute(
            "INSERT INTO promocodes (code, reward_type, reward_value, max_uses, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (code.upper(), reward_type, reward_value, max_uses, admin_id, now)
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def get_promocode(code: str):
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT * FROM promocodes WHERE code = ?", (code.upper(),))
    row = c.fetchone()
    conn.close()
    return row


def is_promocode_used_by_user(user_id: int, code: str) -> bool:
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT 1 FROM promocode_usage WHERE user_id = ? AND code = ?", (user_id, code.upper()))
    row = c.fetchone()
    conn.close()
    return row is not None


def use_promocode(user_id: int, code: str):
    conn = db_connect()
    c = conn.cursor()
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # записываем использование
    c.execute("INSERT INTO promocode_usage (user_id, code, used_at) VALUES (?, ?, ?)", (user_id, code.upper(), now))
    # увеличиваем счетчик использований
    c.execute("UPDATE promocodes SET used_count = used_count + 1 WHERE code = ?", (code.upper(),))
    conn.commit()
    conn.close()


def get_all_promocodes():
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT * FROM promocodes ORDER BY created_at DESC")
    rows = c.fetchall()
    conn.close()
    return rows


def delete_promocode(code: str):
    conn = db_connect()
    c = conn.cursor()
    c.execute("DELETE FROM promocodes WHERE code = ?", (code.upper(),))
    conn.commit()
    conn.close()


def apply_promocode_reward(user_id: int, code: str, reward_type: str, reward_value: float):
    if reward_type == "balance":
        update_balance(user_id, reward_value)
        return f"💰 На ваш баланс начислено {reward_value}₽ по промокоду!"
    elif reward_type == "subscription":
        end_date = datetime.datetime.now() + datetime.timedelta(days=int(reward_value))
        update_user_subscription(user_id, end_date.strftime("%Y-%m-%d %H:%M:%S"))
        return f"🎫 Вам активирована подписка на {int(reward_value)} дней по промокоду!"
    return None


# ========== КЛАВИАТУРЫ ==========
def main_menu():
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👤 Профиль", callback_data="profile"),
         InlineKeyboardButton(text="💰 Баланс", callback_data="balance")],
        [InlineKeyboardButton(text="💳 Купить подписку", callback_data="buy_subscription"),
         InlineKeyboardButton(text="💸 Пополнить баланс", callback_data="deposit")],
        [InlineKeyboardButton(text="🎁 Промокод", callback_data="enter_promocode"),
         InlineKeyboardButton(text="👥 Рефералы", callback_data="referrals")],
        [InlineKeyboardButton(text="⚠️ Репорт", callback_data="report_user"),
         InlineKeyboardButton(text="ℹ️ Информация", callback_data="info")]
    ])
    return kb


def admin_menu():
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📣 Рассылка", callback_data="admin_broadcast"),
         InlineKeyboardButton(text="💳 Изменить реквизиты", callback_data="admin_set_card")],
        [InlineKeyboardButton(text="🎁 Создать промокод", callback_data="admin_create_promocode"),
         InlineKeyboardButton(text="📋 Список промокодов", callback_data="admin_list_promocodes")],
        [InlineKeyboardButton(text="📊 Статистика (PDF)", callback_data="admin_stats_pdf")],
        [InlineKeyboardButton(text="💰 Выдать баланс", callback_data="admin_grant_balance"),
         InlineKeyboardButton(text="🔍 Проверить баланс", callback_data="admin_check_balance")],
        [InlineKeyboardButton(text="🎫 Выдать подписку", callback_data="admin_grant_subscription")],
        [InlineKeyboardButton(text="📋 Заявки на пополнение", callback_data="admin_show_requests")],
        [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu")]
    ])
    return kb


def deposit_keyboard():
    buttons = []
    row = []
    for i, amount in enumerate(DEPOSIT_AMOUNTS):
        row.append(InlineKeyboardButton(text=f"{amount}₽", callback_data=f"deposit_{amount}"))
        if (i + 1) % 2 == 0:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton(text="🔢 Своя сумма", callback_data="deposit_custom")])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def subscription_plans():
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=f"{SUBSCRIPTION_PLANS['1']['days']} день — {SUBSCRIPTION_PLANS['1']['rub']}₽ / {SUBSCRIPTION_PLANS['1']['usd']}$",
            callback_data="plan_1")],
        [InlineKeyboardButton(
            text=f"{SUBSCRIPTION_PLANS['3']['days']} дня — {SUBSCRIPTION_PLANS['3']['rub']}₽ / {SUBSCRIPTION_PLANS['3']['usd']}$",
            callback_data="plan_3")],
        [InlineKeyboardButton(
            text=f"Навсегда — {SUBSCRIPTION_PLANS['forever']['rub']}₽ / {SUBSCRIPTION_PLANS['forever']['usd']}$",
            callback_data="plan_forever")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="menu")]
    ])
    return kb


def plan_payment_buttons(payment_id: str):
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💎 Оплатить CryptoBot", callback_data=f"pay_crypto_{payment_id}")],
        [InlineKeyboardButton(text="💳 Оплатить картой", callback_data=f"pay_card_{payment_id}")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="buy_subscription")]
    ])
    return kb


# ========== ХЭНДЛЕРЫ ==========
@dp.message(F.text.startswith("/start"))
async def cmd_start(message: Message):
    args = message.text.split()
    ref = 0
    if len(args) > 1 and args[1].isdigit():
        ref = int(args[1])
    create_user(message.from_user.id, message.from_user.first_name, message.from_user.username, ref)
    await message.answer(
        f"✨ <b>Добро пожаловать, {message.from_user.first_name}!</b>\n\n"
        f"Я — многофункциональный бот с балансом, подписками и реферальной системой.\n"
        f"Используй кнопки ниже для навигации.",
        reply_markup=main_menu()
    )


@dp.callback_query(F.data == "menu")
async def cb_menu(cb: CallbackQuery):
    await safe_edit(cb.message.chat.id, cb.message.message_id, "🏠 <b>Главное меню</b>", main_menu())
    await cb.answer()


@dp.callback_query(F.data == "profile")
async def cb_profile(cb: CallbackQuery):
    user = get_user(cb.from_user.id)
    if not user:
        await cb.answer("Ошибка", show_alert=True)
        return
    sub_end = user["subscription_end"]
    balance = user["balance"]
    refs = get_referrals_count(cb.from_user.id)

    sub_text = "❌ Нет" if not sub_end else f"✅ до {sub_end[:10]}" if sub_end > datetime.datetime.now().strftime(
        "%Y-%m-%d %H:%M:%S") else "⚠️ Истекла"

    text = (
        f"👤 <b>Профиль</b>\n\n"
        f"🆔 ID: <code>{cb.from_user.id}</code>\n"
        f"👤 Имя: {user['name']}\n"
        f"🔗 Username: @{user['username'] or '-'}\n"
        f"📅 Регистрация: {user['registration_date'][:10]}\n"
        f"💼 Подписка: {sub_text}\n"
        f"💰 Баланс: {balance:.2f}₽\n"
        f"👥 Рефералов: {refs}\n"
    )

    kb_buttons = [[InlineKeyboardButton(text="🏠 Меню", callback_data="menu")]]

    if cb.from_user.id in ADMIN_IDS:
        kb_buttons.insert(0, [InlineKeyboardButton(text="🛠 Админ панель", callback_data="admin_panel")])

    kb = InlineKeyboardMarkup(inline_keyboard=kb_buttons)

    await safe_edit(cb.message.chat.id, cb.message.message_id, text, kb)
    await cb.answer()


@dp.callback_query(F.data == "balance")
async def cb_balance(cb: CallbackQuery):
    balance = get_balance(cb.from_user.id)
    await safe_edit(
        cb.message.chat.id, cb.message.message_id,
        f"💰 <b>Ваш баланс:</b> {balance:.2f}₽\n\nИспользуйте кнопку «Пополнить баланс» для пополнения.",
        main_menu()
    )
    await cb.answer()


@dp.callback_query(F.data == "deposit")
async def cb_deposit(cb: CallbackQuery):
    await safe_edit(cb.message.chat.id, cb.message.message_id, "💸 <b>Выберите сумму пополнения:</b>",
                    deposit_keyboard())
    await cb.answer()


@dp.callback_query(F.data.startswith("deposit_"))
async def cb_deposit_amount(cb: CallbackQuery, state: FSMContext):
    if cb.data == "deposit_custom":
        await state.set_state(Form.deposit_amount)
        await safe_edit(cb.message.chat.id, cb.message.message_id, "🔢 Введите сумму пополнения (число):")
        await cb.answer()
        return

    amount = int(cb.data.split("_")[1])
    req_id = create_deposit_request(cb.from_user.id, amount)
    card_text = get_card_text()

    text = (
        f"💳 <b>Создана заявка на пополнение #{req_id}</b>\n\n"
        f"💰 Сумма: {amount}₽\n\n"
        f"{card_text}\n\n"
        f"📎 <b>После перевода отправьте чек сюда же</b> (фото или скриншот)."
    )
    await state.update_data(request_id=req_id, amount=amount)
    await state.set_state(Form.deposit_proof)
    await safe_edit(cb.message.chat.id, cb.message.message_id, text, None)
    await cb.answer()


@dp.message(Form.deposit_amount, F.text)
async def deposit_custom_amount(message: Message, state: FSMContext):
    try:
        amount = float(message.text.strip())
        if amount <= 0:
            raise ValueError
    except:
        await message.answer("❌ Неверная сумма. Введите положительное число.")
        return
    req_id = create_deposit_request(message.from_user.id, amount)
    card_text = get_card_text()
    text = (
        f"💳 <b>Создана заявка на пополнение #{req_id}</b>\n\n"
        f"💰 Сумма: {amount}₽\n\n"
        f"{card_text}\n\n"
        f"📎 <b>После перевода отправьте чек сюда же</b> (фото или скриншот)."
    )
    await state.update_data(request_id=req_id, amount=amount)
    await state.set_state(Form.deposit_proof)
    await message.answer(text)


@dp.message(Form.deposit_proof, F.photo | F.document)
async def deposit_proof(message: Message, state: FSMContext):
    data = await state.get_data()
    req_id = data.get("request_id")
    amount = data.get("amount")

    caption = (
        f"📥 <b>Новая заявка на пополнение</b>\n"
        f"🆔 Заявка: #{req_id}\n"
        f"👤 Пользователь: @{message.from_user.username or '-'} (ID: {message.from_user.id})\n"
        f"💰 Сумма: {amount}₽\n"
        f"🕒 Создана: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
    )

    if message.photo:
        await bot.send_photo(PAYMENT_GROUP_ID, message.photo[-1].file_id, caption=caption)
    elif message.document:
        await bot.send_document(PAYMENT_GROUP_ID, message.document.file_id, caption=caption)

    await message.answer(
        "✅ Чек отправлен администратору. Ожидайте пополнения.\n"
        "Статус заявки вы можете узнать у администратора.",
        reply_markup=main_menu()
    )
    await state.clear()


# ========== ПОКУПКА ПОДПИСКИ ==========

@dp.callback_query(F.data == "buy_subscription")
async def cb_buy_subscription(cb: CallbackQuery):
    await safe_edit(cb.message.chat.id, cb.message.message_id, "💎 <b>Выберите тариф подписки:</b>",
                    subscription_plans())
    await cb.answer()


@dp.callback_query(F.data.startswith("plan_"))
async def cb_plan_selected(cb: CallbackQuery, state: FSMContext):
    key = cb.data.split("_")[1]
    plan = SUBSCRIPTION_PLANS.get(key)
    if not plan:
        await cb.answer("Ошибка")
        return

    user = get_user(cb.from_user.id)
    balance = user["balance"] if user else 0

    # Проверяем, достаточно ли баланса
    if balance >= plan["rub"]:
        # Списание с баланса
        update_balance(cb.from_user.id, -plan["rub"])

        # Активация подписки
        end_date = datetime.datetime.now() + datetime.timedelta(days=plan["days"])
        update_user_subscription(cb.from_user.id, end_date.strftime("%Y-%m-%d %H:%M:%S"))

        # Реферальное вознаграждение
        give_referral_bonus(cb.from_user.id, plan["rub"])

        await safe_edit(
            cb.message.chat.id, cb.message.message_id,
            f"✅ <b>Подписка активирована!</b>\n\n"
            f"📆 Тариф: {plan['days']} дней\n"
            f"💰 Списано с баланса: {plan['rub']}₽\n"
            f"📅 Действует до: {end_date.strftime('%d.%m.%Y %H:%M')}\n\n"
            f"Остаток на балансе: {balance - plan['rub']:.2f}₽",
            main_menu()
        )
        await cb.answer()
    else:
        # Не хватает баланса - предлагаем оплатить
        payment_id = f"sub_{cb.from_user.id}_{int(datetime.datetime.now().timestamp())}"
        create_payment(payment_id, cb.from_user.id, plan["days"], plan["rub"], plan["usd"])
        await state.update_data(payment_id=payment_id, plan=plan)

        need = plan["rub"] - balance
        await safe_edit(
            cb.message.chat.id, cb.message.message_id,
            f"⚠️ <b>Недостаточно средств на балансе!</b>\n\n"
            f"💰 Ваш баланс: {balance:.2f}₽\n"
            f"💎 Стоимость тарифа: {plan['rub']}₽\n"
            f"❌ Не хватает: {need:.2f}₽\n\n"
            f"Выберите способ оплаты:",
            plan_payment_buttons(payment_id)
        )
        await cb.answer()


@dp.callback_query(F.data.startswith("pay_crypto_"))
async def cb_pay_crypto(cb: CallbackQuery, state: FSMContext):
    payment_id = cb.data.split("_")[2]
    payment = get_payment(payment_id)
    if not payment:
        await cb.answer("Платёж не найден")
        return

    async with aiohttp.ClientSession() as session:
        headers = {"Crypto-Pay-API-Token": CRYPTOBOT_TOKEN}
        payload = {
            "amount": payment["price_usd"],
            "asset": "USDT",
            "description": f"Подписка {payment['days']} дней",
            "payload": payment_id,
            "expires_in": 600
        }
        try:
            async with session.post("https://pay.crypt.bot/api/createInvoice", headers=headers, json=payload,
                                    timeout=10) as resp:
                res = await resp.json()
        except Exception as e:
            logger.error(f"Crypto error: {e}")
            await cb.answer("Ошибка создания счёта", show_alert=True)
            return

    if res.get("ok"):
        inv_url = res["result"]["pay_url"]
        inv_id = res["result"]["invoice_id"]
        update_payment_invoice_id(payment_id, inv_id)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="💎 Оплатить", url=inv_url)],
            [InlineKeyboardButton(text="🔄 Проверить оплату", callback_data=f"check_crypto_{payment_id}")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="buy_subscription")]
        ])
        await safe_edit(cb.message.chat.id, cb.message.message_id, "💸 Счёт создан. Перейдите к оплате:", kb)
    else:
        await cb.answer("Ошибка: " + str(res), show_alert=True)


@dp.callback_query(F.data.startswith("check_crypto_"))
async def cb_check_crypto(cb: CallbackQuery):
    payment_id = cb.data.split("_")[2]
    payment = get_payment(payment_id)
    if not payment or not payment["invoice_id"]:
        await cb.answer("Платёж не найден")
        return

    async with aiohttp.ClientSession() as session:
        headers = {"Crypto-Pay-API-Token": CRYPTOBOT_TOKEN}
        try:
            async with session.get("https://pay.crypt.bot/api/getInvoices", headers=headers,
                                   params={"invoice_ids": payment["invoice_id"]}, timeout=10) as resp:
                res = await resp.json()
        except:
            await cb.answer("Ошибка проверки", show_alert=True)
            return

    if res.get("ok") and res["result"]["items"]:
        inv = res["result"]["items"][0]
        if inv["status"] == "paid":
            mark_payment_paid(payment_id)
            end_date = datetime.datetime.now() + datetime.timedelta(days=payment["days"])
            update_user_subscription(payment["user_id"], end_date.strftime("%Y-%m-%d %H:%M:%S"))
            give_referral_bonus(payment["user_id"], payment["price_rub"])
            await safe_edit(cb.message.chat.id, cb.message.message_id, "✅ Оплата получена! Подписка активирована.",
                            main_menu())
        else:
            await cb.answer("Счёт ещё не оплачен", show_alert=True)
    else:
        await cb.answer("Не удалось проверить", show_alert=True)


@dp.callback_query(F.data.startswith("pay_card_"))
async def cb_pay_card(cb: CallbackQuery, state: FSMContext):
    payment_id = cb.data.split("_")[2]
    payment = get_payment(payment_id)
    if not payment:
        await cb.answer("Ошибка")
        return

    card_text = get_card_text()
    text = (
        f"💳 <b>Оплата подписки</b>\n\n"
        f"Сумма: {payment['price_rub']}₽\n\n"
        f"{card_text}\n\n"
        f"📎 После оплаты отправьте чек администратору: @HarikCVV\n"
        f"Укажите в сообщении <code>{payment_id}</code>"
    )
    await safe_edit(cb.message.chat.id, cb.message.message_id, text, main_menu())
    await cb.answer()


# ========== ПРОМОКОДЫ ==========
@dp.callback_query(F.data == "enter_promocode")
async def cb_enter_promocode(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Form.enter_promocode)
    await safe_edit(cb.message.chat.id, cb.message.message_id, "🎁 <b>Введите промокод:</b>")
    await cb.answer()


@dp.message(Form.enter_promocode, F.text)
async def process_promocode(message: Message, state: FSMContext):
    code = message.text.strip().upper()
    promocode = get_promocode(code)

    if not promocode:
        await message.answer("❌ Промокод не найден!")
        await state.clear()
        await message.answer("🏠 Главное меню", reply_markup=main_menu())
        return

    # проверяем лимит использований
    if promocode["used_count"] >= promocode["max_uses"]:
        await message.answer("❌ Промокод уже использован максимальное количество раз!")
        await state.clear()
        await message.answer("🏠 Главное меню", reply_markup=main_menu())
        return

    # проверяем, не использовал ли уже пользователь
    if is_promocode_used_by_user(message.from_user.id, code):
        await message.answer("❌ Вы уже использовали этот промокод!")
        await state.clear()
        await message.answer("🏠 Главное меню", reply_markup=main_menu())
        return

    # применяем награду
    reward_msg = apply_promocode_reward(message.from_user.id, code, promocode["reward_type"], promocode["reward_value"])
    if reward_msg:
        use_promocode(message.from_user.id, code)
        await message.answer(f"✅ Промокод активирован!\n\n{reward_msg}")
    else:
        await message.answer("❌ Ошибка при активации промокода!")

    await state.clear()
    await message.answer("🏠 Главное меню", reply_markup=main_menu())


# ========== РЕФЕРАЛЫ ==========
@dp.callback_query(F.data == "referrals")
async def cb_referrals(cb: CallbackQuery):
    bot_info = await bot.get_me()
    link = f"https://t.me/{bot_info.username}?start={cb.from_user.id}"
    count = get_referrals_count(cb.from_user.id)
    text = (
        f"👥 <b>Реферальная система</b>\n\n"
        f"🔗 Ваша ссылка:\n<code>{link}</code>\n\n"
        f"👥 Приведено: {count}\n"
        f"💰 Вы получаете {REFERRAL_BONUS_PERCENT}% от каждого платежа реферала на ваш баланс."
    )
    await safe_edit(cb.message.chat.id, cb.message.message_id, text, main_menu())
    await cb.answer()


# ========== РЕПОРТ (ИМИТАЦИЯ ОТПРАВКИ ЖАЛОБ) ==========
async def send_fake_reports(target: str, user_id: int, username: str):
    """Имитация отправки жалоб на разные почты"""
    # Выбираем 5-10 случайных почт для имитации
    selected_emails = random.sample(REPORT_EMAILS, random.randint(5, 10))

    reports = []
    for email in selected_emails:
        report = {
            "email": email,
            "target": target,
            "from_user": f"@{username}" if username else f"ID:{user_id}",
            "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "status": random.choice(["sent", "delivered", "pending"])
        }
        reports.append(report)
    return reports


@dp.callback_query(F.data == "report_user")
async def cb_report_user(cb: CallbackQuery, state: FSMContext):
    user = get_user(cb.from_user.id)
    if not user or not user["subscription_end"] or user["subscription_end"] < datetime.datetime.now().strftime(
            "%Y-%m-%d %H:%M:%S"):
        await cb.answer("❌ Функция доступна только при активной подписке!", show_alert=True)
        return

    ok, wait = can_report(cb.from_user.id)
    if not ok:
        await cb.answer(f"⏳ Подождите {wait // 60} минут перед следующим репортом", show_alert=True)
        return

    await state.set_state(Form.report_target)
    await safe_edit(cb.message.chat.id, cb.message.message_id, "⚠️ Введите юзернейм или ID жертвы:")
    await cb.answer()


@dp.message(Form.report_target, F.text)
async def report_target(message: Message, state: FSMContext):
    await state.update_data(target=message.text.strip())
    await state.set_state(Form.report_proof)
    await message.answer("📎 Прикрепите доказательства (фото/документ) или напишите описание:")


@dp.message(Form.report_proof, F.photo | F.document | F.text)
async def report_proof(message: Message, state: FSMContext):
    data = await state.get_data()
    target = data.get("target")

    # Имитация отправки жалоб на почты
    reports = await send_fake_reports(target, message.from_user.id, message.from_user.username)

    # Отправляем админам информацию о репорте (для контроля)
    caption = (
        f"🚨 <b>НОВЫЙ РЕПОРТ (имитация)</b>\n"
        f"👤 От: @{message.from_user.username or '-'} (ID: {message.from_user.id})\n"
        f"🎯 Цель: {target}\n"
        f"🕒 Время: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"📧 Отправлено жалоб на {len(reports)} почтовых адресов"
    )

    if message.text:
        await bot.send_message(PAYMENT_GROUP_ID, caption + f"\n📝 Описание:\n{message.text}")
    elif message.photo:
        await bot.send_photo(PAYMENT_GROUP_ID, message.photo[-1].file_id, caption=caption)
    elif message.document:
        await bot.send_document(PAYMENT_GROUP_ID, message.document.file_id, caption=caption)

    update_last_report(message.from_user.id)

    # Показываем пользователю имитацию отправки
    msg = await message.answer("⏳ Отправка жалоб... 0%")

    for i in range(1, 11):
        await asyncio.sleep(0.3)
        progress = i * 10
        await msg.edit_text(f"⏳ Отправка жалоб... {progress}%")

    # Формируем отчет для пользователя
    result_text = "✅ <b>Репорт отправлен!</b>\n\n"
    result_text += f"🎯 Цель: {target}\n"
    result_text += f"📧 Жалобы отправлены на {len(reports)} почтовых адресов:\n\n"

    for r in reports[:5]:  # показываем первые 5 для краткости
        result_text += f"• {r['email']} — {r['status']}\n"

    if len(reports) > 5:
        result_text += f"\nи ещё {len(reports) - 5} адресов...\n"

    result_text += "\n⚠️ Администрация рассмотрит жалобу в ближайшее время."

    await msg.edit_text(result_text)
    await state.clear()
    await message.answer("🏠 Главное меню", reply_markup=main_menu())


# ========== ИНФО ==========
@dp.callback_query(F.data == "info")
async def cb_info(cb: CallbackQuery):
    text = (
        "ℹ️ <b>Информация о боте</b>\n\n"
        "👑 Владелец: @Dexp0v\n"
        "👨‍💻 Поддержка: @Dexp0v_send_bot\n"
        "📢 Отзывы: @otzivdexpovstudio\n\n"
        "✨ Возможности:\n"
        "• Подписка через СБП\n"
        "• Пополнение баланса с заявками\n"
        "• Реферальная система (10%)\n"
        "• Промокоды на баланс и подписку\n"
        "• Репорт-система для активных пользователей"
    )
    await safe_edit(cb.message.chat.id, cb.message.message_id, text, main_menu())
    await cb.answer()


# ========== АДМИН-ПАНЕЛЬ ==========
@dp.callback_query(F.data == "admin_panel")
async def cb_admin_panel(cb: CallbackQuery):
    if cb.from_user.id not in ADMIN_IDS:
        await cb.answer("🚫 Доступ только для администраторов", show_alert=True)
        return
    await safe_edit(cb.message.chat.id, cb.message.message_id, "🛠 <b>Админ-панель</b>", admin_menu())
    await cb.answer()


# рассылка
@dp.callback_query(F.data == "admin_broadcast")
async def admin_broadcast(cb: CallbackQuery, state: FSMContext):
    if cb.from_user.id not in ADMIN_IDS:
        return
    await state.set_state(Form.admin_broadcast)
    await safe_edit(cb.message.chat.id, cb.message.message_id, "📣 Введите текст рассылки:")
    await cb.answer()


@dp.message(Form.admin_broadcast, F.text)
async def do_broadcast(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        return
    conn = db_connect()
    c = conn.cursor()
    c.execute("SELECT user_id FROM users")
    users = c.fetchall()
    conn.close()
    sent = 0
    for u in users:
        try:
            await bot.send_message(u["user_id"], f"📢 <b>Рассылка</b>\n\n{message.text}")
            sent += 1
            await asyncio.sleep(0.05)
        except:
            pass
    await message.answer(f"✅ Рассылка завершена. Отправлено: {sent}")
    await state.clear()


# изменить карту
@dp.callback_query(F.data == "admin_set_card")
async def admin_set_card(cb: CallbackQuery, state: FSMContext):
    if cb.from_user.id not in ADMIN_IDS:
        return
    await state.set_state(Form.admin_set_card)
    await safe_edit(cb.message.chat.id, cb.message.message_id, "💳 Отправьте новый текст с реквизитами карты:")
    await cb.answer()


@dp.message(Form.admin_set_card, F.text)
async def do_set_card(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        return
    set_card_text(message.text.strip())
    await message.answer("✅ Реквизиты карты обновлены.")
    await state.clear()


# выдать баланс
@dp.callback_query(F.data == "admin_grant_balance")
async def admin_grant_balance(cb: CallbackQuery, state: FSMContext):
    if cb.from_user.id not in ADMIN_IDS:
        return
    await state.set_state(Form.admin_grant_balance)
    await safe_edit(cb.message.chat.id, cb.message.message_id,
                    "💰 Введите: <code>user_id сумма</code> (например: 123456789 100)")
    await cb.answer()


@dp.message(Form.admin_grant_balance, F.text)
async def do_grant_balance(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        return
    parts = message.text.strip().split()
    if len(parts) != 2:
        await message.answer("❌ Неверный формат. Используйте: user_id сумма")
        return
    try:
        uid = int(parts[0])
        amount = float(parts[1])
    except:
        await message.answer("❌ Ошибка в данных")
        return
    update_balance(uid, amount)
    await message.answer(f"✅ Пользователю {uid} начислено {amount}₽")
    await state.clear()


# проверить баланс
@dp.callback_query(F.data == "admin_check_balance")
async def admin_check_balance(cb: CallbackQuery, state: FSMContext):
    if cb.from_user.id not in ADMIN_IDS:
        return
    await state.set_state(Form.admin_check_balance)
    await safe_edit(cb.message.chat.id, cb.message.message_id, "🔍 Введите user_id:")
    await cb.answer()


@dp.message(Form.admin_check_balance, F.text)
async def do_check_balance(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        return
    try:
        uid = int(message.text.strip())
    except:
        await message.answer("❌ Введите число")
        return
    bal = get_balance(uid)
    await message.answer(f"💰 Баланс пользователя {uid}: {bal:.2f}₽")
    await state.clear()


# выдать подписку
@dp.callback_query(F.data == "admin_grant_subscription")
async def admin_grant_subscription(cb: CallbackQuery, state: FSMContext):
    if cb.from_user.id not in ADMIN_IDS:
        return
    await state.set_state(Form.admin_grant_subscription)
    await safe_edit(cb.message.chat.id, cb.message.message_id,
                    "🎫 Введите: <code>user_id дни</code> (например: 123456789 30)")
    await cb.answer()


@dp.message(Form.admin_grant_subscription, F.text)
async def do_grant_subscription(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        return
    parts = message.text.strip().split()
    if len(parts) != 2:
        await message.answer("❌ Неверный формат. Используйте: user_id дни")
        return
    try:
        uid = int(parts[0])
        days = int(parts[1])
    except:
        await message.answer("❌ Ошибка")
        return
    end = datetime.datetime.now() + datetime.timedelta(days=days)
    update_user_subscription(uid, end.strftime("%Y-%m-%d %H:%M:%S"))
    await message.answer(f"✅ Пользователю {uid} выдана подписка на {days} дней (до {end.strftime('%Y-%m-%d')})")
    await state.clear()


# ========== АДМИН: ПРОМОКОДЫ ==========
# ========== АДМИН: ПРОМОКОДЫ (ИСПРАВЛЕННЫЕ ОБРАБОТЧИКИ) ==========
@dp.callback_query(F.data == "admin_create_promocode")
async def admin_create_promocode_start(cb: CallbackQuery, state: FSMContext):
    if cb.from_user.id not in ADMIN_IDS:
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💰 На баланс", callback_data="promo_type_balance")],
        [InlineKeyboardButton(text="🎫 На подписку", callback_data="promo_type_subscription")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_panel")]
    ])
    await safe_edit(cb.message.chat.id, cb.message.message_id, "🎁 <b>Выберите тип награды для промокода:</b>", kb)
    await cb.answer()
    await state.set_state(Form.admin_create_promocode_type)


@dp.callback_query(F.data.startswith("promo_type_"))
async def admin_create_promocode_type(cb: CallbackQuery, state: FSMContext):
    if cb.from_user.id not in ADMIN_IDS:
        return
    reward_type = cb.data.split("_")[2]  # balance или subscription
    await state.update_data(reward_type=reward_type)

    if reward_type == "balance":
        await safe_edit(cb.message.chat.id, cb.message.message_id,
                        "💰 Введите сумму начисления (в рублях, например: 100):")
    else:
        await safe_edit(cb.message.chat.id, cb.message.message_id, "🎫 Введите количество дней подписки (например: 30):")
    await cb.answer()
    await state.set_state(Form.admin_create_promocode_value)


@dp.message(Form.admin_create_promocode_value, F.text)
async def admin_create_promocode_value(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        return

    try:
        reward_value = float(message.text.strip())
        if reward_value <= 0:
            raise ValueError
    except:
        await message.answer("❌ Введите положительное число! Например: 100 или 30")
        return

    await state.update_data(reward_value=reward_value)
    await message.answer("📝 Введите название промокода (латиницей, без пробелов, например: SUMMER2024):")
    await state.set_state(Form.admin_create_promocode_code)


@dp.message(Form.admin_create_promocode_code, F.text)
async def admin_create_promocode_code(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        return

    code = message.text.strip().upper()
    if not code or " " in code:
        await message.answer("❌ Название промокода не должно содержать пробелов! Используйте буквы и цифры.")
        return

    # Проверяем, не существует ли уже такой промокод
    existing = get_promocode(code)
    if existing:
        await message.answer("❌ Промокод с таким названием уже существует! Придумайте другое название.")
        return

    await state.update_data(code=code)
    await message.answer("🔢 Введите максимальное количество использований (цифра, например: 10):")
    await state.set_state(Form.admin_create_promocode_max_uses)


@dp.message(Form.admin_create_promocode_max_uses, F.text)
async def admin_create_promocode_max_uses(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        return

    try:
        max_uses = int(message.text.strip())
        if max_uses <= 0:
            raise ValueError
    except:
        await message.answer("❌ Введите положительное целое число! Например: 10")
        return

    data = await state.get_data()
    code = data.get("code")
    reward_type = data.get("reward_type")
    reward_value = data.get("reward_value")

    success = create_promocode(code, reward_type, reward_value, max_uses, message.from_user.id)

    if success:
        reward_text = f"{reward_value}₽" if reward_type == "balance" else f"{int(reward_value)} дней"
        await message.answer(
            f"✅ <b>Промокод создан!</b>\n\n"
            f"🔖 Код: <code>{code}</code>\n"
            f"🎁 Тип: {'💰 Баланс' if reward_type == 'balance' else '🎫 Подписка'}\n"
            f"📦 Награда: {reward_text}\n"
            f"🔢 Макс. использований: {max_uses}\n\n"
            f"Пользователи могут активировать его в меню «🎁 Промокод»"
        )
    else:
        await message.answer("❌ Ошибка при создании промокода!")

    await state.clear()
    await message.answer("🏠 Админ-панель", reply_markup=admin_menu())


@dp.callback_query(F.data == "admin_list_promocodes")
async def admin_list_promocodes(cb: CallbackQuery):
    if cb.from_user.id not in ADMIN_IDS:
        return

    promocodes = get_all_promocodes()

    if not promocodes:
        await safe_edit(cb.message.chat.id, cb.message.message_id, "📭 Нет созданных промокодов.", admin_menu())
        await cb.answer()
        return

    text = "🎁 <b>Список промокодов:</b>\n\n"
    buttons = []

    for p in promocodes:
        reward_text = f"{p['reward_value']}₽" if p['reward_type'] == 'balance' else f"{int(p['reward_value'])} дн."
        text += f"🔹 <code>{p['code']}</code>\n"
        text += f"   Тип: {'💰 Баланс' if p['reward_type'] == 'balance' else '🎫 Подписка'}\n"
        text += f"   Награда: {reward_text}\n"
        text += f"   Использовано: {p['used_count']}/{p['max_uses']}\n\n"
        buttons.append([InlineKeyboardButton(text=f"❌ Удалить {p['code']}", callback_data=f"delete_promo_{p['code']}")])

    buttons.append([InlineKeyboardButton(text="🔙 Назад", callback_data="admin_panel")])
    kb = InlineKeyboardMarkup(inline_keyboard=buttons)

    await safe_edit(cb.message.chat.id, cb.message.message_id, text, kb)
    await cb.answer()


@dp.callback_query(F.data.startswith("delete_promo_"))
async def admin_delete_promocode(cb: CallbackQuery):
    if cb.from_user.id not in ADMIN_IDS:
        return

    code = cb.data.replace("delete_promo_", "")
    delete_promocode(code)

    await cb.answer(f"✅ Промокод {code} удален!", show_alert=True)

    # обновляем список
    await admin_list_promocodes(cb)


# показать заявки на пополнение
@dp.callback_query(F.data == "admin_show_requests")
async def admin_show_requests(cb: CallbackQuery):
    if cb.from_user.id not in ADMIN_IDS:
        return
    requests = get_deposit_requests(status="waiting")
    if not requests:
        await safe_edit(cb.message.chat.id, cb.message.message_id, "📭 Нет активных заявок на пополнение.", admin_menu())
        await cb.answer()
        return

    text = "📋 <b>Заявки на пополнение (ожидают):</b>\n\n"
    for r in requests:
        text += f"🆔 <code>{r['request_id']}</code> | {r['amount']}₽ | от {r['user_id']}\n"

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Одобрить", callback_data="admin_approve"),
         InlineKeyboardButton(text="❌ Отклонить", callback_data="admin_reject")],
        [InlineKeyboardButton(text="🔙 Назад", callback_data="admin_panel")]
    ])
    await safe_edit(cb.message.chat.id, cb.message.message_id, text, kb)
    await cb.answer()


@dp.callback_query(F.data == "admin_approve")
async def admin_approve_request(cb: CallbackQuery, state: FSMContext):
    if cb.from_user.id not in ADMIN_IDS:
        return
    await safe_edit(cb.message.chat.id, cb.message.message_id, "✏️ Введите ID заявки для одобрения:")
    await state.set_state("waiting_approve_id")


@dp.callback_query(F.data == "admin_reject")
async def admin_reject_request(cb: CallbackQuery, state: FSMContext):
    if cb.from_user.id not in ADMIN_IDS:
        return
    await safe_edit(cb.message.chat.id, cb.message.message_id, "✏️ Введите ID заявки для отклонения:")
    await state.set_state("waiting_reject_id")


@dp.message(lambda msg: msg.text and msg.from_user.id in ADMIN_IDS)
async def process_approve_reject(message: Message, state: FSMContext):
    current = await state.get_state()
    if current == "waiting_approve_id":
        req_id = message.text.strip()
        requests = get_deposit_requests(status="waiting")
        req = None
        for r in requests:
            if r["request_id"] == req_id:
                req = r
                break
        if not req:
            await message.answer("❌ Заявка не найдена или уже обработана.")
            await state.clear()
            return
        update_deposit_request_status(req_id, "approved")
        update_balance(req["user_id"], req["amount"])
        await message.answer(f"✅ Заявка {req_id} одобрена. Пользователю начислено {req['amount']}₽.")
        try:
            await bot.send_message(req["user_id"],
                                   f"✅ Ваша заявка на пополнение #{req_id} на {req['amount']}₽ одобрена! Баланс пополнен.")
        except:
            pass
        await state.clear()
    elif current == "waiting_reject_id":
        req_id = message.text.strip()
        update_deposit_request_status(req_id, "rejected")
        await message.answer(f"❌ Заявка {req_id} отклонена.")
        try:
            req = get_deposit_requests()
            for r in req:
                if r["request_id"] == req_id:
                    await bot.send_message(r["user_id"], f"❌ Ваша заявка #{req_id} на пополнение отклонена.")
                    break
        except:
            pass
        await state.clear()
    else:
        await state.clear()


# статистика PDF
def fetch_stats_data():
    conn = db_connect()
    c = conn.cursor()
    c.execute(
        "SELECT * FROM users WHERE subscription_end IS NOT NULL AND subscription_end >= datetime('now') ORDER BY subscription_end DESC")
    active = c.fetchall()
    c.execute(
        "SELECT * FROM users WHERE subscription_end IS NULL OR subscription_end < datetime('now') ORDER BY registration_date DESC")
    inactive = c.fetchall()
    conn.close()
    return active, inactive


def generate_pdf():
    active, inactive = fetch_stats_data()
    lines = [
        "📊 СТАТИСТИКА БОТА",
        f"Дата: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        f"Активная подписка ({len(active)}):",
    ]
    for u in active:
        lines.append(f"ID: {u['user_id']} | {u['name']} | подписка до {u['subscription_end'][:10]}")
    lines.append(f"\nОстальные ({len(inactive)}):")
    for u in inactive:
        lines.append(f"ID: {u['user_id']} | {u['name']} | рег: {u['registration_date'][:10]}")

    fname = f"stats_{int(datetime.datetime.now().timestamp())}.pdf"
    try:
        from fpdf import FPDF
        pdf = FPDF()
        pdf.add_page()
        pdf.set_font("Arial", size=10)
        for line in lines:
            pdf.cell(0, 6, line, ln=True)
        pdf.output(fname)
        return fname
    except:
        try:
            from reportlab.pdfgen import canvas
            c = canvas.Canvas(fname)
            y = 800
            for line in lines:
                c.drawString(50, y, line[:100])
                y -= 15
                if y < 50:
                    c.showPage()
                    y = 800
            c.save()
            return fname
        except:
            return None


@dp.callback_query(F.data == "admin_stats_pdf")
async def admin_stats_pdf(cb: CallbackQuery):
    if cb.from_user.id not in ADMIN_IDS:
        return
    fname = generate_pdf()
    if fname and os.path.exists(fname):
        await bot.send_document(cb.message.chat.id, FSInputFile(fname), caption="📊 Статистика бота")
        os.remove(fname)
    else:
        await cb.message.answer("❌ Ошибка генерации PDF. Установите fpdf2 или reportlab")
    await cb.answer()


# безопасный edit
async def safe_edit(chat_id, msg_id, text, kb=None):
    try:
        await bot.edit_message_text(chat_id=chat_id, message_id=msg_id, text=text, reply_markup=kb)
    except Exception as e:
        if "not modified" in str(e).lower():
            return
        logger.warning(f"Edit error: {e}")


# ========== ЗАПУСК ==========
async def main():
    logger.info("Бот запущен")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())