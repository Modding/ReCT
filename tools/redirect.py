#!/usr/bin/env python3
"""Point the portal connection of an RCT Power inverter to a ReCT server.

ReCT is an independent community open-source project and is not affiliated with
RCT Power GmbH. This tool WRITES to your inverter. Use it at your own risk: no
liability or warranty of any kind.

Run it in the same network as the inverter (the master in master/slave systems):

    python redirect.py 192.168.1.50 --show
    python redirect.py 192.168.1.50 --server rect.example.org
    python redirect.py 192.168.1.50 --restore rect-backup-<serial>-<time>.json

It writes only wifi.server_ip, wifi.server_port and wifi.connect_to_server, and
saves the old values to a backup file first. The new values are not permanent
until you save the network settings once in the manufacturer's app.
"""

import argparse
import json
import locale
import os
import re
import socket
import sys
import time
from datetime import datetime

from rctclient.frame import ReceiveFrame, make_frame
from rctclient.registry import REGISTRY
from rctclient.types import Command
from rctclient.utils import decode_value, encode_value

PORT = 8899
TIMEOUT_S = 5.0
# The only values this tool ever writes.
WRITABLE = ("wifi.server_ip", "wifi.server_port", "wifi.connect_to_server")
SHOWN = ("inverter_sn", "android_description", *WRITABLE)
HOST_RE = re.compile(r"^[A-Za-z0-9.-]{1,31}$")  # the device field holds 32 bytes incl. terminator

TEXT = {
    "en": {
        "connecting": "Connecting to {host}:{port} …",
        "current": "Current settings of the inverter:",
        "nothing": "Nothing to do: the inverter already uses these values.",
        "plan": "These values will be written:",
        "disclaimer": (
            "ReCT is an independent community open-source project, not affiliated with RCT Power GmbH.\n"
            "Writing to the inverter is at your own risk. No liability or warranty of any kind."
        ),
        "confirm": "Type YES to write, anything else cancels: ",
        "answer": "YES",
        "cancelled": "Cancelled. Nothing was written.",
        "backup": "Old values saved to {path}",
        "written": "Written. Reading back …",
        "mismatch": "The inverter reports {name} = {value!r}, expected {expected!r}.",
        "failed": "Not all values were taken over. Restore with: python redirect.py {host} --restore {path}",
        "done": (
            "Done. The inverter connects to {server}:{port} within a few minutes.\n"
            "IMPORTANT: The values are not permanent yet. Open the network settings of this inverter in the\n"
            "manufacturer's app and save them once without changes (the app shows write and flash).\n"
            "Otherwise the old portal address returns after the next restart."
        ),
        "bad_host": "Invalid server name: letters, digits, dot and hyphen only, at most 31 characters.",
        "no_answer": "The inverter did not answer for {name}.",
    },
    "de": {
        "connecting": "Verbinde mit {host}:{port} …",
        "current": "Aktuelle Einstellungen des Wechselrichters:",
        "nothing": "Nichts zu tun: Der Wechselrichter nutzt diese Werte schon.",
        "plan": "Diese Werte werden geschrieben:",
        "disclaimer": (
            "ReCT ist ein unabhängiges Community-Open-Source-Projekt ohne Verbindung zur RCT Power GmbH.\n"
            "Das Schreiben auf den Wechselrichter erfolgt auf eigene Gefahr. Keinerlei Haftung oder Gewährleistung."
        ),
        "confirm": "Zum Schreiben JA eingeben, alles andere bricht ab: ",
        "answer": "JA",
        "cancelled": "Abgebrochen. Es wurde nichts geschrieben.",
        "backup": "Alte Werte gesichert in {path}",
        "written": "Geschrieben. Lese zurück …",
        "mismatch": "Der Wechselrichter meldet {name} = {value!r}, erwartet war {expected!r}.",
        "failed": "Nicht alle Werte wurden übernommen. Zurücksetzen mit: python redirect.py {host} --restore {path}",
        "done": (
            "Fertig. Der Wechselrichter verbindet sich innerhalb weniger Minuten mit {server}:{port}.\n"
            "WICHTIG: Die Werte sind noch nicht dauerhaft. Öffne in der Hersteller-App die Netzwerkeinstellungen\n"
            "dieses Wechselrichters und speichere sie einmal unverändert (die App zeigt Schreiben und Flashen).\n"
            "Sonst kommt nach dem nächsten Neustart die alte Portal-Adresse zurück."
        ),
        "bad_host": "Ungültiger Servername: nur Buchstaben, Ziffern, Punkt und Bindestrich, höchstens 31 Zeichen.",
        "no_answer": "Der Wechselrichter hat auf {name} nicht geantwortet.",
    },
}


def default_language() -> str:
    tag = os.environ.get("LANG") or (locale.getlocale()[0] or "")
    return "de" if tag.lower().startswith(("de", "german")) else "en"


class Inverter:
    """Request/response over the RCT serial protocol. The device also sends unrelated
    frames on its own; they are skipped until the expected response arrives."""

    def __init__(self, host: str, port: int):
        self.sock = socket.create_connection((host, port), timeout=TIMEOUT_S)

    def close(self) -> None:
        self.sock.close()

    def read(self, name: str):
        info = REGISTRY.get_by_name(name)
        self.sock.sendall(make_frame(command=Command.READ, id=info.object_id))
        return self._response(info)

    def write(self, name: str, value) -> None:
        if name not in WRITABLE:
            raise ValueError(f"refusing to write {name}")
        info = REGISTRY.get_by_name(name)
        payload = encode_value(info.request_data_type, value)
        self.sock.sendall(make_frame(command=Command.WRITE, id=info.object_id, payload=payload))
        time.sleep(0.5)

    def _response(self, info):
        deadline = time.monotonic() + TIMEOUT_S
        frame = ReceiveFrame()
        while time.monotonic() < deadline:
            self.sock.settimeout(max(0.1, deadline - time.monotonic()))
            try:
                data = self.sock.recv(4096)
            except socket.timeout:
                break
            if not data:
                break
            buf = memoryview(data)
            while buf:
                try:
                    used = frame.consume(buf)
                except Exception as exc:  # CRC mismatch, unknown command, ...
                    used = getattr(exc, "consumed_bytes", 0) or 1
                    frame = ReceiveFrame()
                else:
                    if frame.complete():
                        if frame.id == info.object_id and frame.command in (Command.RESPONSE, Command.LONG_RESPONSE):
                            return decode_value(info.response_data_type, frame.data)
                        frame = ReceiveFrame()
                    elif not used:
                        break
                buf = buf[used:]
        raise TimeoutError(info.name)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("inverter", help="IP address or host name of the inverter (master)")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--show", action="store_true", help="only read and show the current settings")
    action.add_argument("--server", help="host name or IP of your ReCT server")
    action.add_argument("--restore", metavar="BACKUP", help="write the values from a backup file back")
    parser.add_argument("--port", type=int, default=PORT, help="ingest port of the ReCT server (default 8899)")
    parser.add_argument("--inverter-port", type=int, default=PORT, help=argparse.SUPPRESS)
    parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    parser.add_argument("--lang", choices=sorted(TEXT), default=default_language())
    args = parser.parse_args()
    text = TEXT[args.lang]

    if args.restore:
        with open(args.restore, encoding="utf-8") as fh:
            saved = json.load(fh)
        target = {name: saved[name] for name in WRITABLE}
    elif args.server:
        if not HOST_RE.match(args.server):
            print(text["bad_host"])
            return 2
        target = {"wifi.server_ip": args.server, "wifi.server_port": args.port, "wifi.connect_to_server": 1}
    else:
        target = None

    print(text["connecting"].format(host=args.inverter, port=args.inverter_port))
    inverter = Inverter(args.inverter, args.inverter_port)
    try:
        current = {}
        for name in SHOWN:
            try:
                current[name] = inverter.read(name)
            except TimeoutError:
                print(text["no_answer"].format(name=name))
                return 1
        print(text["current"])
        for name in SHOWN:
            print(f"  {name:24} {current[name]!r}")
        if target is None:
            return 0

        changes = {name: value for name, value in target.items() if current[name] != value}
        if not changes:
            print(text["nothing"])
            return 0
        print()
        print(text["plan"])
        for name, value in changes.items():
            print(f"  {name:24} {current[name]!r} -> {value!r}")
        print()
        print(text["disclaimer"])
        if not args.yes and input(text["confirm"]).strip().upper() != text["answer"]:
            print(text["cancelled"])
            return 1

        backup = None
        if not args.restore:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup = f"rect-backup-{current['inverter_sn']}-{stamp}.json"
            with open(backup, "w", encoding="utf-8") as fh:
                json.dump({name: current[name] for name in SHOWN}, fh, indent=2)
            print(text["backup"].format(path=backup))

        for name, value in changes.items():
            inverter.write(name, value)
        print(text["written"])
        ok = True
        for name, value in changes.items():
            now = inverter.read(name)
            if now != value:
                ok = False
                print(text["mismatch"].format(name=name, value=now, expected=value))
        if not ok:
            print(text["failed"].format(host=args.inverter, path=backup or args.restore))
            return 1
        print()
        print(text["done"].format(server=target["wifi.server_ip"], port=target["wifi.server_port"]))
        return 0
    finally:
        inverter.close()


if __name__ == "__main__":
    sys.exit(main())
