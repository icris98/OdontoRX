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
