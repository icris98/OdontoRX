def _toma(app_mod):
    eid = app_mod.ex("INSERT INTO estudios(paciente_id, fecha) VALUES (1, '2026-01-01')")
    return app_mod.ex("INSERT INTO tomas(estudio_id, orden, estado, creado) VALUES (?, 1, 'lista', 'x')", eid)


def test_ia_no_envia_nada_sin_aceptar(app_mod, monkeypatch):
    enviados = []
    monkeypatch.setattr(app_mod, '_ejecutar_analisis_ia', lambda tid, jid=None: enviados.append(tid) or {'hallazgos': []})
    # una configuración anterior a este aviso no cuenta como aceptada
    app_mod._guardar_json(app_mod.IA_PATH, {'provider': 'gemini', 'api_key': 'x', 'modelo': 'auto'})
    tid = _toma(app_mod)
    with app_mod.app.test_request_context('/', method='POST'):
        r, cod = app_mod.toma_ia(tid)
        assert cod == 403 and r.get_json()['codigo'] == 'falta_aceptar'
    with app_mod.app.test_request_context('/?async=1', method='POST'):
        assert app_mod.toma_ia(tid)[1] == 403
    assert enviados == []

    app_mod.guardar_ia_cfg({'acepta_envio': True})
    with app_mod.app.test_request_context('/', method='POST'):
        assert app_mod.toma_ia(tid).get_json()['ok']
    assert enviados == [tid]


def test_aceptacion_se_conserva_y_exige_true(app_mod):
    app_mod.guardar_ia_cfg({'provider': 'gemini', 'api_key': 'x', 'acepta_envio': 'si'})
    assert app_mod.leer_ia_cfg()['acepta_envio'] is False
    app_mod.guardar_ia_cfg({'acepta_envio': True})
    app_mod.guardar_ia_cfg({'provider': 'openrouter', 'modelo': 'auto'})
    cfg = app_mod.leer_ia_cfg()
    assert cfg['acepta_envio'] is True and cfg['api_key'] == 'x'
