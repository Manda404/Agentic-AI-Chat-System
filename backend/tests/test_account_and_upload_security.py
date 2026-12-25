"""End-to-end checks for account ownership, admin rights and hostile or private uploads."""
import asyncio
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from redis.exceptions import ConnectionError as RedisConnectionError

from app.config.settings import settings
from app.data_ingest import pdf_ingest
from app.grant_admin import grant_admin
from app.main import app
from app.memory.redis_memory import RedisMemoryService
from app.services.auth_service import AuthService

BACKEND = Path(__file__).resolve().parents[1]
CSV = b"title,snippet,category\nSalary,Alice private salary,hr\n"


def make_pdf(content: bytes) -> bytes:
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 99 99]/Contents 4 0 R/Resources<</Font<</F 5 0 R>>>>>>",
        b"<</Length %d>>\nstream\n%s\nendstream" % (len(content), content),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    data, offsets = b"%PDF-1.4\n", []
    for number, item in enumerate(objects, 1):
        offsets.append(len(data))
        data += b"%d 0 obj\n%s\nendobj\n" % (number, item)
    xref = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return data + b"xref\n0 6\n0000000000 65535 f \n" + xref + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % len(data)


class FakeRedis:
    """Async Redis double: each command is atomic, and may be made to fail."""
    def __init__(self):
        self.data, self.down = {}, False

    async def get(self, key):
        await asyncio.sleep(0)
        if self.down:
            raise RedisConnectionError("down")
        return self.data.get(key)

    async def set(self, key, value, nx=False):
        await asyncio.sleep(0)
        if self.down:
            raise RedisConnectionError("down")
        if nx and key in self.data:
            return None
        self.data[key] = value
        return True


class SecurityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.redis = FakeRedis()
        memory = RedisMemoryService.__new__(RedisMemoryService)
        memory._client, memory._available, memory._memory_store, memory._kv_store = self.redis, False, {}, {}
        self.indexed = []

        async def index(documents):
            self.indexed.extend(documents)
            return len(documents)

        app.state.services = SimpleNamespace(
            memory=memory, auth=AuthService(memory), search=SimpleNamespace(bulk_index_documents=index),
            embedding=SimpleNamespace(embed_texts=AsyncMock(side_effect=RuntimeError("offline"))))
        self.addCleanup(lambda: delattr(app.state, "services"))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def register(self, email, password="password-1"):
        return await self.client.post("/api/v1/auth/register", json={"email": email, "password": password})

    async def login(self, email, password="password-1"):
        response = await self.client.post("/api/v1/auth/login", json={"email": email, "password": password})
        return {"Authorization": f"Bearer {response.json()['access_token']}"} if response.status_code == 200 else None

    async def test_case_variant_cannot_create_a_second_account(self):
        self.assertEqual((await self.register("boss@example.com")).status_code, 201)
        self.assertEqual((await self.register("BOSS@Example.com", "attacker-1")).status_code, 400)
        self.assertIsNone(await self.login("BOSS@example.com", "attacker-1"))
        self.assertIsNotNone(await self.login("BOSS@example.com"))

    async def test_admin_rights_come_only_from_the_stored_role(self):
        response = await self.client.post("/api/v1/auth/register", json={
            "email": "boss@example.com", "password": "password-1", "role": "admin"})
        self.assertEqual(response.json()["role"], "user")
        headers = await self.login("boss@example.com")
        with patch.object(settings, "batch_ingest_requires_admin", True):
            self.assertEqual((await self.client.post("/api/v1/ingest/batch", headers=headers)).status_code, 403)
        stored = {key: value for key, value in self.redis.data.items()}
        sync = SimpleNamespace(get=stored.get, set=lambda key, value, xx: stored.update({key: value}) or True)
        self.assertFalse(grant_admin(sync, "missing@example.com"))
        self.assertTrue(grant_admin(sync, "Boss@example.com"))
        self.redis.data = stored
        self.assertEqual((await self.client.get("/api/v1/auth/me", headers=headers)).json()["role"], "admin")
        self.assertIsNotNone(await self.login("boss@example.com"))

    async def test_concurrent_registration_creates_one_account(self):
        responses = await asyncio.gather(*(self.register("a@example.com", f"password-{i}") for i in range(5)))
        self.assertEqual(sorted(r.status_code for r in responses), [201, 400, 400, 400, 400])

    async def test_redis_outage_is_503_and_never_replaces_an_account(self):
        await self.register("a@example.com")
        headers, before = await self.login("a@example.com"), dict(self.redis.data)
        self.redis.down = True
        self.assertEqual((await self.register("a@example.com", "attacker-1")).status_code, 503)
        self.assertEqual((await self.client.get("/api/v1/auth/me", headers=headers)).status_code, 503)
        self.redis.down = False
        self.assertEqual(self.redis.data, before)
        self.assertIsNotNone(await self.login("a@example.com"))

    async def test_private_upload_is_not_kept_for_batch_ingestion(self):
        await self.register("alice@example.com")
        headers = await self.login("alice@example.com")
        before = set((BACKEND / "data").rglob("*"))
        response = await self.client.post("/api/v1/ingest/upload", headers=headers, files={"file": ("private.csv", CSV)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.indexed[0]["file_name"], "private.csv")
        self.assertEqual(set((BACKEND / "data").rglob("*")), before)

    async def test_pdf_upload_is_parsed_and_bad_pdf_is_rejected(self):
        await self.register("alice@example.com")
        headers = await self.login("alice@example.com")
        good = make_pdf(b"BT /F 12 Tf (Hello page) Tj ET")
        response = await self.client.post("/api/v1/ingest/upload", headers=headers, files={"file": ("guide.pdf", good)})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((self.indexed[0]["title"], self.indexed[0]["snippet"], self.indexed[0]["page_number"]),
                         ("guide - Page 1", "Hello page", "1"))
        # CVE-2023-36464: a comment without a line ending looped forever in PyPDF2.
        for hostile in (make_pdf(b"BT ET %"), b"not a pdf"):
            response = await asyncio.wait_for(self.client.post(
                "/api/v1/ingest/upload", headers=headers, files={"file": ("bad.pdf", hostile)}), 20)
            self.assertEqual(response.status_code, 422)

    def test_slow_pdf_is_killed(self):
        with patch.object(pdf_ingest, "PARSE_TIMEOUT_SECONDS", 0.01), self.assertRaisesRegex(ValueError, "too long"):
            pdf_ingest.load_documents_from_pdf(str(BACKEND / "data/Baruch_Spinoza_Amour.pdf"))

    def test_production_rejects_published_or_short_secrets(self):
        example = next(line.split("=", 1)[1] for line in (BACKEND / ".env.example").read_text().splitlines()
                       if line.startswith("AUTH_SECRET_KEY="))
        for secret, starts in ((example, False), ("short", False), ("0123456789abcdef" * 4, True)):
            with self.subTest(starts=starts, length=len(secret)):
                result = subprocess.run([sys.executable, "-c", "import app.main"], cwd=BACKEND, capture_output=True,
                                        env={**os.environ, "APP_ENV": "production", "AUTH_SECRET_KEY": secret, "LOG_TO_FILE": "false"})
                self.assertEqual(result.returncode == 0, starts, result.stderr[-300:])


if __name__ == "__main__":
    unittest.main()
