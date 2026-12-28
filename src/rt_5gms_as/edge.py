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
#   - renews the registration before its expiration time and updates it when the profile changes (Eees_EASRegistration_Update),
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
    edge_resources_configuration_file = /etc/rt-5gms/as/edge-resources.json   # the Edge Resources Configuration that this instance is configured per
    registration_lifetime = 3600                 # seconds of the registration that the AS proposes (default: none, the EES chooses)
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
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, List, Optional

import httpx
from dateutil import parser as dateparser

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
# how often the AS looks at its configuration for a profile that changed (the configuration is read again at SIGHUP)
CONFIGURATION_CHECK_SECONDS = 5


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


# the properties of the EASRequirements type (TS 26.510 V19.2.0 clause 8.6.3.3 and TS26510_Maf_Provisioning_EdgeResources.yaml, which has
# serviceContinuitySupport next to serviceContinuityScenarios)
REQUIREMENT_ATTRIBUTES = ('easProviderIds', 'easId', 'easType', 'easFeatures', 'serviceKpi', 'serviceArea', 'serviceAvailabilitySchedule',
                          'serviceContinuityScenarios', 'serviceContinuitySupport')


def profile_from_requirements(resource: Any) -> Dict[str, Any]:
    '''The attributes of the EAS Profile that an Edge Resources Configuration asks for (TS 26.510 clause 8.6.3.3: "Requirements on the EAS Profile")

    easId, easType (as flexEasType, a text), easFeatures (easFeats), serviceKpi (svcKpi), serviceArea (the geographical part of svcArea),
    serviceAvailabilitySchedule (scheds) and the ACR scenarios (svcContSupp) are the attributes of the profile with the same meaning.
    easProviderIds is not an attribute of the profile: it lists the acceptable providers, so the provider of the instance has to be one of them.
    It is returned under its own name, for the caller to check and remove.
    '''
    resource = _object(resource, 'The Edge Resources Configuration')
    if 'easRequirements' not in resource:
        raise EdgeConfigError('The Edge Resources Configuration has no easRequirements (TS 26.510 table 8.6.3.1-1: 1..1)')
    requirements = _object(resource['easRequirements'], 'easRequirements')
    unknown = sorted(set(requirements) - set(REQUIREMENT_ATTRIBUTES))
    if unknown:
        raise EdgeConfigError('easRequirements has no property %s' % ', '.join(unknown))
    profile: Dict[str, Any] = {}
    if 'easId' in requirements:
        profile['easId'] = _text(requirements['easId'], 'easId')
    if 'easType' in requirements:
        profile['flexEasType'] = _text(requirements['easType'], 'easType')
    if 'easFeatures' in requirements:
        profile['easFeats'] = _list(requirements['easFeatures'], 'easFeatures', _text)
    if 'serviceKpi' in requirements:
        profile['svcKpi'] = _object(requirements['serviceKpi'], 'serviceKpi')
    if 'serviceArea' in requirements:
        profile['svcArea'] = {'geoServAr': _object(requirements['serviceArea'], 'serviceArea')}
    if 'serviceAvailabilitySchedule' in requirements:
        profile['scheds'] = _list(requirements['serviceAvailabilitySchedule'], 'serviceAvailabilitySchedule', _object)
    scenarios: List[Any] = []
    for name in ('serviceContinuityScenarios', 'serviceContinuitySupport'):
        if name in requirements:
            scenarios += [v for v in _list(requirements[name], name, _text) if v not in scenarios]
    if scenarios:
        profile['svcContSupp'] = scenarios
    if 'easProviderIds' in requirements:
        profile['easProviderIds'] = _list(requirements['easProviderIds'], 'easProviderIds', _text)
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
        try:
            parsed = urllib.parse.urlparse(self.ees_url)
        except ValueError as err:
            # an address that the URL parser refuses is a mistake of the configuration, as one that is not an https URL is (the value is left out of the message: a URL
            # can carry a password)
            raise EdgeConfigError('The option ees_url is not a URL that can be used as the apiRoot of the EES: %s' % err)
        # TS 29.558 clause 7.3: "to provide the interface protection over EDGE-3/6/9/10 interfaces, HTTP over TLS shall be used"
        if parsed.scheme != 'https' or not parsed.netloc or parsed.query or parsed.fragment:
            raise EdgeConfigError('The option ees_url has to be an https URL (HTTP over TLS is required over EDGE-3): %s' % self.ees_url)
        self.api = self.ees_url.rstrip('/') + API_PATH
        self.oauth = (get('oauth_client_id'), context.getConfigVar(SECTION, 'oauth_client_secret', '') or '', get('oauth_scope'), get('oauth_token_url'))
        if self.oauth[0] and not self.oauth[3]:
            # the OpenAPI definition has tokenUrl as a variable; no text gives the address of the authorization server
            raise EdgeConfigError('The option oauth_client_id needs the option oauth_token_url')
        self.ca_file, self.client_certificate, self.client_key = get('ca_file'), get('client_certificate_file'), get('client_key_file')
        self.lifetime: Optional[int] = None
        if get('registration_lifetime'):
            if not get('registration_lifetime').isdigit() or int(get('registration_lifetime')) < 1:
                raise EdgeConfigError('The option registration_lifetime has to be a number of seconds, one or more')
            self.lifetime = int(get('registration_lifetime'))
        self.profile = check_profile(self.__profile(context, get))

    @staticmethod
    def __profile(context: Any, get: Callable[..., str]) -> Dict[str, Any]:
        profile: Dict[str, Any] = {}
        # the instance is configured per the Edge Resources Configuration that it is an EAS instance of
        derived: Dict[str, Any] = {}
        resource_file = get('edge_resources_configuration_file')
        if resource_file:
            try:
                with open(resource_file, 'r', encoding='utf-8') as fh:
                    derived = profile_from_requirements(json.load(fh))
            except (OSError, ValueError) as err:
                # EdgeConfigError is a ValueError: what the file says that is not usable is reported with the name of the file too
                raise EdgeConfigError('The Edge Resources Configuration in %s is not usable: %s' % (resource_file, err))
        providers = derived.pop('easProviderIds', [])
        profile.update(derived)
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
        # the profile of an instance that is configured per a resource says what the resource requires of it
        for name in ('easId', 'flexEasType'):
            if name in derived and profile.get(name) != derived[name]:
                raise EdgeConfigError('The EAS Profile has %s %r, which does not meet the requirement of the Edge Resources Configuration: %r'
                                      % (name, profile.get(name), derived[name]))
        if providers and 'provId' in profile and profile['provId'] not in providers:
            raise EdgeConfigError('The provider %r of the EAS does not meet the requirement of the Edge Resources Configuration (easProviderIds): %s'
                                  % (profile['provId'], ', '.join(providers)))
        if 'type' not in profile and 'flexEasType' not in profile:
            profile['flexEasType'] = DEFAULT_EAS_TYPE
        return profile


def _timestamp(seconds: float) -> str:
    '''DateTime of the OpenAPI definition (RFC 3339), UTC'''
    return datetime.fromtimestamp(seconds, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _json(response: httpx.Response) -> Any:
    '''The body of a response as JSON; None when there is none or it is not JSON'''
    try:
        return response.json()
    except ValueError:
        return None


def _expiration(body: Any) -> Optional[float]:
    '''The expiration time (expTime) of an EASRegistration that the EES sent back, as seconds since the epoch; None if it has none'''
    try:
        moment = dateparser.isoparse(body['expTime'])
    except (KeyError, TypeError, ValueError):
        return None
    return (moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)).timestamp()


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
    def __init__(self, settings: Settings, client: AfClient, clock: Callable[[], float] = time.time, reload: Optional[Callable[[], Settings]] = None):
        self.__settings = settings
        self.__profile = settings.profile
        self.__lifetime_option = settings.lifetime
        self.__client = client
        self.__clock = clock
        self.__reload = reload
        self.__log = logging.getLogger(self.__class__.__name__)
        # the registration: the resource at the EES, the profile that it holds and when it expires
        self.__uri: Optional[str] = None
        self.__sent: Optional[Dict[str, Any]] = None
        self.__expires: Optional[float] = None
        self.__granted = 0.0
        self.__renew_at = 0.0
        # what is tried again, and when
        self.__next_try = 0.0
        self.__failures = 0
        self.__refused = False
        self.__next_update = 0.0
        self.__update_failures = 0
        self.__update_refused: Optional[Dict[str, Any]] = None
        self.__next_check = 0.0
        self.__reported: Optional[str] = None
        self.__task: Optional[asyncio.Future] = None

    @property
    def registered(self) -> bool:
        '''Whether the EES holds the registration of this AS'''
        return self.__uri is not None

    @property
    def registration_uri(self) -> Optional[str]:
        '''The URI of the Individual EAS Registration resource that the EES created'''
        return self.__uri

    #### Eees_EASRegistration_Request (TS 29.558 clause 5.2.2.2.2) ####
    async def __register(self) -> None:
        now = self.__clock()
        url = self.__settings.api + '/registrations'
        profile = self.__profile
        body: Dict[str, Any] = {'easProf': profile}
        if self.__lifetime_option:
            # TS 23.558 clause 8.4.3.2.2: the request may include a proposed expiration time for the registration
            body['expTime'] = _timestamp(now + self.__lifetime_option)
        try:
            response = await self.__client.request('POST', url, content=json.dumps(body).encode('utf-8'),
                                                   headers={'Content-Type': 'application/json', 'Accept': 'application/json, application/problem+json'})
        except AfError as err:
            self.__log.warning('Registration of the EAS %s with the EES %s failed: %s', profile['easId'], self.__settings.ees_url, err)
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
            self.__sent = profile
            self.__failures = 0
            self.__update_failures, self.__next_update, self.__update_refused = 0, 0.0, None
            self.__granted_until(now, _expiration(_json(response)))
            self.__log.info('The EAS %s is registered with the EES at %s', profile['easId'], self.__uri)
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

    def __granted_until(self, now: float, expires: Optional[float]) -> None:
        '''The registration expires at a time (None: never): the AS asks for a new time when half of the time that it was given has passed'''
        self.__expires = expires
        if expires is not None:
            self.__granted = max(1.0, expires - now)
            self.__renew_at = now + self.__granted / 2

    #### Eees_EASRegistration_Update (TS 29.558 clause 5.2.2.3.2) ####
    async def __update(self, now: float, method: str, body: Dict[str, Any], content_type: str, proposed: Optional[float]) -> bool:
        '''One update request; True when the EES took it. A registration that the EES does not know is forgotten, so that it is made again.'''
        try:
            response = await self.__client.request(method, self.__uri, content=json.dumps(body).encode('utf-8'),
                                                   headers={'Content-Type': content_type, 'Accept': 'application/json, application/problem+json'})
        except AfError as err:
            self.__log.warning('Update of the registration at %s failed: %s', self.__uri, err)
            self.__update_failed(now)
            return False
        status = response.status_code
        if status in (200, 204):
            self.__update_failures, self.__next_update = 0, 0.0
            # 204: the registration is as the request said; 200: the EES may have chosen another expiration time (TS 23.558 table 8.4.3.3.5-1)
            expires = _expiration(_json(response)) if status == 200 and response.content else proposed
            self.__granted_until(now, expires)
            return True
        if status == 404:
            self.__log.warning('The EES does not know the registration at %s any more; the EAS registers again', self.__uri)
            self.__forget()
        elif status in (408, 429) or status >= 500:
            self.__log.warning('The EES answered %d to the update of the registration at %s: %s', status, self.__uri, self.__problem(response))
            self.__update_failed(now, _retry_after(response.headers, now))
        else:
            self.__log.error('The EES refused the update of the registration at %s with %d: %s', self.__uri, status, self.__problem(response))
            if method == 'PATCH' and self.__expires is not None:
                # the renewal is not repeated: the registration expires and the EAS registers again
                self.__renew_at = self.__expires
            else:
                self.__update_refused = self.__profile
        return False

    def __update_failed(self, now: float, wait: Optional[float] = None) -> None:
        self.__update_failures += 1
        delay = wait if wait is not None else min(RETRY_LAST_SECONDS, RETRY_FIRST_SECONDS * 2 ** (self.__update_failures - 1))
        if self.__expires is not None:
            # before the registration expires there have to be more tries
            delay = min(delay, max(1.0, (self.__expires - now) / 2))
        self.__next_update = now + delay

    def __forget(self) -> None:
        '''The EES does not hold the registration (any more)'''
        self.__uri, self.__sent, self.__expires = None, None, None
        self.__next_try = 0.0

    async def __renew(self, now: float) -> None:
        '''The expiration time is near: ask for a new one (EASRegistrationPatch)'''
        proposed = now + (self.__lifetime_option or self.__granted)
        await self.__update(now, 'PATCH', {'expTime': _timestamp(proposed)}, 'application/merge-patch+json', proposed)

    async def __replace(self, now: float) -> None:
        '''The profile changed: the EASRegistration is replaced (PUT)'''
        profile = self.__profile
        if self.__sent is not None and profile['easId'] != self.__sent['easId']:
            # the easId of a registration is not replaced (TS 29.558 clause 5.2.2.3.2): this is another registration
            await self.__deregister()
            return
        body: Dict[str, Any] = {'easProf': profile}
        proposed = None
        if self.__expires is not None:
            # a registration without an expiration time does not expire, so the AS that holds one with a time asks for a time again
            proposed = now + (self.__lifetime_option or self.__granted)
            body['expTime'] = _timestamp(proposed)
        if await self.__update(now, 'PUT', body, 'application/json', proposed):
            self.__sent = profile
            self.__log.info('The registration of the EAS at %s is updated with the profile that changed', self.__uri)

    #### Eees_EASRegistration_Deregister (TS 29.558 clause 5.2.2.4.2) ####
    async def __deregister(self) -> None:
        uri = self.__uri
        self.__forget()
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

    #### The configuration that changes ####
    def __check_configuration(self, now: float) -> None:
        '''The profile and the lifetime follow the configuration (read again at SIGHUP); the EES and its credentials are those of the start'''
        if self.__reload is None or now < self.__next_check:
            return
        self.__next_check = now + CONFIGURATION_CHECK_SECONDS
        try:
            current = self.__reload()
        except EdgeConfigError as err:
            if str(err) != self.__reported:
                self.__reported = str(err)
                self.__log.warning('The section %s is not usable, the EAS keeps what it has: %s', SECTION, err)
            return
        connection = lambda s: (s.ees_url, s.oauth, s.ca_file, s.client_certificate, s.client_key)
        if connection(current) != connection(self.__settings):
            message = 'The EES and its credentials of the section %s changed: the AS has to be restarted to use them' % SECTION
            if message != self.__reported:
                self.__reported = message
                self.__log.warning(message)
        else:
            self.__reported = None
        if current.profile != self.__profile:
            self.__profile = current.profile
            # a registration that was refused may be accepted with the new profile
            if self.__refused:
                self.__refused, self.__failures, self.__next_try = False, 0, 0.0
        self.__lifetime_option = current.lifetime

    #### The loop ####
    async def step(self) -> None:
        '''What is due now: the registration, the renewal before the expiration time, the update of a profile that changed'''
        now = self.__clock()
        self.__check_configuration(now)
        if self.__uri is not None and self.__expires is not None and now >= self.__expires:
            # TS 29.558 clause 5.2.2.2.2: the EES deletes the registration that is not renewed in time
            self.__log.warning('The registration of the EAS at %s expired without a renewal; the EAS registers again', self.__uri)
            self.__forget()
        if self.__uri is not None and now >= self.__next_update:
            if self.__sent != self.__profile and self.__profile != self.__update_refused:
                await self.__replace(now)
            elif self.__expires is not None and now >= self.__renew_at:
                await self.__renew(now)
        # also after an update that found that the EES does not hold the registration
        if self.__uri is None and not self.__refused and now >= self.__next_try:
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
    return EasRegistrar(settings, client, clock, reload=lambda: Settings(context))
