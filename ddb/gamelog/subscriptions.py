"""Optional, operator-approved, campaign-scoped Game Log event webhooks.

Only game-shared fulfilled dice events may leave the existing Game Log receiver.
A Discord DM command selects an application ID, never a destination URL or secret.
"""

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import aiohttp

log = logging.getLogger(__name__)
SCHEMA_VERSION = 1
MAX_BODY = 32_768
MAX_ROLLS = 32
MAX_DICE = 100
QUEUE_SIZE = 256
DELIVERY_TIMEOUT = 3
CONFIG_ENV = "AVRAE_GAMELOG_SUBSCRIBERS"


@dataclass(frozen=True)
class SubscriberEndpoint:
    url: str
    secret: bytes = field(repr=False)


def parse_subscribers(raw):
    """Read a server-operator allowlist. No user-provided URLs are accepted."""
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("Expected application mapping")
    endpoints = {}
    for app, entry in value.items():
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", app) or app in {"off", "status"}:
            raise ValueError("Invalid application ID")
        if not isinstance(entry, dict) or set(entry) != {"url", "secret"}:
            raise ValueError("Expected URL and signing secret")
        url, secret = entry["url"], entry["secret"]
        if not isinstance(url, str) or not isinstance(secret, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", secret):
            raise ValueError("Invalid subscriber configuration")
        parsed = urlsplit(url)
        # Defense in depth: fixed, operator-approved, public HTTPS host. Operators must
        # also enforce egress policy and control/verify DNS for registered receivers.
        host = parsed.hostname
        if (
            parsed.scheme != "https"
            or not host
            or "." not in host
            or host.endswith(".")
            or host.endswith((".localhost", ".local", ".internal", ".invalid"))
            or parsed.port not in (None, 443)
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or any(c.isspace() for c in url)
        ):
            raise ValueError("Subscriber URL must be a registered HTTPS endpoint")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise ValueError("IP literal endpoints are not supported")
        endpoints[app] = SubscriberEndpoint(url, bytes.fromhex(secret))
    # Separate secrets prevent one subscribed app from authenticating as another.
    if len({endpoint.secret for endpoint in endpoints.values()}) != len(endpoints):
        raise ValueError("Each subscriber needs a separate secret")
    return endpoints


def _text(value, limit=256, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, str) or len(value) > limit or (not value and not optional):
        raise ValueError("Invalid event text")
    return value


def _integer(value):
    if type(value) is not int or not -(2**53 - 1) <= value <= 2**53 - 1:
        raise ValueError("Invalid event integer")
    return value


def _list(value, limit, allow_empty=True):
    if not isinstance(value, list) or len(value) > limit or (not allow_empty and not value):
        raise ValueError("Invalid event array")
    return value


def _die_size(value):
    if not isinstance(value, str) or not re.fullmatch(r"d[1-9][0-9]{0,3}", value):
        raise ValueError("Invalid die type")
    return int(value[1:])


def _roll(raw):
    """Explicit allowlist: preserve provider values and operations, not arbitrary context."""
    notation = raw["diceNotation"]
    result = raw["result"]
    terms = []
    for term in _list(notation["set"], MAX_DICE):
        die_type = term["dieType"]
        size = _die_size(die_type)
        operation = _integer(term["operation"])
        count = _integer(term["count"])
        if operation not in (0, 1, 2) or not 0 <= count <= MAX_DICE:
            raise ValueError("Invalid dice operation or count")
        dice = []
        for die in _list(term["dice"], MAX_DICE):
            if die["dieType"] != die_type or not 1 <= _integer(die["dieValue"]) <= size:
                raise ValueError("Invalid die face")
            dice.append({"dieType": die_type, "dieValue": die["dieValue"]})
        operand = term.get("operand")
        if operand not in (None, ""):
            operand = _integer(operand)
            if not 0 <= operand <= MAX_DICE:
                raise ValueError("Invalid operand")
        terms.append({"count": count, "dieType": die_type, "dice": dice, "operation": operation, "operand": operand})
    if sum(len(term["dice"]) for term in terms) > MAX_DICE:
        raise ValueError("Too many dice")
    return {
        "rollType": _text(raw["rollType"], 80),
        "rollKind": _text(raw.get("rollKind", ""), 80, optional=True),
        "diceNotation": {"set": terms, "constant": _integer(notation["constant"])},
        "result": {
            "values": [_integer(v) for v in _list(result["values"], MAX_DICE)],
            "total": _integer(result["total"]),
            "constant": _integer(result["constant"]),
        },
    }


def subscription_filter(link):
    """Compare the exact, revocable subscription generation and channel."""
    return {
        "campaign_id": link.campaign_id,
        "channel_id": link.channel_id,
        "guild_id": link.guild_id,
        "campaign_connector": link.campaign_connector,
        "event_subscriber": link.event_subscriber,
        "event_subscription_id": link.event_subscription_id,
    }


def build_receipt(event, campaign, discord_user_id):
    """Return bytes for a supported original shared event, or None for ineligible ones.

    Private/user-scoped events are intentionally never exported. No DDB account IDs,
    connection IDs, tokens, avatar URLs or raw context are included.
    """
    if (
        not campaign.event_subscriber
        or not campaign.event_subscription_id
        or event.event_type != "dice/roll/fulfilled"
        or event.source == "avrae"
        or event.message_scope != "gameId"
        or event.game_id != campaign.campaign_id
        or event.message_target != event.game_id
    ):
        return None
    data = event.data
    entity_id = _text(event.entity_id, optional=True)
    entity_type = _text(event.entity_type, optional=True)
    actor_name = None
    context = data.get("context")
    if isinstance(context, dict) and entity_id is not None and (
        context.get("entityId"), context.get("entityType")
    ) == (entity_id, entity_type):
        actor_name = _text(context.get("name"), 256, optional=True)
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "application": campaign.event_subscriber,
        "subscriptionId": _text(campaign.event_subscription_id),
        "eventId": _text(event.id),
        "campaignId": _text(event.game_id),
        "guildId": str(campaign.guild_id),
        "channelId": str(campaign.channel_id),
        "discordUserId": str(discord_user_id),
        "eventType": event.event_type,
        "source": _text(event.source),
        "dateTime": _text(event.date_time),
        "entityId": entity_id,
        "entityType": entity_type,
        "actorName": actor_name,
        "action": _text(data["action"]),
        "rollId": _text(data.get("rollId"), optional=True),
        "rolls": [_roll(raw) for raw in _list(data["rolls"], MAX_ROLLS, allow_empty=False)],
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(body) > MAX_BODY:
        raise ValueError("Event exceeds receipt size limit")
    return body


def signed_headers(secret, body, timestamp):
    sent_at = str(timestamp)
    signature = hmac.new(secret, sent_at.encode("ascii") + b"." + body, hashlib.sha256).hexdigest()
    return {
        "Content-Type": "application/json",
        "X-Avrae-Event-Timestamp": sent_at,
        "X-Avrae-Event-Signature": f"sha256={signature}",
    }


class GameLogSubscriptions:
    """Best-effort bounded delivery, isolated from Avrae's normal event handlers."""

    def __init__(self, bot, http, endpoints=None):
        self.bot = bot
        self.http = http
        if endpoints is None:
            try:
                endpoints = parse_subscribers(os.getenv(CONFIG_ENV, "{}"))
            except (TypeError, ValueError):
                # Do not log invalid config: it can include secrets.
                log.error("Invalid Game Log subscriber configuration; all subscriptions disabled")
                endpoints = {}
        self.endpoints = endpoints
        self.queue = asyncio.Queue(maxsize=QUEUE_SIZE)
        self.task = None

    def start(self):
        if self.endpoints and self.task is None:
            self.task = self.bot.loop.create_task(self._run())

    async def close(self):
        if self.task is not None:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            self.task = None

    def enqueue(self, gctx):
        """Never block the primary Redis/Discord handler on a receiver."""
        link = gctx.campaign
        if link.event_subscriber not in self.endpoints:
            return
        try:
            body = build_receipt(gctx.event, link, gctx.discord_user_id)
            if body is not None:
                self.queue.put_nowait((subscription_filter(link), body))
        except asyncio.QueueFull:
            log.warning("Game Log subscription queue full; receipt dropped")
        except (KeyError, TypeError, ValueError, AttributeError):
            log.warning("Unsupported or oversized Game Log receipt dropped")

    async def _deliver(self, link_filter, body):
        endpoint = self.endpoints.get(link_filter["event_subscriber"])
        if endpoint is None:
            return
        # Re-read immediately before transmission. Revoked/relinked queued events
        # cannot be sent to an old subscriber, including after disable/re-enable.
        if await self.bot.mdb.gamelog_campaigns.find_one(link_filter) is None:
            return
        guild = self.bot.get_guild(link_filter["guild_id"])
        channel = guild.get_channel_or_thread(link_filter["channel_id"]) if guild else None
        if channel is None or not channel.permissions_for(guild.me).send_messages:
            return
        headers = signed_headers(endpoint.secret, body, int(time.time()))
        async with self.http.post(
            endpoint.url,
            data=body,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=DELIVERY_TIMEOUT),
            allow_redirects=False,
        ) as response:
            if not 200 <= response.status < 300:
                log.warning("Game Log subscriber returned HTTP %s", response.status)
            # Do not read/log arbitrary receiver responses.

    async def _run(self):
        while True:
            link_filter, body = await self.queue.get()
            try:
                await self._deliver(link_filter, body)
            except asyncio.CancelledError:
                raise
            except Exception:
                # A bad destination or transient Mongo/network failure must not stop
                # Avrae or disclose roll data/credentials in exception logs.
                log.warning("Game Log subscriber delivery failed")
            finally:
                self.queue.task_done()
