"""Testes de integração: sobem o servidor real com banco temporário."""

import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Server:
    def __init__(self, db_path: str, extra_env: dict | None = None):
        self.port = free_port()
        env = {
            **os.environ,
            "HOST": "127.0.0.1",
            "PORT": str(self.port),
            "DB_PATH": db_path,
            "AUTH_USER": "",
            "AUTH_PASSWORD": "",
            **(extra_env or {}),
        }
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "app.py")],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.base = f"http://127.0.0.1:{self.port}"
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                self.request("GET", "/health")
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("servidor não subiu")

    def stop(self):
        self.proc.terminate()
        self.proc.wait(timeout=5)

    def request(self, method, path, payload=None, headers=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            self.base + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json", **(headers or {})},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                body = resp.read()
                return resp.status, json.loads(body) if body else None
        except urllib.error.HTTPError as exc:
            body = exc.read()
            return exc.code, json.loads(body) if body else None


class CalendarioTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "teste.db")
        self.server = Server(self.db)

    def tearDown(self):
        self.server.stop()
        self.tmp.cleanup()

    def test_health_e_frontend(self):
        status, body = self.server.request("GET", "/health")
        self.assertEqual((status, body), (200, {"status": "ok"}))
        with urllib.request.urlopen(self.server.base + "/", timeout=5) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn("Calendário anual", html)

    def test_crud(self):
        status, created = self.server.request("POST", "/api/events", {
            "title": "Exemplo", "start_date": "2027-03-10", "end_date": "2027-03-12",
            "category": "teste", "color": "#16a34a", "emoji": "📌",
        })
        self.assertEqual(status, 201)
        event_id = created["id"]

        status, fetched = self.server.request("GET", f"/api/events/{event_id}")
        self.assertEqual(status, 200)
        self.assertEqual(fetched["title"], "Exemplo")

        status, updated = self.server.request("PUT", f"/api/events/{event_id}", {
            "title": "Exemplo editado", "start_date": "2027-03-11",
        })
        self.assertEqual(status, 200)
        self.assertEqual(updated["title"], "Exemplo editado")
        self.assertEqual(updated["end_date"], "2027-03-11")

        status, listing = self.server.request(
            "GET", "/api/events?from=2027-03-01&to=2027-03-31")
        self.assertEqual(status, 200)
        self.assertEqual(len(listing["events"]), 1)

        status, _ = self.server.request("DELETE", f"/api/events/{event_id}")
        self.assertEqual(status, 204)
        status, _ = self.server.request("GET", f"/api/events/{event_id}")
        self.assertEqual(status, 404)

    def test_recorrencia_mensal_e_anual(self):
        self.server.request("POST", "/api/events", {
            "title": "Mensal dia 31", "start_date": "2027-01-31",
            "recurrence": "monthly",
        })
        self.server.request("POST", "/api/events", {
            "title": "Anual 29/02", "start_date": "2028-02-29",
            "recurrence": "yearly",
        })
        _, listing = self.server.request(
            "GET", "/api/events?from=2027-01-01&to=2027-12-31")
        monthly = [e["start_date"] for e in listing["events"]
                   if e["title"] == "Mensal dia 31"]
        # Fevereiro, abril, junho, setembro e novembro não têm dia 31.
        self.assertEqual(monthly, [
            "2027-01-31", "2027-03-31", "2027-05-31", "2027-07-31",
            "2027-08-31", "2027-10-31", "2027-12-31",
        ])
        _, listing = self.server.request(
            "GET", "/api/events?from=2028-01-01&to=2032-12-31")
        yearly = [e["start_date"] for e in listing["events"]
                  if e["title"] == "Anual 29/02"]
        self.assertEqual(yearly, ["2028-02-29", "2032-02-29"])

    def test_validacao(self):
        for payload in (
            {"start_date": "2027-01-01"},                                   # sem título
            {"title": "x", "start_date": "01/01/2027"},                     # data inválida
            {"title": "x", "start_date": "2027-01-10", "end_date": "2027-01-01"},
            {"title": "x", "start_date": "2027-01-01", "color": "verde"},
            {"title": "x", "start_date": "2027-01-01", "recurrence": "semanal"},
        ):
            status, _ = self.server.request("POST", "/api/events", payload)
            self.assertEqual(status, 400, payload)

    def test_persistencia_apos_reiniciar(self):
        self.server.request("POST", "/api/events", {
            "title": "Persistente", "start_date": "2027-06-15",
        })
        self.server.stop()
        self.server = Server(self.db)
        _, listing = self.server.request(
            "GET", "/api/events?from=2027-06-01&to=2027-06-30")
        self.assertEqual([e["title"] for e in listing["events"]], ["Persistente"])

    def test_autenticacao_opcional(self):
        self.server.stop()
        self.server = Server(self.db, {
            "AUTH_USER": "usuario-teste", "AUTH_PASSWORD": "senha-teste",
        })
        status, _ = self.server.request("GET", "/api/events")
        self.assertEqual(status, 401)
        # /health continua aberto para o healthcheck do Docker.
        status, _ = self.server.request("GET", "/health")
        self.assertEqual(status, 200)
        token = base64.b64encode(b"usuario-teste:senha-teste").decode()
        status, _ = self.server.request(
            "GET", "/api/events", headers={"Authorization": f"Basic {token}"})
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
