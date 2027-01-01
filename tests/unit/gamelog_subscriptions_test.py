import asyncio
import hashlib
import hmac
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from ddb.gamelog.subscriptions import (
    GameLogSubscriptions,
    build_receipt,
    parse_subscribers,
    signed_headers,
    subscription_filter,
)

SECRET = "a1" * 32
URL = "https://receiver.example.com/events"
ENDPOINTS = parse_subscribers(json.dumps({"tracker": {"url": URL, "secret": SECRET}}))


def roll(die_type, faces, roll_type, operation=0, operand=None, constant=0, kind=""):
    values = faces if operation == 0 else sorted(faces, reverse=operation == 2)[:operand]
    return {
        "rollType": roll_type,
        "rollKind": kind,
        "diceNotation": {
            "set": [
                {
                    "count": len(faces),
                    "dieType": die_type,
                    "dice": [{"dieType": die_type, "dieValue": face} for face in faces],
                    "operation": operation,
                    "operand": operand,
                }
            ],
            "constant": constant,
        },
        "result": {"values": faces, "total": sum(values) + constant, "constant": constant},
    }


def fixture():
    link = SimpleNamespace(
        campaign_id="123",
        campaign_name="Test",
        guild_id=456,
        channel_id=789,
        campaign_connector=1234,
        event_subscriber="tracker",
        event_subscription_id="generation-one",
    )
    event = SimpleNamespace(
        id="event-1",
        event_type="dice/roll/fulfilled",
        game_id="123",
        source="character-sheet",
        user_id="private-account-id",
        entity_id="character-1",
        entity_type="character",
        message_scope="gameId",
        message_target="123",
        date_time="1700000000",
        connection_id="private-connection-id",
        data={
            "action": "Test attack",
            "rollId": "roll-1",
            "context": {
                "entityId": "character-1",
                "entityType": "character",
                "name": "Example",
                "avatarUrl": "https://example.com/private",
            },
            "rolls": [
                roll("d20", [1, 20], "to hit", 2, 1, 5, "advantage"),
                roll("d6", [4, 5], "fire", constant=2, kind="critical hit"),
            ],
        },
    )
    return SimpleNamespace(campaign=link, event=event, discord_user_id=42)


class ReceiptTests(unittest.TestCase):
    def test_disabled_by_default(self):
        self.assertEqual(parse_subscribers("{}"), {})

    def test_endpoint_validation(self):
        for invalid in (
            "http://receiver.example.com/events",
            "https://127.0.0.1/events",
            "https://receiver.local/events",
            "https://receiver.example.com:8443/events",
            "https://user:password@receiver.example.com/events",
            "https://receiver.example.com/events?token=secret",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_subscribers(json.dumps({"tracker": {"url": invalid, "secret": SECRET}}))
        with self.assertRaises(ValueError):
            parse_subscribers(json.dumps({"one": {"url": URL, "secret": SECRET}, "two": {"url": URL, "secret": SECRET}}))

    def test_original_roll_and_no_private_metadata(self):
        gctx = fixture()
        body = build_receipt(gctx.event, gctx.campaign, gctx.discord_user_id)
        receipt = json.loads(body)
        self.assertEqual(receipt["rolls"], gctx.event.data["rolls"])
        self.assertEqual(receipt["rolls"][0]["result"]["total"], 25)
        self.assertEqual(receipt["rolls"][1]["result"]["total"], 11)
        self.assertEqual(receipt["actorName"], "Example")
        self.assertEqual(receipt["discordUserId"], "42")
        for private in (b"private-account-id", b"private-connection-id", b"avatarUrl"):
            self.assertNotIn(private, body)

    def test_private_wrong_campaign_echo_and_unsupported_events(self):
        for field, value in (
            ("message_scope", "userId"),
            ("message_target", "other"),
            ("game_id", "other"),
            ("source", "avrae"),
            ("event_type", "character/update"),
        ):
            with self.subTest(field=field):
                gctx = fixture()
                setattr(gctx.event, field, value)
                self.assertIsNone(build_receipt(gctx.event, gctx.campaign, 42))

    def test_no_opt_in(self):
        gctx = fixture()
        gctx.campaign.event_subscription_id = None
        self.assertIsNone(build_receipt(gctx.event, gctx.campaign, 42))

    def test_mismatched_actor(self):
        gctx = fixture()
        gctx.event.data["context"]["entityId"] = "different"
        receipt = json.loads(build_receipt(gctx.event, gctx.campaign, 42))
        self.assertIsNone(receipt["actorName"])

    def test_invalid_dice_and_oversize(self):
        for mutation in ("invalid-face", "many-rolls"):
            with self.subTest(mutation=mutation):
                gctx = fixture()
                if mutation == "invalid-face":
                    gctx.event.data["rolls"][0]["diceNotation"]["set"][0]["dice"][0]["dieValue"] = 21
                else:
                    gctx.event.data["rolls"] *= 17
                with self.assertRaises(ValueError):
                    build_receipt(gctx.event, gctx.campaign, 42)

    def test_signature(self):
        body = b'{"test":1}'
        stamp = 1700000000
        headers = signed_headers(bytes.fromhex(SECRET), body, stamp)
        expected = hmac.new(bytes.fromhex(SECRET), b"1700000000." + body, hashlib.sha256).hexdigest()
        self.assertEqual(headers["X-Avrae-Event-Signature"], "sha256=" + expected)
        self.assertNotEqual(headers, signed_headers(bytes.fromhex(SECRET), body + b" ", stamp))


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = MagicMock()
        self.bot.loop = asyncio.get_running_loop()
        self.bot.mdb.gamelog_campaigns.find_one = AsyncMock(return_value={"campaign_id": "123"})
        self.http = MagicMock()
        self.http.post.return_value.__aenter__.return_value.status = 204
        self.subs = GameLogSubscriptions(self.bot, self.http, ENDPOINTS)

    async def test_bounded_queue_and_malformed_receipt(self):
        self.subs.queue = asyncio.Queue(maxsize=1)
        self.subs.enqueue(fixture())
        self.subs.enqueue(fixture())
        self.assertEqual(self.subs.queue.qsize(), 1)
        await self.subs.queue.get()
        broken = fixture()
        broken.event.data = {}
        self.subs.enqueue(broken)
        self.assertTrue(self.subs.queue.empty())

    async def test_delivery_and_revocation(self):
        self.subs.enqueue(fixture())
        link_filter, body = self.subs.queue.get_nowait()
        self.bot.mdb.gamelog_campaigns.find_one.return_value = None
        await self.subs._deliver(link_filter, body)
        self.http.post.assert_not_called()
        self.bot.mdb.gamelog_campaigns.find_one.assert_awaited_with(subscription_filter(fixture().campaign))
        self.bot.mdb.gamelog_campaigns.find_one.return_value = {"campaign_id": "123"}
        await self.subs._deliver(link_filter, body)
        args, kwargs = self.http.post.call_args
        self.assertEqual(args, (URL,))
        self.assertEqual(kwargs["data"], body)
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["timeout"].total, 3)

    async def test_lost_channel_permissions(self):
        self.bot.get_guild.return_value.get_channel_or_thread.return_value.permissions_for.return_value.send_messages = False
        self.subs.enqueue(fixture())
        await self.subs._deliver(*self.subs.queue.get_nowait())
        self.http.post.assert_not_called()

    async def test_worker_survives_receiver_failure(self):
        self.http.post.side_effect = [OSError("offline"), self.http.post.return_value]
        self.subs.start()
        try:
            self.subs.enqueue(fixture())
            self.subs.enqueue(fixture())
            await asyncio.wait_for(self.subs.queue.join(), 2)
            self.assertEqual(self.http.post.call_count, 2)
        finally:
            await self.subs.close()
        self.assertIsNone(self.subs.task)
