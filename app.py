#!/usr/bin/env python3
"""Calendário anual self-hosted.

Um único processo Python (somente biblioteca padrão) serve o frontend,
a API JSON e persiste os eventos em SQLite. Sem dependências externas.

Variáveis de ambiente:
    HOST           Endereço de escuta (padrão: 0.0.0.0)
    PORT           Porta HTTP (padrão: 8080)
    DB_PATH        Caminho do arquivo SQLite (padrão: ./calendario.db)
    AUTH_USER      Usuário da autenticação básica (opcional)
    AUTH_PASSWORD  Senha da autenticação básica (opcional)

A autenticação só é ativada quando AUTH_USER e AUTH_PASSWORD estão
definidas. Sem elas, o calendário fica aberto — adequado apenas para
uso local/rede confiável.
"""

import base64
import calendar as calendar_module
import hmac
import json
import os
import re
import sqlite3
import sys
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

BASE_DIR = Path(__file__).resolve().parent
INDEX_HTML = BASE_DIR / "static" / "index.html"

HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8080"))
DB_PATH = os.environ.get("DB_PATH", str(BASE_DIR / "calendario.db"))
AUTH_USER = os.environ.get("AUTH_USER", "")
AUTH_PASSWORD = os.environ.get("AUTH_PASSWORD", "")
AUTH_ENABLED = bool(AUTH_USER and AUTH_PASSWORD)

RECURRENCES = {"none", "monthly", "yearly"}
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
MAX_RANGE_DAYS = 1830  # ~5 anos, teto para expansão de recorrências
MAX_BODY_BYTES = 64 * 1024


# --------------------------------------------------------------------------
# Banco de dados
# --------------------------------------------------------------------------

def connect() -> sqlite3.Connection:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS events (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                title       TEXT NOT NULL,
                start_date  TEXT NOT NULL,
                end_date    TEXT NOT NULL,
                category    TEXT NOT NULL DEFAULT 'geral',
                color       TEXT NOT NULL DEFAULT '#3b82f6',
                emoji       TEXT NOT NULL DEFAULT '',
                notes       TEXT NOT NULL DEFAULT '',
                recurrence  TEXT NOT NULL DEFAULT 'none'
                            CHECK (recurrence IN ('none', 'monthly', 'yearly')),
                created_at  TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )


def row_to_event(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "title": row["title"],
        "start_date": row["start_date"],
        "end_date": row["end_date"],
        "category": row["category"],
        "color": row["color"],
        "emoji": row["emoji"],
        "notes": row["notes"],
        "recurrence": row["recurrence"],
    }


# --------------------------------------------------------------------------
# Validação e recorrência
# --------------------------------------------------------------------------

class ValidationError(ValueError):
    pass


def parse_date(value, field: str) -> date:
    if not isinstance(value, str):
        raise ValidationError(f"{field} deve ser uma data no formato AAAA-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValidationError(f"{field} inválida: {value!r} (use AAAA-MM-DD)")


def validate_payload(data) -> dict:
    if not isinstance(data, dict):
        raise ValidationError("corpo deve ser um objeto JSON")

    title = str(data.get("title", "")).strip()
    if not title:
        raise ValidationError("title é obrigatório")
    if len(title) > 200:
        raise ValidationError("title deve ter no máximo 200 caracteres")

    start = parse_date(data.get("start_date"), "start_date")
    end_raw = data.get("end_date") or data.get("start_date")
    end = parse_date(end_raw, "end_date")
    if end < start:
        raise ValidationError("end_date não pode ser anterior a start_date")

    category = str(data.get("category", "geral")).strip() or "geral"
    if len(category) > 50:
        raise ValidationError("category deve ter no máximo 50 caracteres")

    color = str(data.get("color", "#3b82f6")).strip()
    if not COLOR_RE.match(color):
        raise ValidationError("color deve estar no formato #rrggbb")

    emoji = str(data.get("emoji", "")).strip()
    if len(emoji) > 16:
        raise ValidationError("emoji muito longo")

    notes = str(data.get("notes", ""))
    if len(notes) > 2000:
        raise ValidationError("notes deve ter no máximo 2000 caracteres")

    recurrence = str(data.get("recurrence", "none")).strip()
    if recurrence not in RECURRENCES:
        raise ValidationError("recurrence deve ser none, monthly ou yearly")

    return {
        "title": title,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "category": category,
        "color": color.lower(),
        "emoji": emoji,
        "notes": notes,
        "recurrence": recurrence,
    }


def expand_event(event: dict, range_start: date, range_end: date) -> list[dict]:
    """Expande um evento (possivelmente recorrente) em ocorrências no intervalo.

    - monthly: mesmo dia do mês; meses sem esse dia são pulados
      (ex.: dia 31 não ocorre em fevereiro).
    - yearly: mesmo mês/dia; 29/02 só ocorre em anos bissextos.
    A duração (end - start) é preservada em cada ocorrência.
    """
    start = date.fromisoformat(event["start_date"])
    end = date.fromisoformat(event["end_date"])
    duration = end - start
    recurrence = event["recurrence"]

    occurrence_starts: list[date] = []
    if recurrence == "none":
        occurrence_starts = [start]
    elif recurrence == "monthly":
        # Começa no mês do início ou um mês antes do intervalo (eventos
        # longos podem começar antes e terminar dentro do intervalo).
        cursor = max(start, range_start - duration - timedelta(days=31))
        year, month = cursor.year, cursor.month
        while date(year, month, 1) <= range_end:
            if start.day <= calendar_module.monthrange(year, month)[1]:
                candidate = date(year, month, start.day)
                if candidate >= start:
                    occurrence_starts.append(candidate)
            month += 1
            if month > 12:
                month = 1
                year += 1
    elif recurrence == "yearly":
        first_year = max(start.year, (range_start - duration).year - 1)
        for year in range(first_year, range_end.year + 1):
            try:
                candidate = date(year, start.month, start.day)
            except ValueError:  # 29/02 em ano não bissexto
                continue
            if candidate >= start:
                occurrence_starts.append(candidate)

    occurrences = []
    for occ_start in occurrence_starts:
        occ_end = occ_start + duration
        if occ_end < range_start or occ_start > range_end:
            continue
        occ = dict(event)
        occ["start_date"] = occ_start.isoformat()
        occ["end_date"] = occ_end.isoformat()
        occ["original_start_date"] = event["start_date"]
        occ["original_end_date"] = event["end_date"]
        occurrences.append(occ)
    return occurrences


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "CalendarioAnual/1.0"

    # -- utilidades --------------------------------------------------------
    def log_message(self, fmt, *args):  # log enxuto no stdout
        sys.stdout.write("%s - %s\n" % (self.address_string(), fmt % args))
        sys.stdout.flush()

    def send_json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, status, message):
        self.send_json({"error": message}, status=status)

    def read_json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            raise ValidationError("corpo muito grande")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ValidationError("JSON inválido")

    def check_auth(self) -> bool:
        if not AUTH_ENABLED:
            return True
        header = self.headers.get("Authorization", "")
        if header.startswith("Basic "):
            try:
                decoded = base64.b64decode(header[6:]).decode("utf-8")
                user, _, password = decoded.partition(":")
            except Exception:
                user = password = ""
            if hmac.compare_digest(user, AUTH_USER) and hmac.compare_digest(
                password, AUTH_PASSWORD
            ):
                return True
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Calendario"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    # -- rotas -------------------------------------------------------------
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        if path == "/health":
            return self.send_json({"status": "ok"})

        if not self.check_auth():
            return

        if path == "/":
            return self.serve_index()
        if path == "/api/events":
            return self.list_events(parse_qs(parsed.query))
        if path == "/api/categories":
            return self.list_categories()
        match = re.fullmatch(r"/api/events/(\d+)", path)
        if match:
            return self.get_event(int(match.group(1)))
        return self.send_error_json(404, "rota não encontrada")

    def do_POST(self):
        if not self.check_auth():
            return
        if urlparse(self.path).path.rstrip("/") == "/api/events":
            return self.create_event()
        return self.send_error_json(404, "rota não encontrada")

    def do_PUT(self):
        if not self.check_auth():
            return
        match = re.fullmatch(r"/api/events/(\d+)", urlparse(self.path).path.rstrip("/"))
        if match:
            return self.update_event(int(match.group(1)))
        return self.send_error_json(404, "rota não encontrada")

    def do_DELETE(self):
        if not self.check_auth():
            return
        match = re.fullmatch(r"/api/events/(\d+)", urlparse(self.path).path.rstrip("/"))
        if match:
            return self.delete_event(int(match.group(1)))
        return self.send_error_json(404, "rota não encontrada")

    # -- handlers ----------------------------------------------------------
    def serve_index(self):
        try:
            body = INDEX_HTML.read_bytes()
        except OSError:
            return self.send_error_json(500, "frontend não encontrado")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def list_events(self, query):
        today = date.today()
        try:
            range_start = parse_date(
                query.get("from", [date(today.year, 1, 1).isoformat()])[0], "from"
            )
            range_end = parse_date(
                query.get("to", [date(today.year + 1, 12, 31).isoformat()])[0], "to"
            )
        except ValidationError as exc:
            return self.send_error_json(400, str(exc))
        if range_end < range_start:
            return self.send_error_json(400, "to não pode ser anterior a from")
        if (range_end - range_start).days > MAX_RANGE_DAYS:
            return self.send_error_json(400, "intervalo máximo de 5 anos")

        with connect() as conn:
            rows = conn.execute("SELECT * FROM events ORDER BY start_date, id").fetchall()

        occurrences = []
        for row in rows:
            occurrences.extend(expand_event(row_to_event(row), range_start, range_end))
        occurrences.sort(key=lambda e: (e["start_date"], e["title"].lower()))
        return self.send_json({"events": occurrences})

    def list_categories(self):
        with connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT category FROM events ORDER BY category"
            ).fetchall()
        return self.send_json({"categories": [r["category"] for r in rows]})

    def get_event(self, event_id):
        with connect() as conn:
            row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        if row is None:
            return self.send_error_json(404, "evento não encontrado")
        return self.send_json(row_to_event(row))

    def create_event(self):
        try:
            data = validate_payload(self.read_json_body())
        except ValidationError as exc:
            return self.send_error_json(400, str(exc))
        with connect() as conn:
            cursor = conn.execute(
                """INSERT INTO events
                   (title, start_date, end_date, category, color, emoji, notes, recurrence)
                   VALUES (:title, :start_date, :end_date, :category, :color,
                           :emoji, :notes, :recurrence)""",
                data,
            )
            event_id = cursor.lastrowid
        return self.send_json({"id": event_id, **data}, status=201)

    def update_event(self, event_id):
        try:
            data = validate_payload(self.read_json_body())
        except ValidationError as exc:
            return self.send_error_json(400, str(exc))
        with connect() as conn:
            cursor = conn.execute(
                """UPDATE events SET title = :title, start_date = :start_date,
                       end_date = :end_date, category = :category, color = :color,
                       emoji = :emoji, notes = :notes, recurrence = :recurrence,
                       updated_at = datetime('now')
                   WHERE id = :id""",
                {**data, "id": event_id},
            )
            if cursor.rowcount == 0:
                return self.send_error_json(404, "evento não encontrado")
        return self.send_json({"id": event_id, **data})

    def delete_event(self, event_id):
        with connect() as conn:
            cursor = conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
            if cursor.rowcount == 0:
                return self.send_error_json(404, "evento não encontrado")
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()


def main():
    init_db()
    if AUTH_USER and not AUTH_PASSWORD or AUTH_PASSWORD and not AUTH_USER:
        print(
            "AVISO: defina AUTH_USER e AUTH_PASSWORD juntos para ativar a "
            "autenticação; rodando sem autenticação.",
            file=sys.stderr,
        )
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Calendário anual em http://{HOST}:{PORT} (banco: {DB_PATH})")
    print(f"Autenticação básica: {'ativada' if AUTH_ENABLED else 'desativada'}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
