"""Pruebas de la verificacion de firma de las actualizaciones."""
import base64, io, json, os, sys

import pytest

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(AQUI, '..', 'visor'))
pytest.importorskip('cryptography')
import firma  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402


def _claves():
    k = Ed25519PrivateKey.generate()
    raw = serialization.Encoding.Raw
    priv = base64.b64encode(k.private_bytes(raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())).decode()
    pub = base64.b64encode(k.public_key().public_bytes(raw, serialization.PublicFormat.Raw)).decode()
    return priv, pub


def test_firma_valida():
    priv, pub = _claves()
    sig = firma.firmar(priv, 'OdontoRX-macOS.dmg', b'instalador')
    assert firma.verificar(pub, 'odontorx-macos.dmg', b'instalador', sig)


def test_archivo_alterado_no_pasa():
    priv, pub = _claves()
    sig = firma.firmar(priv, 'OdontoRX-macOS.dmg', b'instalador')
    assert not firma.verificar(pub, 'OdontoRX-macOS.dmg', b'instalador!', sig)


def test_firma_de_otro_archivo_no_sirve():
    priv, pub = _claves()
    sig = firma.firmar(priv, 'style-override.css', b'x')
    assert not firma.verificar(pub, 'OdontoRX-Windows.exe', b'x', sig)


def test_otra_clave_no_pasa():
    priv, _ = _claves()
    _, otra_pub = _claves()
    sig = firma.firmar(priv, 'a.css', b'x')
    assert not firma.verificar(otra_pub, 'a.css', b'x', sig)


def test_sin_clave_o_sin_firma_no_pasa():
    priv, pub = _claves()
    sig = firma.firmar(priv, 'a.css', b'x')
    assert not firma.verificar('', 'a.css', b'x', sig)
    assert not firma.verificar(pub, 'a.css', b'x', '')
    assert not firma.verificar(pub, 'a.css', b'x', 'basura')


# ---------- endpoint /api/actualizacion con GitHub simulado ----------

@pytest.fixture()
def rx(app_mod, monkeypatch):
    priv, pub = _claves()
    monkeypatch.setattr(app_mod, 'APP_VERSION', '1.2.0')
    monkeypatch.setattr(app_mod, 'FIRMA_PUBLICA', pub)
    archivos = {}

    def release(ver, css, firmar_css=True, sig_css=None):
        archivos.clear()
        archivos['https://x/style-override.css'] = css
        assets = [{'name': 'style-override.css', 'browser_download_url': 'https://x/style-override.css'}]
        if firmar_css:
            archivos['https://x/style-override.css.sig'] = (sig_css or firma.firmar(priv, 'style-override.css', css)).encode()
            assets.append({'name': 'style-override.css.sig', 'browser_download_url': 'https://x/style-override.css.sig'})
        monkeypatch.setattr(app_mod, '_ultima_release', lambda: {'tag_name': 'v' + ver, 'assets': assets})

    def http_get(url, limite, timeout=6):
        return archivos[url]
    monkeypatch.setattr(app_mod, '_http_get', http_get)
    css_cache = os.path.join(app_mod.DATOS, app_mod._CSS_FIRMADO)
    if os.path.exists(css_cache):
        os.remove(css_cache)
    return app_mod, release


def _get(mod):
    return mod.app.test_client().get('/api/actualizacion', headers={'X-RX-Token': mod.RX_TOKEN}).get_json()


def test_css_firmado_se_aplica(rx):
    mod, release = rx
    release('1.2.1', b'body{color:red}')
    r = _get(mod)
    assert r['estiloAuto'] is True and 'color:red' in r['estiloCss']


def test_css_sin_firma_no_se_aplica(rx):
    mod, release = rx
    release('1.2.1', b'body{display:none}', firmar_css=False)
    r = _get(mod)
    assert r['estiloAuto'] is False and r['estiloCss'] == ''


def test_css_con_firma_falsa_no_se_aplica(rx):
    mod, release = rx
    priv_ajena, _ = _claves()
    release('1.2.1', b'body{display:none}', sig_css=firma.firmar(priv_ajena, 'style-override.css', b'body{display:none}'))
    r = _get(mod)
    assert r['estiloAuto'] is False and r['estiloCss'] == ''


def test_version_mayor_pide_confirmacion_y_sin_instalador_firmado_no_se_ofrece(rx):
    mod, release = rx
    release('2.0.0', b'')
    r = _get(mod)
    assert r['nueva'] and r['importante'] and r['instalable'] is False


# ---------- descarga del instalador ----------

class _Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): self.close()


@pytest.fixture()
def instalar(app_mod, monkeypatch, tmp_path):
    priv, pub = _claves()
    monkeypatch.setattr(app_mod, 'APP_VERSION', '1.2.0')
    monkeypatch.setattr(app_mod, 'FIRMA_PUBLICA', pub)
    monkeypatch.setattr(app_mod, '_nombre_instalador', lambda: 'odontorx-macos.dmg')
    monkeypatch.setenv('HOME', str(tmp_path))
    (tmp_path / 'Downloads').mkdir()
    abiertos = []
    monkeypatch.setattr(app_mod, '_abrir_instalador', abiertos.append)

    def preparar(contenido, firma_txt):
        assets = [{'name': 'OdontoRX-macOS.dmg', 'browser_download_url': 'https://x/dmg'},
                  {'name': 'OdontoRX-macOS.dmg.sig', 'browser_download_url': 'https://x/dmg.sig'}]
        monkeypatch.setattr(app_mod, '_ultima_release', lambda: {'tag_name': 'v1.3.0', 'assets': assets})
        monkeypatch.setattr(app_mod, '_http_get', lambda url, limite, timeout=6: firma_txt.encode())
        monkeypatch.setattr(app_mod.urllib.request, 'urlopen', lambda req, timeout=None: _Resp(contenido))
    return app_mod, priv, preparar, abiertos, tmp_path


def test_instalador_firmado_se_guarda_y_abre(instalar):
    mod, priv, preparar, abiertos, home = instalar
    preparar(b'DMG-REAL', firma.firmar(priv, 'OdontoRX-macOS.dmg', b'DMG-REAL'))
    r = mod.app.test_client().post('/api/actualizacion/instalar', headers={'X-RX-Token': mod.RX_TOKEN})
    assert r.status_code == 200 and r.get_json()['ok']
    assert abiertos and open(abiertos[0], 'rb').read() == b'DMG-REAL'


def test_instalador_alterado_se_borra_y_no_abre(instalar):
    mod, priv, preparar, abiertos, home = instalar
    preparar(b'DMG-CAMBIADO', firma.firmar(priv, 'OdontoRX-macOS.dmg', b'DMG-REAL'))
    r = mod.app.test_client().post('/api/actualizacion/instalar', headers={'X-RX-Token': mod.RX_TOKEN})
    assert r.status_code == 409 and not abiertos
    assert os.listdir(home / 'Downloads') == []
