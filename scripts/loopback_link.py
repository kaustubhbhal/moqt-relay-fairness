"""A finite downstream FIFO for one local QUIC viewer, with an unrestricted ACK path."""

from collections import deque
import select
import socket
import threading
import time


class ViewerLink(threading.Thread):
    def __init__(self, relay_port, mbps):
        super().__init__(daemon=True)
        self.front = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.front.bind(("127.0.0.1", 0))
        self.port = self.front.getsockname()[1]
        self.back = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.back.connect(("127.0.0.1", relay_port))
        self.rate = mbps * 1_000_000 / 8
        self.stopping = threading.Event()
        self.error = None
        self.stats = {
            "forwarded_udp_bytes": 0,
            "tail_drops": 0,
            "peak_queue_bytes": 0,
            "queue_limit_bytes": 8192,
            "mbps": mbps,
        }

    def run(self):
        client = None
        queue = deque()
        used = 0
        last_departure = 0
        try:
            while not self.stopping.is_set():
                now = time.monotonic()
                if queue and queue[0][0] <= now:
                    _, data = queue.popleft()
                    self.front.sendto(data, client)
                    used -= len(data)
                    self.stats["forwarded_udp_bytes"] += len(data)
                    continue
                wait = min(0.025, max(0, queue[0][0] - now)) if queue else 0.025
                readable, _, _ = select.select([self.front, self.back], [], [], wait)
                if self.front in readable:
                    data, address = self.front.recvfrom(65535)
                    if client is None:
                        client = address
                    if address == client:
                        self.back.send(data)
                if self.back in readable:
                    data = self.back.recv(65535)
                    if used + len(data) > self.stats["queue_limit_bytes"]:
                        self.stats["tail_drops"] += 1
                        continue
                    # Serialize from the actual clock. A delayed event loop may
                    # release already-due packets together, but adds no credit.
                    last_departure = (
                        max(time.monotonic(), last_departure) + len(data) / self.rate
                    )
                    queue.append((last_departure, data))
                    used += len(data)
                    self.stats["peak_queue_bytes"] = max(
                        used, self.stats["peak_queue_bytes"]
                    )
        except OSError as err:
            self.error = str(err)
        finally:
            self.front.close()
            self.back.close()

    def finish(self):
        self.stopping.set()
        self.join()
