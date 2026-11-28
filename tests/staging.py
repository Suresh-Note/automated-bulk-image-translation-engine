"""Run an isolated loopback workspace with simulated translation and Supabase."""

import argparse
import asyncio
from base64 import urlsafe_b64encode
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from ipaddress import IPv4Address
from json import dumps, loads
import os
from pathlib import Path
from shutil import rmtree
from socket import socket
import subprocess
import sys
from time import monotonic, sleep, time
from uuid import uuid4

import jwt
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from PIL import Image

from backend.config import Settings
from backend.main import create_app


@asynccontextmanager
async def mock_translation(_settings):
    async def translate(source, destination, target, **options):
        await asyncio.sleep(0.08)
        destination.mkdir(parents=True)
        output = destination / source.name
        Image.new("RGB", (24, 24), "green").save(output)
        return output

    yield translate


class TestAccounts:
    def __init__(self, issuer: str, members: int):
        self.issuer = issuer
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.jwk = jwt.algorithms.ECAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        self.jwk.update(kid="staging", alg="ES256", use="sig")
        self.password = "Synthetic-" + uuid4().hex
        self.users = [{"id": str(uuid4()), "email": f"member{index}@example.test"} for index in range(members)]
        self.admin = {"id": str(uuid4()), "email": "admin@example.test"}
        self.login = {row["email"]: row for row in [*self.users, self.admin]}
        self.recoveries = {}
        self.active = {}

    def token(self, user):
        now = int(time())
        claims = {"iss": self.issuer, "aud": "authenticated", "iat": now, "exp": now + 1800,
                  "role": "authenticated", "aal": "aal1", "session_id": str(uuid4()), "sub": user["id"],
                  "email": user["email"], "is_anonymous": False}
        access = jwt.encode(claims, self.key, algorithm="ES256", headers={"kid": "staging"})
        self.active[access] = user
        return access

    @staticmethod
    def public_user(user):
        return {"id": user["id"], "email": user["email"], "role": "authenticated", "aud": "authenticated",
                "email_confirmed_at": "2026-01-01T00:00:00Z", "app_metadata": {"provider": "email"},
                "user_metadata": {}, "is_anonymous": False}

    def provider(self):
        app = FastAPI()

        @app.get("/auth/v1/.well-known/jwks.json")
        def keys():
            return {"keys": [self.jwk]}

        @app.post("/auth/v1/token")
        async def issue(request: Request, grant_type: str):
            body = await request.json()
            user = None
            if grant_type == "password":
                candidate = self.login.get(body.get("email"))
                if candidate and body.get("password") == candidate.get("password", self.password):
                    user = candidate
            elif grant_type == "pkce":
                code = body.get("auth_code")
                attempt = self.recoveries.get(code)
                verifier = body.get("code_verifier", "")
                challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
                if attempt and challenge == attempt[1]:
                    user = self.recoveries.pop(code)[0]
            if not user:
                return JSONResponse({"code": "invalid_grant", "message": "Invalid sign-in"}, status_code=400)
            return {"access_token": self.token(user), "refresh_token": uuid4().hex, "expires_in": 1800,
                    "token_type": "bearer", "user": self.public_user(user)}

        @app.post("/auth/v1/recover")
        async def recover(request: Request):
            body = await request.json()
            if (user := self.login.get(body.get("email"))) and body.get("code_challenge"):
                self.recoveries[uuid4().hex] = (user, body["code_challenge"])
            return {}

        @app.get("/fixture/recover")
        def recovery_code(email: str):
            return {"code": next((code for code, (user, _) in self.recoveries.items() if user["email"] == email), "")}

        @app.put("/auth/v1/user")
        async def update(request: Request):
            token = request.headers.get("authorization", "").removeprefix("Bearer ")
            if token not in self.active:
                return JSONResponse({"message": "Session ended"}, status_code=401)
            user = self.active[token]
            user["password"] = (await request.json())["password"]
            return self.public_user(user)

        @app.post("/auth/v1/logout", status_code=204)
        def logout(request: Request):
            self.active.pop(request.headers.get("authorization", "").removeprefix("Bearer "), None)
            return Response(status_code=204)

        return app


def test_certificate(folder: Path):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Image Translate test fixture")])
    now = datetime.now(timezone.utc)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
                   .not_valid_after(now + timedelta(hours=4))
                   .add_extension(x509.SubjectAlternativeName([x509.IPAddress(IPv4Address("127.0.0.1"))]), critical=False)
                   .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True).sign(key, hashes.SHA256()))
    cert, private = folder / "ca.pem", folder / "tls-key.pem"
    cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    return cert, private


async def serve(folder: Path, members: int):
    cert, private = test_certificate(folder)
    with socket() as backend_socket, socket() as auth_socket:
        for listener in (auth_socket, backend_socket):
            listener.bind(("127.0.0.1", 0))
        backend = f"http://127.0.0.1:{backend_socket.getsockname()[1]}"
        auth = f"https://127.0.0.1:{auth_socket.getsockname()[1]}"
        accounts = TestAccounts(auth + "/auth/v1", members)
        settings = Settings(data_dir=folder / "data", auth_mode="supabase", supabase_url=auth,
                            supabase_publishable_key="sb_publishable_staging", admin_user_id=accounts.admin["id"])
        app = create_app(settings, mock_translation)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        identity = uvicorn.Server(uvicorn.Config(accounts.provider(), log_level="warning", access_log=False,
                                                ssl_certfile=str(cert), ssl_keyfile=str(private)))
        workers = [asyncio.create_task(server.serve(sockets=[backend_socket])),
                   asyncio.create_task(identity.serve(sockets=[auth_socket]))]
        try:
            while not (server.started and identity.started):
                if any(worker.done() for worker in workers):
                    raise RuntimeError("A staging server stopped during startup")
                await asyncio.sleep(0.05)
            db = app.state.batch_service.db
            for user in accounts.users:
                db.add_member(user["id"], user["email"], 1000, 50)
                folder_for_user = settings.input_directory(user["id"])
                folder_for_user.mkdir(parents=True)
                for index in range(6):
                    Image.new("RGB", (24, 24), (180 + index, 40, 20)).save(folder_for_user / f"fixture-{index}.png")
            manifest = {"backend": backend, "auth": auth, "password": accounts.password, "admin": accounts.admin,
                        "certificate": str(cert), "data_dir": str(settings.data_dir),
                        "users": [user | {"access": accounts.token(user)} for user in accounts.users]}
            (folder / "stage.part").write_text(dumps(manifest), encoding="utf-8")
            (folder / "stage.part").replace(folder / "stage.json")
            await asyncio.gather(*workers)
        finally:
            server.should_exit = identity.should_exit = True


@contextmanager
def running_stage(members: int = 50):
    root = (Path.cwd() / ".local").resolve()
    root.mkdir(exist_ok=True)
    folder = root / ("stage-" + uuid4().hex[:8])
    folder.mkdir()
    log = folder / "staging.log"
    process = None
    try:
        with log.open("w", encoding="utf-8") as output:
            process = subprocess.Popen([sys.executable, "-B", "-m", "tests.staging", str(folder), "--members", str(members)],
                                       stdout=output, stderr=output)
        manifest = folder / "stage.json"
        deadline = monotonic() + 20
        while not manifest.is_file():
            if process.poll() is not None or monotonic() >= deadline:
                raise RuntimeError("Staging failed to start. " + log.read_text(encoding="utf-8", errors="replace")[-2000:])
            sleep(0.05)
        yield folder, loads(manifest.read_text(encoding="utf-8")), process
    finally:
        if process is not None and process.poll() is None:
            # Windows virtual environments can launch a second Python process.
            from psutil import Process, wait_procs
            children = Process(process.pid).children(recursive=True)
            for child in reversed(children):
                child.terminate()
            process.terminate()
            process.wait(10)
            wait_procs(children, timeout=5)
        if folder.resolve().parent == root and folder.name.startswith("stage-"):
            rmtree(folder)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("--members", type=int, default=50, choices=range(1, 51))
    args = cli.parse_args()
    workspace = (Path.cwd() / ".local").resolve()
    folder = args.folder.resolve()
    if (folder.parent != workspace or not folder.name.startswith("stage-") or not folder.is_dir()
        or any(entry.name != "staging.log" for entry in folder.iterdir())):
        cli.error("Use a new, empty .local/stage-* directory")
    os.environ["SSL_CERT_FILE"] = str(folder / "ca.pem")
    asyncio.run(serve(folder, args.members))
