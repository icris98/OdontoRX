<p align="center">
  <img src="docs/icon.png" width="88" alt="OdontoRX">
</p>

<h1 align="center">OdontoRX — Visor Dental de Radiografías Periapicales</h1>

<p align="center">
  Visor gratuito de radiografías periapicales para <strong>Mac y Windows</strong> con soporte nativo para sensores USB iRay Pluto, filtros clínicos de 16 bits e informes PDF.
</p>

<p align="center">
  <a href="https://barreirodaniel98-debug.github.io/OdontoRX/"><strong>🌐 Página oficial de descarga (Mac y Windows)</strong></a> ·
  <a href="https://github.com/barreirodaniel98-debug/OdontoRX/releases/latest"><strong>⬇️ Descargar última versión</strong></a> ·
  <a href="https://barreirodaniel98-debug.github.io/Odonto3D/"><strong>🧊 Ver Odonto3D (Tomografías CBCT)</strong></a>
</p>

---

## Descarga rápida (sin saber programar)

👉 **[Entra aquí para descargar OdontoRX en 1 clic](https://barreirodaniel98-debug.github.io/OdontoRX/)** (detecta automáticamente si usas Mac o Windows).

- **En Mac (macOS):** descarga `OdontoRX-macOS.dmg`, ábrelo y arrastra **OdontoRX** a **Aplicaciones**. *(Primera vez: clic derecho → Abrir → Abrir).*
- **En Windows (10 / 11):** descarga `OdontoRX-Windows.exe` y haz doble clic. *(Si SmartScreen avisa: Más información → Ejecutar de todas formas).*

## Qué incluye
- **Sensor USB iRay Pluto y carpeta vigilada:** captura directa en Mac y Windows o importación automática de imágenes.
- **Filtros clínicos de 16 bits:** Normal, Endo, Caries, Perio, Nitidez y Relieve, con lupa y ajuste fino de contraste.
- **Medidas calibradas en mm:** medición directa de conductos y lesiones.
- **Asistente de IA opcional:** sin claves incluidas; cada usuario puede agregar su propia clave API de Gemini u OpenRouter (guardada solo en su equipo).
- **Actualizaciones inteligentes:** aplica parches menores de estilo automáticamente y muestra qué cambia en versiones importantes.
- **100% privado:** pacientes, radiografías y configuración se guardan únicamente en tu computador.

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
