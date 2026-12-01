from contextlib import asynccontextmanager, closing
from io import BytesIO
from shutil import copytree
from sqlite3 import connect
from time import monotonic, sleep, time
from uuid import uuid4

import jwt
import httpx
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from PIL import Image

from backend.config import Settings
from backend.database import Database
from backend.main import create_app


def credentials(monkeypatch, issuer):
    key = ec.generate_private_key(ec.SECP256R1())
    jwk = jwt.algorithms.ECAlgorithm.to_jwk(key.public_key(), as_dict=True)
    jwk.update(kid="supabase-test", alg="ES256", use="sig")
    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", lambda self: {"keys": [jwk]})

    def bearer(owner, signing_key=key, **changes):
        now = int(time())
        claims = {
            "iss": issuer, "aud": "authenticated", "sub": owner, "session_id": str(uuid4()),
            "role": "authenticated", "iat": now, "exp": now + 300, "aal": "aal2", **changes,
        }
        token = jwt.encode(claims, signing_key, algorithm="ES256", headers={"kid": jwk["kid"]})
        return {"Authorization": "Bearer " + token}

    return bearer


def test_public_health_and_token_checks(tmp_path, monkeypatch):
    url = "https://project.supabase.co"
    bearer = credentials(monkeypatch, url + "/auth/v1")
    user = str(uuid4())
    settings = Settings(data_dir=tmp_path, auth_mode="supabase", supabase_url=url, require_mfa=True, admin_user_id=user)
    app = create_app(settings)
    client = TestClient(app)

    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/session").status_code == 401
    assert client.get("/session", headers=bearer(user, exp=int(time()) - 1)).status_code == 401
    assert client.get("/session", headers=bearer(user, iss="https://other.supabase.co/auth/v1")).status_code == 401
    assert client.get("/session", headers=bearer(user, aud="anon")).status_code == 401
    assert client.get("/session", headers=bearer(user, role="service_role")).status_code == 401
    forged = ec.generate_private_key(ec.SECP256R1())
    assert client.get("/session", headers=bearer(user, signing_key=forged)).status_code == 401
    assert client.get("/session", headers=bearer(user, aal="aal1")).status_code == 403
    with client:
        assert client.get("/session", headers=bearer(user)).json() == {"mode": "supabase", "owner_id": user, "role": "admin"}
        assert client.get("/session", headers=bearer(str(uuid4()))).status_code == 403
    unconfigured = TestClient(create_app(Settings(data_dir=tmp_path, auth_mode="supabase")))
    assert unconfigured.get("/inputs").status_code == 503


def test_batches_files_downloads_and_reuse_are_private(tmp_path, monkeypatch):
    url = "https://project.supabase.co"
    bearer = credentials(monkeypatch, url + "/auth/v1")
    first_user, second_user = str(uuid4()), str(uuid4())
    first, second = bearer(first_user), bearer(second_user)
    settings = Settings(data_dir=tmp_path, auth_mode="supabase", supabase_url=url)
    settings.state_dir.mkdir(parents=True)
    database = Database(settings.state_dir / "translator.db")
    database.initialize()
    database.add_member(first_user, "first@example.test", 100, 50)
    database.add_member(second_user, "second@example.test", 100, 50)
    legacy = uuid4().hex
    database.create_batch(legacy, "en", None, "{}", [], "legacy")
    database.set_pause(legacy, True)
    calls = []

    @asynccontextmanager
    async def fake_session(_settings):
        async def translate(source, destination, target, **_options):
            calls.append(source)
            destination.mkdir(parents=True)
            result = destination / "same.png"
            Image.new("RGB", (24, 18), "green").save(result)
            return result
        yield translate

    image = BytesIO()
    Image.new("RGB", (24, 18), "red").save(image, format="PNG")
    payload = {"file": ("same.png", image.getvalue(), "image/png")}

    with TestClient(create_app(settings, fake_session)) as client:
        assert client.post("/upload", files=payload).status_code == 401
        assert client.post("/upload", headers=first, files=payload).status_code == 200
        assert client.get("/inputs", headers=first).json()["files"] == ["same.png"]
        assert client.get("/inputs", headers=second).json()["files"] == []
        assert client.post("/upload", headers=second, files=payload).status_code == 200

        request = {"files": ["same.png"], "request_key": "same-key"}
        one = client.post("/batches", headers=first, json=request).json()["id"]
        assert client.get("/inputs", headers=first).json()["remaining_images"] == 99
        assert client.get("/inputs", headers=second).json()["remaining_images"] == 100
        two = client.post("/batches", headers=second, json=request).json()["id"]
        assert one != two
        assert client.post("/batches", headers=first, json=request).json()["id"] == one
        assert [row["id"] for row in client.get("/batches", headers=second).json()] == [two]
        assert client.get(f"/batches?before={one}", headers=second).json() == []
        assert client.get(f"/batches/{legacy}", headers=first).status_code == 404

        for suffix in ("", "/progress", "/images/1/original", "/images/1/candidate", "/report/csv", "/zip", "/png-zip"):
            link = f"/batches/{one}{suffix}"
            assert client.get(link, headers=second).status_code == 404
            assert client.get(link).status_code == 401
        assert client.post(f"/batches/{one}/pause", headers=second).status_code == 404
        assert client.post(f"/batches/{one}/resume", headers=second).status_code == 404
        assert client.post(f"/batches/{one}/cancel", headers=second).status_code == 404
        assert client.post(f"/batches/{one}/retry", headers=second).status_code == 404
        assert client.post(f"/batches/{one}/images/1/review", headers=second, json={"decision": "approve"}).status_code == 404

        deadline = monotonic() + 10
        for batch, authorization, owner in ((one, first, first_user), (two, second, second_user)):
            while client.get(f"/batches/{batch}", headers=authorization).json()["status"] != "needs_review":
                assert monotonic() < deadline
                sleep(0.03)
            assert (settings.input_directory(owner) / "same.png").is_file()
            assert (settings.state_dir / "review" / owner / batch / "001" / "same.png").is_file()
            progress = client.get(f"/batches/{batch}/progress", headers=authorization)
            assert progress.status_code == 200 and "images" not in progress.json()
            assert progress.json()["counts"] == client.get(f"/batches/{batch}", headers=authorization).json()["counts"]
            assert progress.headers["cache-control"] == "no-store"
            assert client.get(f"/batches/{batch}/images/1/original", headers=authorization).content == image.getvalue()
            archive = client.get(f"/batches/{batch}/png-zip", headers=authorization)
            assert archive.status_code == 200 and archive.headers["cache-control"] == "no-store"
        assert len(calls) == 2


def test_admin_controls_members_and_revokes_sessions(tmp_path, monkeypatch):
    url = "https://project.supabase.co"
    bearer = credentials(monkeypatch, url + "/auth/v1")
    admin, member = str(uuid4()), str(uuid4())
    secret = "sb_secret_fixture"
    calls = []

    def provider(method, endpoint, *, headers, json, timeout):
        assert headers == {"apikey": secret}
        calls.append((method, endpoint, json))
        return httpx.Response(200, json={"id": member, "email": "member@example.test"})

    monkeypatch.setattr(httpx, "request", provider)
    settings = Settings(data_dir=tmp_path, auth_mode="supabase", supabase_url=url, admin_user_id=admin,
                        supabase_secret_key=secret, member_capacity=1, default_monthly_quota=10)
    headers, admin_headers = bearer(member), bearer(admin)
    with TestClient(create_app(settings)) as client:
        assert client.get("/admin").status_code == 401
        assert client.get("/inputs", headers=headers).status_code == 403
        assert client.post("/admin/members", headers=admin_headers,
                           json={"email": "member@example.test", "password": "temporary-password"}).status_code == 201
        assert client.get("/session", headers=headers).json()["role"] == "member"
        assert client.get("/admin", headers=headers).status_code == 403
        assert client.post("/admin/members", headers=admin_headers,
                           json={"email": "full@example.test", "password": "temporary-password"}).status_code == 409
        assert len(calls) == 1
        assert client.patch(f"/admin/members/{member}", headers=admin_headers, json={"monthly_quota": 1}).status_code == 200
        data = client.get("/admin", headers=admin_headers).json()
        assert data["capacity"] == 1 and data["members"][0]["monthly_quota"] == 1
        assert client.post("/upload", headers=headers, files={"file": ("x.txt", b"x")}).status_code == 422
        assert client.post("/upload", headers=headers, files={"file": ("fake.png", b"x")}).status_code == 422
        monkeypatch.setattr("backend.main.MAX_UPLOAD_BYTES", 2)
        assert client.post("/upload", headers=headers, files={"file": ("large.png", b"123")}).status_code == 413
        assert client.post("/batches", headers=headers, json={"files": [str(i) for i in range(101)]}).status_code == 422
        assert client.patch(f"/admin/members/{member}", headers=admin_headers, json={"enabled": False}).status_code == 200
        assert client.get("/inputs", headers=bearer(member)).status_code == 403
        assert client.patch(f"/admin/members/{member}", headers=admin_headers, json={"enabled": True}).status_code == 200
        assert client.get("/inputs", headers=headers).status_code == 401
        assert client.post(f"/admin/members/{member}/password", headers=admin_headers,
                           json={"password": "replacement-password"}).status_code == 200
        assert calls[-1][0] == "PUT"
        assert client.post("/session/logout", headers=admin_headers).status_code == 204
        assert client.get("/admin", headers=admin_headers).status_code == 401


def test_self_registration_verifies_email_and_enforces_member_limits(tmp_path, monkeypatch):
    url = "https://project.supabase.co"
    bearer = credentials(monkeypatch, url + "/auth/v1")
    admin, person, other = (str(uuid4()) for _ in range(3))
    admin_headers, user_headers, other_headers = bearer(admin), bearer(person), bearer(other)
    key = "sb_publishable_fixture"
    settings = Settings(data_dir=tmp_path, auth_mode="supabase", admin_user_id=admin, supabase_url=url,
                        supabase_publishable_key=key, member_capacity=1, default_monthly_quota=18)
    confirmed = False
    auto_confirm = False
    calls = []

    def handler(request):
        assert request.headers["apikey"] == key
        calls.append(request.url.path)
        if request.url.path == "/auth/v1/settings":
            return httpx.Response(200, json={"mailer_autoconfirm": auto_confirm})
        assert request.url.path == "/auth/v1/user"
        token = request.headers["Authorization"]
        owner, email = (person, "new@example.test") if token == user_headers["Authorization"] else (other, "other@example.test")
        return httpx.Response(200, json={"id": owner, "email": email, "email_confirmed_at": "confirmed" if confirmed else None})

    original = httpx.Client
    monkeypatch.setattr("backend.auth.httpx.Client", lambda **args: original(**args, transport=httpx.MockTransport(handler)))
    with TestClient(create_app(settings)) as client:
        assert client.post("/session/register").status_code == 401
        assert client.get("/inputs", headers=user_headers).status_code == 403
        assert client.post("/session/register", headers=user_headers).status_code == 403
        confirmed = True
        auto_confirm = True
        assert client.post("/session/register", headers=user_headers).status_code == 503
        auto_confirm = False
        assert client.post("/session/register", headers=user_headers).json()["role"] == "member"
        call_count = len(calls)
        assert client.post("/session/register", headers=user_headers).status_code == 200
        assert len(calls) == call_count
        assert client.get("/admin", headers=user_headers).status_code == 403
        member = client.get("/admin", headers=admin_headers).json()["members"][0]
        assert member["id"] == person and member["monthly_quota"] == 18
        assert client.post("/session/register", headers=other_headers).status_code == 409
        assert client.patch(f"/admin/members/{person}", headers=admin_headers, json={"enabled": False}).status_code == 200
        assert client.post("/session/register", headers=user_headers).status_code == 401
        assert client.post("/session/register", headers=bearer(person)).status_code == 403


def test_batch_uploads_are_private_and_roll_back_rejected_files(tmp_path, monkeypatch):
    url = "https://project.supabase.co"
    bearer = credentials(monkeypatch, url + "/auth/v1")
    owner, other = str(uuid4()), str(uuid4())
    settings = Settings(data_dir=tmp_path, auth_mode="supabase", supabase_url=url)

    @asynccontextmanager
    async def provider(_settings):
        async def translate(source, destination, target, **kwargs):
            destination.mkdir(parents=True)
            result = destination / source.name
            Image.new("RGB", (20, 20), "green").save(result)
            return result
        yield translate

    app = create_app(settings, provider)
    with TestClient(app) as client:
        database = app.state.batch_service.db
        for user, email in ((owner, "one@example.test"), (other, "two@example.test")):
            database.add_member(user, email, 1, 50)
        image = BytesIO()
        Image.new("RGB", (20, 20), "red").save(image, format="PNG")
        valid = ("files", ("valid.png", image.getvalue(), "image/png"))
        invalid = ("files", ("invalid.png", b"invalid image", "image/png"))
        endpoint = "/batches/upload"
        assert client.post(endpoint, files=[valid]).status_code == 401
        assert client.post(endpoint, headers=bearer(owner), files=[valid, invalid]).status_code == 422
        assert not settings.input_directory(owner).exists()
        assert not database.list_batches(10, owner=owner)

        assert client.post(endpoint, headers=bearer(owner), files=[valid, valid]).status_code == 429
        assert list(settings.input_directory(owner).iterdir()) == []
        assert not database.list_batches(10, owner=owner)
        assert not list((settings.state_dir / ".incoming" / owner).iterdir())

        start = client.post(endpoint, headers=bearer(owner), files=[valid])
        assert start.status_code == 202
        assert client.get("/inputs", headers=bearer(other)).json()["files"] == []
        assert client.get(start.json()["links"]["status"], headers=bearer(other)).status_code == 404


def test_multipart_size_limit_reads_chunked_body(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.main.MAX_UPLOAD_BYTES", 4096)
    boundary = "test-file"
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    started = f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"large.png\"\r\n\r\n"

    def chunks():
        yield started.encode()
        for _ in range(18):
            yield b"x" * 65536
        yield f"\r\n--{boundary}--\r\n".encode()

    with TestClient(create_app(Settings(data_dir=tmp_path))) as client:
        oversized = client.post("/batches/upload", headers=headers, content=chunks())
        assert oversized.request.headers.get("Content-Length") is None
        assert oversized.status_code == 413
        assert client.get("/inputs").json()["files"] == []


def test_truncated_multipart_does_not_queue_partial_batch(tmp_path):
    image = BytesIO()
    Image.new("RGB", (20, 20), "red").save(image, format="PNG")
    headers = {"Content-Type": "multipart/form-data; boundary=test-file"}
    part = b'--test-file\r\nContent-Disposition: form-data; name="files"; filename="image.png"\r\n\r\n'
    truncated = part + image.getvalue() + b"\r\n" + part + b"unfinished"

    with TestClient(create_app(Settings(data_dir=tmp_path))) as client:
        assert client.post("/batches/upload", headers=headers, content=truncated).status_code == 422
        assert client.get("/inputs").json()["files"] == []
        assert client.get("/batches").json() == []


def test_backup_restores_private_archive_and_existing_request(tmp_path, monkeypatch):
    url = "https://project.supabase.co"
    bearer = credentials(monkeypatch, url + "/auth/v1")
    owner, other = str(uuid4()), str(uuid4())
    current = Settings(data_dir=tmp_path / "source" / "data", auth_mode="supabase", supabase_url=url)
    restored = Settings(data_dir=tmp_path / "restored" / "data", auth_mode="supabase", supabase_url=url)
    first, second = bearer(owner), bearer(other)
    request = {"files": ["original.png"], "request_key": "restore-check"}
    calls = []

    @asynccontextmanager
    async def provider(_settings):
        async def translate(source, destination, target, **kwargs):
            calls.append(source.name)
            destination.mkdir(parents=True)
            result = destination / "original.png"
            Image.new("RGB", (20, 20), "green").save(result)
            return result
        yield translate

    app = create_app(current, provider)
    with TestClient(app) as client:
        db = app.state.batch_service.db
        db.add_member(owner, "owner@example.test", 1, 50)
        db.add_member(other, "other@example.test", 1, 50)
        folder = current.input_directory(owner)
        folder.mkdir(parents=True)
        Image.new("RGB", (20, 20), "red").save(folder / "original.png")
        started = client.post("/batches", headers=first, json=request)
        assert started.status_code == 202
        batch = started.json()["id"]
        archive = f"/batches/{batch}/png-zip"
        deadline = monotonic() + 12
        while client.get(f"/batches/{batch}/progress", headers=first).json()["poll"]:
            assert monotonic() < deadline
            sleep(0.05)
        download = client.get(archive, headers=first)
        assert download.status_code == 200
        original_archive = download.content

    copytree(current.data_dir, restored.data_dir)
    copytree(current.state_dir, restored.state_dir,
             ignore=lambda _, names: {name for name in names if name.startswith("translator.db") or name == ".worker.lock"})
    with closing(connect(current.state_dir / "translator.db")) as source, closing(connect(restored.state_dir / "translator.db")) as target:
        source.backup(target)

    with TestClient(create_app(restored, provider)) as client:
        assert client.get(archive, headers=second).status_code == 404
        assert client.get(archive, headers=first).content == original_archive
        assert client.post("/batches", headers=first, json=request).json()["id"] == batch
        assert len(client.get("/batches", headers=first).json()) == 1
        assert calls == ["original.png"]
