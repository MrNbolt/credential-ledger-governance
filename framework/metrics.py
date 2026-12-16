"""Per-node measurement logging.

events.csv    one row per protocol event (tx received, block mined/accepted,
              commit, finality, reorg, rejection ...), timestamped with the
              wall clock. All containers on one host share the same kernel
              clock, so timestamps from different nodes are comparable.
resources.csv one row per second: CPU time, memory, network bytes, chain size.

Source of resource numbers (recorded in every row):
- 'container:cgroup'  : inside a container (env PHD_IN_CONTAINER=1, set by the
                        runner) with readable cgroup v2 files: CPU from
                        cpu.stat usage_usec, memory from memory.current.
- 'container:process' : inside a container but cgroup files unreadable: CPU
                        time and resident memory of the node process (the only
                        process in its container).
  In both container modes network bytes come from /proc/net/dev, which is the
  container's own network namespace, i.e. per node.
- 'process'           : outside containers (local tests): process CPU time and
                        resident memory; network counters would be host-wide,
                        so they are left empty.
"""
import asyncio
import csv
import os
import time

CGROUP_CPU = "/sys/fs/cgroup/cpu.stat"
CGROUP_MEM = "/sys/fs/cgroup/memory.current"


def _read_cgroup_cpu_usec():
    with open(CGROUP_CPU) as f:
        for line in f:
            if line.startswith("usage_usec"):
                return int(line.split()[1])
    return None


def _read_net_bytes():
    rx = tx = 0
    with open("/proc/net/dev") as f:
        for line in list(f)[2:]:
            iface, data = line.split(":", 1)
            if iface.strip() == "lo":
                continue
            parts = data.split()
            rx += int(parts[0])
            tx += int(parts[8])
    return rx, tx


def _process_rss_bytes():
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    return None


class Metrics:
    EVENT_FIELDS = ["ts", "node", "event", "obj_id", "height", "info"]
    RES_FIELDS = ["ts", "node", "source", "cpu_usec", "mem_bytes", "net_rx_bytes",
                  "net_tx_bytes", "app_sent_bytes", "app_recv_bytes", "height",
                  "final_height", "mempool", "blocks_known"]

    def __init__(self, out_dir, node_name):
        os.makedirs(out_dir, exist_ok=True)
        self.node = node_name
        self.in_container = os.environ.get("PHD_IN_CONTAINER") == "1"
        self.cgroup_ok = os.access(CGROUP_CPU, os.R_OK) and os.access(CGROUP_MEM, os.R_OK)
        self.diagnostics = (f"in_container={self.in_container};cgroup_cpu={os.path.exists(CGROUP_CPU)};"
                            f"cgroup_mem={os.path.exists(CGROUP_MEM)};dockerenv={os.path.exists('/.dockerenv')}")
        # Append if the files exist (a node restarted after a crash test):
        # earlier raw data is never overwritten.
        ev_path = os.path.join(out_dir, "events.csv")
        res_path = os.path.join(out_dir, "resources.csv")
        self.restarted = os.path.exists(ev_path)
        self._ev_file = open(ev_path, "a", newline="")
        self._ev = csv.writer(self._ev_file)
        self._res_file = open(res_path, "a", newline="")
        self._res = csv.writer(self._res_file)
        if not self.restarted:
            self._ev.writerow(self.EVENT_FIELDS)
            self._res.writerow(self.RES_FIELDS)

    def event(self, event, obj_id="", height="", info=""):
        self._ev.writerow([f"{time.time():.6f}", self.node, event, obj_id, height, info])

    def sample(self, node):
        if self.in_container and self.cgroup_ok:
            source = "container:cgroup"
            cpu = _read_cgroup_cpu_usec()
            try:
                with open(CGROUP_MEM) as f:
                    mem = int(f.read().strip())
            except OSError:
                mem = None
            rx, tx = _read_net_bytes()
        elif self.in_container:
            source = "container:process"
            t = os.times()
            cpu = int((t.user + t.system) * 1e6)
            mem = _process_rss_bytes()
            rx, tx = _read_net_bytes()
        else:
            source = "process"
            t = os.times()
            cpu = int((t.user + t.system) * 1e6)
            mem = _process_rss_bytes()
            rx = tx = ""
        self._res.writerow([
            f"{time.time():.6f}", self.node, source, cpu, mem, rx, tx,
            node.net.bytes_sent, node.net.bytes_recv, node.chain.tip_height(),
            node.final_height, len(node.mempool), len(node.chain.blocks)])

    async def sampler(self, node, interval=1.0):
        while True:
            self.sample(node)
            self.flush()
            await asyncio.sleep(interval)

    def flush(self):
        self._ev_file.flush()
        self._res_file.flush()

    def close(self):
        self.flush()
        self._ev_file.close()
        self._res_file.close()
