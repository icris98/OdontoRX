"""Driver propio para el sensor iRay Pluto (FT232H, FIFO sincrono). Solo usa ftd2xx (D2XX): mismo codigo en Windows y Mac."""
import ctypes, os, sys, time, struct, secrets
import numpy as np

ROWS, COLS, PKT = 1650, 1200, 2418
HEAD = b'\x55\xab\x00\x00\x55'

def _lib():
    if sys.platform == 'win32': return ctypes.WinDLL('ftd2xx.dll')
    for n in ('/usr/local/lib/libftd2xx.dylib', 'libftd2xx.dylib', '/opt/homebrew/lib/libftd2xx.dylib', 'libftd2xx.so'):
        try: return ctypes.CDLL(n)
        except OSError: pass
    raise OSError('falta libftd2xx')

class Pluto:
    def __init__(self, serial=None):
        self.d = _lib(); self.h = ctypes.c_void_p(); self.buf = bytearray(); self._pos = 0
        if serial: r = self.d.FT_OpenEx(serial.encode(), 1, ctypes.byref(self.h))
        else: r = self.d.FT_Open(0, ctypes.byref(self.h))
        if r: raise RuntimeError('FT_Open fallo %d (cierra iRay DR)' % r)
        h = self.h; c = self.d
        for r in (c.FT_ResetDevice(h), c.FT_SetBitMode(h, 0xff, 0x00), c.FT_SetBitMode(h, 0xff, 0x40),
                  c.FT_SetLatencyTimer(h, 1), c.FT_SetUSBParameters(h, 0x10000, 0x1000), c.FT_SetTimeouts(h, 100, 100)):
            if r: raise RuntimeError('config FTDI fallo %d' % r)
        c.FT_Purge(h, 3)

    def close(self):
        try:
            if getattr(self, 'h', None):
                self.d.FT_Close(self.h)
                self.h = None
        except Exception:
            pass

    def purge_buffers(self):
        try:
            if getattr(self, 'h', None):
                self.d.FT_Purge(self.h, 3)
        except Exception:
            pass

    def vivo(self):
        if not getattr(self, 'h', None):
            return False
        q = ctypes.c_uint32()
        return self.d.FT_GetQueueStatus(self.h, ctypes.byref(q)) == 0

    def write(self, b):
        n = ctypes.c_uint32(); r = self.d.FT_Write(self.h, b, len(b), ctypes.byref(n))
        if r or n.value != len(b): raise RuntimeError('write fallo')

    def _read(self):
        q = ctypes.c_uint32()
        self.d.FT_GetQueueStatus(self.h, ctypes.byref(q))
        if q.value == 0: return 0
        m = min(q.value, 1 << 20); b = ctypes.create_string_buffer(m); n = ctypes.c_uint32()
        self.d.FT_Read(self.h, b, m, ctypes.byref(n))
        if n.value: self.buf.extend(b.raw[:n.value])
        return n.value

    def next_item(self, timeout=1.0):
        """Devuelve ('cmd', bytes) | ('img', 0x22|0x23, fila, np.uint16[1200]) | None."""
        t = time.monotonic() + timeout
        while True:
            buf = self.buf; pos = self._pos; nbuf = len(buf)
            while nbuf - pos >= 2:
                b0 = buf[pos]
                if buf[pos + 1] == 0xab and b0 in (0x55, 0x22, 0x23):
                    break
                nxt = buf.find(0xab, pos + 2)
                if nxt == -1:
                    pos = nbuf - 1
                    break
                pos = nxt - 1
            if pos > 65536 and pos >= (nbuf >> 1):
                del buf[:pos]; pos = 0; nbuf = len(buf)
            self._pos = pos
            rem = nbuf - pos
            if rem >= 7 and buf[pos] == 0x55:
                ln = (buf[pos + 5] << 8) | buf[pos + 6]; tot = 9 + ln
                if rem >= tot:
                    pkt = bytes(buf[pos:pos + tot]); self._pos = pos + tot
                    return ('cmd', pkt)
            elif rem >= PKT and buf[pos] in (0x22, 0x23):
                pre = buf[pos]; fila = buf[pos + 11]
                row = np.frombuffer(buf, '<u2', count=COLS, offset=pos + 16).copy()
                self._pos = pos + PKT
                return ('img', pre, fila, row)
            got = self._read()
            if got: continue
            if time.monotonic() > t: return None
            time.sleep(0.001)

    # --- apretón de manos tal como lo hace iRay ---
    def handshake(self):
        self.write(bytes.fromhex('55ab0000550005000065016400aa'));  r1 = self.next_item(1)
        self.write(bytes.fromhex('55ab0000550005010075000000aa'));  r2 = self.next_item(1)
        tok = secrets.token_bytes(4)
        self.write(bytes.fromhex('55ab00005500280200c102') + tok + b'\x00' * 33 + b'\xaa'); r3 = self.next_item(1)
        return r1, r2, r3

if __name__ == '__main__':
    p = Pluto(None); print('abierto')
    for r in p.handshake(): print(r[0], r[1][:24].hex() if r else None)
    print('LISTO: dispara los rayos X ahora (120 s)...', flush=True)
    t_end = time.time() + 120; frames = {0x22: np.zeros((ROWS, COLS), '<u2'), 0x23: np.zeros((ROWS, COLS), '<u2')}; cnt = {0x22: 0, 0x23: 0}
    while time.time() < t_end and not (cnt[0x22] >= ROWS and cnt[0x23] >= ROWS):
        it = p.next_item(0.5)
        if not it: continue
        if it[0] == 'cmd': print('cmd', it[1][:20].hex(), flush=True)
        else:
            _, pre, _, row = it; i = cnt[pre]
            if i < ROWS: frames[pre][i] = row; cnt[pre] += 1
    print('filas', cnt); p.close()
    out = os.path.dirname(os.path.abspath(__file__))
    np.save(os.path.join(out, 'A.npy'), frames[0x22]); np.save(os.path.join(out, 'B.npy'), frames[0x23])
