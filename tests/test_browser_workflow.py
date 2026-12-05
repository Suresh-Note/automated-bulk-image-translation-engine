"""Exercise production Next.js through Playwright against local test services."""

import csv
from io import BytesIO, StringIO
import os
from pathlib import Path
import re
from socket import socket
import ssl
import subprocess
from time import monotonic, sleep
from uuid import uuid4
from zipfile import ZipFile

import httpx
from PIL import Image
from playwright.sync_api import expect, sync_playwright
import pytest

from tests.staging import running_stage


@pytest.fixture(scope="module")
def workspace():
    if os.getenv("IMAGE_TRANSLATE_RUN_BROWSER_TESTS") != "true":
        pytest.skip("Set IMAGE_TRANSLATE_RUN_BROWSER_TESTS=true after building the frontend")
    frontend = Path.cwd() / "frontend"
    assert (frontend / ".next" / "BUILD_ID").is_file(), "Build the frontend with npm before running browser tests"
    with running_stage(3) as (folder, stage, _):
        with socket() as listener:
            listener.bind(("127.0.0.1", 0))
            frontend_port = listener.getsockname()[1]
        url = f"http://127.0.0.1:{frontend_port}"
        env = dict(os.environ, APP_ORIGIN=url, AUTH_MODE="supabase", AUTH_SELF_REGISTRATION="false",
                   AUTH_REQUIRE_MFA="false", AUTH_GOOGLE_ENABLED="false",
                   SUPABASE_URL=stage["auth"], SUPABASE_PUBLISHABLE_KEY="sb_publishable_staging",
                   SUPABASE_SECRET_KEY="", NODE_EXTRA_CA_CERTS=stage["certificate"], DATA_DIR=stage["data_dir"],
                   BACKEND_URL=stage["backend"])
        log = folder / "frontend.log"
        command = ["node", "node_modules/next/dist/bin/next", "start", "--hostname", "127.0.0.1", "--port", str(frontend_port)]
        with log.open("w", encoding="utf-8") as output, subprocess.Popen(command, cwd=frontend, env=env, stdout=output, stderr=output) as server:
            try:
                deadline = monotonic() + 15
                with httpx.Client() as client:
                    while server.poll() is None and monotonic() < deadline:
                        try:
                            if client.get(url + "/api/health", timeout=0.5).status_code == 200:
                                break
                        except httpx.HTTPError:
                            pass
                        sleep(0.1)
                    else:
                        pytest.fail(log.read_text(encoding="utf-8", errors="replace")[-2500:])
                with sync_playwright() as playwright:
                    browser = playwright.firefox.launch(headless=True)
                    try:
                        yield url, stage, browser
                    finally:
                        browser.close()
            finally:
                server.terminate()


def sign_in(page, email, password):
    expect(page.get_by_role("heading", name="Welcome back")).to_be_visible()
    page.get_by_label("Email address").fill(email)
    page.get_by_label("Password", exact=True).fill(password)
    with page.expect_response(lambda response: response.url.endswith("/api/auth/sign-in")) as attempt:
        page.get_by_role("button", name="Sign in", exact=True).click()
    return attempt.value.status


def test_member_translates_downloads_and_reopens_history(workspace, tmp_path):
    url, stage, browser = workspace
    page = browser.new_page(viewport={"width": 390, "height": 844}, accept_downloads=True)
    try:
        page.goto(url)
        email = stage["users"][0]["email"]
        assert sign_in(page, email, "Incorrect-fixture-password") == 401
        expect(page.get_by_role("alert").filter(has_text="Sign-in failed")).to_be_visible()
        assert sign_in(page, email, stage["password"]) == 200
        expect(page.get_by_role("button", name="Choose images")).to_be_enabled()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.get_by_role("combobox", name="Source language").click()
        page.get_by_role("option", name="German").click()
        image = BytesIO()
        Image.new("RGB", (24, 24), "red").save(image, format="PNG")
        with page.expect_file_chooser() as chooser:
            page.get_by_role("button", name="Choose images").click()
        chooser.value.set_files({"name": "browser-ad.png", "mimeType": "image/png", "buffer": image.getvalue()})
        with page.expect_response(lambda result: result.url.endswith("/api/translate") and result.request.method == "POST") as submitted:
            page.get_by_role("button", name="Translate Images").click()
        assert submitted.value.status == 202
        batch = submitted.value.json()
        assert batch["queue"]["state"] in {"waiting", "processing"}
        assert (batch["source_language"], batch["target_language"]) == ("de", "en")
        expect(page.get_by_role("progressbar")).to_have_attribute("aria-valuenow", "100", timeout=15000)
        expect(page.get_by_role("heading", name="Results")).to_be_visible()
        page.get_by_role("button", name="Review browser-ad.png").click()
        expect(page.get_by_role("dialog", name="browser-ad.png")).to_be_visible()
        page.keyboard.press("Escape")
        with page.expect_download() as single:
            page.get_by_role("button", name="Download browser-ad.png as PNG").click()
        with Image.open(single.value.path()) as translated:
            assert translated.getpixel((0, 0)) == (0, 128, 0)
        with page.expect_download() as bulk:
            page.get_by_role("button", name="Download all PNGs").click()
        with ZipFile(bulk.value.path()) as archive:
            assert archive.namelist() == ["browser-ad.png"]
            assert archive.testzip() is None
        report = page.request.get(f"{url}/api/translate/{batch['id']}/report")
        assert report.ok
        assert "browser-ad.png" in report.text()
        assert any("needs_review" in row for row in csv.reader(StringIO(report.text())))
        page.get_by_role("button", name="Review browser-ad.png").click()
        page.get_by_role("button", name="Compare original").click()
        page.get_by_label("Review zoom").select_option("2")
        expect(page.get_by_role("img", name="Original browser-ad.png")).to_be_visible()
        expect(page.get_by_role("img", name="Translation browser-ad.png")).to_be_visible()
        page.get_by_role("dialog").focus()
        page.keyboard.press("a")
        expect(page.get_by_text("0 ready for review · 1 approved")).to_be_visible()
        with page.expect_download() as approved:
            page.get_by_role("button", name="Download approved PNGs").click()
        with ZipFile(approved.value.path()) as archive:
            assert archive.namelist() == ["browser-ad.png"]
        page.reload()
        expect(page.get_by_text("0 ready for review · 1 approved")).to_be_visible()
        page.get_by_role("button", name="Translation history").click()
        expect(page.get_by_role("dialog", name="Translation history").get_by_text("browser-ad.png")).to_be_visible()
        page.get_by_role("button", name="Close history").click()
        folder = tmp_path / "resume"
        folder.mkdir()
        (folder / "previous.png").write_bytes(image.getvalue())
        Image.new("RGB", (24, 24), "blue").save(folder / "missing.png")
        page.get_by_label("Resume image folder").set_input_files(folder)
        selected = page.get_by_label("Selected images")
        expect(selected).to_contain_text("missing.png")
        expect(selected).not_to_contain_text("previous.png")
        expect(page.get_by_text("1 previously submitted image")).to_be_visible()
        page.get_by_role("button", name="Clear selection").click()
        page.reload()
        expect(page.get_by_role("button", name="Remove translation of browser-ad.png")).to_be_visible()
        remove = page.get_by_role("button", name="Remove translation of browser-ad.png")
        page.once("dialog", lambda dialog: dialog.dismiss())
        remove.click()
        expect(remove).to_be_visible()
        page.once("dialog", lambda dialog: dialog.accept())
        remove.click()
        expect(remove).to_have_count(0)
        latest = page.request.get(url + "/api/translate/latest").json()["batch"]
        assert latest["images"][0]["status"] == "removed"
        assert page.request.get(f"{url}/api/translate/{batch['id']}/archive").status == 409
        assert page.request.get(f"{url}/api/translate/{batch['id']}/image/1").status == 404
        assert page.request.get(url + "/api/admin").status == 403
        page.get_by_role("button", name="Sign out").click()
        expect(page.get_by_role("heading", name="Welcome back")).to_be_visible()
        assert page.request.get(url + "/api/translate/latest").status == 401
    finally:
        page.context.close()


def test_review_inbox_notes_usage_and_saved_pair(workspace):
    url, stage, browser = workspace
    page = browser.new_page()
    try:
        page.goto(url)
        assert sign_in(page, stage["users"][2]["email"], stage["password"]) == 200
        page.get_by_role("button", name="Language presets").click()
        page.get_by_role("button", name="Save current language pair").click()
        pair = page.get_by_role("button", name="Detect language → English", exact=True)
        expect(pair).to_be_visible()
        page.get_by_role("combobox", name="Target language").click()
        page.get_by_role("option", name="French").click()
        pair.click()
        expect(page.get_by_role("combobox", name="Target language")).to_have_text("English")
        page.get_by_role("button", name="Remove Detect language → English").click()
        expect(pair).to_have_count(0)
        image = BytesIO()
        Image.new("RGB", (24, 24), "red").save(image, format="PNG")
        page.get_by_label("Image files").set_input_files({"name": "poster.png", "mimeType": "image/png", "buffer": image.getvalue()})
        with page.expect_response(lambda r: r.url.endswith("/api/translate") and r.request.method == "POST") as submission:
            page.get_by_role("button", name="Translate Images").click()
        batch_id = submission.value.json()["id"]
        expect(page.get_by_role("heading", name="Results")).to_be_visible(timeout=15000)
        page.get_by_role("button", name="Review inbox").click()
        page.get_by_role("region", name="Images awaiting review").get_by_role("button", name=re.compile("poster.png")).click()
        dialog = page.get_by_role("dialog", name="poster.png")
        note = "Wrong language, please retry"
        dialog.get_by_label("Rejection note").press_sequentially(note)
        dialog.get_by_role("button", name="Reject", exact=True).click()
        expect(page.get_by_text("No images awaiting review.")).to_be_visible()
        report = page.request.get(f"{url}/api/translate/{batch_id}/report")
        assert list(csv.DictReader(StringIO(report.text())))[0]["review_note"] == note
        page.get_by_role("button", name="Monthly usage").click()
        expect(page.get_by_text("1 of 3,000 images submitted toward the monthly target")).to_be_visible()
        assert page.request.get(url + "/api/translate/monthly-usage").json()["failed"] == 1
    finally:
        page.context.close()


def test_admin_browser_dashboard_and_password_recovery(workspace):
    url, stage, browser = workspace
    admin = browser.new_page()
    recovery = browser.new_page()
    try:
        admin.goto(url + "/admin")
        assert sign_in(admin, stage["admin"]["email"], stage["password"]) == 200
        expect(admin.get_by_role("heading", name="Admin Dashboard")).to_be_visible()
        expect(admin.get_by_role("heading", name="Member management")).to_be_visible()
        recovery.goto(url)
        email = stage["users"][1]["email"]
        recovery.get_by_role("button", name="Forgot password?").click()
        recovery.get_by_label("Email address").fill(email)
        recovery.get_by_role("button", name="Send reset link").click()
        expect(recovery.get_by_text(re.compile("check your email for a reset link", re.I))).to_be_visible()
        trust = ssl.create_default_context(cafile=stage["certificate"])
        with httpx.Client(verify=trust) as client:
            code = client.get(stage["auth"] + "/fixture/recover", params={"email": email}).json()["code"]
        assert code
        callback = url + "/api/auth/callback?code=" + code
        fresh = browser.new_page()
        try:
            fresh.goto(callback)
            expect(fresh.get_by_role("heading", name="Welcome back")).to_be_visible()
            expect(fresh.get_by_role("alert").filter(has_text="open it in the same browser")).to_be_visible()
        finally:
            fresh.context.close()
        recovery.goto(callback)
        expect(recovery.get_by_label("New password", exact=True)).to_be_visible()
        new_password = "New-synthetic-" + uuid4().hex
        recovery.get_by_label("New password", exact=True).fill(new_password)
        recovery.get_by_role("button", name="Save new password").click()
        expect(recovery.get_by_text(re.compile("password updated", re.I))).to_be_visible()
        assert sign_in(recovery, email, stage["password"]) == 401
        assert sign_in(recovery, email, new_password) == 200
        expect(recovery.get_by_role("button", name="Choose images")).to_be_enabled()
    finally:
        recovery.context.close()
        admin.context.close()
