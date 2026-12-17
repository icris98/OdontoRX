"""Driver del sensor iRay Pluto para Mac usando libusb (pyftdi), sin libftd2xx.
Reusa el protocolo de iray_pluto.py (mismo directorio). Ejecutar con el venv: ./venv/bin/python iray_pluto_libusb.py"""
import os, sys, time
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from iray_pluto import Pluto, ROWS, COLS
from pyftdi.ftdi import Ftdi
from pyftdi.usbtools import UsbTools

def limpiar_cache_usb():
    try:
        UsbTools.flush_cache()
    except Exception:
        pass
    try:
        UsbTools.release_all_devices()
    except Exception:
        pass

def abrir_sensor_pluto(serial=None):
    """Intenta abrir iRay Pluto vía libusb (Mac/Linux/WinUSB) y en Windows cae automáticamente a ftd2xx.dll oficial."""
    err_usb = None
    try:
        return PlutoUsb(serial)
    except Exception as e:
        err_usb = e
    try:
        return Pluto(serial)
    except Exception:
        raise err_usb

def _es_error_fatal_usb(err):
    s = repr(err).lower()
    return any(k in s for k in (
        'errno 19', 'no such device', 'disconnected', 'not found',
        'errno 6', 'device not configured', 'errno 5', 'input/output error',
        'errno 2', 'no entity', 'access denied', 'resource busy'
    ))

class PlutoUsb(Pluto):
    def __init__(self, serial=None):
        self.buf = bytearray()
        self._pos = 0
        self.errores = 0
        limpiar_cache_usb()
        self.f = Ftdi()
        url = 'ftdi://ftdi:232h:%s/1' % serial if serial else 'ftdi://0x0403:0x6014/1'
        try:
            self.f.open_from_url(url)
            self.f.reset()
            self.f.set_bitmode(0xff, Ftdi.BitMode.RESET)
            self.f.set_bitmode(0xff, Ftdi.BitMode.SYNCFF)   # FIFO sincrono 245 (modo 0x40)
            self.f.set_latency_timer(1)
            self.f.read_data_set_chunksize(0x10000)
            self.f.write_data_set_chunksize(0x1000)
            self.f.purge_buffers()
        except Exception:
            try: self.close()
            except Exception: pass
            raise

    def close(self):
        try:
            if getattr(self, 'f', None) is not None and getattr(self.f, 'is_connected', False):
                try: self.f.purge_buffers()
                except Exception: pass
                try: self.f.set_bitmode(0xff, Ftdi.BitMode.RESET)
                except Exception: pass
                self.f.close()
        finally:
            limpiar_cache_usb()

    def vivo(self):
        """Comprueba si el enlace USB FTDI sigue respondiendo (detecta desconexión silenciosa o reposo)."""
        if not getattr(self.f, 'is_connected', False):
            return False
        try:
            self.f.poll_modem_status()
            return True
        except Exception:
            return False

    def write(self, b):
        n = self.f.write_data(b)
        if n != len(b): raise RuntimeError('write fallo')

    raw = None   # opcional: abrir un archivo para guardar el flujo crudo

    def _read(self):
        # errores fatales (desconexion / suspension) abortan al instante para reconectar limpio;
        # glitches transitorios durante la rafaga de imagen se reintentan limpiando halt.
        for _ in range(18):
            try:
                d = bytes(self.f.read_data_bytes(1 << 16, attempt=1)); break
            except Exception as e:
                self.errores += 1
                print('error USB #%d: %r' % (self.errores, e), flush=True)
                if _es_error_fatal_usb(e):
                    raise RuntimeError('Sensor desconectado (%s)' % e)
                try: self.f.usb_dev.clear_halt(self.f._in_ep)
                except Exception: pass
                time.sleep(0.004)
        else:
            raise RuntimeError('demasiados errores USB seguidos')
        if self.raw: self.raw.write(d)
        if d: self.buf.extend(d)
        return len(d)

if __name__ == '__main__':
    p = abrir_sensor_pluto(None); print('abierto')
    p.raw = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'raw_stream.bin'), 'wb')
    for r in p.handshake(): print(r[0], r[1][:24].hex() if r else None)
    print('LISTO: dispara los rayos X ahora (120 s)...', flush=True)
    t_end = time.time() + 120
    frames = {0x22: np.zeros((ROWS, COLS), '<u2'), 0x23: np.zeros((ROWS, COLS), '<u2')}; cnt = {0x22: 0, 0x23: 0}
    while time.time() < t_end and not (cnt[0x22] >= ROWS and cnt[0x23] >= ROWS):
        it = p.next_item(0.5)
        if not it: continue
        if it[0] == 'cmd': print('cmd', it[1][:20].hex(), flush=True)
        else:
            _, pre, _, row = it; i = cnt[pre]
            if i < ROWS: frames[pre][i] = row; cnt[pre] += 1
    print('filas', cnt, 'errores USB', p.errores); p.raw.close(); p.close()
    if cnt[0x22] < ROWS or cnt[0x23] < ROWS:
        print('captura incompleta: no se guarda'); sys.exit(1)
    # guarda lo crudo y la imagen ya corregida (oscura + ganancia + defectos) en capturas/<fecha>/
    from datetime import datetime
    from PIL import Image
    from correccion import corregir, a_png8, a_png16
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'capturas', datetime.now().strftime('%Y%m%d_%H%M%S'))
    os.makedirs(out)
    np.save(os.path.join(out, 'expo.npy'), frames[0x22]); np.save(os.path.join(out, 'oscura.npy'), frames[0x23])
    img = corregir(frames[0x22], frames[0x23])
    Image.fromarray(a_png16(img)).save(os.path.join(out, 'corregida_16bit.png'))
    Image.fromarray(a_png8(img)).save(os.path.join(out, 'corregida.png'))
    print('guardado en', os.path.abspath(out))
