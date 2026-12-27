#!/usr/bin/env python3
"""Checks light commands against a simulated LAN strip that keeps reporting "off" when only its brightness or color is set.

Needs no accounts, broker or real lights: unshare -rnm scripts/test-lan-power.py target/debug/govee
"""
import json, os, socket, struct, subprocess, sys, tempfile, threading, time

ID, IP, SKU = 'AA:BB:CC:DD:EE:FF:00:11', '127.0.0.5', 'H618F'
TOPIC = 'AABBCCDDEEFF0011'
strip = {'onOff': 0, 'brightness': 50, 'color': {'r': 0, 'g': 0, 'b': 0}, 'colorTemInKelvin': 6535}
turns, published, clients = [], [], []


def fake_strip(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind((IP, port))
    while True:
        data, peer = s.recvfrom(4096); m = json.loads(data)['msg']; cmd, d = m['cmd'], m['data']; reply = None
        if cmd == 'scan':
            reply = {'ip': IP, 'device': ID, 'sku': SKU, 'bleVersionHard': '1', 'bleVersionSoft': '1', 'wifiVersionHard': '1', 'wifiVersionSoft': '1'}
        elif cmd == 'devStatus': reply = strip
        elif cmd == 'turn': strip['onOff'] = d['value']; turns.append(d['value'])
        elif cmd == 'brightness': strip['brightness'] = d['value']
        elif cmd == 'colorwc': strip.update(color=d['color'], colorTemInKelvin=d['colorTemInKelvin'])
        if reply: s.sendto(json.dumps({'msg': {'cmd': cmd, 'data': reply}}).encode(), (peer[0], 4002))


def no_such_name():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(('127.0.0.1', 53))
    while True:
        q, peer = s.recvfrom(4096); s.sendto(q[:2] + b'\x81\x83' + q[4:6] + b'\0' * 6 + q[12:], peer)


def packet(kind, body):
    n, size = len(body), b''
    while True:
        n, b = divmod(n, 128); size += bytes([b | (128 if n else 0)])
        if not n: return bytes([kind]) + size + body


def publish(topic, payload):
    for c in clients: c.sendall(packet(0x30, struct.pack('>H', len(topic)) + topic.encode() + payload.encode()))


def broker_client(c):
    f = c.makefile('rb')
    while head := f.read(1):
        n = shift = 0
        while True:
            b = f.read(1)[0]; n |= (b & 127) << shift; shift += 7
            if b < 128: break
        body, kind = f.read(n), head[0] >> 4
        if kind == 1: c.sendall(b'\x20\x02\0\0'); clients.append(c)
        elif kind == 8: c.sendall(b'\x90\x03' + body[:2] + b'\0')
        elif kind == 12: c.sendall(b'\xd0\0')
        elif kind == 3:
            t = struct.unpack('>H', body[:2])[0]; topic, rest = body[2:2 + t].decode(), body[2 + t:]
            if head[0] & 6: c.sendall(b'\x40\x02' + rest[:2]); rest = rest[2:]
            published.append((time.time(), topic, rest.decode(errors='replace')))


def broker():
    s = socket.create_server(('127.0.0.1', 1883))
    while True: threading.Thread(target=broker_client, args=(s.accept()[0],), daemon=True).start()


with tempfile.NamedTemporaryFile('w', delete=False) as f: f.write('nameserver 127.0.0.1\n')
subprocess.run(['ip', 'link', 'set', 'lo', 'up'], check=True)
subprocess.run(['mount', '--bind', f.name, os.path.realpath('/etc/resolv.conf')], check=True)
for target, args in ((no_such_name, ()), (fake_strip, (4001,)), (fake_strip, (4003,)), (broker, ())):
    threading.Thread(target=target, args=args, daemon=True).start()
time.sleep(.2)
binary, work = os.path.abspath(sys.argv[1]), tempfile.mkdtemp()
env = {'PATH': os.environ['PATH'], 'HOME': work, 'XDG_CACHE_HOME': work}
log = open(work + '/log', 'w')
app = subprocess.Popen([binary, 'serve', '--no-multicast', '--scan', IP, '--mqtt-host', '127.0.0.1', '--mqtt-port', '1883'], cwd=work, env=env, stdout=log, stderr=log)
failed = 0
try:
    end = time.time() + 40
    while time.time() < end and not strip['onOff']: publish(f'gv2mqtt/light/{TOPIC}/command', '{"state":"ON"}'); time.sleep(1)
    time.sleep(2)

    def case(name, before, commands, want_on, want_turns=None):
        global failed
        publish(f'gv2mqtt/light/{TOPIC}/command', json.dumps({'state': 'ON' if before else 'OFF'})); time.sleep(1)
        turns.clear(); start, mark = time.time(), len(published)
        for c in commands:
            if callable(c): c()
            else: publish(f'gv2mqtt/light/{TOPIC}/command', json.dumps(c)); time.sleep(.15)
        time.sleep(1)
        seen = [(round(at - start, 2), json.loads(p)['state']) for at, t, p in published[mark:] if t.startswith('gv2mqtt/light/') and t.endswith('/state') and p.startswith('{')]
        ok = bool(strip['onOff']) == want_on and bool(seen) and seen[-1][1] == ('ON' if want_on else 'OFF') and (want_turns is None or turns == want_turns)
        failed += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {name}: strip on={strip['onOff']} turns={turns} reported={seen}")

    def off_elsewhere(): strip['onOff'] = 0
    white = {'state': 'ON', 'brightness': 100, 'color_temp': 153}
    case('off, brightness', False, [{'state': 'ON', 'brightness': 100}], True, [1])
    case('off, white preset', False, [white], True, [1])
    case('off, color', False, [{'state': 'ON', 'color': {'r': 255, 'g': 105, 'b': 180}}], True, [1])
    case('off, slider drag', False, [{'state': 'ON', 'brightness': b} for b in (5, 30, 80, 100)], True, [1])
    case('on, brightness', True, [{'state': 'ON', 'brightness': 40}], True, [])
    case('switched off elsewhere, brightness', True, [off_elsewhere, {'state': 'ON', 'brightness': 60}], True, [1])
    case('drag down, off', True, [{'state': 'ON', 'brightness': 5}, {'state': 'OFF'}], False, [0])
finally:
    app.terminate(); app.wait(10)
    if failed or len(published) == 0: print('--- log\n' + '\n'.join(open(work + '/log').read().splitlines()[-25:]))
sys.exit(bool(failed))
