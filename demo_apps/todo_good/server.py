"""Todo app: a small web server that keeps each visitor's list in memory.

Run: python server.py --host 127.0.0.1 --port 4001
"""

import argparse
import json
import logging
import secrets
import threading
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

STATIC = Path(__file__).resolve().parent / "static"
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
PRIORITIES = ("High", "Normal", "Low")
SORT_ORDER = {
    "High": 0,
    "Normal": 1,
    "Low": 2,
}

Todo = dict[str, Any]


class TodoList:
    """One visitor's todos."""

    def __init__(self) -> None:
        self.todos: dict[int, Todo] = {}
        self.next_id = 1
        self.add("Read the welcome note", "Normal")
        self.add("Create an account", "Normal")["done"] = True

    def add(self, title: str, priority: str) -> Todo:
        todo = {
            "id": self.next_id,
            "title": title,
            "priority": priority,
            "order": SORT_ORDER[priority],
            "done": False,
        }
        self.todos[self.next_id] = todo
        self.next_id += 1
        return todo

    def all(self) -> list[Todo]:
        return sorted(self.todos.values(), key=lambda todo: (todo["order"], todo["id"]))


class Handler(BaseHTTPRequestHandler):
    # One list per session cookie, so visitors do not affect each other.
    lists: ClassVar[dict[str, TodoList]] = {}
    lock = threading.Lock()

    def do_GET(self) -> None:
        self.handle_request(self.get)

    def do_POST(self) -> None:
        self.handle_request(self.create)

    def do_PATCH(self) -> None:
        self.handle_request(self.change)

    def do_DELETE(self) -> None:
        self.handle_request(self.delete)

    def handle_request(self, action: Any) -> None:
        self.path = self.path.split("?")[0]
        self.new_session: str | None = None
        try:
            with self.lock:
                action()
        except Exception:
            logging.exception("%s %s failed", self.command, self.path)
            self.send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Something went wrong"})

    def get(self) -> None:
        if self.path == "/api/todos":
            self.send_json(HTTPStatus.OK, self.todo_list().all())
        elif self.path in PAGES:
            name, content_type = PAGES[self.path]
            self.send_body(HTTPStatus.OK, (STATIC / name).read_bytes(), content_type)
        else:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def create(self) -> None:
        if self.path != "/api/todos":
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return
        body = self.read_json()
        title = str(body.get("title", "")).strip()
        priority = body.get("priority")
        if not title:
            self.send_json(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": "Enter a title"})
        elif priority not in PRIORITIES:
            self.send_json(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": "Choose a priority"})
        else:
            self.send_json(HTTPStatus.CREATED, self.todo_list().add(title, priority))

    def change(self) -> None:
        todo = self.find_todo()
        if todo is None:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return
        todo["done"] = bool(self.read_json().get("done"))
        self.send_json(HTTPStatus.OK, todo)

    def delete(self) -> None:
        todo = self.find_todo()
        if todo is None:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return
        del self.todo_list().todos[todo["id"]]
        self.send_json(HTTPStatus.OK, {"deleted": todo["id"]})

    def find_todo(self) -> Todo | None:
        todo_id = self.path.removeprefix("/api/todos/")
        return self.todo_list().todos.get(int(todo_id)) if todo_id.isdecimal() else None

    def todo_list(self) -> TodoList:
        cookie = SimpleCookie(self.headers.get("Cookie", "")).get("session")
        session = self.new_session or (cookie.value if cookie else None)
        if session not in self.lists:
            session = self.new_session = secrets.token_urlsafe(16)
            self.lists[session] = TodoList()
        return self.lists[session]

    def read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length))
        return body if isinstance(body, dict) else {}

    def send_json(self, status: HTTPStatus, data: Any) -> None:
        self.send_body(status, json.dumps(data).encode(), "application/json")

    def send_body(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if self.new_session:
            cookie = f"session={self.new_session}; Path=/; HttpOnly; SameSite=Lax"
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the todo app")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=4001, help="0 picks a free port")
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Serving on http://{args.host}:{server.server_port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
