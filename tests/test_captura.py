def test_hallazgo_ia_en_toma_recortada(app_mod):
    aj = {'crop': {'x': 0.5, 'y': 0.5, 'w': 0.5, 'h': 0.5}, 'rot': 0, 'flipH': False, 'flipV': False}
    h = {'x': 0.5, 'y': 0.5, 'r': 0.1}
    app_mod._ia_a_original(h, aj)
    assert (h['x'], h['y'], h['r']) == (0.75, 0.75, 0.05)
    # con giro: ida y vuelta por la misma transformación que usa la exportación
    aj['rot'] = 90
    p1 = app_mod._tx_pt(0.5, 0.5, aj); p2 = app_mod._tx_pt(1.0, 1.0, aj); obj = app_mod._tx_pt(0.6, 0.9, aj)
    h = {'x': (obj[0] - min(p1[0], p2[0])) / abs(p2[0] - p1[0]), 'y': (obj[1] - min(p1[1], p2[1])) / abs(p2[1] - p1[1])}
    app_mod._ia_a_original(h, aj)
    assert (h['x'], h['y']) == (0.6, 0.9)


def test_fallo_al_guardar_queda_avisado(app_mod, monkeypatch):
    def lleno(*a):
        raise OSError('No space left on device')
    monkeypatch.setattr(app_mod, 'procesar', lleno)
    assert app_mod.procesar_avisando(None, None) is None
    assert 'NO se guardó' in app_mod.captura_msg['fallo']['texto']


def test_captura_usa_la_escala_del_sensor_aunque_se_elija_otro_panel(app_mod):
    for panel in app_mod.PANELES_SENSOR:
        if panel == 'personalizado':
            continue
        app_mod.guardar_panel_escala({'panel_id': panel})
        aj = app_mod._ajustes_captura_panel(1200, 1650)
        assert abs(aj['mm_px_x'] - 0.02) < 1e-6 and abs(aj['mm_px_y'] - 0.02) < 1e-6, panel
    # la calibración propia del sensor se conserva
    app_mod.guardar_panel_escala({'panel_id': app_mod.PANEL_DEF_ID, 'factor': 1.02})
    assert abs(app_mod._ajustes_captura_panel(1200, 1650)['mm_px_x'] - 0.0204) < 1e-6


def test_filtros_no_invierten_importadas_de_16_bits(app_mod, tmp_path=None):
    import io, tempfile
    import numpy as np
    from PIL import Image
    y, x = np.mgrid[0:400, 0:300]
    img = (20000 + 100 * x + 40 * y).astype(np.uint16)
    img[100:200, 80:180] += 8000
    buf = io.BytesIO(); Image.fromarray(img).save(buf, 'PNG')
    app_mod.estudio_activo['id'] = None
    r = app_mod.importar_archivo_bytes(buf.getvalue(), 'a.png')
    carpeta = app_mod.os.path.join(app_mod.DATOS, 'sin_estudio', r['carpeta'])
    base = np.asarray(Image.open(carpeta + '/corregida.png'), float).ravel()
    for filtro in ('endo', 'caries', 'perio'):
        f = np.asarray(Image.open(app_mod.ruta_imagen_filtro(carpeta, filtro)).convert('L'), float).ravel()
        assert np.corrcoef(base, f)[0, 1] > 0.3, filtro


def test_ia_no_pisa_medidas_hechas_mientras_analiza(app_mod):
    import json
    eid = app_mod.ex("INSERT INTO estudios(paciente_id, fecha) VALUES (1, '2026-01-01')")
    tid = app_mod.ex("INSERT INTO tomas(estudio_id, orden, estado, creado) VALUES (?, 1, 'lista', 'x')", eid)
    medida = app_mod.ajustes_def({'anotaciones': [{'tipo': 'texto', 'x': 0.5, 'y': 0.5, 'texto': 'nueva'}]})
    app_mod.ex('UPDATE tomas SET ajustes=? WHERE id=?', json.dumps(medida), tid)
    aj = app_mod._guardar_resultado_ia(tid, 'x', {'hallazgos': []})
    assert aj['anotaciones'][0]['texto'] == 'nueva' and aj['ia'] is not None
    try:
        app_mod._guardar_resultado_ia(tid, 'otra', {'hallazgos': []})
        raise AssertionError('debía rechazar una toma repetida')
    except ValueError:
        pass
