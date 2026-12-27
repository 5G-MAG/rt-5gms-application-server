# Helpers of the tests of the Server Certificate bundles: the certificates and keys come from the openssl program (an implementation that is independent of
# the code under test, which parses them with the cryptography package).
# License: 5G-MAG Public License (v1.0)
import functools
import os
import shutil
import subprocess
import tempfile

HAVE_OPENSSL = shutil.which('openssl') is not None


def _run(*args):
    return subprocess.run(args, check=True, capture_output=True).stdout


@functools.lru_cache(maxsize=None)
def certificate_and_key(kind='prime256v1', cn='as.example.net', passphrase=None):
    '''A self-signed certificate and its private key as PEM texts (the key is encrypted with a passphrase if given); kind is rsa, ed25519 or a curve name'''
    with tempfile.TemporaryDirectory() as directory:
        key, cert = os.path.join(directory, 'key.pem'), os.path.join(directory, 'cert.pem')
        if kind == 'rsa':
            algorithm = ['-newkey', 'rsa:2048']
        elif kind == 'ed25519':
            algorithm = ['-newkey', 'ed25519']
        else:
            algorithm = ['-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:' + kind]
        protection = ['-passout', 'pass:' + passphrase] if passphrase else ['-nodes']
        _run('openssl', 'req', '-x509', *algorithm, *protection, '-keyout', key, '-out', cert, '-subj', '/CN=' + cn, '-days', '2')
        with open(cert) as fh, open(key) as fk:
            return fh.read(), fk.read()
