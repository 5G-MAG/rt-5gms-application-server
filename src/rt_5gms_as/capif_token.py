'''The access token of the CAPIF core function at reference point M3 (CAPIF-2e)

With CAPIF supported at M3 the 5GMS AS is the resource server of the API exposing function and the CAPIF core function is the authorization server
(TS 26.501 clause 4.11.2.2, TS 26.512 clause 6.6.3). The access token is the one of the security method "TLS with OAuth token" of TS 33.122: a JSON Web
Token in the JWS Compact Serialization that the CAPIF core function signs, with the claims for the API invoker identifier, the scope and the
expiration time (TS 33.122 annex C, TS 29.222 table 8.5.4.2.8-1). The AS verifies the signature, the expiration time and the scope.

The standard library of Python has no signature verification, so the verification of RSASSA-PKCS1-v1_5 (RS256, RS384, RS512), RSASSA-PSS (PS256,
PS384, PS512) and ECDSA (ES256, ES384, ES512) of JSON Web Algorithms is done here on integers; only public keys are involved.

Choices that the specifications leave open (implementation choice, the specification is silent):
  - the CAPIF core function signs with a key that the AS is pre-provisioned with (a PEM public key or certificate): no text says how the AS gets it;
  - the API invoker identifier is the claim iss (TS 29.222) or client_id (TS 33.122): the two documents name it differently; both present and
    different is refused;
  - exp is the NumericDate of RFC 7519 (the token is refused from the second named by exp on, without leeway);
  - none, the HMAC algorithms and a header with crit are refused.
'''

import base64
import binascii
import hashlib
import json
import re
from typing import Any, Dict, List, Optional, Tuple


class TokenError(Exception):
    '''kind: malformed, unsupported, bad_signature or expired'''
    def __init__(self, kind: str, detail: str = ''):
        super().__init__(detail or kind)
        self.kind = kind


class Claims(object):
    def __init__(self, invoker_id: str, scope: str, exp: float, resource_owner: bool):
        self.invoker_id = invoker_id
        self.scope = scope
        self.exp = exp
        self.resource_owner = resource_owner


# ---- DER and the keys ----

def _tlv(data: bytes, index: int) -> Tuple[int, bytes, int]:
    '''The tag, the content and the index after the element that starts at index'''
    tag = data[index]
    length = data[index + 1]
    index += 2
    if length & 0x80:
        count = length & 0x7f
        length = int.from_bytes(data[index:index + count], 'big')
        index += count
    if index + length > len(data):
        raise ValueError('The DER is cut short')
    return tag, data[index:index + length], index + length


def _children(content: bytes) -> List[Tuple[int, bytes]]:
    result = []
    index = 0
    while index < len(content):
        tag, value, index = _tlv(content, index)
        result.append((tag, value))
    return result


def _pem_blocks(pem: str) -> List[Tuple[str, bytes]]:
    blocks = []
    label = None
    lines: List[str] = []
    for line in pem.splitlines():
        line = line.strip()
        if line.startswith('-----BEGIN ') and line.endswith('-----'):
            label, lines = line[11:-5], []
        elif line.startswith('-----END ') and label is not None:
            try:
                blocks.append((label, base64.b64decode(''.join(lines), validate=True)))
            except binascii.Error:
                raise ValueError('The PEM text is not base64')
            label = None
        elif label is not None:
            lines.append(line)
    return blocks


_RSA_OID = bytes.fromhex('2a864886f70d010101')
_RSA_PSS_OID = bytes.fromhex('2a864886f70d01010a')
_EC_OID = bytes.fromhex('2a8648ce3d0201')

# the curves of ES256, ES384 and ES512: p, a, b, the base point and its order (FIPS 186-4)
_CURVES = {
    bytes.fromhex('2a8648ce3d030107'): ('P-256', 256,
        2**256 - 2**224 + 2**192 + 2**96 - 1, -3,
        0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b,
        (0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296, 0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5),
        0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551),
    bytes.fromhex('2b81040022'): ('P-384', 384,
        2**384 - 2**128 - 2**96 + 2**32 - 1, -3,
        0xb3312fa7e23ee7e4988e056be3f82d19181d9c6efe8141120314088f5013875ac656398d8a2ed19d2a85c8edd3ec2aef,
        (0xaa87ca22be8b05378eb1c71ef320ad746e1d3b628ba79b9859f741e082542a385502f25dbf55296c3a545e3872760ab7,
         0x3617de4a96262c6f5d9e98bf9292dc29f8f41dbd289a147ce9da3113b5f0b8c00a60b1ce1d7e819d7a431d7c90ea0e5f),
        0xffffffffffffffffffffffffffffffffffffffffffffffffc7634d81f4372ddf581a0db248b0a77aecec196accc52973),
    bytes.fromhex('2b81040023'): ('P-521', 521,
        2**521 - 1, -3,
        0x0051953eb9618e1c9a1f929a21a0b68540eea2da725b99b315f3b8b489918ef109e156193951ec7e937b1652c0bd3bb1bf073573df883d2c34f1ef451fd46b503f00,
        (0x00c6858e06b70404e9cd9e3ecb662395b4429c648139053fb521f828af606b4d3dbaa14b5e77efe75928fe1dc127a2ffa8de3348b3c1856a429bf97e7e31c2e5bd66,
         0x011839296a789a3bc0045c8a5fb42c7d1bd998f54449579b446817afbd17273e662c97ee72995ef42640c550b9013fad0761353c7086a272c24088be94769fd16650),
        6864797660130609714981900799081393217269435300143305409394463459185543183397655394245057746333217197532963996371363321113864768612440380340372808892707005449),
}


class PublicKey(object):
    def __init__(self, kind: str, **parts: Any):
        self.kind = kind        # 'rsa' or 'ec'
        self.__dict__.update(parts)


def _spki(content: bytes) -> PublicKey:
    parts = _children(content)
    algorithm = _children(parts[0][1])
    oid = algorithm[0][1]
    if parts[1][0] != 0x03:
        raise ValueError('Not a SubjectPublicKeyInfo')
    bits = parts[1][1][1:]
    if oid in (_RSA_OID, _RSA_PSS_OID):
        numbers = _children(_tlv(bits, 0)[1])
        n, e = int.from_bytes(numbers[0][1], 'big'), int.from_bytes(numbers[1][1], 'big')
        return PublicKey('rsa', n=n, e=e, size=(n.bit_length() + 7) // 8)
    if oid == _EC_OID and len(algorithm) > 1 and algorithm[1][1] in _CURVES:
        name, bit_size, p, a, b, g, order = _CURVES[algorithm[1][1]]
        length = (bit_size + 7) // 8
        if len(bits) != 1 + 2 * length or bits[0] != 4:
            raise ValueError('The EC point is not an uncompressed point of the curve')
        x, y = int.from_bytes(bits[1:1 + length], 'big'), int.from_bytes(bits[1 + length:], 'big')
        if (y * y - (x * x * x + a * x + b)) % p != 0 or not 0 <= x < p or not 0 <= y < p:
            raise ValueError('The EC point is not on the curve')
        return PublicKey('ec', curve=name, bits=bit_size, p=p, a=a, order=order, g=g, point=(x, y), size=length)
    raise ValueError('Not an RSA or a NIST P-256, P-384 or P-521 public key')


def load_public_key(pem: str) -> PublicKey:
    '''The public key of a PEM text of a public key or of a certificate; ValueError if it is neither'''
    for label, der in _pem_blocks(pem):
        try:
            if label == 'PUBLIC KEY':
                return _spki(_tlv(der, 0)[1])
            if label == 'CERTIFICATE':
                tbs = _children(_tlv(der, 0)[1])[0][1]
                fields = _children(tbs)
                index = 1 if fields[0][0] == 0xa0 else 0
                # serialNumber, signature, issuer, validity, subject, subjectPublicKeyInfo
                return _spki(fields[index + 5][1])
        except (IndexError, ValueError, TypeError) as err:
            raise ValueError('The key cannot be read: %s' % err)
    raise ValueError('No PUBLIC KEY or CERTIFICATE in the PEM text')


# ---- the signatures ----

_HASHES = {'256': hashlib.sha256, '384': hashlib.sha384, '512': hashlib.sha512}
_DIGEST_INFO = {
    '256': bytes.fromhex('3031300d060960864801650304020105000420'),
    '384': bytes.fromhex('3041300d060960864801650304020205000430'),
    '512': bytes.fromhex('3051300d060960864801650304020305000440'),
}


def _mgf1(seed: bytes, length: int, hash_function) -> bytes:
    out = b''
    counter = 0
    while len(out) < length:
        out += hash_function(seed + counter.to_bytes(4, 'big')).digest()
        counter += 1
    return out[:length]


def _rsa_pkcs1(key: PublicKey, bits: str, data: bytes, sig: bytes) -> bool:
    if len(sig) != key.size:
        return False
    em = pow(int.from_bytes(sig, 'big'), key.e, key.n).to_bytes(key.size, 'big')
    t = _DIGEST_INFO[bits] + _HASHES[bits](data).digest()
    if key.size < len(t) + 11:
        return False
    return em == b'\x00\x01' + b'\xff' * (key.size - len(t) - 3) + b'\x00' + t


def _rsa_pss(key: PublicKey, bits: str, data: bytes, sig: bytes) -> bool:
    hash_function = _HASHES[bits]
    h_length = hash_function().digest_size
    s_length = h_length        # JSON Web Algorithms: the salt is as long as the output of the hash function
    if len(sig) != key.size:
        return False
    em_bits = key.n.bit_length() - 1
    em_length = (em_bits + 7) // 8
    em = pow(int.from_bytes(sig, 'big'), key.e, key.n).to_bytes(key.size, 'big')[-em_length:]
    m_hash = hash_function(data).digest()
    if em_length < h_length + s_length + 2 or em[-1] != 0xbc:
        return False
    masked, h = em[:em_length - h_length - 1], em[em_length - h_length - 1:-1]
    top = 0xff >> (8 * em_length - em_bits)
    if masked[0] & ~top & 0xff:
        return False
    db = bytes(x ^ y for x, y in zip(masked, _mgf1(h, len(masked), hash_function)))
    db = bytes([db[0] & top]) + db[1:]
    zeros = em_length - h_length - s_length - 2
    if db[:zeros] != b'\x00' * zeros or db[zeros] != 1:
        return False
    return hash_function(b'\x00' * 8 + m_hash + db[-s_length:]).digest() == h


def _ec_add(key: PublicKey, one, two):
    if one is None:
        return two
    if two is None:
        return one
    p = key.p
    if one[0] == two[0]:
        if (one[1] + two[1]) % p == 0:
            return None
        slope = (3 * one[0] * one[0] + key.a) * pow(2 * one[1], -1, p) % p
    else:
        slope = (two[1] - one[1]) * pow(two[0] - one[0], -1, p) % p
    x = (slope * slope - one[0] - two[0]) % p
    return x, (slope * (one[0] - x) - one[1]) % p


def _ec_multiply(key: PublicKey, scalar: int, point):
    result = None
    while scalar:
        if scalar & 1:
            result = _ec_add(key, result, point)
        point = _ec_add(key, point, point)
        scalar >>= 1
    return result


def _ecdsa(key: PublicKey, bits: str, data: bytes, sig: bytes) -> bool:
    if {'256': 'P-256', '384': 'P-384', '512': 'P-521'}[bits] != key.curve or len(sig) != 2 * key.size:
        return False
    r, s = int.from_bytes(sig[:key.size], 'big'), int.from_bytes(sig[key.size:], 'big')
    n = key.order
    if not 0 < r < n or not 0 < s < n:
        return False
    digest = _HASHES[bits](data).digest()
    z = int.from_bytes(digest, 'big')
    if len(digest) * 8 > n.bit_length():
        z >>= len(digest) * 8 - n.bit_length()
    w = pow(s, -1, n)
    point = _ec_add(key, _ec_multiply(key, z * w % n, key.g), _ec_multiply(key, r * w % n, key.point))
    return point is not None and point[0] % n == r


_ALGORITHMS = {'RS': ('rsa', _rsa_pkcs1), 'PS': ('rsa', _rsa_pss), 'ES': ('ec', _ecdsa)}


_B64URL = re.compile(r'^[A-Za-z0-9_-]*$')


def _b64url(text: str) -> bytes:
    if not _B64URL.match(text) or len(text) % 4 == 1:
        raise ValueError('Not base64url')
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def jws_claims(token: str, key: PublicKey) -> Dict[str, Any]:
    '''The claims of a JSON Web Token in the JWS Compact Serialization whose signature verifies with the key; the claims are not judged'''
    parts = token.split('.') if isinstance(token, str) else []
    if len(parts) != 3 or not parts[0] or not parts[1]:
        raise TokenError('malformed', 'Not three parts')
    try:
        header = json.loads(_b64url(parts[0]))
        sig = _b64url(parts[2])
    except (ValueError, UnicodeDecodeError):
        raise TokenError('malformed', 'The header or the signature is not base64url')
    if not isinstance(header, dict) or not isinstance(header.get('alg'), str):
        raise TokenError('malformed', 'The header has no alg')
    alg = header['alg']
    if 'crit' in header or alg[:2] not in _ALGORITHMS or alg[2:] not in _HASHES:
        raise TokenError('unsupported', 'The algorithm or a header extension is not supported')
    kind, verify = _ALGORITHMS[alg[:2]]
    if key is None or key.kind != kind or not verify(key, alg[2:], (parts[0] + '.' + parts[1]).encode('ascii'), sig):
        raise TokenError('bad_signature', 'Not signed by the CAPIF core function')
    try:
        claims = json.loads(_b64url(parts[1]))
    except (ValueError, UnicodeDecodeError):
        raise TokenError('malformed', 'The payload is not base64url')
    if not isinstance(claims, dict):
        raise TokenError('malformed', 'The payload is not a JSON object')
    return claims


def validate(token: str, key: PublicKey, now: float) -> Claims:
    '''The claims of an access token that the CAPIF core function signed and that has not expired; TokenError otherwise'''
    claims = jws_claims(token, key)
    iss, client_id, scope, exp, owner = (claims.get(name) for name in ('iss', 'client_id', 'scope', 'exp', 'resOwnerId'))
    iss = iss if isinstance(iss, str) and iss else None
    client_id = client_id if isinstance(client_id, str) and client_id else None
    if iss is None and client_id is None:
        raise TokenError('malformed', 'No API invoker identifier')
    if iss is not None and client_id is not None and iss != client_id:
        raise TokenError('malformed', 'Two API invoker identifiers that differ')
    if not isinstance(scope, str) or isinstance(exp, bool) or not isinstance(exp, (int, float)) or (owner is not None and not isinstance(owner, dict)):
        raise TokenError('malformed', 'scope, exp or resOwnerId is not what the profile says')
    if now >= exp:
        raise TokenError('expired', 'The access token has expired')
    return Claims(iss if iss is not None else client_id, scope, float(exp), owner is not None)


def scope_permits(scope: Optional[str], aef_id: Optional[str], api_name: str) -> bool:
    '''Whether the scope (3gpp#aefId1:apiName1,apiName2;aefId2:...) gives access to the API at the API exposing function. The finer-granularity forms
    of CAPIF_Ext1 and CAPIF_Ext2 give no access (implementation choice, the specification is silent: the AS cannot enforce them).'''
    if not scope or not aef_id:
        return False
    for word in scope.split():
        if not word.startswith('3gpp#'):
            continue
        for entry in word[5:].split(';'):
            name, colon, apis = entry.partition(':')
            if colon and name == aef_id and api_name in apis.split(','):
                return True
    return False
