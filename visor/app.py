"""Visor de RX (Mac): servidor local + captura del sensor iRay Pluto + filtros 16-bit + calibracion mm + PDF de clinica.
Ejecutar:  ./venv/bin/python IRAY_sensor_propio/visor/app.py   y abrir http://127.0.0.1:5055
Datos en visor/datos/ (base SQLite + imagenes + clinica.json)."""
import atexit, base64, glob, hmac, logging, secrets, io, json, math, os, re, shutil, signal, sqlite3, struct, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request, uuid
from datetime import datetime
from xml.sax.saxutils import escape as xml_esc
import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps
from flask import Flask, Response, jsonify, make_response, redirect, request, send_file, send_from_directory, abort

FROZEN = getattr(sys, 'frozen', False)
BASE_DIR = getattr(sys, '_MEIPASS', os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
AQUI = os.path.join(BASE_DIR, 'visor') if FROZEN else os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE_DIR, 'mac') if FROZEN else os.path.join(AQUI, '..', 'mac'))
ROWS, COLS = 1650, 1200
PIXEL_PITCH_MM = 0.020  # iRay Pluto 0015X (1200x1650): 20 um/px
FILTROS_OK = ('normal', 'endo', 'caries', 'perio', 'nitidez', 'relieve')

def _default_data_dir():
    if not FROZEN:
        return os.path.join(AQUI, 'datos')
    if sys.platform == 'darwin':
        base = os.path.join(os.path.expanduser('~'), 'Library', 'Application Support')
    elif sys.platform == 'win32':
        base = os.environ.get('LOCALAPPDATA', os.path.expanduser('~'))
    else:
        base = os.path.join(os.path.expanduser('~'), '.local', 'share')
    legado = os.path.join(base, 'VisorRX')
    if os.path.isdir(legado):
        return legado
    return os.path.join(base, 'OdontoRX')

DATOS = os.environ.get('RX_DATOS', _default_data_dir())
if os.name != 'nt':
    # Mac/Linux: todo lo que crea la app (radiografias, base de pacientes, ajustes, temporales)
    # queda legible solo por el usuario que la usa, no por otros usuarios del equipo.
    # En Windows la carpeta %LOCALAPPDATA% ya es privada de cada usuario.
    os.umask(0o077)
os.makedirs(DATOS, exist_ok=True)
if os.name != 'nt':
    try: os.chmod(DATOS, 0o700)   # tambien en instalaciones antiguas, creadas antes con permisos abiertos
    except OSError: pass
os.makedirs(os.path.join(DATOS, 'tomas'), exist_ok=True)
os.makedirs(os.path.join(DATOS, 'sin_estudio'), exist_ok=True)
os.makedirs(os.path.join(DATOS, 'calibracion'), exist_ok=True)
CLIN_PATH = os.path.join(DATOS, 'clinica.json')
ESC_PATH = os.path.join(DATOS, 'escala.json')   # calibracion del sensor, valida para todas las tomas
IA_PATH = os.path.join(DATOS, 'ia.json')
FUENTES_PATH = os.path.join(DATOS, 'fuentes.json')
OSCURA_REF_PATH = os.path.join(DATOS, 'oscura_ref.npy')
IMG_EXTS = ('.png', '.jpg', '.jpeg', '.bmp', '.tif', '.tiff', '.webp', '.dcm', '.ima', '.rvg')
IA_TIPOS_OK = ('caries', 'lesion_apical', 'perdida_osea', 'endodoncia', 'restauracion', 'fractura', 'otro')

def _leer_json(path, defecto):
    try:
        if os.path.exists(path):
            d = json.load(open(path, 'r', encoding='utf-8'))
            if isinstance(d, dict): return d
    except Exception:
        pass
    return dict(defecto)

def _guardar_json(path, data, privado=False):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f: json.dump(data, f, ensure_ascii=False)
    if privado:
        try: os.chmod(tmp, 0o600)
        except Exception: pass
    os.replace(tmp, path)
    return data

def leer_fuentes():
    d = _leer_json(FUENTES_PATH, {'hotfolder_activo': False, 'hotfolder_ruta': os.path.expanduser('~/Desktop/Visor-RX-Entrada')})
    return {
        'hotfolder_activo': bool(d.get('hotfolder_activo', False)),
        'hotfolder_ruta': str(d.get('hotfolder_ruta') or os.path.expanduser('~/Desktop/Visor-RX-Entrada')).strip(),
    }

def guardar_fuentes(d):
    ruta = os.path.expanduser(str(d.get('hotfolder_ruta') or '').strip() or '~/Desktop/Visor-RX-Entrada')
    activo = bool(d.get('hotfolder_activo', False))
    if activo:
        os.makedirs(ruta, exist_ok=True)
    return _guardar_json(FUENTES_PATH, {'hotfolder_activo': activo, 'hotfolder_ruta': ruta})

GEMINI_MODELOS_OK = ('auto', 'gemini-2.5-flash', 'gemini-2.5-flash-lite', 'gemini-3-flash-preview', 'gemini-3.1-flash-lite-preview')

def leer_ia_cfg():
    d = _leer_json(IA_PATH, {'provider': 'auto', 'api_key': '', 'modelo': 'auto'})
    prov = d.get('provider', 'auto')
    if prov not in ('auto', 'gemini', 'openrouter'): prov = 'auto'
    mod = str(d.get('modelo') or 'auto').strip()
    if mod not in GEMINI_MODELOS_OK: mod = 'auto'
    return {'provider': prov, 'api_key': str(d.get('api_key') or '').strip(), 'modelo': mod, 'acepta_envio': d.get('acepta_envio') is True}

def guardar_ia_cfg(d):
    cur = leer_ia_cfg()
    prov = d.get('provider', cur['provider'])
    if prov not in ('auto', 'gemini', 'openrouter'): prov = 'auto'
    mod = str(d.get('modelo', cur['modelo']) or 'auto').strip()
    if mod not in GEMINI_MODELOS_OK: mod = 'auto'
    key = cur['api_key'] if 'api_key' not in d else str(d.get('api_key') or '').strip()
    acepta = d.get('acepta_envio', cur['acepta_envio']) is True
    return _guardar_json(IA_PATH, {'provider': prov, 'api_key': key, 'modelo': mod, 'acepta_envio': acepta}, privado=True)

def _resolver_clave_ia():
    """Usa únicamente la clave API personal que cada usuario guarda localmente en ia.json."""
    cfg = leer_ia_cfg()
    pref = cfg['provider']
    if cfg['api_key']:
        k = cfg['api_key']
        prov = 'openrouter' if (pref == 'openrouter' or (pref == 'auto' and k.startswith('sk-or-'))) else 'gemini'
        return prov, k, 'local'
    return pref if pref != 'auto' else 'gemini', '', 'ninguna'

PANELES_SENSOR = {
    'iray_pluto_0015x': {'nombre': 'iRay Pluto 0015X (Talla 1.5)', 'ancho_mm': 24.0, 'alto_mm': 33.0, 'cols_nat': 1200, 'rows_nat': 1650, 'pitch_um': 20.0},
    'iray_pluto_0001x': {'nombre': 'iRay Pluto 0001X (Talla 1)', 'ancho_mm': 20.0, 'alto_mm': 30.0, 'cols_nat': 1000, 'rows_nat': 1500, 'pitch_um': 20.0},
    'iray_pluto_0002x': {'nombre': 'iRay Pluto 0002X (Talla 2)', 'ancho_mm': 26.0, 'alto_mm': 36.0, 'cols_nat': 1300, 'rows_nat': 1800, 'pitch_um': 20.0},
    'woodpecker_h1':    {'nombre': 'Woodpecker / DTE i-Sensor H1 (Talla 1)', 'ancho_mm': 20.0, 'alto_mm': 30.0, 'cols_nat': 1000, 'rows_nat': 1500, 'pitch_um': 20.0},
    'woodpecker_h15':   {'nombre': 'Woodpecker / DTE i-Sensor H1.5 (Talla 1.5)', 'ancho_mm': 24.0, 'alto_mm': 33.0, 'cols_nat': 1200, 'rows_nat': 1650, 'pitch_um': 20.0},
    'woodpecker_h2':    {'nombre': 'Woodpecker / DTE i-Sensor H2 (Talla 2)', 'ancho_mm': 26.0, 'alto_mm': 36.0, 'cols_nat': 1300, 'rows_nat': 1800, 'pitch_um': 20.0},
    'vatech_ez_1':      {'nombre': 'Vatech EzSensor HD (Talla 1)', 'ancho_mm': 20.0, 'alto_mm': 30.0, 'cols_nat': 1350, 'rows_nat': 2026, 'pitch_um': 14.8},
    'vatech_ez_15':     {'nombre': 'Vatech EzSensor HD (Talla 1.5)', 'ancho_mm': 24.0, 'alto_mm': 33.0, 'cols_nat': 1620, 'rows_nat': 2228, 'pitch_um': 14.8},
    'vatech_ez_2':      {'nombre': 'Vatech EzSensor HD (Talla 2)', 'ancho_mm': 26.0, 'alto_mm': 36.0, 'cols_nat': 1756, 'rows_nat': 2432, 'pitch_um': 14.8},
    'carestream_rvg_1': {'nombre': 'Carestream / Kodak RVG 5200/6200 (Talla 1)', 'ancho_mm': 22.2, 'alto_mm': 29.6, 'cols_nat': 1168, 'rows_nat': 1558, 'pitch_um': 19.0},
    'carestream_rvg_2': {'nombre': 'Carestream / Kodak RVG 5200/6200 (Talla 2)', 'ancho_mm': 26.6, 'alto_mm': 35.5, 'cols_nat': 1400, 'rows_nat': 1868, 'pitch_um': 19.0},
    'sirona_xios_1':    {'nombre': 'Dentsply Sirona Xios XG / AE (Talla 1)', 'ancho_mm': 20.0, 'alto_mm': 30.0, 'cols_nat': 1333, 'rows_nat': 2000, 'pitch_um': 15.0},
    'sirona_xios_2':    {'nombre': 'Dentsply Sirona Xios XG / AE (Talla 2)', 'ancho_mm': 25.6, 'alto_mm': 36.0, 'cols_nat': 1707, 'rows_nat': 2400, 'pitch_um': 15.0},
    'eighteeth_1':      {'nombre': 'Eighteeth NanoPix 1 (Talla 1)', 'ancho_mm': 20.0, 'alto_mm': 30.0, 'cols_nat': 1000, 'rows_nat': 1500, 'pitch_um': 20.0},
    'eighteeth_2':      {'nombre': 'Eighteeth NanoPix 2 (Talla 2)', 'ancho_mm': 26.0, 'alto_mm': 36.0, 'cols_nat': 1300, 'rows_nat': 1800, 'pitch_um': 20.0},
    'handy_500':        {'nombre': 'Handy HDR-500 (Talla 1)', 'ancho_mm': 20.0, 'alto_mm': 30.0, 'cols_nat': 1000, 'rows_nat': 1500, 'pitch_um': 20.0},
    'handy_600':        {'nombre': 'Handy HDR-600 (Talla 2)', 'ancho_mm': 26.0, 'alto_mm': 36.0, 'cols_nat': 1300, 'rows_nat': 1800, 'pitch_um': 20.0},
    'psp_talla_0':      {'nombre': 'Placa fósforo PSP (Talla 0 · Pediátrica)', 'ancho_mm': 22.0, 'alto_mm': 31.0, 'cols_nat': 880, 'rows_nat': 1240, 'pitch_um': 25.0},
    'psp_talla_1':      {'nombre': 'Placa fósforo PSP (Talla 1 · Anterior)', 'ancho_mm': 24.0, 'alto_mm': 40.0, 'cols_nat': 960, 'rows_nat': 1600, 'pitch_um': 25.0},
    'psp_talla_2':      {'nombre': 'Placa fósforo PSP (Talla 2 · Adulto)', 'ancho_mm': 31.0, 'alto_mm': 41.0, 'cols_nat': 1240, 'rows_nat': 1640, 'pitch_um': 25.0},
    'psp_talla_3':      {'nombre': 'Placa fósforo PSP (Talla 3 · Aleta)', 'ancho_mm': 27.0, 'alto_mm': 54.0, 'cols_nat': 1080, 'rows_nat': 2160, 'pitch_um': 25.0},
    'personalizado':    {'nombre': 'Otro sensor / personalizado', 'ancho_mm': 24.0, 'alto_mm': 33.0, 'cols_nat': 1200, 'rows_nat': 1650, 'pitch_um': 20.0},
}
PANEL_DEF_ID = 'iray_pluto_0015x'

def _normalizar_panel_cfg(raw=None):
    base_id = PANEL_DEF_ID
    raw = raw if isinstance(raw, dict) else {}
    pid = str(raw.get('panel_id') or base_id)
    if pid not in PANELES_SENSOR:
        pid = 'personalizado'
    preset = PANELES_SENSOR[pid]
    def _f(k, lo, hi, df):
        try:
            v = float(raw.get(k))
            return v if math.isfinite(v) and lo <= v <= hi else df
        except Exception:
            return df
    def _i(k, lo, hi, df):
        try:
            v = int(round(float(raw.get(k))))
            return v if lo <= v <= hi else df
        except Exception:
            return df
    ancho_mm = _f('ancho_mm', 5.0, 200.0, preset['ancho_mm'])
    alto_mm = _f('alto_mm', 5.0, 200.0, preset['alto_mm'])
    pitch_um = _f('pitch_um', 4.0, 200.0, preset['pitch_um'])
    cols_nat = _i('cols_nat', 100, 12000, int(round(ancho_mm * 1000.0 / pitch_um)))
    rows_nat = _i('rows_nat', 100, 12000, int(round(alto_mm * 1000.0 / pitch_um)))
    pitch_mm = pitch_um / 1000.0
    factor = _f('factor', 0.4, 2.5, 1.0)
    # Compatibilidad con escala.json antiguo que solo guardaba {"mm_px": ...}
    if 'factor' not in raw and 'pitch_um' not in raw and 'panel_id' not in raw:
        legacy = _f('mm_px', 0.002, 0.5, None)
        if legacy is not None:
            factor = max(0.4, min(2.5, legacy / pitch_mm))
    mm_px = pitch_mm * factor
    if not (0.002 <= mm_px <= 0.5):
        factor = 1.0
        mm_px = pitch_mm
    return {
        'panel_id': pid,
        'nombre': str(raw.get('nombre') or preset['nombre']).strip()[:80] or preset['nombre'],
        'ancho_mm': round(ancho_mm, 2),
        'alto_mm': round(alto_mm, 2),
        'cols_nat': cols_nat,
        'rows_nat': rows_nat,
        'pitch_um': round(pitch_um, 2),
        'factor': round(factor, 5),
        'mm_px': round(mm_px, 6),
        'aplicar_hotfolder': bool(raw.get('aplicar_hotfolder', False)),
        'guardado': bool(raw.get('guardado', False)),
    }

def leer_panel_escala():
    try:
        if os.path.exists(ESC_PATH):
            raw = json.load(open(ESC_PATH, encoding='utf-8'))
            if isinstance(raw, dict):
                raw = dict(raw)
                raw['guardado'] = True
                return _normalizar_panel_cfg(raw)
    except Exception:
        pass
    return _normalizar_panel_cfg({'panel_id': PANEL_DEF_ID, 'guardado': False})

def guardar_panel_escala(data):
    cfg = _normalizar_panel_cfg(data)
    cfg['guardado'] = True
    _guardar_json(ESC_PATH, cfg)
    return cfg

def escala_global():
    try:
        if not os.path.exists(ESC_PATH):
            return None
        cfg = leer_panel_escala()
        v = float(cfg.get('mm_px'))
        return v if 0.002 <= v <= 0.5 else None
    except Exception:
        return None

def escala_para_tamano(w, h, panel=None):
    """Calcula (mm_px_x, mm_px_y, coincide_panel) adaptando el area activa del panel a la resolucion real."""
    p = panel or leer_panel_escala()
    base = float(p.get('mm_px') or PIXEL_PITCH_MM)
    try:
        w, h = float(w), float(h)
        if w <= 0 or h <= 0:
            return base, base, False
        aw, ah = float(p['ancho_mm']), float(p['alto_mm'])
        fac = float(p.get('factor', 1.0))
        r_img = min(w, h) / max(w, h)
        r_pan = min(aw, ah) / max(aw, ah)
        if r_pan > 0 and abs(r_img - r_pan) / r_pan <= 0.055:
            short_mm = min(aw, ah) * fac
            long_mm = max(aw, ah) * fac
            if w <= h:
                mx, my = short_mm / w, long_mm / h
            else:
                mx, my = long_mm / w, short_mm / h
            if 0.002 <= mx <= 0.5 and 0.002 <= my <= 0.5:
                return mx, my, True
    except Exception:
        pass
    return base, base, False

# ---------------- base de datos ----------------
_lock = threading.RLock()
db = sqlite3.connect(os.path.join(DATOS, 'rx.db'), check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript('''
CREATE TABLE IF NOT EXISTS pacientes(id INTEGER PRIMARY KEY, nombre TEXT NOT NULL, cedula TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS estudios(id INTEGER PRIMARY KEY, paciente_id INTEGER NOT NULL, fecha TEXT NOT NULL,
  titulo TEXT DEFAULT '', nota TEXT DEFAULT '', grupos TEXT DEFAULT '{}');
CREATE TABLE IF NOT EXISTS tomas(id INTEGER PRIMARY KEY, estudio_id INTEGER NOT NULL, orden INTEGER NOT NULL,
  grupo TEXT DEFAULT 'G1', nota TEXT DEFAULT '', estado TEXT DEFAULT 'pendiente', creado TEXT DEFAULT '',
  ajustes TEXT DEFAULT '{}');
''')
# migracion segura para bases existentes sin columna ajustes
_cols = [r['name'] for r in db.execute('PRAGMA table_info(tomas)').fetchall()]
if 'ajustes' not in _cols:
    db.execute("ALTER TABLE tomas ADD COLUMN ajustes TEXT DEFAULT '{}'")
    db.commit()

def q(sql, *a):
    with _lock: return [dict(r) for r in db.execute(sql, a).fetchall()]
def ex(sql, *a):
    with _lock:
        c = db.execute(sql, a); db.commit(); return c.lastrowid

def dir_toma(tid): return os.path.join(DATOS, 'tomas', str(tid))

def _limpiar_anotaciones(raw):
    if not isinstance(raw, list): return []
    out = []
    for a in raw[:80]:
        if not isinstance(a, dict): continue
        tipo = a.get('tipo')
        txt = str(a.get('texto') or '').strip()[:120]
        col = str(a.get('color') or '#38BDF8')[:20]
        if not re.fullmatch(r'#[0-9A-Fa-f]{6}', col): col = '#38BDF8'
        if tipo == 'flecha':
            pts = a.get('pts')
            if isinstance(pts, list) and len(pts) == 2:
                try:
                    ok = [[max(0.0, min(1.0, float(p[0]))), max(0.0, min(1.0, float(p[1])))] for p in pts]
                    out.append({'tipo': 'flecha', 'pts': ok, 'texto': txt, 'color': col})
                except Exception: pass
        elif tipo == 'circulo':
            try:
                cx = max(0.0, min(1.0, float(a.get('cx'))))
                cy = max(0.0, min(1.0, float(a.get('cy'))))
                r = max(0.015, min(0.45, float(a.get('r', 0.08))))
                out.append({'tipo': 'circulo', 'cx': cx, 'cy': cy, 'r': r, 'texto': txt, 'color': col})
            except Exception: pass
        elif tipo == 'texto' and txt:
            try:
                x = max(0.0, min(1.0, float(a.get('x'))))
                y = max(0.0, min(1.0, float(a.get('y'))))
                out.append({'tipo': 'texto', 'x': x, 'y': y, 'texto': txt, 'color': col})
            except Exception: pass
    return out

def _limpiar_ia(raw):
    if not isinstance(raw, dict): return None
    hs = []
    for h in (raw.get('hallazgos') or [])[:15]:
        if not isinstance(h, dict): continue
        tipo = str(h.get('tipo') or 'otro').strip().lower()
        if tipo not in IA_TIPOS_OK: tipo = 'otro'
        titulo = str(h.get('titulo') or '').strip()[:80]
        if not titulo: continue
        try:
            conf = max(0, min(100, int(round(float(h.get('confianza', 75))))))
            x = max(0.0, min(1.0, float(h.get('x', 0.5))))
            y = max(0.0, min(1.0, float(h.get('y', 0.5))))
            r = max(0.03, min(0.28, float(h.get('r', 0.08))))
        except Exception:
            continue
        hs.append({
            'tipo': tipo,
            'titulo': titulo,
            'confianza': conf,
            'x': round(x, 4),
            'y': round(y, 4),
            'r': round(r, 4),
            'clinico': str(h.get('clinico') or '').strip()[:400],
            'paciente': str(h.get('paciente') or '').strip()[:400],
        })
    return {
        'hallazgos': hs,
        'resumen_clinico': str(raw.get('resumen_clinico') or '').strip()[:1200],
        'resumen_paciente': str(raw.get('resumen_paciente') or '').strip()[:1200],
        'modelo': str(raw.get('modelo') or '')[:80],
        'fecha': str(raw.get('fecha') or '')[:40],
        'visible': bool(raw.get('visible', True)),
    }

def ajustes_def(raw=None):
    base_mm = escala_global() or PIXEL_PITCH_MM
    d = {'filtro': 'normal', 'rot': 0, 'rot_libre': 0.0, 'grid_mm': 0,
         'flipH': False, 'flipV': False, 'inv': False,
         'bri': 100, 'con': 100, 'mm_px': base_mm, 'mm_px_x': base_mm, 'mm_px_y': base_mm,
         'calibrada': False, 'sin_escala': False, 'panel_id': '', 'escala_origen': '',
         'cal_pts': None, 'cal_mm': None,
         'medidas': [], 'anotaciones': [], 'ia': None, 'crop': None}
    if isinstance(raw, str):
        try: raw = json.loads(raw or '{}')
        except Exception: raw = {}
    if isinstance(raw, dict):
        if raw.get('filtro') in FILTROS_OK: d['filtro'] = raw['filtro']
        if isinstance(raw.get('rot'), (int, float)): d['rot'] = int(round(float(raw['rot']) / 90.0) * 90) % 360
        if isinstance(raw.get('rot_libre'), (int, float)) and math.isfinite(float(raw['rot_libre'])):
            d['rot_libre'] = round(max(-45.0, min(45.0, float(raw['rot_libre']))), 2)
        if raw.get('grid_mm') in (0, 1, 5):
            d['grid_mm'] = int(raw['grid_mm'])
        for k in ('flipH', 'flipV', 'inv', 'calibrada', 'sin_escala'):
            if k in raw: d[k] = bool(raw[k])
        if isinstance(raw.get('bri'), (int, float)): d['bri'] = max(30, min(220, int(raw['bri'])))
        if isinstance(raw.get('con'), (int, float)): d['con'] = max(30, min(260, int(raw['con'])))
        orig = str(raw.get('escala_origen') or '').strip()[:32]
        if orig in ('panel', 'lima', 'dicom', 'dpi', 'manual', 'receptor'):
            d['escala_origen'] = orig
        pid = str(raw.get('panel_id') or '').strip()[:40]
        if pid:
            d['panel_id'] = pid
        usar_propia = d['calibrada'] or (d['escala_origen'] in ('panel', 'dicom', 'dpi', 'lima', 'manual', 'receptor') and not d['sin_escala'])
        if usar_propia and isinstance(raw.get('mm_px'), (int, float)) and 0.002 <= float(raw['mm_px']) <= 0.5:
            d['mm_px'] = float(raw['mm_px'])
            d['mm_px_x'] = d['mm_px']
            d['mm_px_y'] = d['mm_px']
            if isinstance(raw.get('mm_px_x'), (int, float)) and 0.002 <= float(raw['mm_px_x']) <= 0.5:
                d['mm_px_x'] = float(raw['mm_px_x'])
            if isinstance(raw.get('mm_px_y'), (int, float)) and 0.002 <= float(raw['mm_px_y']) <= 0.5:
                d['mm_px_y'] = float(raw['mm_px_y'])
        cpts = raw.get('cal_pts')
        if isinstance(cpts, list) and len(cpts) == 2:
            try:
                cp_ok = [[round(max(0.0, min(1.0, float(p[0]))), 5), round(max(0.0, min(1.0, float(p[1]))), 5)] for p in cpts]
                d['cal_pts'] = cp_ok
            except Exception:
                pass
        if isinstance(raw.get('cal_mm'), (int, float)) and 0.2 <= float(raw['cal_mm']) <= 250.0:
            d['cal_mm'] = round(float(raw['cal_mm']), 2)
        if isinstance(raw.get('medidas'), list):
            limpias = []
            for m in raw['medidas'][:60]:
                if not isinstance(m, dict): continue
                tipo = m.get('tipo', 'linea')
                if tipo not in ('linea', 'poli', 'angulo'): continue
                pts = m.get('pts')
                min_pts = 3 if tipo == 'angulo' else 2
                if not isinstance(pts, list) or len(pts) < min_pts: continue
                try:
                    ok = [[max(0.0, min(1.0, float(p[0]))), max(0.0, min(1.0, float(p[1])))]
                          for p in pts if isinstance(p, (list, tuple)) and len(p) == 2]
                except Exception:
                    continue
                if len(ok) < min_pts: continue
                if tipo == 'angulo': ok = ok[:3]
                item = {'tipo': tipo, 'pts': ok}
                nom = str(m.get('nombre') or '').strip()[:48]
                if nom: item['nombre'] = nom
                lo = m.get('lo')
                if isinstance(lo, (list, tuple)) and len(lo) == 2:
                    try:
                        lox = round(max(-0.85, min(0.85, float(lo[0]))), 4)
                        loy = round(max(-0.85, min(0.85, float(lo[1]))), 4)
                        if abs(lox) >= 0.001 or abs(loy) >= 0.001:
                            item['lo'] = [lox, loy]
                    except Exception:
                        pass
                limpias.append(item)
            d['medidas'] = limpias
        if 'anotaciones' in raw:
            d['anotaciones'] = _limpiar_anotaciones(raw.get('anotaciones'))
        if 'ia' in raw:
            d['ia'] = _limpiar_ia(raw.get('ia'))
        cr = raw.get('crop')
        if isinstance(cr, dict):
            try:
                cx = max(0.0, min(0.95, float(cr.get('x', 0))))
                cy = max(0.0, min(0.95, float(cr.get('y', 0))))
                cw = max(0.05, min(1.0 - cx, float(cr.get('w', 1))))
                ch = max(0.05, min(1.0 - cy, float(cr.get('h', 1))))
                if cw < 0.995 or ch < 0.995 or cx > 0.005 or cy > 0.005:
                    d['crop'] = {'x': round(cx, 5), 'y': round(cy, 5), 'w': round(cw, 5), 'h': round(ch, 5)}
            except Exception:
                pass
    return d

def estudio_completo(eid):
    e = q('SELECT * FROM estudios WHERE id=?', eid)
    if not e: return None
    e = e[0]; e['grupos'] = json.loads(e['grupos'] or '{}')
    tomas = q('SELECT * FROM tomas WHERE estudio_id=? ORDER BY orden', eid)
    for t in tomas: t['ajustes'] = ajustes_def(t.get('ajustes'))
    e['tomas'] = tomas
    p = q('SELECT * FROM pacientes WHERE id=?', e['paciente_id'])
    e['paciente'] = p[0] if p else None
    return e

def nueva_toma(eid, grupo='G1'):
    orden = (q('SELECT COALESCE(MAX(orden),0) m FROM tomas WHERE estudio_id=?', eid)[0]['m']) + 1
    return ex('INSERT INTO tomas(estudio_id,orden,grupo,creado,ajustes) VALUES(?,?,?,?,?)', eid, orden, grupo, '', '{}')

# ---------------- clinica (logo, doctor, firma) ----------------
def leer_clinica():
    try:
        if os.path.exists(CLIN_PATH): return json.load(open(CLIN_PATH, 'r', encoding='utf-8'))
    except Exception: pass
    return {'nombre': '', 'doctor': '', 'registro': '', 'contacto': '', 'logo': '', 'firma': ''}

def guardar_clinica(d):
    clean = {k: str(d.get(k, '') or '')[:(2_000_000 if k in ('logo', 'firma') else 300)]
             for k in ('nombre', 'doctor', 'registro', 'contacto', 'logo', 'firma')}
    tmp = CLIN_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f: json.dump(clean, f)
    os.replace(tmp, CLIN_PATH)
    return clean

# ---------------- procesar una toma y filtros 16-bit ----------------
def _c():
    import correccion
    correccion.configurar_dir_calibracion(os.path.join(DATOS, 'calibracion'))
    return correccion

def _guardar_oscura_ref(oscura):
    try:
        tmp = os.path.join(DATOS, f'oscura_ref.{threading.get_ident()}.tmp.npy')
        with open(tmp, 'wb') as f:
            np.save(f, oscura)
        os.replace(tmp, OSCURA_REF_PATH)
    except Exception:
        pass

def _guardar_maestro_16bit(carpeta, img):
    tmp = os.path.join(carpeta, f'maestro_16bit.{threading.get_ident()}.tmp.png')
    Image.fromarray(np.clip(np.rint(img), 0, 65535).astype('uint16')).save(tmp, 'PNG', compress_level=6)
    os.replace(tmp, os.path.join(carpeta, 'maestro_16bit.png'))

def evaluar_exposicion(arr_u8):
    """Evalúa rápidamente si una radiografía quedó demasiado oscura o quemada."""
    try:
        a = np.asarray(arr_u8, dtype=np.uint8)
        if a.size < 100: return {'estado': 'ok', 'aviso': ''}
        # Recortar 8 % de bordes del sensor para medir el área diagnóstica real
        h, w = a.shape[:2]
        dy, dx = max(1, h // 12), max(1, w // 12)
        roi = a[dy:h - dy, dx:w - dx]
        media = float(roi.mean())
        p10, p90 = float(np.percentile(roi, 10)), float(np.percentile(roi, 90))
        osc = float((roi < 18).mean())
        cla = float((roi > 242).mean())
        if media < 42 or osc > 0.58:
            return {'estado': 'subexpuesta', 'aviso': 'Toma muy oscura (posible subexposición): revisa si conviene repetirla'}
        if media > 218 or cla > 0.55:
            return {'estado': 'sobreexpuesta', 'aviso': 'Toma muy clara / quemada (posible sobreexposición): revisa si conviene repetirla'}
        if (p90 - p10) < 28:
            return {'estado': 'bajo_contraste', 'aviso': 'Toma con muy bajo contraste: prueba el filtro Nitidez/Endo o repite'}
        return {'estado': 'ok', 'aviso': ''}
    except Exception:
        return {'estado': 'ok', 'aviso': ''}

def guardar_imagenes(carpeta, expo, oscura):
    c = _c(); os.makedirs(carpeta, exist_ok=True)
    img = c.corregir(expo, oscura)
    mej = c.mejorar(img)[0]
    u8 = (mej * 255).astype('uint8')
    calidad = evaluar_exposicion(u8)
    im_u8 = Image.fromarray(u8)
    im_u8.save(os.path.join(carpeta, 'corregida.png'), compress_level=1)
    im_u8.resize((150, 206), Image.Resampling.BILINEAR).save(os.path.join(carpeta, 'thumb.jpg'), quality=80)
    def resto():
        try:
            _guardar_maestro_16bit(carpeta, img)
            _guardar_oscura_ref(oscura)
        except Exception: pass
    threading.Thread(target=resto, daemon=True).start()
    return calidad

def _como_sensor(img16, ruta_base):
    # El filtro espera lectura de sensor (más valor = más oscuro). En las importadas el maestro ya viene
    # como radiografía (se parece a la imagen base en vez de ser su negativo) y hay que darle la vuelta.
    if not os.path.exists(ruta_base): return img16
    base = np.asarray(Image.open(ruta_base).convert('L'), dtype=np.float32)
    if base.shape != img16.shape: return img16
    a, b = img16[::8, ::8].ravel(), base[::8, ::8].ravel()
    if a.std() == 0 or b.std() == 0 or np.corrcoef(a, b)[0, 1] <= 0: return img16
    return (65535.0 * np.exp(-2.0 * img16 / 65535.0)).astype(np.float32)

_filt_lock = threading.Lock()
def ruta_imagen_filtro(carpeta, filtro='normal'):
    if filtro not in FILTROS_OK or filtro == 'normal':
        return os.path.join(carpeta, 'corregida.png')
    dest = os.path.join(carpeta, f'f_{filtro}.png')
    if os.path.exists(dest): return dest
    with _filt_lock:
        if os.path.exists(dest): return dest
        f_m16 = os.path.join(carpeta, 'maestro_16bit.png')
        if os.path.exists(f_m16):
            c = _c()
            img16 = np.asarray(Image.open(f_m16), dtype=np.float32)
            img16 = _como_sensor(img16, os.path.join(carpeta, 'corregida.png'))
            u8 = c.a_png8(img16, modo=filtro)
            Image.fromarray(u8).save(dest, compress_level=6)
            return dest
        f_exp, f_osc = os.path.join(carpeta, 'expo.npy'), os.path.join(carpeta, 'oscura.npy')
        if os.path.exists(f_exp) and os.path.exists(f_osc):
            c = _c()
            u8 = c.a_png8(c.corregir(np.load(f_exp), np.load(f_osc)), modo=filtro)
            Image.fromarray(u8).save(dest, compress_level=6)
            return dest
        # respaldo si es una toma antigua sin .npy: mejora 8-bit
        base = os.path.join(carpeta, 'corregida.png')
        if not os.path.exists(base): return base
        im = Image.open(base).convert('L')
        if filtro == 'relieve':
            im = Image.blend(im, im.filter(ImageFilter.EMBOSS), 0.65)
        elif filtro in ('endo', 'nitidez'):
            im = ImageEnhance.Contrast(im.filter(ImageFilter.UnsharpMask(radius=2, percent=190, threshold=2))).enhance(1.22)
        elif filtro == 'caries':
            im = ImageEnhance.Contrast(im.filter(ImageFilter.UnsharpMask(radius=2.5, percent=160, threshold=3))).enhance(1.18)
        elif filtro == 'perio':
            im = ImageOps.autocontrast(im.filter(ImageFilter.UnsharpMask(radius=3, percent=140, threshold=2)), cutoff=1)
        im.save(dest, compress_level=1)
        return dest

def _tx_pt(x, y, aj):
    if aj.get('flipH'): x = 1.0 - x
    if aj.get('flipV'): y = 1.0 - y
    rot = aj.get('rot', 0) % 360
    if rot == 90: return (1.0 - y, x)
    if rot == 180: return (1.0 - x, 1.0 - y)
    if rot == 270: return (y, 1.0 - x)
    return (x, y)

def _inv_tx_pt(x, y, aj):
    rot = aj.get('rot', 0) % 360
    if rot == 90: x, y = y, 1.0 - x
    elif rot == 180: x, y = 1.0 - x, 1.0 - y
    elif rot == 270: x, y = 1.0 - y, x
    if aj.get('flipV'): y = 1.0 - y
    if aj.get('flipH'): x = 1.0 - x
    return (max(0.0, min(1.0, x)), max(0.0, min(1.0, y)))

def _guardar_resultado_ia(tid, creado, parsed):
    # el análisis tarda: se relee la toma para no pisar medidas o anotaciones hechas mientras tanto
    with _lock:
        cur = q('SELECT ajustes, creado FROM tomas WHERE id=?', tid)
        if not cur or cur[0].get('creado') != creado:
            raise ValueError('La toma cambió mientras se analizaba; vuelve a pedir el análisis')
        aj = ajustes_def(cur[0].get('ajustes'))
        aj['ia'] = parsed
        aj = ajustes_def(aj)
        ex('UPDATE tomas SET ajustes=? WHERE id=?', json.dumps(aj), tid)
    return aj

def _ia_a_original(h, aj):
    # la IA ve la imagen girada y recortada: primero se deshace el recorte y luego el giro
    x, y = float(h['x']), float(h['y'])
    cr = aj.get('crop')
    if isinstance(cr, dict):
        p1 = _tx_pt(cr['x'], cr['y'], aj); p2 = _tx_pt(cr['x'] + cr['w'], cr['y'] + cr['h'], aj)
        an, al = abs(p2[0] - p1[0]), abs(p2[1] - p1[1])
        x, y = min(p1[0], p2[0]) + x * an, min(p1[1], p2[1]) + y * al
        if 'r' in h: h['r'] = round(float(h['r']) * min(an, al), 4)
    ix, iy = _inv_tx_pt(x, y, aj)
    h['x'], h['y'] = round(ix, 4), round(iy, 4)

def _hex_rgb(h, defecto=(56, 189, 248)):
    try:
        h = h.lstrip('#')
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except Exception:
        return defecto

def _fuente_pil(sz):
    tam = max(14, int(sz))
    candidatas = (
        '/System/Library/Fonts/Helvetica.ttc',
        'C:\\Windows\\Fonts\\segoeui.ttf',
        'C:\\Windows\\Fonts\\arial.ttf',
        '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
    )
    for fp in candidatas:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, tam)
            except Exception:
                pass
    try:
        return ImageFont.load_default(size=tam)
    except Exception:
        return ImageFont.load_default()

def _pill_txt(draw, x, y, txt, w, h, font, bg=(10, 14, 22), fg=(224, 242, 254), border=None):
    if not txt: return
    bb = draw.textbbox((0, 0), txt, font=font)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    tx = max(8, min(w - tw - 14, x - tw / 2))
    ty = max(8, min(h - th - 14, y - th / 2))
    draw.rounded_rectangle([tx - 7, ty - 5, tx + tw + 7, ty + th + 5], radius=6, fill=bg, outline=border, width=2 if border else 0)
    draw.text((tx, ty), txt, fill=fg, font=font)

def _tx_px(x, y, aj, w, h):
    nx, ny = _tx_pt(x, y, aj)
    px, py = nx * w, ny * h
    rl = float(aj.get('rot_libre') or 0.0)
    if abs(rl) >= 0.05:
        ang = math.radians(rl)
        cx, cy = w / 2.0, h / 2.0
        dx, dy = px - cx, py - cy
        ca, sa = math.cos(ang), math.sin(ang)
        px, py = cx + dx * ca - dy * sa, cy + dx * sa + dy * ca
    return (px, py)

def _angulo_grados(pts_raw, w0, h0, mm_x, mm_y):
    ax, ay = (pts_raw[0][0] - pts_raw[1][0]) * w0 * mm_x, (pts_raw[0][1] - pts_raw[1][1]) * h0 * mm_y
    bx, by = (pts_raw[2][0] - pts_raw[1][0]) * w0 * mm_x, (pts_raw[2][1] - pts_raw[1][1]) * h0 * mm_y
    na, nb = math.hypot(ax, ay), math.hypot(bx, by)
    if na < 1e-6 or nb < 1e-6: return 0.0
    c = max(-1.0, min(1.0, (ax * bx + ay * by) / (na * nb)))
    return math.degrees(math.acos(c))

def _resumen_medidas_toma(aj, orig_size):
    meds = (aj or {}).get('medidas') or []
    if not meds: return []
    w0, h0 = orig_size
    sin_escala = bool(aj.get('sin_escala')) and not aj.get('calibrada')
    if not sin_escala and not aj.get('calibrada') and aj.get('escala_origen') not in ('panel', 'receptor', 'dicom', 'dpi', 'lima', 'manual'):
        mm_x, mm_y, _ = escala_para_tamano(w0, h0)
    else:
        mm_x = float(aj.get('mm_px_x') or aj.get('mm_px') or PIXEL_PITCH_MM)
        mm_y = float(aj.get('mm_px_y') or aj.get('mm_px') or PIXEL_PITCH_MM)
    out = []
    for idx, m in enumerate(meds, 1):
        pts_raw = m['pts']
        nom = (m.get('nombre') or '').strip()
        if m.get('tipo') == 'angulo' and len(pts_raw) >= 3:
            ang = _angulo_grados(pts_raw, w0, h0, mm_x or 1.0, mm_y or 1.0)
            val = f"{ang:.1f}°".replace('.', ',')
            out.append(f"{nom or f'Ángulo {idx}'}: {val}")
        else:
            dist_px = sum(math.hypot((pts_raw[i+1][0] - pts_raw[i][0]) * w0, (pts_raw[i+1][1] - pts_raw[i][1]) * h0)
                          for i in range(len(pts_raw) - 1))
            dist_mm = sum(math.hypot((pts_raw[i+1][0] - pts_raw[i][0]) * w0 * mm_x, (pts_raw[i+1][1] - pts_raw[i][1]) * h0 * mm_y)
                          for i in range(len(pts_raw) - 1))
            val = f"{dist_px:.0f} px" if sin_escala else f"{dist_mm:.1f} mm".replace('.', ',')
            def_nom = 'Conducto' if m.get('tipo') == 'poli' else f'Medida {idx}'
            out.append(f"{nom or def_nom}: {val}")
    return out

def _dibujar_medidas(im_rgb, aj, orig_size):
    meds = aj.get('medidas') or []
    if not meds: return im_rgb
    w, h = im_rgb.size
    w0, h0 = orig_size
    sin_escala = bool(aj.get('sin_escala')) and not aj.get('calibrada')
    if not sin_escala and not aj.get('calibrada') and aj.get('escala_origen') not in ('panel', 'receptor', 'dicom', 'dpi', 'lima', 'manual'):
        mm_x, mm_y, _ = escala_para_tamano(w0, h0)
    else:
        mm_x = float(aj.get('mm_px_x') or aj.get('mm_px') or PIXEL_PITCH_MM)
        mm_y = float(aj.get('mm_px_y') or aj.get('mm_px') or PIXEL_PITCH_MM)
    draw = ImageDraw.Draw(im_rgb)
    lw = max(2, int(round(min(w, h) / 380)))
    r = max(4, int(round(lw * 1.9)))
    font = _fuente_pil(min(w, h) / 40)
    for m in meds:
        pts_raw = m['pts']
        tipo = m.get('tipo', 'linea')
        nom = (m.get('nombre') or '').strip()
        lo = m.get('lo') if isinstance(m.get('lo'), (list, tuple)) and len(m.get('lo')) == 2 else None
        pts = [_tx_px(p[0], p[1], aj, w, h) for p in pts_raw]
        if tipo == 'angulo' and len(pts) >= 3:
            col = (251, 191, 36)
            fg = (254, 243, 199)
            bg = (22, 17, 8)
            draw.line([pts[0], pts[1]], fill=col, width=lw)
            draw.line([pts[1], pts[2]], fill=col, width=lw)
            for x, y in pts[:3]:
                draw.ellipse([x - r, y - r, x + r, y + r], fill=col, outline=(10, 16, 26), width=1)
            ang = _angulo_grados(pts_raw, w0, h0, mm_x or 1.0, mm_y or 1.0)
            val_txt = f"∠ {ang:.1f}°".replace('.', ',')
            txt = f"{nom} · {val_txt}" if nom else val_txt
            anc = pts[1]
        else:
            col = (56, 189, 248)
            fg = (224, 242, 254)
            bg = (10, 14, 22)
            dist_px = sum(math.hypot((pts_raw[i+1][0] - pts_raw[i][0]) * w0, (pts_raw[i+1][1] - pts_raw[i][1]) * h0)
                          for i in range(len(pts_raw) - 1))
            dist_mm = sum(math.hypot((pts_raw[i+1][0] - pts_raw[i][0]) * w0 * mm_x, (pts_raw[i+1][1] - pts_raw[i][1]) * h0 * mm_y)
                          for i in range(len(pts_raw) - 1))
            for i in range(len(pts) - 1):
                draw.line([pts[i], pts[i + 1]], fill=col, width=lw)
            for x, y in pts:
                draw.ellipse([x - r, y - r, x + r, y + r], fill=col, outline=(10, 16, 26), width=1)
            val_txt = f'{dist_px:.0f} px' if sin_escala else f'{dist_mm:.1f} mm'.replace('.', ',')
            txt = f"{nom} · {val_txt}" if nom else val_txt
            anc = pts[len(pts) // 2] if len(pts) > 2 else ((pts[0][0] + pts[1][0]) / 2, (pts[0][1] + pts[1][1]) / 2)
        if lo:
            lx, ly = _tx_px(max(0.02, min(0.98, (pts_raw[1][0] if tipo == 'angulo' else (pts_raw[len(pts_raw)//2][0] if len(pts_raw) > 2 else (pts_raw[0][0]+pts_raw[1][0])/2)) + lo[0])),
                            max(0.02, min(0.98, (pts_raw[1][1] if tipo == 'angulo' else (pts_raw[len(pts_raw)//2][1] if len(pts_raw) > 2 else (pts_raw[0][1]+pts_raw[1][1])/2)) + lo[1])), aj, w, h)
            if math.hypot(lx - anc[0], ly - anc[1]) > max(16, lw * 5):
                draw.line([anc, (lx, ly)], fill=col, width=max(1, lw - 1))
            _pill_txt(draw, lx, ly, txt, w, h, font, bg=bg, fg=fg, border=col)
        else:
            _pill_txt(draw, anc[0], anc[1] - max(18, lw * 6), txt, w, h, font, bg=bg, fg=fg, border=col)
    return im_rgb

def _dibujar_anotaciones(im_rgb, aj):
    anots = aj.get('anotaciones') or []
    if not anots: return im_rgb
    w, h = im_rgb.size
    draw = ImageDraw.Draw(im_rgb)
    lw = max(3, int(round(min(w, h) / 320)))
    font = _fuente_pil(min(w, h) / 36)
    for a in anots:
        col = _hex_rgb(a.get('color', '#38BDF8'))
        tipo = a.get('tipo')
        if tipo == 'flecha':
            p0 = _tx_px(a['pts'][0][0], a['pts'][0][1], aj, w, h)
            p1 = _tx_px(a['pts'][1][0], a['pts'][1][1], aj, w, h)
            draw.line([p0, p1], fill=col, width=lw)
            ang = math.atan2(p1[1] - p0[1], p1[0] - p0[0])
            hl = max(14, lw * 4.5)
            a1 = (p1[0] - hl * math.cos(ang - 0.42), p1[1] - hl * math.sin(ang - 0.42))
            a2 = (p1[0] - hl * math.cos(ang + 0.42), p1[1] - hl * math.sin(ang + 0.42))
            draw.polygon([p1, a1, a2], fill=col)
            if a.get('texto'):
                _pill_txt(draw, p0[0], p0[1] - max(18, lw * 5), a['texto'], w, h, font, bg=(11, 19, 32), fg=(224, 242, 254), border=col)
        elif tipo == 'circulo':
            cx, cy = _tx_px(a['cx'], a['cy'], aj, w, h)
            rad = a['r'] * min(w, h)
            draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], outline=col, width=lw)
            if a.get('texto'):
                _pill_txt(draw, cx, cy - rad - max(16, lw * 4), a['texto'], w, h, font, bg=(11, 19, 32), fg=(224, 242, 254), border=col)
        elif tipo == 'texto':
            px, py = _tx_px(a['x'], a['y'], aj, w, h)
            _pill_txt(draw, px, py, a.get('texto', ''), w, h, font, bg=(11, 19, 32), fg=(224, 242, 254), border=col)
    return im_rgb

def _color_ia(tipo):
    if tipo in ('caries', 'restauracion'): return (251, 191, 36), (254, 243, 199), (26, 20, 10)
    if tipo in ('lesion_apical', 'fractura'): return (251, 113, 133), (254, 205, 211), (28, 14, 18)
    return (56, 189, 248), (224, 242, 254), (11, 19, 32)

def _dibujar_ia(im_rgb, aj):
    ia = aj.get('ia')
    if not ia or not ia.get('visible', True) or not ia.get('hallazgos'): return im_rgb
    w, h = im_rgb.size
    draw = ImageDraw.Draw(im_rgb)
    lw = max(3, int(round(min(w, h) / 320)))
    font = _fuente_pil(min(w, h) / 40)
    for hz in ia['hallazgos']:
        col, fg, bg = _color_ia(hz.get('tipo', 'otro'))
        cx, cy = _tx_px(hz['x'], hz['y'], aj, w, h)
        rad = hz.get('r', 0.08) * min(w, h)
        draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], outline=col, width=lw)
        draw.ellipse([cx - rad + lw + 2, cy - rad + lw + 2, cx + rad - lw - 2, cy + rad - lw - 2], outline=(10, 10, 14), width=1)
        etq = f"IA: {hz['titulo']} · {hz['confianza']}%"
        _pill_txt(draw, cx, cy + rad + max(14, lw * 4), etq, w, h, font, bg=bg, fg=fg, border=col)
    return im_rgb

def render_toma_export(tid, incluir_medidas=True, incluir_anot=True, incluir_ia=True):
    rows = q('SELECT * FROM tomas WHERE id=?', tid)
    if not rows: return None
    aj = ajustes_def(rows[0].get('ajustes'))
    carpeta = dir_toma(tid)
    ruta = ruta_imagen_filtro(carpeta, aj['filtro'])
    if not os.path.exists(ruta): return None
    im = Image.open(ruta).convert('L')
    orig_size = im.size
    if aj['inv']: im = ImageOps.invert(im)
    if aj['bri'] != 100: im = ImageEnhance.Brightness(im).enhance(aj['bri'] / 100.0)
    if aj['con'] != 100: im = ImageEnhance.Contrast(im).enhance(aj['con'] / 100.0)
    im_rgb = im.convert('RGB')
    if aj['flipH']: im_rgb = im_rgb.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if aj['flipV']: im_rgb = im_rgb.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    rot = aj['rot'] % 360
    if rot == 90: im_rgb = im_rgb.transpose(Image.Transpose.ROTATE_270)
    elif rot == 180: im_rgb = im_rgb.transpose(Image.Transpose.ROTATE_180)
    elif rot == 270: im_rgb = im_rgb.transpose(Image.Transpose.ROTATE_90)
    rl = float(aj.get('rot_libre') or 0.0)
    if abs(rl) >= 0.05:
        im_rgb = im_rgb.rotate(-rl, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=(0, 0, 0))
    if incluir_medidas and aj['medidas']:
        im_rgb = _dibujar_medidas(im_rgb, aj, orig_size)
    if incluir_anot and aj['anotaciones']:
        im_rgb = _dibujar_anotaciones(im_rgb, aj)
    if incluir_ia and aj.get('ia'):
        im_rgb = _dibujar_ia(im_rgb, aj)
    cr = aj.get('crop')
    if isinstance(cr, dict):
        w, h = im_rgb.size
        p1 = _tx_pt(cr['x'], cr['y'], aj)
        p2 = _tx_pt(cr['x'] + cr['w'], cr['y'] + cr['h'], aj)
        x0 = max(0, min(w - 2, int(round(min(p1[0], p2[0]) * w))))
        y0 = max(0, min(h - 2, int(round(min(p1[1], p2[1]) * h))))
        x1 = max(x0 + 2, min(w, int(round(max(p1[0], p2[0]) * w))))
        y1 = max(y0 + 2, min(h, int(round(max(p1[1], p2[1]) * h))))
        im_rgb = im_rgb.crop((x0, y0, x1, y1))
    return im_rgb

def _precarga():
    c = _c(); c._cal(); c.mejorar(np.random.default_rng(0).normal(6000, 300, (ROWS, COLS)).astype(np.float32))

captura_msg = {'estado': 'detenida', 'texto': '', 'ultima': None, 'preview': None}
estudio_activo = {'id': None}
_estado_cv = threading.Condition()
_estado_ver = [0]

def _notificar_estado():
    with _estado_cv:
        _estado_ver[0] += 1
        _estado_cv.notify_all()

def _set_captura(**kw):
    captura_msg.update(**kw)
    _notificar_estado()

def _ultimo_grupo(eid):
    r = q('SELECT grupo FROM tomas WHERE estudio_id=? ORDER BY orden DESC LIMIT 1', eid)
    return r[0]['grupo'] if r else 'G1'

def _ajustes_captura_panel(w, h):
    # La captura por USB sale siempre del sensor Pluto: elegir otro panel (para archivos importados) no cambia sus mm.
    p = leer_panel_escala()
    if (p['cols_nat'], p['rows_nat']) != (w, h):
        p = _normalizar_panel_cfg({'panel_id': PANEL_DEF_ID})
    mx, my, _ = escala_para_tamano(w, h, p)
    return ajustes_def({
        'mm_px': (mx + my) / 2.0,
        'mm_px_x': mx,
        'mm_px_y': my,
        'calibrada': False,
        'sin_escala': False,
        'panel_id': p['panel_id'],
        'escala_origen': 'panel',
    })

def procesar(expo, oscura):
    t0 = time.time(); eid = estudio_activo['id']
    h_cap, w_cap = expo.shape[:2] if hasattr(expo, 'shape') and len(expo.shape) >= 2 else (ROWS, COLS)
    aj_cap = _ajustes_captura_panel(w_cap, h_cap)
    if eid is None or not q('SELECT 1 FROM estudios WHERE id=?', eid):
        nom = datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:19]
        carpeta = os.path.join(DATOS, 'sin_estudio', nom)
        cal = guardar_imagenes(carpeta, expo, oscura)
        _guardar_json(os.path.join(carpeta, 'meta_escala.json'), aj_cap)
        captura_msg['ultima'] = {'sin_estudio': True, 'carpeta': nom, 'ts': time.time(), 'calidad': cal}
        return carpeta
    with _lock:
        pend = q("SELECT id FROM tomas WHERE estudio_id=? AND estado='pendiente' ORDER BY orden LIMIT 1", eid)
        tid = pend[0]['id'] if pend else nueva_toma(eid, _ultimo_grupo(eid))
        carpeta = dir_toma(tid); cal = guardar_imagenes(carpeta, expo, oscura)
        ex("UPDATE tomas SET estado='lista', creado=?, ajustes=? WHERE id=?",
           datetime.now().isoformat(timespec='seconds'), json.dumps(aj_cap), tid)
    captura_msg['ultima'] = {'toma_id': tid, 'estudio_id': eid, 'ts': time.time(), 'seg_proceso': round(time.time() - t0, 2), 'calidad': cal}
    return carpeta

def procesar_avisando(expo, oscura):
    # un fallo al guardar (disco lleno, permisos) tiene que verse en pantalla, no morir en silencio
    try:
        r = procesar(expo, oscura); captura_msg['fallo'] = None; return r
    except Exception as e:
        print('NO SE GUARDÓ la radiografía:', e, flush=True)
        captura_msg['fallo'] = {'ts': time.time(), 'texto': 'La radiografía NO se guardó (%s). Revisa el espacio en disco antes de volver a disparar.' % str(e)[:80]}
        return None

def _parse_ds_nums(raw_bytes_or_val):
    if raw_bytes_or_val is None:
        return []
    if isinstance(raw_bytes_or_val, (bytes, bytearray)):
        txt = raw_bytes_or_val.decode('latin1', 'ignore').strip('\x00 ')
        parts = txt.split('\\')
    elif hasattr(raw_bytes_or_val, '__iter__') and not isinstance(raw_bytes_or_val, str):
        # list, tuple y tambien MultiValue de pydicom (PixelSpacing), que no hereda de list
        parts = [str(x) for x in raw_bytes_or_val]
    else:
        parts = str(raw_bytes_or_val).split('\\')
    out = []
    for p in parts:
        p = p.strip().replace(',', '.')
        if not p:
            continue
        try:
            v = float(p)
            if math.isfinite(v):
                out.append(v)
        except Exception:
            pass
    return out

def _compensar_magnificacion_dicom(mm_x, mm_y, mag=None, sid=None, sod=None):
    factor = None
    if mag is not None and 1.01 <= mag <= 2.5:
        factor = mag
    elif sid is not None and sod is not None and sod > 0:
        r = sid / sod
        if 1.01 <= r <= 2.5:
            factor = r
    if factor:
        return mm_x / factor, mm_y / factor
    return mm_x, mm_y

def _escala_dpi_pil(im):
    """Extrae escala fisica (mm_x, mm_y) de DPI/TIFF solo si corresponde a resolucion radiografica real (>=400 DPI)."""
    try:
        dpi = im.info.get('dpi')
        if isinstance(dpi, (list, tuple)) and len(dpi) >= 2:
            dx, dy = float(dpi[0]), float(dpi[1])
            if dx >= 400.0 and dy >= 400.0:
                mx, my = 25.4 / dx, 25.4 / dy
                if 0.004 <= mx <= 0.065 and 0.004 <= my <= 0.065:
                    return (mx, my)
    except Exception:
        pass
    return None

def _decodificar_dicom_2d_fallback(raw):
    """Lector DICOM 2D sin comprimir (Explicit/Implicit VR Little-Endian) sin dependencias externas."""
    off = 132 if len(raw) > 132 and raw[128:132] == b'DICM' else 0
    explicit = True
    tags_map = {}
    px_bytes = None
    vrs_long = {b'OB', b'OD', b'OF', b'OL', b'OW', b'SQ', b'UC', b'UN', b'UR', b'UT'}
    vrs_conocidos = vrs_long | {
        b'AE', b'AS', b'AT', b'CS', b'DA', b'DS', b'DT', b'FL', b'FD',
        b'IS', b'LO', b'LT', b'PN', b'SH', b'SL', b'SS', b'ST', b'TM', b'UI', b'UL', b'US',
    }
    n = len(raw)
    while off + 8 <= n:
        g, el = struct.unpack_from('<HH', raw, off)
        if g == 0xFFFE:
            ln = struct.unpack_from('<I', raw, off + 4)[0]
            off += 8 + (0 if ln == 0xFFFFFFFF else ln)
            continue
        vr = raw[off + 4:off + 6]
        if g != 0x0002 and vr not in vrs_conocidos:
            explicit = False
        if g == 0x0002 or explicit:
            if vr in vrs_long:
                if off + 12 > n: break
                ln = struct.unpack_from('<I', raw, off + 8)[0]
                v_off = off + 12
            else:
                ln = struct.unpack_from('<H', raw, off + 6)[0]
                v_off = off + 8
        else:
            ln = struct.unpack_from('<I', raw, off + 4)[0]
            v_off = off + 8
        if ln == 0xFFFFFFFF:
            if (g, el) == (0x7FE0, 0x0010):
                raise ValueError('DICOM comprimido requiere pydicom')
            off = v_off
            continue
        if v_off + ln > n:
            break
        val = raw[v_off:v_off + ln]
        if (g, el) == (0x7FE0, 0x0010):
            px_bytes = val
            break
        tags_map[(g, el)] = val
        off = v_off + ln
    if not px_bytes:
        raise ValueError('El archivo DICOM no contiene imagen 2D válida')
    rows = struct.unpack('<H', tags_map[(0x0028, 0x0010)][:2])[0]
    cols = struct.unpack('<H', tags_map[(0x0028, 0x0011)][:2])[0]
    bits = struct.unpack('<H', tags_map.get((0x0028, 0x0100), b'\x10\x00')[:2])[0]
    signed = struct.unpack('<H', tags_map.get((0x0028, 0x0103), b'\x00\x00')[:2])[0] == 1
    photo = tags_map.get((0x0028, 0x0004), b'MONOCHROME2').decode('latin1', 'ignore').strip('\x00 ')
    dt = ('<i2' if signed else '<u2') if bits > 8 else 'u1'
    cnt = rows * cols
    arr = np.frombuffer(px_bytes[:cnt * (2 if bits > 8 else 1)], dtype=dt).reshape(rows, cols).astype(np.float32)
    if photo == 'MONOCHROME1':
        arr = float(arr.max()) - arr
    mm_xy = None
    mag = (_parse_ds_nums(tags_map.get((0x0018, 0x1114))) or [None])[0]
    sid = (_parse_ds_nums(tags_map.get((0x0018, 0x1110))) or [None])[0]
    sod = (_parse_ds_nums(tags_map.get((0x0018, 0x1111))) or [None])[0]
    for t_ps, es_detector in (
        ((0x0028, 0x0030), False),
        ((0x0018, 0x2010), False),
        ((0x0018, 0x1164), True),
    ):
        if t_ps in tags_map:
            nums = _parse_ds_nums(tags_map[t_ps])
            if nums:
                # DICOM ordena [row_spacing (Y), col_spacing (X)]
                my = nums[0]
                mx = nums[1] if len(nums) >= 2 else nums[0]
                if es_detector:
                    mx, my = _compensar_magnificacion_dicom(mx, my, mag, sid, sod)
                if 0.002 <= mx <= 0.5 and 0.002 <= my <= 0.5:
                    mm_xy = (mx, my)
                    break
    return arr, mm_xy

def _leer_dicom_2d(raw_bytes):
    """Lee una radiografía 2D DICOM (.dcm/.ima/.rvg) devolviendo (array_float32, (mm_x, mm_y) o None)."""
    try:
        import pydicom
        ds = pydicom.dcmread(io.BytesIO(raw_bytes))
        arr = ds.pixel_array.astype(np.float32)
        if arr.ndim == 3:
            # Si es RGB toma luminancia; si es multiframe toma el cuadro central
            if arr.shape[-1] in (3, 4):
                arr = arr[..., :3].mean(axis=-1)
            else:
                arr = arr[arr.shape[0] // 2]
        slope = float(getattr(ds, 'RescaleSlope', 1.0) or 1.0)
        inter = float(getattr(ds, 'RescaleIntercept', 0.0) or 0.0)
        arr = arr * slope + inter
        if str(getattr(ds, 'PhotometricInterpretation', '')).strip() == 'MONOCHROME1':
            arr = float(arr.max()) - arr
        mag = (_parse_ds_nums(getattr(ds, 'EstimatedRadiographicMagnificationFactor', None)) or [None])[0]
        sid = (_parse_ds_nums(getattr(ds, 'DistanceSourceToDetector', None)) or [None])[0]
        sod = (_parse_ds_nums(getattr(ds, 'DistanceSourceToPatient', None)) or [None])[0]
        mm_xy = None
        for attr, es_detector in (
            ('PixelSpacing', False),
            ('NominalScannedPixelSpacing', False),
            ('ImagerPixelSpacing', True),
        ):
            ps = getattr(ds, attr, None)
            if ps is not None:
                nums = _parse_ds_nums(ps)
                if nums:
                    my = nums[0]
                    mx = nums[1] if len(nums) >= 2 else nums[0]
                    if es_detector:
                        mx, my = _compensar_magnificacion_dicom(mx, my, mag, sid, sod)
                    if 0.002 <= mx <= 0.5 and 0.002 <= my <= 0.5:
                        mm_xy = (mx, my)
                        break
        return arr, mm_xy
    except ImportError:
        return _decodificar_dicom_2d_fallback(raw_bytes)

def _normalizar_a_u16_y_u8(arr_f32):
    """Devuelve (arr16, arr8, k). k es el factor de reduccion aplicado (1.0 si no se redujo):
    quien tenga un tamano de pixel en mm debe dividirlo por k."""
    arr = np.asarray(arr_f32, dtype=np.float32)
    if arr.size == 0:
        raise ValueError('Imagen vacía')
    h, w = arr.shape[:2]
    k = 1.0
    if max(w, h) > 2200:
        k = 2200.0 / max(w, h)
        nw, nh = max(1, int(round(w * k))), max(1, int(round(h * k)))
        lo0, hi0 = float(arr.min()), float(arr.max())
        escala = 65535.0 / max(hi0 - lo0, 1e-5)
        u16_tmp = np.clip((arr - lo0) * escala, 0, 65535).astype(np.uint16)
        im16 = Image.fromarray(u16_tmp).resize((nw, nh), Image.Resampling.BILINEAR)
        arr = np.asarray(im16, dtype=np.float32)
    lo, hi = np.percentile(arr, [0.4, 99.8])
    if hi - lo < 1e-4:
        lo, hi = float(arr.min()), float(arr.max())
    norm = np.clip((arr - lo) / max(hi - lo, 1e-5), 0.0, 1.0)
    arr16 = np.rint(norm * 65535.0).astype(np.uint16)
    arr8 = np.rint(norm * 255.0).astype(np.uint8)
    return arr16, arr8, k

def importar_archivo_bytes(raw_bytes, nombre_archivo='', eid=None, desde_hotfolder=False):
    ext = os.path.splitext((nombre_archivo or '').lower())[1]
    es_dcm = ext in ('.dcm', '.ima', '.rvg') or (len(raw_bytes) > 132 and raw_bytes[128:132] == b'DICM')
    arr16 = None
    mm_xy = None
    escala_origen = ''
    if es_dcm:
        arr_f, mm_xy = _leer_dicom_2d(raw_bytes)
        arr16, arr8, k = _normalizar_a_u16_y_u8(arr_f)
        if mm_xy and k < 1.0:
            mm_xy = (mm_xy[0] / k, mm_xy[1] / k)
        if mm_xy:
            escala_origen = 'dicom'
        im = Image.fromarray(arr8, mode='L')
    else:
        with Image.open(io.BytesIO(raw_bytes)) as im_in:
            im_in.load()
            dpi_xy = _escala_dpi_pil(im_in)
            im_t = ImageOps.exif_transpose(im_in)
            if dpi_xy and im_t.size != im_in.size:
                dpi_xy = (dpi_xy[1], dpi_xy[0])
            arr_raw = np.asarray(im_t)
            if arr_raw.ndim == 2 and arr_raw.dtype in (np.uint16, np.int16, np.int32, np.float32, np.float64):
                arr16, arr8, k = _normalizar_a_u16_y_u8(arr_raw.astype(np.float32))
                if dpi_xy and k < 1.0:
                    dpi_xy = (dpi_xy[0] / k, dpi_xy[1] / k)
                im = Image.fromarray(arr8, mode='L')
            else:
                im = im_t.convert('L')
            if dpi_xy:
                mm_xy = dpi_xy
                escala_origen = 'dpi'
    if mm_xy is None and desde_hotfolder:
        p = leer_panel_escala()
        if p.get('aplicar_hotfolder'):
            mx, my, match = escala_para_tamano(im.size[0], im.size[1], p)
            if match:
                mm_xy = (mx, my)
                escala_origen = 'panel'
    return importar_imagen_pil(im, eid=eid, arr16=arr16, mm_px=mm_xy, importada=True, escala_origen=escala_origen)

def importar_imagen_pil(im_pil, eid=None, arr16=None, mm_px=None, importada=False, escala_origen=''):
    """importada=True: la imagen viene de un archivo y no del sensor, asi que solo tiene escala
    si el archivo la trae (mm_px / DPI radiografico / hotfolder con panel). Sin ella, queda sin_escala."""
    im = ImageOps.exif_transpose(im_pil).convert('L') if arr16 is None else im_pil.convert('L')
    w, h = im.size
    if isinstance(mm_px, (tuple, list)) and len(mm_px) >= 2:
        mm_x, mm_y = float(mm_px[0]), float(mm_px[1])
    elif mm_px is not None:
        mm_x = mm_y = float(mm_px)
    else:
        mm_x = mm_y = None
    if arr16 is None and max(w, h) > 2200:
        k = 2200.0 / max(w, h)
        if mm_x and mm_y:
            mm_x /= k
            mm_y /= k
        im = im.resize((max(1, int(round(w * k))), max(1, int(round(h * k)))), Image.Resampling.LANCZOS)
    cal = evaluar_exposicion(np.asarray(im, dtype=np.uint8))
    thumb = ImageOps.pad(im, (150, 206), method=Image.Resampling.LANCZOS, color=10)
    aj_obj = None
    if mm_x and mm_y and 0.002 <= mm_x <= 0.5 and 0.002 <= mm_y <= 0.5:
        p = leer_panel_escala()
        aj_obj = ajustes_def({
            'mm_px': (mm_x + mm_y) / 2.0,
            'mm_px_x': mm_x,
            'mm_px_y': mm_y,
            'calibrada': escala_origen != 'panel',
            'sin_escala': False,
            'panel_id': p['panel_id'] if escala_origen == 'panel' else '',
            'escala_origen': escala_origen or 'dicom',
        })
    elif importada:
        aj_obj = ajustes_def({'sin_escala': True})
    if eid is None:
        eid = estudio_activo['id']
    if eid is None or not q('SELECT 1 FROM estudios WHERE id=?', eid):
        nom = datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:19]
        carpeta = os.path.join(DATOS, 'sin_estudio', nom)
        os.makedirs(carpeta, exist_ok=True)
        im.save(os.path.join(carpeta, 'corregida.png'), compress_level=1)
        thumb.save(os.path.join(carpeta, 'thumb.jpg'), quality=82)
        if arr16 is not None:
            _guardar_maestro_16bit(carpeta, arr16)
        if aj_obj is not None:
            _guardar_json(os.path.join(carpeta, 'meta_escala.json'), aj_obj)
        captura_msg['ultima'] = {'sin_estudio': True, 'carpeta': nom, 'ts': time.time(), 'calidad': cal}
        return {'sin_estudio': True, 'carpeta': nom, 'calidad': cal}
    with _lock:
        pend = q("SELECT id FROM tomas WHERE estudio_id=? AND estado='pendiente' ORDER BY orden LIMIT 1", eid)
        tid = pend[0]['id'] if pend else nueva_toma(eid, _ultimo_grupo(eid))
        carpeta = dir_toma(tid)
        os.makedirs(carpeta, exist_ok=True)
        im.save(os.path.join(carpeta, 'corregida.png'), compress_level=1)
        thumb.save(os.path.join(carpeta, 'thumb.jpg'), quality=82)
        if arr16 is not None:
            _guardar_maestro_16bit(carpeta, arr16)
        aj_str = json.dumps(aj_obj) if aj_obj is not None else '{}'
        ex("UPDATE tomas SET estado='lista', creado=?, ajustes=? WHERE id=?",
           datetime.now().isoformat(timespec='seconds'), aj_str, tid)
    captura_msg['ultima'] = {'toma_id': tid, 'estudio_id': eid, 'ts': time.time(), 'importada': True, 'calidad': cal}
    return {'toma_id': tid, 'estudio_id': eid, 'calidad': cal}

class VigilanteCarpeta(threading.Thread):
    daemon = True
    # shortcut: en memoria; si el archivo sigue sin poder moverse, se reimporta una vez al reabrir la app
    ya_importados = set()
    def run(self):
        while True:
            try:
                fcfg = leer_fuentes()
                ruta = fcfg['hotfolder_ruta']
                if fcfg['hotfolder_activo'] and ruta and os.path.isdir(ruta):
                    archivos = sorted(
                        fn for fn in os.listdir(ruta)
                        if not fn.startswith('.') and fn.lower().endswith(IMG_EXTS)
                        and os.path.isfile(os.path.join(ruta, fn))
                    )
                    for fn in archivos:
                        src = os.path.join(ruta, fn)
                        try:
                            s1 = os.path.getsize(src)
                            time.sleep(0.25)
                            if not os.path.exists(src): continue
                            s2 = os.path.getsize(src)
                            if s2 <= 0 or s1 != s2: continue
                            marca = (src, s2, os.stat(src).st_mtime_ns)
                            if marca in self.ya_importados: continue
                            with open(src, 'rb') as fh:
                                raw_b = fh.read()
                            importar_archivo_bytes(raw_b, fn, desde_hotfolder=True)
                            self.ya_importados.add(marca)
                            # El original ya importado se guarda en la carpeta privada de la app,
                            # no en el Escritorio (que puede sincronizarse con iCloud u OneDrive).
                            proc_dir = os.path.join(DATOS, 'originales_importados')
                            os.makedirs(proc_dir, exist_ok=True)
                            dest_name = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{fn}"
                            shutil.move(src, os.path.join(proc_dir, dest_name))
                        except Exception as e:
                            print('hotfolder error:', os.path.splitext(fn)[1] or 'archivo', type(e).__name__, flush=True)
            except Exception:
                pass
            time.sleep(1.2)

# ---------------- hilo de captura (sensor) ----------------
# ---------------- vista previa: la mitad de exposicion llega ~3 s antes que la oscura ----------------
RAPIDO = os.environ.get('RX_RAPIDO', '1') == '1'   # imagen definitiva al llegar la exposicion, con la oscura promedio de tomas anteriores
_darks = []          # ultimas oscuras (memoria); si no hay, se usa la mas reciente guardada en disco
PREVIEW = {'png': None}

def _oscura_ref():
    if _darks: return np.mean(_darks, axis=0).astype(np.float32)
    if os.path.exists(OSCURA_REF_PATH): return np.load(OSCURA_REF_PATH).astype(np.float32)
    fs = glob.glob(os.path.join(DATOS, '**', 'oscura.npy'), recursive=True)
    return np.load(max(fs, key=os.path.getmtime)).astype(np.float32) if fs else None

def _lanzar_preview(expo):
    def f():
        try:
            ref = _oscura_ref()
            if ref is None: return
            c = _c(); mej = c.mejorar(c.corregir(expo, ref))[0]
            b = io.BytesIO(); Image.fromarray((mej * 255).astype('uint8')).save(b, 'PNG', compress_level=1)
            PREVIEW['png'] = b.getvalue(); captura_msg['preview'] = time.time()
        except Exception as e: print('vista previa fallo:', repr(e), flush=True)
    threading.Thread(target=f, daemon=True).start()

def _comparar_oscura(carpeta, expo, oscura_real, seg):
    """Modo rapido: actualiza oscura_ref global y maestro_16bit.png con la oscura real sin guardar crudos .npy."""
    try:
        _guardar_oscura_ref(oscura_real)
        c = _c()
        img = c.corregir(expo, oscura_real)
        _guardar_maestro_16bit(carpeta, img)
        real = c.mejorar(img)[0]
        rap = np.asarray(Image.open(os.path.join(carpeta, 'corregida.png')), dtype=np.float32) / 255
        d = (real - rap) * 255
        print('COMPARACION rapida vs oscura real (niveles de 0-255): dif media %.2f, desv %.2f, p99 %.1f, max %.0f; oscura llego a los %.1fs' % (d.mean(), d.std(), np.percentile(np.abs(d), 99), np.abs(d).max(), seg), flush=True)
    except Exception as e: print('comparacion fallo:', repr(e), flush=True)

_pluto_activo = [None]
_forzar_reconectar = threading.Event()
_parar_sensor = threading.Event()
_ultimo_exec = [0.0]

def _cerrar_sensor_activo():
    p = _pluto_activo[0]
    _pluto_activo[0] = None
    if p is not None:
        try: p.close()
        except Exception: pass

def _al_salir(*_):
    _parar_sensor.set()
    _cerrar_sensor_activo()
    if _:
        sys.exit(0)

atexit.register(_cerrar_sensor_activo)
try:
    signal.signal(signal.SIGTERM, _al_salir)
    signal.signal(signal.SIGINT, _al_salir)
except Exception:
    pass

def _mac_ve_sensor():
    if sys.platform != 'darwin':
        return False
    try:
        out = subprocess.run(['ioreg', '-p', 'IOUSB', '-w0'], capture_output=True, timeout=4).stdout
        if b'iRay' in out or b'Pluto' in out:
            return True
        # FT232H (VID 0x0403 = 1027, PID 0x6014 = 24596)
        if (b'1027' in out or b'0x403' in out or b'FT232' in out) and (b'24596' in out or b'0x6014' in out or b'Single RS232' in out):
            return True
        return False
    except Exception:
        return False

class Captura(threading.Thread):
    daemon = True
    def run(self):
        try:
            from iray_pluto_libusb import abrir_sensor_pluto, limpiar_cache_usb
        except Exception as e:
            captura_msg.update(estado='error', texto='No se pudo cargar el driver: %s' % e); return
        fallos_con_mac = 0
        while not _parar_sensor.is_set():
            p = None
            _forzar_reconectar.clear()
            try:
                captura_msg.update(estado='buscando', texto='Buscando el sensor…', prog=0)
                limpiar_cache_usb()
                p = abrir_sensor_pluto()
                _pluto_activo[0] = p
                r1, r2, r3 = p.handshake()
                if not any((r1, r2, r3)):
                    # Reintento limpio tras purgar buffers (evita quedar "en verde" pero sordo tras reposo/reapertura)
                    try:
                        if hasattr(p, 'purge_buffers'): p.purge_buffers()
                        elif hasattr(p, 'f'): p.f.purge_buffers()
                    except Exception: pass
                    time.sleep(0.15)
                    r1, r2, r3 = p.handshake()
                    if not any((r1, r2, r3)):
                        raise RuntimeError('Sensor sin respuesta en handshake, reintentando')
                fallos_con_mac = 0
                _set_captura(estado='esperando', texto='Listo: dispara cuando estés listo', prog=0)
                fr = {0x22: np.zeros((ROWS, COLS), '<u2'), 0x23: np.zeros((ROWS, COLS), '<u2')}
                n = {0x22: 0, 0x23: 0}
                t_ult = time.monotonic(); t_ini = None; t_fin = {}; prev_ok = False; rapida_box = [None]; rapida_ev = None; ult_prog = 0
                prev_wall = time.time(); prev_mono = time.monotonic(); t_ping = prev_mono
                while not _parar_sensor.is_set():
                    if _forzar_reconectar.is_set():
                        print('Reconexión manual/reposo solicitada: reiniciando enlace USB…', flush=True)
                        break
                    now_wall = time.time(); now_mono = time.monotonic()
                    # Detecta cierre de tapa / reposo del Mac (salto de reloj real o pausa prolongada del hilo)
                    if (now_mono - prev_mono) > 4.5 or abs((now_wall - prev_wall) - (now_mono - prev_mono)) > 4.5:
                        print('Reposo de macOS detectado: reconectando sensor USB…', flush=True)
                        break
                    prev_wall, prev_mono = now_wall, now_mono

                    it = p.next_item(0.45)
                    if not it:
                        if (n[0x22] or n[0x23]) and (time.monotonic() - t_ult) > 6:
                            # en captura rápida la toma ya está guardada aunque falte parte de la oscura: no pedir otro disparo
                            guardada = rapida_ev is not None and rapida_ev.wait(timeout=5.0) and bool(rapida_box[0])
                            n = {0x22: 0, 0x23: 0}; t_ini = None; t_fin = {}; prev_ok = False; rapida_box = [None]; rapida_ev = None; ult_prog = 0
                            _set_captura(estado='esperando', texto='Imagen guardada: listo para la siguiente' if guardada else 'Toma incompleta descartada, vuelve a disparar', prog=0)
                        elif not n[0x22] and not n[0x23] and (now_mono - t_ping) > 10.0:
                            t_ping = now_mono
                            if not p.vivo():
                                raise RuntimeError('Enlace USB perdido en reposo')
                        continue
                    if it[0] == 'cmd': continue
                    _, pre, _, row = it; t_ult = time.monotonic(); t_ini = t_ini or t_ult
                    if n[pre] < ROWS: fr[pre][n[pre]] = row; n[pre] += 1
                    if n[pre] >= ROWS: t_fin.setdefault(pre, time.monotonic())
                    if n[0x22] >= ROWS and not prev_ok:
                        prev_ok = True; ref = _oscura_ref() if RAPIDO else None
                        if ref is not None:
                            expo_cp = fr[0x22].copy(); t_ini_loc = t_ini
                            ev = threading.Event(); rapida_ev = ev; box = rapida_box
                            _set_captura(estado='procesando', texto='Procesando imagen…', prog=1)
                            def _proc_rapido(ec=expo_cp, rf=ref, ti=t_ini_loc, bx=box, done=ev):
                                try:
                                    t_r = time.monotonic()
                                    bx[0] = procesar_avisando(ec, rf)
                                    if not bx[0]: return
                                    print('RAPIDO imagen lista a los %.1fs del primer dato (procesar %.2fs)' % (t_r - ti, time.monotonic() - t_r), flush=True)
                                    _set_captura(estado='esperando', texto='Imagen lista; terminando de recibir la oscura…', prog=0)
                                finally:
                                    done.set()
                            threading.Thread(target=_proc_rapido, daemon=True).start()
                        else: _lanzar_preview(fr[0x22].copy())
                    if not prev_ok:
                        tot_n = n[0x22] + n[0x23]
                        if tot_n - ult_prog >= 32 or tot_n == 1:
                            ult_prog = tot_n
                            _set_captura(estado='recibiendo', texto='Recibiendo imagen…', prog=round(n[0x22] / ROWS if RAPIDO and _oscura_ref() is not None else tot_n / (2 * ROWS), 3))
                    if n[0x22] >= ROWS and n[0x23] >= ROWS:
                        if rapida_ev is not None:
                            rapida_ev.wait(timeout=5.0)
                            if rapida_box[0]:
                                threading.Thread(target=_comparar_oscura, args=(rapida_box[0], fr[0x22].copy(), fr[0x23].copy(), t_fin[0x23] - t_ini), daemon=True).start()
                            t_p = time.monotonic()
                        else:
                            _set_captura(estado='procesando', texto='Procesando imagen…', prog=1); t_p = time.monotonic(); procesar_avisando(fr[0x22].copy(), fr[0x23].copy())
                        _darks.append(fr[0x23].copy()); del _darks[:-3]; captura_msg['preview'] = None
                        print('TIEMPOS recepcion expo %.1fs, oscura %.1fs (desde el primer dato) · procesar %.2fs' % (t_fin.get(0x22, t_p) - t_ini, t_fin.get(0x23, t_p) - t_ini, time.monotonic() - t_p), flush=True)
                        # Mantener el enlace abierto listo para la siguiente toma sin cerrar/reabrir innecesariamente
                        fr = {0x22: np.zeros((ROWS, COLS), '<u2'), 0x23: np.zeros((ROWS, COLS), '<u2')}
                        n = {0x22: 0, 0x23: 0}; t_ini = None; t_fin = {}; prev_ok = False; rapida_box = [None]; rapida_ev = None; ult_prog = 0
                        _set_captura(estado='esperando', texto='Listo: dispara cuando estés listo', prog=0)
            except Exception as e:
                captura_msg.update(estado='desconectado', texto='Sensor no disponible (%s)' % str(e)[:60], prog=0)
                if _mac_ve_sensor() and not FROZEN:
                    fallos_con_mac += 1
                    # Si macOS ve el sensor pero libusb del proceso sigue sin abrirlo tras 2 intentos (hot-plug tras abrir la app), reinicia el proceso en el mismo PID
                    if fallos_con_mac >= 2 and (time.monotonic() - _ultimo_exec[0]) > 12.0:
                        _ultimo_exec[0] = time.monotonic()
                        _cerrar_sensor_activo()
                        print('Sensor detectado por macOS tras conexión en caliente: reiniciando proceso para refrescar libusb…', flush=True)
                        time.sleep(0.3)
                        os.execv(sys.executable, [sys.executable] + sys.argv)
                else:
                    fallos_con_mac = 0
                _forzar_reconectar.wait(1.5)
            finally:
                _cerrar_sensor_activo()
                try:
                    if p is not None: p.close()
                except Exception: pass

# ---------------- web ----------------
app = Flask(__name__, static_folder=os.path.join(AQUI, 'static'))

def listar_sin_estudio():
    base = os.path.join(DATOS, 'sin_estudio')
    out = []
    if not os.path.isdir(base): return out
    for nom in sorted(os.listdir(base), reverse=True):
        p = os.path.join(base, nom)
        if os.path.isdir(p) and os.path.exists(os.path.join(p, 'corregida.png')):
            out.append({'carpeta': nom, 'fecha': nom[:8] + ' ' + nom[9:15] if len(nom) >= 15 else nom})
    return out

# ---------------- acceso al servidor local ----------------
# El servidor solo escucha en 127.0.0.1, pero eso no basta: cualquier pagina web abierta en el
# navegador, u otro programa del equipo, puede hacerle peticiones. Por eso:
#  1. Solo se aceptan nombres de host locales (frena el "DNS rebinding").
#  2. Se rechaza todo lo que venga de otro sitio u otro puerto (cabeceras Origin y Sec-Fetch-Site).
#  3. Cada peticion debe traer la clave de esta sesion: en una cookie (la ventana de la app) o en la
#     cabecera X-RX-Token (la app nativa). La clave cambia en cada arranque y solo la conocen quien
#     arranca el servidor y la ventana, que la recibe una sola vez en /?t=CLAVE.
RX_TOKEN = os.environ.get('RX_TOKEN') or secrets.token_urlsafe(32)
COOKIE_SESION = 'rx_sesion'
HOSTS_LOCALES = {'127.0.0.1', 'localhost', '[::1]', '::1'}

class _SinDatosSensibles(logging.Filter):
    """Quita la clave de sesion de lo que se escribe en el registro (odontorx.log)."""
    def filter(self, rec):
        try:
            msg = rec.getMessage()
        except Exception:
            return True
        if RX_TOKEN in msg or 't=' in msg:
            rec.msg = re.sub(r'([?&]t=)[^&\s"]+', r'\1***', msg).replace(RX_TOKEN, '***')
            rec.args = ()
        return True

for _nom in ('werkzeug', 'flask.app'):
    logging.getLogger(_nom).addFilter(_SinDatosSensibles())
# Cada peticion (con numeros de paciente y estudio) no se anota en el registro salvo que se pida.
if os.environ.get('RX_LOG_PETICIONES') != '1':
    logging.getLogger('werkzeug').setLevel(logging.WARNING)

def _host_sin_puerto(h):
    h = (h or '').strip().lower()
    if h.startswith('['):
        return h[:h.find(']') + 1] if ']' in h else h
    return h.rsplit(':', 1)[0] if h.count(':') == 1 else h

def _clave_ok(v):
    return bool(v) and hmac.compare_digest(str(v).encode(), RX_TOKEN.encode())

def _rechazo(motivo):
    if request.path == '/' or not (request.path.startswith('/api/') or request.path.startswith('/img/')):
        html = ('<body style="font:600 15px -apple-system,Segoe UI,sans-serif;background:#0A0A0A;color:#9A9A9A;'
                'display:grid;place-items:center;height:100vh;margin:0">Abre OdontoRX desde su icono.</body>')
        r = make_response(html, 403)
    else:
        r = make_response(jsonify(error='acceso denegado', motivo=motivo), 403)
    return r

@app.before_request
def _proteger_servidor_local():
    if _host_sin_puerto(request.host) not in HOSTS_LOCALES:
        return _rechazo('host')
    if (request.headers.get('Sec-Fetch-Site') or '').lower() in ('cross-site', 'same-site'):
        return _rechazo('origen')
    origen = request.headers.get('Origin')
    if origen is not None and origen.rstrip('/').lower() != request.host_url.rstrip('/').lower():
        return _rechazo('origen')
    if _clave_ok(request.headers.get('X-RX-Token')) or _clave_ok(request.cookies.get(COOKIE_SESION)):
        return None
    if request.path == '/' and request.method == 'GET' and _clave_ok(request.args.get('t')):
        return None
    return _rechazo('clave')

@app.after_request
def _cabeceras_seguras(r):
    r.headers['X-Content-Type-Options'] = 'nosniff'
    r.headers['X-Frame-Options'] = 'DENY'
    r.headers['Referrer-Policy'] = 'same-origin'
    r.headers.setdefault('Content-Security-Policy', "frame-ancestors 'none'")
    # Las radiografias e informes no se guardan en la cache del navegador ni de la ventana.
    r.headers['Cache-Control'] = 'no-store'
    r.headers.pop('Access-Control-Allow-Origin', None)
    return r

@app.get('/')
def index():
    if request.args.get('t') is not None:
        # Guarda la clave en una cookie que solo viaja a este servidor y quita la clave de la direccion.
        r = redirect('/', code=303)
        r.set_cookie(COOKIE_SESION, RX_TOKEN, httponly=True, samesite='Strict', path='/')
        return r
    return send_from_directory(app.static_folder, 'index.html')

def url_de_entrada(puerto):
    """Direccion con la que la ventana o el navegador abren la app por primera vez."""
    return f'http://127.0.0.1:{puerto}/?t={RX_TOKEN}'

@app.get('/api/estado')
def estado():
    fcfg = leer_fuentes()
    panel = leer_panel_escala()
    return jsonify(dict(captura_msg, estudio_activo=estudio_activo['id'],
                        n_sin_estudio=len(listar_sin_estudio()), pixel_pitch_mm=panel['mm_px'],
                        escala_global=escala_global() is not None, panel_escala=panel,
                        paneles_sensor=PANELES_SENSOR, hotfolder_activo=fcfg['hotfolder_activo']))

@app.get('/api/eventos')
def eventos_sse():
    def gen():
        ver = _estado_ver[0]
        yield f"data: {json.dumps({'v': ver})}\n\n"
        while True:
            with _estado_cv:
                _estado_cv.wait_for(lambda: _estado_ver[0] != ver, timeout=20.0)
                cur = _estado_ver[0]
            if cur != ver:
                ver = cur
                yield f"data: {json.dumps({'v': ver})}\n\n"
            else:
                yield ": ping\n\n"
    return Response(gen(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

@app.get('/api/fuentes')
def fuentes_get():
    f = leer_fuentes()
    try:
        f['calibrado_fabrica'] = bool(_c()._cal().get('calibrado_fabrica', False))
    except Exception:
        f['calibrado_fabrica'] = False
    return jsonify(f)

@app.post('/api/sensor/calibracion')
def sensor_calibracion_subir():
    files = request.files.getlist('archivo') or request.files.getlist('archivos')
    if not files:
        return jsonify({'error': 'Selecciona archivos .gn o .dft de calibración'}), 400
    cal_dir = os.path.join(DATOS, 'calibracion')
    os.makedirs(cal_dir, exist_ok=True)
    guardados = []
    for fs in files:
        fn = os.path.basename(fs.filename or '').lower()
        if fn.endswith('.fac.gn'):
            dest = os.path.join(cal_dir, 'gain_1200x1650.fac.gn')
        elif fn.endswith('.gn'):
            dest = os.path.join(cal_dir, 'gain_1200x1650.gn')
        elif fn.endswith('.dft'):
            dest = os.path.join(cal_dir, 'defect_1200x1650.dft')
        else:
            continue
        fs.save(dest)
        guardados.append(os.path.basename(dest))
    if not guardados:
        return jsonify({'error': 'Solo se aceptan archivos .gn y .dft del sensor iRay Pluto'}), 400
    c = _c()
    info = c.recargar_calibracion()
    return jsonify({'ok': True, 'archivos': guardados, 'calibrado_fabrica': bool(info.get('calibrado_fabrica'))})

@app.post('/api/fuentes')
def fuentes_set():
    return jsonify(guardar_fuentes(request.json or {}))

@app.post('/api/sensor/reconectar')
def sensor_reconectar():
    captura_msg.update(estado='buscando', texto='Reconectando sensor USB…', prog=0)
    _forzar_reconectar.set()
    return jsonify({'ok': True})

_ult_diag = {'bytes': b'{}'}

def _limpiar_desc_usb(s):
    s = str(s or '').strip()
    # Oculta cualquier secuencia alfanumérica larga tipo número de serie
    s = re.sub(r'\b[A-Za-z0-9]{9,}\b', '[ID]', s)
    return s[:48]

def _diagnosticar_usb_anonimo():
    dispositivos = []
    vistos = set()
    try:
        import usb.core, usb.util
        for dev in (usb.core.find(find_all=True) or []):
            vid = int(getattr(dev, 'idVendor', 0) or 0)
            pid = int(getattr(dev, 'idProduct', 0) or 0)
            cls = int(getattr(dev, 'bDeviceClass', 0) or 0)
            if not vid or cls == 9 or vid == 0x05AC:
                continue
            key = (vid, pid)
            if key in vistos:
                continue
            vistos.add(key)
            fab, prod = '', ''
            try:
                if getattr(dev, 'iManufacturer', 0):
                    fab = _limpiar_desc_usb(usb.util.get_string(dev, dev.iManufacturer))
            except Exception:
                pass
            try:
                if getattr(dev, 'iProduct', 0):
                    prod = _limpiar_desc_usb(usb.util.get_string(dev, dev.iProduct))
            except Exception:
                pass
            dispositivos.append({
                'vid_hex': f'0x{vid:04x}',
                'pid_hex': f'0x{pid:04x}',
                'usb_class': cls,
                'fabricante': fab,
                'producto': prod,
            })
    except Exception:
        pass

    if sys.platform == 'darwin' and not dispositivos:
        try:
            out = subprocess.run(['ioreg', '-p', 'IOUSB', '-l', '-w0'], capture_output=True, text=True, timeout=4).stdout
            for bloque in out.split('+-o '):
                m_vid = re.search(r'"idVendor"\s*=\s*(\d+)', bloque)
                m_pid = re.search(r'"idProduct"\s*=\s*(\d+)', bloque)
                if not m_vid or not m_pid:
                    continue
                vid, pid = int(m_vid.group(1)), int(m_pid.group(1))
                if vid == 0x05AC or (vid, pid) in vistos:
                    continue
                vistos.add((vid, pid))
                m_vn = re.search(r'"USB Vendor Name"\s*=\s*"([^"]*)"', bloque)
                m_pn = re.search(r'"USB Product Name"\s*=\s*"([^"]*)"', bloque)
                dispositivos.append({
                    'vid_hex': f'0x{vid:04x}',
                    'pid_hex': f'0x{pid:04x}',
                    'fabricante': _limpiar_desc_usb(m_vn.group(1) if m_vn else ''),
                    'producto': _limpiar_desc_usb(m_pn.group(1) if m_pn else ''),
                })
        except Exception:
            pass
    return dispositivos

def _diagnosticar_archivo_anonimo(raw_bytes, nombre_original=''):
    ext = os.path.splitext(os.path.basename(nombre_original or '').lower())[1][:12] or '(sin_ext)'
    firma_hex = ' '.join(f'{b:02X}' for b in raw_bytes[:12])
    tiene_dicm = len(raw_bytes) > 132 and raw_bytes[128:132] == b'DICM'
    info = {
        'extension': ext,
        'bytes': len(raw_bytes),
        'firma_12b_hex': firma_hex,
        'preambulo_dicm': tiene_dicm,
    }
    try:
        with Image.open(io.BytesIO(raw_bytes)) as im:
            info['pil'] = {
                'reconocido': True,
                'formato': im.format,
                'modo': im.mode,
                'ancho': im.width,
                'alto': im.height,
            }
    except Exception:
        info['pil'] = {'reconocido': False}

    # Lista blanca estricta de etiquetas técnicas DICOM (CERO 0010,* paciente, CERO clínica, CERO nombre de archivo, CERO píxeles)
    try:
        import pydicom
        ds = pydicom.dcmread(io.BytesIO(raw_bytes), stop_before_pixels=True, force=tiene_dicm or ext in ('.dcm', '.ima', '.rvg'))
        if hasattr(ds, 'Rows') or hasattr(ds, 'SOPClassUID') or tiene_dicm:
            def _s(attr, lim=80):
                v = getattr(ds, attr, None)
                return str(v).strip()[:lim] if v is not None and str(v).strip() != '' else None
            ts_uid = None
            try:
                ts_uid = str(ds.file_meta.TransferSyntaxUID)
            except Exception:
                pass
            info['dicom_tecnico'] = {
                'transfer_syntax_uid': ts_uid,
                'sop_class_uid': _s('SOPClassUID'),
                'modality': _s('Modality', 24),
                'manufacturer': _s('Manufacturer'),
                'manufacturer_model': _s('ManufacturerModelName'),
                'rows': _s('Rows', 16),
                'columns': _s('Columns', 16),
                'number_of_frames': _s('NumberOfFrames', 16),
                'bits_allocated': _s('BitsAllocated', 16),
                'bits_stored': _s('BitsStored', 16),
                'pixel_representation': _s('PixelRepresentation', 16),
                'photometric_interpretation': _s('PhotometricInterpretation', 32),
                'pixel_spacing': _s('PixelSpacing', 48),
                'imager_pixel_spacing': _s('ImagerPixelSpacing', 48),
                'etiquetas_presentes_hex': [f'{el.tag.group:04X},{el.tag.element:04X}' for el in list(ds)[:140]],
            }
    except ImportError:
        if tiene_dicm or ext in ('.dcm', '.ima', '.rvg'):
            try:
                arr_d, mm_d = _decodificar_dicom_2d_fallback(raw_bytes)
                info['dicom_tecnico'] = {
                    'rows': str(arr_d.shape[0]),
                    'columns': str(arr_d.shape[1]),
                    'mm_px_detectado': mm_d,
                }
            except Exception as e:
                info['dicom_error'] = str(e)[:120]
    except Exception:
        pass
    return info

@app.post('/api/diagnostico')
def crear_diagnostico_anonimo():
    muestra = None
    fs = request.files.get('archivo')
    if fs and fs.filename:
        raw_b = fs.read(64 * 1024 * 1024)
        muestra = _diagnosticar_archivo_anonimo(raw_b, fs.filename)
    rep = {
        'programa': 'OdontoRX',
        'version': APP_VERSION,
        'sistema': sys.platform,
        'privacidad': '100% anonimo: sin nombres de paciente, sin numeros de serie, sin rutas personales y sin imagenes',
        'estado_sensor_actual': {
            'estado': captura_msg.get('estado'),
        },
        'dispositivos_usb_detectados': _diagnosticar_usb_anonimo(),
        'muestra_archivo': muestra,
    }
    _ult_diag['bytes'] = json.dumps(rep, ensure_ascii=False, indent=2).encode('utf-8')
    return jsonify({'ok': True, 'url': f'/api/diagnostico.json?t={int(time.time())}'})

@app.get('/api/diagnostico.json')
def descargar_diagnostico_anonimo():
    return send_file(
        io.BytesIO(_ult_diag['bytes']),
        mimetype='application/json',
        as_attachment=True,
        download_name='diagnostico_sensor_odontorx.json',
    )

@app.get('/api/ia/config')
def ia_config_get():
    cfg = leer_ia_cfg()
    prov, key, origen = _resolver_clave_ia()
    return jsonify({'configurada': bool(key), 'provider': prov, 'origen': origen, 'modelo': cfg['modelo']})

@app.post('/api/ia/config')
def ia_config_set():
    guardar_ia_cfg(request.json or {})
    cfg = leer_ia_cfg()
    prov, key, origen = _resolver_clave_ia()
    return jsonify({'ok': True, 'configurada': bool(key), 'provider': prov, 'origen': origen, 'modelo': cfg['modelo']})

@app.get('/api/preview.png')
def preview_png():
    if not PREVIEW['png']: abort(404)
    return send_file(io.BytesIO(PREVIEW['png']), mimetype='image/png', max_age=0)

@app.get('/api/escala')
def escala_get():
    panel = leer_panel_escala()
    return jsonify(mm_px=panel['mm_px'], global_=panel['guardado'], panel=panel, paneles=PANELES_SENSOR)

@app.post('/api/escala')
def escala_set():
    d = request.json or {}
    if d.get('reset') or (len(d) == 1 and 'mm_px' in d and d.get('mm_px') is None):
        try: os.remove(ESC_PATH)
        except FileNotFoundError: pass
        panel = leer_panel_escala()
        return jsonify(mm_px=panel['mm_px'], global_=False, panel=panel, paneles=PANELES_SENSOR)
    # Permite guardar especificacion completa del panel o actualizar solo mm_px / factor
    if any(k in d for k in ('panel_id', 'ancho_mm', 'alto_mm', 'pitch_um', 'factor', 'aplicar_hotfolder', 'nombre')):
        cur = leer_panel_escala()
        merged = dict(cur)
        pid_new = d.get('panel_id')
        if pid_new and pid_new in PANELES_SENSOR and pid_new != cur.get('panel_id'):
            merged.update(PANELES_SENSOR[pid_new])
            merged['panel_id'] = pid_new
            merged['factor'] = 1.0
        merged.update({k: v for k, v in d.items() if v is not None})
        if 'mm_px' in d and d.get('mm_px') is not None and 'factor' not in d:
            mm_req = float(d['mm_px'])
            if not 0.002 <= mm_req <= 0.5: abort(400)
            pitch_mm = float(merged.get('pitch_um', 20.0)) / 1000.0
            merged['factor'] = mm_req / max(pitch_mm, 1e-6)
        panel = guardar_panel_escala(merged)
        return jsonify(mm_px=panel['mm_px'], global_=True, panel=panel, paneles=PANELES_SENSOR)
    v = d.get('mm_px')
    if v is None:
        try: os.remove(ESC_PATH)
        except FileNotFoundError: pass
        panel = leer_panel_escala()
        return jsonify(mm_px=panel['mm_px'], global_=False, panel=panel, paneles=PANELES_SENSOR)
    v = float(v)
    if not 0.002 <= v <= 0.5: abort(400)
    cur = leer_panel_escala()
    pitch_mm = float(cur.get('pitch_um', 20.0)) / 1000.0
    cur['factor'] = v / max(pitch_mm, 1e-6)
    panel = guardar_panel_escala(cur)
    return jsonify(mm_px=panel['mm_px'], global_=True, panel=panel, paneles=PANELES_SENSOR)

@app.get('/api/clinica')
def clinica_get(): return jsonify(leer_clinica())

@app.post('/api/clinica')
def clinica_set(): return jsonify(guardar_clinica(request.json or {}))

@app.get('/api/sin_estudio')
def sin_estudio_list(): return jsonify(listar_sin_estudio())

@app.get('/img/sin/<carpeta>/<nombre>')
def sin_estudio_img(carpeta, nombre):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', carpeta) or nombre not in ('corregida.png', 'thumb.jpg'): abort(404)
    f = os.path.join(DATOS, 'sin_estudio', carpeta, nombre)
    if not os.path.exists(f): abort(404)
    return send_file(f, max_age=0)

@app.post('/api/sin_estudio/<carpeta>/asignar')
def sin_estudio_asignar(carpeta):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', carpeta): abort(400)
    src = os.path.join(DATOS, 'sin_estudio', carpeta)
    if not os.path.isdir(src): abort(404)
    d = request.json or {}
    eid = d.get('estudio_id') or estudio_activo['id']
    if not eid or not q('SELECT 1 FROM estudios WHERE id=?', eid): abort(400)
    with _lock:
        pend = q("SELECT id FROM tomas WHERE estudio_id=? AND estado='pendiente' ORDER BY orden LIMIT 1", eid)
        tid = pend[0]['id'] if pend else nueva_toma(eid, _ultimo_grupo(eid))
        dst = dir_toma(tid)
        shutil.rmtree(dst, ignore_errors=True)
        shutil.move(src, dst)
        meta_f = os.path.join(dst, 'meta_escala.json')
        aj_str = '{}'
        if os.path.exists(meta_f):
            try:
                aj_str = json.dumps(ajustes_def(json.load(open(meta_f, encoding='utf-8'))))
                os.remove(meta_f)
            except Exception:
                pass
        ex("UPDATE tomas SET estado='lista', creado=?, ajustes=? WHERE id=?",
           datetime.now().isoformat(timespec='seconds'), aj_str, tid)
    return jsonify({'ok': True, 'toma_id': tid, 'estudio_id': eid})

@app.delete('/api/sin_estudio/<carpeta>')
def sin_estudio_del(carpeta):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', carpeta): abort(400)
    shutil.rmtree(os.path.join(DATOS, 'sin_estudio', carpeta), ignore_errors=True)
    return jsonify(ok=True)

@app.get('/api/pacientes')
def pacientes():
    b = '%' + request.args.get('q', '') + '%'
    return jsonify(q('''SELECT p.*, (SELECT MAX(fecha) FROM estudios WHERE paciente_id=p.id) ultimo,
      (SELECT COUNT(*) FROM tomas t JOIN estudios e ON e.id=t.estudio_id WHERE e.paciente_id=p.id AND t.estado='lista') n_tomas
      FROM pacientes p WHERE nombre LIKE ? OR cedula LIKE ? ORDER BY COALESCE(ultimo,'') DESC, nombre''', b, b))

@app.post('/api/pacientes')
def pacientes_nuevo():
    d = request.json or {}; nombre = (d.get('nombre') or '').strip()
    if not nombre: abort(400)
    return jsonify({'id': ex('INSERT INTO pacientes(nombre,cedula) VALUES(?,?)', nombre, (d.get('cedula') or '').strip())})

@app.patch('/api/pacientes/<int:pid>')
def pacientes_edit(pid):
    d = request.json or {}
    if 'nombre' in d:
        n = (d.get('nombre') or '').strip()
        if not n: abort(400)
        ex('UPDATE pacientes SET nombre=? WHERE id=?', n, pid)
    if 'cedula' in d:
        ex('UPDATE pacientes SET cedula=? WHERE id=?', (d.get('cedula') or '').strip(), pid)
    return jsonify(ok=True)

@app.delete('/api/pacientes/<int:pid>')
def pacientes_del(pid):
    if q("SELECT 1 FROM tomas t JOIN estudios e ON e.id=t.estudio_id WHERE e.paciente_id=? AND t.estado='lista'", pid):
        abort(409)  # nunca borra pacientes con radiografias guardadas
    for e in q('SELECT id FROM estudios WHERE paciente_id=?', pid):
        ex('DELETE FROM tomas WHERE estudio_id=?', e['id'])
        if estudio_activo['id'] == e['id']: estudio_activo['id'] = None
    ex('DELETE FROM estudios WHERE paciente_id=?', pid)
    ex('DELETE FROM pacientes WHERE id=?', pid)
    return jsonify(ok=True)

def _normalizar_fecha_estudio(raw_fecha):
    s = str(raw_fecha or '').strip()
    hoy = datetime.now()
    if not s:
        return hoy.isoformat(timespec='seconds')
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', s):
        if s == hoy.strftime('%Y-%m-%d'):
            return hoy.isoformat(timespec='seconds')
        return s + 'T12:00:00'
    try:
        dt = datetime.fromisoformat(s.replace('Z', '+00:00'))
        return dt.replace(tzinfo=None).isoformat(timespec='seconds')
    except Exception:
        return hoy.isoformat(timespec='seconds')

@app.get('/api/pacientes/<int:pid>/estudios')
def estudios_de(pid):
    l = q('''SELECT e.*,
      (SELECT COUNT(*) FROM tomas WHERE estudio_id=e.id AND estado='lista') n_tomas,
      (SELECT COUNT(*) FROM tomas WHERE estudio_id=e.id AND estado='pendiente') n_pend,
      (SELECT COUNT(*) FROM tomas WHERE estudio_id=e.id AND (ajustes LIKE '%"ia": {%' OR ajustes LIKE '%"ia":{%')) n_ia,
      (SELECT COUNT(*) FROM tomas WHERE estudio_id=e.id AND TRIM(COALESCE(nota,''))!='') n_notas_toma
      FROM estudios e WHERE paciente_id=? ORDER BY fecha DESC, id DESC''', pid)
    out = []
    for e in l:
        if not (e['n_tomas'] > 0 or e['n_pend'] > 0 or e['id'] == estudio_activo['id']):
            continue
        tiene_nota_g = False
        try:
            gs = json.loads(e.get('grupos') or '{}')
            tiene_nota_g = any(bool((v or {}).get('nota', '').strip()) for v in gs.values())
        except Exception:
            pass
        e['tiene_ia'] = bool(e.get('n_ia'))
        e['tiene_notas'] = bool((e.get('nota') or '').strip() or e.get('n_notas_toma') or tiene_nota_g)
        e['es_activo_sensor'] = (e['id'] == estudio_activo['id'])
        out.append(e)
    return jsonify(out)

@app.delete('/api/estudios/<int:eid>')
def estudio_del(eid):
    if q("SELECT 1 FROM tomas WHERE estudio_id=? AND estado='lista'", eid): abort(409)
    ex('DELETE FROM tomas WHERE estudio_id=?', eid); ex('DELETE FROM estudios WHERE id=?', eid)
    if estudio_activo['id'] == eid: estudio_activo['id'] = None
    return jsonify(ok=True)

@app.post('/api/estudios')
def estudios_nuevo():
    d = request.json or {}; n = max(1, min(int(d.get('n_tomas', 3)), 30))
    fecha_iso = _normalizar_fecha_estudio(d.get('fecha'))
    eid = ex('INSERT INTO estudios(paciente_id,fecha,titulo,grupos) VALUES(?,?,?,?)', d['paciente_id'],
             fecha_iso, (d.get('titulo') or '').strip() or 'Estudio',
             json.dumps({'G1': {'piezas': [], 'nota': ''}}))
    for _ in range(n): nueva_toma(eid)
    return jsonify({'id': eid, 'fecha': fecha_iso})

@app.get('/api/estudios/<int:eid>')
def estudio_get(eid):
    e = estudio_completo(eid) or abort(404); return jsonify(e)

@app.patch('/api/estudios/<int:eid>')
def estudio_patch(eid):
    d = request.json or {}
    if 'nota' in d: ex('UPDATE estudios SET nota=? WHERE id=?', d['nota'], eid)
    if 'titulo' in d: ex('UPDATE estudios SET titulo=? WHERE id=?', (d['titulo'] or '').strip() or 'Estudio', eid)
    if 'grupos' in d: ex('UPDATE estudios SET grupos=? WHERE id=?', json.dumps(d['grupos']), eid)
    if 'fecha' in d and str(d.get('fecha') or '').strip():
        ex('UPDATE estudios SET fecha=? WHERE id=?', _normalizar_fecha_estudio(d['fecha']), eid)
    return jsonify(ok=True)

@app.post('/api/estudios/<int:eid>/escala')
def estudio_aplicar_escala(eid):
    if not q('SELECT 1 FROM estudios WHERE id=?', eid): abort(404)
    d = request.json or {}
    rec_id = str(d.get('receptor_id') or '').strip()
    mm_px = d.get('mm_px')
    tomas = q("SELECT id, ajustes FROM tomas WHERE estudio_id=? AND estado='lista'", eid)
    n_upd = 0
    for t in tomas:
        aj = ajustes_def(t.get('ajustes'))
        ruta = os.path.join(dir_toma(t['id']), 'corregida.png')
        w0, h0 = 1200, 1650
        if os.path.exists(ruta):
            try:
                with Image.open(ruta) as im_tmp:
                    w0, h0 = im_tmp.size
            except Exception:
                pass
        if rec_id and rec_id in PANELES_SENSOR:
            pr = PANELES_SENSOR[rec_id]
            short_mm, long_mm = min(pr['ancho_mm'], pr['alto_mm']), max(pr['ancho_mm'], pr['alto_mm'])
            mx = (short_mm / w0) if w0 <= h0 else (long_mm / w0)
            my = (long_mm / h0) if w0 <= h0 else (short_mm / h0)
            if not (0.002 <= mx <= 0.5 and 0.002 <= my <= 0.5):
                continue
            aj.update({'mm_px': (mx + my) / 2.0, 'mm_px_x': mx, 'mm_px_y': my,
                       'calibrada': True, 'sin_escala': False, 'panel_id': rec_id, 'escala_origen': 'receptor'})
        elif isinstance(mm_px, (int, float)) and 0.002 <= float(mm_px) <= 0.5:
            v = float(mm_px)
            mx = float(d.get('mm_px_x') or v)
            my = float(d.get('mm_px_y') or v)
            orig = str(d.get('escala_origen') or 'lima')
            if orig not in ('panel', 'lima', 'dicom', 'dpi', 'manual', 'receptor'): orig = 'lima'
            aj.update({'mm_px': v, 'mm_px_x': mx, 'mm_px_y': my,
                       'calibrada': orig != 'panel', 'sin_escala': False,
                       'panel_id': str(d.get('panel_id') or ''), 'escala_origen': orig})
        else:
            abort(400)
        ex('UPDATE tomas SET ajustes=? WHERE id=?', json.dumps(ajustes_def(aj)), t['id'])
        n_upd += 1
    return jsonify({'ok': True, 'actualizadas': n_upd})

@app.post('/api/estudios/<int:eid>/activar')
def activar(eid):
    estudio_activo['id'] = eid if eid else None; return jsonify(ok=True)

@app.post('/api/estudios/<int:eid>/tomas')
def toma_add(eid):
    return jsonify({'id': nueva_toma(eid, (request.json or {}).get('grupo', 'G1'))})

@app.post('/api/estudios/<int:eid>/reordenar')
def tomas_reordenar(eid):
    orden = (request.json or {}).get('orden')
    if not isinstance(orden, list) or not orden: abort(400)
    actuales = [r['id'] for r in q('SELECT id FROM tomas WHERE estudio_id=? ORDER BY orden', eid)]
    try:
        ids = [int(x) for x in orden]
    except Exception:
        abort(400)
    if set(ids) != set(actuales) or len(ids) != len(actuales):
        abort(400)
    with _lock:
        for idx, tid in enumerate(ids, 1):
            db.execute('UPDATE tomas SET orden=? WHERE id=? AND estudio_id=?', (idx, tid, eid))
        db.commit()
    return jsonify({'ok': True})

@app.post('/api/estudios/<int:eid>/importar')
def estudio_importar(eid):
    if not q('SELECT 1 FROM estudios WHERE id=?', eid): abort(404)
    files = request.files.getlist('archivo') or request.files.getlist('archivos')
    if not files: abort(400)
    ids = []
    ult_cal = {'estado': 'ok', 'aviso': ''}
    for fs in files:
        if not fs or not fs.filename: continue
        try:
            raw_b = fs.read()
            res = importar_archivo_bytes(raw_b, fs.filename, eid=eid)
            if res.get('toma_id'): ids.append(res['toma_id'])
            if res.get('calidad'): ult_cal = res['calidad']
        except Exception as e:
            return jsonify({'error': f'No se pudo leer "{fs.filename}": {e}'}), 400
    if not ids: abort(400)
    return jsonify({'ok': True, 'toma_id': ids[-1], 'tomas': ids, 'calidad': ult_cal})

@app.patch('/api/tomas/<int:tid>')
def toma_patch(tid):
    d = request.json or {}
    for k in ('grupo', 'nota', 'estado'):
        if k in d: ex('UPDATE tomas SET %s=? WHERE id=?' % k, d[k], tid)
    if 'ajustes' in d:
        cur = q('SELECT ajustes FROM tomas WHERE id=?', tid)
        if not cur: abort(404)
        base = ajustes_def(cur[0].get('ajustes'))
        if isinstance(d['ajustes'], dict): base.update(d['ajustes'])
        aj = ajustes_def(base)
        ex('UPDATE tomas SET ajustes=? WHERE id=?', json.dumps(aj), tid)
        return jsonify(ok=True, ajustes=aj)
    return jsonify(ok=True)

@app.post('/api/tomas/<int:tid>/repetir')
def toma_repetir(tid):
    ex("UPDATE tomas SET estado='pendiente', creado='', ajustes='{}' WHERE id=?", tid)
    shutil.rmtree(dir_toma(tid), ignore_errors=True); return jsonify(ok=True)

@app.delete('/api/tomas/<int:tid>')
def toma_del(tid):
    ex('DELETE FROM tomas WHERE id=?', tid)
    shutil.rmtree(dir_toma(tid), ignore_errors=True); return jsonify(ok=True)

@app.get('/img/<int:tid>/<nombre>')
def img(tid, nombre):
    if nombre not in ('corregida.png', 'thumb.jpg'): abort(404)
    carpeta = dir_toma(tid)
    if nombre == 'corregida.png':
        filtro = request.args.get('filtro', 'normal')
        f = ruta_imagen_filtro(carpeta, filtro)
    else:
        f = os.path.join(carpeta, nombre)
    if not os.path.exists(f): abort(404)
    return send_file(f, max_age=0)

def _nombre_archivo(s):
    return re.sub(r'[\\/:*?"<>|\s]+', '_', str(s or 'rx')).strip('_') or 'rx'

@app.get('/api/tomas/<int:tid>/imagen')
def toma_imagen(tid):
    fmt = (request.args.get('fmt') or 'png').lower()
    if fmt not in ('png', 'jpg', 'jpeg'): abort(400)
    im = render_toma_export(
        tid,
        incluir_medidas=request.args.get('medidas', '1') == '1',
        incluir_anot=request.args.get('anot', '1') == '1',
        incluir_ia=request.args.get('ia', '1') == '1',
    )
    if im is None: abort(404)
    b = io.BytesIO()
    if fmt == 'png':
        im.save(b, 'PNG', compress_level=2)
        mime, ext = 'image/png', 'png'
    else:
        im.save(b, 'JPEG', quality=93)
        mime, ext = 'image/jpeg', 'jpg'
    b.seek(0)
    t = q('SELECT t.orden, e.fecha, p.nombre FROM tomas t JOIN estudios e ON e.id=t.estudio_id JOIN pacientes p ON p.id=e.paciente_id WHERE t.id=?', tid)[0]
    nom = '%s_%s_toma%d.%s' % (_nombre_archivo(t['nombre']), t['fecha'][:10], t['orden'], ext)
    return send_file(b, mimetype=mime, as_attachment=True, download_name=nom)

@app.get('/api/tomas/<int:tid>/jpg')
def toma_jpg(tid):
    im = render_toma_export(
        tid,
        incluir_medidas=request.args.get('medidas', '1') == '1',
        incluir_anot=request.args.get('anot', '1') == '1',
        incluir_ia=request.args.get('ia', '1') == '1',
    )
    if im is None: abort(404)
    b = io.BytesIO(); im.save(b, 'JPEG', quality=93); b.seek(0)
    t = q('SELECT t.orden, e.fecha, p.nombre FROM tomas t JOIN estudios e ON e.id=t.estudio_id JOIN pacientes p ON p.id=e.paciente_id WHERE t.id=?', tid)[0]
    nom = '%s_%s_toma%d.jpg' % (_nombre_archivo(t['nombre']), t['fecha'][:10], t['orden'])
    return send_file(b, mimetype='image/jpeg', as_attachment=True, download_name=nom)

@app.post('/api/tomas/<int:tid>/copiar')
def toma_copiar(tid):
    d = request.json or {}
    im = render_toma_export(
        tid,
        incluir_medidas=bool(d.get('medidas', True)),
        incluir_anot=bool(d.get('anot', True)),
        incluir_ia=bool(d.get('ia', True)),
    )
    if im is None: abort(404)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as tf:
            tmp_path = tf.name
        im.save(tmp_path, 'PNG', compress_level=1)
        if sys.platform == 'darwin':
            safe_path = tmp_path.replace('\\', '\\\\').replace('"', '\\"')
            script = f'set the clipboard to (read (POSIX file "{safe_path}") as «class PNGf»)'
            r = subprocess.run(['osascript', '-e', script], capture_output=True, text=True, timeout=8)
            if r.returncode != 0:
                return jsonify({'error': r.stderr.strip() or 'No se pudo copiar al portapapeles'}), 500
        elif sys.platform == 'win32':
            safe_win = tmp_path.replace("'", "''")
            ps = (
                "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
                f"$img = [System.Drawing.Image]::FromFile('{safe_win}'); "
                "[System.Windows.Forms.Clipboard]::SetImage($img); $img.Dispose()"
            )
            kw = {'capture_output': True, 'text': True, 'timeout': 10}
            if hasattr(subprocess, 'CREATE_NO_WINDOW'):
                kw['creationflags'] = subprocess.CREATE_NO_WINDOW
            r = subprocess.run(['powershell', '-NoProfile', '-STA', '-Command', ps], **kw)
            if r.returncode != 0:
                return jsonify({'error': r.stderr.strip() or 'No se pudo copiar al portapapeles en Windows'}), 500
        else:
            r = subprocess.run(['xclip', '-selection', 'clipboard', '-t', 'image/png', '-i', tmp_path],
                               capture_output=True, text=True, timeout=8)
            if r.returncode != 0:
                return jsonify({'error': 'Copia directa no disponible en este sistema'}), 500
        return jsonify({'ok': True})
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try: os.remove(tmp_path)
            except Exception: pass

def _extraer_json_ia(txt):
    txt = (txt or '').strip()
    m = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', txt, re.S)
    if m: txt = m.group(1)
    elif '{' in txt and '}' in txt:
        txt = txt[txt.find('{'):txt.rfind('}') + 1]
    return json.loads(txt)

def _cadena_modelos_gemini(pref='auto'):
    base = ['gemini-2.5-flash', 'gemini-2.5-flash-lite', 'gemini-3-flash-preview', 'gemini-3.1-flash-lite-preview']
    if pref and pref != 'auto' and pref in base:
        return [pref] + [m for m in base if m != pref]
    return base

def _llamar_gemini(api_key, b64_img, prompt, pref_modelo='auto', on_etapa=None):
    last_err = 'Sin respuesta de Gemini'
    modelos = _cadena_modelos_gemini(pref_modelo)
    for idx, modelo in enumerate(modelos):
        if on_etapa:
            pct = 30 if idx == 0 else min(58, 30 + idx * 14)
            on_etapa(pct, f'Analizando con {modelo}…', modelo)
        url = f'https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent'
        payload = {
            'contents': [{
                'parts': [
                    {'text': prompt},
                    {'inline_data': {'mime_type': 'image/jpeg', 'data': b64_img}},
                ]
            }],
            'generationConfig': {'temperature': 0.15, 'responseMimeType': 'application/json'},
        }
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode('utf-8'),
            headers={'Content-Type': 'application/json', 'x-goog-api-key': api_key}, method='POST'
        )
        try:
            with urllib.request.urlopen(req, timeout=22) as resp:
                data = json.loads(resp.read().decode('utf-8'))
            txt = data['candidates'][0]['content']['parts'][0]['text']
            return _extraer_json_ia(txt), modelo
        except urllib.error.HTTPError as e:
            body = ''
            try: body = e.read().decode('utf-8', 'ignore')[:220]
            except Exception: pass
            last_err = f'HTTP {e.code}: {body}'
            if e.code in (401, 403): break
        except Exception as e:
            last_err = str(e)
    raise RuntimeError(last_err)

def _llamar_openrouter(api_key, b64_img, prompt, on_etapa=None):
    url = 'https://openrouter.ai/api/v1/chat/completions'
    last_err = 'Sin respuesta de OpenRouter'
    for idx, modelo in enumerate(('google/gemini-2.5-flash', 'google/gemini-2.5-flash-lite')):
        if on_etapa:
            on_etapa(30 + idx * 15, f'Analizando con {modelo}…', modelo)
        payload = {
            'model': modelo,
            'temperature': 0.15,
            'messages': [{
                'role': 'user',
                'content': [
                    {'type': 'text', 'text': prompt},
                    {'type': 'image_url', 'image_url': {'url': f'data:image/jpeg;base64,{b64_img}'}},
                ],
            }],
        }
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode('utf-8'),
            headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {api_key}'},
            method='POST',
        )
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = json.loads(resp.read().decode('utf-8'))
            txt = data['choices'][0]['message']['content']
            return _extraer_json_ia(txt), modelo
        except Exception as e:
            last_err = str(e)
    raise RuntimeError(last_err)

_ia_jobs = {}
_ia_jobs_lock = threading.Lock()

def _ia_set_job(jid, **kw):
    with _ia_jobs_lock:
        if jid in _ia_jobs:
            _ia_jobs[jid].update(kw)

def _ejecutar_analisis_ia(tid, jid=None):
    def etapa(pct, txt, mod=''):
        if jid:
            d = {'pct': pct, 'etapa': txt}
            if mod: d['modelo'] = mod
            _ia_set_job(jid, **d)
    rows = q('SELECT * FROM tomas WHERE id=?', tid)
    if not rows: raise FileNotFoundError('Toma no encontrada')
    prov, api_key, _ = _resolver_clave_ia()
    pref_modelo = leer_ia_cfg().get('modelo', 'auto')
    if not api_key:
        raise ValueError('Falta configurar una clave de IA (botón ⚙ en el panel de IA)')
    etapa(12, 'Preparando radiografía…')
    im = render_toma_export(tid, incluir_medidas=False, incluir_anot=False, incluir_ia=False)
    if im is None: raise FileNotFoundError('Imagen no encontrada')
    aj = ajustes_def(rows[0].get('ajustes'))
    im_send = im.copy()
    im_send.thumbnail((960, 960), Image.Resampling.LANCZOS)
    b = io.BytesIO(); im_send.save(b, 'JPEG', quality=86)
    b64_img = base64.b64encode(b.getvalue()).decode('ascii')

    e_info = q('SELECT e.grupos, t.grupo FROM tomas t JOIN estudios e ON e.id=t.estudio_id WHERE t.id=?', tid)
    piezas_ctx = ''
    if e_info:
        gs = json.loads(e_info[0]['grupos'] or '{}')
        pz = (gs.get(e_info[0]['grupo']) or {}).get('piezas') or []
        if pz: piezas_ctx = f' Piezas registradas para esta toma: {piezas_txt(pz)}.'

    prompt = (
        'Eres un asistente de lectura radiográfica dental (periapical / aleta de mordida).' + piezas_ctx +
        ' Analiza la imagen y detecta signos visibles priorizando: '
        '(1) lesiones periapicales o radiolucideces apicales, (2) caries coronales o interproximales, '
        '(3) pérdida ósea alveolar, (4) tratamientos endodónticos/restauraciones relevantes o fracturas. '
        'Si no hay hallazgos patológicos claros, devuelve hallazgos=[] y un resumen normal. '
        'Las coordenadas x,y (0.0 a 1.0) deben apuntar al centro exacto del hallazgo en la imagen recibida, y r (0.04 a 0.18) al radio relativo. '
        'Responde ÚNICAMENTE con un JSON válido con esta estructura exacta: '
        '{"hallazgos":[{"tipo":"caries|lesion_apical|perdida_osea|endodoncia|restauracion|fractura|otro",'
        '"titulo":"Máx 4 palabras","confianza":85,"x":0.5,"y":0.5,"r":0.07,'
        '"clinico":"Descripción clínica breve en español (1 frase).",'
        '"paciente":"Explicación sencilla para el paciente (1 frase)."}],'
        '"resumen_clinico":"Resumen breve de apoyo clínico (no diagnóstico definitivo).",'
        '"resumen_paciente":"Explicación amigable y breve para el paciente."}'
    )
    etapa(24, 'Conectando con el modelo de IA…')
    if prov == 'openrouter':
        parsed, modelo = _llamar_openrouter(api_key, b64_img, prompt, on_etapa=etapa)
    else:
        parsed, modelo = _llamar_gemini(api_key, b64_img, prompt, pref_modelo=pref_modelo, on_etapa=etapa)

    etapa(92, 'Procesando hallazgos y coordenadas…', modelo)
    for h in (parsed.get('hallazgos') or []):
        if isinstance(h, dict) and 'x' in h and 'y' in h:
            try:
                _ia_a_original(h, aj)
            except Exception:
                pass
    parsed['modelo'] = modelo
    parsed['fecha'] = datetime.now().isoformat(timespec='seconds')
    parsed['visible'] = True
    aj = _guardar_resultado_ia(tid, rows[0].get('creado'), parsed)
    etapa(100, 'Análisis completado', modelo)
    return aj['ia']

@app.post('/api/tomas/<int:tid>/ia')
def toma_ia(tid):
    prov, api_key, _ = _resolver_clave_ia()
    if not api_key:
        return jsonify({'error': 'Falta configurar una clave de IA (botón ⚙ en el panel de IA)'}), 400
    # La radiografía sale del equipo: sin aceptación guardada no se envía nada, venga de donde venga la petición.
    if not leer_ia_cfg()['acepta_envio']:
        return jsonify({'error': 'Falta aceptar el envío de la radiografía a la IA', 'codigo': 'falta_aceptar'}), 403
    if request.args.get('async') == '1':
        jid = uuid.uuid4().hex[:12]
        with _ia_jobs_lock:
            # Limpia jobs viejos (>10 min)
            ahora = time.time()
            for k in [k for k, v in _ia_jobs.items() if ahora - v.get('ts', 0) > 600]:
                del _ia_jobs[k]
            _ia_jobs[jid] = {'estado': 'running', 'pct': 8, 'etapa': 'Iniciando análisis…', 'modelo': '', 'ts': ahora, 't0': time.monotonic()}
        def worker():
            try:
                ia_res = _ejecutar_analisis_ia(tid, jid=jid)
                _ia_set_job(jid, estado='done', pct=100, etapa='Análisis completado', ia=ia_res)
            except Exception as e:
                _ia_set_job(jid, estado='error', pct=0, etapa='Error', error=f'Error al consultar IA: {str(e)[:180]}')
        threading.Thread(target=worker, daemon=True).start()
        return jsonify({'ok': True, 'job_id': jid})
    try:
        ia_res = _ejecutar_analisis_ia(tid)
        return jsonify({'ok': True, 'ia': ia_res})
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except FileNotFoundError:
        abort(404)
    except Exception as e:
        return jsonify({'error': f'Error al consultar IA: {str(e)[:180]}'}), 502

@app.get('/api/ia/progreso/<jid>')
def ia_progreso(jid):
    with _ia_jobs_lock:
        j = dict(_ia_jobs.get(jid) or {})
    if not j: abort(404)
    # Si está esperando respuesta de red (pct entre 24 y 88), avanza suavemente por tiempo transcurrido para mostrar vida real
    if j.get('estado') == 'running' and 24 <= j.get('pct', 0) < 88:
        el = max(0.0, time.monotonic() - j.get('t0', time.monotonic()))
        est = min(88, int(j['pct'] + el * 7.5))
        if est > j['pct']:
            j['pct'] = est
        if el > 3.5 and 'Analizando' in j.get('etapa', ''):
            j['etapa'] = 'Evaluando caries, raíces y hueso…'
    j.pop('t0', None); j.pop('ts', None)
    return jsonify(j)

def piezas_txt(p):
    p = sorted(set(p)); out = []; i = 0
    while i < len(p):
        j = i
        while j + 1 < len(p) and p[j + 1] == p[j] + 1: j += 1
        out.append(str(p[i]) if i == j else '%d-%d' % (p[i], p[j])); i = j + 1
    return ' · '.join(out)

def _img_desde_dataurl(dataurl, max_w, max_h):
    if not dataurl or ',' not in dataurl: return None
    try:
        raw = base64.b64decode(dataurl.split(',', 1)[1])
        im = Image.open(io.BytesIO(raw))
        if im.mode in ('RGBA', 'LA'):
            bg = Image.new('RGB', im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[-1])
            im = bg
        else:
            im = im.convert('RGB')
        w, h = im.size
        k = min(max_w / w, max_h / h)
        b = io.BytesIO(); im.save(b, 'PNG'); b.seek(0)
        return b, w * k, h * k
    except Exception:
        return None

def _pdf_cabecera_y_pie(st, clin, ss, nb, cl_st):
    from reportlab.lib.units import cm
    from reportlab.lib import colors
    from reportlab.platypus import Spacer, Table, TableStyle, Image as RLImage, HRFlowable, Paragraph
    if any(clin.get(k) for k in ('logo', 'nombre', 'contacto')):
        logo_res = _img_desde_dataurl(clin.get('logo'), 4.2*cm, 1.8*cm)
        izq = RLImage(logo_res[0], width=logo_res[1], height=logo_res[2]) if logo_res else ''
        der_txt = ''
        if clin.get('nombre'): der_txt += f"<b>{xml_esc(clin['nombre'])}</b>"
        if clin.get('contacto'): der_txt += ('<br/>' if der_txt else '') + xml_esc(clin['contacto']).replace('\n', '<br/>')
        cab = Table([[izq, Paragraph(der_txt, cl_st)]], colWidths=[5*cm, 12.4*cm])
        cab.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0)]))
        st += [cab, Spacer(1, 6), HRFlowable(width='100%', thickness=1.2, color=colors.HexColor('#0F172A')), Spacer(1, 8)]

def _pdf_pie(st, clin, nb):
    from reportlab.lib.units import cm
    from reportlab.lib import colors
    from reportlab.platypus import Spacer, Image as RLImage, HRFlowable, Paragraph
    if any(clin.get(k) for k in ('firma', 'doctor', 'registro')):
        st.append(Spacer(1, 18))
        f_res = _img_desde_dataurl(clin.get('firma'), 5*cm, 1.8*cm)
        if f_res: st.append(RLImage(f_res[0], width=f_res[1], height=f_res[2], hAlign='LEFT'))
        st.append(HRFlowable(width=6*cm, thickness=0.8, color=colors.HexColor('#334155'), hAlign='LEFT'))
        pie = []
        if clin.get('doctor'): pie.append(f"<b>{xml_esc(clin['doctor'])}</b>")
        if clin.get('registro'): pie.append(f"Registro: {xml_esc(clin['registro'])}")
        if pie: st.append(Paragraph('<br/>'.join(pie), nb))

@app.get('/api/tomas/<int:tid>/pdf')
def toma_pdf(tid):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import cm
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Image as RLImage
    rows = q('SELECT * FROM tomas WHERE id=?', tid)
    if not rows: abort(404)
    t = rows[0]
    e = estudio_completo(t['estudio_id']) or abort(404)
    con_notas = request.args.get('notas', '1') == '1'
    con_datos = request.args.get('datos', '1') == '1'
    con_anot = request.args.get('anot', '1') == '1'
    con_ia = request.args.get('ia', '1') == '1'
    im = render_toma_export(tid, incluir_medidas=True, incluir_anot=con_anot, incluir_ia=con_ia)
    if im is None: abort(404)
    clin = leer_clinica()
    ss = getSampleStyleSheet()
    h1 = ParagraphStyle('h1', parent=ss['Title'], fontSize=16, textColor=colors.HexColor('#0F172A'), alignment=0, spaceAfter=4)
    h2 = ParagraphStyle('h2', parent=ss['Heading3'], textColor=colors.HexColor('#0F172A'), spaceBefore=8, spaceAfter=4)
    nb = ParagraphStyle('nb', parent=ss['BodyText'], fontSize=10, leading=14, textColor=colors.HexColor('#1E293B'))
    cl_st = ParagraphStyle('cl', parent=ss['BodyText'], fontSize=9.5, leading=13, alignment=2, textColor=colors.HexColor('#475569'))
    cap_st = ParagraphStyle('cap', parent=ss['BodyText'], fontSize=8.5, textColor=colors.HexColor('#475569'), alignment=1)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=1.8*cm, rightMargin=1.8*cm, topMargin=1.6*cm, bottomMargin=1.6*cm, title='Informe radiográfico')
    st = []
    _pdf_cabecera_y_pie(st, clin, ss, nb, cl_st)
    st.append(Paragraph('Informe de radiografía periapical', h1))
    ginfo = (e.get('grupos') or {}).get(t['grupo']) or {}
    pz = (' · Piezas ' + piezas_txt(ginfo.get('piezas') or [])) if ginfo.get('piezas') else ''
    if con_datos and e.get('paciente'):
        p = e['paciente']
        ced = f" (C.I. {xml_esc(p['cedula'])})" if p.get('cedula') else ''
        st.append(Paragraph(
            f"<b>Paciente:</b> {xml_esc(p['nombre'])}{ced} &nbsp;&nbsp; <b>Fecha:</b> {xml_esc(e['fecha'][:10])} &nbsp;&nbsp; <b>Estudio:</b> {xml_esc(e['titulo'])}{xml_esc(pz)}", nb))
    elif pz:
        st.append(Paragraph(f"<b>Toma {t['orden']}</b>{xml_esc(pz)}", nb))
    st.append(Spacer(1, 10))
    im.thumbnail((1400, 1400))
    b = io.BytesIO(); im.save(b, 'JPEG', quality=92); b.seek(0)
    w_cm = 11.5 * cm
    h_cm = min(13.0 * cm, w_cm * im.height / max(1, im.width))
    w_cm = h_cm * im.width / max(1, im.height)
    st.append(RLImage(b, width=w_cm, height=h_cm, hAlign='CENTER'))
    aj = ajustes_def(t.get('ajustes'))
    etq = f"Toma {t['orden']}" + (f" · Filtro {aj['filtro']}" if aj['filtro'] != 'normal' else '')
    st.append(Spacer(1, 4))
    st.append(Paragraph(xml_esc(etq), cap_st))
    if con_notas:
        ruta_orig = os.path.join(dir_toma(tid), 'corregida.png')
        orig_sz = (1200, 1650)
        if os.path.exists(ruta_orig):
            try:
                with Image.open(ruta_orig) as im0: orig_sz = im0.size
            except Exception: pass
        res_med = _resumen_medidas_toma(aj, orig_sz)
        if res_med:
            st += [Paragraph('Mediciones registradas', h2), Paragraph(xml_esc(' · '.join(res_med)), nb)]
        if t.get('nota'):
            st += [Paragraph('Notas clínicas', h2), Paragraph(xml_esc(t['nota']).replace('\n', '<br/>'), nb)]
        ia = aj.get('ia')
        if con_ia and ia and (ia.get('resumen_clinico') or ia.get('hallazgos')):
            st.append(Paragraph('Apoyo visual IA (orientativo, no diagnóstico)', h2))
            if ia.get('resumen_clinico'):
                st.append(Paragraph(xml_esc(ia['resumen_clinico']), nb))
            for hz in (ia.get('hallazgos') or [])[:6]:
                st.append(Paragraph(f"• <b>{xml_esc(hz['titulo'])} ({hz['confianza']}%):</b> {xml_esc(hz.get('clinico') or hz.get('paciente') or '')}", nb))
    _pdf_pie(st, clin, nb)
    doc.build(st); buf.seek(0)
    nom_pac = _nombre_archivo(e['paciente']['nombre'] if e.get('paciente') else 'paciente')
    return send_file(buf, mimetype='application/pdf', as_attachment=True,
                     download_name=f"Informe_{nom_pac}_toma{t['orden']}_{e['fecha'][:10]}.pdf")

@app.get('/api/estudios/<int:eid>/pdf')
def estudio_pdf(eid):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import cm
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image as RLImage, HRFlowable
    e = estudio_completo(eid) or abort(404)
    con_notas = request.args.get('notas', '1') == '1'
    con_datos = request.args.get('datos', '1') == '1'
    con_anot = request.args.get('anot', '1') == '1'
    con_ia = request.args.get('ia', '1') == '1'
    clin = leer_clinica()
    ss = getSampleStyleSheet()
    h1 = ParagraphStyle('h1', parent=ss['Title'], fontSize=17, textColor=colors.HexColor('#0F172A'), alignment=0, spaceAfter=4)
    h2 = ParagraphStyle('h2', parent=ss['Heading3'], textColor=colors.HexColor('#0F172A'), spaceBefore=10, spaceAfter=4)
    nb = ParagraphStyle('nb', parent=ss['BodyText'], fontSize=10, leading=14, textColor=colors.HexColor('#1E293B'))
    cl_st = ParagraphStyle('cl', parent=ss['BodyText'], fontSize=9.5, leading=13, alignment=2, textColor=colors.HexColor('#475569'))
    ch = ParagraphStyle('ch', parent=ss['BodyText'], fontSize=8, textColor=colors.HexColor('#475569'), alignment=1)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=1.8*cm, rightMargin=1.8*cm, topMargin=1.6*cm, bottomMargin=1.6*cm, title='Informe radiográfico')
    st = []
    _pdf_cabecera_y_pie(st, clin, ss, nb, cl_st)
    st.append(Paragraph('Informe radiográfico', h1))
    if con_datos and e.get('paciente'):
        p = e['paciente']
        ced = f" (C.I. {xml_esc(p['cedula'])})" if p.get('cedula') else ''
        st.append(Paragraph(
            f"<b>Paciente:</b> {xml_esc(p['nombre'])}{ced} &nbsp;&nbsp; <b>Fecha:</b> {xml_esc(e['fecha'][:10])} &nbsp;&nbsp; <b>Estudio:</b> {xml_esc(e['titulo'])}", nb))
    st.append(Spacer(1, 8))
    for g, info in sorted(e['grupos'].items()):
        tomas = [t for t in e['tomas'] if t['grupo'] == g and t['estado'] == 'lista']
        if not tomas: continue
        piezas = (' · Piezas ' + piezas_txt(info.get('piezas') or [])) if info.get('piezas') else ''
        st.append(Paragraph(f"Grupo {xml_esc(g[1:])}{xml_esc(piezas)}", h2))
        celdas = []
        for t in tomas:
            im = render_toma_export(t['id'], incluir_medidas=True, incluir_anot=con_anot, incluir_ia=con_ia)
            if im is None: continue
            im.thumbnail((800, 1000))
            b = io.BytesIO(); im.save(b, 'JPEG', quality=90); b.seek(0)
            w_cm = 5.3 * cm
            h_cm = min(7.2 * cm, w_cm * im.height / max(1, im.width))
            w_cm = h_cm * im.width / max(1, im.height)
            aj = t['ajustes']
            etq = f"Toma {t['orden']}" + (f" · {aj['filtro']}" if aj['filtro'] != 'normal' else '')
            celdas.append([RLImage(b, width=w_cm, height=h_cm), Paragraph(xml_esc(etq), ch)])
        for i in range(0, len(celdas), 3):
            fila = celdas[i:i+3]
            tb = Table([[c[0] for c in fila], [c[1] for c in fila]], colWidths=[5.7*cm]*len(fila))
            tb.setStyle(TableStyle([('ALIGN', (0, 0), (-1, -1), 'CENTER'), ('VALIGN', (0, 0), (-1, 0), 'MIDDLE')]))
            st.append(tb)
        if con_notas:
            if info.get('nota'):
                st.append(Paragraph('<b>Nota del grupo:</b> ' + xml_esc(info['nota']).replace('\n', '<br/>'), nb))
            for t in tomas:
                if t['nota']:
                    st.append(Paragraph(f"<b>Toma {t['orden']}:</b> " + xml_esc(t['nota']).replace('\n', '<br/>'), nb))
                ia = t['ajustes'].get('ia')
                if con_ia and ia and ia.get('resumen_clinico'):
                    st.append(Paragraph(f"<b>Toma {t['orden']} (Apoyo IA):</b> " + xml_esc(ia['resumen_clinico']), nb))
    if con_notas and e.get('nota'):
        st += [Paragraph('Observaciones generales', h2), Paragraph(xml_esc(e['nota']).replace('\n', '<br/>'), nb)]
    _pdf_pie(st, clin, nb)
    doc.build(st); buf.seek(0)
    nom_pac = _nombre_archivo(e['paciente']['nombre'] if e.get('paciente') else 'paciente')
    return send_file(buf, mimetype='application/pdf', as_attachment=True,
                     download_name=f"Informe_{nom_pac}_{e['fecha'][:10]}.pdf")

APP_VERSION = '1.6.0'
GITHUB_REPO = 'icris98/OdontoRX'
# Clave publica ed25519 del autor (base64). Se genera con:  python visor/firma.py generar
# Mientras este vacia, la app no aplica estilos remotos ni instala nada: solo avisa de la version nueva.
FIRMA_PUBLICA = 'SfRgiBNg96Hr5ubcvUrmhzy/oVa+zNtfaq3jxk1I6lo='
_CSS_FIRMADO = 'style-override.firmado.css'   # cache local; solo se escribe despues de verificar la firma
_LIMITE_INSTALADOR = 800 * 1024 * 1024

def _parse_semver(s):
    parts = (s or '').strip().lstrip('vV').split('-')[0].split('.')
    out = []
    for i in range(3):
        try: out.append(int(parts[i]))
        except Exception: out.append(0)
    return tuple(out)

def _http_get(url, limite, timeout=6):
    req = urllib.request.Request(url, headers={'User-Agent': 'OdontoRX'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        datos = r.read(limite + 1)
    if len(datos) > limite:
        raise ValueError('archivo demasiado grande')
    return datos

def _ultima_release():
    req = urllib.request.Request(
        f'https://api.github.com/repos/{GITHUB_REPO}/releases/latest',
        headers={'User-Agent': 'OdontoRX', 'Accept': 'application/vnd.github+json'},
    )
    with urllib.request.urlopen(req, timeout=4) as r:
        return json.loads(r.read().decode('utf-8'))

def _assets(j):
    return {str(a.get('name') or '').lower(): str(a.get('browser_download_url') or '')
            for a in (j.get('assets') or []) if a.get('browser_download_url')}

def _nombre_instalador():
    return 'odontorx-macos.dmg' if sys.platform == 'darwin' else 'odontorx-windows.exe'

def _firma_de(assets, nombre):
    url = assets.get(nombre + '.sig')
    if not url: return ''
    try: return _http_get(url, 4096).decode('ascii', errors='ignore').strip()
    except Exception: return ''

@app.get('/api/actualizacion')
def api_actualizacion():
    import firma
    css_cache = os.path.join(DATOS, _CSS_FIRMADO)
    cached_css = ''
    try:
        if FIRMA_PUBLICA and os.path.exists(css_cache):
            cached_css = open(css_cache, 'r', encoding='utf-8').read()
    except Exception:
        pass
    try:
        j = _ultima_release()
    except Exception:
        return jsonify(actual=APP_VERSION, nueva=False, estiloCss=cached_css)
    ver = str(j.get('tag_name') or '').lstrip('vV')
    html_url = str(j.get('html_url') or '')
    notas = str(j.get('body') or '')[:1500]
    v_new, v_cur = _parse_semver(ver), _parse_semver(APP_VERSION)
    nueva = bool(ver) and v_new > v_cur
    importante = nueva and (v_new[0] > v_cur[0] or v_new[1] > v_cur[1])
    solo_estilo = nueva and not importante
    assets = _assets(j)
    instalador = _nombre_instalador()
    # El instalador solo se ofrece si la release trae su firma; se verifica de verdad al descargarlo.
    instalable = bool(FIRMA_PUBLICA and assets.get(instalador) and assets.get(instalador + '.sig'))
    estilo_css = cached_css
    estilo_auto = False
    # Parche de estilo: solo desde el asset de la release y solo si su firma es valida.
    # Ya no se usa la rama main como respaldo.
    if solo_estilo and FIRMA_PUBLICA and assets.get('style-override.css'):
        try:
            datos = _http_get(assets['style-override.css'], 131072, timeout=4)
            if firma.verificar(FIRMA_PUBLICA, 'style-override.css', datos, _firma_de(assets, 'style-override.css')):
                txt = datos.decode('utf-8', errors='ignore')
                with open(css_cache, 'w', encoding='utf-8') as f: f.write(txt)
                estilo_css = txt
                estilo_auto = True
        except Exception:
            pass
    return jsonify(actual=APP_VERSION, ultima=ver, nueva=nueva, importante=importante,
                   soloEstilo=solo_estilo, estiloAuto=estilo_auto, estiloCss=estilo_css,
                   instalable=instalable, url=html_url, notas=notas)

def _abrir_instalador(ruta):
    if sys.platform == 'darwin':
        subprocess.Popen(['open', ruta])
    elif sys.platform == 'win32':
        subprocess.Popen(['explorer', '/select,', ruta])

@app.post('/api/actualizacion/instalar')
def api_actualizacion_instalar():
    """Descarga el instalador de la ultima release, verifica la firma del autor y solo entonces lo abre."""
    import firma, hashlib
    if not FIRMA_PUBLICA:
        return jsonify(ok=False, error='Esta copia de OdontoRX no tiene clave de firma configurada.'), 400
    try:
        j = _ultima_release()
    except Exception:
        return jsonify(ok=False, error='No se pudo consultar GitHub.'), 502
    ver = str(j.get('tag_name') or '').lstrip('vV')
    if not (_parse_semver(ver) > _parse_semver(APP_VERSION)):
        return jsonify(ok=False, error='No hay una versión nueva.'), 409
    assets = _assets(j)
    nombre = _nombre_instalador()
    url = assets.get(nombre)
    sig = _firma_de(assets, nombre)
    if not url or not sig:
        return jsonify(ok=False, error='La versión nueva no viene firmada, así que no se instala.'), 409
    destino_dir = os.path.join(os.path.expanduser('~'), 'Downloads')
    if not os.path.isdir(destino_dir):
        destino_dir = tempfile.gettempdir()
    final = os.path.join(destino_dir, f"OdontoRX-{ver}{os.path.splitext(nombre)[1]}")
    tmp = final + '.parcial'
    h = hashlib.sha256()
    total = 0
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'OdontoRX'})
        with urllib.request.urlopen(req, timeout=30) as r, open(tmp, 'wb') as f:
            while True:
                b = r.read(1 << 20)
                if not b: break
                total += len(b)
                if total > _LIMITE_INSTALADOR: raise ValueError('demasiado grande')
                h.update(b); f.write(b)
    except Exception:
        try: os.remove(tmp)
        except Exception: pass
        return jsonify(ok=False, error='No se pudo descargar la actualización.'), 502
    if not firma.verificar_huella(FIRMA_PUBLICA, nombre, h.digest(), sig):
        try: os.remove(tmp)
        except Exception: pass
        return jsonify(ok=False, error='La firma no coincide. La descarga se borró y no se instaló nada.'), 409
    os.replace(tmp, final)
    try: _abrir_instalador(final)
    except Exception: pass
    return jsonify(ok=True, ruta=final, version=ver)

if os.environ.get('RX_SIMULAR') == '1':
    @app.post('/api/_simular')
    def _simular():
        m = os.path.join(AQUI, '..', 'mac')
        procesar(np.load(os.path.join(m, 'A.npy')), np.load(os.path.join(m, 'B.npy')))
        return jsonify(ok=True)

_servicios_lock = threading.Lock()
_servicios_activos = False

def iniciar_servicios():
    """Inicia en segundo plano la precarga de filtros 16-bit, carpeta vigilada y sensor USB iRay Pluto."""
    global _servicios_activos
    with _servicios_lock:
        if _servicios_activos:
            return
        _servicios_activos = True
    threading.Thread(target=_precarga, daemon=True).start()
    VigilanteCarpeta().start()
    if os.environ.get('RX_SIN_SENSOR') != '1':
        Captura().start()

if __name__ == '__main__':
    iniciar_servicios()
    _p = int(os.environ.get('RX_PUERTO', 5055))
    print('Abre:', url_de_entrada(_p), flush=True)
    app.run('127.0.0.1', _p, threaded=True, use_reloader=False)
