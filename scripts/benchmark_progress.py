"""Compare authorized progress and full-detail requests on disposable SQLite data."""

import argparse
import asyncio
from json import dumps
from math import ceil
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter, time
from unittest.mock import patch
from uuid import uuid4

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import ec

from backend.config import Settings
from backend.main import BatchService, create_app


async def benchmark(app, accounts, users, requests, suffix):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://benchmark.test") as client:
        async def poll(account):
            batch, headers = account
            path = f"/batches/{batch}{suffix}"
            warmup = await client.get(path, headers=headers)
            warmup.raise_for_status()
            samples = []
            for _ in range(requests):
                started = perf_counter()
                response = await client.get(path, headers=headers)
                elapsed_ms = (perf_counter() - started) * 1000
                response.raise_for_status()
                samples.append((elapsed_ms, len(response.content)))
            return samples

        samples = [sample for group in await asyncio.gather(*(poll(account) for account in accounts[:users])) for sample in group]
    times = sorted(elapsed for elapsed, _ in samples)
    label = "progress" if suffix else "details"
    print(f"{users:>2} users  {label:8}  p50 {median(times):6.2f} ms  p95 {times[ceil(len(times)*.95)-1]:6.2f} ms"
          f"  median payload {median(size for _, size in samples):,.0f} bytes")


async def run(root: Path, requests: int) -> None:
    with TemporaryDirectory(prefix="progress-benchmark-", dir=root) as temporary:
        url = "https://benchmark.example.test"
        issuer = url + "/auth/v1"
        settings = Settings(data_dir=Path(temporary) / "data", auth_mode="supabase", supabase_url=url)
        service = BatchService(settings)
        log = service.initialize()
        app = create_app(settings)
        app.state.batch_service = service
        signing_key = ec.generate_private_key(ec.SECP256R1())
        public_key = jwt.algorithms.ECAlgorithm.to_jwk(signing_key.public_key(), as_dict=True)
        public_key.update(kid="benchmark", alg="ES256", use="sig")
        now = int(time())
        accounts = []
        evidence = dumps({"fixture": "x" * 1024})
        try:
            for index in range(10):
                owner, batch = str(uuid4()), uuid4().hex
                count = (100, 50, 30)[index % 3]
                service.db.add_member(owner, f"member{index}@example.test", 1000, 50)
                service.db.create_batch(batch, "en", None, "{}", [(f"image-{n}.png", "fixture") for n in range(count)], batch, owner=owner)
                with service.db._transaction(write=True) as connection:
                    connection.execute("UPDATE jobs SET status='needs_review', evidence=? WHERE batch_id=? AND position<=?",
                                       (evidence, batch, count // 2))
                    connection.execute(
                        """INSERT INTO attempts (batch_id,position,number,started_at,finished_at,outcome,evidence)
                           SELECT batch_id,position,1,?,?,status,? FROM jobs WHERE batch_id=? AND status='needs_review'""",
                        (now, now + 1, evidence, batch),
                    )
                token = jwt.encode({"iss": issuer, "aud": "authenticated", "iat": now, "exp": now + 600,
                                    "sub": owner, "session_id": str(uuid4()), "role": "authenticated"},
                                   signing_key, algorithm="ES256", headers={"kid": "benchmark"})
                accounts.append((batch, {"Authorization": "Bearer " + token}))
            print("Local FastAPI + SQLite. Ten isolated members, mixed 100/50/30-image batches, synthetic results.")
            with patch.object(jwt.PyJWKClient, "fetch_data", return_value={"keys": [public_key]}):
                for users in (1, 5, 10):
                    for suffix in ("", "/progress"):
                        await benchmark(app, accounts, users, requests, suffix)
        finally:
            log.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=25, help="Sequential polls per user at each concurrency level")
    options = parser.parse_args()
    if not 1 <= options.requests <= 500:
        parser.error("--requests must be between 1 and 500")
    root = (Path.cwd() / ".local").resolve()
    root.mkdir(exist_ok=True)
    asyncio.run(run(root, options.requests))
