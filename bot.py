"""Report aggregate Discord stats to an explicit Telegram admin allowlist."""
import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

log = logging.getLogger("discord_bridge")


class ApiError(Exception):
    def __init__(self, status=None, retry_after=0):
        self.status = status
        self.retry_after = retry_after
        super().__init__(f"API request failed ({status or 'network or invalid data'})")


def read_json(url, payload=None, timeout=10):
    data = None if payload is None else json.dumps(payload).encode()
    req = Request(url, data=data, headers={
        "Content-Type": "application/json",
        "User-Agent": "DiscordServerBridge/0.1",
    })
    try:
        with urlopen(req, timeout=timeout) as response:
            result = json.load(response)
    except HTTPError as exc:
        # Never log the exception or URL: Telegram includes its token in the URL.
        with exc:
            header = exc.headers.get("Retry-After", "")
            wait = float(header) if re.fullmatch(r"[0-9]{1,6}(\.[0-9]{1,6})?", header) else 0
            if exc.code == 429:
                try:
                    value = json.loads(exc.read(4096)).get("parameters", {}).get("retry_after")
                    if type(value) is int and value > 0:
                        wait = max(wait, value)
                except (ValueError, AttributeError):
                    pass
        raise ApiError(exc.code, wait) from None
    except (URLError, OSError, ValueError):
        raise ApiError() from None
    if not isinstance(result, dict):
        raise ApiError()
    return result


@dataclass(frozen=True)
class Config:
    tg_token: str
    admin_ids: frozenset
    discord_token: str
    guild_id: int

    @classmethod
    def load(cls, env):
        token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
            raise ValueError("Укажи TELEGRAM_BOT_TOKEN в окружении.")
        values = [value.strip() for value in env.get("TELEGRAM_ADMIN_IDS", "").split(",")]
        if not values or any(not re.fullmatch(r"[1-9][0-9]{0,18}", value) for value in values):
            raise ValueError("Укажи числовые TELEGRAM_ADMIN_IDS через запятую.")
        discord_token = env.get("DISCORD_BOT_TOKEN", "").strip()
        if not discord_token:
            raise ValueError("Укажи DISCORD_BOT_TOKEN в окружении.")
        guild = env.get("DISCORD_GUILD_ID", "").strip()
        if not re.fullmatch(r"[1-9][0-9]{0,19}", guild):
            raise ValueError("Укажи числовой DISCORD_GUILD_ID.")
        return cls(token, frozenset(map(int, values)), discord_token, int(guild))


class Telegram:
    def __init__(self, token):
        self.base = f"https://api.telegram.org/bot{token}/"

    async def call(self, method, payload, timeout=12):
        data = await asyncio.to_thread(read_json, self.base + method, payload, timeout)
        if not data.get("ok"):
            error_code = data.get("error_code")
            raise ApiError(error_code if type(error_code) is int else None)
        return data.get("result")

    async def send(self, chat_id, text):
        await self.call("sendMessage", {"chat_id": chat_id, "text": text,
                                       "protect_content": True})


class DiscordGuild:
    def __init__(self, client, guild_id, request_error, clock=time.monotonic):
        self.client = client
        self.guild_id = guild_id
        self.request_error = request_error
        self.clock = clock
        self.cached = None
        self.expires = 0

    async def stats(self):
        if not self.client.is_ready() or self.client.get_guild(self.guild_id) is None:
            raise ApiError()
        now = self.clock()
        if self.cached is not None and now < self.expires:
            return self.cached
        try:
            guild = await self.client.fetch_guild(self.guild_id, with_counts=True)
        except (self.request_error, asyncio.TimeoutError):
            raise ApiError() from None
        if guild.id != self.guild_id:
            raise ApiError()
        members = guild.approximate_member_count
        online = guild.approximate_presence_count
        if any(type(x) is not int or x < 0 for x in (members, online)):
            raise ApiError()
        self.cached = guild.name[:100], members, online
        self.expires = now + 30
        return self.cached


async def answer(update, admin_ids, stats, send, voice=lambda: None):
    msg = update.get("message", {})
    user_id = msg.get("from", {}).get("id")
    chat = msg.get("chat", {})
    if type(user_id) is not int or user_id not in admin_ids:
        return
    if chat.get("type") != "private" or chat.get("id") != user_id:
        return
    words = msg.get("text", "").split(maxsplit=1)
    if not words:
        return
    command = words[0].lower().split("@", 1)[0]
    if command == "/start":
        await send(user_id, "Команда /status покажет статистику Discord-сервера.")
    elif command == "/status":
        try:
            name, members, online = await stats()
        except ApiError:
            await send(user_id, "Не удалось получить статистику Discord. Проверь, что Discord-бот добавлен на нужный сервер.")
            return
        count = voice()
        voice_line = "нет данных" if count is None else str(count)
        await send(user_id, f"{name}\nУчастники: ≈{members}\nОнлайн: ≈{online}\nВ голосовых: {voice_line}")


async def serve(config):
    try:
        import discord
    except ImportError:
        raise ValueError("Установи зависимости: python -m pip install -r requirements.txt") from None
    t = Telegram(config.tg_token)
    intents = discord.Intents.none()
    intents.guilds = True
    intents.voice_states = True
    client = discord.Client(intents=intents, max_messages=None)
    server = DiscordGuild(client, config.guild_id, discord.DiscordException)

    async def watch_discord():
        try:
            await client.start(config.discord_token)
        except Exception:
            log.error("Не удалось подключить Discord-бота. Проверь настройки Discord.")

    gateway = asyncio.create_task(watch_discord())

    def count_voice():
        if not client.is_ready():
            return None
        guild = client.get_guild(config.guild_id)
        if guild is None or guild.unavailable:
            return None
        channels = [*guild.voice_channels, *guild.stage_channels]
        # Count only voice/stage channels visible to the bot.
        if guild.me is None:
            return None
        return sum(len(channel.voice_states) for channel in channels
                   if channel.permissions_for(guild.me).view_channel)

    offset = None
    try:
        while True:
            try:
                payload = {"timeout": 25, "allowed_updates": ["message"]}
                if offset is not None:
                    payload["offset"] = offset
                updates = await t.call("getUpdates", payload, timeout=35)
                if not isinstance(updates, list):
                    raise ApiError()
                for update in updates:
                    try:
                        await answer(update, config.admin_ids, server.stats, t.send, count_voice)
                    except ApiError:
                        log.warning("Не удалось отправить ответ в Telegram.")
                    offset = max(offset or 0, update["update_id"] + 1)
            except ApiError as exc:
                if exc.status in (401, 403, 404, 409):
                    raise ValueError("Telegram отклонил запрос. Проверь токен, webhook и запущена ли только одна копия бота.") from None
                log.warning("Telegram временно недоступен. Повторяю запрос с паузой.")
                await asyncio.sleep(max(5, exc.retry_after))
    finally:
        if gateway is not None:
            gateway.cancel()
            await asyncio.gather(gateway, return_exceptions=True)
            await client.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        asyncio.run(serve(Config.load(os.environ)))
    except KeyboardInterrupt:
        pass
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
