"""Arma static/index.html = estilos de la maqueta + extras + cuerpo.html (ejecutar tras editar cuerpo.html o extra.css)."""
import os
a = os.path.dirname(os.path.abspath(__file__))
estilo = (
    open(os.path.join(a, 'estilos_maqueta.css'), encoding='utf-8').read()
    + open(os.path.join(a, 'extra.css'), encoding='utf-8').read()
    + open(os.path.join(a, 'oscuro.css'), encoding='utf-8').read()
)
html = (
    '<!doctype html>\n<html lang="es"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
    '<title>OdontoRX</title>\n<style>' + estilo + '</style></head><body>\n'
    + open(os.path.join(a, 'cuerpo.html'), encoding='utf-8').read()
    + '\n</body></html>'
)
os.makedirs(os.path.join(a, 'static'), exist_ok=True)
open(os.path.join(a, 'static', 'index.html'), 'w', encoding='utf-8').write(html)
print('listo', len(html) // 1000, 'KB')
