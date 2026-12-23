#!/usr/bin/python3
#
# 5G-MAG Reference Tools: 5GMS Application Server
# ===============================================
#
# File: edge.py
# License: 5G-MAG Public License (v1.0)
#
# For full license terms please see the LICENSE file distributed with this
# program. If this file is missing then the license can be retrieved from
# https://drive.google.com/file/d/1cinCiA778IErENZ3JN52VFW-1ffHpx7Z/view
#
# The 5GMS AS as an Edge Application Server (EAS) that registers with the Edge Enabler Server (EES) over reference point EDGE-3
# (TS 26.501 V19.4.0 clause 4.5.2, TS 23.558 V19.10.0 clause 8.4.3, TS 29.558 V19.8.0 clauses 5.2 and 8.1, Eees_EASRegistration API):
#   - registers its EAS Profile (Eees_EASRegistration_Request),
#   - deregisters at exit (Eees_EASRegistration_Deregister).
#
# A 5GMS AS is edge-enabled when the section 5gms_as.edge of the configuration file names the EES. The instance is configured as the clause 8.1
# of TS 26.501 has it (step 19, "EAS configuration"): by its configuration file, which the instantiation writes.
'''
5gms_as.edge module
===================

Configuration, in the section ``[5gms_as.edge]`` of the application configuration file (nothing happens without ``ees_url``)::

    ees_url = https://ees.example.net:8443       # the apiRoot of the EES (TS 29.558 clause 7.5), https only (TS 29.558 clause 7.3)
    eas_id = urn:example:5gms-as                 # the EASID of this EAS (TS 23.558 clause 8.2.4)
    eas_type = 5GMS AS                           # the EAS type (default: 5GMS AS, TS 26.501 clause 8.1)
    endpoint_fqdn = as1.edge.example.net         # the EAS Endpoint: at least one of the four addressing parameters
    endpoint_ipv4 = 192.0.2.10                   # (blank or comma separated lists)
    endpoint_ipv6 = 2001:db8::10
    endpoint_uri = https://as1.edge.example.net/
    eas_profile_file = /etc/rt-5gms/as/eas-profile.json   # more attributes of the EAS Profile (TS 29.558 table 8.1.5.2.3-1), as JSON
    oauth_client_id = as1                        # client credentials grant at the authorization server, if the EES asks for a token
    oauth_client_secret = change-me
    oauth_token_url = https://authz.example.net/oauth2/token
    oauth_scope =
    ca_file = /etc/rt-5gms/as/ees-ca.pem         # the certification authority of the EES (default: the system's)
    client_certificate_file = /etc/rt-5gms/as/eas.pem    # client certificate and key for TLS client authentication, if the EES asks for it
    client_key_file = /etc/rt-5gms/as/eas.key
'''

import asyncio
import ipaddress
import json
import logging
import re
import ssl
import time
import urllib.parse
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, List, Optional

import httpx

from .m3d import AfClient, AfError

SECTION = '5gms_as.edge'
# apiName "eees-easregistration" and apiVersion "v1" of the Eees_EASRegistration API (TS 29.558 clause 8.1.1)
API_PATH = '/eees-easregistration/v1'
# TS 26.501 V19.4.0 clause 8.1 step 15: "5GMS AS" is the EAS type of the EAS instances that offer the "5GMS AS" capability
DEFAULT_EAS_TYPE = '5GMS AS'

# the attributes of the EASProfile that need no feature negotiation (TS 29.558 table 8.1.5.2.3-1: the ones without an applicability) and the
# features that the others belong to (clause 8.1.7); an attribute of a feature is refused, as the AS negotiates no feature
BASE_PROFILE_ATTRIBUTES = ('easId', 'endPt', 'acIds', 'provId', 'type', 'flexEasType', 'scheds', 'svcArea', 'svcKpi', 'permLvl', 'easFeats',
                           'svcContSupp', 'appLocs', 'avlRep', 'status')
FEATURE_PROFILE_ATTRIBUTES = {'allowedPlmnId': 'EdgeApp_2', 'allowedPlmnIds': 'EdgeApp_3', 'easBdlInfos': 'EdgeApp_2', 'svcContSuppExt1': 'EdgeApp_2',
                              'transContSupp': 'SEALDDSupport', 'statusVal': 'EdgeApp_3', 'genCtxDur': 'EdgeApp_2', 'easSyncSupp': 'EdgeApp_2',
                              'assoDevList': 'MetaverseApp'}
ENDPOINT_ATTRIBUTES = ('fqdn', 'ipv4Addrs', 'ipv6Addrs', 'uri')
EAS_CATEGORIES = ('UAS', 'V2X', 'APP_ENABLER', 'OTHER')
PERMISSION_LEVELS = ('TRIAL', 'GOLD', 'SILVER', 'OTHER')
# the Fqdn data type of TS 29.571 V19.8.0 (TS29571_CommonData.yaml)
FQDN = re.compile(r'^([0-9A-Za-z]([-0-9A-Za-z]{0,61}[0-9A-Za-z])?\.)+[A-Za-z]{2,63}\.?$')

# the time to wait before a registration that failed is tried again: it doubles from the first value to the last
RETRY_FIRST_SECONDS = 5
RETRY_LAST_SECONDS = 300
# the longest time that the deregistration at exit may take
DEREGISTER_TIMEOUT_SECONDS = 5


class EdgeConfigError(ValueError):
    '''The configuration of the section 5gms_as.edge is not usable'''


#### The EAS Profile (TS 23.558 clause 8.2.4, TS 29.558 clause 8.1.5.2.3) ####

def _text(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EdgeConfigError('%s has to be a text' % what)
    return value


def _list(value: Any, what: str, item: Callable[[Any, str], Any]) -> List[Any]:
    # the arrays of the API have at least one element (cardinality 1..N)
    if not isinstance(value, list) or not value:
        raise EdgeConfigError('%s has to be a list of at least one element' % what)
    return [item(v, what) for v in value]


def _ipv4(value: Any, what: str) -> str:
    try:
        return str(ipaddress.IPv4Address(_text(value, what).strip()))
    except ValueError:
        raise EdgeConfigError('%s is not an IPv4 address: %r' % (what, value))


def _ipv6(value: Any, what: str) -> str:
    try:
        return str(ipaddress.IPv6Address(_text(value, what).strip()))
    except ValueError:
        raise EdgeConfigError('%s is not an IPv6 address: %r' % (what, value))


def _uri(value: Any, what: str) -> str:
    parsed = urllib.parse.urlparse(_text(value, what).strip())
    if not parsed.scheme or not (parsed.netloc or parsed.path):
        raise EdgeConfigError('%s is not a URI: %r' % (what, value))
    return value.strip()


def _enum(*allowed: str) -> Callable[[Any, str], str]:
    def check(value: Any, what: str) -> str:
        if value not in allowed:
            raise EdgeConfigError('%s has to be one of %s' % (what, ', '.join(allowed)))
        return value
    return check


def _object(value: Any, what: str) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise EdgeConfigError('%s has to be an object' % what)
    return value


def check_profile(profile: Dict[str, Any]) -> Dict[str, Any]:
    '''The EAS Profile as the Eees_EASRegistration API takes it, or EdgeConfigError

    It checks what the tables of TS 29.558 clauses 8.1.5.2.3 and 8.1.5.2.5 say: easId and endPt are mandatory, one of the addressing parameters of
    the endpoint is included, "type" and "flexEasType" are exclusive, only the attributes that need no feature negotiation are used.
    '''
    profile = _object(profile, 'the EAS Profile')
    unknown = sorted(set(profile) - set(BASE_PROFILE_ATTRIBUTES))
    if unknown:
        needing = ['%s (feature %s)' % (a, FEATURE_PROFILE_ATTRIBUTES[a]) for a in unknown if a in FEATURE_PROFILE_ATTRIBUTES]
        if needing:
            raise EdgeConfigError('The EAS Profile attributes %s need feature negotiation, which this AS does not do' % ', '.join(needing))
        raise EdgeConfigError('The EAS Profile has no attribute %s' % ', '.join(u for u in unknown if u not in FEATURE_PROFILE_ATTRIBUTES))
    if 'easId' not in profile:
        raise EdgeConfigError('The EAS Profile needs the EASID (option eas_id): TS 23.558 table 8.2.4-1 makes it mandatory')
    _text(profile['easId'], 'easId')
    endpoint = _object(profile.get('endPt', {}), 'endPt')
    if not set(endpoint) & set(ENDPOINT_ATTRIBUTES):
        raise EdgeConfigError('The EAS Profile needs the EAS Endpoint (one of the options endpoint_fqdn, endpoint_ipv4, endpoint_ipv6 and endpoint_uri): '
                              'TS 23.558 table 8.2.4-1 makes it mandatory')
    if set(endpoint) - set(ENDPOINT_ATTRIBUTES):
        raise EdgeConfigError('The EAS Endpoint has no attribute %s' % ', '.join(sorted(set(endpoint) - set(ENDPOINT_ATTRIBUTES))))
    if 'fqdn' in endpoint and not (4 <= len(_text(endpoint['fqdn'], 'fqdn')) <= 253 and FQDN.match(endpoint['fqdn'])):
        raise EdgeConfigError('fqdn is not a fully qualified domain name: %r' % endpoint['fqdn'])
    if 'ipv4Addrs' in endpoint:
        _list(endpoint['ipv4Addrs'], 'ipv4Addrs', _ipv4)
    if 'ipv6Addrs' in endpoint:
        _list(endpoint['ipv6Addrs'], 'ipv6Addrs', _ipv6)
    if 'uri' in endpoint:
        _uri(endpoint['uri'], 'uri')
    # TS 29.558 table 8.1.5.2.3-1 note 1: the two ways to say the type are mutually exclusive
    if 'type' in profile and 'flexEasType' in profile:
        raise EdgeConfigError('The EAS Profile attributes type and flexEasType are mutually exclusive')
    if 'type' in profile:
        _enum(*EAS_CATEGORIES)(profile['type'], 'type')
    if 'flexEasType' in profile:
        _text(profile['flexEasType'], 'flexEasType')
    if 'provId' in profile:
        _text(profile['provId'], 'provId')
    if 'status' in profile:
        _text(profile['status'], 'status')
    for name in ('acIds', 'easFeats'):
        if name in profile:
            _list(profile[name], name, _text)
    if 'permLvl' in profile:
        _list(profile['permLvl'], 'permLvl', _enum(*PERMISSION_LEVELS))
    for name in ('scheds', 'svcContSupp', 'appLocs'):
        if name in profile and (not isinstance(profile[name], list) or not profile[name]):
            raise EdgeConfigError('%s has to be a list of at least one element' % name)
    for name in ('svcArea', 'svcKpi'):
        if name in profile:
            _object(profile[name], name)
    if 'avlRep' in profile and (not isinstance(profile['avlRep'], int) or isinstance(profile['avlRep'], bool) or profile['avlRep'] < 0):
        raise EdgeConfigError('avlRep has to be a number of seconds')
    return profile


def _names(value: Optional[str]) -> List[str]:
    '''A list option: the values are separated by blanks or commas'''
    return [v for v in re.split(r'[\s,]+', value or '') if v]


class Settings(object):
    '''What the section 5gms_as.edge says'''
    def __init__(self, context: Any):
        get = lambda name, default='': (context.getConfigVar(SECTION, name, default) or default).strip()
        self.ees_url = get('ees_url')
        if not self.ees_url:
            raise EdgeConfigError('The option ees_url names the EES')
        parsed = urllib.parse.urlparse(self.ees_url)
        # TS 29.558 clause 7.3: "to provide the interface protection over EDGE-3/6/9/10 interfaces, HTTP over TLS shall be used"
        if parsed.scheme != 'https' or not parsed.netloc or parsed.query or parsed.fragment:
            raise EdgeConfigError('The option ees_url has to be an https URL (HTTP over TLS is required over EDGE-3): %s' % self.ees_url)
        self.api = self.ees_url.rstrip('/') + API_PATH
        self.oauth = (get('oauth_client_id'), context.getConfigVar(SECTION, 'oauth_client_secret', '') or '', get('oauth_scope'), get('oauth_token_url'))
        if self.oauth[0] and not self.oauth[3]:
            # the OpenAPI definition has tokenUrl as a variable; no text gives the address of the authorization server
            raise EdgeConfigError('The option oauth_client_id needs the option oauth_token_url')
        self.ca_file, self.client_certificate, self.client_key = get('ca_file'), get('client_certificate_file'), get('client_key_file')
        self.profile = check_profile(self.__profile(context, get))

    @staticmethod
    def __profile(context: Any, get: Callable[..., str]) -> Dict[str, Any]:
        profile: Dict[str, Any] = {}
        profile_file = get('eas_profile_file')
        if profile_file:
            try:
                with open(profile_file, 'r', encoding='utf-8') as fh:
                    profile.update(_object(json.load(fh), 'The content of eas_profile_file'))
            except (OSError, ValueError) as err:
                raise EdgeConfigError('The EAS Profile in %s is not usable: %s' % (profile_file, err))
        if get('eas_id'):
            profile['easId'] = get('eas_id')
        # the options give the attributes of the endpoint over the ones of the file (a file that has no object there is left for check_profile to refuse)
        endpoint = profile.get('endPt', {})
        if isinstance(endpoint, dict):
            endpoint = dict(endpoint)
            for attribute, value in (('fqdn', get('endpoint_fqdn')), ('ipv4Addrs', _names(get('endpoint_ipv4'))),
                                     ('ipv6Addrs', _names(get('endpoint_ipv6'))), ('uri', get('endpoint_uri'))):
                if value:
                    endpoint[attribute] = value
            if endpoint:
                profile['endPt'] = endpoint
        if get('eas_type'):
            profile.pop('type', None)
            profile['flexEasType'] = get('eas_type')
        if 'type' not in profile and 'flexEasType' not in profile:
            profile['flexEasType'] = DEFAULT_EAS_TYPE
        return profile


def _retry_after(headers: Any, now: float) -> Optional[float]:
    '''The time that the Retry-After header field of a response asks to wait (RFC 9110 clause 10.2.3), in seconds'''
    value = (headers.get('retry-after') or '').strip()
    if value.isdigit():
        return float(value)
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - now)
    except (TypeError, ValueError, IndexError):
        return None


#### The EES as seen from the AS ####

class EasRegistrar(object):
    '''The EAS function of the AS for the registration with the EES (TS 23.558 clause 8.4.3, TS 29.558 clause 5.2)'''
    def __init__(self, settings: Settings, client: AfClient, clock: Callable[[], float] = time.time):
        self.__settings = settings
        self.__client = client
        self.__clock = clock
        self.__log = logging.getLogger(self.__class__.__name__)
        self.__uri: Optional[str] = None
        self.__next_try = 0.0
        self.__failures = 0
        self.__refused = False
        self.__task: Optional[asyncio.Future] = None

    @property
    def registered(self) -> bool:
        '''Whether the EES holds the registration of this AS'''
        return self.__uri is not None

    @property
    def registration_uri(self) -> Optional[str]:
        '''The URI of the "Individual EAS Registration" resource that the EES created'''
        return self.__uri

    #### Eees_EASRegistration_Request (TS 29.558 clause 5.2.2.2.2) ####
    async def __register(self) -> None:
        now = self.__clock()
        url = self.__settings.api + '/registrations'
        body = {'easProf': self.__settings.profile}
        try:
            response = await self.__client.request('POST', url, content=json.dumps(body).encode('utf-8'),
                                                   headers={'Content-Type': 'application/json', 'Accept': 'application/json, application/problem+json'})
        except AfError as err:
            self.__log.warning('Registration of the EAS %s with the EES %s failed: %s', self.__settings.profile['easId'], self.__settings.ees_url, err)
            self.__failed(now)
            return
        status = response.status_code
        if status == 201:
            location = response.headers.get('location')
            if not location:
                # TS 29.558 table 8.1.2.2.3.1-4: the Location header field is mandatory; without it the registration can be neither updated nor
                # removed, and trying again would create another one
                self.__log.error('The EES answered 201 to the registration without the URI of the registration resource')
                self.__refused = True
                return
            self.__uri = urllib.parse.urljoin(url, location)
            self.__failures = 0
            self.__log.info('The EAS %s is registered with the EES at %s', self.__settings.profile['easId'], self.__uri)
        elif status in (408, 429) or status >= 500:
            self.__log.warning('The EES answered %d to the registration of the EAS: %s', status, self.__problem(response))
            self.__failed(now, _retry_after(response.headers, now))
        else:
            # the profile is refused or the AS is not authorized: it does not change by trying again
            self.__log.error('The EES refused the registration of the EAS with %d: %s', status, self.__problem(response))
            self.__refused = True

    @staticmethod
    def __problem(response: httpx.Response) -> str:
        '''The ProblemDetails of an error response, as far as it is one'''
        try:
            problem = response.json()
            return ', '.join('%s: %s' % (k, problem[k]) for k in ('title', 'cause', 'detail') if k in problem) or str(problem)
        except (ValueError, TypeError, AttributeError):
            return response.text[:200]

    def __failed(self, now: float, wait: Optional[float] = None) -> None:
        self.__failures += 1
        delay = min(RETRY_LAST_SECONDS, RETRY_FIRST_SECONDS * 2 ** (self.__failures - 1))
        self.__next_try = now + (wait if wait is not None else delay)

    #### Eees_EASRegistration_Deregister (TS 29.558 clause 5.2.2.4.2) ####
    async def __deregister(self) -> None:
        uri, self.__uri = self.__uri, None
        if uri is None:
            return
        try:
            response = await asyncio.wait_for(self.__client.request('DELETE', uri, headers={'Accept': 'application/problem+json'}), DEREGISTER_TIMEOUT_SECONDS)
        except (AfError, asyncio.TimeoutError) as err:
            self.__log.warning('The registration of the EAS at %s was not removed: %s', uri, err)
            return
        if response.status_code == 204:
            self.__log.info('The EAS is deregistered from the EES (%s)', uri)
        else:
            self.__log.warning('The EES answered %d to the deregistration of the EAS at %s: %s', response.status_code, uri, self.__problem(response))

    #### The loop ####
    async def step(self) -> None:
        '''What is due now: the registration, when the AS is not registered and the time to try has come'''
        if self.__uri is None and not self.__refused and self.__clock() >= self.__next_try:
            await self.__register()

    async def __loop(self) -> None:
        while True:
            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception as err:
                self.__log.error('EDGE-3 registration step failed: %s', err)
            await asyncio.sleep(1)

    async def start(self) -> None:
        '''The EAS determines that registration to the EES is needed, as it is started up (TS 23.558 clause 8.4.3.2.2 step 1)'''
        self.__task = asyncio.ensure_future(self.__loop())

    async def stop(self) -> None:
        '''Deregister from the EES and close the connection'''
        if self.__task is not None:
            self.__task.cancel()
            try:
                await self.__task
            except asyncio.CancelledError:
                pass
            self.__task = None
        await self.__deregister()
        await self.__client.close()


def from_context(context: Any, clock: Callable[[], float] = time.time, transport: Optional[httpx.AsyncBaseTransport] = None) -> Optional[EasRegistrar]:
    '''The registrar for the configuration of the AS, or None when the section 5gms_as.edge has no ees_url (the AS is not edge-enabled)

    Raises EdgeConfigError when the section is not usable.
    '''
    if not (context.getConfigVar(SECTION, 'ees_url', '') or '').strip():
        return None
    settings = Settings(context)
    if transport is None and (settings.ca_file or settings.client_certificate):
        try:
            tls = ssl.create_default_context(cafile=settings.ca_file or None)
            if settings.client_certificate:
                tls.load_cert_chain(settings.client_certificate, settings.client_key or None)
        except (OSError, ssl.SSLError) as err:
            raise EdgeConfigError('The TLS options of the section %s are not usable: %s' % (SECTION, err))
        transport = httpx.AsyncHTTPTransport(verify=tls)
    client_id, client_secret, scope, token_url = settings.oauth
    client = AfClient(settings.ees_url, client_id or None, client_secret, scope or None, token_url or None, transport=transport, clock=clock)
    return EasRegistrar(settings, client, clock)
