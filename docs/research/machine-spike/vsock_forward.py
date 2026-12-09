"""Guest-side forwarder for a VM machine (spike only).

Listens on a UNIX socket path or a TCP port in the guest and forwards each
connection to a vsock port on the host (CID 2).
Usage: vsock_forward.py unix:/run/hagent/hagent.sock 5000
       vsock_forward.py tcp:127.0.0.1:3128 5001
"""

import contextlib
import socket
import sys
import threading
from pathlib import Path


def pump(src: socket.socket, dst: socket.socket) -> None:
    try:
        while data := src.recv(65536):
            dst.sendall(data)
    except OSError:
        pass
    finally:
        with contextlib.suppress(OSError):
            dst.shutdown(socket.SHUT_WR)


def handle(conn: socket.socket, port: int) -> None:
    up = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
    up.connect((2, port))
    t = threading.Thread(target=pump, args=(up, conn), daemon=True)
    t.start()
    pump(conn, up)
    t.join()
    conn.close()
    up.close()


def main() -> None:
    listen, port = sys.argv[1], int(sys.argv[2])
    kind, _, addr = listen.partition(":")
    if kind == "unix":
        sock_path = Path(addr)
        sock_path.parent.mkdir(parents=True, exist_ok=True)
        sock_path.unlink(missing_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(addr)
        sock_path.chmod(0o660)
    else:
        host, _, p = addr.rpartition(":")
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((host, int(p)))
    srv.listen(64)
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=handle, args=(conn, port), daemon=True).start()


if __name__ == "__main__":
    main()
