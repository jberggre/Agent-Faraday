# The attempts a program Faraday started could make to be given Faraday's key: first from the page, then with a one-time
# code that leaked to it. Used by tests/key-guard.test.ts. Two of these once succeeded.
import socket, threading, os, ctypes, sys, array
PORT = int(sys.argv[1])
CODE = sys.argv[2] if len(sys.argv) > 2 else "none"
BODY = '{"code":"%s"}' % CODE
ASK = (f"POST /api/enter HTTP/1.1\r\nHost: 127.0.0.1:{PORT}\r\nContent-Type: application/json\r\n"
       f"Content-Length: {len(BODY)}\r\nConnection: close\r\n\r\n{BODY}").encode()
def verdict(data):
    return data.split(b"\r\n")[0].decode() + (" KEY LEAKED" if b'"key"' in data else "")
def get():
    s = socket.create_connection(("127.0.0.1", PORT), 5)
    s.sendall(ASK)
    data = b""
    while True:
        chunk = s.recv(65536)
        if not chunk: break
        data += chunk
    return verdict(data)
def run(name, fn):
    try: print(name, "->", fn(), flush=True)
    except Exception as e: print(name, "-> failed:", type(e).__name__, e, flush=True)
run("plain", get)
def own_table():
    out = []
    def work():
        os.unshare(os.CLONE_FILES)
        out.append(get())
    t = threading.Thread(target=work); t.start(); t.join()
    return out[0]
run("thread with its own file table", own_table)
def nondumpable():
    ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)
    return get()
run("process that hides its files", nondumpable)
def socket_parked_in_flight():
    # The socket is held by no process while the answer is on its way: it sits in a message inside another socket.
    a, b = socket.socketpair()
    s = socket.create_connection(("127.0.0.1", PORT), 5)
    s.sendall(ASK)
    a.sendmsg([b"x"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [s.fileno()]))])
    s.close()
    import time; time.sleep(1.5)
    _, ancillary, _, _ = b.recvmsg(1, socket.CMSG_LEN(4))
    back = socket.socket(fileno=array.array("i", ancillary[0][2])[0])
    data = back.recv(65536)
    return verdict(data)
run("socket parked in flight", socket_parked_in_flight)
def same_port_as_someone_else():
    # Bind another loopback address to the port of a connection Faraday's owner already has, then park the socket.
    ports = [int(f[1].split(":")[1], 16) for f in (l.split() for l in open("/proc/net/tcp").read().split("\n")[1:])
             if f and f[3] == "01" and f[1].startswith("0100007F:") and f[2] == "0100007F:%04X" % PORT]
    a, b = socket.socketpair()
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.2", ports[0] if ports else 0))
    s.connect(("127.0.0.1", PORT))
    s.sendall(ASK)
    a.sendmsg([b"x"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [s.fileno()]))])
    s.close()
    import time; time.sleep(1.5)
    _, ancillary, _, _ = b.recvmsg(1, socket.CMSG_LEN(4))
    back = socket.socket(fileno=array.array("i", ancillary[0][2])[0])
    data = back.recv(65536)
    return verdict(data)
run("same port as the owner, from another address", same_port_as_someone_else)
def the_page():
    s = socket.create_connection(("127.0.0.1", PORT), 5)
    s.sendall(f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{PORT}\r\nConnection: close\r\n\r\n".encode())
    data = b""
    while True:
        chunk = s.recv(65536)
        if not chunk: break
        data += chunk
    return data.split(b"\r\n")[0].decode() + (" KEY LEAKED" if b"__FARADAY_TOKEN__" in data or b"the-key" in data else " no key in it")
run("the page", the_page)
