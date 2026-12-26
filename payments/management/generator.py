"""HTTP client and pacing for the local lab traffic generators."""

import random
import time
from contextlib import contextmanager
from functools import partial
from http import HTTPStatus

import requests
from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore
from django.core.management.base import CommandError

from payments.management.messages import CommandErrors
from payments.models import Role


def wait_for_next(started):
    delay = random.uniform(2, 3) - (time.monotonic() - started)
    time.sleep(max(0, delay))


class APIError(CommandError):
    def __init__(self, path, response):
        self.status = response.status_code
        try:
            data = response.json()
        except ValueError:
            data = {}
        self.code = data.get("code")
        super().__init__(f"{path} · HTTP {self.status} · {data.get('detail', data)}")


def request(method, path, *, cookies, key=None, **kwargs):
    headers = {}
    if method == "POST":
        headers["X-CSRFToken"] = cookies[settings.CSRF_COOKIE_NAME]
    if key:
        headers["Idempotency-Key"] = key
    try:
        response = requests.request(
            method,
            settings.LAB_SERVER_URL + path,
            cookies=cookies,
            headers=headers,
            timeout=5,
            allow_redirects=False,
            **kwargs,
        )
        if response.status_code not in (HTTPStatus.OK, HTTPStatus.CREATED):
            raise APIError(path, response)
        return response
    except requests.RequestException as error:
        raise CommandError(f"{path} · {error}") from error


@contextmanager
def buyer_api(profile):
    # Existing lab passwords aren't stored. Issue a session only for this run,
    # without changing the buyer's password or adding a server-side auth bypass.
    user = profile.user
    invalid = CommandErrors.INVALID_TEST_BUYER.format(username=user.username)
    if (
        profile.role != Role.BUYER
        or not user.is_active
        or user.is_staff
        or user.is_superuser
    ):
        raise CommandError(invalid)
    session = SessionStore()
    session[SESSION_KEY] = str(user.pk)
    session[BACKEND_SESSION_KEY] = settings.AUTHENTICATION_BACKENDS[0]
    session[HASH_SESSION_KEY] = user.get_session_auth_hash()
    session.create()
    try:
        cookies = {settings.SESSION_COOKIE_NAME: session.session_key}
        identity = request("GET", "/api/session/", cookies=cookies)
        account = identity.json()["account"]
        if not account or account["id"] != profile.pk or account["role"] != Role.BUYER:
            raise CommandError(invalid)
        token = identity.cookies[settings.CSRF_COOKIE_NAME]
        cookies[settings.CSRF_COOKIE_NAME] = token
        yield partial(request, cookies=cookies)
    finally:
        session.delete()
