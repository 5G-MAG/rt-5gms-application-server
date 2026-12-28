#!/usr/bin/python3
#
# 5G-MAG Reference Tools: 5GMS Application Server
# ===============================================
#
# File: context.py
# License: 5G-MAG Public License (v1.0)
# Author: David Waring
# Copyright: (C) 2022 British Broadcasting Corporation
#
# For full license terms please see the LICENSE file distributed with this
# program. If this file is missing then the license can be retrieved from
# https://drive.google.com/file/d/1cinCiA778IErENZ3JN52VFW-1ffHpx7Z/view
#
# This is the 5G-MAG Reference Tools 5GMS AS application context module.
# This file handles the class which will hold the current run-time context of
# the AS.
#
'''
5gms_as.context module
======================

This module provides a single Context class which holds the context for the
5G-MAG Reference Tools 5GMS AS Network Function.
'''

import configparser
import io
import json
import logging
import ipaddress
import os
import os.path
import re
import regex
import socket
from urllib.parse import urlparse, unquote
import sys
from typing import Optional

from .templates import TemplateStore
from . import contentprocessing
from .utils import encode_resource_id, decode_resource_id, ends_in_unpaired_backslash, top_level_alternatives

from .openapi_5g.models.application_server_content_hosting_configuration import ApplicationServerContentHostingConfiguration as ContentHostingConfiguration
from .openapi_5g.models.application_server_content_publishing_configuration import ApplicationServerContentPublishingConfiguration as ContentPublishingConfiguration

# TS 26.512 V19.3.0 table 8.1-1: the content ingest protocols that this AS realises (clauses 8.2 and 8.4)
INGEST_PULL_PROTOCOLS = ('urn:3gpp:5gms:content-protocol:http-pull', 'urn:3gpp:5gms:content-protocol:http-pull-ingest')
INGEST_LOW_LATENCY_PULL_PROTOCOL = 'urn:3gpp:5gms:content-protocol:http-ll-pull'
# the DASH-IF push-based content ingest protocol (clause 8.3): interface 1 (CMAF ingest) or 2 (DASH and HLS ingest) of the DASH-IF Live Media Ingest
# specification, or the deprecated term identifier, which does not say which of the two
INGEST_PUSH_INTERFACE_1 = 'http://dashif.org/ingest/v1.2/interface-1'
INGEST_PUSH_INTERFACE_2 = 'http://dashif.org/ingest/v1.2/interface-2'
INGEST_PUSH_DEPRECATED = 'urn:3gpp:5gms:content-protocol:dash-if-ingest'
INGEST_PUSH_PROTOCOLS = (INGEST_PUSH_INTERFACE_1, INGEST_PUSH_INTERFACE_2, INGEST_PUSH_DEPRECATED)
# TS 26.512 V19.3.0 table 8.1-1: the content egest protocols at reference point M2u or M10u (clauses 8.5, 8.6 and 8.7). The text of clause 8.5 names
# the term identifier of the pull protocol urn:3gpp:5gms:content-protocol:http-pull-egest where the table has urn:3gpp:5gms:content-protocol:http-pull:
# both are taken for the pull protocol (implementation choice, the two texts differ)
EGEST_PULL_PROTOCOLS = ('urn:3gpp:5gms:content-protocol:http-pull', 'urn:3gpp:5gms:content-protocol:http-pull-egest')
EGEST_LOW_LATENCY_PULL_PROTOCOL = 'urn:3gpp:5gms:content-protocol:http-ll-pull'
EGEST_PUSH_PROTOCOLS = (INGEST_PUSH_INTERFACE_1, INGEST_PUSH_INTERFACE_2)
# table 10.4.1-1: the contribution protocol at reference points M4u and M10u
CONTRIBUTION_PROTOCOL = INGEST_PUSH_INTERFACE_1

# the controlled vocabulary of the locator types of a geofence (TS 26.510 V19.2.0 table B.1-1)
GEO_LOCATOR_ISO3166 = 'urn:3gpp:media-delivery:locator-type:iso3166'
GEO_LOCATOR_TRACKING_AREA_CODE = 'urn:3gpp:media-delivery:locator-type:trackingAreaCode'
# the TAI FQDN of TS 23.003 V19.8.0 clause 19.4.2.3: tac-lb<TAC-low-byte>.tac-hb<TAC-high-byte>.tac.epc.mnc<MNC>.mcc<MCC>.3gppnetwork.org
TRACKING_AREA_FQDN = re.compile(r'^tac-lb([0-9a-f]{2})\.tac-hb([0-9a-f]{2})\.tac\.epc\.mnc[0-9]{3}\.mcc[0-9]{3}\.3gppnetwork\.org$', re.IGNORECASE)


def is_tracking_area_fqdn(name):
    '''Whether the name is the FQDN of a Tracking Area Identity (domain names are not case sensitive); the TAC values 0000 and FFFE are reserved'''
    found = TRACKING_AREA_FQDN.match(name)
    return found is not None and (found.group(2) + found.group(1)).lower() not in ('0000', 'fffe')

def wrapped_default(self, obj):
    return getattr(obj.__class__, "__jsontype__", getattr(obj.__class__, "__str__", wrapped_default.default))(obj)
wrapped_default.default = json.JSONEncoder().default

json.JSONEncoder.default = wrapped_default

DEFAULT_CONFIG = '''[DEFAULT]
log_dir = /var/log/rt-5gms
run_dir = /run/rt-5gms

[5gms_as]
log_level = info
cache_dir = /var/cache/rt-5gms/as/cache
docroot = /var/cache/rt-5gms/as/docroots
certificates_cache = /var/cache/rt-5gms/as/certificates
# The identifiers of destroyed resources are kept in this file, so that a destroyed identifier cannot be used again after
# a restart (TS 26.512 clauses 4.5.2.3 and 4.5.4.3); by default destroyed-resources.json in the directory above certificates_cache
# destroyed_resources_file = /var/cache/rt-5gms/as/destroyed-resources.json
# The objects pushed to the AS by DASH-IF ingest are stored here, below one directory for each Content Hosting Configuration; by default
# ingest in the directory above certificates_cache. The nginx worker processes write to it, so it has to be writable by their user.
# ingest_dir = /var/cache/rt-5gms/as/ingest
# The objects contributed to the AS by DASH-IF push (TS 26.512 clause 10.4.2) are kept here for egest, below one directory for each Content Publishing
# Configuration; by default publishing in the directory above certificates_cache. The nginx worker processes write to it too.
# publishing_dir = /var/cache/rt-5gms/as/publishing
# The longest time in seconds that matching one cache entry against the regular expression of a purge request may take; a
# pattern that exceeds it is refused with 400
purge_regex_timeout = 1.0
# Whether this AS supports ECN marking for L4S (RFC 9330, 9331 and 9332) at reference point M4d (TS 26.512 clause 4.6.0.1). The AS does not
# implement L4S itself: set true only when the system it runs on does (see docs/example-application-server.conf). The 5GMSd AF has the
# equivalent option mediaAsSupportsL4s, which has to be the same.
supports_l4s = false
# What the AS does about the host of L4S at start: log (read the files of /proc/sys/net/ipv4, log the facts and warn when supports_l4s is true but the host
# cannot serve L4S), enforce (refuse to start in that case) or off (read nothing). l4s_congestion_controls lists the congestion control modules that count as
# scalable (default prague); the default congestion control of the host has to be one of them.
l4s_host_check = log
l4s_congestion_controls = prague
listen_address = ::
http_port = 80
https_port = 443
# Whether the service locations at reference point M4 that have a certificate also get HTTP/3 (QUIC, UDP) endpoints on https_port, next to the TCP ones
# (TS 26.512 clause 6.2.1.2: "should"). It needs a web proxy built with the HTTP/3 module (nginx -V lists --with-http_v3_module): without it the option is
# ignored with a log entry. It is off by default, as the UDP port has to be reachable and the module is not part of every build.
http3 = false
m3_listen = localhost

# CMCD collector endpoint (disabled by default)
# Set this to enable CMCD reporting
# Format: cmcd_collector_url = http://<collector-host>:<port>/cmcd/response-mode
# e.g.: cmcd_collector_url = http://10.64.39.13:3000/cmcd/response-mode
cmcd_collector_url =
cmcd_timeout_ms = 1000
cmcd_lua_dir = .

access_log = %(log_dir)s/application-server-access.log
error_log = %(log_dir)s/application-server-error.log
pid_path = %(run_dir)s/application-server.pid

[5gms_as.nginx]
config_file = /tmp/rt_5gms_as.conf
root_temp = /var/cache/rt-5gms/as
client_body_temp = %(root_temp)s/client-body-tmp
proxy_temp = %(root_temp)s/proxy-tmp
fastcgi_temp = %(root_temp)s/fastcgi-tmp
uwsgi_temp = %(root_temp)s/uwsgi-tmp
scgi_temp = %(root_temp)s/scgi-tmp
pid_path = %(root_temp)s/rt-5gms-as-nginx.pid
resolvers = 127.0.0.53
'''

class Context(object):
    '''
    Context class
    -------------

    Class to hold and manipulate the current context for the 5G-MAG Reference
    Tools 5GMS AS Network Function.
    '''

    def __init__(self, config_filename):
        '''Constructor

        config_filename (str)        - filename of the application configuration
        content_hosting_config (str) - filename of the ContentHostingConfiguration JSON
        '''
        # Keep starting configuration for reload
        self.__config_filename = config_filename
        # Initialise some member variables
        self.__provisioning_sessions = {}
        self.__certificates = {}
        # identifiers of resources that were destroyed (TS 26.512 clauses 4.5.2.3 and 4.5.4.3: a destroyed identifier
        # cannot be created again, and is answered with 410)
        self.__destroyed_content_hosting_configurations = set()
        self.__destroyed_content_publishing_configurations = set()
        self.__destroyed_certificates = set()
        # the Content Publishing Configurations (TS 26.512 clause 4.5.5), by resource identifier: {'cpc', 'cpc_hash', 'active'}
        self.__publishing = {}
        # the direction of the Media AF for the delivery via MBS of each Content Hosting Configuration (mbs_delivery.py)
        self.__mbs_delivery = {}
        self.__templates = None
        # Load the configurations
        self.__loadConfiguration(force=True)
        self.__loadDestroyedIdentifiers()
        self.__loadCachedCertificates(force=True)
        self.__web_proxy = None
        self.__app_log = None
        self.__app_exit_future = None

    def reload(self):
        '''Reload the configuration files

        Reloads the configuration files this context was created with.

        Returns True if the configuration has changed or False for no change.
        '''
        ret = False
        if self.__loadConfiguration():
            ret = True
        # update the logging level to match new configuration
        if self.__app_log is not None:
            self.__app_log.setLevel(self.__log_level)
        if self.__loadCachedCertificates():
            ret = True
        if self.__reassessContentHostingConfigurations():
            ret = True
        return ret

    def setWebProxy(self, proxy):
        '''Set the current active WebProxy object'''
        self.__web_proxy = proxy

    def webProxy(self):
        '''Get the current active WebProxy object'''
        return self.__web_proxy

    def setAppLog(self, log):
        '''Set the application Logger object'''
        self.__app_log = log
        log.setLevel(self.__log_level)

    def appLog(self):
        '''Get the application Logger object'''
        return self.__app_log

    def setAppExitFuture(self, future):
        '''Set the Future to use to signal application exit and return code'''
        self.__app_exit_future = future

    def logLevel(self):
        '''Get the configured log level'''
        return self.__log_level

    def appExitFuture(self):
        '''Get the application exit Future'''
        return self.__app_exit_future

    def exitWithReturnCode(self, returncode):
        '''Exit the application giving the return code provided

        If the application exit Future is set (i.e. the app is in its async
        event loop) then signal the return code to the Future and return.

        Otherwise this will immediately exit with the return code and this
        method will not exit.
        '''
        if self.__app_exit_future is not None:
            self.__app_exit_future.set_result(returncode)
            return None
        sys.exit(returncode)

    def contentHostingConfigurations(self):
        '''Get the list of defined ContentHostingConfiguration objects

        Returns a list of the configured ContentHostingConfiguration objects
                associated with the AS.
        '''
        return [p['chc'] for p in self.__provisioning_sessions.values()]

    def getProvisioningSessionIds(self):
        '''
        Get a list of provisioning session Ids
        '''
        return self.__provisioning_sessions.keys()

    def haveContentHostingConfiguration(self, provisioning_session_id: str):
        '''
        Check for the presence of a ContentHostingConfiguration
        '''
        return provisioning_session_id in self.__provisioning_sessions

    def wasContentHostingConfigurationDestroyed(self, resource_id: str):
        '''
        Check if a ContentHostingConfiguration existed and was destroyed
        '''
        return resource_id in self.__destroyed_content_hosting_configurations

    def contentPreparationTemplates(self):
        '''The store of Content Preparation Templates (clause 4.5.3), kept next to the certificates cache'''
        if self.__templates is None:
            self.__templates = TemplateStore(os.path.join(os.path.dirname(self.certificatesCacheDir().rstrip(os.sep)), 'templates'))
        return self.__templates

    def contentProcessing(self, template_id):
        '''The processing that a Content Preparation Template describes ({"replacements": [...]}, see contentprocessing.py), None if there is no template, or it has no such format'''
        if template_id is None:
            return None
        found = self.contentPreparationTemplates().get(template_id)
        if found is None or not contentprocessing.is_processing_type(found[1]):
            return None
        try:
            return contentprocessing.parse(found[0])
        except contentprocessing.TemplateError as err:
            self.appLog().error('Content Preparation Template %s is not processed: %s', template_id, err)
            return None

    def isContentPreparationTemplateInUse(self, template_id: str):
        '''True if a Content Hosting Configuration or a Content Publishing Configuration references the template'''
        for provisioning_session in self.__provisioning_sessions.values():
            if 'chc' not in provisioning_session:
                continue
            for dc in provisioning_session['chc'].distribution_configurations:
                if dc.content_preparation_template_id == template_id:
                    return True
        for entry in self.__publishing.values():
            if any(c.content_preparation_template_id == template_id for c in entry['cpc'].contribution_configurations):
                return True
        return False

    def wasCertificateDestroyed(self, certificate_id: str):
        '''
        Check if a certificate existed and was destroyed
        '''
        return certificate_id in self.__destroyed_certificates

    def forgetDestroyedContentHostingConfiguration(self, resource_id: str):
        '''
        A creation that was rolled back leaves no trace: the identifier is not "destroyed" and can be used again
        '''
        self.__destroyed_content_hosting_configurations.discard(resource_id)
        self.__saveDestroyedIdentifiers()

    def isContentHostingConfigurationActive(self, resource_id: str):
        '''
        Check if a ContentHostingConfiguration is active (the content is served at reference point M4)
        '''
        if resource_id not in self.__provisioning_sessions:
            return False
        # implementation choice, text silent, see AS audit O-8 (no CR): TS 26.512 clause 4.5.4.7 does not give the state of a created resource; it is active,
        # so that a 5GMSd AF that never invokes the (de)activation finds its content served
        return self.__provisioning_sessions[resource_id].get('active', True)

    def setContentHostingConfigurationActive(self, resource_id: str, active: bool):
        '''
        (De)activate a ContentHostingConfiguration

        Returns True if the state changed and False if it was in the requested state already.
        '''
        if self.isContentHostingConfigurationActive(resource_id) == active:
            return False
        self.__provisioning_sessions[resource_id]['active'] = active
        return True

    def findContentHostingConfigurationByProvisioningSession(self, provisioning_session_id: str):
        '''
        Get the ContentHostingConfiguration for the provisioning session
        '''
        if provisioning_session_id not in self.__provisioning_sessions:
            return None
        return self.__provisioning_sessions[provisioning_session_id]['chc']

    def findContentHostingConfigurationByName(self, name):
        '''
        Find a named ContentHostingConfiguration

        Return the ContentHostingConfiguration for the given name or None if
        a configuration with that name has not been defined in this context.
        '''
        for chc in self.contentHostingConfigurations():
            if chc['name'] == name:
                return chc
        return None

    def addContentHostingConfiguration(self, provisioning_session_id: str, content_hosting_configuration: ContentHostingConfiguration):
        '''
        Add a ContentHostingConfiguration.
        '''
        self.__addContentHostingConfiguration(provisioning_session_id, content_hosting_configuration, force=True)
        return None

    def updateContentHostingConfiguration(self, provisioning_session_id: str, content_hosting_configuration: ContentHostingConfiguration) -> Optional[bool]:
        '''
        Update an existing content hosting configuration

        Returns None if the content hosting configuration doesn't exist,
                True if the content hosting configuration was updated or
                False if there was no update needed.
        '''
        if not self.haveContentHostingConfiguration(provisioning_session_id):
            return None
        return self.__addContentHostingConfiguration(provisioning_session_id, content_hosting_configuration, force=False)

    def deleteContentHostingConfiguration(self, provisioning_session_id: str, record: bool = True):
        '''
        Delete a content hosting configuration

        Returns True if a configuration was removed and False otherwise. The identifier of a destroyed configuration cannot be used again (TS 26.512 clause 4.5.4.6),
        also after a restart: it is recorded, and the configuration stays (OSError) when the record cannot be written. A creation that is taken back is not a
        destruction and leaves no trace: it is removed with *record* False.
        '''
        removed = self.__delContentHostingConfiguration(provisioning_session_id, record)
        self.__mbs_delivery.pop(provisioning_session_id, None)
        return removed

    def mbstfAddresses(self):
        '''The addresses of the MBSTF as networks in the CIDR form (option mbstf_addresses, comma separated addresses or prefixes): the only sources that a
        distribution configuration in MODE_EXCLUSIVE of a service that is provisioned in the MBSF is served to; empty without the option. A value that is
        not an address or a prefix is left out and logged.'''
        networks = []
        for item in (self.getConfigVar('5gms_as', 'mbstf_addresses', '') or '').split(','):
            item = item.strip()
            if not item:
                continue
            try:
                networks.append(str(ipaddress.ip_network(item, strict=False)))
            except ValueError:
                self.appLog().error('The option mbstf_addresses has [%s], which is not an address or a prefix', item)
        return networks

    def mbsDelivery(self, provisioning_session_id: str):
        '''The direction of the Media AF for the delivery via MBS of the distribution configurations of a Content Hosting Configuration, by distribution
        identifier (see mbs_delivery.py); empty if there is none'''
        return {k: dict(v) for k, v in self.__mbs_delivery.get(provisioning_session_id, {}).items()}

    def setMbsDelivery(self, provisioning_session_id: str, delivery):
        '''Replace the direction of the Media AF for the delivery via MBS of a Content Hosting Configuration'''
        if delivery:
            self.__mbs_delivery[provisioning_session_id] = {k: dict(v) for k, v in delivery.items()}
        else:
            self.__mbs_delivery.pop(provisioning_session_id, None)

    def contentPublishingConfigurations(self):
        '''The Content Publishing Configurations (TS 26.512 V19.3.0 clause 4.5.5) that are active, as a dictionary of ContentPublishingConfiguration objects by resource identifier'''
        return {rid: entry['cpc'] for rid, entry in self.__publishing.items() if entry.get('active', True)}

    def getContentPublishingConfigurationIds(self):
        '''The resource identifiers of the Content Publishing Configurations'''
        return self.__publishing.keys()

    def haveContentPublishingConfiguration(self, resource_id: str):
        '''Check for the presence of a ContentPublishingConfiguration'''
        return resource_id in self.__publishing

    def wasContentPublishingConfigurationDestroyed(self, resource_id: str):
        '''Check if a ContentPublishingConfiguration existed and was destroyed'''
        return resource_id in self.__destroyed_content_publishing_configurations

    def forgetDestroyedContentPublishingConfiguration(self, resource_id: str):
        '''A creation that was rolled back leaves no trace: the identifier is not "destroyed" and can be used again'''
        self.__destroyed_content_publishing_configurations.discard(resource_id)
        self.__saveDestroyedIdentifiers()

    def findContentPublishingConfiguration(self, resource_id: str):
        '''The ContentPublishingConfiguration with the resource identifier, None if there is none'''
        if resource_id not in self.__publishing:
            return None
        return self.__publishing[resource_id]['cpc']

    def isContentPublishingConfigurationActive(self, resource_id: str):
        '''Check if a ContentPublishingConfiguration is active (contributions are received and the content is published)'''
        if resource_id not in self.__publishing:
            return False
        # implementation choice, text silent, see AS audit O-8 (no CR): as for a Content Hosting Configuration TS 26.512 clause 4.5.5.7 does not give the
        # state of a created resource; it is active, so that a 5GMSu AF that never invokes the (de)activation finds its content published
        return self.__publishing[resource_id].get('active', True)

    def setContentPublishingConfigurationActive(self, resource_id: str, active: bool):
        '''(De)activate a ContentPublishingConfiguration; True if the state changed and False if it was in the requested state already'''
        if self.isContentPublishingConfigurationActive(resource_id) == active:
            return False
        self.__publishing[resource_id]['active'] = active
        return True

    def addContentPublishingConfiguration(self, resource_id: str, cpc: ContentPublishingConfiguration):
        '''Add a ContentPublishingConfiguration; raises Context.ValueError (400) or Context.ConfigError (500)'''
        self.__addContentPublishingConfiguration(resource_id, cpc, force=True)
        return None

    def updateContentPublishingConfiguration(self, resource_id: str, cpc: ContentPublishingConfiguration) -> Optional[bool]:
        '''Replace a ContentPublishingConfiguration: None if it does not exist, True if it was replaced and False if the representation is the current one'''
        if not self.haveContentPublishingConfiguration(resource_id):
            return None
        return self.__addContentPublishingConfiguration(resource_id, cpc, force=False)

    def deleteContentPublishingConfiguration(self, resource_id: str):
        '''Delete a ContentPublishingConfiguration; True if one was removed. Its identifier cannot be used again (clause 4.5.5.6)'''
        if resource_id not in self.__publishing:
            return False
        del self.__publishing[resource_id]
        self.__destroyed_content_publishing_configurations.add(resource_id)
        self.__saveDestroyedIdentifiers()
        return True

    def restoreContentPublishingConfiguration(self, resource_id: str, cpc, active: bool = True):
        '''Put back what was there before an operation that the web proxy could not apply (cpc None: nothing was there)'''
        if cpc is None:
            self.__publishing.pop(resource_id, None)
        else:
            self.__publishing[resource_id] = {'cpc': cpc, 'cpc_hash': self.__hashOpenAPIObject(cpc), 'active': active}

    def publishingDir(self):
        '''The directory in which the objects contributed to the AS (TS 26.512 clause 10.4.2) are kept for egest, below one directory for each Content Publishing Configuration

        The option publishing_dir of the section 5gms_as, by default publishing in the directory above certificates_cache.
        '''
        name = self.__config.get('5gms_as', 'publishing_dir', fallback=None)
        if not name:
            name = os.path.join(os.path.dirname(self.certificatesCacheDir().rstrip(os.sep)), 'publishing')
        return name

    def supportsL4s(self) -> bool:
        '''Whether the option supports_l4s of the section 5gms_as says that this AS supports ECN marking for L4S (default: no)

        Raises Context.ConfigError for a value that is not a boolean.
        '''
        try:
            return self.__config.getboolean('5gms_as', 'supports_l4s', fallback=False)
        except ValueError:
            raise Context.ConfigError('The option supports_l4s of the section 5gms_as has to be true or false')

    def l4sHostCheck(self) -> str:
        '''What the AS does about the host at start for L4S: log (default), enforce or off (option l4s_host_check, see l4s.py)

        Raises Context.ConfigError for another value.
        '''
        value = self.__config.get('5gms_as', 'l4s_host_check', fallback='log').strip().lower()
        if value not in ('log', 'enforce', 'off'):
            raise Context.ConfigError('The option l4s_host_check of the section 5gms_as has to be log, enforce or off')
        return value

    def l4sCongestionControls(self) -> tuple:
        '''The congestion control modules that count as scalable for L4S (option l4s_congestion_controls, default prague)

        Raises Context.ConfigError for an empty list.
        '''
        names = tuple(n.strip() for n in self.__config.get('5gms_as', 'l4s_congestion_controls', fallback='prague').split(',') if n.strip())
        if not names:
            raise Context.ConfigError('The option l4s_congestion_controls of the section 5gms_as needs at least one congestion control module')
        return names

    def edgeEnabled(self) -> bool:
        '''Whether this AS is edge-enabled: the section 5gms_as.edge names the EES that the AS registers with as an Edge Application Server'''
        return bool((self.getConfigVar('5gms_as.edge', 'ees_url', '') or '').strip())

    def getConfigVar(self, section, varname, default=None):
        '''Get a configuration variable from the application configuration

        Returns the value from the configuration file or _default_ if the value
                cannot be found.
        '''
        return self.__config.get(section, varname, fallback=default)

    # implementation choice (the specification is silent), TS 26.512 V19.3.0 clause 6.0.2.1 asks for "the default listening port number(s)" of the HTTP
    # versions of M3 and names none: the default port of the http scheme is 80 (RFC 9110 clause 4.2.1)
    M3_DEFAULT_HTTP_PORT = 80
    # the port that the AS used by default before: kept where the default port of HTTP cannot be used
    M3_FALLBACK_PORT = 7777

    @staticmethod
    def canBind(host, port):
        '''Whether a TCP listener can be bound to the host and port now (the socket is closed again)'''
        try:
            for family, kind, proto, _, address in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE):
                with socket.socket(family, kind, proto) as probe:
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    probe.bind(address)
                return True
        except OSError:
            return False
        return False

    def m3Port(self):
        '''The TCP port that the M3 interface listens on

        The option m3_port if it is set. Otherwise the default listening port number of HTTP (80) if the web proxy does not listen on it at reference
        point M4 (option http_port, on every address) and this process can bind it on m3_listen, else 7777.
        '''
        configured = str(self.getConfigVar('5gms_as', 'm3_port', '')).strip()
        if configured:
            return int(configured)
        listen = self.getConfigVar('5gms_as', 'm3_listen', 'localhost')
        if int(self.getConfigVar('5gms_as', 'http_port', '80')) == self.M3_DEFAULT_HTTP_PORT:
            self.appLog().info('m3_port is not set and the web proxy listens on port %d at M4: M3 listens on port %d', self.M3_DEFAULT_HTTP_PORT, self.M3_FALLBACK_PORT)
            return self.M3_FALLBACK_PORT
        if not self.canBind(listen, self.M3_DEFAULT_HTTP_PORT):
            self.appLog().info('m3_port is not set and port %d cannot be bound on %s: M3 listens on port %d', self.M3_DEFAULT_HTTP_PORT, listen, self.M3_FALLBACK_PORT)
            return self.M3_FALLBACK_PORT
        return self.M3_DEFAULT_HTTP_PORT

    def getConfigSections(self, prefix):
        '''The names of the configuration file sections that start with _prefix_'''
        return [s for s in self.__config.sections() if s.startswith(prefix)]

    def hasConfigSection(self, name):
        '''Whether the configuration file has the section _name_'''
        return self.__config.has_section(name)

    def haveCertificate(self, certificate_id):
        '''Check is a certificate ID exists

        Returns True if we have the certificate ID registered, otherwise False.
        '''
        self.__debug('Context.haveCertificate(%r) = %r', certificate_id, certificate_id in self.__certificates)
        return certificate_id in self.__certificates

    def getCertificateFilename(self, certificate_id: str) -> Optional[str]:
        '''Get the filename for certificate with given ID

        Return the filename for the certificate with the given _certificate_id_
               or None if the ID doesn't exist.
        '''
        self.__debug('Context.getCertificateFilename(%r)', certificate_id)
        if self.haveCertificate(certificate_id):
            return self.__certificates[certificate_id]
        return None

    def addCertificate(self, certificate_id: str, certificate_pem_text: str):
        '''
        Add a certificate

        Add the PEM data from the given certificate ID.

        Return True if the certificate was added/updated.
        '''
        if certificate_pem_text is None:
            raise Context.ConfigError("Attempt to add a certificate with empty contents");
        return self.__addCertificate(certificate_id, certificate_pem_text, force = True)

    def updateCertificate(self, certificate_id: str, certificate_pem_text: str):
        '''
        Update a certificate

        Store the PEM data under the given certificate ID.

        Return True if the certificate was added/updated, False if there was no change to the existing certificate.
        '''
        if certificate_pem_text is None:
            raise Context.ConfigError("Attempt to update certificate with empty contents");
        return self.__addCertificate(certificate_id, certificate_pem_text, force = False)

    def certificateContents(self, certificate_id: str) -> Optional[str]:
        '''
        Get the PEM text stored for the certificate with the given ID, or None if the ID does not exist
        '''
        if not self.haveCertificate(certificate_id):
            return None
        with open(self.__certificates[certificate_id], 'r', newline='') as cert_in:
            return cert_in.read()

    def deleteCertificate(self, certificate_id: str):
        '''
        Delete a certificate
        '''
        return self.__delCertificate(certificate_id)

    def ingestDir(self):
        '''
        Get the directory in which the objects pushed by DASH-IF ingest (TS 26.512 V19.3.0 clause 8.3) are stored

        The option ingest_dir of the section 5gms_as, by default ingest in the directory above certificates_cache.
        '''
        name = self.__config.get('5gms_as', 'ingest_dir', fallback=None)
        if not name:
            name = os.path.join(os.path.dirname(self.certificatesCacheDir().rstrip(os.sep)), 'ingest')
        return name

    def certificatesCacheDir(self):
        '''
        Get the certificates caching directory
        '''
        return self.__config.get('5gms_as','certificates_cache')

    def getCertificateIds(self):
        '''
        Get a list of known certificate IDs

        Returns ["<af-unique-certificate-id>", ...]
        '''
        return self.__certificates.keys()

    #### Exceptions ####
    class ConfigError(RuntimeError):
        '''Configuration Error Exception from the 5GMS AS Context
        '''

    class ConflictError(RuntimeError):
        '''A configuration that conflicts with another one that is held (reported as 409)
        '''

    class ValueError(RuntimeError):
        '''Bad value passed in
        '''
        def __init__(self, msg: str, locn: str, *args, **kwargs):
            super().__init__(msg, locn, *args, **kwargs)

        def __str__(self):
            return f"ValueError for {self.args[1]}: {self.args[0]}"

        def __repr__(self):
            return f'{self.__class__.__name__}({", ".join([repr(s) for s in self.args])})'

    #### Private methods ####
    def __find_config_file(self):
        '''Find an application configuration file

        Returns the filename of the found application configuration file or
                None if no configuration file is found.
        '''
        cfgs = []
        if os.getuid() != 0:
            cfgs += [os.path.expanduser(os.path.join('~', '.rt-5gms', 'application-server.conf'))]
        cfgs += [os.path.join(os.path.sep, 'etc', 'rt-5gms', 'application-server.conf')]
        for cfgfile in cfgs:
            if os.path.exists(cfgfile):
                return cfgfile
        return None

    def __addContentHostingConfiguration(self, provisioning_session_id: str, chc: ContentHostingConfiguration, force: bool = True):
        '''Load a content hosting configuration

        Loads and replaces a ContentHostingConfiguration if it is different
        from the previously loaded configuration. If _force_ is True, replace
        anyway.

        Returns True if the configuration was loaded, False if there was no
                change.
        '''
        # Sanity check the CHC
        if chc is None:
            raise Context.ValueError('ContentHostingConfiguration nbot given', '.')
        if chc.ingest_configuration is None:
            raise Context.ValueError('ContentHostingConfiguration must have an ingestConfiguration', 'ingestConfiguration')
        if chc.distribution_configurations is None or not hasattr(chc.distribution_configurations, '__iter__'):
            raise Context.ValueError('ContentHostingConfiguration must have a distributionConfigurations array', 'distributionConfigurations')
        # What the web proxy can realise: pull ingest over HTTP, also the low-latency one, and the DASH-IF push ingest (TS 26.512 table 8.1-1; the
        # second URN of the first and the third of the push protocol are deprecated)
        pull = chc.ingest_configuration.protocol in INGEST_PULL_PROTOCOLS + (INGEST_LOW_LATENCY_PULL_PROTOCOL,)
        push = chc.ingest_configuration.protocol in INGEST_PUSH_PROTOCOLS
        if not (pull or push):
            raise Context.ConfigError('This 5GMS AS can only ingest content by HTTP pull (mode PULL, protocol urn:3gpp:5gms:content-protocol:http-pull or http-ll-pull) or by the DASH-IF push protocol (mode PUSH, protocol http://dashif.org/ingest/v1.2/interface-1 or interface-2)')
        if (chc.ingest_configuration.mode == 'PUSH') != push or chc.ingest_configuration.mode not in ('PULL', 'PUSH'):
            # clauses 8.2 to 8.4: the mode is PULL for the pull protocols and PUSH (clause 8.3) for the push protocol
            raise Context.ValueError('The mode of an ingest by %s has to be %s' % (chc.ingest_configuration.protocol, 'PUSH' if push else 'PULL'), 'ingestConfiguration.mode')
        if push:
            self.__checkPushIngest(chc)
        # TS 26.510 V19.2.0 clause 5.2.8.2 (service chaining by push): a distribution that pushes to a downstream AS (mode PUSH) goes with a push ingest
        for didx, distrib in enumerate(chc.distribution_configurations):
            if distrib.mode == 'PUSH':
                self.__checkPushDistribution(chc, distrib, didx)
        # The values below end up in the web proxy configuration: only what cannot change its structure is accepted
        self.__checkProxySafeValues(chc)
        # TS 26.512 clause 4.5.4.3: an invalid reference to another resource fails the operation with 400
        for didx, distrib in enumerate(chc.distribution_configurations):
            if distrib.content_preparation_template_id is not None and not self.contentPreparationTemplates().have(distrib.content_preparation_template_id):
                raise Context.ValueError('Content Preparation Template %s not found'%(distrib.content_preparation_template_id), f'distributionConfigurations[{didx}].contentPreparationTemplateId')
            if distrib.certificate_id is not None and not self.haveCertificate(distrib.certificate_id):
                raise Context.ValueError('Certificate ID %s in ContentHostingConfiguration for provisioning session Id %s not found in certificates map'%(distrib.certificate_id, provisioning_session_id), f'distributionConfigurations[{didx}].certificateId')
        # TS 26.510 clause 8.8.3.1: a distribution that names an Edge Resources Configuration is supported by a Media AS realised as EAS instances;
        # an AS that is not edge-enabled (it does not register as an EAS) cannot be one
        for distrib in chc.distribution_configurations:
            if distrib.edge_resources_configuration_id is not None and not self.edgeEnabled():
                raise Context.ConfigError('This 5GMS AS is not edge-enabled (the section 5gms_as.edge names no EES): it cannot be realised as an EAS instance for the Edge Resources Configuration %s of distribution %s' % (distrib.edge_resources_configuration_id, distrib.distribution_id))
        # implementation choice (the specification is silent, TS 26.512 clause 4.5.4.3 gives 409 for a Content Hosting Configuration that exists and
        # names no other conflict): the distributions of two Content Hosting Configurations are not served at the same host name and path, because the web
        # proxy has one location for them; this is checked against all the others, deactivated ones too, so that their activation cannot fail
        mine = self.__serviceLocations(chc)
        for other_id, other in self.__provisioning_sessions.items():
            if other_id != provisioning_session_id and 'chc' in other:
                shared = mine & self.__serviceLocations(other['chc'])
                if shared:
                    name, path = sorted(shared)[0]
                    raise Context.ConflictError('The distribution baseURL path %s of the host name %s is already served for the Content Hosting Configuration %s' % (path, name, other_id))
        # Update configuration
        chc_hash = self.__hashOpenAPIObject(chc)
        old_chc_hash = None
        if provisioning_session_id in self.__provisioning_sessions:
            old_chc_hash = self.__provisioning_sessions[provisioning_session_id]['chc_hash']
        self.__app_log.debug("CHC passed verification, checking for update: force=%r, new hash=%r, old hash=%r", force, chc_hash, old_chc_hash)
        if force or old_chc_hash is None or chc_hash != old_chc_hash:
            # an update keeps the (de)activated state
            active = self.__provisioning_sessions[provisioning_session_id].get('active', True) if provisioning_session_id in self.__provisioning_sessions else True
            self.__provisioning_sessions[provisioning_session_id] = {'chc': chc, 'chc_hash': chc_hash, 'active': active}
            return True
        return False

    @staticmethod
    def __serviceLocations(chc):
        '''The (host name, path) pairs at which the distributions of a Content Hosting Configuration are served: the canonical domain name and the domain name
        alias with the path of the baseURL, with a leading and a trailing forward slash as the web proxy matches it. A distribution of mode PUSH has none.'''
        locations = set()
        for distrib in chc.distribution_configurations:
            if distrib.mode == 'PUSH':
                continue
            # the web proxy matches a location against the decoded request path, so "/m4d/a%7Eb/" and "/m4d/a~b/" are one location
            path = unquote(urlparse(str(distrib.base_url)).path or '/')
            path = ('' if path.startswith('/') else '/') + path + ('' if path.endswith('/') else '/')
            for name in (distrib.canonical_domain_name, distrib.domain_name_alias):
                if name is not None:
                    locations.add((name.lower(), path))
        return locations

    # a host name (also "*.example.com") without an empty label ("a..b": the web proxy refuses it as a server name), and a URL path without characters that mean
    # something in a web proxy configuration
    __HOSTNAME = re.compile(r'^(?!.*\.\.)(\*\.)?[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$')
    __URL_PATH = re.compile(r"^[A-Za-z0-9._~/:@%+=,-]*$")
    # the path of a distribution baseURL once decoded (the web proxy matches it as the prefix of a location, which is written without quotation marks)
    __DECODED_URL_PATH = re.compile(r"^[A-Za-z0-9._~/:@+=,-]*$")
    # the path of the ingest baseURL is written between quotation marks like its query: the characters of the query of RFC 3986 clause 3.4 are accepted ("$" and ";" are not)
    __INGEST_PATH = re.compile(r"^[A-Za-z0-9._~/:@%+=,!&'()*-]*$")
    # RFC 3986 clause 3.4: query = *( pchar / "/" / "?" ), without "$" and ";" (sub-delims) that mean something in the proxy configuration
    __URL_QUERY = re.compile(r"(?:[A-Za-z0-9._~!&'()*+,=:@/?-]|%[0-9A-Fa-f]{2})*")

    @classmethod
    def isProxySafeQuery(cls, query: str) -> bool:
        '''A URL query that can be written between quotation marks into the web proxy configuration'''
        return cls.__URL_QUERY.fullmatch(query) is not None

    @staticmethod
    def __regexSafe(pattern: str) -> bool:
        '''A regular expression that compiles and that can be written between quotation marks into the web proxy configuration'''
        if '"' in pattern or '\n' in pattern or '\r' in pattern or ends_in_unpaired_backslash(pattern):
            return False
        try:
            re.compile(pattern)
        except re.error:
            return False
        return True

    # the replacement of a path rewrite rule is written between quotation marks into a rewrite directive: a quotation mark or a line end ends the string,
    # and a dollar sign that is not followed by a digit from 1 to 9 names a variable (the web proxy refuses a name that does not exist, and for one that
    # does the path that is requested from the origin would depend on the request)
    __UNSAFE_REPLACEMENT = re.compile(r'["\r\n]|\$(?![1-9])')

    def __checkPathRewriteRules(self, distrib, didx):
        '''Check the path rewrite rules of a distribution configuration, which end up in rewrite directives of the web proxy configuration

        implementation choice (the specification is silent): TS 26.510.0 table 8.8.3.1-1 describes mappedPath as a replacement for the matched portion
        of the path and says nothing about references to the groups of the pattern. A reference is kept (a dollar sign and a digit from 1 to 9) and the
        other uses of the dollar sign are refused, as are the characters that cannot be written into the directive.
        '''
        for ridx, rule in enumerate(distrib.path_rewrite_rules or []):
            where = f'distributionConfigurations[{didx}].pathRewriteRules[{ridx}]'
            pattern = rule.request_path_pattern
            if pattern == '' or '"' in pattern or '\n' in pattern or '\r' in pattern or ends_in_unpaired_backslash(pattern):
                raise Context.ValueError('The requestPathPattern has to be a regular expression that is not empty, without a quotation mark or line end', where + '.requestPathPattern')
            try:
                groups = regex.compile(pattern).groups
            except regex.error:
                raise Context.ValueError('The requestPathPattern has to be a regular expression', where + '.requestPathPattern')
            if self.__UNSAFE_REPLACEMENT.search(rule.mapped_path):
                raise Context.ValueError('The mappedPath has no quotation mark or line end, and a dollar sign only as a reference to a group of the pattern ($1 to $9)', where + '.mappedPath')
            # implementation choice (the specification is silent: TS 26.510 table 8.8.3.1-1 names the regular expression, and says nothing about one that the
            # AS cannot apply): the web proxy reads the expression with the library that it was built with, and a pattern that it cannot compile is refused
            # here, with the same status as any other value that cannot be applied, and not found out when the web proxy keeps its old configuration
            proxy = self.webProxy()
            refusal = proxy.refusedRewriteRule(pattern, rule.mapped_path) if proxy is not None and hasattr(proxy, 'refusedRewriteRule') else None
            if refusal is not None:
                raise Context.ValueError('The requestPathPattern is a regular expression that the web proxy cannot compile: %s' % refusal, where + '.requestPathPattern')
            # $1 is the first group of the pattern as it is written (the groups that the AS adds to the rule come after the ones of the pattern, or in front of
            # them for a pattern that does not start with ^, see OpenRestyLocationConfig.addRewriteRule): a number above the groups of the pattern would name one of
            # the groups of the AS, and the group in front moves the ninth group of a pattern that does not start with ^ out of what the web proxy can name
            # (implementation choice, the specification names no reference to a group)
            for reference in (int(number) for number in re.findall(r'\$([1-9])', rule.mapped_path)):
                if reference > groups:
                    raise Context.ValueError('The mappedPath refers to the group $%d, which the requestPathPattern does not have' % reference, where + '.mappedPath')
                if reference == 9 and not all(alternative.startswith('^') for alternative in top_level_alternatives(pattern)):
                    raise Context.ValueError('The mappedPath cannot refer to the group $9 of a requestPathPattern that does not start with ^', where + '.mappedPath')

    # the characters of the path of a push ingest baseURL once decoded (it is written between quotation marks into the web proxy configuration)
    __PUSH_PATH = re.compile(r"^[A-Za-z0-9._~/:@+=,!&()*'-]*$")

    def __checkPushIngest(self, chc):
        '''Check the ingest baseURL of a push ingest (TS 26.512 V19.3.0 clause 8.3): the URL at which this AS receives the objects

        Raises Context.ValueError (400) if it cannot name an endpoint and Context.ConfigError (500) for what the text leaves this AS no way to realise.
        '''
        if chc.ingest_configuration.base_url is None:
            # clause 8.3: the 5GMSd AF sets the ingest baseURL
            raise Context.ValueError('The ingest baseURL of a push ingest has to be set by the 5GMSd AF', 'ingestConfiguration.baseURL')
        base = urlparse(str(chc.ingest_configuration.base_url))
        if base.query or '?' in str(chc.ingest_configuration.base_url):
            raise Context.ConfigError('This 5GMS AS cannot realise a push ingest baseURL with a query')
        if base.scheme != 'http':
            # TS 26.512 clause 6.2.1.2 needs TLS, but no text says which Server Certificate the AS presents for the host name of an ingest baseURL
            raise Context.ConfigError('This 5GMS AS can only realise a push ingest baseURL that uses http: no text names the Server Certificate for the ingest host')
        path = unquote(base.path or '/')
        if self.__PUSH_PATH.match(path) is None or not path.startswith('/') or any(seg in ('.', '..') for seg in path.split('/')) or '//' in path:
            raise Context.ValueError('The path of a push ingest baseURL has to be made of plain segments (no empty, dot or dot-dot segment)', 'ingestConfiguration.baseURL')

    def __checkPushDistribution(self, chc, distrib, didx):
        '''Check a distribution configuration of mode PUSH: this AS pushes the content to the downstream AS whose ingest baseURL is its baseURL

        TS 26.510 V19.2.0 table 8.8.3.1-1 and clause 5.2.8.2: the upstream configuration ingests by push, and a distribution that pushes has no
        canonicalDomainName, domainNameAlias or entryPoint. Raises Context.ValueError (400) or Context.ConfigError (500).
        '''
        if not self.isPushIngest(chc):
            raise Context.ValueError('A distribution of mode PUSH needs an ingest configuration of mode PUSH', f'distributionConfigurations[{didx}].mode')
        for name, value in (('canonicalDomainName', distrib.canonical_domain_name), ('domainNameAlias', distrib.domain_name_alias), ('entryPoint', distrib.entry_point)):
            if value is not None:
                raise Context.ValueError('A distribution of mode PUSH has no %s' % name, f'distributionConfigurations[{didx}].{name}')
        base = urlparse(str(distrib.base_url))
        path = unquote(base.path or '/')
        if base.query or base.fragment or not base.hostname or self.__HOSTNAME.match(base.hostname) is None or self.__PUSH_PATH.match(path) is None \
                or any(seg in ('.', '..') for seg in path.split('/')):
            raise Context.ValueError('The baseURL of a distribution of mode PUSH has to be the ingest baseURL of the downstream AS: an http or https URL with a plain host name and path and no query', f'distributionConfigurations[{didx}].baseURL')
        if base.scheme not in ('http', 'https'):
            raise Context.ValueError('The baseURL of a distribution of mode PUSH has to be an http or https URL', f'distributionConfigurations[{didx}].baseURL')

    @classmethod
    def isPushIngest(cls, chc) -> bool:
        '''Whether the Content Hosting Configuration ingests by the DASH-IF push protocol (clause 8.3)'''
        return chc.ingest_configuration.mode == 'PUSH' and chc.ingest_configuration.protocol in INGEST_PUSH_PROTOCOLS

    def __checkProxySafeValues(self, chc):
        '''Check the values of a ContentHostingConfiguration that are written into the web proxy configuration

        A quotation mark, a semicolon, a brace, a dollar sign, a space or a line end in them would let the sender change
        the structure of the configuration. Raises Context.ValueError (reported as 400).
        '''
        base = urlparse(str(chc.ingest_configuration.base_url)) if chc.ingest_configuration.base_url is not None else None
        if base is None or base.scheme not in ('http', 'https') or not base.hostname or self.__HOSTNAME.match(base.hostname) is None \
                or self.__INGEST_PATH.match(base.path or '') is None or any(p is not None and p != '' and not self.__INGEST_PATH.match(p) for p in (base.params,)) \
                or base.fragment or re.search(r'[\x00-\x20\x7f#]', str(chc.ingest_configuration.base_url)) \
                or not self.isProxySafeQuery(str(chc.ingest_configuration.base_url).partition('?')[2]):
            # TS 26.510 V19.2.0 clause 8.8.3.1: an AbsoluteUrl (RFC 3986 clause 4.3 absolute-URI) has an optional query and no fragment
            raise Context.ValueError('The ingest baseURL has to be an http or https URL with a plain host name and path and a query of unreserved, percent-encoded or sub-delimiter characters (no $ or ;)', 'ingestConfiguration.baseURL')
        for didx, distrib in enumerate(chc.distribution_configurations):
            self.__checkPathRewriteRules(distrib, didx)
            if distrib.mode == 'PUSH':
                # no service location: checked by __checkPushDistribution
                continue
            if distrib.canonical_domain_name is None or self.__HOSTNAME.match(distrib.canonical_domain_name) is None:
                raise Context.ValueError('The canonicalDomainName has to be a host name', f'distributionConfigurations[{didx}].canonicalDomainName')
            if distrib.domain_name_alias is not None and self.__HOSTNAME.match(distrib.domain_name_alias) is None:
                raise Context.ValueError('The domainNameAlias has to be a host name', f'distributionConfigurations[{didx}].domainNameAlias')
            dpath = urlparse(str(distrib.base_url)).path
            if self.__URL_PATH.match(dpath or '') is None:
                raise Context.ValueError('The path of the baseURL has no characters that a web proxy configuration could take for syntax', f'distributionConfigurations[{didx}].baseURL')
            # the web proxy matches the decoded request path, so the path of the baseURL is the location once its percent-encoded characters are decoded (as the
            # path of a push ingest baseURL and of an egest baseURL are): the decoded path is what is checked, for the characters that a configuration could
            # take for syntax (a percent sign that is left is one too) and below for the segments. Implementation choice (the specification is silent): a
            # decoded path with such a character is refused.
            decoded = unquote(dpath or '')
            if self.__DECODED_URL_PATH.match(decoded) is None:
                raise Context.ValueError('The path of the baseURL has no characters that a web proxy configuration could take for syntax, once its percent-encoded characters are decoded', f'distributionConfigurations[{didx}].baseURL')
            # the path is the prefix of a location, which the web proxy matches against the request path after merging the repeated slashes: a location with
            # an empty segment is reached by no request (the type of the baseURL resolves the dot segments, so they only arrive here from a value that it did not
            # parse, or as an encoded slash). Implementation choice (the specification is silent): the path of a baseURL that names a location no request can
            # reach is refused.
            if '//' in decoded or any(segment in ('.', '..') for segment in decoded.split('/')):
                raise Context.ValueError('The path of the baseURL has to be made of plain segments (no empty, dot or dot-dot segment)', f'distributionConfigurations[{didx}].baseURL')
            for cidx, cache in enumerate(distrib.caching_configurations or []):
                if not self.__regexSafe(cache.url_pattern_filter):
                    raise Context.ValueError('The urlPatternFilter has to be a regular expression without a quotation mark or line end', f'distributionConfigurations[{didx}].cachingConfigurations[{cidx}].urlPatternFilter')
            sig = distrib.url_signature
            if sig is not None:
                # TS 26.510 V19.2.0 table 8.8.3.1-1: urlSignature
                if not self.__regexSafe(sig.url_pattern):
                    raise Context.ValueError('The urlPattern has to be a regular expression without a quotation mark or line end', f'distributionConfigurations[{didx}].urlSignature.urlPattern')
                if not 6 <= len(sig.passphrase) <= 50:
                    raise Context.ValueError('The passphrase has between 6 and 50 characters', f'distributionConfigurations[{didx}].urlSignature.passphrase')
                if sig.use_ip_address and not sig.ip_address_name:
                    raise Context.ValueError('ipAddressName is needed when useIPAddress is true', f'distributionConfigurations[{didx}].urlSignature.ipAddressName')
                for attribute, name in (('tokenName', sig.token_name), ('passphraseName', sig.passphrase_name), ('tokenExpiryName', sig.token_expiry_name), ('ipAddressName', sig.ip_address_name)):
                    if name is not None and re.match(r'^[A-Za-z0-9_.~-]+$', name) is None:
                        raise Context.ValueError('A parameter name has only unreserved URL characters', f'distributionConfigurations[{didx}].urlSignature.{attribute}')
            if distrib.geo_fencing is not None:
                # TS 26.512 V19.3.0 clause 7.6.4.6: the zone of a UE is known to the AS only through the operator's tables of address ranges: of the
                # countries (option geo_ranges_file) for the locator type ISO 3166, of the tracking areas (option geo_tracking_areas_file) for the
                # locator type tracking area code; implementation choice (the specification is silent how the AS learns the zone of a UE)
                # any other locator type cannot be evaluated: the configuration is refused at M3 (400) and not kept to be ignored, which would open the
                # content to every UE
                locator_type = distrib.geo_fencing.locator_type
                if locator_type == GEO_LOCATOR_ISO3166:
                    if not self.getConfigVar('5gms_as', 'geo_ranges_file', ''):
                        raise Context.ValueError('Geofencing needs the AS option geo_ranges_file (the address ranges of the countries)', f'distributionConfigurations[{didx}].geoFencing')
                elif locator_type == GEO_LOCATOR_TRACKING_AREA_CODE:
                    if not self.getConfigVar('5gms_as', 'geo_tracking_areas_file', ''):
                        raise Context.ValueError('Geofencing by tracking area code needs the AS option geo_tracking_areas_file (the address ranges of the tracking areas)', f'distributionConfigurations[{didx}].geoFencing')
                    for locator in distrib.geo_fencing.locators:
                        if not is_tracking_area_fqdn(locator):
                            raise Context.ValueError('A locator of the type tracking area code is the FQDN of a Tracking Area Identity, tac-lb<TAC-low-byte>.tac-hb<TAC-high-byte>.tac.epc.mnc<MNC>.mcc<MCC>.3gppnetwork.org, of a TAC that is not reserved', f'distributionConfigurations[{didx}].geoFencing.locators')
                else:
                    raise Context.ValueError('Only the locator types urn:3gpp:media-delivery:locator-type:iso3166 and urn:3gpp:media-delivery:locator-type:trackingAreaCode are supported', f'distributionConfigurations[{didx}].geoFencing.locatorType')

    def __addContentPublishingConfiguration(self, resource_id: str, cpc: ContentPublishingConfiguration, force: bool = True):
        '''Load a content publishing configuration

        Loads and replaces a ContentPublishingConfiguration if it is different from the previously loaded one. If _force_ is True, replace anyway.
        Returns True if the configuration was loaded, False if there was no change.
        '''
        if cpc is None:
            raise Context.ValueError('ContentPublishingConfiguration not given', '.')
        self.__checkContentPublishingConfiguration(cpc)
        cpc_hash = self.__hashOpenAPIObject(cpc)
        old_hash = self.__publishing[resource_id]['cpc_hash'] if resource_id in self.__publishing else None
        if force or old_hash is None or cpc_hash != old_hash:
            # an update keeps the (de)activated state
            active = self.__publishing[resource_id].get('active', True) if resource_id in self.__publishing else True
            self.__publishing[resource_id] = {'cpc': cpc, 'cpc_hash': cpc_hash, 'active': active}
            return True
        return False

    def publishingProcessing(self, cpc):
        '''The processing that the Content Preparation Templates of the contribution configurations of a Content Publishing Configuration describe, None if there is none

        TS 26.512 clauses 8.5 and 8.6 ask for the processing of the contributed media segments according to the Content Preparation Template(s) of the
        Content Publishing Configuration, if any, before they are made available at M2u or M10u. implementation choice (the specification is silent): the media segments of all contributions are kept in one store and published below one egest
        baseURL, so the templates of the contribution configurations are applied together, each template once, in the order of the contribution configurations
        (the replacements one after the other; the first licenseUrl is the one that is embedded), to the manifests that the egest publishes (see contentprocessing.py).
        '''
        merged = None
        seen = set()
        for contribution, _ in self.publishingContributions(cpc):
            template_id = contribution.content_preparation_template_id
            if template_id is None or template_id in seen:
                continue
            seen.add(template_id)
            processing = self.contentProcessing(template_id)
            if processing is None:
                continue
            merged = merged if merged is not None else {'replacements': []}
            merged['replacements'] = merged['replacements'] + processing['replacements']
            if 'licenseUrl' in processing and 'licenseUrl' not in merged:
                merged['licenseUrl'] = processing['licenseUrl']
        return merged

    @classmethod
    def publishingContributions(cls, cpc):
        '''The contribution configurations of a Content Publishing Configuration with their mode (default PUSH, TS 26.510 V19.2.0 table 8.9.3.1-1) as pairs'''
        return [(c, c.mode if c.mode is not None else 'PUSH') for c in cpc.contribution_configurations]

    def __checkContentPublishingConfiguration(self, cpc):
        '''Check a Content Publishing Configuration (TS 26.510 V19.2.0 clause 8.9.3.1, TS 26.512 V19.3.0 clauses 8.5, 8.6 and 10.4.2)

        Raises Context.ValueError (400) for what cannot be a Content Publishing Configuration or refers to a resource that is not there, then
        Context.ConfigError (500) for an acceptable one that this AS cannot realise.
        '''
        egest = cpc.egest_configuration
        contributions = self.publishingContributions(cpc)
        seen = set()
        for idx, (contribution, mode) in enumerate(contributions):
            base = f'contributionConfigurations[{idx}]'
            if contribution.contribution_id in seen:
                raise Context.ValueError('The contributionId is not unique in the Content Publishing Configuration', base + '.contributionId')
            seen.add(contribution.contribution_id)
            if mode not in ('PUSH', 'PULL'):
                raise Context.ValueError('The mode is PUSH or PULL', base + '.mode')
            url = urlparse(str(contribution.base_url))
            if url.scheme not in ('http', 'https') or not url.hostname or self.__HOSTNAME.match(url.hostname) is None or url.fragment:
                raise Context.ValueError('The baseURL has to be an http or https URL with a plain host name', base + '.baseURL')
            path = unquote(url.path or '/')
            if self.__PUSH_PATH.match(path) is None or any(seg in ('.', '..') for seg in path.split('/')) or '//' in path or url.query:
                raise Context.ValueError('The path of the baseURL has to be made of plain segments and the baseURL has no query', base + '.baseURL')
            if mode == 'PUSH':
                # table 8.9.3.1-1: assigned by the Media AF, and the 5GMSu AF populates it (clause 4.5.5.1)
                if contribution.canonical_domain_name is None or self.__HOSTNAME.match(contribution.canonical_domain_name) is None:
                    raise Context.ValueError('The canonicalDomainName of a contribution by push has to be a host name', base + '.canonicalDomainName')
                if contribution.domain_name_alias is not None and self.__HOSTNAME.match(contribution.domain_name_alias) is None:
                    raise Context.ValueError('The domainNameAlias has to be a host name', base + '.domainNameAlias')
            else:
                for name, value in (('canonicalDomainName', contribution.canonical_domain_name), ('domainNameAlias', contribution.domain_name_alias)):
                    if value is not None:
                        raise Context.ValueError('A contribution by pull has no %s: the AS is the pulling client' % name, base + '.' + name)
            for point, where in ((contribution.entry_point, base + '.entryPoint'), (egest.entry_point, 'egestConfiguration.entryPoint')):
                self.__checkRelativeEntryPoint(point, where)
            # TS 26.512 clause 4.5.5.3: a reference to a resource that is not there fails the operation with 400
            if contribution.certificate_id is not None and not self.haveCertificate(contribution.certificate_id):
                raise Context.ValueError('Certificate ID %s not found in certificates map' % contribution.certificate_id, base + '.certificateId')
            if contribution.content_preparation_template_id is not None and not self.contentPreparationTemplates().have(contribution.content_preparation_template_id):
                raise Context.ValueError('Content Preparation Template %s not found' % contribution.content_preparation_template_id, base + '.contentPreparationTemplateId')
        if egest.mode not in ('PUSH', 'PULL'):
            raise Context.ValueError('The mode is PUSH or PULL', 'egestConfiguration.mode')
        if egest.base_url is None:
            raise Context.ValueError('The baseURL of the egest is nominated by the Media Application Provider (push) or by the Media AF (pull)', 'egestConfiguration.baseURL')
        egest_url = urlparse(str(egest.base_url))
        egest_path = unquote(egest_url.path or '/')
        if egest_url.scheme not in ('http', 'https') or not egest_url.hostname or self.__HOSTNAME.match(egest_url.hostname) is None or egest_url.query or egest_url.fragment \
                or self.__PUSH_PATH.match(egest_path) is None or any(seg in ('.', '..') for seg in egest_path.split('/')):
            raise Context.ValueError('The baseURL has to be an http or https URL with a plain host name and path and no query', 'egestConfiguration.baseURL')
        if egest.mode == 'PUSH' and egest.caching_configurations is not None:
            # table 8.9.3.1-1: applicable only for pull-based content egest
            raise Context.ValueError('The cachingConfigurations are for pull-based content egest only', 'egestConfiguration.cachingConfigurations')
        for cidx, cache in enumerate(egest.caching_configurations or []):
            if not self.__regexSafe(cache.url_pattern_filter):
                raise Context.ValueError('The urlPatternFilter has to be a regular expression without a quotation mark or line end', f'egestConfiguration.cachingConfigurations[{cidx}].urlPatternFilter')
        # what is acceptable but not realised by this AS
        pulling = [contribution for contribution, mode in contributions if mode == 'PULL']
        for contribution, mode in contributions:
            if contribution.edge_resources_configuration_id is not None and not self.edgeEnabled():
                raise Context.ConfigError('This 5GMS AS is not edge-enabled (the section 5gms_as.edge names no EES): it cannot realise a contribution configuration as EAS instances (edgeResourcesConfigurationId)')
            if contribution.entry_point is not None and contribution.entry_point.protocol not in (None, CONTRIBUTION_PROTOCOL):
                raise Context.ConfigError('This 5GMS AS can only receive contributions by the DASH-IF push protocol %s' % CONTRIBUTION_PROTOCOL)
            if mode == 'PUSH' and urlparse(str(contribution.base_url)).scheme == 'https' and contribution.certificate_id is None:
                raise Context.ConfigError('This 5GMS AS can only realise a contribution baseURL that uses https with a certificateId')
        if egest.mode == 'PULL':
            if egest.protocol not in EGEST_PULL_PROTOCOLS + (EGEST_LOW_LATENCY_PULL_PROTOCOL,):
                raise Context.ConfigError('This 5GMS AS can only egest content by an HTTP pull protocol (%s) or by the DASH-IF push protocol' % ', '.join(EGEST_PULL_PROTOCOLS))
            if egest_url.scheme != 'http':
                raise Context.ConfigError('This 5GMS AS can only realise an egest baseURL that uses http: no text names the Server Certificate for the egest host')
            if pulling and (len(pulling) != len(contributions) or len(pulling) > 1):
                raise Context.ConfigError('This 5GMS AS can only realise one contribution by pull, and not together with contributions by push')
            if egest.protocol == EGEST_LOW_LATENCY_PULL_PROTOCOL and not pulling:
                raise Context.ConfigError('This 5GMS AS can only egest by the low-latency pull protocol the content that it pulls from a downstream AS: a contributed object is available when it is complete')
        else:
            if egest.protocol == INGEST_PUSH_INTERFACE_2:
                raise Context.ConfigError('This 5GMS AS cannot egest content by interface 2 of the DASH-IF push protocol: it produces no DASH presentation manifest')
            if egest.protocol != INGEST_PUSH_INTERFACE_1:
                raise Context.ConfigError('This 5GMS AS can only egest content by an HTTP pull protocol or by interface 1 of the DASH-IF push protocol')
            if pulling:
                raise Context.ConfigError('This 5GMS AS can only realise a contribution by pull for egest by pull')
            if egest_url.scheme != 'http':
                raise Context.ConfigError('This 5GMS AS can only push to an egest baseURL that uses http')

    def __checkRelativeEntryPoint(self, point, where):
        '''The Media Entry Point of a contribution or egest configuration (TS 26.510 V19.2.0 table 8.9.3.1-1)'''
        if point is None:
            return
        path = point.relative_path
        # a relative path has no scheme and no leading forward slash, and it stays below the base URL
        if path.startswith('/') or self.__URL_PATH.match(path) is None or any(seg in ('.', '..') for seg in path.split('/')) or path == '' or path.endswith('/'):
            raise Context.ValueError('The relativePath has to be a path of plain segments, without a scheme or a leading forward slash, to a document', where + '.relativePath')

    def __delContentHostingConfiguration(self, provisioning_session_id: str, record: bool = True):
        '''Delete a ContentHostingConfiguration

        Deletes the ContentHostingConfiguration for the given provisioning
        session. The identifier is recorded as destroyed first and the configuration is taken out after it, so that a record that cannot be written leaves the
        configuration in place and not recorded (implementation choice, the specification is silent about a configuration that cannot be destroyed).
        '''
        if provisioning_session_id not in self.__provisioning_sessions:
            return False
        if record:
            already = provisioning_session_id in self.__destroyed_content_hosting_configurations
            self.__destroyed_content_hosting_configurations.add(provisioning_session_id)
            try:
                self.__saveDestroyedIdentifiers()
            except OSError:
                if not already:
                    self.__destroyed_content_hosting_configurations.discard(provisioning_session_id)
                    try:
                        self.__saveDestroyedIdentifiers()
                    except OSError:
                        pass
                raise
        # Since the CHC is the only thing we store here, just delete the whole
        # entry.
        del self.__provisioning_sessions[provisioning_session_id]
        return True

    def __destroyedIdentifiersFile(self):
        '''The file that keeps the identifiers of destroyed resources: the option destroyed_resources_file of the section
        5gms_as, by default destroyed-resources.json next to the certificates cache directory'''
        try:
            name = self.__config.get('5gms_as', 'destroyed_resources_file')
        except Exception:
            name = None
        if not name:
            name = os.path.join(os.path.dirname(self.certificatesCacheDir().rstrip(os.sep)), 'destroyed-resources.json')
        return name

    def __loadDestroyedIdentifiers(self):
        '''Read the identifiers of destroyed resources. TS 26.512 V19.3.0 clause 4.5.4.6: "Any subsequent attempt to recreate a
        Content Hosting Configuration resource with the same resource identifier shall fail", also after a restart.'''
        name = self.__destroyedIdentifiersFile()
        try:
            with open(name, 'r', encoding='utf-8') as fh:
                data = json.load(fh)
            self.__destroyed_content_hosting_configurations = set(str(i) for i in data.get('contentHostingConfigurations', []))
            self.__destroyed_content_publishing_configurations = set(str(i) for i in data.get('contentPublishingConfigurations', []))
            self.__destroyed_certificates = set(str(i) for i in data.get('certificates', []))
        except FileNotFoundError:
            pass
        except (ValueError, OSError, AttributeError) as err:
            # an unreadable file must not hide that resources were destroyed: refuse to start on it
            raise Context.ConfigError('The file of destroyed resources %s cannot be read: %s' % (name, err))

    def __saveDestroyedIdentifiers(self):
        name = self.__destroyedIdentifiersFile()
        data = {'contentHostingConfigurations': sorted(self.__destroyed_content_hosting_configurations),
                'contentPublishingConfigurations': sorted(self.__destroyed_content_publishing_configurations),
                'certificates': sorted(self.__destroyed_certificates)}
        directory = os.path.dirname(name) or '.'
        os.makedirs(directory, mode=0o755, exist_ok=True)
        tmp = name + '.tmp'
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump(data, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, name)

    def __loadConfiguration(self, force=False):
        '''Load application configuration

        Loads and replaces the application configuration if it is different
        from the previously loaded configuration. If _force_ is True, replace
        anyway.

        Returns True if the configuration was loaded, False if there was no
                change.
        '''
        config_filename = self.__configFilename()
        config = configparser.ConfigParser()
        config.read_string(DEFAULT_CONFIG)
        if config_filename is not None:
            config.read(config_filename)
        # ensure configured directories exist
        for directory in [
            config.get('5gms_as', 'cache_dir'),
            config.get('5gms_as', 'certificates_cache'),
            os.path.dirname(config.get('5gms_as', 'access_log')),
            os.path.dirname(config.get('5gms_as', 'error_log')),
            os.path.dirname(config.get('5gms_as', 'pid_path')),
            ]:
            if directory is not None and len(directory) > 0 and not os.path.isdir(directory):
                old_umask = os.umask(0)
                try:
                    os.makedirs(directory, mode=0o755)
                finally:
                    os.umask(old_umask)
        # get logging level from the configuration file
        logging_levels = {
                'debug': logging.DEBUG,
                'info': logging.INFO,
                'warn': logging.WARNING,
                'error': logging.ERROR,
                'fatal': logging.FATAL,
                }
        log_level = config.get('5gms_as', 'log_level')
        if log_level in logging_levels:
            log_level = logging_levels[log_level]
        else:
            log_level = logging.INFO
        self.__log_level = log_level
        # new config loaded, remember it
        chash = self.__hashConfigParser(config)
        if force or chash != self.__config_hash:
            self.__config = config
            self.__config_hash = chash
            return True
        return False

    def __addCertificate(self, cert_id: str, cert_contents: str, force=False):
        '''
        Add a certificate to the cache
        '''
        cache_filename = os.path.join(self.certificatesCacheDir(), encode_resource_id(cert_id))
        if os.path.exists(cache_filename) and not force:
            # newline='' keeps the line ends as stored: a bundle with CRLF is identical to itself (TS 26.512 V19.3.0 clause 4.5.2.5, 204)
            with open(cache_filename, 'r', newline='') as cert_in:
                existing_cert = cert_in.read()
            if existing_cert == cert_contents:
                return False
        # the bundle holds the private key (TS 26.512 V19.3.0 clause 4.5.2.3; TS 26.510 V19.2.0 clause 5.2.4.1: the private key is not to be revealed):
        # only the owner can read the file, whatever the umask is (the web proxy reads it as the same user)
        # implementation choice (the specification is silent): it is written to a file of its own in the same directory and renamed, so that a write that
        # fails (a disk that is full) leaves the bundle that is in use as it was, and not cut short for the next reload of the web proxy; the name of the
        # file starts with a dot, which is the name of no resource identifier (encode_resource_id)
        tmp_filename = os.path.join(os.path.dirname(cache_filename), '.tmp-' + os.path.basename(cache_filename))
        fd = os.open(tmp_filename, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, 'w', newline='') as cert_out:
                os.fchmod(cert_out.fileno(), 0o600)
                cert_out.write(cert_contents)
            os.replace(tmp_filename, cache_filename)
        except BaseException:
            try:
                os.unlink(tmp_filename)
            except OSError:
                pass
            raise
        self.__certificates[cert_id] = cache_filename
        return True

    def __delCertificate(self, certificate_id: str):
        if certificate_id not in self.__certificates:
            raise Context.ConfigError("No such certificate")
        if self.__certificateInUse(certificate_id):
            raise Context.ConfigError("Certificate still in use by a ContentHostingConfiguration or a ContentPublishingConfiguration, refusing to delete")
        # TS 26.512 clause 4.5.2.6: the identifier of a destroyed Server Certificate cannot be used again, also after a restart. The record is
        # written first and the file removed after it, so that a record that cannot be written or a file that cannot be removed leaves the certificate in
        # place and not recorded (implementation choice, the specification is silent about a certificate that cannot be destroyed)
        already = certificate_id in self.__destroyed_certificates
        self.__destroyed_certificates.add(certificate_id)
        try:
            self.__saveDestroyedIdentifiers()
            os.remove(self.__certificates[certificate_id])
        except OSError:
            if not already:
                self.__destroyed_certificates.discard(certificate_id)
                try:
                    self.__saveDestroyedIdentifiers()
                except OSError:
                    pass
            raise
        del self.__certificates[certificate_id]
        return True

    def __loadCachedCertificates(self, force: bool = False):
        certs = {}
        if os.path.isdir(self.certificatesCacheDir()):
            for de in os.scandir(self.certificatesCacheDir()):
                # a name that starts with a dot is the name of no identifier: a file of a write that was stopped (see __addCertificate)
                if de.is_file() and not de.name.startswith('.'):
                    certs[decode_resource_id(de.name)] = de.path
        if force or certs != self.__certificates:
            self.__certificates = certs
            return True
        return False

    def __reassessContentHostingConfigurations(self):
        for provisioning_session_id,provisioning_session in self.__provisioning_sessions.items():
            if 'chc' in provisioning_session:
                chc = provisioning_session['chc']
                for dc in chc.distribution_configurations:
                    if dc.certificate_id is not None and not self.haveCertificate(dc.certificate_id):
                        raise Context.ConfigError("Certificate %s not present"%(dc.certificate_id))
        for resource_id, entry in self.__publishing.items():
            for contribution in entry['cpc'].contribution_configurations:
                if contribution.certificate_id is not None and not self.haveCertificate(contribution.certificate_id):
                    raise Context.ConfigError("Certificate %s not present"%(contribution.certificate_id))
        return True

    def __certificateInUse(self, certificate_id: str):
        for provisioning_session in self.__provisioning_sessions.values():
            if 'chc' not in provisioning_session:
                continue
            for dc in provisioning_session['chc'].distribution_configurations:
                if dc.certificate_id is not None and dc.certificate_id == certificate_id:
                    return True
        for entry in self.__publishing.values():
            if any(c.certificate_id == certificate_id for c in entry['cpc'].contribution_configurations):
                return True
        return False

    def __configFilename(self):
        '''Get the configured application configuration filename

        Returns the configuration file given on the command line or finds
        a suitable file in the file system.

        Returns the filename or None if no configuration file is found.
        '''
        if self.__config_filename is not None:
            return self.__config_filename
        return self.__find_config_file()

    def __debug(self, *args, **kwargs):
        '''Log a debug message
        '''
        if self.__app_log is not None:
            self.__app_log.debug(*args, **kwargs)

    @staticmethod
    def __join_paths(base, relpath):
        # Already absolute so return it
        if relpath[0] == os.path.sep:
            return relpath
        # Remove basename from base path if present
        if base[-1] != os.path.sep:
            base = os.path.dirname(base)
        # Return absolute path for base + relpath
        return os.path.realpath(os.path.join(base, relpath))

    @staticmethod
    def __hashOpenAPIObject(obj):
        '''Create a consistent hash for an OpenAPI object'''
        # Just return the hash of the JSON serialization, use sort_keys=True for
        # consistency
        if getattr(obj, "model_dump", None) is not None:
            # pydantic v2 version
            jsonstr = json.dumps(obj.model_dump(), sort_keys=True)
        else:
            # pydantic v1 version
            jsonstr = obj.json(sort_keys=True)
        return hash(jsonstr)

    @staticmethod
    def __hashConfigParser(config):
        '''Create a hash for a ConfigParser object'''
        sio = io.StringIO()
        config.write(sio)
        sio.seek(0)
        return hash(sio.read())
