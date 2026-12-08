"""Zero-dependency dual-stack HTTP & JSON API server for InfraFix."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import socket
import threading
import urllib.request
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from qr_svg import render_qr_svg

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
TICKETS_FILE = DATA_DIR / "tickets.json"
SETTINGS_FILE = DATA_DIR / "settings.json"
PORT = int(os.environ.get("PORT", "3000"))

DATA_LOCK = threading.Lock()

CATEGORY_ASSIGNEES = {
    "Electrical": "Ramesh K. (Electrical Lead)",
    "Plumbing": "Suresh M. (Plumbing & Water)",
    "Structural": "Kiran P. (Civil & Furniture)",
    "ICT": "Anitha R. (ICT & Lab Support)",
}

CATEGORY_BASE_COST = {
    "Electrical": 750,
    "Plumbing": 1100,
    "Structural": 650,
    "ICT": 1500,
}

STOPWORDS = {
    "the", "and", "for", "with", "near", "from", "into", "that", "this",
    "broken", "issue", "fault", "problem", "room", "block", "lab",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_tickets() -> list[dict]:
    now = datetime.now(timezone.utc)
    return [
        {
            "id": "TK-101",
            "room": "BLOCK-B / LAB-2",
            "category": "Electrical",
            "title": "Exposed Live Switchboard Wire Near Front Desks",
            "safety": 9,
            "students": 60,
            "reports": 5,
            "createdAt": datetime.fromtimestamp(
                now.timestamp() - 2 * 86400, tz=timezone.utc
            ).isoformat(),
            "cost": 850,
            "status": "Open",
            "assignedTo": CATEGORY_ASSIGNEES["Electrical"],
            "source": "QR + Voice",
            "beforeLabel": "Sparking 15A socket cover missing",
            "beforePhoto": "",
            "afterVerified": False,
            "afterPhoto": "",
            "afterTimestamp": "",
            "resolvedBy": "",
            "notes": "",
            "history": ["Created via QR Triage", "4 duplicate reports auto-merged"],
        },
        {
            "id": "TK-102",
            "room": "BLOCK-C / WASHROOM-1",
            "category": "Plumbing",
            "title": "Burst Overhead Inlet Pipe Causing Slip Hazard",
            "safety": 7,
            "students": 80,
            "reports": 3,
            "createdAt": datetime.fromtimestamp(
                now.timestamp() - 1 * 86400, tz=timezone.utc
            ).isoformat(),
            "cost": 1400,
            "status": "Open",
            "assignedTo": CATEGORY_ASSIGNEES["Plumbing"],
            "source": "QR Mobile",
            "beforeLabel": "Water flooding corridor entrance",
            "beforePhoto": "",
            "afterVerified": False,
            "afterPhoto": "",
            "afterTimestamp": "",
            "resolvedBy": "",
            "notes": "",
            "history": ["Created via QR Triage", "2 duplicate reports auto-merged"],
        },
        {
            "id": "TK-103",
            "room": "BLOCK-A / ROOM-104",
            "category": "Structural",
            "title": "Broken Window Latch & Cracked Glass Pane",
            "safety": 6,
            "students": 45,
            "reports": 2,
            "createdAt": datetime.fromtimestamp(
                now.timestamp() - 3 * 86400, tz=timezone.utc
            ).isoformat(),
            "cost": 650,
            "status": "Resolved",
            "assignedTo": CATEGORY_ASSIGNEES["Structural"],
            "source": "QR Mobile",
            "beforeLabel": "Loose pane on 1st floor window",
            "beforePhoto": "",
            "afterVerified": True,
            "afterPhoto": "",
            "afterTimestamp": datetime.fromtimestamp(
                now.timestamp() - 3600 * 6, tz=timezone.utc
            ).isoformat(),
            "resolvedBy": CATEGORY_ASSIGNEES["Structural"],
            "notes": "Replaced latch and sealed cracked glass panel.",
            "history": ["Created via QR Triage", "Verified with after-repair proof"],
        },
    ]


def default_settings() -> dict:
    return {
        "webhookUrl": "",
        "slaHours": 48,
        "criticalThreshold": 80,
    }


def ensure_data_files() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not TICKETS_FILE.exists():
        TICKETS_FILE.write_text(
            json.dumps(default_tickets(), indent=2), encoding="utf-8"
        )
    if not SETTINGS_FILE.exists():
        SETTINGS_FILE.write_text(
            json.dumps(default_settings(), indent=2), encoding="utf-8"
        )


def load_tickets() -> list[dict]:
    ensure_data_files()
    return json.loads(TICKETS_FILE.read_text(encoding="utf-8"))


def save_tickets(tickets: list[dict]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    TICKETS_FILE.write_text(json.dumps(tickets, indent=2), encoding="utf-8")


def load_settings() -> dict:
    ensure_data_files()
    data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    merged = default_settings()
    merged.update(data)
    return merged


def save_settings(settings: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(settings, indent=2), encoding="utf-8")


def compute_days_pending(created_at: str) -> float:
    try:
        dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        delta = datetime.now(timezone.utc) - dt
        return max(0.0, round(delta.total_seconds() / 86400, 2))
    except ValueError:
        return 0.0


def compute_priority(ticket: dict) -> int:
    safety = float(ticket.get("safety", 5))
    students = float(ticket.get("students", 30))
    reports = float(ticket.get("reports", 1))
    days_pending = compute_days_pending(ticket.get("createdAt", utc_now_iso()))
    safety_score = (min(max(safety, 1), 10) / 10.0) * 40.0
    student_score = min(students / 60.0, 1.0) * 30.0
    crowd_score = min(reports / 5.0, 1.0) * 20.0
    age_score = min(days_pending / 7.0, 1.0) * 10.0
    return round(safety_score + student_score + crowd_score + age_score)


def estimate_cost(category: str, title: str, safety: int) -> int:
    base = CATEGORY_BASE_COST.get(category, 700)
    lower = title.lower()
    multiplier = 1.0
    if any(k in lower for k in ("burst", "flood", "projector", "panel", "main")):
        multiplier += 0.45
    elif any(k in lower for k in ("wire", "switch", "pipe", "glass", "router")):
        multiplier += 0.15
    if safety >= 9:
        multiplier += 0.25
    return round(base * multiplier / 50) * 50


def tokenize(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {w for w in words if len(w) > 2 and w not in STOPWORDS}


def title_similarity(a: str, b: str) -> float:
    ta, tb = tokenize(a), tokenize(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def enrich_ticket(ticket: dict, settings: dict) -> dict:
    days_pending = compute_days_pending(ticket.get("createdAt", utc_now_iso()))
    score = compute_priority(ticket)
    sla_hours = float(settings.get("slaHours", 48))
    sla_breached = (
        ticket.get("status") != "Resolved" and (days_pending * 24.0) >= sla_hours
    )
    enriched = dict(ticket)
    enriched["daysPending"] = round(days_pending, 1)
    enriched["priorityScore"] = score
    enriched["slaBreached"] = sla_breached
    if not enriched.get("assignedTo"):
        enriched["assignedTo"] = CATEGORY_ASSIGNEES.get(
            enriched.get("category", ""), "General Maintenance"
        )
    return enriched


def send_webhook_async(webhook_url: str, payload: dict) -> None:
    url = (webhook_url or "").strip()
    if not url or not (url.startswith("https://") or url.startswith("http://")):
        return

    def _post() -> None:
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "User-Agent": "InfraFix/2.0"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5):
                pass
        except Exception:
            pass

    threading.Thread(target=_post, daemon=True).start()


def next_ticket_id(tickets: list[dict]) -> str:
    max_num = 100
    for t in tickets:
        match = re.search(r"TK-(\d+)", str(t.get("id", "")))
        if match:
            max_num = max(max_num, int(match.group(1)))
    return f"TK-{max_num + 1}"


class InfraFixHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(BASE_DIR), **kwargs)

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _send_json(self, status: int, data: dict | list) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 8 * 1024 * 1024:
            raise ValueError("Invalid or oversized request body")
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/health":
            self._send_json(HTTPStatus.OK, {"ok": True, "time": utc_now_iso()})
            return

        if path == "/api/qr.svg":
            params = parse_qs(parsed.query)
            qr_data = params.get("data", [""])[0]
            if not qr_data:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "data query param required"})
                return
            try:
                svg_bytes = render_qr_svg(qr_data).encode("utf-8")
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
            self.send_header("Content-Length", str(len(svg_bytes)))
            self.end_headers()
            self.wfile.write(svg_bytes)
            return

        if path == "/api/tickets":
            with DATA_LOCK:
                settings = load_settings()
                tickets = [enrich_ticket(t, settings) for t in load_tickets()]
            self._send_json(
                HTTPStatus.OK, {"tickets": tickets, "settings": settings}
            )
            return

        if path == "/api/export.csv":
            with DATA_LOCK:
                settings = load_settings()
                tickets = [enrich_ticket(t, settings) for t in load_tickets()]
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow([
                "ID", "Room", "Category", "Title", "Priority Score", "Status",
                "SLA Breached", "Safety (1-10)", "Students", "Merged Reports",
                "Days Pending", "Est Cost (INR)", "Assigned To", "Created At",
                "Resolved At", "Resolved By", "Notes",
            ])
            for t in tickets:
                writer.writerow([
                    t.get("id", ""), t.get("room", ""), t.get("category", ""),
                    t.get("title", ""), t.get("priorityScore", 0), t.get("status", ""),
                    "YES" if t.get("slaBreached") else "NO", t.get("safety", 0),
                    t.get("students", 0), t.get("reports", 1), t.get("daysPending", 0),
                    t.get("cost", 0), t.get("assignedTo", ""), t.get("createdAt", ""),
                    t.get("afterTimestamp", ""), t.get("resolvedBy", ""), t.get("notes", ""),
                ])
            csv_bytes = buf.getvalue().encode("utf-8-sig")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header(
                "Content-Disposition", 'attachment; filename="infrafix-audit-report.csv"'
            )
            self.send_header("Content-Length", str(len(csv_bytes)))
            self.end_headers()
            self.wfile.write(csv_bytes)
            return

        if path == "/":
            self.path = "/index.html"
        super().do_GET()

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            payload = self._read_json()
        except Exception as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        if path == "/api/settings":
            with DATA_LOCK:
                settings = load_settings()
                if "webhookUrl" in payload:
                    settings["webhookUrl"] = str(payload["webhookUrl"]).strip()
                if "slaHours" in payload:
                    settings["slaHours"] = max(1, min(720, int(payload["slaHours"])))
                if "criticalThreshold" in payload:
                    settings["criticalThreshold"] = max(
                        1, min(100, int(payload["criticalThreshold"]))
                    )
                save_settings(settings)
            self._send_json(HTTPStatus.OK, {"settings": settings})
            return

        if path == "/api/tickets":
            room = str(payload.get("room", "")).strip()
            category = str(payload.get("category", "Structural")).strip()
            title = str(payload.get("title", "")).strip()
            if not room or not title:
                self._send_json(
                    HTTPStatus.BAD_REQUEST, {"error": "room and title are required"}
                )
                return

            safety = max(1, min(10, int(payload.get("safety", 5))))
            students = max(1, int(payload.get("students", 40)))
            before_photo = str(payload.get("beforePhoto", ""))
            before_label = str(
                payload.get("beforeLabel", "Photo attached via QR Mobile Triage")
            ).strip()
            source = str(payload.get("source", "QR Mobile")).strip()

            webhook_payload = None
            with DATA_LOCK:
                tickets = load_tickets()
                settings = load_settings()

                match = next(
                    (
                        t
                        for t in tickets
                        if t.get("status") != "Resolved"
                        and t.get("room") == room
                        and (
                            t.get("category") == category
                            or title_similarity(t.get("title", ""), title) >= 0.45
                        )
                    ),
                    None,
                )

                if match is not None:
                    match["reports"] = int(match.get("reports", 1)) + 1
                    match["safety"] = max(int(match.get("safety", 1)), safety)
                    if before_photo and not match.get("beforePhoto"):
                        match["beforePhoto"] = before_photo
                    match.setdefault("history", []).append(
                        f"Merged duplicate report ({utc_now_iso()[:19]}Z)"
                    )
                    merged = True
                    target = match
                else:
                    target = {
                        "id": next_ticket_id(tickets),
                        "room": room,
                        "category": category,
                        "title": title,
                        "safety": safety,
                        "students": students,
                        "reports": 1,
                        "createdAt": str(payload.get("createdAt") or utc_now_iso()),
                        "cost": estimate_cost(category, title, safety),
                        "status": "Open",
                        "assignedTo": CATEGORY_ASSIGNEES.get(
                            category, "General Maintenance"
                        ),
                        "source": source,
                        "beforeLabel": before_label,
                        "beforePhoto": before_photo,
                        "afterVerified": False,
                        "afterPhoto": "",
                        "afterTimestamp": "",
                        "resolvedBy": "",
                        "notes": "",
                        "history": [f"Created via {source} ({utc_now_iso()[:19]}Z)"],
                    }
                    tickets.append(target)
                    merged = False

                save_tickets(tickets)
                enriched = enrich_ticket(target, settings)
                if enriched["priorityScore"] >= settings.get("criticalThreshold", 80):
                    webhook_payload = {
                        "event": "CRITICAL_PRIORITY_ALERT",
                        "ticket": {
                            k: v for k, v in enriched.items()
                            if k not in ("beforePhoto", "afterPhoto")
                        },
                    }
                    webhook_url = settings.get("webhookUrl", "")
                else:
                    webhook_url = ""

            if webhook_payload and webhook_url:
                send_webhook_async(webhook_url, webhook_payload)

            self._send_json(
                HTTPStatus.OK,
                {
                    "ticket": enriched,
                    "merged": merged,
                    "webhookTriggered": bool(webhook_payload and webhook_url),
                },
            )
            return

        if path.startswith("/api/tickets/") and path.endswith("/verify"):
            ticket_id = unquote(path.split("/")[3])
            after_photo = str(payload.get("afterPhoto", ""))
            resolved_by = str(payload.get("resolvedBy", "")).strip()
            notes = str(payload.get("notes", "")).strip()

            with DATA_LOCK:
                tickets = load_tickets()
                settings = load_settings()
                target = next((t for t in tickets if t.get("id") == ticket_id), None)
                if target is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Ticket not found"})
                    return
                target["status"] = "Resolved"
                target["afterVerified"] = True
                target["afterPhoto"] = after_photo
                target["afterTimestamp"] = utc_now_iso()
                target["resolvedBy"] = resolved_by or target.get(
                    "assignedTo", "Technician"
                )
                target["notes"] = notes or "Verified with live after-repair proof."
                target.setdefault("history", []).append(
                    f"Resolved & photo-verified by {target['resolvedBy']}"
                )
                save_tickets(tickets)
                enriched = enrich_ticket(target, settings)
                webhook_url = settings.get("webhookUrl", "")

            if webhook_url:
                send_webhook_async(
                    webhook_url,
                    {
                        "event": "TICKET_VERIFIED_RESOLVED",
                        "ticket": {
                            k: v for k, v in enriched.items()
                            if k not in ("beforePhoto", "afterPhoto")
                        },
                    },
                )

            self._send_json(HTTPStatus.OK, {"ticket": enriched})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown API endpoint"})

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/tickets/"):
            ticket_id = unquote(parsed.path.split("/")[3])
            with DATA_LOCK:
                tickets = load_tickets()
                updated = [t for t in tickets if t.get("id") != ticket_id]
                if len(updated) == len(tickets):
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Ticket not found"})
                    return
                save_tickets(updated)
            self._send_json(HTTPStatus.OK, {"deleted": ticket_id})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown endpoint"})

    def log_message(self, format: str, *args) -> None:
        print(f"[InfraFix] {self.address_string()} - {format % args}")


class DualStackHTTPServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6

    def server_bind(self) -> None:
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


def run_server() -> None:
    ensure_data_files()
    try:
        server = DualStackHTTPServer(("::", PORT), InfraFixHandler)
        print(f"InfraFix server listening on http://localhost:{PORT} (IPv4 + IPv6)")
    except OSError:
        server = ThreadingHTTPServer(("0.0.0.0", PORT), InfraFixHandler)
        print(f"InfraFix server listening on http://127.0.0.1:{PORT} (IPv4)")
    server.serve_forever()


if __name__ == "__main__":
    run_server()
