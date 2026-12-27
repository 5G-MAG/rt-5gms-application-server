'''The 5GMS AS as API exposing function at CAPIF-3 and for the API invokers: the AEF_Security_API (check-authentication, revoke-authorization) and the
Obtain_API_Invoker_Info operation of the CAPIF core function that it uses (TS 29.222 clauses 6.2.2.2.2, 6.2.2.3.2 and 5.6.2.4.2)

Choices that the specifications leave open (implementation choice, the specification is silent):
  - both operations are served on the M3 listener, where the API invokers and the CAPIF core function find the AS (the interface description that the
    Mas_Configuration API is published with); the mutual TLS of CAPIF-3 is not enforced by this code;
  - the credentials that the CAPIF core function gave are kept per API invoker in memory (up to 1024 invokers, the oldest goes first) and used for
    nothing but the answer of check-authentication: the access token is checked against the key that the AS is configured with;
  - a failure of the CAPIF core function is passed on as 503 (no answer, 5xx or a redirect), 404 (the API invoker is not known) or 403 (anything else);
  - the revocation of an API invoker without an access token holds until the AS restarts (the access token has no issue time that tells an old token from
    a new one); the revocation of an access token holds until the token expires; at most 4096 revocations are kept, then 503;
  - an access token in a revocation is honoured only when CAPIF_Ext1 (feature 1) is in the supported features of the request; the AS supports feature 1.
'''

import hashlib
import re
import time
import urllib.parse
from collections import OrderedDict
from typing import Any, Dict, Optional, Set, Tuple

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse

from . import capif_http, capif_token

MAX_CREDENTIALS = 1024
MAX_REVOCATIONS = 4096
_HEX = re.compile(r'^[0-9a-fA-F]+$')

Answer = Tuple[int, Any]


def _has_ext1(features: str) -> bool:
    '''A string of the features is hexadecimal and its last digit holds the features 1 to 4'''
    return int(features[-1], 16) & 1 != 0


def _features_answer(requested: str) -> Dict[str, str]:
    return {'supportedFeatures': '1' if _has_ext1(requested) else '0'}


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode('utf-8', 'surrogatepass')).digest()


class AefSecurity(object):
    def __init__(self, config: Any, provider: Any, transport: Optional[httpx.AsyncBaseTransport] = None, clock=time.time):
        self.__config = config
        self.__provider = provider          # aef_id and api_id of the registration
        self.__clock = clock
        self.__http = capif_http.core_client(config, transport)
        self.__credentials: 'OrderedDict[str, Any]' = OrderedDict()
        self.__revoked_invokers: Set[Tuple[str, str]] = set()
        self.__revoked_tokens: Dict[bytes, float] = {}

    # ---- the credentials and check-authentication ----

    def store_credentials(self, invoker_id: str, info: Any) -> None:
        self.__credentials.pop(invoker_id, None)
        if len(self.__credentials) >= MAX_CREDENTIALS:
            self.__credentials.popitem(last=False)     # the oldest goes
        self.__credentials[invoker_id] = info

    def credentials_known(self, invoker_id: str) -> bool:
        return invoker_id in self.__credentials

    async def check_authentication(self, body: Any) -> Answer:
        '''Initiate_Authentication: check that the credentials of the API invoker are here, else fetch them from the CAPIF core function and store them'''
        if not isinstance(body, dict):
            return 400, 'The body is not a JSON object'
        invoker_id, features = body.get('apiInvokerId'), body.get('supportedFeatures')
        if not isinstance(invoker_id, str) or not invoker_id or not isinstance(features, str) or not _HEX.match(features):
            return 400, 'apiInvokerId and supportedFeatures are mandatory'
        if self.credentials_known(invoker_id):
            return 200, _features_answer(features)
        url = '%s/capif-security/v1/trustedInvokers/%s' % (self.__config.core_url, urllib.parse.quote(invoker_id, safe=''))
        try:
            response = await self.__http.get(url, params={'authenticationInfo': 'true'})
        except (httpx.HTTPError, httpx.InvalidURL):
            # httpx.InvalidURL (an address that httpx cannot parse) is not an httpx.HTTPError
            return 503, 'The CAPIF core function did not give the credentials of the API invoker'
        if response.status_code == 200:
            try:
                info = response.json()
            except ValueError:
                info = None
            if isinstance(info, dict) and isinstance(info.get('securityInfo'), list):
                self.store_credentials(invoker_id, info)
                return 200, _features_answer(features)
        if response.status_code >= 500 or response.status_code in (200, 307, 308):
            return 503, 'The CAPIF core function did not give the credentials of the API invoker'
        if response.status_code == 404:
            return 404, 'The CAPIF core function does not know the API invoker'
        return 403, 'The CAPIF core function refused to give the credentials of the API invoker'

    # ---- revoke-authorization ----

    def __sweep(self, now: float) -> None:
        for key in [k for k, exp in self.__revoked_tokens.items() if exp <= now]:
            del self.__revoked_tokens[key]

    def revoked(self, token: str, invoker_id: str, now: float) -> bool:
        self.__sweep(now)
        api_id = self.__provider.api_id
        return _hash(token) in self.__revoked_tokens or (api_id is not None and (invoker_id, api_id) in self.__revoked_invokers)

    def __count(self) -> int:
        return len(self.__revoked_invokers) + len(self.__revoked_tokens)

    def revoke_authorization(self, body: Any) -> Answer:
        '''Revoke_Authorization: the CAPIF core function revokes the authorization of an API invoker for service APIs'''
        now = self.__clock()
        info = body.get('revokeInfo') if isinstance(body, dict) else None
        features = body.get('supportedFeatures') if isinstance(body, dict) else None
        if not isinstance(info, dict) or not isinstance(features, str) or not _HEX.match(features):
            return 400, 'The body is not a revocation request'
        # apiInvokerId, apiIds (at least one) and cause are mandatory in the revocation information
        invoker_id, api_ids, cause = info.get('apiInvokerId'), info.get('apiIds'), info.get('cause')
        aef_id, token = info.get('aefId'), info.get('accessToken')
        if (not isinstance(invoker_id, str) or not invoker_id or not isinstance(api_ids, list) or not api_ids or not all(isinstance(a, str) for a in api_ids)
                or not isinstance(cause, str) or (aef_id is not None and not isinstance(aef_id, str)) or (token is not None and not isinstance(token, str))):
            return 400, 'The body is not a revocation request'
        self.__sweep(now)
        if aef_id is not None and self.__provider.aef_id is not None and aef_id != self.__provider.aef_id:
            pass            # the revocation is for another API exposing function: nothing to revoke here
        elif token is not None and _has_ext1(features):
            # with CAPIF_Ext1 the access token names what is revoked: it is not accepted any more until it expires on its own
            try:
                claims = capif_token.validate(token, self.__config.token_key, now)
            except capif_token.TokenError as err:
                if err.kind != 'expired':
                    return 400, 'The access token is not one of the CAPIF core function'
            else:
                if self.__count() >= MAX_REVOCATIONS:
                    return 503, 'No room for another revocation'
                self.__revoked_tokens[_hash(token)] = claims.exp
        elif self.__provider.api_id is not None and self.__provider.api_id in api_ids:
            if (invoker_id, self.__provider.api_id) not in self.__revoked_invokers:
                if self.__count() >= MAX_REVOCATIONS:
                    return 503, 'No room for another revocation'
                self.__revoked_invokers.add((invoker_id, self.__provider.api_id))
        return 200, _features_answer(features)


_STATUS_TITLES = {400: 'Bad Request', 403: 'Forbidden', 404: 'Not Found', 405: 'Method Not Allowed', 415: 'Unsupported Media Type', 503: 'Service Unavailable'}


def _problem(status: int, detail: Optional[str] = None, headers: Optional[Dict[str, str]] = None) -> JSONResponse:
    content: Dict[str, Any] = {'title': _STATUS_TITLES.get(status, 'Error'), 'status': status}
    if detail:
        content['detail'] = detail
    return JSONResponse(status_code=status, content=content, headers=headers, media_type='application/problem+json')


def add_routes(app: Any, provider: Any) -> None:
    '''The two operations of the AEF_Security_API, at {apiRoot}/aef-security/v1, on the application of the M3 listener'''
    methods = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE']

    async def handle(operation: str, request: Request):
        if request.method != 'POST':
            return _problem(405, 'The operation takes POST', {'Allow': 'POST'})
        if request.headers.get('content-type', '').split(';')[0].strip().lower() != 'application/json':
            return _problem(415, 'The body has to be application/json')
        try:
            body = await request.json()
        except ValueError:
            return _problem(400, 'The body is not JSON')
        if operation == 'check-authentication':
            status, answer = await provider.security.check_authentication(body)
        else:
            status, answer = provider.security.revoke_authorization(body)
        if status == 200:
            return JSONResponse(status_code=200, content=answer)
        return _problem(status, answer)

    async def check(request: Request):
        return await handle('check-authentication', request)

    async def revoke(request: Request):
        return await handle('revoke-authorization', request)

    app.add_api_route('/aef-security/v1/check-authentication', check, methods=methods, include_in_schema=False)
    app.add_api_route('/aef-security/v1/revoke-authorization', revoke, methods=methods, include_in_schema=False)
