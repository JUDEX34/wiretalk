#!/usr/bin/env python3
"""LAN communication system with chat, groups, and media sharing."""

from __future__ import annotations

import argparse
import base64
import ipaddress
import json
import os
import queue
import socket
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any



def send_json(sock: socket.socket, payload: dict[str, Any]) -> None:
    data = (json.dumps(payload) + "\n").encode("utf-8")
    sock.sendall(data)


def safe_filename(name: str) -> str:
    return "".join(c for c in name if c.isalnum() or c in "._-") or "file"


@dataclass
class ClientSession:
    username: str
    address: tuple[str, int]
    sock: socket.socket


@dataclass
class ChatServer:
    host: str
    port: int
    storage_dir: Path
    clients: dict[str, ClientSession] = field(default_factory=dict)
    groups: dict[str, set[str]] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def start(self) -> None:
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server_sock.bind((self.host, self.port))
        server_sock.listen()
        print(f"[server] listening on {self.host}:{self.port}")

        while True:
            conn, addr = server_sock.accept()
            conn.settimeout(300)  # e.g. 5 minutes of inactivity
            threading.Thread(target=self.handle_connection, args=(conn, addr), daemon=True).start()

    def handle_connection(self, conn: socket.socket, addr: tuple[str, int]) -> None:
        file = conn.makefile("r", encoding="utf-8")
        username: str | None = None
        try:
            for line in file:
                message = json.loads(line)
                action = message.get("action")

                if action == "register":
                    requested = message.get("username", "").strip()
                    if not requested:
                        send_json(conn, {"type": "error", "error": "username is required"})
                        continue
                    with self.lock:
                        if requested in self.clients:
                            send_json(conn, {"type": "error", "error": "username already in use"})
                            continue
                        username = requested
                        self.clients[requested] = ClientSession(requested, addr, conn)
                    send_json(conn, {"type": "info", "message": f"registered as {requested}"})
                    self.broadcast_user_list()
                    print(f"[server] {requested} joined from {addr[0]}")

                elif action == "list_users":
                    self.send_users(conn)

                elif action == "direct_message" and username:
                    self.route_direct(username, message)

                elif action == "create_group" and username:
                    self.create_group(username, message)

                elif action == "group_message" and username:
                    self.route_group_message(username, message)

                elif action == "share_media" and username:
                    self.route_media(username, message)

                else:
                    send_json(conn, {"type": "error", "error": "invalid action or not registered"})
        except (OSError, json.JSONDecodeError):
            pass
        finally:
            if username:
                with self.lock:
                    self.clients.pop(username, None)
                    for members in self.groups.values():
                        members.discard(username)
                self.broadcast_user_list()
                print(f"[server] {username} disconnected")
            conn.close()

    def send_users(self, conn: socket.socket) -> None:
        with self.lock:
            users = sorted(self.clients.keys())
            groups = {name: sorted(members) for name, members in self.groups.items()}
        send_json(conn, {"type": "users", "users": users, "groups": groups})

    def broadcast_user_list(self) -> None:
        with self.lock:
            sessions = list(self.clients.values())
            users = sorted(self.clients.keys())
            groups = {name: sorted(members) for name, members in self.groups.items()}
        for session in sessions:
            try:
                send_json(session.sock, {"type": "users", "users": users, "groups": groups})
            except OSError:
                continue

    def create_group(self, creator: str, message: dict[str, Any]) -> None:
        name = message.get("group", "").strip()
        requested_members = set(message.get("members", []))
        if not name:
            self.reply_error(creator, "group name cannot be empty")
            return

        with self.lock:
            if name not in self.groups:
                self.groups[name] = {creator}
            existing_users = set(self.clients)
            self.groups[name] |= requested_members & existing_users
            members = sorted(self.groups[name])

        self.persist_event({"event": "group_update", "group": name, "members": members})
        self.broadcast_user_list()
        self.reply_info(creator, f"group '{name}' updated with members {', '.join(members)}")

    def route_direct(self, sender: str, message: dict[str, Any]) -> None:
        target = message.get("to", "").strip()
        text = message.get("text", "")
        if not target or not text:
            self.reply_error(sender, "target and text are required")
            return

        payload = {"type": "message", "from": sender, "scope": "direct", "text": text}
        delivered = self.send_to_user(target, payload)
        if delivered:
            self.reply_info(sender, f"message delivered to {target}")
            self.persist_event({"event": "direct_message", "from": sender, "to": target, "text": text})
        else:
            self.reply_error(sender, f"user '{target}' is not connected")

    def route_group_message(self, sender: str, message: dict[str, Any]) -> None:
        group = message.get("group", "").strip()
        text = message.get("text", "")
        if not group or not text:
            self.reply_error(sender, "group and text are required")
            return

        with self.lock:
            members = set(self.groups.get(group, set()))
        if sender not in members:
            self.reply_error(sender, f"you are not in group '{group}'")
            return

        payload = {"type": "message", "from": sender, "scope": f"group:{group}", "text": text}
        recipients = 0
        for member in members:
            if member != sender and self.send_to_user(member, payload):
                recipients += 1

        self.persist_event({"event": "group_message", "group": group, "from": sender, "text": text})
        self.reply_info(sender, f"group message sent to {recipients} member(s)")

    def route_media(self, sender: str, message: dict[str, Any]) -> None:
        target_type = message.get("target_type")
        target = message.get("target", "").strip()
        filename = safe_filename(message.get("filename", "media.bin"))
        data_b64 = message.get("data", "")
        if not target_type or not target or not data_b64:
            self.reply_error(sender, "media payload missing required fields")
            return

        raw = base64.b64decode(data_b64.encode("utf-8"), validate=True)
        media_path = self.storage_dir / f"{int(time.time())}_{filename}"
        media_path.write_bytes(raw)

        payload = {
            "type": "media",
            "from": sender,
            "scope": f"{target_type}:{target}",
            "filename": filename,
            "data": data_b64,
        }

        if target_type == "user":
            delivered = self.send_to_user(target, payload)
            if delivered:
                self.reply_info(sender, f"media delivered to {target}")
            else:
                self.reply_error(sender, f"user '{target}' is not connected")
                return
        elif target_type == "group":
            with self.lock:
                members = set(self.groups.get(target, set()))
            if sender not in members:
                self.reply_error(sender, f"you are not in group '{target}'")
                return
            delivered = 0
            for member in members:
                if member != sender and self.send_to_user(member, payload):
                    delivered += 1
            self.reply_info(sender, f"media sent to {delivered} member(s) in {target}")
        else:
            self.reply_error(sender, "target_type must be 'user' or 'group'")
            return

        self.persist_event(
            {
                "event": "media",
                "from": sender,
                "target_type": target_type,
                "target": target,
                "filename": filename,
                "stored_file": str(media_path.name),
                "bytes": len(raw),
            }
        )

    def send_to_user(self, username: str, payload: dict[str, Any]) -> bool:
        with self.lock:
            session = self.clients.get(username)
        if not session:
            return False
        try:
            send_json(session.sock, payload)
            return True
        except OSError:
            return False

    def reply_info(self, username: str, text: str) -> None:
        self.send_to_user(username, {"type": "info", "message": text})

    def reply_error(self, username: str, error: str) -> None:
        self.send_to_user(username, {"type": "error", "error": error})

    def persist_event(self, payload: dict[str, Any]) -> None:
        path = self.storage_dir / "events.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"timestamp": int(time.time()), **payload}) + "\n")


class ChatClient:
    def __init__(self, server_ip: str, port: int, username: str, downloads_dir: Path) -> None:
        self.server_ip = server_ip
        self.port = port
        self.username = username
        self.downloads_dir = downloads_dir
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.input_queue: "queue.Queue[str]" = queue.Queue()

    def connect(self) -> None:
        self.sock.connect((self.server_ip, self.port))
        send_json(self.sock, {"action": "register", "username": self.username})

    def run(self) -> None:
        threading.Thread(target=self.listen_loop, daemon=True).start()
        print(self.help_text())
        while True:
            try:
                line = input("lan> ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n[client] exiting")
                self.sock.close()
                return

            if not line:
                continue
            if line == "/help":
                print(self.help_text())
            elif line == "/users":
                send_json(self.sock, {"action": "list_users"})
            elif line.startswith("/msg "):
                _, user, text = line.split(" ", 2)
                send_json(self.sock, {"action": "direct_message", "to": user, "text": text})
            elif line.startswith("/group-create "):
                _, group, members_csv = line.split(" ", 2)
                members = [m.strip() for m in members_csv.split(",") if m.strip()]
                send_json(self.sock, {"action": "create_group", "group": group, "members": members})
            elif line.startswith("/group-msg "):
                _, group, text = line.split(" ", 2)
                send_json(self.sock, {"action": "group_message", "group": group, "text": text})
            elif line.startswith("/send-media "):
                _, target_token, path_token = line.split(" ", 2)
                filepath = Path(path_token)
                if not filepath.exists() or not filepath.is_file():
                    print(f"[error] file not found: {filepath}")
                    continue
                data_b64 = base64.b64encode(filepath.read_bytes()).decode("utf-8")
                if target_token.startswith("@"):
                    target_type = "group"
                    target = target_token[1:]
                else:
                    target_type = "user"
                    target = target_token
                send_json(
                    self.sock,
                    {
                        "action": "share_media",
                        "target_type": target_type,
                        "target": target,
                        "filename": filepath.name,
                        "data": data_b64,
                    },
                )
            elif line == "/quit":
                self.sock.close()
                return
            else:
                print("[client] unknown command; use /help")

    def listen_loop(self) -> None:
        file = self.sock.makefile("r", encoding="utf-8")
        try:
            for line in file:
                msg = json.loads(line)
                msg_type = msg.get("type")
                if msg_type == "info":
                    print(f"[info] {msg.get('message')}")
                elif msg_type == "error":
                    print(f"[error] {msg.get('error')}")
                elif msg_type == "users":
                    users = ", ".join(msg.get("users", [])) or "(none)"
                    print(f"[users] {users}")
                    groups = msg.get("groups", {})
                    if groups:
                        for group, members in groups.items():
                            print(f"[group] {group}: {', '.join(members)}")
                elif msg_type == "message":
                    print(f"[{msg.get('scope')}] {msg.get('from')}: {msg.get('text')}")
                elif msg_type == "media":
                    filename = safe_filename(msg.get("filename", "media.bin"))
                    raw = base64.b64decode(msg.get("data", "").encode("utf-8"))
                    save_path = self.downloads_dir / f"{int(time.time())}_{filename}"
                    save_path.write_bytes(raw)
                    print(
                        f"[media] {msg.get('from')} sent {filename} ({len(raw)} bytes) "
                        f"via {msg.get('scope')} -> saved to {save_path}"
                    )
        except (json.JSONDecodeError, OSError):
            print("[client] connection closed")

    @staticmethod
    def help_text() -> str:
        return (
            "Commands:\n"
            "  /help\n"
            "  /users\n"
            "  /msg <username> <text>\n"
            "  /group-create <group> <member1,member2,...>\n"
            "  /group-msg <group> <text>\n"
            "  /send-media <username|@group> <file_path>\n"
            "  /quit"
        )


def discover_accessible_hosts(subnet: str, port: int, timeout: float = 0.2) -> list[str]:
    network = ipaddress.ip_network(subnet, strict=False)
    accessible: list[str] = []
    for host in network.hosts():
        ip = str(host)
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            s.connect((ip, port))
            accessible.append(ip)
        except OSError:
            pass
        finally:
            s.close()
    return accessible


def main() -> None:
    parser = argparse.ArgumentParser(description="LAN communication system")
    subparsers = parser.add_subparsers(dest="mode", required=True)

    server_cmd = subparsers.add_parser("server", help="run chat server")
    server_cmd.add_argument("--host", default="0.0.0.0")
    server_cmd.add_argument("--port", type=int, default=5050)
    server_cmd.add_argument("--storage", default="./server_data")

    client_cmd = subparsers.add_parser("client", help="run chat client")
    client_cmd.add_argument("--server-ip", required=True)
    client_cmd.add_argument("--port", type=int, default=5050)
    client_cmd.add_argument("--username", required=True)
    # By default, save received media to the user's OS Downloads folder.
    client_cmd.add_argument("--downloads", default=str(Path.home() / "Downloads"))

    discover_cmd = subparsers.add_parser("discover", help="scan subnet for reachable service instances")
    discover_cmd.add_argument("--subnet", required=True, help="e.g. 192.168.1.0/24")
    discover_cmd.add_argument("--port", type=int, default=5050)

    args = parser.parse_args()

    if args.mode == "server":
        ChatServer(args.host, args.port, Path(args.storage)).start()
    elif args.mode == "client":
        client = ChatClient(args.server_ip, args.port, args.username, Path(args.downloads))
        client.connect()
        client.run()
    elif args.mode == "discover":
        reachable = discover_accessible_hosts(args.subnet, args.port)
        if not reachable:
            print("No reachable hosts discovered on the target port.")
        else:
            print("Reachable hosts:")
            for ip in reachable:
                print(f" - {ip}")


if __name__ == "__main__":
    main()
