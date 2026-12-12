import importlib, os, sys, tempfile

import pytest

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(AQUI, '..', 'visor'))


@pytest.fixture(scope='session')
def app_mod():
    """Carga visor/app.py con una carpeta de datos temporal y sin sensor."""
    os.environ['RX_DATOS'] = tempfile.mkdtemp(prefix='odontorx-test-')
    os.environ['RX_SIN_SENSOR'] = '1'
    return importlib.import_module('app')
