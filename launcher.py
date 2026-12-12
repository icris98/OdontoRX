"""Lanzador de escritorio para OdontoRX (Mac y Windows).
Arranca el servidor local + hilos de sensor/carpeta en un puerto libre y abre ventana nativa o navegador."""
import os
import secrets
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

BASE_DIR = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE_DIR, 'visor'))
sys.path.insert(0, os.path.join(BASE_DIR, 'mac'))


def elegir_puerto(inicial=5055):
    for p in range(inicial, inicial + 30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(('127.0.0.1', p)) != 0:
                return p
    return inicial


def _esperar_servidor(url, segs=12.0):
    t0 = time.monotonic()
    req = urllib.request.Request(url + '/api/estado', headers={'X-RX-Token': os.environ.get('RX_TOKEN', '')})
    while time.monotonic() - t0 < segs:
        try:
            with urllib.request.urlopen(req, timeout=1.0) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.12)
    return False


def main():
    solo_servidor = '--server-only' in sys.argv or os.environ.get('RX_SOLO_SERVIDOR') == '1'
    puerto = int(os.environ.get('RX_PUERTO', elegir_puerto(5055)))
    url = f'http://127.0.0.1:{puerto}'
    # Clave de esta sesion: la conocen solo este proceso y la ventana que abre (ver visor/app.py).
    os.environ.setdefault('RX_TOKEN', secrets.token_urlsafe(32))

    from app import app, iniciar_servicios, _al_salir, url_de_entrada  # noqa: E402
    entrada = url_de_entrada(puerto)
    iniciar_servicios()

    if solo_servidor:
        app.run('127.0.0.1', puerto, threaded=True, use_reloader=False)
        return

    # Modo ventana nativa con pywebview (Windows Edge WebView2 / escritorio) con respaldo a navegador
    try:
        if os.environ.get('RX_NAVEGADOR') == '1':
            raise ImportError('forzado navegador')
        import webview  # type: ignore

        srv = threading.Thread(
            target=lambda: app.run('127.0.0.1', puerto, threaded=True, use_reloader=False),
            daemon=True,
        )
        srv.start()
        _esperar_servidor(url, 12.0)
        webview.create_window(
            'OdontoRX',
            entrada,
            width=1460,
            height=920,
            min_size=(1024, 680),
            background_color='#0A0A0A',
        )
        webview.start()
        _al_salir()
        return
    except Exception:
        pass

    def abrir_nav():
        _esperar_servidor(url, 10.0)
        webbrowser.open(entrada)

    threading.Thread(target=abrir_nav, daemon=True).start()
    app.run('127.0.0.1', puerto, threaded=True, use_reloader=False)


if __name__ == '__main__':
    main()
