"""Runs INSIDE the download sandbox, which has no network: passes local TCP
connections on to twinloop's proxy (installs.Proxy) through the one socket
that is mounted there, and runs the download steps with that proxy set.
Nothing depends on this file being honest: the proxy checks every request.

    python -I install_relay.py <socket> <json: [[argv, required], ...]>

Standard library only: it's mounted as a single file.
"""

import json
import os
import socket
import subprocess
import sys
import threading


def pump(a: socket.socket, b: socket.socket) -> None:
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    finally:
        try:
            b.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def serve(server: socket.socket, path: str) -> None:
    while True:
        client, _ = server.accept()
        up = socket.socket(socket.AF_UNIX)
        try:
            up.connect(path)
        except OSError:
            client.close()
            continue
        for pair in ((client, up), (up, client)):
            threading.Thread(target=pump, args=pair, daemon=True).start()


def main() -> int:
    server = socket.create_server(("127.0.0.1", 0))
    threading.Thread(target=serve, args=(server, sys.argv[1]), daemon=True).start()
    url = f"http://127.0.0.1:{server.getsockname()[1]}"
    env = dict(os.environ)
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        env[name] = env[name.lower()] = url
    for argv, required in json.loads(sys.argv[2]):
        try:
            code = subprocess.run(argv, env=env, stdin=subprocess.DEVNULL,
                                  stdout=None if required else subprocess.DEVNULL,
                                  stderr=None if required else subprocess.DEVNULL).returncode
        except OSError as exc:
            print(f"{argv[0]}: {exc.strerror}", file=sys.stderr)
            code = 127
        if code and required:
            return code if code > 0 else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
