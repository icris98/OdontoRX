"""Lanzador de escritorio para Visor RX (Mac y Windows).
Arranca el servidor local en un puerto libre (5055 por defecto) y abre el visor automáticamente."""
import os
import socket
import sys
import threading
import time
import webbrowser

BASE_DIR = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE_DIR, 'visor'))
sys.path.insert(0, os.path.join(BASE_DIR, 'mac'))


def elegir_puerto(inicial=5055):
    for p in range(inicial, inicial + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(('127.0.0.1', p)) != 0:
                return p
    return inicial


def main():
    puerto = int(os.environ.get('RX_PUERTO', elegir_puerto(5055)))
    url = f'http://127.0.0.1:{puerto}'

    def abrir_nav():
        time.sleep(1.1)
        webbrowser.open(url)

    threading.Thread(target=abrir_nav, daemon=True).start()

    from app import app  # noqa: E402
    app.run('127.0.0.1', puerto, threaded=True, use_reloader=False)


if __name__ == '__main__':
    main()
