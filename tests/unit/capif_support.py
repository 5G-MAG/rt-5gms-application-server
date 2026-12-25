# Helpers of the tests of CAPIF at M3: the keys and the signatures come from the openssl program (an implementation that is independent of the code under test).
# License: 5G-MAG Public License (v1.0)
import base64
import json
import os
import shutil
import subprocess
import tempfile
import time

HAVE_OPENSSL = shutil.which('openssl') is not None


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def _run(*args, stdin=None):
    return subprocess.run(args, input=stdin, check=True, capture_output=True).stdout


class Key(object):
    '''A key pair made by openssl: kind is rsa or the name of a curve (prime256v1, secp384r1, secp521r1)'''
    def __init__(self, directory: str, name: str, kind: str = 'rsa'):
        self.kind = kind
        self.private_path = os.path.join(directory, name + '.key')
        self.public_path = os.path.join(directory, name + '.pub')
        if kind == 'rsa':
            _run('openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048', '-out', self.private_path)
        else:
            _run('openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:' + kind, '-out', self.private_path)
        _run('openssl', 'pkey', '-in', self.private_path, '-pubout', '-out', self.public_path)
        with open(self.public_path) as f:
            self.public_pem = f.read()

    def certificate_pem(self, directory: str) -> str:
        path = os.path.join(directory, os.path.basename(self.private_path) + '.crt')
        _run('openssl', 'req', '-new', '-x509', '-key', self.private_path, '-subj', '/CN=ccf', '-days', '2', '-out', path)
        with open(path) as f:
            return f.read()

    def sign(self, alg: str, data: bytes) -> bytes:
        digest = '-sha' + alg[2:]
        if alg.startswith('RS'):
            return _run('openssl', 'dgst', digest, '-sign', self.private_path, stdin=data)
        if alg.startswith('PS'):
            return _run('openssl', 'dgst', digest, '-sign', self.private_path, '-sigopt', 'rsa_padding_mode:pss', '-sigopt', 'rsa_pss_saltlen:-1',
                        '-sigopt', 'rsa_mgf1_md:sha' + alg[2:], stdin=data)
        der = _run('openssl', 'dgst', digest, '-sign', self.private_path, stdin=data)
        # the DER of ECDSA-Sig-Value as the two integers one after the other (JSON Web Algorithms, ECDSA)
        size = {'ES256': 32, 'ES384': 48, 'ES512': 66}[alg]
        assert der[0] == 0x30
        index = 2 if der[1] < 0x80 else 2 + (der[1] & 0x7f)
        values = []
        for _ in range(2):
            assert der[index] == 0x02
            length = der[index + 1]
            values.append(int.from_bytes(der[index + 2:index + 2 + length], 'big'))
            index += 2 + length
        return b''.join(v.to_bytes(size, 'big') for v in values)


def token(key: Key, alg: str = 'RS256', header=None, signature=None, **claims) -> str:
    '''A JSON Web Token in the JWS Compact Serialization signed with key; claims default to a token for the invoker "inv-1" that is valid for an hour'''
    body = {'iss': 'inv-1', 'scope': '3gpp#aef-1:3gpp-mas-configuration', 'exp': int(time.time()) + 3600}
    body.update(claims)
    head = {'alg': alg, 'typ': 'JWT'}
    head.update(header or {})
    signing_input = b64u(json.dumps(head).encode()) + '.' + b64u(json.dumps(body).encode())
    sig = signature if signature is not None else key.sign(alg, signing_input.encode())
    return signing_input + '.' + b64u(sig)


class Directory(object):
    def __enter__(self):
        self.path = tempfile.mkdtemp(prefix='capif-test-')
        return self.path

    def __exit__(self, *args):
        shutil.rmtree(self.path, ignore_errors=True)
