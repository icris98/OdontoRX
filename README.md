# OdontoRX — Visor Dental de Radiografías Periapicales (Mac y Windows)

Visor dental ligero para radiografías periapicales con soporte nativo para sensores USB **iRay Pluto**, filtros clínicos de 16 bits (*Normal, Endo, Caries, Perio, Nitidez, Relieve*), calibración en milímetros, ficha rápida de pacientes, asistente de IA opcional (con tu propia API key) e informes PDF de clínica.

---

## Descargar e instalar (sin conocimientos técnicos)

Entra a la última versión publicada en **[Releases de OdontoRX](https://github.com/barreirodaniel98-debug/OdontoRX/releases/latest)** y elige tu equipo:

### En Mac (macOS)
1. Descarga **`OdontoRX-macOS.dmg`**.
2. Ábrelo y arrastra **OdontoRX** a la carpeta **Aplicaciones**.
3. Al abrirlo, el visor se inicia automáticamente en tu pantalla. *(Si macOS avisa la primera vez: clic derecho → Abrir → Abrir).*

### En Windows (Windows 10 / 11)
1. Descarga **`OdontoRX-Windows.exe`**.
2. Haz doble clic para abrirlo (no requiere instalar Python ni dependencias).
3. *(Si Windows SmartScreen pregunta la primera vez: Más información → Ejecutar de todas formas).*

---

## Actualizaciones automáticas
- **Cambios menores de estilo (`v1.0.1`, `v1.0.2`…):** la app los detecta y aplica automáticamente en segundo plano.
- **Versiones importantes (`v1.1.0`, `v2.0.0`…):** la app te avisa con una ventana mostrando **qué cambia y qué corrige**, y te pregunta si quieres actualizar ahora o más tarde.

## Privacidad y datos
- Todos los datos de pacientes, radiografías, clínica y clave API opcional se guardan **100% en tu propio computador** (`~/Library/Application Support/VisorRX` en Mac o `%LOCALAPPDATA%\VisorRX` en Windows).
- Este repositorio contiene únicamente el código base limpio, sin claves ni datos de pacientes.

---

## Para desarrolladores (ejecutar desde código fuente)

```bash
python3 -m venv venv
source venv/bin/activate   # En Windows: venv\Scripts\activate
pip install -r requirements.txt
python visor/construir.py
python launcher.py
```

## Licencia
MIT — ver [LICENSE](LICENSE).
