#!/usr/bin/env python3
"""Simple Tkinter GUI client for WireTalk.

This is a thin GUI layer on top of the existing TCP protocol.
The server implementation in `lan_comm.py` does not need to change.
"""

from __future__ import annotations

import base64
import json
import queue
import socket
import threading
import time
from pathlib import Path
from typing import Any

import tkinter as tk
from tkinter import filedialog, messagebox, ttk


def send_json(sock: socket.socket, payload: dict[str, Any]) -> None:
    data = (json.dumps(payload) + "\n").encode("utf-8")
    sock.sendall(data)


def safe_filename(name: str) -> str:
    return "".join(c for c in name if c.isalnum() or c in "._-") or "file"


class NetworkClient:
    def __init__(self, downloads_dir: Path) -> None:
        self.downloads_dir = downloads_dir
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        self.sock: socket.socket | None = None
        self.incoming: "queue.Queue[dict[str, Any]]" = queue.Queue()
        self._listener_thread: threading.Thread | None = None

    def connect(self, server_ip: str, port: int, username: str) -> None:
        if self.sock is not None:
            raise RuntimeError("already connected")

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.connect((server_ip, port))
        send_json(sock, {"action": "register", "username": username})
        self.sock = sock

        self._listener_thread = threading.Thread(target=self._listen_loop, daemon=True)
        self._listener_thread.start()

    def _listen_loop(self) -> None:
        assert self.sock is not None
        file = self.sock.makefile("r", encoding="utf-8")
        try:
            for line in file:
                msg = json.loads(line)
                self.incoming.put(msg)
        except (json.JSONDecodeError, OSError):
            self.incoming.put({"type": "_disconnected"})

    def send(self, payload: dict[str, Any]) -> None:
        if self.sock is None:
            raise RuntimeError("not connected")
        send_json(self.sock, payload)

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None
        self.incoming.put({"type": "_disconnected"})


class ChatApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("WireTalk LAN Client")
        self.geometry("800x500")

        self.network_client: NetworkClient | None = None
        self.username_var = tk.StringVar()
        self.server_var = tk.StringVar(value="127.0.0.1")
        self.port_var = tk.StringVar(value="5050")
        self.to_var = tk.StringVar()

        self._build_ui()

    # UI construction
    def _build_ui(self) -> None:
        top = ttk.Frame(self)
        top.pack(side=tk.TOP, fill=tk.X, padx=8, pady=4)

        ttk.Label(top, text="Server:").pack(side=tk.LEFT)
        ttk.Entry(top, textvariable=self.server_var, width=15).pack(side=tk.LEFT, padx=(0, 8))

        ttk.Label(top, text="Port:").pack(side=tk.LEFT)
        ttk.Entry(top, textvariable=self.port_var, width=6).pack(side=tk.LEFT, padx=(0, 8))

        ttk.Label(top, text="Username:").pack(side=tk.LEFT)
        ttk.Entry(top, textvariable=self.username_var, width=12).pack(side=tk.LEFT, padx=(0, 8))

        self.connect_button = ttk.Button(top, text="Connect", command=self.on_connect_clicked)
        self.connect_button.pack(side=tk.LEFT)

        self.users_button = ttk.Button(top, text="Refresh users", command=self.on_refresh_users, state=tk.DISABLED)
        self.users_button.pack(side=tk.LEFT, padx=(8, 0))

        main = ttk.Frame(self)
        main.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)

        # Users/groups list on the left
        left = ttk.Frame(main)
        left.pack(side=tk.LEFT, fill=tk.Y)

        ttk.Label(left, text="Users / Groups").pack(anchor="w")
        self.users_list = tk.Listbox(left, height=20)
        self.users_list.pack(fill=tk.Y, expand=True)
        self.users_list.bind("<<ListboxSelect>>", self.on_user_selected)

        # Chat log on the right
        right = ttk.Frame(main)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(8, 0))

        ttk.Label(right, text="Chat").pack(anchor="w")
        self.chat_text = tk.Text(right, state=tk.DISABLED, wrap=tk.WORD)
        self.chat_text.pack(fill=tk.BOTH, expand=True)

        # Bottom input area
        bottom = ttk.Frame(self)
        bottom.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=4)

        ttk.Label(bottom, text="To:").pack(side=tk.LEFT)
        ttk.Entry(bottom, textvariable=self.to_var, width=15).pack(side=tk.LEFT, padx=(0, 8))

        self.message_entry = ttk.Entry(bottom)
        self.message_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        self.message_entry.bind("<Return>", lambda event: self.on_send_clicked())

        ttk.Button(bottom, text="Send", command=self.on_send_clicked).pack(side=tk.LEFT)
        ttk.Button(bottom, text="Send file…", command=self.on_send_file_clicked).pack(side=tk.LEFT, padx=(8, 0))

    # Event handlers
    def on_connect_clicked(self) -> None:
        if self.network_client is not None:
            messagebox.showinfo("WireTalk", "Already connected.")
            return

        username = self.username_var.get().strip()
        server = self.server_var.get().strip()
        port_str = self.port_var.get().strip()
        if not username or not server or not port_str:
            messagebox.showerror("WireTalk", "Server, port and username are required.")
            return

        try:
            port = int(port_str)
        except ValueError:
            messagebox.showerror("WireTalk", "Port must be a number.")
            return

        downloads_dir = Path.home() / "Downloads" / "WireTalk"
        client = NetworkClient(downloads_dir)

        try:
            client.connect(server, port, username)
        except OSError as exc:
            messagebox.showerror("WireTalk", f"Failed to connect: {exc}")
            return

        self.network_client = client
        self.connect_button.config(state=tk.DISABLED)
        self.users_button.config(state=tk.NORMAL)
        self._append_chat(f"[system] Connected as {username} to {server}:{port}\n")

        # Start polling incoming messages
        self.after(100, self._poll_incoming)

    def on_refresh_users(self) -> None:
        if not self.network_client:
            return
        try:
            self.network_client.send({"action": "list_users"})
        except RuntimeError:
            pass

    def on_user_selected(self, event: tk.Event[Any]) -> None:
        selection = self.users_list.curselection()
        if not selection:
            return
        value = self.users_list.get(selection[0])
        # Values are "user: alice" or "group: devs"
        if value.startswith("user: "):
            self.to_var.set(value[len("user: ") :])
        elif value.startswith("group: "):
            self.to_var.set(f"@{value[len('group: ') :]}")

    def on_send_clicked(self) -> None:
        if not self.network_client:
            messagebox.showerror("WireTalk", "Not connected.")
            return

        target = self.to_var.get().strip()
        text = self.message_entry.get().strip()
        if not target or not text:
            return

        # Interpret "@group" as group message, otherwise direct
        if target.startswith("@"):
            group = target[1:]
            payload = {"action": "group_message", "group": group, "text": text}
        else:
            payload = {"action": "direct_message", "to": target, "text": text}

        try:
            self.network_client.send(payload)
        except RuntimeError:
            messagebox.showerror("WireTalk", "Connection lost.")
            return

        self.message_entry.delete(0, tk.END)

    def on_send_file_clicked(self) -> None:
        if not self.network_client:
            messagebox.showerror("WireTalk", "Not connected.")
            return

        target = self.to_var.get().strip()
        if not target:
            messagebox.showerror("WireTalk", "Select or enter a target user/@group first.")
            return

        path_str = filedialog.askopenfilename(title="Select file to send")
        if not path_str:
            return

        filepath = Path(path_str)
        if not filepath.exists() or not filepath.is_file():
            messagebox.showerror("WireTalk", f"File not found: {filepath}")
            return

        data_b64 = base64.b64encode(filepath.read_bytes()).decode("utf-8")
        if target.startswith("@"):
            target_type = "group"
            target_name = target[1:]
        else:
            target_type = "user"
            target_name = target

        payload = {
            "action": "share_media",
            "target_type": target_type,
            "target": target_name,
            "filename": filepath.name,
            "data": data_b64,
        }

        try:
            self.network_client.send(payload)
        except RuntimeError:
            messagebox.showerror("WireTalk", "Connection lost.")

    # Incoming message processing
    def _poll_incoming(self) -> None:
        if not self.network_client:
            return

        try:
            while True:
                msg = self.network_client.incoming.get_nowait()
                self._handle_message(msg)
        except queue.Empty:
            pass

        # Continue polling
        self.after(100, self._poll_incoming)

    def _handle_message(self, msg: dict[str, Any]) -> None:
        msg_type = msg.get("type")
        if msg_type == "_disconnected":
            self._append_chat("[system] Disconnected from server.\n")
            self.connect_button.config(state=tk.NORMAL)
            self.users_button.config(state=tk.DISABLED)
            self.network_client = None
            return

        if msg_type == "info":
            self._append_chat(f"[info] {msg.get('message')}\n")
        elif msg_type == "error":
            self._append_chat(f"[error] {msg.get('error')}\n")
        elif msg_type == "users":
            users = msg.get("users", [])
            groups = msg.get("groups", {})
            self.users_list.delete(0, tk.END)
            for u in users:
                self.users_list.insert(tk.END, f"user: {u}")
            for g, members in groups.items():
                self.users_list.insert(tk.END, f"group: {g}")
            users_str = ", ".join(users) or "(none)"
            self._append_chat(f"[users] {users_str}\n")
        elif msg_type == "message":
            scope = msg.get("scope")
            sender = msg.get("from")
            text = msg.get("text")
            self._append_chat(f"[{scope}] {sender}: {text}\n")
        elif msg_type == "media":
            filename = safe_filename(msg.get("filename", "media.bin"))
            data = msg.get("data", "")
            raw = base64.b64decode(data.encode("utf-8"))
            downloads_dir = self.network_client.downloads_dir if self.network_client else Path.home() / "Downloads"
            save_path = downloads_dir / f"{int(time.time())}_{filename}"
            save_path.write_bytes(raw)
            self._append_chat(
                f"[media] {msg.get('from')} sent {filename} ({len(raw)} bytes) via "
                f"{msg.get('scope')} -> saved to {save_path}\n"
            )

    def _append_chat(self, text: str) -> None:
        self.chat_text.configure(state=tk.NORMAL)
        self.chat_text.insert(tk.END, text)
        self.chat_text.see(tk.END)
        self.chat_text.configure(state=tk.DISABLED)


def main() -> None:
    app = ChatApp()
    app.mainloop()


if __name__ == "__main__":
    main()

