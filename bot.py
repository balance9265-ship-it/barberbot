import asyncio
import csv
import datetime
import logging
import os
import sqlite3
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

# ================= КОНФИГУРАЦИЯ =================
# Токен автоматически берется из поля "Bot Token" на сайте Bothost.
# Если вдруг бот не запустится — впиши токен вручную в кавычках ниже:
BOT_TOKEN = os.getenv("BOT_TOKEN") or "ВСТАВЬ_СЮДА_ТОКЕН_ОТ_BOTFATHER"

ADMIN_ID = 851966537  # <-- ОБЯЗАТЕЛЬНО замени на свой ID из @getmyid_bot (только цифры!)

YANDEX_MAPS_URL = "https://yandex.ru/maps/"  # Сюда потом вставишь ссылку на Яндекс.Карты

BARBERS = {
    "1": "Алексей (Топ-барбер)",
    "2": "Виктор (Бренд-барбер)",
    "3": "Максим (Барбер)",
}
SERVICES = {
    "haircut": {"name": "Мужская стрижка", "price": 1500},
    "beard": {"name": "Моделирование бороды", "price": 1000},
    "combo": {"name": "Комбо (Стрижка + Борода)", "price": 2200},
    "kids": {"name": "Детская стрижка (до 12 лет)", "price": 1200},
}
TIME_SLOTS = ["10:00", "12:00", "14:00", "16:00", "18:00", "20:00"]

VIBES = {
    "coffee_chat": "☕️ Эспрессо/Американо + Пообщаться",
    "coffee_silent": "☕️ Кофе + 🤫 Стрижка в тишине (отдохнуть)",
    "drink_relax": "🥃 Прохладительный напиток + Релакс",
    "silent_only": "🤫 Просто стрижка в полной тишине",
    "standard": "👍 На усмотрение мастера",
}

# Пути специально исправлены для работы на сервере!
DB_PATH = "barbershop.db"
EXCEL_PATH = "clients_base.csv"


# ================= БАЗА ДАННЫХ =================
def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        """CREATE TABLE IF NOT EXISTS appointments
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  user_id INTEGER,
                  user_name TEXT,
                  phone TEXT,
                  barber_id TEXT,
                  service_id TEXT,
                  date TEXT,
                  time TEXT,
                  vibe TEXT DEFAULT 'Стандарт',
                  price INTEGER DEFAULT 0)"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS users
                 (user_id INTEGER PRIMARY KEY,
                  user_name TEXT,
                  bonus INTEGER DEFAULT 300,
                  visits INTEGER DEFAULT 0,
                  last_barber TEXT,
                  last_service TEXT,
                  last_visit_date TEXT,
                  reminded INTEGER DEFAULT 1)"""
    )
    conn.commit()
    conn.close()


def register_or_get_user(user_id: int, user_name: str):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        "SELECT user_id, user_name, bonus, visits, last_barber, last_service FROM users WHERE user_id=?",
        (user_id,),
    )
    user = c.fetchone()
    if not user:
        c.execute(
            "INSERT INTO users (user_id, user_name, bonus, visits) VALUES (?, ?, 300, 0)",
            (user_id, user_name),
        )
        conn.commit()
        user = (user_id, user_name, 300, 0, None, None)
    conn.close()
    return user


def get_free_slots(barber_id: str, date: str) -> list:
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        "SELECT time FROM appointments WHERE barber_id=? AND date=?",
        (barber_id, date),
    )
    booked = [row[0] for row in c.fetchall()]
    conn.close()
    return [slot for slot in TIME_SLOTS if slot not in booked]


def export_to_excel() -> str:
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        "SELECT id, user_id, user_name, phone, barber_id, service_id, date, time, vibe, price FROM appointments ORDER BY date, time"
    )
    rows = c.fetchall()
    conn.close()

    with open(EXCEL_PATH, mode="w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file, delimiter=";")
        writer.writerow(
            [
                "ID",
                "Telegram ID",
                "Клиент",
                "Телефон",
                "Мастер",
                "Услуга",
                "Цена со скидкой (₽)",
                "Дата",
                "Время",
                "Пожелания / Акция",
            ]
        )

        total_sum = 0
        for row in rows:
            app_id, u_id, u_name, phone, b_id, s_id, date, time, vibe, saved_price = row
            barber_name = BARBERS.get(b_id, "Неизвестно")
            service_name = SERVICES.get(s_id, {}).get("name", "Услуга")
            price = saved_price if saved_price and saved_price > 0 else SERVICES.get(s_id, {}).get("price", 0)
            total_sum += price
            writer.writerow(
                [app_id, u_id, u_name, phone, barber_name, service_name, price, date, time, vibe]
            )

        writer.writerow([])
        writer.writerow(["", "", "", "", "", "ИТОГО ВЫРУЧКА:", total_sum, "", "", ""])

    return EXCEL_PATH


# ================= МАШИНА СОСТОЯНИЙ (FSM) =================
class BookingState(StatesGroup):
    barber = State()
    service = State()
    date = State()
    time = State()
    vibe = State()
    phone = State()


class AdminReplyState(StatesGroup):
    waiting_for_reply = State()


class ReviewState(StatesGroup):
    waiting_for_bad_review = State()


bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()


# Главное меню (в ДЕМО-режиме кнопка Админа видна каждому покупателю!)
def main_menu_kb(user_id: int = None):
    user = register_or_get_user(user_id, "Гость") if user_id else None
    kb = [
        [InlineKeyboardButton(text="✂️ Записаться на стрижку", callback_data="book_start")],
        [InlineKeyboardButton(text="🔥 Горящие окна на сегодня (-15%)", callback_data="hot_slots")],
    ]
    if user and user[4] and user[5]:
        b_name = BARBERS.get(user[4], "").split()[0]
        kb.append(
            [InlineKeyboardButton(text=f"🔄 Мне как в прошлый раз (к {b_name})", callback_data="book_repeat")]
        )

    kb.extend(
        [
            [
                InlineKeyboardButton(text="💎 VIP-карта", callback_data="vip_card"),
                InlineKeyboardButton(text="📅 Мои записи", callback_data="my_bookings"),
            ],
            [
                InlineKeyboardButton(text="⭐️ Оценить визит (+150 ₽)", callback_data="leave_review"),
                InlineKeyboardButton(text="📸 Фото стрижки", callback_data="send_photo_info"),
            ],
            [
                InlineKeyboardButton(text="💵 Прайс-лист", callback_data="prices"),
                InlineKeyboardButton(text="📍 Контакты", callback_data="contacts"),
            ],
            [InlineKeyboardButton(text="👑 ДЕМО ДЛЯ ВЛАДЕЛЬЦА (Админка + Excel)", callback_data="admin_panel")],
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=kb)


# ================= ДЕМО АДМИН-ПАНЕЛЬ =================
@router.callback_query(F.data == "admin_panel")
async def show_admin_panel(call: CallbackQuery):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📊 Скачать базу клиентов в Excel", callback_data="export_excel")],
            [InlineKeyboardButton(text="🔥 Тест рассылки «Горящие окна (-15%)»", callback_data="broadcast_hot")],
            [InlineKeyboardButton(text="⏰ Тест авто-возврата «Пора стричься!»", callback_data="test_retention")],
            [InlineKeyboardButton(text="🔙 Назад в меню клиента", callback_data="back_to_main")],
        ]
    )
    await call.message.edit_text(
        "👑 <b>КАБИНЕТ ВЛАДЕЛЬЦА БАРБЕРШОПА (Демо-режим):</b>\n\n"
        "В реальной работе эта кнопка видна <b>только вам (владельцу)</b>. Здесь вы можете протестировать главные фишки бота:\n\n"
        "1️⃣ <b>Выгрузка в Excel</b> — готовая таблица со всеми клиентами и выручкой.\n"
        "2️⃣ <b>Горящие окна</b> — рассылка о свободных местах на сегодня со скидкой.\n"
        "3️⃣ <b>Авто-возврат (21 день)</b> — бот сам зовет клиента обратно.\n"
        "4️⃣ <b>Защита от плохих отзывов</b> — поставьте 1-3 звезды в меню «Оценить визит» и увидите магию!",
        parse_mode="HTML",
        reply_markup=kb,
    )


@router.callback_query(F.data == "broadcast_hot")
async def broadcast_hot_slots(call: CallbackQuery):
    hot_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔥 Забрать горящее окно (-15%)", callback_data="hot_slots")]
        ]
    )
    await call.message.answer(
        "🔥 <b>[ПРИМЕР РАССЫЛКИ ПО БАЗЕ КЛИЕНТОВ]:</b>\n\n"
        "Друзья, у наших мастеров освободилось несколько свободных мест на сегодня.\n"
        "При записи через кнопку ниже действует <b>специальная скидка -15%</b> на любую услугу! Успейте занять удобное время:",
        parse_mode="HTML",
        reply_markup=hot_kb,
    )
    await call.answer("Вот так клиенты получают пуш-рассылку!", show_alert=True)


@router.callback_query(F.data == "test_retention")
async def test_retention_msg(call: CallbackQuery):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔄 Записаться к своему мастеру", callback_data="book_repeat")],
            [InlineKeyboardButton(text="✂️ Выбрать другое время/услугу", callback_data="book_start")],
        ]
    )
    await call.message.answer(
        f"👋 <b>[АВТО-СООБЩЕНИЕ ЧЕРЕЗ 21 ДЕНЬ]:</b>\n\n"
        f"Привет, {call.from_user.first_name}! 💈\n"
        "Прошло уже 3 недели с твоей прошлой стрижки — форма и окантовка наверняка начали отрастать.\n"
        "На твоей VIP-карте ждут бонусные рубли! Освежим образ на этой неделе?",
        parse_mode="HTML",
        reply_markup=kb,
    )
    await call.answer("Тестовое напоминание отправлено!", show_alert=True)


# ================= ОТЗЫВЫ (ЩИТ РЕПУТАЦИИ) =================
def rating_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⭐️ 1", callback_data="rate_1"),
                InlineKeyboardButton(text="⭐️ 2", callback_data="rate_2"),
                InlineKeyboardButton(text="⭐️ 3", callback_data="rate_3"),
                InlineKeyboardButton(text="⭐️ 4", callback_data="rate_4"),
                InlineKeyboardButton(text="⭐️ 5", callback_data="rate_5"),
            ],
            [InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")],
        ]
    )


@router.callback_query(F.data == "leave_review")
async def ask_for_review(call: CallbackQuery):
    await call.message.edit_text(
        "💈 <b>Тест «Щита репутации»:</b>\n\n"
        "• Если нажмете <b>4 или 5 звезд</b> — бот даст бонусы и отправит клиента на Яндекс.Карты.\n"
        "• Если нажмете <b>1, 2 или 3 звезды</b> — бот перехватит негатив и отправит жалобу владельцу!\n\n"
        "Попробуйте оба варианта:",
        parse_mode="HTML",
        reply_markup=rating_kb(),
    )


@router.callback_query(F.data.startswith("askrev_"))
async def admin_trigger_review(call: CallbackQuery):
    client_id = int(call.data.split("_")[1])
    await bot.send_message(
        client_id,
        "💈 <b>Спасибо, что были у нас сегодня!</b>\n\n"
        "Как вам новая стрижка и атмосфера? Оцените визит от 1 до 5 звезд, а мы начислим вам <b>+150 бонусных рублей</b> на следующий визит! 🎁",
        parse_mode="HTML",
        reply_markup=rating_kb(),
    )
    await call.answer("✅ Запрос на отзыв отправлен клиенту!", show_alert=True)


@router.callback_query(F.data.in_({"rate_4", "rate_5"}))
async def handle_good_review(call: CallbackQuery):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("UPDATE users SET bonus = bonus + 150 WHERE user_id = ?", (call.from_user.id,))
    conn.commit()
    conn.close()

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📍 Оставить отзыв на Яндекс.Картах", url=YANDEX_MAPS_URL)],
            [InlineKeyboardButton(text="🔙 В главное меню", callback_data="back_to_main")],
        ]
    )
    await call.message.edit_text(
        "🔥 <b>Спасибо за высокую оценку! Мы счастливы стараться для вас!</b>\n"
        "🎁 На вашу VIP-карту уже зачислено <b>+150 бонусных рублей</b>.\n\n"
        "🙏 <i>Нам и вашему мастеру будет безумно приятно, если вы черкнете буквально пару слов о нас на Яндекс.Картах по кнопке ниже!</i>",
        parse_mode="HTML",
        reply_markup=kb,
    )


@router.callback_query(F.data.in_({"rate_1", "rate_2", "rate_3"}))
async def handle_bad_review(call: CallbackQuery, state: FSMContext):
    stars = call.data[-1]
    await state.update_data(stars=stars)
    await call.message.edit_text(
        "😔 <b>Нам искренне жаль, что мы не оправдали ваших ожиданий...</b>\n\n"
        "Пожалуйста, напишите в ответном сообщении, что именно вам не понравилось?\n\n"
        "<i>Ваше сообщение попадет напрямую управляющему барбершопа, и мы обязательно решим этот вопрос!</i>",
        parse_mode="HTML",
    )
    await state.set_state(ReviewState.waiting_for_bad_review)


@router.message(ReviewState.waiting_for_bad_review)
async def forward_bad_review_to_admin(message: Message, state: FSMContext):
    data = await state.get_data()
    stars = data.get("stars", "1")
    uid = message.from_user.id

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("UPDATE users SET bonus = bonus + 150 WHERE user_id = ?", (uid,))
    conn.commit()
    conn.close()

    await message.answer(
        "🙏 <b>Спасибо за обратную связь!</b>\n"
        "Ваше обращение уже передано лично руководителю (+150 бонусных рублей зачислены на ваш счет).",
        parse_mode="HTML",
        reply_markup=main_menu_kb(uid),
    )

    reply_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✉️ Ответить клиенту прямо из бота", callback_data=f"reply_{uid}")]
        ]
    )
    alert_text = (
        f"🚨 <b>[ДЕМО УВЕДОМЛЕНИЯ ВЛАДЕЛЬЦУ]: ПЕРЕХВАЧЕН НЕГАТИВ ({stars}⭐️)!</b>\n"
        f"<i>(Отзыв НЕ попал в Яндекс.Карты, клиент выговорился внутри бота!)</i>\n\n"
        f"👤 Клиент: {message.from_user.first_name}\n"
        f"💬 Жалоба: <b>«{message.text}»</b>"
    )
    await bot.send_message(uid, alert_text, parse_mode="HTML", reply_markup=reply_kb)
    if uid != ADMIN_ID and ADMIN_ID:
        try:
            await bot.send_message(ADMIN_ID, f"👀 Кто-то тестирует твоего бота!\n\n" + alert_text, parse_mode="HTML")
        except Exception:
            pass
    await state.clear()


# ================= ГОРЯЩИЕ ОКНА =================
@router.callback_query(F.data == "hot_slots")
async def show_hot_slots(call: CallbackQuery, state: FSMContext):
    today_str = datetime.date.today().strftime("%d.%m.%Y")
    kb = []

    for b_id, b_name in BARBERS.items():
        free = get_free_slots(b_id, today_str)
        for slot in free[:2]:
            short_name = b_name.split()[0]
            kb.append(
                [InlineKeyboardButton(text=f"🔥 Сегодня в {slot} — {short_name} (-15%)", callback_data=f"hotbook_{b_id}_{slot}")]
            )

    if not kb:
        await call.answer("На сегодня все горящие окна разобрали!", show_alert=True)
        return

    kb.append([InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")])
    await call.message.edit_text(
        f"🔥 <b>ГОРЯЩИЕ ОКНА НА СЕГОДНЯ ({today_str})</b>\n\n"
        "Запишитесь на любое из оставшихся окон сегодня и получите <b>скидку 15% на любую услугу</b>!",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
    )


@router.callback_query(F.data.startswith("hotbook_"))
async def handle_hot_booking(call: CallbackQuery, state: FSMContext):
    _, b_id, slot = call.data.split("_")
    today_str = datetime.date.today().strftime("%d.%m.%Y")
    await state.update_data(barber=b_id, date=today_str, time=slot, is_hot=True)

    kb = []
    for s_id, s in SERVICES.items():
        disc_price = int(s["price"] * 0.85)
        kb.append(
            [InlineKeyboardButton(text=f"🔥 {s['name']}: {disc_price}₽ (вместо {s['price']}₽)", callback_data=f"hotserv_{s_id}")]
        )
    kb.append([InlineKeyboardButton(text="🔙 Назад", callback_data="hot_slots")])

    await call.message.edit_text(
        f"Вы выбрали горящее окно: <b>Сегодня в {slot}</b> ({BARBERS[b_id]}).\n"
        "Выберите услугу со скидкой 15%:",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
    )


@router.callback_query(F.data.startswith("hotserv_"))
async def handle_hot_service(call: CallbackQuery, state: FSMContext):
    s_id = call.data.split("_")[1]
    await state.update_data(service=s_id)

    kb = [[InlineKeyboardButton(text=v_name, callback_data=f"vibe_{v_id}")] for v_id, v_name in VIBES.items()]
    await call.message.edit_text(
        "🎩 <b>Особый сервис для наших гостей:</b>\n"
        "Какой напиток подготовить к вашему приходу и как вы хотите провести время в кресле?",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
    )
    await state.set_state(BookingState.vibe)


# ================= СТАНДАРТНЫЕ РАЗДЕЛЫ =================
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    user = register_or_get_user(message.from_user.id, message.from_user.first_name)
    await message.answer(
        f"Приветствуем, {message.from_user.first_name}! 💈\n\n"
        f"Это демонстрационная версия <b>Умного Бота-Администратора для Барбершопа</b>.\n"
        f"На вашей VIP-карте уже начислено: <b>{user[2]} приветственных бонусов</b> 🎁\n\n"
        "Попробуйте записаться как клиент или нажмите кнопку <b>«👑 ДЕМО ДЛЯ ВЛАДЕЛЬЦА»</b> внизу меню, чтобы увидеть изнанку бизнеса!",
        parse_mode="HTML",
        reply_markup=main_menu_kb(message.from_user.id),
    )


@router.callback_query(F.data == "vip_card")
async def show_vip_card(call: CallbackQuery):
    user = register_or_get_user(call.from_user.id, call.from_user.first_name)
    bonus = user[2]
    visits = user[3]
    status = "💎 Платиновый гость" if visits >= 5 else ("🥇 Золотой гость" if visits >= 2 else "🎩 Привилегированный гость")
    bot_info = await bot.get_me()
    ref_link = f"https://t.me/{bot_info.username}?start={call.from_user.id}"

    text = (
        f"<b>💳 ВАША КЛУБНАЯ VIP-КАРТА</b>\n\n"
        f"👤 Владелец: <b>{call.from_user.first_name}</b>\n"
        f"🏆 Статус: <b>{status}</b>\n"
        f"💈 Визитов: <b>{visits}</b>\n"
        f"💰 Бонусный баланс: <b>{bonus} ₽</b>\n\n"
        f"<i>💡 Списывайте бонусы при оплате услуг, получайте 10% кэшбэка за визиты и +150 ₽ за отзыв!</i>\n\n"
        f"🤝 <b>Ссылка для друзей (дарит 300 ₽ другу):</b>\n<code>{ref_link}</code>"
    )
    await call.message.edit_text(text, parse_mode="HTML", reply_markup=main_menu_kb(call.from_user.id))


@router.callback_query(F.data == "send_photo_info")
async def photo_info(call: CallbackQuery):
    await call.message.edit_text(
        "📸 <b>Хотите показать мастеру, какую стрижку или бороду вы хотите?</b>\n\n"
        "Просто отправьте любую картинку или фото прямо сюда в чат! Бот перешлет её мастеру.",
        parse_mode="HTML",
        reply_markup=main_menu_kb(call.from_user.id),
    )


@router.message(F.photo)
async def handle_client_photo(message: Message):
    await message.answer(
        "🔥 <b>Отличный выбор!</b>\nЯ уже сохранил это фото и отправил его вашему мастеру!",
        parse_mode="HTML",
        reply_markup=main_menu_kb(message.from_user.id),
    )


@router.callback_query(F.data == "prices")
async def show_prices(call: CallbackQuery):
    text = "<b>💈 Наш прайс-лист:</b>\n\n"
    for s in SERVICES.values():
        text += f"▪️ {s['name']} — <b>{s['price']} ₽</b>\n"
    text += "\n☕️ <i>В стоимость любой услуги входит свежесваренный кофе, напитки, мытье головы и укладка!</i>"
    await call.message.edit_text(text, parse_mode="HTML", reply_markup=main_menu_kb(call.from_user.id))


@router.callback_query(F.data == "contacts")
async def show_contacts(call: CallbackQuery):
    text = (
        "<b>📍 Наш адрес:</b>\n"
        "ул. Пушкина, д. 10 (1 этаж, отдельный вход)\n\n"
        "🚗 <b>Парковка:</b> Бесплатная парковка прямо у входа.\n"
        "🕒 <b>Режим работы:</b> Ежедневно с 10:00 до 21:00\n"
        "💳 <b>Оплата:</b> Наличные, карты, QR-код / перевод.\n"
        "📞 <b>Телефон:</b> +7 (999) 000-00-00"
    )
    await call.message.edit_text(text, parse_mode="HTML", reply_markup=main_menu_kb(call.from_user.id))


@router.callback_query(F.data == "export_excel")
async def send_excel(call: CallbackQuery):
    await call.answer("Формирую таблицу Excel...")
    file_path = export_to_excel()
    document = FSInputFile(file_path, filename="База_клиентов_Барбершоп.csv")
    await call.message.answer_document(
        document,
        caption="📊 <b>Вот так в 1 клик выгружается вся бухгалтерия и база клиентов в Excel!</b>",
        parse_mode="HTML",
    )


# ================= ПРОЦЕСС ЗАПИСИ =================
@router.callback_query(F.data == "book_repeat")
async def book_repeat_start(call: CallbackQuery, state: FSMContext):
    user = register_or_get_user(call.from_user.id, call.from_user.first_name)
    await state.update_data(barber=user[4], service=user[5], is_hot=False)
    await show_dates_menu(call, state)


@router.callback_query(F.data == "book_start")
async def choose_barber(call: CallbackQuery, state: FSMContext):
    await state.update_data(is_hot=False)
    kb = [[InlineKeyboardButton(text=name, callback_data=f"barber_{b_id}")] for b_id, name in BARBERS.items()]
    kb.append([InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")])
    await call.message.edit_text("Выберите вашего мастера:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await state.set_state(BookingState.barber)


@router.callback_query(BookingState.barber, F.data.startswith("barber_"))
async def choose_service(call: CallbackQuery, state: FSMContext):
    barber_id = call.data.split("_")[1]
    await state.update_data(barber=barber_id)

    kb = [
        [InlineKeyboardButton(text=f"{s['name']} ({s['price']}₽)", callback_data=f"service_{s_id}")]
        for s_id, s in SERVICES.items()
    ]
    kb.append([InlineKeyboardButton(text="🔙 Назад", callback_data="book_start")])
    await call.message.edit_text("Какую услугу будем делать?", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await state.set_state(BookingState.service)


@router.callback_query(BookingState.service, F.data.startswith("service_"))
async def choose_date(call: CallbackQuery, state: FSMContext):
    service_id = call.data.split("_")[1]
    await state.update_data(service=service_id)
    await show_dates_menu(call, state)


async def show_dates_menu(call: CallbackQuery, state: FSMContext):
    kb = []
    today = datetime.date.today()
    for i in range(5):
        d = today + datetime.timedelta(days=i)
        date_str = d.strftime("%d.%m.%Y")
        label = "Сегодня" if i == 0 else ("Завтра" if i == 1 else date_str)
        kb.append([InlineKeyboardButton(text=f"📅 {label} ({date_str})", callback_data=f"date_{date_str}")])
    kb.append([InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_to_main")])

    await call.message.edit_text("Выберите удобный день:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await state.set_state(BookingState.date)


@router.callback_query(BookingState.date, F.data.startswith("date_"))
async def choose_time(call: CallbackQuery, state: FSMContext):
    date_str = call.data.split("_")[1]
    await state.update_data(date=date_str)

    data = await state.get_data()
    free_slots = get_free_slots(data["barber"], date_str)

    if not free_slots:
        await call.answer("К сожалению, на этот день все места заняты. Выберите другую дату.", show_alert=True)
        return

    kb = []
    row = []
    for slot in free_slots:
        row.append(InlineKeyboardButton(text=f"🕒 {slot}", callback_data=f"time_{slot}"))
        if len(row) == 2:
            kb.append(row)
            row = []
    if row:
        kb.append(row)
    kb.append([InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_to_main")])

    await call.message.edit_text(f"Свободные окна на {date_str}:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await state.set_state(BookingState.time)


@router.callback_query(BookingState.time, F.data.startswith("time_"))
async def choose_vibe(call: CallbackQuery, state: FSMContext):
    time_str = call.data.split("_")[1]
    await state.update_data(time=time_str)

    kb = [[InlineKeyboardButton(text=v_name, callback_data=f"vibe_{v_id}")] for v_id, v_name in VIBES.items()]
    await call.message.edit_text(
        "🎩 <b>Особый сервис для наших гостей:</b>\n"
        "Какой напиток подготовить к вашему приходу и как вы хотите провести время в кресле?",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
    )
    await state.set_state(BookingState.vibe)


@router.callback_query(BookingState.vibe, F.data.startswith("vibe_"))
async def ask_phone(call: CallbackQuery, state: FSMContext):
    vibe_key = call.data.replace("vibe_", "")
    vibe_text = VIBES.get(vibe_key, "Стандарт")
    await state.update_data(vibe=vibe_text)

    kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📱 Отправить мой номер телефона", request_contact=True)]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )
    await call.message.delete()
    await call.message.answer(
        "Финальный штрих! Нажмите кнопку ниже, чтобы подтвердить номер, или просто <b>напишите любой телефон цифрами в чат</b>:",
        parse_mode="HTML",
        reply_markup=kb,
    )
    await state.set_state(BookingState.phone)


@router.message(BookingState.phone)
async def finish_booking(message: Message, state: FSMContext):
    if message.contact:
        phone = message.contact.phone_number
    elif message.text:
        phone = message.text
    else:
        await message.answer("Пожалуйста, отправьте номер телефона.")
        return

    data = await state.get_data()
    user_id = message.from_user.id
    user_name = message.from_user.first_name or "Клиент"

    barber_name = BARBERS[data["barber"]]
    service_name = SERVICES[data["service"]]["name"]
    base_price = SERVICES[data["service"]]["price"]
    is_hot = data.get("is_hot", False)

    final_price = int(base_price * 0.85) if is_hot else base_price
    vibe_info = f"🔥 ГОРЯЩЕЕ ОКНО (-15%) | {data['vibe']}" if is_hot else data["vibe"]
    cashback = int(final_price * 0.10)
    today_iso = datetime.date.today().isoformat()

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        "INSERT INTO appointments (user_id, user_name, phone, barber_id, service_id, date, time, vibe, price) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (user_id, user_name, phone, data["barber"], data["service"], data["date"], data["time"], vibe_info, final_price),
    )
    register_or_get_user(user_id, user_name)
    c.execute(
        "UPDATE users SET bonus = bonus + ?, visits = visits + 1, last_barber = ?, last_service = ?, last_visit_date = ?, reminded = 0 WHERE user_id = ?",
        (cashback, data["barber"], data["service"], today_iso, user_id),
    )
    conn.commit()
    conn.close()

    await message.answer("✅ <b>Запись для клиента успешно создана!</b>", reply_markup=ReplyKeyboardRemove(), parse_mode="HTML")
    await message.answer(
        f"<b>[ТАК ВИДИТ КЛИЕНТ]:</b>\n"
        f"Ждем вас в гости!\n\n"
        f"🧔🏻 Мастер: <b>{barber_name}</b>\n"
        f"✂️ Услуга: <b>{service_name} ({final_price} ₽)</b>\n"
        f"📅 Когда: <b>{data['date']} в {data['time']}</b>\n"
        f"🎩 Пожелание: <b>{vibe_info}</b>\n\n"
        f"🎁 <i>Вам начислено <b>+{cashback} бонусных рублей</b> на VIP-карту!</i>",
        parse_mode="HTML",
        reply_markup=main_menu_kb(user_id),
    )

    admin_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Визит завершен (Запросить отзыв)", callback_data=f"askrev_{user_id}")],
            [InlineKeyboardButton(text="✉️ Ответить клиенту", callback_data=f"reply_{user_id}")],
        ]
    )
    admin_msg = (
        f"🔔 <b>[А ТАК ПРИХОДИТ УВЕДОМЛЕНИЕ ВЛАДЕЛЬЦУ/БАРБЕРУ]:</b>\n\n"
        f"👤 Клиент: {user_name}\n"
        f"📞 Телефон: {phone}\n"
        f"🧔🏻 Мастер: {barber_name}\n"
        f"✂️ Услуга: {service_name} (<b>{final_price} ₽</b>)\n"
        f"📅 Дата и время: <b>{data['date']} в {data['time']}</b>\n"
        f"🎩 Консьерж: <b>{vibe_info}</b>\n\n"
        f"👇 <i>Нажмите кнопку ниже, чтобы протестировать отправку запроса на отзыв после стрижки!</i>"
    )
    await bot.send_message(user_id, admin_msg, parse_mode="HTML", reply_markup=admin_kb)
    if user_id != ADMIN_ID and ADMIN_ID:
        try:
            await bot.send_message(ADMIN_ID, f"👀 Кто-то тестирует твоего бота!\n\n" + admin_msg, parse_mode="HTML")
        except Exception:
            pass

    await state.clear()


# ================= МОИ ЗАПИСИ И ОТМЕНА =================
@router.callback_query(F.data == "my_bookings")
async def show_my_bookings(call: CallbackQuery):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        "SELECT id, barber_id, service_id, date, time, vibe, price FROM appointments WHERE user_id=?",
        (call.from_user.id,),
    )
    rows = c.fetchall()
    conn.close()

    if not rows:
        await call.answer("У вас пока нет активных записей.", show_alert=True)
        return

    text = "<b>Ваши активные записи:</b>\n\n"
    kb = []
    for row in rows:
        b_id, barber_id, service_id, date, time, vibe, price = row
        b_name = BARBERS.get(barber_id, "Неизвестно")
        s_name = SERVICES.get(service_id, {}).get("name", "Услуга")
        text += f"🔹 <b>{date} в {time}</b> — {s_name} ({price} ₽)\nМастер: {b_name}\nПожелание: {vibe}\n\n"
        kb.append([InlineKeyboardButton(text=f"❌ Отменить запись на {date} ({time})", callback_data=f"cancel_{b_id}")])

    kb.append([InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")])
    await call.message.edit_text(text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))


@router.callback_query(F.data.startswith("cancel_"))
async def cancel_booking(call: CallbackQuery):
    booking_id = call.data.split("_")[1]
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("DELETE FROM appointments WHERE id=?", (booking_id,))
    conn.commit()
    conn.close()

    await call.answer("Запись отменена! Время снова свободно.", show_alert=True)
    await call.message.edit_text("Запись отменена. Главное меню:", reply_markup=main_menu_kb(call.from_user.id))


@router.callback_query(F.data == "back_to_main")
async def back_to_main(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.edit_text("Главное меню:", reply_markup=main_menu_kb(call.from_user.id))


# ================= ОТВЕТ АДМИНА КЛИЕНТУ =================
@router.callback_query(F.data.startswith("reply_"))
async def start_admin_reply(call: CallbackQuery, state: FSMContext):
    client_id = int(call.data.split("_")[1])
    await state.update_data(client_id=client_id)
    await call.message.answer("✍️ Напишите ваш ответ клиенту (он сразу придет ему от имени бота):")
    await state.set_state(AdminReplyState.waiting_for_reply)
    await call.answer()


@router.message(AdminReplyState.waiting_for_reply)
async def send_admin_reply(message: Message, state: FSMContext):
    data = await state.get_data()
    client_id = data.get("client_id")
    await bot.send_message(
        client_id,
        f"💈 <b>Сообщение от руководителя барбершопа:</b>\n\n{message.text}",
        parse_mode="HTML",
        reply_markup=main_menu_kb(client_id),
    )
    await message.answer("✅ Ваш ответ успешно доставлен клиенту!")
    await state.clear()


# ================= УМНЫЙ АДМИНИСТРАТОР =================
@router.message(F.text)
async def smart_receptionist(message: Message):
    text = message.text.lower()
    uid = message.from_user.id

    if any(word in text for word in ["цен", "стоим", "скольк", "прайс", "стрижк", "бород", "деньг"]):
        await message.answer(
            "💈 <b>Сориентирую вас по нашим ценам:</b>\n\n"
            "▪️ Мужская стрижка — 1500 ₽\n"
            "▪️ Моделирование бороды — 1000 ₽\n"
            "▪️ Комбо (Стрижка + Борода) — 2200 ₽\n"
            "▪️ Детская стрижка (до 12 лет) — 1200 ₽\n\n"
            "🔥 А в разделе «Горящие окна» на сегодня действует скидка -15%!",
            parse_mode="HTML",
            reply_markup=main_menu_kb(uid),
        )
    elif any(word in text for word in ["адрес", "где", "наход", "парков", "машин", "работает", "график", "до скольк"]):
        await message.answer(
            "📍 Мы находимся по адресу: <b>ул. Пушкина, д. 10</b>.\n"
            "🚗 Бесплатная парковка прямо перед входом.\n"
            "🕒 Работаем ежедневно с 10:00 до 21:00!",
            parse_mode="HTML",
            reply_markup=main_menu_kb(uid),
        )
    else:
        await message.answer(
            "Я записал ваше сообщение и уже передал его старшему администратору! 💈\n"
            "Он ответит вам прямо здесь в ближайшее время.",
            reply_markup=main_menu_kb(uid),
        )
        reply_kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="✉️ Ответить клиенту", callback_data=f"reply_{uid}")]]
        )
        await bot.send_message(
            uid,
            f"❓ <b>[ДЕМО ВЛАДЕЛЬЦУ — ПЕРЕХВАТ НЕСТАНДАРТНОГО ВОПРОСА]:</b>\n"
            f"Клиент {message.from_user.first_name} написал в чат: <i>«{message.text}»</i>\n"
            f"Вы можете ответить ему прямо отсюда:",
            parse_mode="HTML",
            reply_markup=reply_kb,
        )


# ================= ЗАПУСК =================
async def main():
    logging.basicConfig(level=logging.INFO)
    init_db()
    dp.include_router(router)
    print("ШОУРУМ-БОТ ДЛЯ ПРОДАЖИ успешно запущен!")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
