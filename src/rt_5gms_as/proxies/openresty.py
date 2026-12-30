#!/usr/bin/python3
#
# 5G-MAG Reference Tools: 5GMS Application Server
# ===============================================
#
# File: proxies/openresty.py
# License: 5G-MAG Public License (v1.0)
# Author: David Waring
# Copyright: (C) 2022-2024 British Broadcasting Corporation
#
# For full license terms please see the LICENSE file distributed with this
# program. If this file is missing then the license can be retrieved from
# https://drive.google.com/file/d/1cinCiA778IErENZ3JN52VFW-1ffHpx7Z/view
#
# This is the 5G-MAG Reference Tools 5GMS AS nginx web proxy handling module.
#
# This provides the OpenRestyWebProxy class and registers it with the proxy_factory.
#
'''
nginx WebProxyInterface module

This module implements the WebProxyInterface class for the nginx web server and
reverse proxy.
'''

import aiofiles
import asyncio
import json
import datetime
import hashlib
import importlib.resources
import logging
import os
import grp
import os.path
import pwd
import regex
import shutil
import signal
import subprocess
import tempfile
import traceback

from typing import Dict, Optional, Tuple, List, Any, Set
from urllib.parse import urlparse, unquote

from ..proxy_factory import WebProxyInterface, WebProxyRegexTimeout, ReloadInProgress, add_web_proxy
from ..utils import find_executable_on_path, traverse_directory_tree, encode_resource_id, decode_resource_id, ends_in_unpaired_backslash, top_level_alternatives
from ..context import Context, INGEST_PULL_PROTOCOLS, INGEST_LOW_LATENCY_PULL_PROTOCOL, INGEST_PUSH_INTERFACE_1, INGEST_PUSH_INTERFACE_2, CONTRIBUTION_PROTOCOL, EGEST_LOW_LATENCY_PULL_PROTOCOL
from .. import m3d, mbs_delivery

def publishing_token(resource_id: str) -> str:
    '''The identifier of a Content Publishing Configuration as written into the configuration file and into the keys of the cache

    The identifier of a Content Hosting Configuration is written percent-encoded, so it never has a colon: this one cannot be taken for it.
    '''
    return 'cpc:' + encode_resource_id(resource_id)

def lua_json(value: Any) -> str:
    '''The JSON text of a value as a Lua long string ([==[ ... ]==]) of the configuration file, whatever the strings in the value hold

    The long string ends at the first closing brackets, so those that a value holds (a passphrase, a pattern, the text of a template) are written
    as the JSON escape of the last of them, which the decoder of the Lua block reads as the same character. The closing brackets can only be inside
    a string of the JSON text (there is no equals sign anywhere else in it), so the escape is always valid.
    '''
    return '[==[' + json.dumps(value).replace(']==]', ']==\\u005d') + ']==]'

def nginx_quoted(text: str) -> str:
    '''The regular expression for a string in quotation marks of the configuration of nginx, which reads two backslashes as one

    The pair that stands for the character \\ in a regular expression is written twice, so that the pattern reaches the web proxy as it is and not as the
    escape of the character that follows it. A backslash with another character after it (\\. \\$ \\d) is read by nginx as it is written, and is left alone.
    '''
    return regex.sub(r'\\(.)', lambda found: '\\\\\\\\' if found.group(1) == '\\' else found.group(0), text, flags=regex.DOTALL)


def nginx_quoted_replacement(text: str) -> str:
    '''The replacement of a rewrite directive for a string in quotation marks of the configuration of nginx

    nginx reads a pair of backslashes in such a string as one, and a backslash with t, r, n, a quotation mark or an apostrophe after it as the character of that escape
    (a tab, a carriage return, a line feed, the quotation mark, the apostrophe). Every backslash is written twice, so that the replacement reaches the rewrite as the
    mapped path has it.
    '''
    return text.replace('\\', '\\\\')


class OpenRestyLocationConfig(object):
    '''
    Class to hold and compare location configurations
    '''
    def __init__(self, context: Context, path_prefix: str, downstream_prefix_url: str, provisioning_session: str, downstream_query: str = '', low_latency: bool = False,
                 token: Optional[str] = None, cmcd: bool = True, client_certificate: Optional[str] = None, server_name: bool = False):
        self.__context: Context = context
        if not Context.isProxySafeQuery(downstream_query):
            raise ValueError('The query of the ingest baseURL cannot be written into the web proxy configuration')
        # the query of the ingest baseURL (without the '?'): TS 26.512 V19.3.0 clause 8.2 replaces the prefix of the request URL with the
        # baseURL, so this is not a RFC 3986 clause 5.2 reference resolution (that would drop the last path segment and the base query)
        self.downstream_query: str = downstream_query
        self.path_prefix: str = path_prefix
        self.downstream_prefix_url: str = downstream_prefix_url
        self.provisioning_session: str = provisioning_session
        # TS 26.512 V19.3.0 clauses 8.4 and 10.3: the ingest protocol is the low-latency one, so partially received segments are passed on at once
        self.low_latency: bool = low_latency
        # CMCD is what the Media Player of an M4d client sends: the location of the egest at M2u or M10u has none of it
        self.cmcd: bool = cmcd
        # the file with the certificate and key that are presented to the origin as a client certificate, and whether the host name of the origin is sent in
        # the TLS handshake (TS 26.510 V19.2.0 table 8.9.3.1-1, certificateId of a contribution configuration by pull)
        self.client_certificate: Optional[str] = client_certificate
        self.server_name: bool = server_name
        # any string can be a ResourceId (TS 26.512 V19.3.0 clause 6.4.2): the configuration file has it encoded
        self.__session_token: str = token if token is not None else encode_resource_id(provisioning_session)
        self.rewrite_rules: List[Tuple[str,str]] = []
        # TS 26.512 V19.3.0 clauses 7.6.4.2, 7.6.4.5 and 7.6.4.6 and the domain name alias of TS 26.510 table 8.8.3.1-1
        self.caching_rules: List[Dict[str, Any]] = []
        self.url_signature: Optional[Dict[str, Any]] = None
        self.geo_fencing: Optional[Dict[str, Any]] = None
        self.cors_aliases: List[str] = []
        # the processing of the manifests that the Content Preparation Template of the distribution configuration describes (contentprocessing.py)
        self.processing: Optional[Dict[str, Any]] = None
        # the only sources (networks in the CIDR form) that the location answers, None for any
        self.allowed_sources: Optional[List[str]] = None

        # Ensure prefix URLs end with a '/'
        if self.path_prefix[0] != '/':
            self.path_prefix = '/' + self.path_prefix
        if self.path_prefix[-1] != '/':
            self.path_prefix += '/'
        if self.downstream_prefix_url and self.downstream_prefix_url[-1] != '/':
            self.downstream_prefix_url += '/'

    @property
    def session_token(self) -> str:
        '''The identifier of the provisioning session as written into the configuration file'''
        return self.__session_token

    @staticmethod
    def safe_pattern(pattern: str) -> bool:
        '''A regular expression that can be written in a configuration file and that compiles'''
        if '"' in pattern or '\n' in pattern or '\r' in pattern or ends_in_unpaired_backslash(pattern):
            return False
        try:
            regex.compile(pattern)
        except regex.error:
            return False
        return True

    def addCachingRule(self, url_pattern_filter: str, no_cache: Optional[bool], max_age: Optional[int], status_codes: Optional[List[int]]) -> bool:
        if not self.safe_pattern(url_pattern_filter):
            self.__context.appLog().error("Unsafe or invalid urlPatternFilter: %s", url_pattern_filter)
            return False
        self.caching_rules.append({'pattern': url_pattern_filter, 'noCache': bool(no_cache), 'maxAge': max_age,
                                   'statusCodes': sorted(status_codes) if status_codes else None})
        return True

    def setUrlSignature(self, sig: Any) -> bool:
        if not self.safe_pattern(sig.url_pattern):
            self.__context.appLog().error("Unsafe or invalid urlSignature.urlPattern: %s", sig.url_pattern)
            return False
        self.url_signature = {'urlPattern': sig.url_pattern, 'tokenName': sig.token_name, 'passphraseName': sig.passphrase_name,
                              'passphrase': sig.passphrase, 'tokenExpiryName': sig.token_expiry_name,
                              'useIPAddress': bool(sig.use_ip_address), 'ipAddressName': sig.ip_address_name}
        return True

    def setGeoFencing(self, geo: Any) -> None:
        self.geo_fencing = {'locatorType': geo.locator_type, 'locators': list(geo.locators)}

    def addCorsAlias(self, alias: str) -> None:
        if alias not in self.cors_aliases:
            self.cors_aliases.append(alias)

    def addRewriteRule(self, request_path_pattern: str, mapped_path: str) -> bool:
        (regex, replace) = self.__transform_rewrite_rules(request_path_pattern,mapped_path)
        if regex is None:
            self.__context.appLog().error("Unsafe or invalid rewrite rule: %s => %s", request_path_pattern, mapped_path)
            return False
        self.rewrite_rules += [(regex, replace)]
        return True

    def __eq__(self, other: "OpenRestyLocationConfig") -> bool:
        if self.path_prefix != other.path_prefix:
            return False
        if self.provisioning_session != other.provisioning_session or self.low_latency != other.low_latency:
            return False
        if self.cmcd != other.cmcd or self.client_certificate != other.client_certificate or self.server_name != other.server_name:
            return False
        if self.processing != other.processing or self.allowed_sources != other.allowed_sources:
            return False
        if self.downstream_prefix_url != other.downstream_prefix_url or self.downstream_query != other.downstream_query:
            return False
        if len(self.rewrite_rules) != len(other.rewrite_rules):
            return False
        for a in self.rewrite_rules:
            if a not in other.rewrite_rules:
                return False
        if self.caching_rules != other.caching_rules or self.url_signature != other.url_signature or \
                self.geo_fencing != other.geo_fencing or sorted(self.cors_aliases) != sorted(other.cors_aliases):
            return False
        return True

    def __ne__(self, other: "OpenRestyLocationConfig") -> bool:
        return not self == other

    def setAllowedSources(self, sources: Optional[List[str]]) -> None:
        '''The location answers only the requests from these networks (the CIDR form) and refuses the others'''
        self.allowed_sources = sources

    def setProcessing(self, processing: Optional[Dict[str, Any]]) -> None:
        '''The manifests that this location serves are processed as the Content Preparation Template says (see contentprocessing.py and contentprep.lua)'''
        self.processing = processing

    def _processing_cfg(self) -> str:
        return f'contentprep.cfg("{self.__session_token}:{self.path_prefix}:processing", {lua_json(self.processing)})'

    def _processing_header(self, prefix: str) -> str:
        '''The line of the header filter of the location (nothing without a processing)'''
        return f'{prefix}    contentprep.header_filter({self._processing_cfg()})\n' if self.processing is not None else ''

    def _processing_body(self, prefix: str) -> str:
        '''The body filter of the location (nothing without a processing)'''
        if self.processing is None:
            return ''
        return f'{prefix}  body_filter_by_lua_block {{\n{prefix}    contentprep.body_filter({self._processing_cfg()})\n{prefix}  }}\n'

    def __lua_json(self) -> str:
        '''The configuration of the access rules of this location as a Lua long string'''
        return lua_json({'signature': self.url_signature, 'geo': self.geo_fencing, 'cors': self.cors_aliases})

    @staticmethod
    def __status_map(kind: str, source: str, codes: List[int], value: str, default: str) -> Tuple[str, str]:
        '''A map (http context) of the status codes of a caching rule to a value: returns the variable name and the map block'''
        key = '|'.join([kind, source, ','.join(str(int(c)) for c in codes), value, default])
        name = 'm4d_' + kind + '_' + hashlib.sha1(key.encode('utf-8')).hexdigest()[:12]
        block = f'  map ${source} ${name} {{\n    default "{default}";\n'
        block += ''.join(f'    {int(c)} "{value}";\n' for c in codes)
        return (name, block + '  }\n')

    def __rule_maps(self, rule: Dict[str, Any]) -> Dict[str, Tuple[str, str]]:
        '''The maps that restrict the no-cache directive and the Cache-Control header of a caching rule to its status code filter

        The status code filter of TS 26.510 table 8.8.3.1-1 limits the cachingDirectives to the origin response status codes
        listed; if it is absent they apply to all of them (no map is needed).
        '''
        maps: Dict[str, Tuple[str, str]] = {}
        codes = rule['statusCodes']
        if not codes:
            return maps
        if rule['noCache']:
            maps['nc'] = self.__status_map('nc', 'upstream_status', codes, '1', '0')
            # the header is set on the response that goes to the client, whose status is not always that of the origin response: nginx makes a 304 of the 200 for a
            # conditional request, and it carries what the 200 carries
            cc_codes = list(codes) + ([304] if 200 in codes and 304 not in codes else [])
            maps['cc'] = self.__status_map('cc', 'status', cc_codes, 'no-cache, no-store, max-age=0', '')
        return maps

    def status_maps(self) -> Dict[str, str]:
        '''The map blocks (for the http context of the configuration file) that the caching rules of the location refer to, by variable name'''
        maps: Dict[str, str] = {}
        for rule in self.caching_rules:
            for (name, block) in self.__rule_maps(rule).values():
                maps[name] = block
        return maps

    @staticmethod
    def caching_rules_signal_ttl(rule: Optional[Dict[str, Any]]) -> bool:
        '''Whether the responses of a caching rule signal a time-to-live (TS 26.510 table 8.8.3.1-1: noCache false and maxAge present)'''
        return rule is not None and not rule['noCache'] and rule['maxAge'] is not None

    def __cache_directives(self, prefix: str, rule: Optional[Dict[str, Any]]) -> str:
        '''The directives of a caching rule (TS 26.512 V19.3.0 clause 7.6.4.2); a location without a rule keeps what the origin directs'''
        if rule is None:
            return ''
        # TS 26.510 table 8.8.3.1-1: without statusCodeFilters the directives apply to all origin response status codes
        codes = ' '.join(str(int(c)) for c in rule['statusCodes']) if rule['statusCodes'] else 'any'
        maps = self.__rule_maps(rule)
        ret = f'{prefix}  proxy_ignore_headers Cache-Control Expires X-Accel-Expires Set-Cookie Vary;\n'
        ret += f'{prefix}  proxy_hide_header Cache-Control;\n{prefix}  proxy_hide_header Expires;\n'
        # the Age of the origin counts from the time that its own cache stored the resource and belongs to the directives that the rule overwrites: the time-to-live
        # that the rule signals counts from the ingest by the AS (m4daccess.signal_ttl), so a client that took the two together would take the age of the origin off it
        ret += f'{prefix}  proxy_hide_header Age;\n'
        if rule['noCache']:
            if maps:
                # only the responses of the status codes in the filter are kept out of the cache and marked
                ret += f'{prefix}  proxy_no_cache ${maps["nc"][0]};\n'
                ret += f'{prefix}  add_header Cache-Control ${maps["cc"][0]} always;\n'
            else:
                ret += f'{prefix}  proxy_no_cache 1;\n{prefix}  proxy_cache_bypass 1;\n'
                ret += f'{prefix}  add_header Cache-Control "no-cache, no-store, max-age=0" always;\n'
        else:
            # the redirects of the origin are not kept, whatever the rule says (see nginx.conf.tmpl): the entry has to be in front of the one of the rule
            ret += f'{prefix}  proxy_cache_valid 301 302 303 307 308 0;\n'
            if rule['maxAge'] is not None:
                ret += f'{prefix}  proxy_cache_valid {codes} {int(rule["maxAge"])}s;\n'
                # the time-to-live that the response signals counts from the ingest: the header is set by the Lua block of the location
            else:
                # no maxAge: cached until the cache is purged or the configuration destroyed
                ret += f'{prefix}  proxy_cache_valid {codes} 10y;\n'
        return ret

    def _access_json(self) -> str:
        return self.__lua_json()

    def __geo_ranges_file(self) -> str:
        '''The table of address ranges that gives the zone of a UE for the locator type of the geofence: of the tracking areas or of the countries'''
        if self.geo_fencing is not None and self.geo_fencing['locatorType'] == 'urn:3gpp:media-delivery:locator-type:trackingAreaCode':
            return self.__context.getConfigVar('5gms_as', 'geo_tracking_areas_file', '')
        return self.__context.getConfigVar('5gms_as', 'geo_ranges_file', '')

    def _access_phase(self, prefix: str) -> str:
        '''The access phase of the location: the CORS preflight of the domain name alias, the URL signature and the geofence (clauses 7.6.4.5 and 7.6.4.6)'''
        ret = ''
        if self.allowed_sources:
            ret += ''.join(f'{prefix}  allow {source};\n' for source in self.allowed_sources) + f'{prefix}  deny all;\n'
        if self.url_signature is not None or self.geo_fencing is not None or len(self.cors_aliases) > 0:
            ret += f'''{prefix}  access_by_lua_block {{
{prefix}    local cfg = m4daccess.cfg("{self.__session_token}:{self.path_prefix}", {self.__lua_json()})
{prefix}    if ngx.req.get_method() == "OPTIONS" and #cfg.cors > 0 then
{prefix}      m4daccess.cors(cfg.cors)
{prefix}      return ngx.exit(204)
{prefix}    end
{prefix}    if cfg.signature and not m4daccess.verify_signature(cfg.signature) then
{prefix}      return ngx.exit(ngx.HTTP_FORBIDDEN)
{prefix}    end
{prefix}    if cfg.geo and not m4daccess.check_geo(cfg.geo, "{self.__geo_ranges_file()}") then
{prefix}      return ngx.exit(ngx.HTTP_FORBIDDEN)
{prefix}    end
{prefix}  }}
'''
        return ret

    def __location_body(self, prefix: str, rule: Optional[Dict[str, Any]]) -> str:
        '''The directives of the location, with those of the caching rule if there is one'''
        # the cache key holds the request path as the M4d client sent it, so that the pattern of a purge request (TS 26.512 V19.3.0 clause 4.5.4.9,
        # TS 26.510 V19.2.0 clause 5.2.8.6: "the media resource URLs") meets what the Application Provider knows, and not the rewritten path
        # the key starts with a digest of the path rewrite rules: an entry cached under other rules (a 404 for a path that a rule now maps)
        # is not served after the rules changed; a purge takes the part after the '|' as the provisioning session
        # the caching rules are part of it too: the distribution configurations of one Content Hosting Configuration are served from the same cache and have the same
        # path prefix, and a resource that one of them cached for its maxAge is not served to another one that has other caching rules (clause 7.6.4.2: stale at
        # t_ingest + maxAge); a location without caching rules has the key that it always had
        # a location with a processing asks the origin for the manifest without a content coding (below), so what it caches is not what a sibling without a
        # processing caches, when the origin compresses; the text of the processing is not part of it, the cache keeps what the origin sent and the filters
        # of the location run on what is served
        digest_text = '\n'.join(f'{a}\t{b}' for (a, b) in self.rewrite_rules)
        if self.caching_rules:
            digest_text += '\ncaching\t' + json.dumps(self.caching_rules, sort_keys=True)
        if self.processing is not None:
            digest_text += '\nprocessing'
        rules_digest = hashlib.sha1(digest_text.encode('utf-8')).hexdigest()[:8]
        ret = f'''{prefix}  set $m4d_path $uri;
{prefix}  set $m4d_key_prefix "{rules_digest}|{self.__session_token}";
{prefix}  set $downstream_prefix_url "{self.downstream_prefix_url}";
{prefix}  set $location_prefix "{self.path_prefix}";
'''
        if self.downstream_query:
            # sent with every request to the origin, unless a redirect of the origin leads elsewhere (the Lua block below)
            ret += f'{prefix}  set $downstream_base_query "{self.downstream_query}";\n{prefix}  set $downstream_query "";\n'
        for (regex, replace) in self.rewrite_rules:
            ret += f'{prefix}  rewrite "{nginx_quoted(regex)}" "{nginx_quoted_replacement(replace)}" break;\n'
        # implementation choice, text silent, see AS audit O-1 (no CR): the whole query (the token and expiry of a URL signature too, clause 7.6.4.5) goes to
        # the origin as the rest of the URL (clause 8.2); the signature parameters are left out of the cache key only (key_drop below)
        ret += f'{prefix}  proxy_cache_key "$m4d_key_prefix:u=$m4d_path";\n'
        if rule is None:
            # a cookie of the origin is not forwarded (clause 7.6.4.2) and does not keep the resource out of the cache
            ret += f'{prefix}  proxy_ignore_headers Set-Cookie;\n'
        ret += self.__cache_directives(prefix, rule)
        if self.low_latency:
            # clauses 8.4 and 10.3: a segment that is only partly received (a chunk of HTTP/1.1 chunked transfer coding) is available to the Media Player at
            # once, so nothing is buffered or held back for the cache; a byte range request, also the one that ends at 9007199254740991 (RFC 8673) and is
            # answered with 206 without Content-Length, goes to the origin
            ret += f'{prefix}  proxy_http_version 1.1;\n{prefix}  proxy_set_header Connection "";\n{prefix}  proxy_buffering off;\n{prefix}  proxy_cache off;\n'
        # CMCD data is for the collector of the AS and not for the origin (M2d): its request headers are not passed on
        for hdr in ('CMCD', 'CMCD-Request', 'CMCD-Object', 'CMCD-Status', 'CMCD-Session'):
            ret += f'{prefix}  proxy_set_header {hdr} "";\n'
        if self.processing is not None:
            # the text of a manifest cannot be read when the origin compresses it
            ret += f'{prefix}  proxy_set_header Accept-Encoding "";\n'
        if self.server_name:
            ret += f'{prefix}  proxy_ssl_server_name on;\n'
        if self.client_certificate is not None:
            # the certificate file holds the certificate and its private key (as for ssl_certificate and ssl_certificate_key of a server)
            ret += f'{prefix}  proxy_ssl_certificate {self.client_certificate};\n{prefix}  proxy_ssl_certificate_key {self.client_certificate};\n'
        ret += self._access_phase(prefix)
        ret += f'''{prefix}  header_filter_by_lua_block {{
{prefix}    m4daccess.filter_origin_headers()
'''
        if rule is not None and rule['statusCodes']:
            # the origin directives for the other status codes (m4daccess.lua)
            filter_codes = ','.join(f'[{int(c)}]=true' for c in rule['statusCodes'])
            ret += f'{prefix}    m4daccess.origin_directives({{{filter_codes}}})\n'
        if self.caching_rules_signal_ttl(rule):
            codes = ','.join(f'[{int(c)}]=true' for c in rule['statusCodes']) if rule['statusCodes'] else ''
            ret += f'{prefix}    m4daccess.signal_ttl({int(rule["maxAge"])}, {{{codes}}}, "{self.__session_token}")\n'
        if len(self.cors_aliases) > 0:
            ret += f'''{prefix}    local cfg = m4daccess.cfg("{self.__session_token}:{self.path_prefix}", {self.__lua_json()})
{prefix}    m4daccess.cors(cfg.cors)
'''
        ret += self._processing_header(prefix)
        # with a query in the ingest baseURL: it is appended to the origin URL, except for a location that a redirect of the origin gave
        origin_prefix = map_query = proxy_query = ''
        forward_query = f'{prefix}    ngx.var.downstream_prefix_url = ngx.var.downstream_prefix_url..dynredir.suffix(query)\n'
        # the names of the parameters of the URL signature are the proof for the AS (clause 7.6.4.5)
        key_drop = ', {' + ', '.join(json.dumps(n) for n in (self.url_signature['tokenName'], self.url_signature['tokenExpiryName'])) + '}' if self.url_signature else ''
        if self.downstream_query:
            origin_prefix = f'{prefix}    local origin_prefix = ngx.var.downstream_prefix_url\n'
            map_query = f'''
{prefix}    if ngx.var.downstream_prefix_url == origin_prefix then
{prefix}      ngx.var.downstream_query = "?"..ngx.var.downstream_base_query
{prefix}    end'''
            proxy_query = '$downstream_query'
            # the query of the baseURL comes first; a request to the endpoint of a redirect has the query of its target only
            forward_query = f'''{prefix}    if query ~= "" then
{prefix}      if ngx.ctx.redirected then
{prefix}        ngx.var.downstream_prefix_url = ngx.var.downstream_prefix_url.."?"..query
{prefix}      else
{prefix}        ngx.var.downstream_query = ngx.var.downstream_query.."&"..query
{prefix}      end
{prefix}    end
'''
        # TS 26.512 V19.3.0 clause 4.6: a request that cannot be served from the cache is transformed into a GET request to the origin, so only
        # GET and HEAD reach it (and the CORS preflight of the aliases, which the access phase answers)
        allowed_methods = ['GET', 'HEAD'] + (['OPTIONS'] if len(self.cors_aliases) > 0 else [])
        method_test = ' and '.join(f'method ~= "{m}"' for m in allowed_methods)
        allow_header = ', '.join(allowed_methods)
        cmcd_handler = f'''{prefix}    -- Execute CMCD handler per request 
{prefix}    if uri:find("%.m4s$") or uri:find("%.mp4$") or uri:find("%.m4v$") or uri:find("%.m4a$") or uri:find("%.mpd$") then
{prefix}      if cmcd_response and cmcd_response.reportToDashboard then
{prefix}        local ok, err = pcall(cmcd_response.reportToDashboard)
{prefix}        if not ok then
{prefix}          ngx.log(ngx.ERR, "[cmcd] reportToDashboard() failed: ", err)
{prefix}        end
{prefix}      end
{prefix}    end
''' if self.cmcd else ''
        cmcd_log = f'''{prefix}  log_by_lua_block {{
{prefix}    -- the CMCD information of the request goes to the reporter of the AS (reference point M3d), if M3d is configured
{prefix}    if m3d_cmcd then m3d_cmcd.forward("{self.__session_token}") end
{prefix}  }}
''' if self.cmcd else ''
        ret += f'''{prefix}  }}
{self._processing_body(prefix)}{prefix}  rewrite_by_lua_block {{
{prefix}    local method = ngx.req.get_method()
{prefix}    if {method_test} then
{prefix}      ngx.header["Allow"] = "{allow_header}"
{prefix}      return ngx.exit(405)
{prefix}    end
{prefix}    -- ngx.log(ngx.DEBUG,"rewrite_by_lua_block(",ngx.var.uri,", ",ngx.var.downstream_prefix_url,")")
{prefix}    local uri = ngx.var.uri
{prefix}    if uri:sub(1,{len(self.path_prefix)}) == "{self.path_prefix}" then
{prefix}      uri = uri:sub({len(self.path_prefix)})
{prefix}    end
{prefix}    -- ngx.log(ngx.DEBUG,"rewrite_by_lua_block: uri = ", uri)
{origin_prefix}{prefix}    ngx.var.downstream_prefix_url,ngx.ctx.uri,ngx.ctx.redirected = dynredir.mapUrl("{self.path_prefix}", ngx.var.downstream_prefix_url, uri, "{self.__session_token}"){map_query}
{prefix}    ngx.req.set_uri(uri)
{prefix}    ngx.var.downstream_prefix_url = ngx.var.downstream_prefix_url..dynredir.escape_path(ngx.ctx.uri:sub(2))
{prefix}    -- ngx.log(ngx.DEBUG,"rewrite_by_lua_block: proxy=", ngx.var.downstream_prefix_url,", uri=",uri)

{cmcd_handler}{prefix}    -- the CMCD query parameter is not passed to the origin either
{prefix}    local args = ngx.var.args
{prefix}    if args then
{prefix}      ngx.var.args = ngx.re.gsub(args, "(^|&)CMCD=[^&]*", "", "jo")
{prefix}    end
{prefix}    -- clause 8.2: the prefix of the request URL is replaced, so the query goes to the origin (a request to the endpoint of a redirect carries the
{prefix}    -- query of the target of the redirect); the CMCD parameter is removed above (clause 8.1)
{prefix}    local query = dynredir.query(ngx.var.args)
{forward_query}{prefix}    -- clause 10.1: a transport resource is addressed by its URL, so the query is part of the cache key (without the proof of a URL signature,
{prefix}    -- which is for the AS: the resource is the same for every client)
{prefix}    ngx.var.m4d_path = ngx.var.m4d_path..dynredir.suffix(dynredir.query(ngx.var.args{key_drop}))
{prefix}  }}
{cmcd_log}{prefix}  proxy_pass $downstream_prefix_url{proxy_query};
{prefix}  proxy_intercept_errors on;
{prefix}  error_page 301 302 303 307 308 = @handle_redirect;
'''
        return ret

    async def config(self, indent: int = 0) -> str:
        prefix = ' ' * indent
        ret = f'{prefix}location {self.path_prefix} {{\n'
        ret += self.__location_body(prefix, None)
        # the caching rules are matched in order, the first match applies (TS 26.512 V19.3.0 clause 7.6.4.2): nginx takes the first
        # matching regular expression location inside this one. A pattern that starts with ^ starts at the service location.
        for rule in self.caching_rules:
            pattern = rule['pattern']
            if pattern.startswith('^'):
                pattern = '^' + regex.escape(self.path_prefix[:-1]) + pattern[1:]
            ret += f'{prefix}  location ~ "{nginx_quoted(pattern)}" {{\n'
            ret += self.__location_body(prefix + '  ', rule)
            ret += f'{prefix}  }}\n'
        ret += f'{prefix}}}\n'
        return ret

    @staticmethod
    def __shift_back_references(pattern: str, groups: int) -> str:
        '''The pattern with its back-references (a backslash and the number of a group of the pattern, \\1 to \\9 and above) for a rule with one more group in front

        A back-reference names a group by its number, and the rule that is written for a pattern that does not start with ^ has the group of the AS in front
        of the groups of the pattern, so every number goes up by one; the form with braces is used so that the number cannot join a digit that follows it.
        What a backslash escapes, and what is in a character class, is not a back-reference. A number above the groups of the pattern is not one either.
        '''
        shifted = []
        in_class = False
        pos = 0
        while pos < len(pattern):
            char = pattern[pos]
            if char == '\\' and pos + 1 < len(pattern):
                number = None if in_class else regex.match('[1-9][0-9]*', pattern[pos + 1:])
                if number is not None and int(number.group()) <= groups:
                    shifted.append('\\g{%d}' % (int(number.group()) + 1))
                    pos += 1 + len(number.group())
                else:
                    shifted.append(pattern[pos:pos + 2])
                    pos += 2
                continue
            if char == '[':
                in_class = True
            elif char == ']':
                in_class = False
            shifted.append(char)
            pos += 1
        return ''.join(shifted)

    @staticmethod
    def __ends_with_anchor(pattern: str) -> bool:
        '''True if the pattern ends in a dollar sign that anchors it at the end of the path; one that a backslash escapes (an odd number of backslashes in front
        of it) is the character of the path, so the pattern has no end anchor then'''
        if pattern[-1] != '$':
            return False
        return (len(pattern) - 1 - len(pattern[:-1].rstrip('\\'))) % 2 == 0

    def __transform_rewrite_rules(self, rule_regex, replace):
        '''Modify the rewrite rule to work in nginx

        Checks the regex for bracketed expressions, apply any ECMA regex to
        nginx (perl) regex syntax changes and add a suffix catchall and replace
        for the basename component of the URL.

        Returns the modified regex and replacement strings.
        '''
        # Note: ECMA RegExp and Perl regex (as used by nginx) syntax are
        #       compatible, ECMA appears to be a subset of Perl. Therefore the
        #       regex shouldn't need any transformation.

        # Python regex uses Perl like syntax so check the regex by compiling in
        # Python.
        try:
            groups = regex.compile(rule_regex).groups
        except regex.error as e:
            self.__context.appLog().error("Error in request_pattern: %s", traceback.format_exc())
            return (None,None)

        # the pattern is compiled above only to see that it is a regular expression: the groups that the AS adds to the rule are named (the head, and the two
        # below), as nginx reads one digit after a dollar sign ($10 is $1 and a zero) and a pattern of seven or more groups would put them above $9
        alternatives = top_level_alternatives(rule_regex)
        if len(alternatives) > 1:
            return self.__transform_alternatives(alternatives, groups, replace)
        if rule_regex[0] == '^':
            # the pattern is relative to the service location (the baseURL of the distribution), which the request URI carries in front
            location = self.path_prefix[:-1]
            rule_regex = '^' + regex.escape(location) + rule_regex[1:]
            replace = location + replace

        # pathRewriteRule only deals with replacing a path part, so we need to
        # include the rest of the URL path in the nginx rewrite rule.
        if rule_regex[0] != '^':
            # a lazy group, so that the match starts where the pattern first matches and the matched portion (which a leading '.*' of
            # the pattern may stretch over the whole path) is what mappedPath replaces; nginx reads '${1}' as the variable "1", so the
            # group is named and written as a variable, which also keeps a digit at the start of mappedPath from joining the reference
            # (TS 26.512 V19.3.0 clause 7.6.4.2: the rules apply to the path segments after the baseURL, so the head starts with the service
            # location and the pattern cannot match inside it)
            rule_regex = '^(?<m4d_path_head>' + regex.escape(self.path_prefix[:-1]) + '.*?)' + self.__shift_back_references(rule_regex, groups)
            # the group of the head is the first one of the rule that nginx gets, so the groups of the pattern as the Media Application Provider wrote it are
            # one number higher there: $1 of the mappedPath is the first group of the pattern, which is $2 of the rule (implementation choice, the
            # specification names no reference to a group; Context refuses $9 here, which nginx cannot name once it is shifted)
            replace = '${m4d_path_head}' + regex.sub(r'\$([1-9])', lambda match: '$' + str(int(match.group(1)) + 1), replace)
        if not self.__ends_with_anchor(rule_regex):
            # the path segments after the matched portion up to the final "/" (the group is always in the match, empty if there are none)
            rule_regex = rule_regex + '(?<m4d_path_dir>(?:[^?#]*/)?)'
            replace = replace + '${m4d_path_dir}'
        else:
            # remove '$' as we need to match entire URL path in nginx
            rule_regex = rule_regex[:-1]
        # the leaf, with its fragment and query. It starts right after a slash, the final one, so that the pattern is matched against the path up to and including
        # the final "/" and cannot match a part of the leaf (table 8.8.3.1-1 of TS 26.510: the leaf path element is excluded from the comparison): a pattern
        # such as ^/v1/.* gives the leaf back, and a pattern that needs a part of the leaf does not match
        rule_regex = rule_regex + '(?<=/)(?<m4d_path_leaf>[^/]*(?:#[^?/]*)?(?:\\?.*)?)$'
        replace = replace + '${m4d_path_leaf}'

        return (rule_regex, replace)

    def __transform_alternatives(self, alternatives, groups, replace):
        '''The rule for a pattern whose alternatives are separated by a vertical bar outside any group: each alternative is applied as it was written

        The head of the path in front of the pattern and the rest of the path behind it cannot be put around the pattern as it is, as the bar would split the rule
        itself. The alternatives go into one group without a capture, in the order in which they were written, so that the first alternative that matches at the
        place where the pattern first matches is the one that is applied. An alternative that starts with ^ starts at the service location, as a pattern that
        starts with ^ does: when all of them do, the rule is the one of a pattern that starts with ^ (no group in front, the numbers of the groups as written),
        otherwise the head of the path is a group in front, every number goes up by one as it does for a pattern without ^, and the alternative with ^ asks that
        the head be the service location. An alternative that ends in the end anchor asks for no other directory behind it, which a path that goes on does not meet.
        '''
        location = self.path_prefix[:-1]
        all_anchored = all(alternative.startswith('^') for alternative in alternatives)
        branches = []
        for alternative in alternatives:
            anchored = alternative.startswith('^')
            if anchored:
                alternative = alternative[1:]
            if not all_anchored:
                alternative = self.__shift_back_references(alternative, groups)
            if self.__ends_with_anchor(alternative):
                # the dollar sign ends the path up to the final slash: nothing of the directory part may follow it, which the group that takes the rest of it cannot take
                alternative = alternative[:-1] + '(?![^?#]*/)'
            if anchored and not all_anchored:
                alternative = '(?<=^' + regex.escape(location) + ')' + alternative
            branches.append(alternative)
        body = '(?:' + '|'.join(branches) + ')(?<m4d_path_dir>(?:[^?#]*/)?)(?<=/)(?<m4d_path_leaf>[^/]*(?:#[^?/]*)?(?:\\?.*)?)$'
        if all_anchored:
            return ('^' + regex.escape(location) + body, location + replace + '${m4d_path_dir}${m4d_path_leaf}')
        replace = '${m4d_path_head}' + regex.sub(r'\$([1-9])', lambda match: '$' + str(int(match.group(1)) + 1), replace)
        return ('^(?<m4d_path_head>' + regex.escape(location) + '.*?)' + body, replace + '${m4d_path_dir}${m4d_path_leaf}')

class OpenRestyPushLocationConfig(OpenRestyLocationConfig):
    '''
    An M4d service location that distributes the objects received by DASH-IF push ingest (TS 26.512 V19.3.0 clause 8.3)

    The objects are the files below the store directory of the distribution configuration. The access rules (URL signature, geofence, CORS)
    and the caching directives of the distribution configuration apply as for a location that pulls from an origin.
    '''
    def __init__(self, context: Context, path_prefix: str, provisioning_session: str, store_dir: str, token: Optional[str] = None, cmcd: bool = True,
                 meta_dir: Optional[str] = None):
        super().__init__(context, path_prefix, '', provisioning_session, token=token)
        self.store_dir: str = store_dir
        # the folder with the lifetime that the source of an object gave it, which takes precedence if it is shorter than the caching directives
        self.meta_dir: Optional[str] = meta_dir
        # CMCD is what the Media Player of an M4d client sends: the location of the egest at M2u or M10u has none of it
        self.cmcd: bool = cmcd

    def __eq__(self, other: "OpenRestyLocationConfig") -> bool:
        return type(other) is type(self) and self.store_dir == other.store_dir and self.cmcd == other.cmcd and self.meta_dir == other.meta_dir and super().__eq__(other)

    def __lua_rules(self) -> str:
        '''The caching rules of the location as a Lua long string, for the first of them whose urlPatternFilter matches'''
        rules = []
        for rule in self.caching_rules:
            pattern = rule['pattern']
            if pattern.startswith('^'):
                # as for a location that pulls: a pattern that starts with ^ starts at the service location
                pattern = '^' + regex.escape(self.path_prefix[:-1]) + pattern[1:]
            entry: Dict[str, Any] = {'pattern': pattern, 'noCache': rule['noCache']}
            if rule['maxAge'] is not None:
                entry['maxAge'] = int(rule['maxAge'])
            if rule['statusCodes']:
                entry['codes'] = {str(int(c)): True for c in rule['statusCodes']}
            rules.append(entry)
        return lua_json(rules)

    async def config(self, indent: int = 0) -> str:
        prefix = ' ' * indent
        allowed_methods = ['GET', 'HEAD'] + (['OPTIONS'] if len(self.cors_aliases) > 0 else [])
        method_test = ' and '.join(f'method ~= "{m}"' for m in allowed_methods)
        ret = f'''{prefix}location {self.path_prefix} {{
{prefix}  alias {self.store_dir}/;
{prefix}  # a directory is not an object: no redirect to its name with a slash
{prefix}  if (-d $request_filename) {{
{prefix}    return 404;
{prefix}  }}
'''
        ret += self._access_phase(prefix)
        meta_arguments = f', "{self.meta_dir}", "{self.path_prefix}"' if self.meta_dir is not None else ''
        cmcd_handler = f'''{prefix}    -- Execute CMCD handler per request
{prefix}    if uri:find("%.m4s$") or uri:find("%.mp4$") or uri:find("%.m4v$") or uri:find("%.m4a$") or uri:find("%.mpd$") then
{prefix}      if cmcd_response and cmcd_response.reportToDashboard then
{prefix}        local ok, err = pcall(cmcd_response.reportToDashboard)
{prefix}        if not ok then
{prefix}          ngx.log(ngx.ERR, "[cmcd] reportToDashboard() failed: ", err)
{prefix}        end
{prefix}      end
{prefix}    end
''' if self.cmcd else ''
        ret += f'''{prefix}  rewrite_by_lua_block {{
{prefix}    local method = ngx.req.get_method()
{prefix}    if {method_test} then
{prefix}      ngx.header["Allow"] = "{', '.join(allowed_methods)}"
{prefix}      return ngx.exit(405)
{prefix}    end
{prefix}    -- a directory is not an object
{prefix}    local uri = ngx.var.uri
{prefix}    if uri:sub(-1) == "/" then
{prefix}      return ngx.exit(404)
{prefix}    end
{cmcd_handler}{prefix}  }}
{prefix}  header_filter_by_lua_block {{
{prefix}    pushingest.response(pushingest.cfg("{self.session_token}:{self.path_prefix}:rules", {self.__lua_rules()}){meta_arguments})
'''
        ret += self._processing_header(prefix)
        if len(self.cors_aliases) > 0:
            ret += f'''{prefix}    local cfg = m4daccess.cfg("{self.session_token}:{self.path_prefix}", {self._access_json()})
{prefix}    m4daccess.cors(cfg.cors)
'''
        ret += f'{prefix}  }}\n'
        ret += self._processing_body(prefix)
        if self.cmcd:
            ret += f'''{prefix}  log_by_lua_block {{
{prefix}    -- the CMCD information of the request goes to the reporter of the AS (reference point M3d), if M3d is configured
{prefix}    if m3d_cmcd then m3d_cmcd.forward("{self.session_token}") end
{prefix}  }}
'''
        ret += f'{prefix}}}\n'
        return ret

class OpenRestyPushIngestConfig(object):
    '''
    The ingest endpoint of a Content Hosting Configuration with push-based content ingest (TS 26.512 V19.3.0 clause 8.3)

    The location is the ingest baseURL that the 5GMSd AF set; it receives the HTTP POST and PUT requests (and DELETE for interface 2) of the
    DASH-IF Live Media Ingest specification and stores the objects for each distribution configuration (see pushingest.lua).
    '''
    def __init__(self, context: Context, path_prefix: str, provisioning_session: str, store_dir: str, protocol: str, token: Optional[str] = None):
        self.__context: Context = context
        self.token: str = token if token is not None else encode_resource_id(provisioning_session)
        self.path_prefix: str = path_prefix if path_prefix.startswith('/') else '/' + path_prefix
        if not self.path_prefix.endswith('/'):
            self.path_prefix += '/'
        self.provisioning_session: str = provisioning_session
        self.store_dir: str = store_dir
        self.protocol: str = protocol
        # DASH-IF Live Media Ingest, clause 7.1.1: the HTTP DELETE method belongs to interface 2 (the deprecated term identifier does not say which)
        # implementation choice, text silent, see AS audit O-29 (no CR): TS 26.512 table 8.1-1 names no interface for the deprecated term identifier, and
        # version 1.0 of the DASH-IF text defined both, so a source of either can use it: the AS accepts the DELETE of interface 2 and makes neither
        # of the checks that belong to one interface only (415 of interface 2, 412 of interface 1) for it
        self.allow_delete: bool = protocol != INGEST_PUSH_INTERFACE_1
        # clause 5.3: 415 (table 6 of clause 7.1.2, interface 2) and 412 (the manifest of clause 6.2, interface 1) are answered for the interface
        # that defines what they check
        self.check_types: bool = protocol == INGEST_PUSH_INTERFACE_2
        self.check_init: bool = protocol == INGEST_PUSH_INTERFACE_1
        # the directory of the objects of each distribution configuration with its path rewrite rules (in the form for the whole request path)
        self.distributions: List[Dict[str, Any]] = []
        # a contribution (M4u or M10u) is also the Media Streamer Entry that the Media Streamer reads with HTTP GET (TS 26.512 V19.3.0 clause 5.6.1);
        # entry is the path of the entry point document below the baseURL and its media type, both optional
        self.streamer_entry: bool = False
        self.entry: Optional[str] = None
        self.entry_type: Optional[str] = None

    def setEntryPoint(self, relative_path: Optional[str], content_type: Optional[str] = None) -> None:
        '''The entry point document of the contribution: its path below the baseURL (the form that the source uses) and its media type'''
        self.entry = unquote(relative_path).lstrip('/') if relative_path is not None else None
        self.entry_type = content_type

    def addDistribution(self, directory: str, rules: List[Tuple[str, str]], meta: Optional[str] = None) -> None:
        '''The objects are stored in the folder directory; with a folder meta the lifetime that the source of an object gave it is kept there (see pushingest.lua)'''
        entry: Dict[str, Any] = {'dir': directory, 'rules': [[a, b] for (a, b) in rules]}
        if meta is not None:
            entry['meta'] = meta
        self.distributions.append(entry)

    def addPushDistribution(self, url: str, rules: List[Tuple[str, str]], method: Optional[str] = None, certificate: Optional[str] = None,
                            processing: Optional[Dict[str, Any]] = None) -> None:
        '''A distribution configuration of mode PUSH: every object is sent on to the downstream AS at this baseURL (TS 26.510 table 8.8.3.1-1)

        The method of the request is POST unless a method is given (the content egest of an uplink publishing configuration uses PUT). The file of a certificate
        with its private key is the client certificate that the TLS handshake with the downstream AS presents (a baseURL that uses https). The processing is
        that of the Content Preparation Template(s) (contentprocessing.py): a manifest is sent on as the processing makes it, the other objects as they are.
        '''
        entry: Dict[str, Any] = {'url': url if url.endswith('/') else url + '/', 'rules': [[a, b] for (a, b) in rules]}
        if method is not None:
            entry['method'] = method
        if certificate is not None:
            entry['cert'] = certificate
        if processing is not None:
            # the manifests are processed before they are sent on (see contentprocessing.py and pushingest.processed_body)
            entry['processing'] = processing
        self.distributions.append(entry)

    def status_maps(self) -> Dict[str, str]:
        return {}

    def __eq__(self, other: Any) -> bool:
        return type(other) is type(self) and self.path_prefix == other.path_prefix and self.provisioning_session == other.provisioning_session \
            and self.store_dir == other.store_dir and self.protocol == other.protocol and self.distributions == other.distributions \
            and self.entry == other.entry and self.entry_type == other.entry_type and self.streamer_entry == other.streamer_entry

    def __ne__(self, other: Any) -> bool:
        return not self == other

    async def config(self, indent: int = 0) -> str:
        prefix = ' ' * indent
        tmp = os.path.join(self.store_dir, '.tmp')
        document = {'id': self.token + ':' + self.path_prefix, 'prefix': self.path_prefix, 'tmp': tmp, 'delete': self.allow_delete,
                    'check_types': self.check_types, 'check_init': self.check_init, 'distributions': self.distributions,
                    'streamer_entry': self.streamer_entry}
        if self.entry is not None:
            document['entry'] = self.entry     # not null: the decoder of the web proxy turns a null into a value that is true
        if self.entry_type is not None:
            document['entry_type'] = self.entry_type
        token = self.token
        body = f'''{prefix}  client_max_body_size 0;
{prefix}  client_body_temp_path "{tmp}";
{prefix}  content_by_lua_block {{
{prefix}    pushingest.handle(pushingest.cfg("{token}:{self.path_prefix}", {lua_json(document)}))
{prefix}  }}
{prefix}}}
'''
        ret = ''
        if len(self.path_prefix) > 1:
            # the publishing point URL itself, without the closing slash (DASH-IF Live Media Ingest, clause 6.2: the first request goes to it)
            ret += f'{prefix}location = "{self.path_prefix[:-1]}" {{\n' + body
        ret += f'{prefix}location "{self.path_prefix}" {{\n' + body
        return ret

class OpenRestyServerConfig(object):
    '''
    Class to hold and compare server configurations
    '''
    def __init__(self, context: Context, hostnames: Set[str], use_cache: bool = False, certfile: Optional[str] = None, docroot: Optional[str] = None):
        self.__context: Context = context
        self.hostnames: Set[str] = hostnames
        self.certificate_file: Optional[str] = certfile
        if certfile is not None:
            self.port: int = int(self.__context.getConfigVar('5gms_as','https_port'))
        else:
            self.port: int = int(self.__context.getConfigVar('5gms_as','http_port'))
        self.locations: Dict[str,OpenRestyLocationConfig] = {}
        self.use_cache: bool = use_cache
        # whether the server also has the HTTP/3 (QUIC) endpoints that go with its certificate (set by the proxy when the option and the module allow)
        self.http3: bool = False
        if docroot is None:
            master_hosts = [host for host in hostnames if host not in ['localhost', '127.0.0.1']]
            if len(master_hosts) > 0:
                master_host = master_hosts[0]
            else:
                master_host = 'localhost'
            docroot = os.path.join(self.__context.getConfigVar('5gms_as','docroot'), master_host)
        self.docroot: str = docroot
        if not os.path.exists(docroot):
            old_umask = os.umask(0)
            try:
                os.makedirs(docroot, mode=0o755)
            finally:
                os.umask(old_umask)
            for copy_file in ['404.html', '50x.html']:
                src = os.path.join('/usr/share/nginx/html', copy_file)
                if os.path.exists(src):
                    self.__context.appLog().debug("Copy %s => %s", src, docroot)
                    shutil.copy2(src, docroot)

    def _quic_directives(self, prefix: str) -> str:
        '''The HTTP/3 endpoints of a server that has a certificate (QUIC needs TLS): the same port number over UDP, advertised with Alt-Svc (RFC 9114 clause 3.1.1)'''
        if not self.http3 or self.certificate_file is None:
            return ''
        return f'''{prefix}  listen {self.port} quic;
{prefix}  listen [::]:{self.port} quic;
{prefix}  add_header Alt-Svc 'h3=":{self.port}"; ma=86400' always;
'''

    async def config(self, indent: int = 0) -> str:
        prefix = ' ' * indent
        ssl_flag = ''
        if self.certificate_file is not None:
            ssl_flag = ' ssl'
        ret  = f'''{prefix}server {{
{prefix}  listen {self.port}{ssl_flag};
{prefix}  listen [::]:{self.port}{ssl_flag};
{self._quic_directives(prefix)}{prefix}  server_name {' '.join(self.hostnames)};
{prefix}  root {self.docroot};

'''
        if self.certificate_file is not None:
            ret += f'''{prefix}  ssl_certificate {self.certificate_file};
{prefix}  ssl_certificate_key {self.certificate_file};

'''
        if self.use_cache:
            ret += f'{prefix}  proxy_cache cacheone;\n\n'
        for locn in self.locations.values():
            ret += await locn.config(indent+2)
            ret += '\n'
        if self.locations and '/' not in self.locations and all(isinstance(locn, OpenRestyPushIngestConfig) for locn in self.locations.values()):
            # DASH-IF Live Media Ingest, clauses 5.3 and 7.1.2: a request for a path other than the ingest baseURL or below it is refused with 403
            ret += f'{prefix}  location / {{\n{prefix}    return 403;\n{prefix}  }}\n\n'
        ret += f'''{prefix}  location @handle_redirect {{
{prefix}    rewrite_by_lua_block {{
{prefix}      -- ngx.log(ngx.DEBUG,"rewrite_by_lua_block(",ngx.var.upstream_http_location,",",ngx.var.location_prefix,",",ngx.var.upstream_status,")")
{prefix}      -- implementation choice, text silent, see AS audit O-5 (no CR: behaviour of one implementation): a 3xx answer of the origin without a Location
{prefix}      -- names no target (clause 8.2 maps the target of the redirect), so the AS answers 502 (RFC 9110 clause 15.6.3, invalid response from the inbound
{prefix}      -- server) and does not drop the connection
{prefix}      local location = ngx.var.upstream_http_location
{prefix}      if not location or location == "" then
{prefix}        ngx.log(ngx.ERR, "the origin answered ", ngx.var.upstream_status, " for ", ngx.var.downstream_prefix_url, " without a Location")
{prefix}        return ngx.exit(502)
{prefix}      end
{prefix}      -- the Location may be a relative reference: it is resolved against the URL that was requested from the origin
{prefix}      local origin_redir_prefix, redir_object = dynredir.split_location(location, ngx.var.downstream_prefix_url)
{prefix}      ngx.ctx.origin_redir_prefix = origin_redir_prefix
{prefix}      -- ngx.log(ngx.DEBUG, "ngx.ctx.origin_redir_prefix = '",ngx.ctx.origin_redir_prefix,"', redir_object = '",redir_object,"'")
{prefix}      -- the session of the location (the part of the key prefix after the digest of its rules)
{prefix}      ngx.ctx.m4_redir_prefix = dynredir.get(ngx.var.location_prefix, ngx.ctx.origin_redir_prefix, ngx.var.m4d_key_prefix:match("^[^|]*|(.*)$"))
{prefix}      ngx.redirect(ngx.ctx.m4_redir_prefix..redir_object, ngx.var.upstream_status)
{prefix}    }}
{prefix}    body_filter_by_lua_block {{
{prefix}      -- ngx.log(ngx.DEBUG, "body_filter_by_lua_block(",ngx.ctx.origin_redir_prefix,",",ngx.ctx.m4_redir_prefix,")")
{prefix}      if (ngx.arg[1] and ngx.ctx.origin_redir_prefix) then
{prefix}        ngx.arg[1] = ngx.re.sub(ngx.arg[1], re_escape(ngx.ctx.origin_redir_prefix), ngx.ctx.m4_redir_prefix)
{prefix}      end
{prefix}    }}
{prefix}  }}

'''
        #ret += prefix + '  location / {\n'
        #ret += prefix + '    return 404;\n'
        #ret += prefix + '  }\n'
        #ret += '\n'

        ret += f'''{prefix}  error_page 404 /404.html;
{prefix}  location = /404.html {{
{prefix}  }}
{prefix}
{prefix}  error_page 500 502 503 504 /50x.html;
{prefix}  location = /50x.html {{
{prefix}  }}
{prefix}}}
'''
        return ret

    def addLocation(self, locn: OpenRestyLocationConfig) -> None:
        if locn.path_prefix in self.locations:
            if locn != self.locations[locn.path_prefix]:
                raise RuntimeError('Conflicting locations with the same path prefix: '+locn.path_prefix)
        else:
            self.locations[locn.path_prefix] = locn

    def sameLocations(self, other: "OpenRestyServerConfig") -> bool:
        if len(self.locations) != len(other.locations):
            return False
        for a in self.locations:
            if a not in other.locations:
                return False
        return True

    def mergeServer(self, other: "OpenRestyServerConfig") -> bool:
        if self.use_cache != other.use_cache:
            return False
        if self.docroot != other.docroot:
            return False
        if self.certificate_file is None and other.certificate_file is not None:
            return False
        if self.certificate_file is not None and other.certificate_file is None:
            return False
        if self.certificate_file is not None and other.certificate_file != self.certificate_file:
            return False
        if self.port != other.port:
            return False
        if not self.sameLocations(other):
            return False
        self.hostnames.update(other.hostnames)
        return True

class OpenRestyWebProxy(WebProxyInterface):
    '''
    WebProxyInterface class to handle the nginx web server
    '''
    def __init__(self, context):
        '''
        Constructor

        Initialise the nginx WebProxyInterface class.
        '''
        super().__init__(context)
        for directory in [
            context.getConfigVar('5gms_as.nginx', 'client_body_temp'),
            context.getConfigVar('5gms_as.nginx', 'proxy_temp'),
            context.getConfigVar('5gms_as.nginx', 'fastcgi_temp'),
            context.getConfigVar('5gms_as.nginx', 'uwsgi_temp'),
            context.getConfigVar('5gms_as.nginx', 'scgi_temp'),
            os.path.dirname(context.getConfigVar('5gms_as.nginx', 'pid_path', '')),
            ]:
            if directory is not None and len(directory) > 0 and not os.path.isdir(directory):
                old_umask = os.umask(0)
                try:
                    os.makedirs(directory, mode=0o755)
                finally:
                    os.umask(old_umask)

    __nginx = None
    __last_nginx_check = None

    @classmethod
    def isPresent(cls):
        '''
        Check if nginx is present in the system
        '''
        now = datetime.datetime.now()
        if cls.__nginx is None or cls.__last_nginx_check is None or cls.__last_nginx_check + datetime.timedelta(seconds=5) < now:
            # Only recheck if its been more than 5 seconds after the last check
            cls.__last_nginx_check = now
            cls.__nginx = find_executable_on_path("nginx", verify=cls.__ensure_modules, extra_paths=['/usr/local/openresty/nginx/sbin'])
            if cls.__nginx is not None:
                logging.getLogger(cls.__name__).info(f"Found nginx executable supporting LUA at {cls.__nginx}")
        return cls.__nginx is not None

    @classmethod
    def name(cls):
        '''
        Return nginx name
        '''
        return "openresty"

    def refusedRewriteRule(self, request_path_pattern: str, mapped_path: str) -> Optional[str]:
        '''Why nginx cannot load a path rewrite rule, or None when it can

        The rule is written as it goes into the configuration (OpenRestyLocationConfig) into a configuration file of its own that has nothing else, which the
        nginx of the AS tests (nginx -t); the running configuration is not touched. nginx reads a regular expression with the library that it was built with
        (PCRE or PCRE2), which does not accept all that the regular expression module of the AS accepts. Only a refusal of the regular expression counts: a test
        that fails for another reason, or one that cannot be run, tells nothing about the rule.
        '''
        if self.__class__.__nginx is None and not self.isPresent():
            return None
        probe = OpenRestyLocationConfig(self._context, '/m4d/probe/', '', 'probe')
        if not probe.addRewriteRule(request_path_pattern, mapped_path):
            return None
        (rule_regex, replace) = probe.rewrite_rules[0]
        with tempfile.TemporaryDirectory(prefix='as-rule-') as directory:
            config = os.path.join(directory, 'nginx.conf')
            with open(config, 'w') as fh:
                fh.write(f'pid {directory}/nginx.pid;\nevents {{}}\nhttp {{\n  server {{\n    listen 127.0.0.1:1;\n    location / {{\n'
                         f'      rewrite "{nginx_quoted(rule_regex)}" "{nginx_quoted_replacement(replace)}" break;\n    }}\n  }}\n}}\n')
            try:
                tested = subprocess.run([self.__class__.__nginx, '-t', '-p', directory, '-c', config, '-e', os.path.join(directory, 'error.log')],
                                        capture_output=True, text=True, timeout=10)
            except (OSError, subprocess.SubprocessError) as err:
                self.log.warning('The rewrite rule could not be tested with nginx: %s', err)
                return None
        if tested.returncode == 0:
            return None
        found = regex.search(r'pcre2?_compile\(\) failed: (.*?) in "', tested.stderr)
        return found.group(1) if found else None

    async def writeConfiguration(self):
        '''
        Write out the nginx configuration file

        Converts the ContentHostingConfigurations from the AS context to an
        nginx configuration file.

        Return True if it the configuration could be generated and writted to a
               file.
        '''
        config_file = self._context.getConfigVar('5gms_as.nginx','config_file')
        resolvers = self._context.getConfigVar('5gms_as.nginx','resolvers')
        http_port = self._context.getConfigVar('5gms_as','http_port')
        error_log_path = self._context.getConfigVar('5gms_as','error_log')
        access_log_path = self._context.getConfigVar('5gms_as','access_log')
        pid_path = self._context.getConfigVar('5gms_as.nginx','pid_path')
        client_body_tmp = self._context.getConfigVar('5gms_as.nginx','client_body_temp')
        proxy_cache_path = self._context.getConfigVar('5gms_as','cache_dir')
        proxy_temp_path = self._context.getConfigVar('5gms_as.nginx','proxy_temp')
        fastcgi_temp_path = self._context.getConfigVar('5gms_as.nginx','fastcgi_temp')
        uwsgi_temp_path = self._context.getConfigVar('5gms_as.nginx','uwsgi_temp')
        scgi_temp_path = self._context.getConfigVar('5gms_as.nginx','scgi_temp')
        nginx_module_includes = '\n'.join([f'include\t{p}/*.conf;' for p in ['/usr/share/nginx/modules'] if os.path.isdir(p)])
        mime_types_file = 'mime.types'
        mime_types_candidates = ['/usr/local/openresty/nginx/conf/mime.types', '/etc/nginx/mime.types']
        if self.__class__.__nginx is None:
            self.isPresent()
        nginx_executable = self.__class__.__nginx
        if nginx_executable:
            # <prefix>/sbin/nginx has its configuration in <prefix>/conf: the web proxy that the AS found is not necessarily the one installed under
            # /usr/local/openresty, and the mime.types of its own installation goes before the fixed locations
            mime_types_candidates.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(nginx_executable))), 'conf', 'mime.types'))
        for mtf in mime_types_candidates:
            if os.path.isfile(mtf):
                mime_types_file = mtf
                self.log.info(f"Found mime.types file at {mime_types_file}")
                break
        else:
            self.log.error("Could not find the mime.types file")
            raise FileNotFoundError
        scriptdir = os.path.dirname(os.path.abspath(__file__))

        cmcd_collector_url = self._context.getConfigVar('5gms_as', 'cmcd_collector_url', '')
        cmcd_timeout_ms = self._context.getConfigVar('5gms_as', 'cmcd_timeout_ms', '')
        cmcd_lua_dir = self._context.getConfigVar('5gms_as', 'cmcd_lua_dir', '')
        # the Unix socket on which the CMCD information of M4d requests is handed to the reporter of the AS (reference point M3d); empty: off
        m3d_samples_socket = m3d.samples_socket_path(self._context)

        # Create caching directives if we have a cache dir configured
        proxy_cache_path_directive = ''
        if proxy_cache_path is not None and len(proxy_cache_path) > 0:
            # nginx removes an entry that was not used for 10 minutes unless told otherwise, which would cut short the minimum caching period
            # of the caching configuration (TS 26.510 V19.2.0 clause 8.8.3.1, maxAge): the idle limit is configurable and long by default
            cache_inactive = self._context.getConfigVar('5gms_as', 'cache_inactive', '30d')
            proxy_cache_path_directive = 'proxy_cache_path %s levels=1:2 use_temp_path=on keys_zone=cacheone:10m inactive=%s;'%(proxy_cache_path, cache_inactive)

        # The nginx worker processes write the objects of the push ingest. When the AS runs as root they run as the user that the nginx build names
        # (nobody by default), so the directories that the AS creates are given to that user and the configuration names it
        worker = self._workerIdentity()
        user_directive = 'user %s %s;\n' % (worker[0], worker[1]) if worker is not None else ''

        # DASH-IF Live Media Ingest clause 5.3, point 5a: a publishing point that is not available (a host name that has none, or a deactivated
        # Content Hosting Configuration) gets 404 for the methods of the protocol that the static default server would refuse with 405
        default_server_extra = ''
        if any(Context.isPushIngest(self._context.findContentHostingConfigurationByProvisioningSession(psid)) for psid in self._context.getProvisioningSessionIds()) \
                or len(self._context.getContentPublishingConfigurationIds()) > 0:
            default_server_extra = '    if ($request_method ~ ^(PUT|DELETE)$) {\n      return 404;\n    }\n'

        # Create the server configurations from the CHCs
        server_configs: Dict[Tuple[str,Optional[str]], OpenRestyServerConfig] = {}
        for provisioning_session_id in self._context.getProvisioningSessionIds():
            if not self._context.isContentHostingConfigurationActive(provisioning_session_id):
                # a deactivated Content Hosting Configuration stays configured but is not served at M4 (TS 26.512 clause 4.5.4.7)
                continue
            i = self._context.findContentHostingConfigurationByProvisioningSession(provisioning_session_id)
            push = Context.isPushIngest(i)
            if not push and (i.ingest_configuration.mode != 'PULL' or i.ingest_configuration.protocol not in INGEST_PULL_PROTOCOLS + (INGEST_LOW_LATENCY_PULL_PROTOCOL,)):
                self.log.error("Can only handle http-pull and DASH-IF push sources at present")
                return False
            downstream_origin = i.ingest_configuration.base_url
            if downstream_origin is None:
                self.log.error("Configuration must have an ingestConfiguration.baseURL")
                return False
            if not isinstance(downstream_origin, str):
                downstream_origin = str(downstream_origin)
            # an AbsoluteUrl may have a query (TS 26.510 clause 8.8.3.1): it is kept apart from the path prefix of the origin URL
            downstream_origin, _, downstream_query = downstream_origin.partition('?')
            if downstream_origin[-1] == '/':
                downstream_origin = downstream_origin[:-1]
            if push:
                # TS 26.512 V19.3.0 clause 8.3: this AS is the receiving entity at the ingest baseURL that the 5GMSd AF set; its host name gets a server
                # of its own (as the host of the baseURL says), on the HTTP port like the M4d locations that have no Server Certificate
                token = encode_resource_id(provisioning_session_id)
                chc_dir = os.path.join(self._context.ingestDir(), token)
                ingest_url = urlparse(str(i.ingest_configuration.base_url))
                ingest_key = (ingest_url.hostname, None)
                if ingest_key not in server_configs:
                    server_configs[ingest_key] = OpenRestyServerConfig(self._context, {ingest_url.hostname}, proxy_cache_path is not None, None)
                ingest = OpenRestyPushIngestConfig(self._context, unquote(ingest_url.path or '/'), provisioning_session_id, chc_dir,
                                                   i.ingest_configuration.protocol)
                self._makeIngestDirectory(self._context.ingestDir(), worker, token)
            for dc in i.distribution_configurations:
                # TS 26.510 V19.2.0 table 8.8.3.3-1: content distributed exclusively via a supplementary network is not available at M4
                # implementation choice (the specification is silent how the MBSTF ingests it then): a distribution of an MBS User Service that exists in the MBSF
                # is served to the addresses of the MBSTF (option mbstf_addresses) and to nobody else
                mbstf_only = []
                if any(n.distribution_mode == 'MODE_EXCLUSIVE' for n in dc.supplementary_distribution_networks or []):
                    delivery = self._context.mbsDelivery(provisioning_session_id).get(dc.distribution_id, {})
                    if delivery.get('state') == 'PROVISIONED' and all(n.distribution_network_type == mbs_delivery.MBS for n in dc.supplementary_distribution_networks):
                        mbstf_only = self._context.mbstfAddresses()
                    if not mbstf_only:
                        continue
                if dc.mode == 'PUSH':
                    # TS 26.510 table 8.8.3.1-1: no service location; this AS pushes every object to the downstream AS at the baseURL, by the mapped path
                    push_rules = OpenRestyLocationConfig(self._context, ingest.path_prefix, '', provisioning_session_id)
                    for rr in dc.path_rewrite_rules or []:
                        if not push_rules.addRewriteRule(rr.request_path_pattern, rr.mapped_path):
                            return False
                    # table 8.8.3.1-1 certificateId: presented as a client certificate to the downstream AS (only a TLS connection has a handshake)
                    push_certificate = self._context.getCertificateFilename(dc.certificate_id) if dc.certificate_id is not None and str(dc.base_url).startswith('https:') else None
                    ingest.addPushDistribution(str(dc.base_url), push_rules.rewrite_rules, None, push_certificate)
                    continue
                certificate_filename = None
                if dc.certificate_id is not None:
                    certificate_filename = self._context.getCertificateFilename(dc.certificate_id)
                sk = (dc.canonical_domain_name, certificate_filename)
                if sk not in server_configs:
                    server_configs[sk] = OpenRestyServerConfig(self._context, {dc.canonical_domain_name}, proxy_cache_path is not None, certificate_filename)
                if dc.domain_name_alias is not None:
                    dsk = (dc.domain_name_alias, certificate_filename is not None)
                    if dsk not in server_configs:
                        server_configs[dsk] = OpenRestyServerConfig(self._context, {dc.domain_name_alias}, proxy_cache_path is not None, certificate_filename)
                # implementation choice, text silent, see AS audit O-21 (no CR): only the path of the distribution baseURL is used; its scheme and port are
                # not (the AS serves at its own ports, TS 26.512 clause 6.0.2.2 names the defaults), and a mismatch does not refuse the configuration
                base_url = urlparse(str(dc.base_url))
                # nginx matches a location against the decoded request path (the path of a push ingest baseURL and of an egest baseURL are decoded too)
                m4d_path_prefix = unquote(base_url.path)
                if m4d_path_prefix[0] != '/':
                    m4d_path_prefix = '/' + m4d_path_prefix
                if m4d_path_prefix[-1] != '/':
                    m4d_path_prefix += '/'
                if push:
                    # the objects of this distribution configuration are the files below its directory, put there by the ingest endpoint
                    dist_dir = os.path.join(chc_dir, 'dist-' + encode_resource_id(dc.distribution_id))
                    self._makeIngestDirectory(self._context.ingestDir(), worker, token, 'dist-' + encode_resource_id(dc.distribution_id))
                    # TS 26.510 table 8.8.3.1-1: for push-based ingest the rules compare the upload request path (as for the pull rules: the path
                    # after the baseURL of the endpoint) and the mapped path is the path of the distribution URL
                    # implementation choice, text silent about the base of the comparison (8.2 says the remainder after the baseURL, 8.3 says nothing,
                    # table 8.8.3.1-1 says the upload request path), see AS audit O-30 (no CR): the same base as for pull
                    rules_locn = OpenRestyLocationConfig(self._context, ingest.path_prefix, '', provisioning_session_id)
                    for rr in dc.path_rewrite_rules or []:
                        if not rules_locn.addRewriteRule(rr.request_path_pattern, rr.mapped_path):
                            return False
                    ingest.addDistribution(dist_dir, rules_locn.rewrite_rules)
                    # TS 26.501 clause 5.12.3: the MBSTF ingests the content from this AS by push mode when the MBSF assigned an ingest endpoint
                    mbs_ingest = self._context.mbsDelivery(provisioning_session_id).get(dc.distribution_id, {})
                    if mbs_ingest.get('state') == 'PROVISIONED' and mbs_ingest.get('ingestUrl'):
                        ingest.addPushDistribution(mbs_ingest['ingestUrl'], rules_locn.rewrite_rules, 'PUT')
                    locn = OpenRestyPushLocationConfig(self._context, m4d_path_prefix, provisioning_session_id, dist_dir)
                else:
                    locn = OpenRestyLocationConfig(self._context, m4d_path_prefix, downstream_origin, provisioning_session_id, downstream_query,
                                                   i.ingest_configuration.protocol == INGEST_LOW_LATENCY_PULL_PROTOCOL)
                    if dc.path_rewrite_rules is not None:
                        for rr in dc.path_rewrite_rules:
                            if not locn.addRewriteRule(rr.request_path_pattern, rr.mapped_path):
                                return False
                # TS 26.512 V19.3.0 clause 4.2 and TS 26.501 V19.4.0 clause 5.2.5.1: the content is processed as the Content Preparation Template says
                processing = self._context.contentProcessing(dc.content_preparation_template_id)
                # TS 26.501 clause 5.12.4.1 step 3: the manifest is modified under the direction of the 5GMSd AF (see mbs_delivery.py)
                mbs_mode = next((n.distribution_mode for n in dc.supplementary_distribution_networks or [] if n.distribution_network_type == mbs_delivery.MBS), None)
                mbs = mbs_delivery.processing(self._context.mbsDelivery(provisioning_session_id).get(dc.distribution_id), mbs_mode, str(dc.base_url))
                if mbs is not None:
                    processing = dict(processing or {'replacements': []}, mbs=mbs)
                locn.setProcessing(processing)
                if mbstf_only:
                    locn.setAllowedSources(mbstf_only)
                for cc in dc.caching_configurations or []:
                    if not locn.addCachingRule(cc.url_pattern_filter, cc.caching_directives.no_cache, cc.caching_directives.max_age, cc.caching_directives.status_code_filters):
                        return False
                if dc.url_signature is not None and not locn.setUrlSignature(dc.url_signature):
                    return False
                if dc.geo_fencing is not None:
                    locn.setGeoFencing(dc.geo_fencing)
                if dc.domain_name_alias is not None:
                    locn.addCorsAlias(dc.domain_name_alias)
                server_configs[sk].addLocation(locn)
                if dc.domain_name_alias is not None:
                    server_configs[dsk].addLocation(locn)
            if push:
                server_configs[ingest_key].addLocation(ingest)
        # TS 26.512 V19.3.0 clause 4.5.5: the Content Publishing Configurations (contribution at M4u or M10u, egest at M2u or M10u)
        if not self._addPublishingConfigurations(server_configs, proxy_cache_path is not None, worker):
            return False
        changed = True
        while changed:
            changed = False
            keys = list(server_configs.keys())
            for i in range(len(keys)):
                if changed:
                    break
                for j in range(i+1, len(keys)):
                    if server_configs[keys[i]].mergeServer(server_configs[keys[j]]):
                        changed = True
                        del server_configs[keys[j]]
                        break
        config = ''
        status_maps_by_name: Dict[str, str] = {}
        http3 = self._http3Enabled()
        for svr in server_configs.values():
            svr.http3 = http3
            config += await svr.config(2)
            config += '\n'
            for locn in svr.locations.values():
                status_maps_by_name.update(locn.status_maps())
        server_configs = config
        status_maps = ''.join(status_maps_by_name[name] for name in sorted(status_maps_by_name))
        try:
            # Try to write out the configuration file using nginx.conf.tmpl as
            # a template for the configuration file.
            with open(config_file, 'w') as conffile:
                with importlib.resources.open_text(__package__,'nginx.conf.tmpl') as template:
                    for line in template:
                        conffile.write(line.format(**locals()))
        except:
            raise
        return True

    def _addPublishingConfigurations(self, server_configs: Dict[Tuple[str,Optional[str]], OpenRestyServerConfig], use_cache: bool, worker: Optional[Tuple[str, str, int, int]]) -> bool:
        '''Add the servers and locations of the active Content Publishing Configurations (TS 26.512 V19.3.0 clause 4.5.5) to the server configurations

        A contribution by push (clause 10.4.2) is received at its baseURL by the push ingest endpoint of the web proxy; the objects are kept below the
        publishing directory and served at the egest baseURL (clause 8.5). Returns False if a configuration cannot be written.
        '''
        ctx = self._context
        for resource_id, cpc in ctx.contentPublishingConfigurations().items():
            token = publishing_token(resource_id)
            name = encode_resource_id(resource_id)
            egest = cpc.egest_configuration
            egest_url = urlparse(str(egest.base_url))
            contributions = Context.publishingContributions(cpc)
            # TS 26.512 clauses 8.5 and 8.6: the contributed media segments are processed as the Content Preparation Template(s) say before they are published
            processing = ctx.publishingProcessing(cpc)
            store = os.path.join(ctx.publishingDir(), name)
            objects = os.path.join(store, 'objects')
            meta = os.path.join(store, 'meta')
            pulled = [contribution for contribution, mode in contributions if mode == 'PULL']
            if pulled:
                # clause 8.5 and TS 26.510 clause 5.2.9.2 (service chaining by pull): what is requested at the egest baseURL is pulled from the contribution
                # baseURL, which is the egest baseURL of the downstream AS; the certificate of the contribution is presented to it as a client certificate
                contribution = pulled[0]
                base = urlparse(str(contribution.base_url))
                certificate_filename = ctx.getCertificateFilename(contribution.certificate_id) if contribution.certificate_id is not None else None
                locn = OpenRestyLocationConfig(ctx, unquote(egest_url.path or '/'), str(contribution.base_url), resource_id,
                                               low_latency=egest.protocol == EGEST_LOW_LATENCY_PULL_PROTOCOL, token=token, cmcd=False,
                                               client_certificate=certificate_filename if base.scheme == 'https' else None, server_name=base.scheme == 'https')
                locn.setProcessing(processing)
                for cc in egest.caching_configurations or []:
                    if not locn.addCachingRule(cc.url_pattern_filter, cc.caching_directives.no_cache, cc.caching_directives.max_age, cc.caching_directives.status_code_filters):
                        return False
                ekey = (egest_url.hostname, None)
                if ekey not in server_configs:
                    server_configs[ekey] = OpenRestyServerConfig(ctx, {egest_url.hostname}, use_cache, None)
                server_configs[ekey].addLocation(locn)
                continue
            if egest.mode == 'PULL':
                # the objects that the contributions put in the store are served by pull at the egest baseURL
                self._makeIngestDirectory(ctx.publishingDir(), worker, name, 'objects')
                self._makeIngestDirectory(ctx.publishingDir(), worker, name, 'meta')
                locn = OpenRestyPushLocationConfig(ctx, unquote(egest_url.path or '/'), resource_id, objects, token=token, cmcd=False, meta_dir=meta)
                locn.setProcessing(processing)
                for cc in egest.caching_configurations or []:
                    if not locn.addCachingRule(cc.url_pattern_filter, cc.caching_directives.no_cache, cc.caching_directives.max_age, cc.caching_directives.status_code_filters):
                        return False
                ekey = (egest_url.hostname, None)
                if ekey not in server_configs:
                    server_configs[ekey] = OpenRestyServerConfig(ctx, {egest_url.hostname}, use_cache, None)
                server_configs[ekey].addLocation(locn)
            for contribution, mode in contributions:
                certificate_filename = ctx.getCertificateFilename(contribution.certificate_id) if contribution.certificate_id is not None else None
                base = urlparse(str(contribution.base_url))
                hostnames = {contribution.canonical_domain_name} | ({contribution.domain_name_alias} if contribution.domain_name_alias is not None else set())
                key = (contribution.canonical_domain_name, certificate_filename)
                if key not in server_configs:
                    server_configs[key] = OpenRestyServerConfig(ctx, hostnames, use_cache, certificate_filename)
                else:
                    server_configs[key].hostnames.update(hostnames)
                # nginx makes the temporary directory below the store (one level, no parents): the store exists whatever the mode of the egest
                self._makeIngestDirectory(ctx.publishingDir(), worker, name)
                ingest = OpenRestyPushIngestConfig(ctx, unquote(base.path or '/'), resource_id, store, CONTRIBUTION_PROTOCOL, token=token)
                ingest.streamer_entry = True
                if contribution.entry_point is not None:
                    ingest.setEntryPoint(str(contribution.entry_point.relative_path), contribution.entry_point.content_type)
                if egest.mode == 'PULL':
                    ingest.addDistribution(objects, [], meta)
                else:
                    # clause 8.6: each media resource is published at the egest baseURL in place of the contribution baseURL, the entry point document that
                    # was contributed at the path that the egest entry point names (the object keeps its URL below the base otherwise), by HTTP PUT (clause 5.1)
                    rules: List[Tuple[str, str]] = []
                    contributed, published = contribution.entry_point, egest.entry_point
                    if contributed is not None and published is not None and contributed.relative_path != published.relative_path:
                        rules.append(('^' + regex.escape(ingest.path_prefix + unquote(contributed.relative_path)) + '$',
                                      (ingest.path_prefix + unquote(published.relative_path)).replace('$', '$$')))
                    ingest.addPushDistribution(str(egest.base_url), rules, 'PUT', processing=processing)
                server_configs[key].addLocation(ingest)
        return True

    @classmethod
    def _nginxBuildOptions(cls) -> Optional[str]:
        '''The output of nginx -V (the version and the configure arguments of the build), None if there is no nginx'''
        if cls.__nginx is None:
            return None
        return subprocess.run([cls.__nginx, '-V'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, shell=False).stdout.decode('utf-8', 'replace')

    def _http3Enabled(self) -> bool:
        '''Whether the servers with a certificate get HTTP/3 endpoints: the option http3 is true and the build of the web proxy has the module'''
        option = self._context.getConfigVar('5gms_as', 'http3', 'false')
        if str(option).strip().lower() not in ('1', 'true', 'yes', 'on'):
            return False
        build = self._nginxBuildOptions()
        if build is None or '--with-http_v3_module' not in build:
            self.log.warning('The option http3 is set but the web proxy has no HTTP/3 module (nginx -V lists no --with-http_v3_module): no HTTP/3 endpoints')
            return False
        return True

    @classmethod
    def _workerIdentity(cls) -> Optional[Tuple[str, str, int, int]]:
        '''The user and group (names and identifiers) of the nginx worker processes if the AS runs as root, else None

        Only a master process that runs as root changes the user of its workers: the one of the --user and --group of the nginx build, nobody and its
        primary group if the build names none.
        '''
        if os.geteuid() != 0:
            return None
        user, group = 'nobody', None
        if cls.__nginx is not None:
            built = subprocess.run([cls.__nginx, '-V'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, shell=False).stdout.decode('utf-8', 'replace')
            for option in built.split():
                if option.startswith('--user='):
                    user = option[len('--user='):]
                elif option.startswith('--group='):
                    group = option[len('--group='):]
        account = pwd.getpwnam(user)
        group_entry = grp.getgrnam(group) if group else grp.getgrgid(account.pw_gid)
        return (account.pw_name, group_entry.gr_name, account.pw_uid, group_entry.gr_gid)

    @staticmethod
    def _makeIngestDirectory(root: str, worker: Optional[Tuple[str, str, int, int]], *parts: str) -> str:
        '''Create the directory root/parts... (mode 755) and, for an AS that runs as root, give the directories to the user of the nginx workers

        The workers create the directories of the objects below them (pushingest.lua), whatever user the AS runs as.
        '''
        path = root
        for part in (None,) + parts:
            if part is not None:
                path = os.path.join(path, part)
            os.makedirs(path, mode=0o755, exist_ok=True)
            if worker is not None:
                os.chown(path, worker[2], worker[3])
        return path

    async def tidyConfiguration(self):
        '''
        Tidy configuration files

        Delete the automatically generated nginx configuration.
        '''
        try:
            os.unlink(self._context.getConfigVar('5gms_as.nginx','config_file'))
        except FileNotFoundError:
            pass
        return True

    async def startDaemon(self):
        '''
        Start the nginx process

        Starts the nginx process in the foreground using the configuration
        written out using the writeConfiguration() method.
        '''
        cmd = self.__class__.__nginx
        if cmd is None:
            return False
        # Only include the command line arguments accepted by the local nginx
        cmd_line = self.__check_nginx_flags(cmd,[('-e',self._context.getConfigVar('5gms_as', 'error_log')), ('-c',self._context.getConfigVar('5gms_as.nginx','config_file')), ('-g','daemon off;')])
        return await self._startDaemon(cmd_line)

    async def wait(self):
        '''
        Wait for nginx process to exit

        Dumps the stdout and/or stderr from the process after exit.
        '''
        ret = await self._wait()
        if ret:
            out = self.daemonStdout()
            if self.daemonReturnCode() != 0:
                if out is not None:
                    self.log.info(out)
                err = self.daemonStderr()
                if err is not None:
                    self.log.error(self.daemonStderr())
            else:
                if out is not None:
                    self.log.info(out)
        else:
            err = self.daemonStderr()
            if err is not None:
                self.log.error(err)
        return ret

    async def reload(self):
        '''Reload nginx configuration

        This will remove the old config, write out the new config and signal
        the daemon to reload.
        '''
        if self.daemonRunning():
            if not await self.tidyConfiguration():
                return False
            if not await self.writeConfiguration():
                return False
            if not await self.signalDaemon(signal.SIGHUP):
                return False
        return True

    @staticmethod
    def __workerPids(master_pid):
        '''The process identifiers of the child processes (the workers) of the nginx master process, or None'''
        try:
            with open('/proc/%d/task/%d/children'%(master_pid, master_pid)) as children:
                return set(int(p) for p in children.read().split())
        except (OSError, ValueError):
            return None

    async def reloadAndWait(self, timeout: float = 5.0):
        '''Reload nginx and wait until all the worker processes of the old configuration have been replaced

        Returns True when the new configuration is in use for new connections, None if the reload failed and False
        if no worker process of the new configuration had been started after _timeout_ seconds (nginx kept the old
        configuration because it could not use the new one) or if the workers cannot be observed. If the workers of the
        new configuration run but some of the old ones are still there after _timeout_ seconds (they serve connections that
        were open at the reload and go when those are closed), the answer is a ReloadInProgress. The M3 operations
        report success only for True; those that (de)activate a configuration answer 202 for a ReloadInProgress. With no
        nginx process running nothing is in use: the configuration is written when nginx is started, so that is True.
        '''
        master = self.daemonPid()
        if master is None:
            return True
        before = self.__workerPids(master)
        if not await self.reload():
            return None
        if before is None:
            return False
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            now = self.__workerPids(master)
            if now and not (now & before):
                return True
            await asyncio.sleep(0.05)
        now = self.__workerPids(master)
        if now and not (now & before):
            return True
        if now and (now - before):
            return ReloadInProgress(lambda wait: self.__oldWorkersGone(master, before, wait))
        return False

    async def __oldWorkersGone(self, master: int, before: Set[int], timeout: float) -> bool:
        '''Wait until none of the worker processes in _before_ is left, at most _timeout_ seconds; True when they are all gone'''
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            now = self.__workerPids(master)
            if now is None or not (now & before):
                # a master process that cannot be observed any more is gone with its workers
                return True
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(0.05)

    async def purgeAll(self, provisioningSessionId: str) -> int:
        '''Purge all cache entries for the provisioning session and remove the objects that were pushed to it (TS 26.512 V19.3.0 clause 4.5.4.6)'''
        purged = await super().purgeAll(provisioningSessionId)
        shutil.rmtree(os.path.join(self._context.ingestDir(), encode_resource_id(provisioningSessionId)), ignore_errors=True)
        return purged

    async def purgeUsingRegex(self, provisioningSessionId: str, re: str) -> int:
        '''Purge the cache entries of the Content Hosting Configuration that match the regular expression, and the pushed objects that match it

        An object that was pushed at M2d (TS 26.512 V19.3.0 clause 8.3) is available at M4d until it is purged or replaced, so a purge removes the ones whose
        M4d request path matches (TS 26.510 V19.2.0 clause 5.2.8.6), and a request for one of them is answered with 404 until it is pushed again.
        Returns the number of cache entries and pushed objects purged.
        '''
        purged = await super().purgeUsingRegex(provisioningSessionId, re)
        return purged + self.__purgePushedObjects(provisioningSessionId, re)

    def __purgePushedObjects(self, provisioningSessionId: str, pattern: str) -> int:
        '''Remove the objects pushed to the distribution configurations of a Content Hosting Configuration whose M4d request path matches the expression

        The path is that of the M4d request URL, the path of the distribution baseURL and the path of the object below its directory (the mapped path),
        searched for in the same way as in the cache keys. Returns the number of objects removed; the expression is compiled before anything is removed.
        '''
        chc = self._context.findContentHostingConfigurationByProvisioningSession(provisioningSessionId)
        if chc is None or not Context.isPushIngest(chc):
            return 0
        comp_regex = regex.compile(pattern)
        timeout = float(self._context.getConfigVar('5gms_as', 'purge_regex_timeout', '1.0'))
        chc_dir = os.path.join(self._context.ingestDir(), encode_resource_id(provisioningSessionId))
        matching = []
        for dc in chc.distribution_configurations:
            if dc.mode == 'PUSH':
                continue
            path_prefix = unquote(urlparse(str(dc.base_url)).path or '/')
            if not path_prefix.startswith('/'):
                path_prefix = '/' + path_prefix
            if not path_prefix.endswith('/'):
                path_prefix += '/'
            dist_dir = os.path.join(chc_dir, 'dist-' + encode_resource_id(dc.distribution_id))
            for dirpath, _dirnames, filenames in os.walk(dist_dir):
                for filename in filenames:
                    object_path = os.path.join(dirpath, filename)
                    request_path = path_prefix + os.path.relpath(object_path, dist_dir).replace(os.sep, '/')
                    try:
                        found = comp_regex.search(request_path, timeout=timeout) is not None
                    except TimeoutError:
                        raise WebProxyRegexTimeout('The regular expression took longer than %s s on one pushed object' % timeout)
                    if found:
                        matching.append(object_path)
        for object_path in matching:
            try:
                os.remove(object_path)
            except FileNotFoundError:
                # gone meanwhile (a DELETE of the source of the object, or an overlapping purge): that object is purged
                pass
        return len(matching)

    async def purgeContentPublishing(self, resourceId: str, pattern: str) -> int:
        '''Purge the media resources of a Content Publishing Configuration whose URL matches the regular expression (TS 26.512 V19.3.0 clause 4.5.5.9)

        The URL is the path of the media resource at the egest baseURL (TS 26.510 V19.2.0 clause 5.2.9.6: the media resource URLs), as the pattern of a
        purge of a Content Hosting Configuration is searched for in the path of the request URL (the expression is not anchored). A purged media
        resource is no longer available at the egest baseURL: a request for it gets 404 (clause 5.2.9.6: "410 (Gone) HTTP response or else a 404").
        Returns the number of media resources purged.
        '''
        cpc = self._context.findContentPublishingConfiguration(resourceId)
        comp_regex = regex.compile(pattern)
        timeout = float(self._context.getConfigVar('5gms_as', 'purge_regex_timeout', '1.0'))
        count = 0
        if cpc is not None and cpc.egest_configuration.mode == 'PULL':
            prefix = unquote(urlparse(str(cpc.egest_configuration.base_url)).path or '/')
            if not prefix.endswith('/'):
                prefix += '/'
            root = os.path.join(self._context.publishingDir(), encode_resource_id(resourceId), 'objects')
            for dirpath, dirnames, filenames in os.walk(root):
                for filename in filenames:
                    relative = os.path.relpath(os.path.join(dirpath, filename), root)
                    try:
                        found = comp_regex.search(prefix + relative, timeout=timeout) is not None
                    except TimeoutError:
                        raise WebProxyRegexTimeout('The regular expression took longer than %s s on one media resource' % timeout)
                    if found:
                        try:
                            os.remove(os.path.join(dirpath, filename))
                        except FileNotFoundError:
                            # gone meanwhile (an overlapping purge): that media resource is purged
                            pass
                        # and the lifetime that the source of the object gave it
                        try:
                            os.remove(os.path.join(self._context.publishingDir(), encode_resource_id(resourceId), 'meta', relative))
                        except OSError:
                            pass
                        count += 1
            # what the web proxy cached of the content that it pulled from a downstream AS
            count += await self.purgeUsingRegex(('publishing', resourceId), pattern)
        return count

    async def purgeContentPublishingAll(self, resourceId: str) -> int:
        '''Remove the content of a Content Publishing Configuration that is destroyed (TS 26.510 V19.2.0 clause 5.2.9.5): its cache entries and the contributed objects'''
        purged = await self._purge(key_filter=lambda psid, path: psid == ('publishing', resourceId))
        shutil.rmtree(os.path.join(self._context.publishingDir(), encode_resource_id(resourceId)), ignore_errors=True)
        return purged

    async def _getCacheFilesAndKeys(self) -> List[Tuple[str,str,str]]:
        self._context.appLog().debug('Getting NGINX cache entries...')
        proxy_cache_path = self._context.getConfigVar('5gms_as','cache_dir')
        result = []
        if proxy_cache_path is not None and len(proxy_cache_path) != 0:
            result = await traverse_directory_tree(proxy_cache_path, self.__add_cache_entry, result)
            #self._context.appLog().debug('Entries = %r', result)
        return result

    async def _postPurgeActions(self):
        self._context.appLog().debug('Sending HUP to NGINX...')
        await self.signalDaemon(signal.SIGHUP)

    async def __add_cache_entry(self, filename: str, isdir: bool, result: Any):
        #self._context.appLog().debug('nginx.__add_cache_entry(%r, %r, ...)', filename, isdir)
        if isdir:
            return result
        keyinfo = await self.__cache_entry_from_filename(filename)
        #self._context.appLog().debug('nginx.__add_cache_entry: keyinfo = %r', keyinfo)
        if keyinfo is not None:
            result += [keyinfo]
        return result

    async def __cache_entry_from_filename(self, filename: str) -> Optional[Tuple[str,str,str]]:
        #self._context.appLog().debug('nginx.__cache_entry_from_filename(%s)', filename)
        try:
            async with aiofiles.open(filename, mode='rb') as cachefile:
                data = await cachefile.read(4096)
            #self._context.appLog().debug('nginx.__cache_entry_from_filename: data = %r', data)
            key_start = data.index(b'\nKEY: ')
            #self._context.appLog().debug('nginx.__cache_entry_from_filename: key_start = %r', key_start)
            key_end = data.index(b'\n', key_start+1)
            #self._context.appLog().debug('nginx.__cache_entry_from_filename: key_end = %r', key_end)
            key = data[key_start+6:key_end]
            #self._context.appLog().debug('nginx.__cache_entry_from_filename: key = %r', key)
            (prov_sess, urlpath) = self.__key_to_prov_sess_and_url_path(key.decode('utf-8'))
        except Exception as err:
            self._context.appLog().error('nginx.__cache_entry_from_filename: exception occurred: %s', str(err))
            return None
        return (filename, prov_sess, urlpath)

    def __key_to_prov_sess_and_url_path(self, key: str) -> Tuple[str,str]:
        # the first separator ends the provisioning session identifier: the URL path may itself contain ":u="
        parts = key.split(':u=', 1)
        if len(parts) != 2:
            raise ValueError('cache key without a provisioning session: %r' % key)
        session = parts[0].split('|', 1)[-1]
        if session.startswith('cpc:'):
            # a Content Publishing Configuration (publishing_token()): no Content Hosting Configuration identifier is equal to this
            return (('publishing', decode_resource_id(session[len('cpc:'):])), parts[1])
        return (decode_resource_id(session), parts[1])

    @classmethod
    def __ensure_modules(cls, cmd):
        ret = subprocess.run([cmd,'-V'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)
        if ret.returncode == 0 and 'ngx_lua' in (ret.stdout.decode('utf-8')+ret.stderr.decode('utf-8')):
            return True
        return False

    def __check_nginx_flags(self,cmd,flags):
        '''Check if the command will take the command line flags

        Check "{cmd} -h" output to see if the flags are valid. Will return
        the command line with all valid flags.
        '''
        args = [cmd]
        ret = subprocess.run([cmd,'-h'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)
        if ret.returncode == 0:
            for line in (ret.stdout.decode('utf-8')+ret.stderr.decode('utf-8')).split('\n'):
                line = line.strip()
                for (flag,value) in flags:
                    if line[:len(flag)] == flag and line[len(flag)] in [' ','\t']:
                        args += [flag]
                        if value is not None:
                            args += [value]
        return args

# Register as a WebProxyInterface class with highest priority
add_web_proxy(OpenRestyWebProxy,1)