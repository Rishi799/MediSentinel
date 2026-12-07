"""Bound concurrent staff password attempts without changing sign-in messages."""
from collections import defaultdict, deque
from threading import Lock
from time import monotonic

_ATTEMPTS = defaultdict(deque)
_LOCK = Lock()
_WINDOW = 60
_PER_CLIENT = 6
_PER_ROLE = 30


def allow_attempt(role, client):
    now = monotonic()
    with _LOCK:
        for key, attempts in list(_ATTEMPTS.items()):
            while attempts and attempts[0] <= now - _WINDOW:
                attempts.popleft()
            if not attempts:
                del _ATTEMPTS[key]
        keys = ((role, None), (role, client or "local"))
        if any(len(_ATTEMPTS.get(key, ())) >= maximum
               for key, maximum in zip(keys, (_PER_ROLE, _PER_CLIENT))):
            return False
        for key in keys:
            _ATTEMPTS[key].append(now)
        return True


def clear_client_attempts(role, client):
    with _LOCK:
        _ATTEMPTS.pop((role, client or "local"), None)
