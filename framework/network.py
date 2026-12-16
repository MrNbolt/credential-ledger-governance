"""Peer-to-peer networking over TCP using newline-delimited JSON messages.

Design (deliberately simple so every message can be inspected in logs):
- every node listens on one TCP port;
- every node opens one outbound connection to every peer (full mesh) and
  uses it to SEND; it RECEIVES on the connections that peers open to it;
- the client (load generator) uses the same port; client requests get a
  reply on the same connection;
- byte counters measure application-level traffic.
"""
import asyncio
import json
import random
import socket

MAX_LINE = 64 * 1024 * 1024   # large blocks are sent as one line
RECONNECT_DELAY = 0.5
SEND_TIMEOUT = 2.0            # a peer that cannot take data within this is dropped
DEAD_PEER_TIMEOUT_MS = 5000   # abort a connection after 5 s of unacknowledged data


def set_dead_peer_detection(writer):
    """Make the kernel abort a connection whose peer has silently gone away (for example a
    container disconnected from the network and reconnected with a new address). Without
    this, writes to such a peer are buffered and lost for many minutes while the
    connection still looks open (found in Batch 1 partition runs, 2026-11-23).
    TCP keepalive covers idle connections; TCP_USER_TIMEOUT covers unacknowledged data.
    Linux-only options are skipped elsewhere."""
    sock = writer.get_extra_info("socket")
    if sock is None:
        return
    opts = [(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)]
    for name, val in (("TCP_KEEPIDLE", 2), ("TCP_KEEPINTVL", 1), ("TCP_KEEPCNT", 3),
                      ("TCP_USER_TIMEOUT", DEAD_PEER_TIMEOUT_MS)):
        if hasattr(socket, name):
            opts.append((socket.IPPROTO_TCP, getattr(socket, name), val))
    for level, opt, val in opts:
        try:
            sock.setsockopt(level, opt, val)
        except OSError:
            pass


class Network:
    def __init__(self, name, host, port, peers, on_message, log, delay_s=0.0, loss=0.0,
                 loss_seed=""):
        self.name = name
        # Journal 2 (item 25): emulated message loss for node-to-node messages, for the
        # same reason as the delay (no tc netem). Each outgoing message is dropped with
        # probability `loss`, using a per-node seeded generator so a run can be repeated.
        # Over TCP this drops whole protocol messages, a harsher condition than 1% IP
        # packet loss (which TCP would retransmit). 0 = off (all earlier runs).
        self.loss = loss
        self._loss_rng = random.Random(f"{loss_seed}/{name}/loss")
        self.msgs_dropped = 0
        # Batch H: emulated one-way network delay for node-to-node messages. Docker
        # Desktop's WSL 2 kernel has no tc netem, so the delay is added here: each message
        # is serialised at once and written to the peer's socket `delay_s` later. Order
        # per peer is kept (same delay for every message). 0 = off (all earlier runs).
        self.delay_s = delay_s
        self.host = host
        self.port = port
        self.peers = dict(peers)          # peer name -> (host, port)
        self.on_message = on_message      # async callable(msg, reply)
        self.log = log
        self.writers = {}                 # peer name -> StreamWriter
        self.bytes_sent = 0
        self.bytes_recv = 0
        self.msgs_sent = 0
        self.msgs_recv = 0
        self._server = None
        self._tasks = []
        self.running = True

    async def start(self):
        self._server = await asyncio.start_server(
            self._handle_inbound, self.host, self.port, limit=MAX_LINE)
        for peer in self.peers:
            self._tasks.append(asyncio.create_task(self._maintain(peer)))

    async def stop(self):
        self.running = False
        for t in self._tasks:
            t.cancel()
        for w in list(self.writers.values()):
            try:
                w.close()
            except Exception:
                pass
        if self._server:
            self._server.close()

    def connected_peers(self):
        return sorted(self.writers)

    # ---- outbound -------------------------------------------------------
    async def _maintain(self, peer):
        """Keep an outbound connection to `peer` open, reconnecting after failures."""
        host, port = self.peers[peer]
        while self.running:
            if peer not in self.writers:
                try:
                    _, writer = await asyncio.open_connection(host, port, limit=MAX_LINE)
                    set_dead_peer_detection(writer)
                    self.writers[peer] = writer
                    self.log("peer_connected", peer)
                except OSError:
                    await asyncio.sleep(RECONNECT_DELAY)
                    continue
            else:
                writer = self.writers[peer]
                if writer.is_closing():        # aborted by the kernel (dead peer): reconnect
                    if self.writers.get(peer) is writer:
                        self.writers.pop(peer, None)
                        self.log("peer_disconnected", peer)
                    continue
            await asyncio.sleep(RECONNECT_DELAY)

    async def send(self, peer, msg):
        writer = self.writers.get(peer)
        if writer is None:
            return False
        data = (json.dumps(msg, separators=(",", ":")) + "\n").encode()
        if self.loss > 0 and self._loss_rng.random() < self.loss:
            self.msgs_dropped += 1          # emulated loss: reported to the caller as sent
            return True
        if self.delay_s > 0:
            asyncio.get_running_loop().call_later(self.delay_s, self._write_later, peer, writer, data)
            self.bytes_sent += len(data)
            self.msgs_sent += 1
            return True
        try:
            writer.write(data)
            await asyncio.wait_for(writer.drain(), SEND_TIMEOUT)
            self.bytes_sent += len(data)
            self.msgs_sent += 1
            return True
        except (ConnectionError, OSError, asyncio.TimeoutError):
            if self.writers.get(peer) is writer:
                self.writers.pop(peer, None)
                try:
                    writer.close()
                except Exception:
                    pass
                self.log("peer_disconnected", peer)
            return False

    def _write_later(self, peer, writer, data):
        if self.writers.get(peer) is not writer or writer.is_closing():
            return                      # connection replaced or lost meanwhile: message dropped
        try:
            writer.write(data)
        except (ConnectionError, OSError, RuntimeError):
            pass

    async def broadcast(self, msg, exclude=None):
        await asyncio.gather(*(self.send(p, msg) for p in list(self.writers) if p != exclude))

    # ---- inbound --------------------------------------------------------
    async def _handle_inbound(self, reader, writer):
        set_dead_peer_detection(writer)
        async def reply(obj):
            data = (json.dumps(obj, separators=(",", ":")) + "\n").encode()
            writer.write(data)
            await writer.drain()
            self.bytes_sent += len(data)

        try:
            while self.running:
                line = await reader.readline()
                if not line:
                    break
                self.bytes_recv += len(line)
                self.msgs_recv += 1
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    self.log("bad_message", "")
                    continue
                await self.on_message(msg, reply)
        except (ConnectionError, OSError, asyncio.IncompleteReadError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass
