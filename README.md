<p align="center">
  <img src="docs/icon.png" width="88" alt="OdontoRX">
</p>

<h1 align="center">OdontoRX — Visor Dental de Radiografías Periapicales</h1>

<p align="center">
  Visor gratuito de radiografías periapicales para <strong>Mac y Windows</strong> con soporte nativo para sensores USB iRay Pluto, filtros clínicos de 16 bits e informes PDF.
</p>

<p align="center">
  <a href="https://icris98.github.io/OdontoRX/"><strong>🌐 Página oficial de descarga (Mac y Windows)</strong></a> ·
  <a href="https://github.com/icris98/OdontoRX/releases/latest"><strong>⬇️ Descargar última versión</strong></a> ·
  <a href="https://icris98.github.io/Odonto3D/"><strong>🧊 Ver Odonto3D (Tomografías CBCT)</strong></a>
</p>

---

## Descarga rápida (sin saber programar)

👉 **[Entra aquí para descargar OdontoRX en 1 clic](https://icris98.github.io/OdontoRX/)** (detecta automáticamente si usas Mac o Windows).

- **En Mac (macOS):** descarga `OdontoRX-macOS.dmg`, ábrelo y arrastra **OdontoRX** a **Aplicaciones**. *(Primera vez: clic derecho → Abrir → Abrir).*
- **En Windows (10 / 11):** descarga `OdontoRX-Windows.exe` y haz doble clic. *(Si SmartScreen avisa: Más información → Ejecutar de todas formas).*

## Qué incluye
- **Sensor USB iRay Pluto, DICOM 2D y carpeta vigilada:** captura directa en Mac y Windows (libusb / FTDI D2XX), lectura de radiografías DICOM periapicales (`.dcm`, `.ima`, `.rvg`) y PNG/JPG/TIFF de 16 bits, o importación automática por carpeta vigilada.
- **Filtros clínicos de 16 bits:** Normal, Endo, Caries, Perio, Nitidez y Relieve, con lupa y ajuste fino de contraste.
- **Medidas calibradas en mm:** medición directa de conductos y lesiones.
- **Asistente de IA opcional:** sin claves incluidas; cada usuario puede agregar su propia clave API de Gemini u OpenRouter (guardada solo en su equipo). Al analizar, la radiografía se envía por internet a Google Gemini o a OpenRouter; la app lo avisa y pide aceptación antes del primer uso.
- **Actualizaciones inteligentes:** aplica parches menores de estilo automáticamente y muestra qué cambia en versiones importantes.
- **Datos en tu computador:** pacientes, radiografías y configuración se guardan en tu equipo. La única función que envía radiografías fuera es el asistente de IA, si decides usarlo.

---

## Para desarrolladores (ejecutar desde código fuente)

```bash
python3 -m venv venv
source venv/bin/activate   # En Windows: venv\Scripts\activate
pip install -r requirements.txt
python visor/construir.py
python launcher.py
```

## Actualizaciones firmadas (para el autor)

OdontoRX solo instala una versión nueva, o aplica un parche de estilo, si viene firmado con tu clave. Los pasos completos, con los comandos para Mac, están en [ACTUALIZACIONES_FIRMADAS.md](ACTUALIZACIONES_FIRMADAS.md). En resumen:

1. En tu computador, desde la carpeta del repo: `python visor/firma.py generar`.
2. Copia la clave **pública** en `FIRMA_PUBLICA` dentro de `visor/app.py` y haz commit.
3. Guarda la clave **privada** como secreto `ODONTORX_FIRMA_PRIVADA` en GitHub (Settings → Secrets and variables → Actions) y en un lugar seguro. Nunca la subas al repositorio.

Desde entonces, cada release publica junto a cada archivo su `.sig`, y la app descarga el instalador, comprueba la firma y recién ahí lo abre. Si la firma falta o no coincide, no instala nada.

Pruebas: `pip install pytest && python -m pytest tests`.

## Licencia
Copyright (C) 2026 icris98 — GNU GPLv3 (ver [LICENSE](LICENSE)).
