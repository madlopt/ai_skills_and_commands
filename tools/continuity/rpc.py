"""Small stdlib client for the local Codex app-server Unix WebSocket.

Uses the installed server's public JSON-RPC protocol, not a model/API key.
Never accepts approvals on the user's behalf.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import time


class Client:
    def __init__(self, path=None):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(15)
        path = path or Path.home() / '.codex/app-server-control/app-server-control.sock'
        self.sock.connect(str(path))
        self.buffer = b''
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f'GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n'
                           f'Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n'
                           'Sec-WebSocket-Version: 13\r\n\r\n').encode())
        while b'\r\n\r\n' not in self.buffer:
            self.buffer += self.sock.recv(4096)
            if len(self.buffer) > 16384:
                raise RuntimeError('Oversized WebSocket upgrade')
        header, self.buffer = self.buffer.split(b'\r\n\r\n', 1)
        accept = base64.b64encode(hashlib.sha1((key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest())
        if not header.startswith(b'HTTP/1.1 101') or accept not in header:
            raise RuntimeError('Local Codex WebSocket upgrade refused')
        self.counter = 0
        self.events = []
        self.call('initialize', {'clientInfo': {'name': 'mad_continuity', 'version': '1.0'},
                                 'capabilities': {'experimentalApi': True}})
        self.send({'method': 'initialized'})

    def close(self):
        self.sock.close()

    def send(self, value):
        self._frame(json.dumps(value).encode(), 1)

    def _frame(self, data, opcode):
        n = len(data)
        header = bytes([0x80 | opcode])
        if n < 126:
            header += bytes([0x80 | n])
        elif n <= 65535:
            header += b'\xfe' + struct.pack('!H', n)
        else:
            header += b'\xff' + struct.pack('!Q', n)
        mask = os.urandom(4)
        self.sock.sendall(header + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(data)))

    def _read(self, n):
        while len(self.buffer) < n:
            chunk = self.sock.recv(max(4096, n - len(self.buffer)))
            if not chunk:
                raise EOFError('Codex connection closed')
            self.buffer += chunk
        result, self.buffer = self.buffer[:n], self.buffer[n:]
        return result

    def receive(self, timeout=15):
        self.sock.settimeout(timeout)
        chunks = []
        while True:
            a, b = self._read(2)
            n = b & 127
            if n == 126:
                n = struct.unpack('!H', self._read(2))[0]
            elif n == 127:
                n = struct.unpack('!Q', self._read(8))[0]
            if n > 32 * 1024 * 1024:
                raise RuntimeError('Oversized app-server message')
            mask = self._read(4) if b & 128 else None
            data = self._read(n)
            if mask:
                data = bytes(c ^ mask[i % 4] for i, c in enumerate(data))
            op = a & 15
            if op == 8:
                raise EOFError('Codex closed the WebSocket')
            if op == 9:
                self._frame(data, 10)
                continue
            if op == 10:
                continue
            chunks.append(data)
            if a & 128:
                return json.loads(b''.join(chunks))

    def call(self, method, params, timeout=30):
        self.counter += 1
        ident = self.counter
        self.send({'id': ident, 'method': method, 'params': params})
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            msg = self.receive(max(.1, end - time.monotonic()))
            if msg.get('id') == ident and 'method' not in msg:
                if 'error' in msg:
                    raise RuntimeError(f'{method}: {msg["error"]}')
                return msg.get('result', {})
            if 'id' in msg and 'method' in msg:
                # Leave approvals to an attached user client. Never grant them.
                self.events.append({'method': 'continuity/approvalRequired', 'params': {'method': msg['method']}})
            else:
                self.events.append(msg)
        raise TimeoutError(method)
