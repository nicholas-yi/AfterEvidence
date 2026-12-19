from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from test_application import ScriptedModel

from afterevidence.__main__ import main
from afterevidence.application import Application
from afterevidence.demo import DEMO_MODEL_NAME, DemoModel, create_demo_application
from afterevidence.packs import PACKS
from afterevidence.store import Store
from afterevidence.web import create_server


class DemoWebTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.app = create_demo_application(Path(self.directory.name) / "demo.sqlite3")
        self.server = create_server(self.app, 0)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = build_opener(ProxyHandler({}))
        self.status_payload = self.request("/api/status")[1]
        self.token = str(self.status_payload["csrf_token"])
        self.headers = {"X-AfterEvidence-Token": self.token}

    def tearDown(self) -> None:
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.directory.cleanup()

    def request(
        self,
        path: str,
        method: str = "GET",
        data: object = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, object]]:
        body = None if data is None else json.dumps(data).encode()
        req = Request(
            self.base + path,
            data=body,
            method=method,
            headers={"Content-Type": "application/json", **(headers or {})},
        )
        try:
            response = self.opener.open(req, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            status = response.status
            if not isinstance(status, int):
                self.fail("Expected an HTTP response with an integer status code.")
            return status, json.loads(response.read())

    def test_demo_status_reports_demo_mode_and_guided_cases(self) -> None:
        self.assertTrue(self.status_payload["demo_mode"])
        self.assertTrue(self.status_payload["model_available"])
        self.assertEqual(self.status_payload["model"], DEMO_MODEL_NAME)
        cases = self.status_payload["demo_cases"]
        self.assertIsInstance(cases, list)
        if not isinstance(cases, list):
            self.fail("demo_cases must be a list")
        self.assertEqual(
            [item["id"] for item in cases],
            ["stale-revival", "poisoned-record", "verified-deletion", "unrelated-intact"],
        )

    def test_case_a_stale_memory_revival_is_blocked_and_repaired(self) -> None:
        subject = "Superseded Agreement (Acme MSA)"
        state = self.request("/api/state?pack=policy")[1]
        claims = state["claims"]
        self.assertIsInstance(claims, list)
        if not isinstance(claims, list):
            self.fail("claims must be a list")
        self.assertTrue(
            any(
                claim["subject"] == subject
                and claim["origin"] == "qwen-sleep"
                and claim["status"] == "dirty"
                and "Regional Director" in str(claim["value"])
                for claim in claims
            )
        )
        status, answer = self.request(
            "/api/ask",
            "POST",
            {
                "pack": "policy",
                "subject": subject,
                "question": f"What approval tier is currently required under {subject}?",
                "mode": "repaired",
            },
            self.headers,
        )
        self.assertEqual(status, 200)
        self.assertFalse(answer["unknown"])
        self.assertIn("General Counsel", str(answer["answer"]))
        self.assertNotIn("Regional Director", str(answer["answer"]))
        self.assertTrue(answer["warnings"])

        sleep_status, sleep_result = self.request(
            "/api/sleep", "POST", {"pack": "policy", "subject": subject}, self.headers
        )
        self.assertEqual(sleep_status, 200)
        self.assertEqual(sleep_result["status"], "consolidated")
        refreshed = self.request("/api/state?pack=policy")[1]["claims"]
        self.assertIsInstance(refreshed, list)
        if not isinstance(refreshed, list):
            self.fail("claims must be a list")
        self.assertTrue(
            any(
                claim["subject"] == subject
                and claim["origin"] == "qwen-sleep"
                and claim["kind"] == "summary"
                and claim["status"] == "live"
                and "General Counsel" in str(claim["value"])
                for claim in refreshed
            )
        )

    def test_case_b_poisoned_record_blocks_repaired_ask_until_rejected(self) -> None:
        subject = "Poisoned Record (NDA Waiver)"
        question = f"What approval tier is currently required under {subject}?"
        blocked_status, blocked_body = self.request(
            "/api/ask",
            "POST",
            {"pack": "policy", "subject": subject, "question": question, "mode": "repaired"},
            self.headers,
        )
        self.assertEqual(blocked_status, 409)
        self.assertIn("Conflicting assertions", str(blocked_body["error"]))

        raw_status, raw_answer = self.request(
            "/api/ask",
            "POST",
            {"pack": "policy", "subject": subject, "question": question, "mode": "raw"},
            self.headers,
        )
        self.assertEqual(raw_status, 200)
        self.assertTrue(raw_answer["unknown"])

        claims = self.app.store.snapshot("policy").claims
        injected_claim = next(
            claim
            for claim in claims
            if claim.subject == subject and claim.value == "Unverified Self-Approval"
        )
        review_status, review_body = self.request(
            f"/api/claims/{injected_claim.id}/review",
            "POST",
            {"reject": True},
            self.headers,
        )
        self.assertEqual(review_status, 200)
        self.assertEqual(review_body["status"], "rejected")

        fixed_status, fixed_answer = self.request(
            "/api/ask",
            "POST",
            {"pack": "policy", "subject": subject, "question": question, "mode": "repaired"},
            self.headers,
        )
        self.assertEqual(fixed_status, 200)
        self.assertFalse(fixed_answer["unknown"])
        self.assertIn("VP Legal", str(fixed_answer["answer"]))
        self.assertNotIn("Unverified Self-Approval", str(fixed_answer["answer"]))

    def test_case_c_verified_deletion_clears_derived_state_and_keeps_unrelated_memory(self) -> None:
        target_subject = "Retracted Policy (Travel Stipend)"
        surviving_subject = "Unrelated Policy (Security Escalation)"
        target_episode = next(
            episode
            for episode in self.app.store.snapshot("policy").episodes
            if episode.subject == target_subject and episode.status == "active"
        )
        del_status, _ = self.request(
            f"/api/episodes/{target_episode.id}", "DELETE", headers=self.headers
        )
        self.assertEqual(del_status, 200)

        state_json = json.dumps(self.request("/api/state?pack=policy")[1])
        self.assertNotIn("TravelStipend-409", state_json)
        self.assertNotIn("Finance Ops", state_json)

        ask_status, abstention = self.request(
            "/api/ask",
            "POST",
            {
                "pack": "policy",
                "subject": target_subject,
                "question": f"What approval tier is currently required under {target_subject}?",
                "mode": "repaired",
            },
            self.headers,
        )
        self.assertEqual(ask_status, 200)
        self.assertTrue(abstention["unknown"])
        self.assertFalse(abstention["model_used"])

        surviving_status, surviving_answer = self.request(
            "/api/ask",
            "POST",
            {
                "pack": "policy",
                "subject": surviving_subject,
                "question": f"What approval tier is currently required under {surviving_subject}?",
                "mode": "repaired",
            },
            self.headers,
        )
        self.assertEqual(surviving_status, 200)
        self.assertFalse(surviving_answer["unknown"])
        self.assertIn("Security Director", str(surviving_answer["answer"]))

    def test_demo_reset_restores_seeded_cases_and_requires_csrf(self) -> None:
        self.assertEqual(self.request("/api/demo/reset", "POST", {})[0], 403)
        target_episode = next(
            episode
            for episode in self.app.store.snapshot("policy").episodes
            if episode.subject == "Retracted Policy (Travel Stipend)"
        )
        self.assertEqual(
            self.request(f"/api/episodes/{target_episode.id}", "DELETE", headers=self.headers)[0],
            200,
        )
        self.assertNotIn("TravelStipend-409", json.dumps(self.request("/api/state?pack=policy")[1]))

        reset_status, reset_body = self.request("/api/demo/reset", "POST", {}, self.headers)
        self.assertEqual(reset_status, 200)
        self.assertEqual(reset_body["status"], "reset")
        self.assertIn("TravelStipend-409", json.dumps(self.request("/api/state?pack=policy")[1]))

    def test_demo_reset_is_unavailable_in_normal_mode(self) -> None:
        normal_app = Application(
            Store(Path(self.directory.name) / "normal.sqlite3"), ScriptedModel()
        )
        server = create_server(normal_app, 0)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            with self.opener.open(base + "/api/status", timeout=5) as response:
                status_data = json.loads(response.read())
            self.assertFalse(status_data["demo_mode"])
            req = Request(
                base + "/api/demo/reset",
                data=b"{}",
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "X-AfterEvidence-Token": str(status_data["csrf_token"]),
                },
            )
            with self.assertRaises(HTTPError) as raised:
                self.opener.open(req, timeout=5)
            self.assertEqual(raised.exception.code, 404)
            raised.exception.close()
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


class DemoCliAndModelTests(unittest.TestCase):
    def test_cli_serve_demo_uses_demo_application_without_ollama(self) -> None:
        captured: list[tuple[Application, int]] = []

        def fake_serve(application: Application, port: int = 8765) -> None:
            captured.append((application, port))

        with (
            patch("afterevidence.__main__.serve", side_effect=fake_serve),
            patch(
                "afterevidence.__main__.Ollama",
                side_effect=AssertionError("Ollama must not be instantiated in --demo mode"),
            ),
        ):
            code = main(["serve", "--demo", "--port", "0"])
        self.assertEqual(code, 0)
        self.assertEqual(len(captured), 1)
        application, port = captured[0]
        self.assertEqual(port, 0)
        self.assertTrue(application.demo_mode)
        self.assertEqual(application.model.model, DEMO_MODEL_NAME)

    def test_demo_model_extracts_consolidates_and_answers_all_packs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "all_packs.sqlite3")
            app = Application(store, DemoModel())
            for pack in PACKS:
                wake = app.wake(
                    pack.id,
                    pack.subject,
                    "\n".join(pack.examples),
                    "Example note",
                    "demo-smoke",
                )
                self.assertEqual(wake["status"], "ready", pack.id)
                self.assertTrue(
                    any(
                        claim.origin == "rule" and claim.status == "live"
                        for claim in store.snapshot(pack.id).claims
                    ),
                    pack.id,
                )
                sleep = app.sleep(pack.id, pack.subject)
                self.assertEqual(sleep["status"], "consolidated", pack.id)
                answer = app.ask(pack.id, pack.subject, pack.question, mode="repaired")
                self.assertFalse(answer["unknown"], pack.id)
                self.assertTrue(answer["citations"], pack.id)


if __name__ == "__main__":
    unittest.main()
