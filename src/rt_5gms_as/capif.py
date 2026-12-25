'''The 5GMS AS as the API provider domain of the Common API Framework (CAPIF) at reference point M3

CAPIF is optional and off by default (TS 26.501 clause 4.11.1 says that the architecture may support it). Without the section
``[5gms_as.capif]``, or with ``m3 = false``, nothing here is active and the own OAuth 2.0 authorization server of the AS (oauth.py) stays the way M3 is
authorised.

With CAPIF supported at M3 (TS 26.501 clause 4.11.2.2) the 5GMS AS is the resource server of the API exposing function for the Mas_Configuration API: it
only serves a request that presents an access token that the CAPIF core function issued to the 5GMS AF (capif_token.py). The configuration::

    [5gms_as.capif]
    m3 = true
    token_signing_key = /etc/rt-5gms/capif-core-function.pem   # the public key or the certificate with which the core function signs access tokens
'''

import time
from typing import Any, Optional, Tuple

from . import capif_token

SECTION = '5gms_as.capif'
API_NAME = '3gpp-mas-configuration'

ALLOWED = 'allowed'
NOT_READY = 'not_ready'                   # not registered at the CAPIF core function (yet): 503
NO_TOKEN = 'no_token'                     # 401, no error code
INVALID_TOKEN = 'invalid_token'           # 401, invalid_token: malformed, not signed by the CAPIF core function, expired or revoked
INSUFFICIENT_SCOPE = 'insufficient_scope'   # 403


class CapifConfigError(Exception):
    pass


class CapifConfig(object):
    '''The section 5gms_as.capif of the configuration file'''
    def __init__(self, token_key: capif_token.PublicKey):
        self.token_key = token_key

    @staticmethod
    def __flag(context: Any, name: str) -> bool:
        value = str(context.getConfigVar(SECTION, name, 'false') or 'false').strip().lower()
        if value not in ('true', 'false'):
            raise CapifConfigError('The option %s of the section %s has to be true or false' % (name, SECTION))
        return value == 'true'

    @classmethod
    def from_context(cls, context: Any) -> Optional['CapifConfig']:
        '''None when CAPIF is not supported at M3 (the default); CapifConfigError when it is and the section is not usable'''
        if not context.hasConfigSection(SECTION) or not cls.__flag(context, 'm3'):
            return None
        path = context.getConfigVar(SECTION, 'token_signing_key')
        if not path:
            raise CapifConfigError('CAPIF at M3 needs the option token_signing_key (a PEM public key or certificate of the CAPIF core function)')
        try:
            with open(path) as f:
                key = capif_token.load_public_key(f.read())
        except (OSError, ValueError) as err:
            raise CapifConfigError('The option token_signing_key [%s] cannot be used: %s' % (path, err))
        return cls(key)


class M3Provider(object):
    '''The API exposing function of the Mas_Configuration API at M3: the decision on the access token of a request'''
    def __init__(self, config: CapifConfig, clock=time.time):
        self.config = config
        self.__clock = clock
        # the identifier that the CAPIF core function gave to the API exposing function when it registered
        self.aef_id: Optional[str] = None

    def decide(self, authorization: Optional[str]) -> Tuple[str, str]:
        '''The verdict on the Authorization header field of a request at M3, and the reason'''
        if self.aef_id is None:
            return NOT_READY, 'The 5GMS AS is not registered at the CAPIF core function'
        if authorization is None or authorization[:7].lower() != 'bearer ':
            return NO_TOKEN, 'An access token of the CAPIF core function is required'
        presented = authorization[7:].strip()
        try:
            claims = capif_token.validate(presented, self.config.token_key, self.__clock())
        except capif_token.TokenError as err:
            reasons = {'expired': 'The access token has expired', 'bad_signature': 'The access token is not signed by the CAPIF core function',
                       'unsupported': 'The access token uses an algorithm or a header extension that is not supported'}
            return INVALID_TOKEN, reasons.get(err.kind, 'The access token is not valid')
        if not capif_token.scope_permits(claims.scope, self.aef_id, API_NAME):
            return INSUFFICIENT_SCOPE, 'The access token does not give access to the API'
        return ALLOWED, ''
