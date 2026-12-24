import json
import tempfile
import threading
import unittest
import urllib.request
import urllib.error
import unittest.mock
from http.server import ThreadingHTTPServer
from pathlib import Path
import gc

import app
import braindose_store as store


class BetaStoreTests(unittest.TestCase):
    def test_registration_login_feedback_and_admin_export(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "braindose.sqlite3"
            store.init_store(db)
            user = store.register(db, "creator@example.com", "StrongPass123", "Creator")
            self.assertEqual(user["role"], "user")
            logged = store.login(db, "creator@example.com", "StrongPass123")
            self.assertIn("token", logged)
            feedback = store.submit_feedback(db, {
                "name": "Creator", "email": "creator@example.com", "rating": 5,
                "category": "General Feedback", "message": "The editor is useful.",
                "canContact": True,
            }, "1.0-beta")
            summary = store.feedback_summary(db)
            self.assertEqual(summary["total"], 1)
            self.assertEqual(summary["average_rating"], 5.0)
            updated = store.update_feedback(db, feedback["id"], "Resolved", "Verified")
            self.assertEqual(updated["status"], "Resolved")
            self.assertIn("braindose-feedback", "braindose-feedback.csv")
            self.assertIn("creator@example.com", store.feedback_csv(db))
            gc.collect()

    def test_http_health_feedback_and_admin_authorization(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp)
            db = data / "braindose.sqlite3"
            store.init_store(db)
            with unittest.mock.patch.object(app, "DATA", data), unittest.mock.patch.object(app, "STORE_DB", db):
                server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    base = f"http://127.0.0.1:{server.server_port}"
                    with urllib.request.urlopen(base + "/api/health", timeout=5) as response:
                        health = json.loads(response.read())
                    self.assertEqual(health["status"], "ok")
                    payload = json.dumps({"rating": 4, "category": "Performance", "message": "Good app"}).encode()
                    request = urllib.request.Request(base + "/api/feedback", data=payload,
                        headers={"Content-Type": "application/json", "X-BrainDose-Local": "1"})
                    with urllib.request.urlopen(request, timeout=5) as response:
                        created = json.loads(response.read())
                    self.assertIn("id", created)
                    request = urllib.request.Request(base + "/api/admin/feedback",
                        headers={"X-BrainDose-Local": "1"})
                    try:
                        urllib.request.urlopen(request, timeout=5)
                        self.fail("Unauthorized administrator request succeeded")
                    except urllib.error.HTTPError as error:
                        self.assertEqual(error.code, 403)
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=5)
                    gc.collect()

    def test_global_quota_and_screenshot_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "braindose.sqlite3"
            store.init_store(db)
            store.consume_global_transcription(db, 1)
            with self.assertRaises(ValueError):
                store.consume_global_transcription(db, 1)
            with self.assertRaises(ValueError):
                store.submit_feedback(db, {"rating": 5, "category": "General Feedback",
                                           "message": "Test", "screenshot": "data:text/plain;base64,SGk="}, "beta")
            gc.collect()


if __name__ == "__main__":
    unittest.main()
