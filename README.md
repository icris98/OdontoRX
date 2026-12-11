# Visor RX — Radiografías Periapicales y Sensor USB (Mac y Windows)

Visor dental ligero para radiografías periapicales con soporte nativo para sensores USB **iRay Pluto**, filtros clínicos de 16 bits (*Normal, Endo, Caries, Perio, Nitidez, Relieve*), calibración en milímetros, ficha rápida de pacientes e informes PDF de clínica.

---

## Descargar e instalar (sin conocimientos técnicos)

Entra a la última versión publicada en **Releases** y descarga el archivo para tu equipo:

### En Mac (macOS)
1. Descarga **`VisorRX-macOS.dmg`**.
2. Ábrelo y arrastra **Visor RX** a la carpeta **Aplicaciones**.
3. Al abrirlo, el visor se inicia automáticamente en tu pantalla. *(Si macOS avisa la primera vez: clic derecho → Abrir → Abrir).*

### En Windows (Windows 10 / 11)
1. Descarga **`VisorRX-Windows.exe`**.
2. Haz doble clic para abrirlo (no requiere instalar Python ni dependencias).
3. *(Si Windows SmartScreen pregunta la primera vez: Más información → Ejecutar de todas formas).*

---

## Privacidad y datos
- Todos los datos de pacientes, radiografías y configuración de clínica se guardan **100% en tu propio computador** (`~/Library/Application Support/VisorRX` en Mac o `%LOCALAPPDATA%\VisorRX` en Windows).
- Este repositorio contiene únicamente el código base, sin claves, sin cuentas ni datos de pacientes.

---

## Para desarrolladores (ejecutar desde código fuente)

```bash
python3 -m venv venv
source venv/bin/activate   # En Windows: venv\Scripts\activate
pip install -r requirements.txt
python visor/construir.py
python launcher.py
```

### Publicar instaladores automáticos (Mac + Windows)
Al crear y subir un tag `vX.Y.Z` (por ejemplo `git tag v1.0.0 && git push origin v1.0.0`), GitHub Actions compila y publica automáticamente **`VisorRX-macOS.dmg`** y **`VisorRX-Windows.exe`** en **Releases**.

## Licencia
MIT — ver [LICENSE](LICENSE).
