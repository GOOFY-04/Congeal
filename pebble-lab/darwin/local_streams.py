"""Bounded Darwin byte streams within one guest. No host sockets or name service."""
from collections import deque
import ipaddress
import struct
import time

from directories import next_fd
from image import require

CALLS = set("""socket socketpair bind listen accept connect getsockname getpeername
setsockopt getsockopt getaddrinfo freeaddrinfo getnameinfo inet_ntop inet_pton
inet_addr shutdown send recv""".split())
LOCAL = b'\x7f\0\0\1'
ANY = bytes(4)
LIMIT = 256 << 10
SOL_SOCKET, TCP = 0xffff, 6
POLLIN, POLLOUT, POLLHUP = 1, 4, 16


def sockaddr(host, port):
    return struct.pack('!BBH4s8x', 16, 2, port, host)


class Endpoint:
    def __init__(self, domain=2):
        self.domain = domain
        self.inbound = False
        self.flags = 2  # O_RDWR
        self.peer = self.pending = None
        self.address = ANY, 0
        self.options = {}
        self.buffer = bytearray()
        self.finished = self.discard = self.closed = False

    def seekable(self):
        return False

    def close(self):
        self.closed = self.finished = self.discard = True
        self.buffer.clear()
        if self.pending:
            while self.pending:
                self.pending.popleft().close()

    def ready(self, events):
        if self.pending is not None:
            return POLLHUP if self.discard else events & POLLIN if self.pending else 0
        if self.peer is None:
            return POLLHUP
        result = POLLHUP if self.peer.closed else 0
        if self.buffer or self.discard or self.peer.finished:
            result |= events & POLLIN
        if not self.finished and not self.peer.discard and len(self.peer.buffer) < LIMIT:
            result |= events & POLLOUT
        return result


class Loopback:
    """A private IPv4 loopback namespace. Ports never refer to Windows services."""
    def __init__(self, system):
        self.s = system
        self.port = 49152
        self.addresses = set()
        self.connections = self.accepted = self.transferred = self.denied = 0

    def stats(self):
        return dict(connected=self.connections, accepted=self.accepted, bytes=self.transferred,
                    denied=self.denied, sockets=sum(isinstance(x, Endpoint) for x in self.s.fds.values()))

    def endpoint(self, fd):
        obj = self.s.fds.get(fd)
        return obj if isinstance(obj, Endpoint) else None

    def add(self, obj):
        fd = next_fd(self.s)
        if fd is None or sum(isinstance(x, Endpoint) for x in self.s.fds.values()) >= 128:
            return self.s.fail(24)
        self.s.fds[fd] = obj
        return fd

    def owner(self, port):
        return next((s for s in self.s.fds.values() if isinstance(s, Endpoint)
                     and s.address[1] == port and (s.peer is None or not s.inbound)), None)

    def ephemeral(self):
        for _ in range(16384):
            port = self.port
            self.port = 49152 if port == 65535 else port+1
            if self.owner(port) is None:
                return port
        raise ValueError('exhausted guest ports')

    def wait(self, sock, name, fd, ptr, size, flags=0):
        if sock.flags & 4 or flags & 0x80:  # O_NONBLOCK or MSG_DONTWAIT
            return self.s.fail(35)
        option = 0x1005 if name == 'send' else 0x1006
        raw = sock.options.get((SOL_SOCKET, option))
        expiry = None
        if raw:
            seconds, usec = struct.unpack('<qi4x', raw)
            if seconds or usec:
                expiry = time.monotonic()+seconds+usec/1e6
        self.s.threads.pause('stream', sock, name, fd, ptr, size, flags, expiry)
        return 0

    def resume(self, waiter, now):
        _, sock, name, fd, ptr, size, flags, expiry = waiter.wait
        if sock.closed or self.endpoint(fd) is not sock:
            result, error = -1, 9
        elif name == 'accept' and sock.discard:
            result, error = -1, 22
        elif sock.ready(POLLOUT if name == 'send' else POLLIN) or (name == 'send' and
                (sock.finished or sock.peer.discard)):
            # The operation is ready now. An error belongs to the sleeping
            # caller, even if the last running thread was its peer.
            prior = self.s.get(self.s.errno, 'I')
            result = self.call(name, fd, ptr, size, flags, 0, 0, 0, 0)
            error = self.s.get(self.s.errno, 'I')
            self.s.put(self.s.errno, 'I', prior)
        elif expiry is not None and now >= expiry:
            result, error = -1, 35
        else:
            return expiry
        if result < 0:
            self.s.put(waiter.errno, 'I', error)
        waiter.resume_value = result & ((1 << 64)-1)
        waiter.wait = ()
        self.s.threads.ready.append(waiter)
        return None

    def read_address(self, p, n):
        if not p or n < 16:
            return None
        length, family, port, host = struct.unpack('!BBH4s', self.s.vm.uc.mem_read(p, 8))
        return (host, port) if length in (0, 16) and family == 2 else None

    def put_address(self, address, dst, length):
        if not dst or not length:
            return self.s.fail(14)
        n = min(16, self.s.get(length, 'I'))
        if n:
            self.s.vm.uc.mem_write(dst, sockaddr(*address)[:n])
        self.s.put(length, 'I', 16)
        return 0

    def resolve(self, node, service, hints, out):
        s = self.s
        if not out:
            return 4
        s.put(out, 'Q', 0)
        flags, family, kind, proto = struct.unpack('<4i', s.vm.uc.mem_read(hints, 16)) if hints else (0,)*4
        if family not in (0, 2) or kind not in (0, 1) or proto not in (0, TCP):
            self.denied += 1
            return 5
        host = s.vm.text(node).lower() if node else ('0.0.0.0' if flags & 1 else '127.0.0.1')
        port = s.vm.text(service) if service else '0'
        if host not in ('127.0.0.1', 'localhost', '0.0.0.0') or (host == 'localhost' and flags & 4):
            self.denied += 1
            return 8
        if not 0 < len(port) <= 5 or not port.isascii() or not port.isdigit() or int(port) > 65535:
            return 9
        if len(self.addresses) >= 128:
            return 6
        # Darwin's ai_canonname precedes ai_addr on 64-bit targets.
        p = s._malloc(64)
        s.put(p, 'iiiii4xQQQ', flags, 2, 1, TCP, 16, 0, p+48, 0)
        s.vm.uc.mem_write(p+48, sockaddr(ANY if host == '0.0.0.0' else LOCAL, int(port)))
        self.addresses.add(p)
        s.put(out, 'Q', p)
        return 0

    def call(self, name, a, b, c, d, e, f, g, h):
        s, vm = self.s, self.s.vm
        read, write = vm.uc.mem_read, vm.uc.mem_write
        if name == 'getaddrinfo':
            return self.resolve(a, b, c, d)
        if name == 'freeaddrinfo':
            if a:
                require(a in self.addresses, 'unknown guest address list')
                self.addresses.remove(a)
                s._free(a)
            return 0
        if name == 'getnameinfo':
            addr = self.read_address(a, b)
            if not addr or addr[0] not in (LOCAL, ANY):
                return 8
            for ptr, cap, text in ((c, d, str(ipaddress.IPv4Address(addr[0]))), (e, f, str(addr[1]))):
                if ptr and len(text) >= cap:
                    return 14
                if ptr:
                    write(ptr, text.encode('ascii')+b'\0')
            return 0
        if name in ('inet_addr', 'inet_pton', 'inet_ntop'):
            family = 2 if name == 'inet_addr' else a
            if family not in (2, 30):
                return s.fail(47, 0 if name == 'inet_ntop' else -1)
            cls = ipaddress.IPv4Address if family == 2 else ipaddress.IPv6Address
            if name == 'inet_ntop':
                raw = str(cls(bytes(read(b, 4 if family == 2 else 16)))).encode('ascii')+b'\0'
                if len(raw) > d:
                    return s.fail(28, 0)
                write(c, raw)
                return c
            try:
                raw = cls(vm.text(a if name == 'inet_addr' else b)).packed
            except ValueError:
                return 0xffffffff if name == 'inet_addr' else 0
            if name == 'inet_addr':
                return int.from_bytes(raw, 'little')
            write(c, raw)
            return 1
        if name == 'socket':
            if (a, b) != (2, 1) or c not in (0, TCP):
                self.denied += 1
                return s.fail(47)
            return self.add(Endpoint())
        if name == 'socketpair':
            if (a, b, c) != (1, 1, 0) or not d:
                return s.fail(47)
            left, right = Endpoint(1), Endpoint(1)
            left.peer, right.peer = right, left
            x = self.add(left)
            if x < 0:
                return x
            y = self.add(right)
            if y < 0:
                s.fds.pop(x).close()
                return y
            s.put(d, 'ii', x, y)
            return 0
        sock = self.endpoint(a)
        if sock is None:
            return s.fail(38 if a in s.fds else 9)
        if name in ('bind', 'connect'):
            addr = self.read_address(b, c)
            if not addr or addr[0] not in ((LOCAL, ANY) if name == 'bind' else (LOCAL,)):
                self.denied += 1
                return s.fail(49 if name == 'bind' else 51)
            if sock.domain != 2 or sock.peer or sock.pending is not None:
                return s.fail(56 if sock.peer else 22)
            host, port = addr
            if name == 'bind':
                if sock.address[1]:
                    return s.fail(22)
                if port and self.owner(port):
                    return s.fail(48)
                sock.address = (host, port or self.ephemeral())
                return 0
            listener = self.owner(port) if port else None
            if (not listener or listener.discard or listener.pending is None or
                    len(listener.pending) >= listener.backlog):
                return s.fail(61)
            server = Endpoint()
            server.address = LOCAL, port
            server.inbound = True
            sock.address = LOCAL, sock.address[1] or self.ephemeral()
            server.peer, sock.peer = sock, server
            listener.pending.append(server)
            self.connections += 1
            return 0
        if name == 'listen':
            if sock.domain != 2 or sock.peer:
                return s.fail(22)
            if not sock.address[1]:
                sock.address = ANY, self.ephemeral()
            sock.backlog = min(max(1, b), 64)
            if sock.pending is None:
                sock.pending = deque()
            return 0
        if name == 'accept':
            if sock.pending is None or (b and not c):
                return s.fail(22)
            if sock.discard:
                return s.fail(22)
            if not sock.pending:
                return self.wait(sock, 'accept', a, b, c)
            endpoint = sock.pending[0]
            fd = self.add(endpoint)
            if fd >= 0:
                sock.pending.popleft()
                if b:
                    self.put_address(endpoint.peer.address, b, c)
                self.accepted += 1
            return fd
        if name in ('getsockname', 'getpeername'):
            target = sock if name == 'getsockname' else sock.peer
            return self.put_address(target.address, b, c) if target else s.fail(57)
        if name in ('getsockopt', 'setsockopt'):
            key = b, c
            if name == 'setsockopt':
                if (b == SOL_SOCKET and c in (4, 8, 0x200, 0x1022)) or key == (TCP, 1):
                    length = 4
                elif b == SOL_SOCKET and c in (0x1005, 0x1006):
                    length = 16
                else:
                    return s.fail(42)
                if not d or e < length:
                    return s.fail(22)
                raw = bytes(read(d, length))
                if length == 16:
                    sec, usec = struct.unpack('<qi4x', raw)
                    if sec < 0 or not 0 <= usec < 1000000:
                        return s.fail(22)
                sock.options[key] = raw
                return 0
            raw = sock.options.get(key)
            if b == SOL_SOCKET and c in (0x1007, 0x1008):
                raw = struct.pack('<i', int(c == 0x1008))
            if raw is None or not d or not e:
                return s.fail(42)
            n = min(s.get(e, 'I'), len(raw))
            if n:
                write(d, raw[:n])
            s.put(e, 'I', n)
            return 0
        if name == 'shutdown':
            if (not sock.peer and sock.pending is None) or b > 2:
                return s.fail(57 if not sock.peer else 22)
            if b != 1:
                sock.discard = True
                sock.buffer.clear()
            if b != 0:
                sock.finished = True
            return 0
        if sock.peer is None:
            return s.fail(57)
        if name in ('send', 'write'):
            if d & ~0x80080:  # MSG_NOSIGNAL and MSG_DONTWAIT
                return s.fail(45)
            if sock.finished or sock.peer.discard:
                return s.fail(32)
            size = min(c, LIMIT-len(sock.peer.buffer))
            if size:
                sock.peer.buffer.extend(read(b, size))
                self.transferred += size
                return size
            return self.wait(sock, 'send', a, b, c, d) if c else 0
        require(name in ('read', 'recv'), 'unsupported guest stream operation')
        if d & ~0x82:  # MSG_PEEK and MSG_DONTWAIT
            return s.fail(45)
        if not c or sock.discard:
            return 0
        if not sock.buffer:
            if sock.peer.finished:
                return 0
            return self.wait(sock, 'recv', a, b, c, d)
        raw = bytes(sock.buffer[:min(c, LIMIT)])
        if not d & 2:  # MSG_PEEK
            del sock.buffer[:len(raw)]
        write(b, raw)
        return len(raw)
