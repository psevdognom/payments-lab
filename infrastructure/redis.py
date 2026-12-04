from django.conf import settings
from redis import Redis


redis_client = Redis.from_url(
    settings.REDIS_URL,
    socket_timeout=0.25,
    socket_connect_timeout=0.25,
)
