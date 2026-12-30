"""Pruebas de la escala en mm de las imagenes importadas.

Ejecutar:  python -m pytest tests
"""
import io, json, os, sys

import numpy as np
import pytest
from PIL import Image

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(AQUI, '..', 'visor'))


@pytest.fixture(scope='module')
def app(app_mod):
    mod = app_mod
    pid = mod.ex("INSERT INTO pacientes(nombre) VALUES('Prueba')")
    mod.EID = mod.ex("INSERT INTO estudios(paciente_id, fecha) VALUES(?, '2026-01-01')", pid)
    return mod


def _ajustes(mod, res):
    return json.loads(mod.q('SELECT ajustes FROM tomas WHERE id=?', res['toma_id'])[0]['ajustes'])


def _dicom(ancho, alto, espaciado_mm):
    pydicom = pytest.importorskip('pydicom')
    from pydicom.dataset import FileDataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = '1.2.840.10008.5.1.4.1.1.1.3'
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(None, {}, file_meta=meta, preamble=b'\0' * 128)
    ds.Rows, ds.Columns = alto, ancho
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = 'MONOCHROME2'
    ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 16, 12, 11, 0
    ds.PixelSpacing = [espaciado_mm, espaciado_mm]
    arr = (np.arange(ancho * alto, dtype=np.uint32) % 4096).astype(np.uint16).reshape(alto, ancho)
    ds.PixelData = arr.tobytes()
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def test_dicom_grande_ajusta_escala_al_reducir(app):
    # 4400 px de ancho se reduce a 2200: cada pixel pasa de 0,05 a 0,10 mm.
    res = app.importar_archivo_bytes(_dicom(4400, 200, 0.05), 'grande.dcm', eid=app.EID)
    aj = _ajustes(app, res)
    assert aj['calibrada'] is True
    assert aj['mm_px'] == pytest.approx(0.10, rel=1e-3)


def test_dicom_pequeno_conserva_escala(app):
    res = app.importar_archivo_bytes(_dicom(1200, 1600, 0.035), 'normal.dcm', eid=app.EID)
    aj = _ajustes(app, res)
    assert aj['mm_px'] == pytest.approx(0.035)
    assert aj['sin_escala'] is False


def test_png_importado_queda_sin_escala(app):
    buf = io.BytesIO()
    Image.fromarray(np.zeros((300, 200), dtype=np.uint8)).save(buf, 'PNG')
    res = app.importar_archivo_bytes(buf.getvalue(), 'foto.png', eid=app.EID)
    aj = _ajustes(app, res)
    assert aj['sin_escala'] is True
    assert aj['calibrada'] is False


def test_medidas_sin_escala_se_dibujan_en_pixeles(app):
    aj = app.ajustes_def({'sin_escala': True,
                          'medidas': [{'tipo': 'linea', 'pts': [[0.0, 0.0], [0.5, 0.0]]}]})
    im = Image.new('RGB', (400, 300))
    # Solo comprobamos que no falla y que la escala no se inventa.
    app._dibujar_medidas(im, aj, (400, 300))
    assert aj['sin_escala'] is True and aj['calibrada'] is False


def test_calibrar_toma_importada_gana_sobre_sin_escala(app):
    aj = app.ajustes_def({'sin_escala': True, 'calibrada': True, 'mm_px': 0.04})
    assert aj['mm_px'] == pytest.approx(0.04)


def test_panel_adapta_escala_a_resolucion_reducida(app):
    # Sensor 24x33 mm exportado a 800x1100 px debe medir 0.030 mm/px (no 0.020).
    app.guardar_panel_escala({'panel_id': 'iray_pluto_0015x', 'factor': 1.0})
    mx, my, match = app.escala_para_tamano(800, 1100)
    assert match is True
    assert mx == pytest.approx(0.030, rel=1e-4)
    assert my == pytest.approx(0.030, rel=1e-4)


def test_tiff_dpi_radiografico_vs_png_pantalla(app):
    buf_t = io.BytesIO()
    Image.fromarray(np.zeros((300, 200), dtype=np.uint8)).save(buf_t, 'TIFF', dpi=(1270, 1270))
    res_t = app.importar_archivo_bytes(buf_t.getvalue(), 'sensor.tif', eid=app.EID)
    aj_t = _ajustes(app, res_t)
    assert aj_t['sin_escala'] is False
    assert aj_t['escala_origen'] == 'dpi'
    assert aj_t['mm_px'] == pytest.approx(0.020, rel=1e-3)


def test_dicom_imager_pixel_spacing_compensa_magnificacion(app):
    import struct
    def _elem(g, e, vr, data):
        b = data.encode('ascii') if isinstance(data, str) else data
        if isinstance(data, str) and len(b) % 2:
            b += b' '
        if vr in (b'OB', b'OW', b'UN'):
            return struct.pack('<HH2sHI', g, e, vr, 0, len(b)) + b
        return struct.pack('<HH2sH', g, e, vr, len(b)) + b
    raw = bytearray(b'\0' * 128 + b'DICM')
    raw += _elem(0x0002, 0x0010, b'UI', '1.2.840.10008.1.2.1')
    raw += _elem(0x0018, 0x1110, b'DS', '1000')
    raw += _elem(0x0018, 0x1111, b'DS', '800')
    raw += _elem(0x0018, 0x1164, b'DS', '0.040\\0.040')
    raw += _elem(0x0028, 0x0002, b'US', struct.pack('<H', 1))
    raw += _elem(0x0028, 0x0004, b'CS', 'MONOCHROME2')
    raw += _elem(0x0028, 0x0010, b'US', struct.pack('<H', 200))
    raw += _elem(0x0028, 0x0011, b'US', struct.pack('<H', 300))
    raw += _elem(0x0028, 0x0100, b'US', struct.pack('<H', 16))
    raw += _elem(0x0028, 0x0101, b'US', struct.pack('<H', 16))
    raw += _elem(0x0028, 0x0102, b'US', struct.pack('<H', 15))
    raw += _elem(0x0028, 0x0103, b'US', struct.pack('<H', 0))
    raw += _elem(0x7FE0, 0x0010, b'OW', np.zeros((200, 300), dtype='<u2').tobytes())
    res = app.importar_archivo_bytes(bytes(raw), 'mag.dcm', eid=app.EID)
    aj = _ajustes(app, res)
    assert aj['escala_origen'] == 'dicom'
    assert aj['mm_px'] == pytest.approx(0.032, rel=1e-3)


def test_angulo_rotacion_libre_y_etiqueta_desplazada(app):
    aj = app.ajustes_def({
        'rot_libre': -6.5,
        'grid_mm': 5,
        'calibrada': True,
        'escala_origen': 'lima',
        'mm_px': 0.02,
        'medidas': [
            {'tipo': 'linea', 'pts': [[0.4, 0.2], [0.4, 0.7]], 'nombre': 'Conducto MV', 'lo': [-0.15, 0.02]},
            {'tipo': 'angulo', 'pts': [[0.4, 0.2], [0.4, 0.5], [0.7, 0.5]], 'nombre': 'Curvatura M'},
        ],
    })
    assert aj['rot_libre'] == pytest.approx(-6.5)
    assert aj['grid_mm'] == 5
    assert aj['medidas'][0]['lo'] == [-0.15, 0.02]
    ang = app._angulo_grados(aj['medidas'][1]['pts'], 1000, 1000, 0.02, 0.02)
    assert ang == pytest.approx(90.0, rel=1e-4)
    im = Image.new('RGB', (600, 800))
    app._dibujar_medidas(im, aj, (600, 800))


def test_escala_por_receptor_psp_en_estudio(app):
    c = app.app.test_client()
    hdr = {'X-RX-Token': app.RX_TOKEN}
    pid = app.ex("INSERT INTO pacientes(nombre) VALUES('Receptor Test')")
    r_est = c.post('/api/estudios', json={'paciente_id': pid, 'fecha': '2026-11-14', 'titulo': 'PSP'}, headers=hdr)
    assert r_est.status_code == 200
    eid = r_est.get_json()['id']
    buf = io.BytesIO()
    Image.fromarray(np.zeros((820, 620), dtype=np.uint8)).save(buf, 'PNG')
    res = app.importar_archivo_bytes(buf.getvalue(), 'psp.png', eid=eid)
    r_sc = c.post(f'/api/estudios/{eid}/escala', json={'receptor_id': 'psp_talla_2'}, headers=hdr)
    assert r_sc.status_code == 200 and r_sc.get_json()['actualizadas'] == 1
    aj = _ajustes(app, res)
    assert aj['escala_origen'] == 'receptor'
    assert aj['mm_px'] == pytest.approx(0.05, rel=1e-3)

