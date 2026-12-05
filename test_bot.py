import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from bot import ApiError, Config, DiscordGuild, answer


def update(user_id, chat_id=None, text="/status", kind="private"):
    return {"message": {"from": {"id": user_id}, "chat": {
        "id": user_id if chat_id is None else chat_id, "type": kind}, "text": text}}


class AccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_admin_gets_aggregate_stats(self):
        send = AsyncMock()
        await answer(update(42), {42}, AsyncMock(return_value=("Демо-сервер", 169, 16)), send, lambda: 3)
        send.assert_awaited_once_with(42, "Демо-сервер\nУчастники: ≈169\nОнлайн: ≈16\nВ голосовых: 3")

    async def test_never_reads_discord_for_unauthorized_request(self):
        for req in (update(10), update(42, -10, kind="supergroup"), update(42, 43), update(42, text="hey")):
            with self.subTest(req=req):
                load, send = AsyncMock(), AsyncMock()
                await answer(req, {42}, load, send)
                load.assert_not_awaited()
                send.assert_not_awaited()

    async def test_voice_unknown_is_not_zero(self):
        send = AsyncMock()
        await answer(update(42), {42}, AsyncMock(return_value=("Демо-сервер", 169, 16)), send)
        self.assertIn("В голосовых: нет данных", send.await_args.args[1])

    async def test_unavailable_discord_does_not_expose_internal_errors(self):
        send = AsyncMock()
        await answer(update(42), {42}, AsyncMock(side_effect=ApiError(403)), send)
        self.assertIn("Не удалось", send.await_args.args[1])
        self.assertNotIn("403", send.await_args.args[1])

    async def test_bot_fetches_stats_by_subscribed_guild_id_without_invite(self):
        client = Mock()
        client.is_ready.return_value = True
        client.get_guild.return_value = object()
        client.fetch_guild = AsyncMock(return_value=SimpleNamespace(
            id=77, name="Демо-сервер", approximate_member_count=169, approximate_presence_count=16))
        source = DiscordGuild(client, 77, RuntimeError)
        self.assertEqual(await source.stats(), ("Демо-сервер", 169, 16))
        self.assertEqual(await source.stats(), ("Демо-сервер", 169, 16))
        client.fetch_guild.assert_awaited_once_with(77, with_counts=True)
        client.get_guild.return_value = None
        with self.assertRaises(ApiError):
            await source.stats()

    async def test_does_not_accept_different_guild(self):
        client = Mock()
        client.is_ready.return_value = True
        client.get_guild.return_value = object()
        client.fetch_guild = AsyncMock(return_value=SimpleNamespace(id=78))
        with self.assertRaises(ApiError):
            await DiscordGuild(client, 77, RuntimeError).stats()

    def test_config_works_without_any_invite(self):
        env = {
            "TELEGRAM_BOT_TOKEN": "123:example", "TELEGRAM_ADMIN_IDS": "42",
            "DISCORD_BOT_TOKEN": "example", "DISCORD_GUILD_ID": "77",
        }
        cfg = Config.load(env)
        self.assertEqual(cfg.guild_id, 77)
        self.assertEqual(cfg.admin_ids, {42})

    def test_refuses_to_start_without_admin_allowlist(self):
        env = {"TELEGRAM_BOT_TOKEN": "123:example", "DISCORD_BOT_TOKEN": "example"}
        with self.assertRaisesRegex(ValueError, "TELEGRAM_ADMIN_IDS"):
            Config.load(env)


if __name__ == "__main__":
    unittest.main()
