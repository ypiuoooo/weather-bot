import asyncio
import os
import aiohttp
from datetime import datetime, timedelta
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.types import ReplyKeyboardMarkup, KeyboardButton, BotCommand
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from supabase import create_client, Client

# ============ КЛЮЧИ ИЗ ПЕРЕМЕННЫХ ОКРУЖЕНИЯ ============
BOT_TOKEN = os.environ.get("TELEGRAM_TOKEN")
WEATHER_KEY = os.environ.get("WEATHER_KEY")
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")
# =====================================================

DEFAULT_LAT = 50.94
DEFAULT_LON = 46.97
DEFAULT_CITY = "Красный Кут"

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)
scheduler = AsyncIOScheduler(timezone="Europe/Saratov")

user_city = {}
user_state = {}

main_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="🌡 Сейчас"), KeyboardButton(text="📅 На неделю")],
        [KeyboardButton(text="📆 Завтра"), KeyboardButton(text="🕒 По часам")],
        [KeyboardButton(text="⏰ По времени суток"), KeyboardButton(text="🌧 Дождь?")],
        [KeyboardButton(text="🎉 Выходные"), KeyboardButton(text="🌅 Солнце")],
        [KeyboardButton(text="🌫 Воздух"), KeyboardButton(text="👕 Что надеть")],
        [KeyboardButton(text="🗺 Несколько городов"), KeyboardButton(text="🏙 Другой город")],
        [KeyboardButton(text="💾 Мой город"), KeyboardButton(text="⏰ Автоотправка")],
        [KeyboardButton(text="ℹ️ Помощь")],
    ],
    resize_keyboard=True
)


def clean_city_name(name: str) -> str:
    prefixes = [
        "городской округ ", "городское поселение ", "муниципальный округ ",
        "муниципальное образование ", "город ", "посёлок ", "поселок ",
        "деревня ", "село ", "станица ", "хутор "
    ]
    lower = name.lower()
    for p in prefixes:
        if lower.startswith(p):
            name = name[len(p):].strip()
            break
    return name.capitalize()


def mood_emoji(temp: int) -> str:
    if temp >= 30:
        return "🔥 Жарища! Можно жарить яичницу на асфальте."
    if temp >= 22:
        return "😎 Тепло и приятно."
    if temp >= 12:
        return "🙂 Свежо, но терпимо."
    if temp >= 3:
        return "🧥 Прохладно, куртку не забудь."
    if temp >= -5:
        return "❄️ Морозно! Шапку натяни."
    if temp >= -15:
        return "🥶 Холоднее, чем в морозилке."
    return "🧊 Экстремальный холод! Сиди дома."


async def geocode(city: str):
    # Специальная проверка для Красного Кута (Саратовская область)
    if "красный кут" in city.lower():
        return DEFAULT_LAT, DEFAULT_LON, "Красный Кут"

    # Если пользователь ввёл "Город, Область" — передаём как есть
    url = f"http://api.openweathermap.org/geo/1.0/direct?q={city}&limit=5&appid={WEATHER_KEY}&lang=ru"
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as resp:
            if resp.status != 200:
                return None
            data = await resp.json()
            if not data:
                return None
            for item in data:
                if item.get("country") == "RU":
                    name_ru = item.get("local_names", {}).get("ru") or item["name"]
                    return item["lat"], item["lon"], clean_city_name(name_ru)
            item = data[0]
            name_ru = item.get("local_names", {}).get("ru") or item["name"]
            return item["lat"], item["lon"], clean_city_name(name_ru)


async def get_current(lat, lon):
    url = f"https://api.openweathermap.org/data/2.5/weather?lat={lat}&lon={lon}&appid={WEATHER_KEY}&units=metric&lang=ru"
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as resp:
            if resp.status != 200:
                return None
            return await resp.json()


async def get_forecast(lat, lon):
    url = f"https://api.openweathermap.org/data/2.5/forecast?lat={lat}&lon={lon}&appid={WEATHER_KEY}&units=metric&lang=ru"
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as resp:
            if resp.status != 200:
                return None
            return await resp.json()


async def get_air(lat, lon):
    url = f"https://api.openweathermap.org/data/2.5/air_pollution?lat={lat}&lon={lon}&appid={WEATHER_KEY}"
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as resp:
            if resp.status != 200:
                return None
            return await resp.json()


def get_user_coords(user_id):
    return user_city.get(user_id, (DEFAULT_LAT, DEFAULT_LON, DEFAULT_CITY))


# ============ SUPABASE ============
def save_auto_setting(user_id: int, send_time: str, enabled: bool = True):
    print(f"TRYING TO SAVE: user={user_id}, time={send_time}, enabled={enabled}", flush=True)
    try:
        supabase.table("auto_settings").upsert({
            "user_id": user_id,
            "send_time": send_time,
            "enabled": enabled
        }, on_conflict="user_id").execute()
        print("SUPABASE SAVE OK", flush=True)
        return True
    except Exception as e:
        print(f"SUPABASE SAVE ERROR: {repr(e)}", flush=True)
        return False


def get_auto_setting(user_id: int):
    try:
        res = supabase.table("auto_settings").select("*").eq("user_id", user_id).execute()
        if res.data:
            return res.data[0]
        return None
    except Exception as e:
        print(f"SUPABASE GET ERROR: {repr(e)}", flush=True)
        return None


def get_all_auto_settings():
    try:
        res = supabase.table("auto_settings").select("*").eq("enabled", True).execute()
        return res.data or []
    except Exception as e:
        print(f"SUPABASE GET ALL ERROR: {repr(e)}", flush=True)
        return []


# ============ АВТООТПРАВКА ============
async def send_daily_report(user_id: int):
    lat, lon, name = get_user_coords(user_id)
    cur = await get_current(lat, lon)
    forecast = await get_forecast(lat, lon)

    if not cur:
        return

    temp = round(cur["main"]["temp"])
    feels = round(cur["main"]["feels_like"])
    desc = cur["weather"][0]["description"].capitalize()
    wind = cur["wind"]["speed"]
    gust = cur.get("wind", {}).get("gust", 0)

    rain_mm = 0
    snow_mm = 0
    pop_max = 0
    if forecast and forecast.get("list"):
        today_str = datetime.now().strftime("%Y-%m-%d")
        today_items = [i for i in forecast["list"] if datetime.fromtimestamp(i["dt"]).strftime("%Y-%m-%d") == today_str]
        if today_items:
            pop_max = round(max(i.get("pop", 0) for i in today_items) * 100)
            rain_mm = sum(i.get("rain", {}).get("3h", 0) for i in today_items)
            snow_mm = sum(i.get("snow", {}).get("3h", 0) for i in today_items)

    if feels >= 25:
        advice = "🔥 Жарко. Футболка, шорты, сандалии."
    elif feels >= 18:
        advice = "😎 Тепло. Футболка с длинным рукавом, джинсы."
    elif feels >= 10:
        advice = "🍃 Прохладно. Куртка или свитер."
    elif feels >= 0:
        advice = "❄️ Холодно. Тёплая куртка, шапка, перчатки."
    else:
        advice = "🥶 Очень холодно! Зимняя куртка, шапка, шарф."

    text = (
        f"☀️ **Доброе утро! Погода на сегодня: {name}**\n\n"
        f"{mood_emoji(temp)}\n"
        f"🌡 Сейчас: {temp}°C (ощущается как {feels}°C)\n"
        f"☁️ {desc}\n"
        f"💨 Ветер: {wind} м/с" + (f" (порывы до {gust})" if gust else "") + "\n"
        f"🌧 Осадки: вероятность {pop_max}%"
    )
    if rain_mm > 0:
        text += f", дождь ~{round(rain_mm, 1)} мм"
    if snow_mm > 0:
        text += f", снег ~{round(snow_mm, 1)} мм"
    text += f"\n\n👕 **Что надеть:** {advice}"

    try:
        await bot.send_message(user_id, text, parse_mode="Markdown")
    except Exception as e:
        print(f"Ошибка отправки автоотчёта {user_id}: {e}", flush=True)


async def check_and_send_auto():
    now = datetime.now()
    current_time = now.strftime("%H:%M")
    settings = get_all_auto_settings()
    for s in settings:
        if s["send_time"] == current_time:
            await send_daily_report(s["user_id"])


# ============ ХЕНДЛЕРЫ ============
@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    lat, lon, name = get_user_coords(message.from_user.id)
    await message.answer(
        f"Привет! Я погодный бот. Твой город: **{name}**.\n\n"
        "Жми кнопки внизу или пиши команды. Список — в /help.",
        reply_markup=main_keyboard
    )


@dp.message(Command("help"))
@dp.message(lambda m: m.text == "ℹ️ Помощь")
async def cmd_help(message: types.Message):
    await message.answer(
        "Доступные команды:\n"
        "/now — сейчас\n"
        "/tomorrow — завтра\n"
        "/week — 5 дней\n"
        "/hourly — по часам\n"
        "/day — по времени суток\n"
        "/sun — восход/закат\n"
        "/rain — дождь\n"
        "/weekend — выходные\n"
        "/advice — что надеть\n"
        "/air — воздух\n"
        "/multi — несколько городов\n"
        "/city — другой город\n"
        "/setcity — сохранить город\n"
        "/auto — автоотправка\n"
        "/help — помощь\n\n"
        "💡 Совет: если город повторяется, пиши через запятую с областью: «Саратов, Саратовская обл».",
        reply_markup=main_keyboard
    )


@dp.message(Command("now"))
@dp.message(lambda m: m.text == "🌡 Сейчас")
async def cmd_now(message: types.Message):
    lat, lon, name = get_user_coords(message.from_user.id)
    cur = await get_current(lat, lon)
    if not cur:
        await message.answer("⚠️ Не получилось получить погоду.")
        return
    temp = round(cur["main"]["temp"])
    feels = round(cur["main"]["feels_like"])
    desc = cur["weather"][0]["description"].capitalize()
    wind = cur["wind"]["speed"]
    humidity = cur["main"]["humidity"]
    rain = cur.get("rain", {}).get("1h", 0)
    snow = cur.get("snow", {}).get("1h", 0)
    text = (
        f"🌡 **Подробно: {name}**\n\n"
        f"{mood_emoji(temp)}\n"
        f"Сейчас: {temp}°C (ощущается как {feels}°C)\n"
        f"Описание: {desc}\n"
        f"💨 Ветер: {wind} м/с\n"
        f"💧 Влажность: {humidity}%\n"
    )
    if rain > 0:
        text += f"🌧 Осадки (дождь): {rain} мм\n"
    if snow > 0:
        text += f"❄️ Осадки (снег): {snow} мм\n"
    if rain == 0 and snow == 0:
        text += "☀️ Осадков сейчас нет\n"
    await message.answer(text, parse_mode="Markdown", reply_markup=main_keyboard)


@dp.message(Command("tomorrow"))
@dp.message(lambda m: m.text == "📆 Завтра")
async def cmd_tomorrow(message: types.Message):
    lat, lon, name = get_user_coords(message.from_user.id)
    forecast = await get_forecast(lat, lon)
    if not forecast:
        await message.answer("⚠️ Не получилось получить прогноз.")
        return
    tomorrow_date = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    items = [i for i in forecast["list"] if datetime.fromtimestamp(i["dt"]).strftime("%Y-%m-%d") == tomorrow_date]
    if not items:
        await message.answer("⚠️ Нет данных на завтра.")
        return
    tmin = round(min(i["main"]["temp_min"] for i in items))
    tmax = round(max(i["main"]["temp_max"] for i in items))
    descs = list(dict.fromkeys([i["weather"][0]["description"].capitalize() for i in items]))[:2]
    wind_avg = round(sum(i["wind"]["speed"] for i in items) / len(items), 1)
    pop = round(max(i.get("pop", 0) for i in items) * 100)
    text = (
        f"📆 **Погода на завтра: {name}**\n\n"
        f"{mood_emoji(tmax)}\n"
        f"🌡 Температура: {tmin}..{tmax}°C\n"
        f"☁️ Описание: {', '.join(descs)}\n"
        f"💨 Ветер: ~{wind_avg} м/с\n"
        f"🌧 Вероятность осадков: {pop}%\n"
    )
    await message.answer(text, parse_mode="Markdown", reply_markup=main_keyboard)


@dp.message(Command("week"))
@dp.message(lambda m: m.text == "📅 На неделю")
async def cmd_week(message: types.Message):
    lat, lon, name = get_user_coords(message.from_user.id)
    forecast = await get_forecast(lat, lon)
    if not forecast:
        await message.answer("⚠️ Не получилось получить прогноз.")
        return
    days = {}
    for item in forecast["list"]:
        date = datetime.fromtimestamp(item["dt"]).strftime("%Y-%m-%d")
        if date not in days:
            days[date] = {"min": [], "max": [], "desc": []}
        days[date]["min"].append(item["main"]["temp_min"])
        days[date]["max"].append(item["main"]["temp_max"])
        desc = item["weather"][0]["description"].capitalize()
        if desc not in days[date]["desc"]:
            days[date]["desc"].append(desc)
    days_ru = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
    text = f"🌤 **Погода в {name}:**\n\n"
    for i, (date_str, info) in enumerate(days.items()):
        if i >= 5:
            break
        dt = datetime.strptime(date_str, "%Y-%m-%d")
        tmin = round(min(info["min"]))
        tmax = round(max(info["max"]))
        desc = ", ".join(info["desc"][:2])
        text += f"📅 {days_ru[dt.weekday()]} ({dt.strftime('%d.%m')}): {tmin}..{tmax}°, {desc}\n"
    await message.answer(text, parse_mode="Markdown", reply_markup=main_keyboard)


@dp.message(Command("hourly"))
@dp.message(lambda m: m.text == "🕒 По часам")
async def cmd_hourly(message: types.Message):
    lat, lon, name = get_user_coords(message.from_user.id)
    forecast = await get_forecast(lat, lon)
    if not forecast:
        await message.answer("⚠️ Не получилось получить прогноз.")
        return
    now = datetime.now()
    upcoming = forecast["list"][:8]
    text = f"🕒 **Почасовой прогноз (шаг 3ч): {name}**\n\n"
    for item in upcoming:
        dt = datetime.fromtimestamp(item["dt"])
        temp = round(item["main"]["temp"])
        desc = item["weather"][0]["description"].capitalize()
        pop = round(item.get("pop", 0) * 100)
        if dt.date() == now.date():
            time_str = f"Сегодня {dt.strftime('%H:%M')}"
        elif dt.date() == (now + timedelta(days=1)).date():
            time_str = f"Завтра {dt.strftime('%H:%M')}"
        else:
            time_str = dt.strftime("%d.%m %H:%M")
        text += f"🕒 {time_str}: {temp}°C, {desc}"
        if pop > 0:
            text += f" (осадки {pop}%)"
        text += "\n"
    await message.answer(text, parse_mode="Markdown", reply_markup=main_keyboard)


@dp.message(Command("day"))
@dp.message(lambda m: m.text == "⏰ По времени суток")
async def cmd_day(message: types.Message):
    lat, lon, name = get_user_coords(message.from_user.id)
    forecast = await get_forecast(lat, lon)
    if not forecast:
        await message.answer("⚠️ Не получилось получить прогноз.")
        return
    periods = {
        "🌅 Утро": (6, 11),
        "☀️ День": (12, 17),
        "🌇 Вечер": (18, 22),
        "🌙 Ночь": (23, 5),
    }
    result = {k: {"temp": [], "desc": []} for k in periods}
    for item in forecast["list"][:8]:
        dt = datetime.fromtimestamp(item["dt"])
        hour = dt.hour
        temp = round(item["main"]["temp"])
        desc = item["weather"][0]["description"].capitalize()
        for label, (start, end) in periods.items():
            if start <= hour <= end or (start > end and (hour >= start or hour <= end)):
                result[label]["temp"].append(temp)
                if desc not in result[label]["desc"]:
                    result[label]["desc"].append(desc)
                break
    text = f"⏰ **Погода по времени суток: {name}**\n\n"
    for label, info in result.items():
        if info["temp"]:
            t = round(sum(info["temp"]) / len(info["temp"]))
            text += f"{label}: {t}°C, {', '.join(info['desc'][:2])}\n"
        else:
            text += f"{label}: нет данных\n"
    await message.answer(text, parse_mode="Markdown", reply_markup=main_keyboard)


@dp.message(Command("sun"))
@dp.message(lambda m: m.text == "🌅 Солнце")
async def cmd_sun(message: types.Message):
    lat, lon, name = get_user_coords(message.from_user.id)
    cur = await get_current(lat, lon)
    if not cur:
        await message.answer("⚠️ Не получилось получить погоду.")
        return
    sunrise = datetime.fromtimestamp(cur["sys"]["sunrise"])
    sunset = datetime.fromtimestamp(cur["sys"]["sunset"])
    day_len = sunset - sunrise
    hours, minutes = divmod(int(day_len.total_seconds()) // 60, 60)
    text = (
        f"🌅 **Солнце: {name}**\n\n"
        f"🌄 Восход: {sunrise.strftime('%H:%M')}\n"
        f"🌇 Закат: {sunset.strftime('%H:%M')}\n"
        f"⏳ Долгота дня: {hours}ч {minutes}м\n"
    )
    await message.answer(text, parse_mode="Markdown", reply_markup=main_keyboard)


@dp.message(Command("rain"))
@dp.message(lambda m: m.text == "🌧 Дождь?")
async def cmd_rain(message: types.Message):
    lat, lon, name = get_user_coords(message.from_user.id)
    forecast = await get_forecast(lat, lon)
    if not forecast:
        await message.answer("⚠️ Не получилось получить прогноз.")
        return
    upcoming = forecast["list"][:2]
    rain_found = False
    text = f"🌧 **Будет ли дождь в {name} в ближайшие 3 часа?**\n\n"
    for item in upcoming:
        dt = datetime.fromtimestamp(item["dt"])
        pop = round(item.get("pop", 0) * 100)
        if pop >= 50:
            rain_found = True
            text += f"☔ В {dt.strftime('%H:%M')} ожидается дождь (вероятность {pop}%)\n"
        elif pop > 20:
            text += f"🌦 В {dt.strftime('%H:%M')} возможен небольшой дождь (вероятность {pop}%)\n"
        else:
            text += f"☀️ В {dt.strftime('%H:%M')} дождя не ожидается (вероятность {pop}%)\n"
    if not rain_found:
        text += "\n✅ В ближайшие 3 часа дождя не будет!"
    await message.answer(text, parse_mode="Markdown", reply_markup=main_keyboard)


@dp.message(Command("weekend"))
@dp.message(lambda m: m.text == "🎉 Выходные")
async def cmd_weekend(message: types.Message):
    lat, lon, name = get_user_coords(message.from_user.id)
    forecast = await get_forecast(lat, lon)
    if not forecast:
        await message.answer("⚠️ Не получилось получить прогноз.")
        return
    today = datetime.now().date()
    days_ahead_sat = (5 - today.weekday()) % 7
    if days_ahead_sat == 0:
        days_ahead_sat = 7
    saturday = today + timedelta(days=days_ahead_sat)
    sunday = saturday + timedelta(days=1)
    days = {}
    for item in forecast["list"]:
        date = datetime.fromtimestamp(item["dt"]).date()
        if date in (saturday, sunday):
            if date not in days:
                days[date] = {"min": [], "max": [], "desc": []}
            days[date]["min"].append(item["main"]["temp_min"])
            days[date]["max"].append(item["main"]["temp_max"])
            desc = item["weather"][0]["description"].capitalize()
            if desc not in days[date]["desc"]:
                days[date]["desc"].append(desc)
    if not days:
        await message.answer("⚠️ В прогнозе пока нет данных на выходные (API даёт только 5 дней вперед).")
        return
    text = f"🎉 **Погода на выходные: {name}**\n\n"
    days_ru = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
    for date, info in sorted(days.items()):
        tmin = round(min(info["min"]))
        tmax = round(max(info["max"]))
        desc = ", ".join(info["desc"][:2])
        text += f"📅 {days_ru[date.weekday()]} ({date.strftime('%d.%m')}): {tmin}..{tmax}°, {desc}\n"
    await message.answer(text, parse_mode="Markdown", reply_markup=main_keyboard)


@dp.message(Command("advice"))
@dp.message(lambda m: m.text == "👕 Что надеть")
async def cmd_advice(message: types.Message):
    lat, lon, name = get_user_coords(message.from_user.id)
    cur = await get_current(lat, lon)
    forecast = await get_forecast(lat, lon)
    if not cur:
        await message.answer("⚠️ Не получилось получить погоду.")
        return
    temp = round(cur["main"]["temp"])
    wind = cur["wind"]["speed"]
    gust = cur.get("wind", {}).get("gust", 0)
    feels = round(cur["main"]["feels_like"])
    pop = 0
    if forecast and forecast.get("list"):
        pop = round(forecast["list"][0].get("pop", 0) * 100)
    if feels >= 25:
        advice = "🔥 Жарко. Футболка, шорты, сандалии. Не забудь воду и головной убор!"
    elif feels >= 18:
        advice = "😎 Тепло. Футболка с длинным рукавом или лёгкая рубашка, джинсы."
    elif feels >= 10:
        advice = "🍃 Прохладно. Куртка или свитер, джинсы. Если ветер — добавь шарф."
    elif feels >= 0:
        advice = "❄️ Холодно. Тёплая куртка, шапка, перчатки. Обувь по погоде."
    else:
        advice = "🥶 Очень холодно! Зимняя куртка, шапка, шарф, перчатки, тёплая обувь."
    notes = []
    if wind > 5 or gust > 8:
        notes.append(f"💨 Ветер {wind} м/с" + (f" (порывы до {gust})" if gust else "") + " — оденься теплее.")
    if pop >= 50:
        notes.append(f"☔ Высокая вероятность дождя ({pop}%) — возьми зонт.")
    elif pop > 20:
        notes.append(f"🌦 Возможен небольшой дождь ({pop}%) — лучше взять зонт.")
    text = (
        f"👕 **Совет: {name}**\n\n"
        f"{mood_emoji(temp)}\n"
        f"Сейчас: {temp}°C (ощущается как {feels}°C)\n"
        f"{advice}\n"
    )
    if notes:
        text += "\n" + "\n".join(notes)
    await message.answer(text, parse_mode="Markdown", reply_markup=main_keyboard)


@dp.message(Command("air"))
@dp.message(lambda m: m.text == "🌫 Воздух")
async def cmd_air(message: types.Message):
    lat, lon, name = get_user_coords(message.from_user.id)
    data = await get_air(lat, lon)
    if not data or not data.get("list"):
        await message.answer("⚠️ Не получилось получить данные о воздухе.")
        return
    item = data["list"][0]
    aqi = item["main"]["aqi"]
    comp = item["components"]
    aqi_desc = {
        1: "🟢 Отличный",
        2: "🟡 Хороший",
        3: "🟠 Средний",
        4: "🔴 Плохой",
        5: "🟣 Очень плохой",
    }.get(aqi, "❓ Неизвестно")
    text = (
        f"🌫 **Воздух: {name}**\n\n"
        f"Качество: {aqi_desc} (AQI {aqi})\n"
        f"PM2.5: {round(comp.get('pm2_5', 0), 1)} мкг/м³\n"
        f"PM10: {round(comp.get('pm10', 0), 1)} мкг/м³\n"
        f"NO₂: {round(comp.get('no2', 0), 1)} мкг/м³\n"
        f"O₃: {round(comp.get('o3', 0), 1)} мкг/м³\n"
    )
    if aqi >= 3:
        text += "\n⚠️ Лучше не гулять долго на улице."
    await message.answer(text, parse_mode="Markdown", reply_markup=main_keyboard)


@dp.message(Command("multi"))
@dp.message(lambda m: m.text == "🗺 Несколько городов")
async def cmd_multi(message: types.Message):
    user_state[message.from_user.id] = "waiting_multi"
    await message.answer("🗺 Напиши города через запятую (например: Москва, Саратов, Волгоград):", reply_markup=main_keyboard)


@dp.message(Command("city"))
@dp.message(lambda m: m.text == "🏙 Другой город")
async def cmd_city(message: types.Message):
    user_state[message.from_user.id] = "waiting_city"
    await message.answer("🏙 Напиши название города (например, Москва):\n💡 Если город повторяется, пиши с областью через запятую: «Саратов, Саратовская обл».", reply_markup=main_keyboard)


@dp.message(Command("setcity"))
@dp.message(lambda m: m.text == "💾 Мой город")
async def cmd_setcity(message: types.Message):
    user_state[message.from_user.id] = "waiting_setcity"
    await message.answer("💾 Напиши название своего города (можно с областью через запятую), и я запомню его как основной:", reply_markup=main_keyboard)


@dp.message(Command("auto"))
@dp.message(lambda m: m.text == "⏰ Автоотправка")
async def cmd_auto(message: types.Message):
    setting = get_auto_setting(message.from_user.id)
    if setting and setting.get("enabled"):
        await message.answer(
            f"⏰ Автоотправка включена на **{setting['send_time']}**.\n"
            "Чтобы изменить время — напиши новое (например, `07:00`).\n"
            "Чтобы отключить — напиши `выкл`."
        )
    else:
        await message.answer(
            "⏰ Автоотправка выключена.\n"
            "Напиши время в формате `ЧЧ:ММ` (например, `07:00`), чтобы включить."
        )
    user_state[message.from_user.id] = "waiting_auto_time"


@dp.message(lambda m: m.from_user.id in user_state)
async def handle_text(message: types.Message):
    uid = message.from_user.id
    state = user_state.get(uid)
    text_in = message.text.strip()

    if text_in.startswith("/"):
        user_state.pop(uid, None)
        return

    if state == "waiting_city":
        geo = await geocode(text_in)
        user_state.pop(uid, None)
        if not geo:
            await message.answer(f"❌ Город «{text_in}» не найден.")
            return
        lat, lon, name = geo
        cur = await get_current(lat, lon)
        if not cur:
            await message.answer("⚠️ Ошибка погоды.")
            return
        temp = round(cur["main"]["temp"])
        feels = round(cur["main"]["feels_like"])
        desc = cur["weather"][0]["description"].capitalize()
        wind = cur["wind"]["speed"]
        humidity = cur["main"]["humidity"]
        text = (
            f"🌡 **Погода в {name}**\n\n"
            f"Сейчас: {temp}°C (ощущается как {feels}°C)\n"
            f"Описание: {desc}\n"
            f"💨 Ветер: {wind} м/с\n"
            f"💧 Влажность: {humidity}%\n"
        )
        await message.answer(text, parse_mode="Markdown", reply_markup=main_keyboard)

    elif state == "waiting_setcity":
        geo = await geocode(text_in)
        user_state.pop(uid, None)
        if not geo:
            await message.answer(f"❌ Город «{text_in}» не найден.")
            return
        lat, lon, name = geo
        user_city[uid] = (lat, lon, name)
        await message.answer(f"✅ Сохранил! Твой город по умолчанию: **{name}**.", parse_mode="Markdown", reply_markup=main_keyboard)

    elif state == "waiting_multi":
        user_state.pop(uid, None)
        cities = [c.strip() for c in text_in.split(",") if c.strip()]
        if not cities:
            await message.answer("❌ Не понял города. Попробуй ещё раз через запятую.")
            return
        lines = ["🗺 **Погода в городах:**\n"]
        for c in cities[:5]:
            geo = await geocode(c)
            if not geo:
                lines.append(f"❌ {c}: не найден")
                continue
            lat, lon, name = geo
            cur = await get_current(lat, lon)
            if not cur:
                lines.append(f"⚠️ {name}: ошибка")
                continue
            temp = round(cur["main"]["temp"])
            feels = round(cur["main"]["feels_like"])
            desc = cur["weather"][0]["description"].capitalize()
            lines.append(f"🏙 **{name}**: {temp}°C (ощущается {feels}°C), {desc}")
        await message.answer("\n".join(lines), parse_mode="Markdown", reply_markup=main_keyboard)

    elif state == "waiting_auto_time":
        if text_in.lower() in ("выкл", "off", "отключить"):
            save_auto_setting(uid, "00:00", enabled=False)
            user_state.pop(uid, None)
            await message.answer("✅ Автоотправка отключена.")
            return
        try:
            datetime.strptime(text_in, "%H:%M")
        except ValueError:
            await message.answer("❌ Неверный формат. Напиши время как `07:00` или `выкл`.")
            return
        if save_auto_setting(uid, text_in, enabled=True):
            user_state.pop(uid, None)
            await message.answer(f"✅ Сохранил! Буду присылать погоду каждый день в **{text_in}**.")
        else:
            await message.answer("⚠️ Ошибка сохранения. Попробуй позже.")


async def set_commands():
    commands = [
        BotCommand(command="start", description="Запустить бота"),
        BotCommand(command="now", description="Погода сейчас"),
        BotCommand(command="tomorrow", description="Прогноз на завтра"),
        BotCommand(command="week", description="Прогноз на неделю"),
        BotCommand(command="hourly", description="Почасовой прогноз"),
        BotCommand(command="day", description="По времени суток"),
        BotCommand(command="sun", description="Восход и закат"),
        BotCommand(command="rain", description="Будет ли дождь"),
        BotCommand(command="weekend", description="Погода на выходные"),
        BotCommand(command="advice", description="Что надеть"),
        BotCommand(command="air", description="Качество воздуха"),
        BotCommand(command="multi", description="Несколько городов"),
        BotCommand(command="city", description="Погода в другом городе"),
        BotCommand(command="setcity", description="Сохранить мой город"),
        BotCommand(command="auto", description="Автоотправка погоды"),
        BotCommand(command="help", description="Помощь"),
    ]
    await bot.set_my_commands(commands)


async def main():
    await set_commands()
    scheduler.add_job(check_and_send_auto, CronTrigger(minute="*"))
    scheduler.start()
    print("Бот запущен! Иди в Telegram и напиши ему /start", flush=True)
    await dp.start_polling(bot, handle_signals=False)


if __name__ == "__main__":
    asyncio.run(main())