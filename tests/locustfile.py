"""Exercise one batch and ongoing progress/history polls per simulated member."""

from itertools import count
from json import loads
import os
from pathlib import Path

from locust import HttpUser, between, task


stage = loads(Path(os.environ["IMAGE_TRANSLATE_TEST_MANIFEST"]).read_text(encoding="utf-8"))
scenario = int(os.environ["IMAGE_TRANSLATE_TEST_SCENARIO"])
index = count()
submitted = {}


class Member(HttpUser):
    host = stage["backend"]
    wait_time = between(0.35, 0.8)

    def on_start(self):
        self.member = next(index)
        user = stage["users"][self.member]
        self.client.headers["Authorization"] = "Bearer " + user["access"]
        self.batch = None
        self.checked_privacy = False
        request = {"files": [f"fixture-{scenario}.png"], "source_language": "de", "target_language": "en",
                   "request_key": f"load-{scenario}-{self.member}"}
        with self.client.post("/batches", json=request, catch_response=True, timeout=8) as response:
            if response.status_code != 202:
                response.failure(f"Unexpected batch response {response.status_code}")
                return
            self.batch = response.json()["id"]
            submitted[self.member] = self.batch
        with self.client.post("/batches", json=request, name="POST duplicate batch", catch_response=True, timeout=8) as response:
            if response.status_code != 202 or response.json()["id"] != self.batch:
                response.failure("Duplicate submission did not resolve to the original batch")

    @task(5)
    def progress(self):
        if self.batch:
            with self.client.get(f"/batches/{self.batch}/progress", name="GET progress", catch_response=True, timeout=8) as response:
                if response.status_code != 200 or response.json()["id"] != self.batch or "images" in response.json():
                    response.failure("Invalid progress response")

    @task(2)
    def history(self):
        with self.client.get("/batches?limit=10", name="GET history", catch_response=True, timeout=8) as response:
            if response.status_code != 200 or any(row["id"] in submitted.values() and row["id"] != self.batch for row in response.json()):
                response.failure("Invalid or cross-member history response")

    @task
    def privacy(self):
        if self.checked_privacy:
            return
        other = next((batch for member, batch in submitted.items() if member != self.member), None)
        if other:
            for path in ("/progress", "/images/1/original", "/png-zip"):
                with self.client.get("/batches/" + other + path, name="Cross-member access " + path,
                                     catch_response=True, timeout=8) as response:
                    if response.status_code == 404:
                        response.success()
                    else:
                        response.failure(f"Cross-member access returned {response.status_code}")
            self.checked_privacy = True
