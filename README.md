# WireTalk LAN Communicator (CLI)

A local-area communication system for devices connected over Ethernet.

## What it does

- Device identity by **IP address + username**.
- **Direct chat** between users.
- **Group chat** with dynamic membership.
- **Media sharing** (files/images/videos) to users or groups.
- Received media is saved to each user's **local device** (`downloads` directory).
- Server persists events and media in local storage.
- Includes a **discover** mode that only reports hosts reachable on the target port.
  - If routing rules or ACLs block access, those IPs are not discovered (timeout/fail silently).

## Requirements

- Python 3.10+

## Run

### 1) Start server

```bash
python3 lan_comm.py server --host 0.0.0.0 --port 5050 --storage ./server_data
```

### 2) Start clients (different terminals/devices)

```bash
python3 lan_comm.py client --server-ip <SERVER_IP> --port 5050 --username alice --downloads ./alice_downloads
python3 lan_comm.py client --server-ip <SERVER_IP> --port 5050 --username bob --downloads ./bob_downloads
```

### 3) Optional: discover reachable hosts

```bash
python3 lan_comm.py discover --subnet 192.168.1.0/24 --port 5050
```

Only hosts reachable on the selected port are listed.
Restricted IPs (blocked by ACL/routing) will not appear.

## Client commands

- `/users`
- `/msg <username> <text>`
- `/group-create <group> <member1,member2,...>`
- `/group-msg <group> <text>`
- `/send-media <username|@group> <file_path>`
- `/quit`

## Notes on restricted departments/networks

This design relies on actual network reachability:

- If a target segment is denied by ACLs or routing policies, connection attempts fail.
- Failed/unreachable addresses are never registered as online users.
- Subnet discovery only includes hosts that accept a connection on the configured port.

