"""Firma de las actualizaciones de OdontoRX (ed25519).

La app solo instala o aplica lo que venga firmado con la clave privada del autor.
La clave publica va escrita en app.py (FIRMA_PUBLICA); la privada nunca se sube al repo.

Uso, desde la raiz del repo:
  python visor/firma.py generar
      Crea un par de claves. Pega la publica en FIRMA_PUBLICA (visor/app.py) y guarda la
      privada como secreto ODONTORX_FIRMA_PRIVADA en GitHub (Settings > Secrets > Actions).
  python visor/firma.py firmar ARCHIVO [ARCHIVO ...]
      Escribe ARCHIVO.sig junto a cada archivo. Lee la clave privada de la variable de
      entorno ODONTORX_FIRMA_PRIVADA. Lo usa el workflow de release.
"""
import base64, hashlib, os, sys

ETIQUETA = b'OdontoRX-firma-v1\n'


def _mensaje(nombre, huella):
    # Se firma el nombre del archivo junto con su huella: una firma del CSS no sirve para el instalador.
    return ETIQUETA + os.path.basename(nombre).lower().encode('utf-8') + b'\n' + huella


def verificar_huella(publica_b64, nombre, huella_sha256, firma_b64):
    """True solo si la firma es valida para ese nombre y esa huella SHA-256. Nunca lanza excepcion."""
    if not publica_b64 or not firma_b64:
        return False
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(publica_b64.strip()))
        pub.verify(base64.b64decode(firma_b64.strip()), _mensaje(nombre, huella_sha256))
        return True
    except Exception:
        return False


def verificar(publica_b64, nombre, datos, firma_b64):
    return verificar_huella(publica_b64, nombre, hashlib.sha256(datos).digest(), firma_b64)


def firmar(privada_b64, nombre, datos):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    priv = Ed25519PrivateKey.from_private_bytes(base64.b64decode(privada_b64.strip()))
    return base64.b64encode(priv.sign(_mensaje(nombre, hashlib.sha256(datos).digest()))).decode('ascii')


def _generar():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    priv = Ed25519PrivateKey.generate()
    crudo = serialization.Encoding.Raw
    privada = priv.private_bytes(crudo, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    publica = priv.public_key().public_bytes(crudo, serialization.PublicFormat.Raw)
    print('Clave PUBLICA (pegala en FIRMA_PUBLICA de visor/app.py):')
    print('  ' + base64.b64encode(publica).decode())
    print()
    print('Clave PRIVADA (guardala como secreto ODONTORX_FIRMA_PRIVADA en GitHub y en un lugar seguro;')
    print('no la subas al repositorio ni la compartas):')
    print('  ' + base64.b64encode(privada).decode())


def main(argv):
    if len(argv) >= 2 and argv[1] == 'generar':
        _generar()
        return 0
    if len(argv) >= 3 and argv[1] == 'firmar':
        privada = os.environ.get('ODONTORX_FIRMA_PRIVADA', '')
        if not privada:
            print('Falta la variable ODONTORX_FIRMA_PRIVADA', file=sys.stderr)
            return 1
        for ruta in argv[2:]:
            with open(ruta, 'rb') as f:
                datos = f.read()
            with open(ruta + '.sig', 'w', encoding='ascii') as f:
                f.write(firmar(privada, ruta, datos) + '\n')
            print('firmado', ruta)
        return 0
    print(__doc__)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv))
