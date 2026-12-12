"""El servidor local solo atiende a la propia app: ni paginas web de otros sitios ni otros programas."""
import io, logging, os, stat, sys

import pytest


@pytest.fixture()
def cli(app_mod):
    return app_mod.app.test_client()


def _clave(app_mod):
    return {'X-RX-Token': app_mod.RX_TOKEN}


@pytest.mark.parametrize('ruta', ['/', '/api/estado', '/api/pacientes', '/img/1/corregida.png',
                                  '/api/tomas/1/jpg', '/api/estudios/1/pdf', '/static/index.html'])
def test_sin_clave_se_rechaza(cli, ruta):
    assert cli.get(ruta).status_code == 403


def test_clave_equivocada_se_rechaza(cli):
    assert cli.get('/api/estado', headers={'X-RX-Token': 'adivinada'}).status_code == 403
    assert cli.get('/?t=adivinada').status_code == 403


def test_escritura_sin_clave_no_hace_nada(app_mod, cli):
    antes = cli.get('/api/pacientes', headers=_clave(app_mod)).get_json()
    assert cli.post('/api/pacientes', json={'nombre': 'Intruso'}).status_code == 403
    assert cli.get('/api/pacientes', headers=_clave(app_mod)).get_json() == antes


def test_entrada_con_clave_deja_cookie_y_la_quita_de_la_direccion(app_mod, cli):
    r = cli.get('/?t=' + app_mod.RX_TOKEN)
    assert r.status_code == 303 and r.headers['Location'].endswith('/')
    cookie = r.headers['Set-Cookie']
    assert 'rx_sesion=' in cookie and 'HttpOnly' in cookie and 'SameSite=Strict' in cookie
    # Con la cookie la ventana funciona normal: pagina, datos y altas.
    assert cli.get('/').status_code == 200
    assert cli.get('/api/estado').status_code == 200
    origen = {'Origin': 'http://localhost', 'Sec-Fetch-Site': 'same-origin'}
    r = cli.post('/api/pacientes', json={'nombre': 'Paciente prueba'}, headers=origen)
    assert r.status_code == 200 and r.get_json()['id']


@pytest.mark.parametrize('origen', ['https://pagina-maliciosa.example', 'http://127.0.0.1:8000',
                                    'http://localhost:5056', 'null'])
def test_otro_origen_se_rechaza_aunque_lleve_la_cookie(app_mod, origen):
    cli = app_mod.app.test_client()
    cli.get('/?t=' + app_mod.RX_TOKEN)
    pid = cli.post('/api/pacientes', json={'nombre': 'No borrar'}).get_json()['id']
    r = cli.delete(f'/api/pacientes/{pid}', headers={'Origin': origen})
    assert r.status_code == 403
    assert r.get_json()['motivo'] == 'origen'
    nombres = [p['nombre'] for p in cli.get('/api/pacientes').get_json()]
    assert 'No borrar' in nombres
    assert cli.get('/api/pacientes', headers={'Origin': origen}).status_code == 403


@pytest.mark.parametrize('sitio', ['cross-site', 'same-site'])
def test_peticion_de_otro_sitio_se_rechaza(app_mod, cli, sitio):
    r = cli.get('/api/pacientes', headers={**_clave(app_mod), 'Sec-Fetch-Site': sitio})
    assert r.status_code == 403


@pytest.mark.parametrize('host', ['ataque.example', 'ataque.example:5055', '192.168.1.20:5055',
                                  '127.0.0.1.ataque.example'])
def test_dns_rebinding_se_rechaza(app_mod, cli, host):
    r = cli.get('/api/pacientes', headers={**_clave(app_mod), 'Host': host})
    assert r.status_code == 403 and r.get_json()['motivo'] == 'host'


@pytest.mark.parametrize('host', ['127.0.0.1:5055', 'localhost:5055', '[::1]:5055', 'localhost'])
def test_hosts_locales_validos(app_mod, cli, host):
    assert cli.get('/api/estado', headers={**_clave(app_mod), 'Host': host}).status_code == 200


def test_sin_cors_y_sin_cache(app_mod, cli):
    r = cli.get('/api/estado', headers={**_clave(app_mod), 'Origin': 'http://localhost'})
    assert 'Access-Control-Allow-Origin' not in r.headers
    assert r.headers['Cache-Control'] == 'no-store'
    assert r.headers['X-Content-Type-Options'] == 'nosniff'
    assert r.headers['X-Frame-Options'] == 'DENY'


def test_la_clave_no_queda_en_el_registro(app_mod):
    rec = logging.LogRecord('werkzeug', logging.WARNING, __file__, 1,
                            '"GET /?t=%s HTTP/1.1" 303 -', (app_mod.RX_TOKEN,), None)
    for f in logging.getLogger('werkzeug').filters:
        f.filter(rec)
    assert app_mod.RX_TOKEN not in rec.getMessage()
    assert '?t=***' in rec.getMessage()


@pytest.mark.skipif(os.name == 'nt', reason='En Windows la carpeta de datos es privada por defecto')
def test_carpeta_de_datos_privada(app_mod):
    modo = stat.S_IMODE(os.stat(app_mod.DATOS).st_mode)
    assert modo & 0o077 == 0, oct(modo)
    db = os.path.join(app_mod.DATOS, 'rx.db')
    assert stat.S_IMODE(os.stat(db).st_mode) & 0o077 == 0
    app_mod._guardar_json(app_mod.CLIN_PATH, {'nombre': 'Clinica'})
    assert stat.S_IMODE(os.stat(app_mod.CLIN_PATH).st_mode) & 0o077 == 0
