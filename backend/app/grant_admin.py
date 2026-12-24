"""Grant admin rights to an existing account: python -m app.grant_admin user@example.com."""
import json
import sys

import redis

from app.config.settings import settings


def grant_admin(client, email: str) -> bool:
    key = f"user:{email.strip().lower()}"
    stored = client.get(key)
    if stored is None:
        return False
    # xx: never recreate an account deleted in the meantime.
    return bool(client.set(key, json.dumps({**json.loads(stored), "role": "admin"}), xx=True))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    if not grant_admin(redis.from_url(settings.redis_url, decode_responses=True), sys.argv[1]):
        sys.exit("No such account. Register it first.")
    print("Admin rights granted.")
