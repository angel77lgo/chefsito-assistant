"""Transient notifications; the database/status endpoint remains authoritative."""
import json
import logging

from django.conf import settings
from redis import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)


def channel_name(run_id):
    return f"manual-meal:{run_id}"


def redis_client():
    return Redis.from_url(settings.MANUAL_MEAL_EVENTS_REDIS_URL, socket_connect_timeout=5,
                          socket_timeout=20)


def publish_manual_meal_result(run):
    # Local import avoids the meal_service -> tasks import cycle.
    from apps.pantry.services.meal_service import get_manual_meal_status

    result = get_manual_meal_status(user=run.user, run_id=str(run.id))
    if result is None or result["status"] == "pending":
        return
    try:
        with redis_client() as client:
            client.publish(channel_name(run.id), json.dumps(result))
    except RedisError:
        # A notification outage must not turn a persisted success into a failure.
        logger.exception("Could not publish manual meal result for %s", run.id)


def stream_manual_meal_result(*, user, run_id):
    from apps.pantry.services.meal_service import get_manual_meal_status

    def frame(result):
        return f"data: {json.dumps(result)}\n\n"

    result = get_manual_meal_status(user=user, run_id=run_id)
    if result is None:
        return
    if result["status"] != "pending":
        yield frame(result)
        return
    try:
        with redis_client() as client, client.pubsub() as subscription:
            subscription.subscribe(channel_name(run_id))
            # Subscribe first, then re-read: completion before subscription is not lost.
            result = get_manual_meal_status(user=user, run_id=run_id)
            if result is None:
                return
            if result["status"] != "pending":
                yield frame(result)
                return
            yield ": connected\n\n"
            while True:
                message = subscription.get_message(ignore_subscribe_messages=True, timeout=15)
                # Re-read canonical data rather than trusting pub/sub payloads. Also
                # recovers from a lost publication while keeping the connection alive.
                result = get_manual_meal_status(user=user, run_id=run_id)
                if result is None:
                    return
                if result["status"] != "pending":
                    yield frame(result)
                    return
                if message is None:
                    yield ": keep-alive\n\n"
    except RedisError:
        logger.exception("Manual meal stream unavailable for %s", run_id)
        # Closing permits reconnect; clients may also use the existing status API.
        return
