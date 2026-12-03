"""Translate actual loopback HTTP response events into fixed local webhook calls."""
import socket
import subprocess
import sys
import threading
import time

SOCKET = '/run/chartwatch-outage/events.sock'


def post(event):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(45)
        client.connect(SOCKET)
        client.sendall(f'POST /events/{event} HTTP/1.0\r\nContent-Length: 0\r\n\r\n'.encode())
        if b' 204 ' not in client.recv(128):
            raise RuntimeError('Local webhook rejected event')


def watch(classification, event):
    # Only IPv4 loopback backend response packets starting with HTTP/1.
    # Kernel checks the first status digit. tcpdump emits metadata only.
    offset = '((tcp[12] & 0xf0) >> 2)'
    expr = (f'tcp src port 18765 and src host 127.0.0.1 and tcp[{offset}:4] = 0x48545450 '
            f'and tcp[{offset}+4:2] = 0x2f31 and tcp[{offset}+9] = {ord(classification)}')
    cmd = ['/usr/bin/tcpdump','-i','lo','-p','-n','-q','-l','-s','80',expr]
    last = 0.
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as process:
        for _ in process.stdout:
            now = time.monotonic()
            if now - last >= 2:
                post(event)
                last = now
    raise RuntimeError('Response event stream ended')


if __name__ == '__main__':
    if sys.argv[1] == 'service-down':
        post('service-down')
    else:
        watch(*{'failure':('5','http-5xx'), 'success':('2','http-ok')}[sys.argv[1]])
