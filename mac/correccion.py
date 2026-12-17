"""Correccion automatica de 4 puntos y filtros diagnosticos multi-escala (16 bits) para iRay Pluto 0015X (1200x1650).
Corrige orientacion vertical de gain/defect ([::-1,:]), elimina bandas horizontales de bancos CMOS (filas 704 y 1408),
repara pixeles defectuosos y polvo/impulsos, y aplica realce radiografico multi-escala tipo MUSICA sin ruido."""
import os
import numpy as np

ROWS, COLS, HDR = 1650, 1200, 1040
PIXEL_PITCH_MM = 0.020  # iRay Pluto 0015X (1200x1650): 20 um/px -> 24 x 33 mm
CAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'calibracion')
_cache = {}
_extra_cal_dirs = []

def configurar_dir_calibracion(ruta):
    if ruta and ruta not in _extra_cal_dirs:
        _extra_cal_dirs.insert(0, ruta)
        _cache.clear()

def recargar_calibracion():
    _cache.clear()
    return _cal()

def _buscar_archivo_cal(nombre):
    candidatos = list(_extra_cal_dirs)
    env_cal = os.environ.get('RX_CALIBRACION', '').strip()
    if env_cal:
        candidatos.append(env_cal)
    env_datos = os.environ.get('RX_DATOS', '').strip()
    if env_datos:
        candidatos.append(os.path.join(env_datos, 'calibracion'))
    candidatos.append(CAL)
    for base in candidatos:
        if not base:
            continue
        p = os.path.join(base, nombre)
        if os.path.isfile(p):
            return p
    return None

def _cal():
    if _cache: return _cache
    from scipy.ndimage import binary_erosion
    gn_path = _buscar_archivo_cal('gain_1200x1650.gn')
    dft_path = _buscar_archivo_cal('defect_1200x1650.dft')
    if gn_path and os.path.getsize(gn_path) >= HDR + ROWS * COLS * 2:
        # Los archivos .gn y .dft de iRay vienen invertidos verticalmente respecto al stream USB (expo - oscura)
        g_raw = np.frombuffer(open(gn_path, 'rb').read()[HDR:], '<u2')
        g0 = g_raw[:ROWS * COLS].reshape(ROWS, COLS).astype(np.float32)[::-1, :].copy()
        if dft_path and os.path.getsize(dft_path) >= HDR + ROWS * COLS:
            t = np.frombuffer(open(dft_path, 'rb').read()[HDR:HDR + ROWS * COLS], 'u1').reshape(ROWS, COLS)[::-1, :].copy()
        else:
            t = np.zeros((ROWS, COLS), dtype=np.uint8)
        valido = binary_erosion(g0 > 1000, iterations=2)
        if not np.any(valido):
            valido = np.ones((ROWS, COLS), dtype=bool)
        valido[:4, :] = False; valido[-4:, :] = False; valido[:, :4] = False; valido[:, -4:] = False
        ref = float(np.median(g0[valido]))
        raro = valido & (np.abs(g0 / max(ref, 1.0) - 1.0) > 0.08)
        defecto = (t > 0) | raro
        calibrado_fabrica = True
    else:
        # Respaldo universal cuando no hay archivos .gn/.dft específicos del sensor: campo plano uniforme + reparación dinámica
        g0 = np.full((ROWS, COLS), 4096.0, dtype=np.float32)
        valido = np.ones((ROWS, COLS), dtype=bool)
        valido[:4, :] = False; valido[-4:, :] = False; valido[:, :4] = False; valido[:, -4:] = False
        ref = 4096.0
        defecto = np.zeros((ROWS, COLS), dtype=bool)
        calibrado_fabrica = False

    # Calibracion multipunto de fabrica (4 niveles de dosis): cancela no-linealidad y saltos entre bancos CMOS
    fac_path = _buscar_archivo_cal('gain_1200x1650.fac.gn')
    fac = None; fac_refs = None; fac_slopes = None
    if fac_path and os.path.getsize(fac_path) >= HDR + 4 * ROWS * COLS * 2:
        fb = open(fac_path, 'rb').read()
        arr = np.frombuffer(fb[HDR:], '<u2')
        if arr.size >= 4 * ROWS * COLS:
            fac = arr[:4 * ROWS * COLS].reshape(4, ROWS, COLS).astype(np.float32)[:, ::-1, :].copy()
            fac_refs = np.array([np.median(fac[k][valido]) for k in range(4)], dtype=np.float32)
            f0, f1, f2, f3 = fac
            r0, r1, r2, r3 = fac_refs
            fac_slopes = (
                (r0 / np.maximum(f0, 1.0)).astype(np.float32),
                ((r1 - r0) / np.maximum(f1 - f0, 1.0)).astype(np.float32),
                ((r2 - r1) / np.maximum(f2 - f1, 1.0)).astype(np.float32),
                ((r3 - r2) / np.maximum(f3 - f2, 1.0)).astype(np.float32),
            )

    _cache.update(g=g0, g_inv=(ref / np.maximum(g0, 1.0)).astype(np.float32),
                  valido=valido, ref=ref, defecto=defecto, fac=fac, fac_refs=fac_refs,
                  fac_slopes=fac_slopes, calibrado_fabrica=calibrado_fabrica)
    return _cache

def corregir(expo, oscura):
    """expo/oscura: uint16 (1650,1200). Devuelve float32 (1650,1200) calibrado, sin bandas ni puntos muertos."""
    from scipy.ndimage import median_filter
    c = _cal()
    val = c['valido']
    raw = expo.astype(np.float32)
    raw -= oscura.astype(np.float32)
    np.maximum(raw, 0.0, out=raw)
    raw[:2] = raw[2]

    if c['fac'] is not None:
        f0, f1, f2, _ = c['fac']
        r0, r1, r2, _ = c['fac_refs']
        k0, k1, k2, k3 = c['fac_slopes']
        img = np.zeros(raw.shape, dtype=np.float32)
        m0 = val & (raw < f0)
        m1 = val & (~m0) & (raw < f1)
        m2 = val & (~m0) & (~m1) & (raw < f2)
        m3 = val & (~m0) & (~m1) & (~m2)
        if np.any(m0): img[m0] = raw[m0] * k0[m0]
        if np.any(m1): img[m1] = r0 + (raw[m1] - f0[m1]) * k1[m1]
        if np.any(m2): img[m2] = r1 + (raw[m2] - f1[m2]) * k2[m2]
        if np.any(m3): img[m3] = r2 + (raw[m3] - f2[m3]) * k3[m3]
        np.maximum(img, 0.0, out=img)
    else:
        img = np.where(val, raw * c['g_inv'], 0.0).astype(np.float32)
        np.maximum(img, 0.0, out=img)

    # Reparacion rapida de defectos conocidos + picos/polvo dinamicos (puntos blancos/negros)
    med3 = median_filter(img, size=3)
    diff = np.abs(img - med3)
    mad = float(np.median(diff[val][::8]))
    picos = val & (diff > max(160.0, 8.5 * mad))
    malos = (c['defecto'] | picos) & val
    ys, xs = np.nonzero(malos)
    if ys.size:
        pad = np.pad(img, 2, mode='edge')
        ventana = np.stack([pad[ys + dy + 2, xs + dx + 2] for dy in range(-2, 3) for dx in range(-2, 3)], axis=1)
        img[ys, xs] = np.median(ventana, axis=1)
    return img

def _fast_blur(arr, sigma):
    from scipy.ndimage import gaussian_filter, zoom
    if sigma <= 3.0:
        return gaussian_filter(arr, sigma)
    f = 2 if sigma < 24 else 4
    h, w = arr.shape
    ph, pw = (-h) % f, (-w) % f
    p = np.pad(arr, ((0, ph), (0, pw)), mode='reflect')
    s = p.reshape(p.shape[0] // f, f, p.shape[1] // f, f).mean((1, 3))
    b = gaussian_filter(s, sigma / f)
    return zoom(b, (f, f), order=1, grid_mode=True, mode='nearest')[:h, :w].astype(np.float32)

# Perfiles diagnosticos multi-escala (tipo MUSICA / iRay DR)
PERFIL = dict(pre=0.65, fine=2.2, med=1.65, low=0.85, base=0.56, core=1.35, gamma=0.92, s_boost=0.32, lo_p=1.8, hi_p=99.85)

PERFILES = {
    'normal':  PERFIL,
    'endo':    dict(pre=0.55, fine=3.1, med=2.15, low=0.80, base=0.48, core=1.20, gamma=0.94, s_boost=0.38, lo_p=2.0, hi_p=99.85),
    'caries':  dict(pre=0.60, fine=2.8, med=2.00, low=0.85, base=0.52, core=1.25, gamma=0.86, s_boost=0.42, lo_p=2.2, hi_p=99.85),
    'perio':   dict(pre=0.70, fine=2.4, med=1.80, low=0.75, base=0.42, core=1.30, gamma=1.02, s_boost=0.30, lo_p=1.5, hi_p=99.85),
    'nitidez': dict(pre=0.45, fine=3.6, med=2.20, low=0.90, base=0.55, core=1.10, gamma=0.95, s_boost=0.36, lo_p=2.0, hi_p=99.85),
    'relieve': dict(pre=0.75, fine=2.0, med=1.50, low=0.80, base=0.55, core=1.30, gamma=0.95, s_boost=0.25, lo_p=1.8, hi_p=99.85, relieve=True),
}

def mejorar(img, perfil=PERFIL):
    """float32 calibrado -> (float32 0..1 con aire limpio oscuro y hueso/diente nitido, mascara activa)."""
    from scipy.ndimage import gaussian_filter
    c = _cal()
    if img.shape == c['valido'].shape:
        a = c['valido'] & (img > 250)
    else:
        val = np.ones(img.shape, dtype=bool)
        if img.shape[0] > 12 and img.shape[1] > 12:
            val[:4, :] = False; val[-4:, :] = False; val[:, :4] = False; val[:, -4:] = False
        umbral = min(250.0, float(np.percentile(img, 5)) * 0.5)
        a = val & (img > umbral)
    if not np.any(a):
        a = np.ones(img.shape, dtype=bool)
        if not np.any(img > 0):
            return np.zeros_like(img, dtype=np.float32), a
    v = img[a][::4]
    i0 = float(np.percentile(v, 99.6))
    dens = np.clip(-np.log(np.maximum(img, 1.0) / max(i0, 1.0)), 0, 4).astype(np.float32)
    med_d = float(np.median(dens[a][::8]))
    dens_f = np.where(a, dens, med_d)

    # Piramide multi-escala (3 bandas) con supresion suave de ruido (coring) en el detalle fino
    b1 = gaussian_filter(dens_f, perfil['pre']) if perfil.get('pre') else dens_f
    b2 = _fast_blur(b1, 3.0)
    b3 = _fast_blur(b1, 18.0)
    b4 = _fast_blur(b1, 60.0)

    d_fine = b1 - b2
    d_med = b2 - b3
    d_low = b3 - b4

    noise_sig = float(np.median(np.abs(d_fine[a][::8]))) * 1.4826
    thr_n = noise_sig * perfil.get('core', 1.3)
    d_fine_c = np.sign(d_fine) * np.maximum(np.abs(d_fine) - thr_n, 0.0)

    m_base = float(np.median(b4[a][::8]))
    enh = (m_base + perfil['base'] * (b4 - m_base)
           + perfil['low'] * d_low
           + perfil['med'] * d_med
           + perfil['fine'] * d_fine_c)

    vals = enh[a][::4]
    lo, hi = np.percentile(vals, [perfil.get('lo_p', 1.8), perfil.get('hi_p', 99.85)])
    norm = np.clip((enh - lo) / max(float(hi - lo), 1e-5), 0, 1).astype(np.float32)
    g = perfil.get('gamma', 1.0)
    if g and g != 1.0:
        norm = np.power(norm, g).astype(np.float32)
    sb = perfil.get('s_boost', 0.3)
    out = np.clip((norm * norm * (3.0 - 2.0 * norm)) * sb + norm * (1.0 - sb), 0, 1).astype(np.float32)

    if perfil.get('relieve'):
        suave = gaussian_filter(out, 1.0)
        gx = np.zeros_like(suave); gy = np.zeros_like(suave)
        gx[:, 1:-1] = suave[:, 2:] - suave[:, :-2]
        gy[1:-1, :] = suave[2:, :] - suave[:-2, :]
        rel = np.clip(0.5 + (gx + gy) * 4.5, 0, 1)
        out = np.clip(0.35 * out + 0.65 * rel, 0, 1).astype(np.float32)

    out[~a] = 0
    return out, a

def mejorar_modo(img, modo='normal'):
    return mejorar(img, PERFILES.get(modo, PERFIL))

def a_png8(img, invertir=None, modo='normal'):
    return (mejorar_modo(img, modo)[0] * 255).astype('uint8')

def a_png16(img, invertir=None, modo='normal'):
    return (mejorar_modo(img, modo)[0] * 65535).astype('uint16')
