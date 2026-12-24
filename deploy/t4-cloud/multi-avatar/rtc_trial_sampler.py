"""Read-only TURN diagnostics for a Linux validation host, no packet data."""
import re
import subprocess
from pathlib import Path


def tcp_counters(text):
    """Parse ss -tinHe rows without retaining endpoints."""
    entries = {}
    for item in re.split(r'\n(?=\s*\d+\s+\d+\s+)', text.strip()):
        inode = re.search(r'\bino:(\d+)', item)
        h = item.split()
        if not inode or len(h) < 3 or not h[0].isdigit() or not h[1].isdigit():
            continue
        counters = {'queue': int(h[1])}
        for k in ('bytes_sent', 'bytes_acked', 'bytes_retrans', 'notsent', 'cwnd',
                  'unacked', 'lost', 'rtt', 'snd_wnd', 'rwnd_limited'):
            m = re.search(r'\b'+k+r':(\d+(?:\.\d+)?)', item)
            if m:
                counters[k] = float(m.group(1))
        entries[inode.group(1)] = counters
    return entries


def udp_counters(text, low, high):
    result = {}
    for line in text.splitlines()[1:]:
        fields = line.split()
        port = int(fields[1].split(':')[-1], 16)
        if low <= port <= high:
            result[port] = [int(fields[4].split(':')[1], 16), int(fields[-1])]
    return result


class TurnSampler:
    """Create before connecting. Only label a single newly opened flow."""
    def __init__(self, port, low, high):
        if not 0 < port < 65536 or not 1024 < low < high < 65536 or high-low > 200:
            raise ValueError('Invalid TURN ports')
        self.port, self.low, self.high = port, low, high
        self.prior = set(self.connections())
        self.flow = {}

    def connections(self):
        result = subprocess.run(['ss', '-tinHe', 'state', 'established', 'sport',
                                 '=', ':'+str(self.port)], capture_output=True,
                                text=True, check=True, timeout=2)
        return tcp_counters(result.stdout)

    def sample(self, now_ms):
        current = self.connections()
        active = current.keys() - self.prior
        for socket in active:
            if socket not in self.flow:
                self.flow[socket] = (len(self.flow)+1, now_ms)
        row = dict(ms=now_ms, udp=udp_counters(Path('/proc/net/udp').read_text(),
                                               self.low, self.high))
        if len(active) == 1:
            socket = next(iter(active))
            index, since = self.flow[socket]
            row['tcp'] = dict(current[socket], flow=index, since=since)
        elif active:
            row['ambiguous'] = True
        return row
