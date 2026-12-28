#!/usr/bin/python3
#
# 5G-MAG Reference Tools: 5GMS Application Server
# ===============================================
#
# File: server.py
# License: 5G-MAG Public License (v1.0)
# Author: David Waring
# Copyright: (C) 2022 British Broadcasting Corporation
#
# For full license terms please see the LICENSE file distributed with this
# program. If this file is missing then the license can be retrieved from
# https://drive.google.com/file/d/1cinCiA778IErENZ3JN52VFW-1ffHpx7Z/view
#
# This provides the server functions for the M3 API (Mas_Configuration, TS 26.512 clause 9)

from fastapi import Request
from .exceptions import ProblemException, NoProblemException
from .invalid_params import of_attributes
from .context import Context
from . import contentprocessing
from . import mbs_delivery
from . import media_stream_context
from .schema_checks import certificate_bundle_problem, content_hosting_configuration_min_items, content_hosting_configuration_value_problems, content_publishing_configuration_min_items, \
    content_publishing_configuration_value_problems, purge_form_problem
from .proxy_factory import WebProxyError, WebProxyRegexTimeout, ReloadInProgress
from .utils import encode_resource_id, MAX_ENCODED_RESOURCE_ID
from typing import Tuple

import asyncio
import base64
import binascii
import regex

class M3Server:
    '''
    M3 API handling methods

    This class contains methods that will be called by the OpenAPI generated code. The method names are the
    operationIds of the Mas_Configuration API (TS 26.512 V19.3.0 clause 9 and C.3A).

    This file needs to be kept synchronised with changes to the M3 API.
    '''
    def __init__(self):
        '''
        Constructor
        '''
        self.__context = None
        # the metrics reporting entity of the AS (reference point M3d), None when the AS does not report: the collected reports are part of the media stream context
        self.__reporter = None
        # the (de)activations that the web proxy has not finished, by (kind, resource identifier): see __change_under_way
        self.__changes = {}

    def setContext(self, context):
        '''
        Register an application context

        An application context can be registered which will then be accessible to the API callbacks
        '''
        self.__context = context

    def setReporter(self, reporter):
        '''Register the metrics reporting entity of the AS (None when the AS does not report at M3d)'''
        self.__reporter = reporter

    #### helpers ####
    def __ready(self, request):
        if self.__context is None:
            raise ProblemException(status_code=500, title='Server not finished initialisation', instance=request.url.path)
        return self.__context

    @staticmethod
    def __media_type(request):
        # the media type without parameters (TS 29.500 clause 5.2.7.2: content format), "" if there is no Content-Type header
        return request.headers.get('content-type', '').split(';')[0].strip().lower()

    @staticmethod
    async def __no_body(request):
        # the YAML (413) and clauses 4.5.x.2/4.5.4.8: no request body is allowed for this operation
        if len(await request.body()) > 0:
            raise ProblemException(status_code=413, title='Content Too Large', detail='No request body allowed', instance=request.url.path)

    __PEM_BLOCK = regex.compile(r'-----BEGIN ([A-Z0-9 ]+)-----\s*([A-Za-z0-9+/=\s]*?)\s*-----END \1-----')

    def __check_pem(self, request, body):
        '''Reject a body that is not a PEM bundle with at least one certificate and a private key (clauses 4.5.2.3 and 4.5.2.5)'''
        labels = []
        for match in self.__PEM_BLOCK.finditer(body or ''):
            try:
                der = base64.b64decode(''.join(match.group(2).split()), validate=True)
            except binascii.Error:
                der = b''
            if len(der) > 0 and der[0] == 0x30:
                labels.append(match.group(1))
        problem = None
        if 'CERTIFICATE' not in labels:
            problem = 'The PEM bundle has to contain an X.509 certificate'
        elif not any(label.endswith('PRIVATE KEY') for label in labels):
            problem = 'The PEM bundle has to contain the private key'
        else:
            # the structure is that of a certificate and a key; the web proxy has to be able to use them (it refuses its configuration otherwise)
            problem = certificate_bundle_problem(body)
        if problem is not None:
            raise ProblemException(status_code=400, title='Bad Request', detail=problem, instance=request.url.path, invalid_params=[{'param': 'body', 'reason': problem}])

    @staticmethod
    async def __reload_outcome(ctx, what):
        '''Reload the web proxy and give the outcome of reloadAndWait (True, False, None or a ReloadInProgress); an exception is False'''
        try:
            return await ctx.webProxy().reloadAndWait()
        except Exception as err:
            ctx.appLog().error("The web proxy could not be reloaded for %s: %s", what, err)
            return False

    @staticmethod
    async def __reload(ctx, what):
        '''Reload the web proxy; True only when the new configuration is in use (clauses 4.5.2.5, 4.5.4.3, 4.5.4.5 and 4.5.4.7: success is returned only for a configuration that is applied)

        A reload that fails, that raises an exception or that is not finished in time counts as not applied.
        '''
        return await M3Server.__reload_outcome(ctx, what) is True

    def __state_in_use(self, kind, resource_id, stored):
        '''The state that the web proxy serves: while a (de)activation is going on that is the one before it, otherwise the stored state'''
        change = self.__changes.get((kind, resource_id))
        return stored if change is None else change['previous']

    def __forget_change(self, kind, resource_id):
        change = self.__changes.pop((kind, resource_id), None)
        if change is not None:
            change['task'].cancel()

    def __change_under_way(self, ctx, kind, resource_id, previous, outcome):
        '''Keep a (de)activation that the web proxy has not finished and poll its end

        The new configuration is in use for new connections, but connections of the old one are still going on (a ReloadInProgress): clauses 4.5.4.7
        and 4.5.5.7 give 202 for it, and the state that is then polled (clauses 4.5.4.8 and 4.5.5.8) is the previous one until the old configuration is
        gone or until the time activation_settle_timeout (60 s by default) has passed, after which the new state is the one reported.
        '''
        self.__forget_change(kind, resource_id)
        timeout = float(ctx.getConfigVar('5gms_as', 'activation_settle_timeout', '60'))
        change = {'previous': previous}

        async def poll():
            try:
                gone = await outcome.settled(timeout)
            except asyncio.CancelledError:
                raise
            except Exception as err:
                ctx.appLog().error("The end of the reload for %s could not be observed: %s", resource_id, err)
                gone = False
            if self.__changes.get((kind, resource_id)) is change:
                del self.__changes[(kind, resource_id)]
                if gone:
                    ctx.appLog().info("The web proxy serves %s in its new state only", resource_id)
                else:
                    ctx.appLog().warning("Connections of the previous configuration of the web proxy are still open after %s s: %s is reported in its new state", timeout, resource_id)
        change['task'] = asyncio.ensure_future(poll())
        self.__changes[(kind, resource_id)] = change

    @staticmethod
    def __valid_id(resource_id):
        # TS 26.512 V19.3.0 clause 6.4.2: any string chosen by the AF; only what the file system of the AS cannot name is refused
        try:
            return 0 < len(encode_resource_id(resource_id)) <= MAX_ENCODED_RESOURCE_ID
        except UnicodeError:
            return False

    def __check_schema(self, request, content_hosting_configuration):
        '''Reject a Content Hosting Configuration that breaks a constraint the generated models do not enforce

        TS 29.500 clause 5.2.7.2: a request that does not comply with the schema is rejected with 400 (INVALID_MSG_FORMAT).
        '''
        if content_hosting_configuration is None:
            raise ProblemException(status_code=400, title='Bad Request', detail='The request body is missing', instance=request.url.path)
        problems = content_hosting_configuration_min_items(content_hosting_configuration) + \
            content_hosting_configuration_value_problems(content_hosting_configuration)
        if problems:
            problem = ProblemException(status_code=400, title='Bad Request', detail='The request does not comply with the schema', instance=request.url.path,
                                       invalid_params=of_attributes(problems))
            problem.object['cause'] = 'INVALID_MSG_FORMAT'
            raise problem

    @staticmethod
    async def __mbs_delivery(request, content_hosting_configuration):
        '''The direction of the Media AF for the delivery via MBS that the body has (see mbs_delivery.py); 400 if it cannot be acted on'''
        try:
            body = await request.json()
        except Exception:
            return {}
        try:
            return mbs_delivery.parse(body)
        except mbs_delivery.DeliveryProblem as err:
            problem = ProblemException(status_code=400, title='Bad Request', detail='The request does not comply with the schema', instance=request.url.path,
                                       invalid_params=[{'param': err.param, 'reason': err.reason}])
            problem.object['cause'] = 'INVALID_MSG_FORMAT'
            raise problem

    def __check_publishing_schema(self, request, content_publishing_configuration):
        '''Reject a Content Publishing Configuration that breaks a constraint the generated models do not enforce (TS 29.500 clause 5.2.7.2: 400, INVALID_MSG_FORMAT)'''
        if content_publishing_configuration is None:
            raise ProblemException(status_code=400, title='Bad Request', detail='The request body is missing', instance=request.url.path)
        problems = content_publishing_configuration_min_items(content_publishing_configuration) + \
            content_publishing_configuration_value_problems(content_publishing_configuration)
        if problems:
            problem = ProblemException(status_code=400, title='Bad Request', detail='The request does not comply with the schema', instance=request.url.path, invalid_params=problems)
            problem.object['cause'] = 'INVALID_MSG_FORMAT'
            raise problem

    def __check_id(self, request, af_resource_id):
        # the identifier is used in a file name (certificates, templates): the encoded form has to fit in one
        if not self.__valid_id(af_resource_id):
            raise ProblemException(status_code=400, title='Bad Request', detail='The resource identifier is not valid', instance=request.url.path,
                                   invalid_params=[{'param': '{afResourceId}', 'reason': 'The percent-encoded identifier is longer than %d characters' % MAX_ENCODED_RESOURCE_ID}])

    @staticmethod
    def __gone_or_missing(request, destroyed, what):
        # TS 26.512 clause 4.5.4.5 and others: 410 if the resource previously existed and was destroyed, otherwise 404
        if destroyed:
            raise ProblemException(status_code=410, title='%s Gone'%what, instance=request.url.path)
        raise ProblemException(status_code=404, title='%s Not Found'%what, instance=request.url.path)

    def missing_resource_problem(self, request):
        '''The 410 or 404 problem for a PUT or POST to a Content Hosting Configuration or certificate that does not exist, otherwise None

        The clauses 4.5.2.5, 4.5.4.5, 4.5.4.7, 4.5.4.9 and 4.5.5.5 to 4.5.5.9 name 410 and 404 for a resource that is not there; this is answered before the
        body is judged (media type, schema), like the PUT of a Content Preparation Template. The framework calls this when it rejects a body.
        '''
        ctx = self.__context
        parts = request.url.path.rstrip('/').split('/')
        if ctx is None or len(parts) < 4:
            return None
        if request.method == 'PUT' and parts[-2] == 'certificates':
            rid, have, destroyed, what = parts[-1], ctx.haveCertificate, ctx.wasCertificateDestroyed, 'Server Certificate'
        elif request.method == 'PUT' and parts[-2] == 'content-hosting-configurations':
            rid, have, destroyed, what = parts[-1], ctx.haveContentHostingConfiguration, ctx.wasContentHostingConfigurationDestroyed, 'Content Hosting Configuration'
        elif request.method == 'POST' and parts[-3] == 'content-hosting-configurations' and parts[-1] in ('active', 'purge'):
            rid, have, destroyed, what = parts[-2], ctx.haveContentHostingConfiguration, ctx.wasContentHostingConfigurationDestroyed, 'Content Hosting Configuration'
        elif request.method == 'PUT' and parts[-2] == 'content-publishing-configurations':
            rid, have, destroyed, what = parts[-1], ctx.haveContentPublishingConfiguration, ctx.wasContentPublishingConfigurationDestroyed, 'Content Publishing Configuration'
        elif request.method == 'POST' and parts[-3] == 'content-publishing-configurations' and parts[-1] in ('active', 'purge'):
            rid, have, destroyed, what = parts[-2], ctx.haveContentPublishingConfiguration, ctx.wasContentPublishingConfigurationDestroyed, 'Content Publishing Configuration'
        else:
            return None
        if not self.__valid_id(rid) or have(rid):
            return None
        try:
            self.__gone_or_missing(request, destroyed(rid), what)
        except ProblemException as problem:
            return problem

    #### Content Hosting Configurations (TS 26.512 clause 4.5.4) ####
    async def enumerate_content_hosting_configurations(self, request=None):
        '''M3 Handler for "GET .../content-hosting-configurations"

        Responds with a JSON array of Content Hosting Configuration resource identifiers (clause 4.5.4.2).
        '''
        ctx = self.__ready(request)
        await self.__no_body(request)
        ctx.appLog().info("Getting list of content hosting configurations...")
        return list(ctx.getProvisioningSessionIds())

    async def create_content_hosting_configuration(self, afResourceId, content_hosting_configuration, request=None):
        '''M3 Handler for "POST .../content-hosting-configurations/{afResourceId}" (clause 4.5.4.3)

        Content-Type: application/json
        Expects an ApplicationServerContentHostingConfiguration JSON object as the body.

        Responds with an empty body and 201, 409 if it exists, 400 if a referenced resource is invalid, 410 if it was
        destroyed before.
        '''
        ctx = self.__ready(request)
        self.__check_id(request, afResourceId)
        if self.__media_type(request) != 'application/json':
            raise ProblemException(status_code=415, title='Invalid media type', instance=request.url.path)
        self.__check_schema(request, content_hosting_configuration)
        direction = await self.__mbs_delivery(request, content_hosting_configuration)
        if ctx.haveContentHostingConfiguration(afResourceId):
            raise ProblemException(status_code=409, title='Content Hosting Configuration Already Exists', instance=request.url.path)
        if ctx.wasContentHostingConfigurationDestroyed(afResourceId):
            raise ProblemException(status_code=410, title='Content Hosting Configuration Gone', instance=request.url.path)
        ctx.appLog().info("Adding content hosting configuration %s..."%(afResourceId))
        try:
            ctx.addContentHostingConfiguration(afResourceId, content_hosting_configuration)
            ctx.setMbsDelivery(afResourceId, direction)
        except Context.ValueError as err:
            # a referenced resource is invalid: the resource stays uncreated
            raise ProblemException(status_code=400, title='Invalid Content Hosting Configuration', detail=str(err), instance=request.url.path,
                                   invalid_params=of_attributes([{'param': err.args[1], 'reason': err.args[0]}]))
        except Context.ConflictError as err:
            raise ProblemException(status_code=409, title='Content Hosting Configuration Conflicts With Another', detail=str(err), instance=request.url.path)
        except Context.ConfigError as err:
            raise ProblemException(status_code=500, title='Error in Content Hosting Configuration', detail=str(err), instance=request.url.path)
        wp = ctx.webProxy()
        # Start or reload the web proxy server; if the proxy cannot use the configuration it is not kept
        # (clause 4.5.4.3 for references that are invalid; for what the proxy cannot realise no clause: 500)
        try:
            if not wp.daemonRunning():
                ctx.appLog().info("Starting proxy daemon...")
                ok = await wp.writeConfiguration() and await wp.startDaemon()
            else:
                ctx.appLog().info("Reloading proxy daemon...")
                ok = await wp.reloadAndWait() is True
        except Exception as err:
            ctx.appLog().error("The web proxy could not use the Content Hosting Configuration %s: %s", afResourceId, err)
            ok = False
        if not ok:
            # a creation that is taken back is not a destruction: nothing is recorded
            ctx.deleteContentHostingConfiguration(afResourceId, record=False)
            ctx.forgetDestroyedContentHostingConfiguration(afResourceId)
            await self.__reload(ctx, afResourceId)
            raise ProblemException(status_code=500, title='Internal Server Error', detail='The web proxy cannot realise this Content Hosting Configuration', instance=request.url.path)
        raise NoProblemException(status_code=201, media_type='application/json', headers={'Location': str(request.url)})

    async def replace_content_hosting_configuration(self, afResourceId, content_hosting_configuration, request=None):
        '''M3 Handler for "PUT .../content-hosting-configurations/{afResourceId}" (clause 4.5.4.5)

        Responds with 200 and an empty body, 204 if unchanged, 400 if a referenced resource is invalid (state kept),
        410 if destroyed before, 404 if it never existed.
        '''
        ctx = self.__ready(request)
        self.__check_id(request, afResourceId)
        # clause 4.5.4.5: 410 or 404 for a resource that is not there, whatever the body is
        old_chc = ctx.findContentHostingConfigurationByProvisioningSession(afResourceId)
        if old_chc is None:
            self.__gone_or_missing(request, ctx.wasContentHostingConfigurationDestroyed(afResourceId), 'Content Hosting Configuration')
        self.__check_schema(request, content_hosting_configuration)
        direction = await self.__mbs_delivery(request, content_hosting_configuration)
        previous_direction = ctx.mbsDelivery(afResourceId)
        if old_chc == content_hosting_configuration and direction == previous_direction:
            raise NoProblemException(status_code=204, media_type='application/json')
        ctx.appLog().info("Updating content hosting configuration %s..."%(afResourceId))
        previous = old_chc
        try:
            if ctx.updateContentHostingConfiguration(afResourceId, content_hosting_configuration) is not True and direction == previous_direction:
                # the representation is identical to the current one although the objects differ (clause 4.5.4.5: a "no-op")
                raise NoProblemException(status_code=204, media_type='application/json')
            ctx.setMbsDelivery(afResourceId, direction)
        except Context.ValueError as err:
            raise ProblemException(status_code=400, title='Invalid Content Hosting Configuration', detail=str(err), instance=request.url.path,
                                   invalid_params=of_attributes([{'param': err.args[1], 'reason': err.args[0]}]))
        except Context.ConflictError as err:
            raise ProblemException(status_code=409, title='Content Hosting Configuration Conflicts With Another', detail=str(err), instance=request.url.path)
        except Context.ConfigError as err:
            raise ProblemException(status_code=500, title='Error in Content Hosting Configuration', detail=str(err), instance=request.url.path)
        if not await self.__reload(ctx, afResourceId):
            # the update is not kept: the state is the one immediately before the operation
            ctx.updateContentHostingConfiguration(afResourceId, previous)
            ctx.setMbsDelivery(afResourceId, previous_direction)
            await self.__reload(ctx, afResourceId)
            raise ProblemException(status_code=500, title='Internal Server Error', detail='The web proxy cannot realise this Content Hosting Configuration', instance=request.url.path)
        raise NoProblemException(status_code=200, media_type='application/json')

    async def destroy_content_hosting_configuration(self, afResourceId, request=None):
        '''M3 Handler for "DELETE .../content-hosting-configurations/{afResourceId}" (clause 4.5.4.6)

        Responds with 204; 410 if destroyed before, 404 if it never existed.
        '''
        ctx = self.__ready(request)
        await self.__no_body(request)
        self.__check_id(request, afResourceId)
        if not ctx.haveContentHostingConfiguration(afResourceId):
            self.__gone_or_missing(request, ctx.wasContentHostingConfigurationDestroyed(afResourceId), 'Content Hosting Configuration')
        # implementation choice, two texts conflict, see CR-040 and AS audit O-7: table 9.4.2-1 calls the destruction of a configuration that another one
        # refers to an error, clause 4.5.4.6 (the operation) lists none and gives no status for it; the clause of the operation wins, so it is destroyed
        ctx.appLog().info("Deleting content hosting configuration %s..."%(afResourceId))
        wp = ctx.webProxy()
        try:
            ctx.deleteContentHostingConfiguration(afResourceId)
        except OSError as err:
            # the configuration is still there and is not recorded as destroyed (Context.__delContentHostingConfiguration)
            ctx.appLog().error("The Content Hosting Configuration %s could not be destroyed: %s", afResourceId, err)
            raise ProblemException(status_code=500, title='Internal Server Error', detail='The Content Hosting Configuration cannot be destroyed', instance=request.url.path)
        self.__forget_change('hosting', afResourceId)
        # the resource is destroyed from here on (a later request gets 410); a proxy that cannot follow is reported, and the
        # next reload brings it in line because its configuration is written from the stored state
        try:
            await wp.purgeAll(afResourceId)
            reloaded = await wp.reloadAndWait() is True
        except Exception as err:
            ctx.appLog().error("The web proxy could not release the Content Hosting Configuration %s: %s", afResourceId, err)
            reloaded = False
        if not reloaded:
            raise ProblemException(status_code=500, title='Internal Server Error', detail='The Content Hosting Configuration is destroyed but the web proxy could not release it', instance=request.url.path)
        raise NoProblemException(status_code=204, media_type='application/json')

    async def interrogate_content_hosting_configuration_state(self, afResourceId, request=None):
        '''M3 Handler for "GET .../content-hosting-configurations/{afResourceId}/active" (clause 4.5.4.8)

        Responds with 200 and a JSON boolean (true for active); 410 if destroyed before, 404 if it never existed.
        '''
        ctx = self.__ready(request)
        self.__check_id(request, afResourceId)
        await self.__no_body(request)
        if not ctx.haveContentHostingConfiguration(afResourceId):
            self.__gone_or_missing(request, ctx.wasContentHostingConfigurationDestroyed(afResourceId), 'Content Hosting Configuration')
        return self.__state_in_use('hosting', afResourceId, ctx.isContentHostingConfigurationActive(afResourceId))

    async def modify_content_hosting_configuration_state(self, afResourceId, body, request=None):
        '''M3 Handler for "POST .../content-hosting-configurations/{afResourceId}/active" (clause 4.5.4.7)

        The body is a single JSON boolean, true for active. 204 when the web proxy uses the new state (also when it is in the requested state already),
        202 with an empty body when the web proxy serves new connections in the new state but connections of the old configuration are still going on
        (the state that is polled is the one in use until they are gone, see __change_under_way).
        410 if destroyed before, 404 if it never existed, 400 if the body is not a boolean, 415 if it is not application/json.
        '''
        ctx = self.__ready(request)
        self.__check_id(request, afResourceId)
        if not ctx.haveContentHostingConfiguration(afResourceId):
            self.__gone_or_missing(request, ctx.wasContentHostingConfigurationDestroyed(afResourceId), 'Content Hosting Configuration')
        if self.__media_type(request) != 'application/json':
            raise ProblemException(status_code=415, title='Invalid media type', instance=request.url.path)
        # the clause asks for a single JSON boolean: the framework would also accept strings such as "yes", so the body is read again
        try:
            desired = await request.json()
        except ValueError:
            desired = None
        if not isinstance(desired, bool):
            raise ProblemException(status_code=400, title='Bad Request', detail='The request body has to be a JSON boolean', instance=request.url.path)
        if ctx.setContentHostingConfigurationActive(afResourceId, desired):
            ctx.appLog().info("Content hosting configuration %s is now %s"%(afResourceId, 'active' if desired else 'inactive'))
            outcome = await self.__reload_outcome(ctx, afResourceId)
            if isinstance(outcome, ReloadInProgress):
                self.__change_under_way(ctx, 'hosting', afResourceId, not desired, outcome)
                raise NoProblemException(status_code=202, media_type='application/json')
            if outcome is not True:
                # the stored state follows what the proxy serves
                ctx.setContentHostingConfigurationActive(afResourceId, not desired)
                await self.__reload(ctx, afResourceId)
                raise ProblemException(status_code=500, title='Internal Server Error', detail='The web proxy could not be reloaded', instance=request.url.path)
            self.__forget_change('hosting', afResourceId)
        elif ('hosting', afResourceId) in self.__changes:
            # the web proxy is still changing to this state
            raise NoProblemException(status_code=202, media_type='application/json')
        raise NoProblemException(status_code=204, media_type='application/json')

    async def purge_content_hosting_cache(self, afResourceId, pattern, value=None, request=None):
        '''M3 Handler for "POST .../content-hosting-configurations/{afResourceId}/purge" (clause 4.5.4.9)

        Body: application/x-www-form-urlencoded with one key-value pair, pattern=<regular expression>.

        Responds with 200 and the number of cache entries purged, 204 if none, 400 if the body or the expression is
        malformed, 410 if the configuration was destroyed, 404 if it never existed.
        '''
        ctx = self.__ready(request)
        self.__check_id(request, afResourceId)
        if not ctx.haveContentHostingConfiguration(afResourceId):
            self.__gone_or_missing(request, ctx.wasContentHostingConfigurationDestroyed(afResourceId), 'Content Hosting Configuration')
        if self.__media_type(request) != 'application/x-www-form-urlencoded':
            raise ProblemException(status_code=415, title='Invalid media type', instance=request.url.path)
        body = getattr(request.state, 'raw_body', None)
        problem = purge_form_problem(body) if body is not None else None
        if problem is not None:
            raise ProblemException(status_code=400, title='Bad Request', detail=problem, instance=request.url.path, invalid_params=[{'param': 'body', 'reason': problem}])
        if pattern is None or len(pattern) == 0:
            raise ProblemException(status_code=400, title='Bad Request', detail='The request body has to carry the key pattern with a regular expression', instance=request.url.path, invalid_params=[{'param': 'pattern', 'reason': 'missing'}])
        try:
            result = await ctx.webProxy().purgeUsingRegex(afResourceId, pattern)
        except regex.error as err:
            raise ProblemException(title='Bad Request', status_code=400, instance=request.url.path, detail='Bad regex: '+str(err), invalid_params=[{'param': 'pattern', 'reason': str(err)}])
        except WebProxyRegexTimeout as err:
            raise ProblemException(title='Bad Request', status_code=400, instance=request.url.path, detail=str(err), invalid_params=[{'param': 'pattern', 'reason': 'too expensive to match'}])
        except WebProxyError as err:
            raise ProblemException(title='Internal Error', status_code=500, instance=request.url.path, detail='Regex failed to compile: '+str(err))
        except Exception as err:
            raise ProblemException(title='Internal Error', status_code=500, instance=request.url.path, detail='Exception while purging content: '+str(err))
        if result == 0:
            raise NoProblemException(status_code=204)
        return result

    #### Server Certificates (TS 26.512 clause 4.5.2) ####
    async def enumerate_server_certificates(self, request=None):
        '''M3 Handler for "GET .../certificates": a JSON array of Server Certificate resource identifiers (clause 4.5.2.2)'''
        ctx = self.__ready(request)
        await self.__no_body(request)
        ctx.appLog().info("Getting list of certificates...")
        return list(ctx.getCertificateIds())

    async def create_server_certificate(self, afResourceId, body, request=None):
        '''M3 Handler for "POST .../certificates/{afResourceId}" (clause 4.5.2.3)

        Content-Type: application/x-pem-file
        Body contains PEM file contents (public certificate, private key and intermediate certificates)

        Responds with 201 and an empty body, 400 if the body is not a PEM bundle, 409 if it exists, 410 if destroyed before.
        '''
        ctx = self.__ready(request)
        self.__check_id(request, afResourceId)
        if self.__media_type(request) != 'application/x-pem-file':
            raise ProblemException(status_code=415, title='Invalid media type', instance=request.url.path)
        self.__check_pem(request, body)
        if ctx.haveCertificate(afResourceId):
            raise ProblemException(status_code=409, title='Certificate Already Exists', instance=request.url.path)
        if ctx.wasCertificateDestroyed(afResourceId):
            raise ProblemException(status_code=410, title='Certificate Gone', instance=request.url.path)
        ctx.appLog().info("Adding certificate %s..."%(afResourceId))
        try:
            ctx.addCertificate(afResourceId, body)
        except OSError as err:
            # the bundle is written to a file of its own, so nothing is left of it (Context.__addCertificate)
            ctx.appLog().error("The Server Certificate %s could not be written: %s", afResourceId, err)
            raise ProblemException(status_code=500, title='Internal Server Error', detail='The Server Certificate cannot be stored', instance=request.url.path)
        raise NoProblemException(status_code=201, media_type='application/json', headers={'Location': str(request.url)})

    async def replace_server_certificate(self, afResourceId, body, request=None):
        '''M3 Handler for "PUT .../certificates/{afResourceId}" (clause 4.5.2.5)

        Responds with 200 and an empty body, 204 if the PEM bundle is identical, 400 if the body is not a PEM bundle,
        410 if destroyed before, 404 if it never existed.
        '''
        ctx = self.__ready(request)
        self.__check_id(request, afResourceId)
        if not ctx.haveCertificate(afResourceId):
            self.__gone_or_missing(request, ctx.wasCertificateDestroyed(afResourceId), 'Server Certificate')
        if self.__media_type(request) != 'application/x-pem-file':
            raise ProblemException(status_code=415, title='Invalid media type', instance=request.url.path)
        self.__check_pem(request, body)
        ctx.appLog().info("Attempting to update certificate %s..."%(afResourceId))
        previous = ctx.certificateContents(afResourceId)
        try:
            changed = ctx.updateCertificate(afResourceId, body)
        except OSError as err:
            # the bundle in use stays (Context.__addCertificate writes the new one to a file of its own and renames it when it is complete)
            ctx.appLog().error("The Server Certificate %s could not be written: %s", afResourceId, err)
            raise ProblemException(status_code=500, title='Internal Server Error', detail='The Server Certificate cannot be stored', instance=request.url.path)
        if not changed:
            raise NoProblemException(status_code=204, media_type='application/json')
        # Certificate changed, reload proxy server to pick up new cert
        if not await self.__reload(ctx, afResourceId):
            # the new bundle is not kept: the state is the one immediately before the operation
            try:
                ctx.updateCertificate(afResourceId, previous)
            except OSError as err:
                ctx.appLog().error("The Server Certificate %s could not be put back: %s", afResourceId, err)
            await self.__reload(ctx, afResourceId)
            raise ProblemException(status_code=500, title='Internal Server Error', detail='The web proxy cannot use this certificate', instance=request.url.path)
        raise NoProblemException(status_code=200, media_type='application/json')

    async def destroy_server_certificate(self, afResourceId, request=None):
        '''M3 Handler for "DELETE .../certificates/{afResourceId}" (clause 4.5.2.6)

        Responds with 204; 409 if still referenced; 410 if destroyed before, 404 if it never existed.
        '''
        ctx = self.__ready(request)
        await self.__no_body(request)
        self.__check_id(request, afResourceId)
        if not ctx.haveCertificate(afResourceId):
            self.__gone_or_missing(request, ctx.wasCertificateDestroyed(afResourceId), 'Server Certificate')
        ctx.appLog().info("Deleting certificate %s..."%afResourceId)
        try:
            ctx.deleteCertificate(afResourceId)
        except Context.ConfigError as err:
            # Only complains if certificate is still in use
            raise ProblemException(status_code=409, title='Certificate still in use', detail=str(err), instance=request.url.path)
        except OSError as err:
            # the certificate is still there and is not recorded as destroyed (Context.__delCertificate)
            ctx.appLog().error("The Server Certificate %s could not be destroyed: %s", afResourceId, err)
            raise ProblemException(status_code=500, title='Internal Server Error', detail='The Server Certificate cannot be removed', instance=request.url.path)
        raise NoProblemException(status_code=204, media_type='application/json')

    #### Content Preparation Templates (TS 26.512 clause 4.5.3) ####
    async def __template_payload(self, request):
        # a template is of any media type the AS is given (binary too, "*/*" in the OpenAPI file): the raw body is stored with its Content-Type
        # (RFC 9110 clause 8.3: a body without a Content-Type is taken as application/octet-stream)
        media_type = request.headers.get('content-type', '').strip() or 'application/octet-stream'
        body = await request.body()
        if len(body) == 0:
            raise ProblemException(status_code=400, title='Bad Request', detail='The request body is missing', instance=request.url.path, invalid_params=[{'param': 'body', 'reason': 'empty'}])
        if contentprocessing.is_processing_type(media_type):
            # implementation choice (the specification is silent): a template of the format that this AS processes content with has to be one
            try:
                contentprocessing.parse(body)
            except contentprocessing.TemplateError as err:
                raise ProblemException(status_code=400, title='Bad Request', detail=str(err), instance=request.url.path, invalid_params=[{'param': 'body', 'reason': str(err)}])
        return body, media_type

    async def enumerate_content_preparation_templates(self, request=None):
        '''M3 Handler for "GET .../content-preparation-templates": a JSON array of resource identifiers (clause 4.5.3.2)'''
        ctx = self.__ready(request)
        await self.__no_body(request)
        return ctx.contentPreparationTemplates().ids()

    async def create_content_preparation_template(self, afResourceId, body, request=None):
        '''M3 Handler for "POST .../content-preparation-templates/{afResourceId}" (clause 4.5.3.3)

        Responds with 201 and an empty body, 409 if it exists, 410 if destroyed before.
        '''
        ctx = self.__ready(request)
        self.__check_id(request, afResourceId)
        store = ctx.contentPreparationTemplates()
        payload, media_type = await self.__template_payload(request)
        if store.have(afResourceId):
            raise ProblemException(status_code=409, title='Content Preparation Template Already Exists', instance=request.url.path)
        if store.wasDestroyed(afResourceId):
            raise ProblemException(status_code=410, title='Content Preparation Template Gone', instance=request.url.path)
        ctx.appLog().info("Adding content preparation template %s..."%afResourceId)
        try:
            store.put(afResourceId, payload, media_type)
        except OSError as err:
            # nothing is left of the template (TemplateStore.put writes to files of their own and renames them when both are complete)
            ctx.appLog().error("The Content Preparation Template %s could not be written: %s", afResourceId, err)
            raise ProblemException(status_code=500, title='Internal Server Error', detail='The Content Preparation Template cannot be stored', instance=request.url.path)
        raise NoProblemException(status_code=201, media_type='application/json', headers={'Location': str(request.url)})

    async def replace_content_preparation_template(self, afResourceId, body, request=None):
        '''M3 Handler for "PUT .../content-preparation-templates/{afResourceId}" (clause 4.5.3.5)

        Responds with 200, 204 if unchanged, 410 if destroyed before, 404 if it never existed.
        '''
        ctx = self.__ready(request)
        self.__check_id(request, afResourceId)
        store = ctx.contentPreparationTemplates()
        # clause 4.5.3.5: 410 or 404 for a resource that is not there, whatever the body is
        if not store.have(afResourceId):
            self.__gone_or_missing(request, store.wasDestroyed(afResourceId), 'Content Preparation Template')
        payload, media_type = await self.__template_payload(request)
        ctx.appLog().info("Updating content preparation template %s..."%afResourceId)
        previous = store.get(afResourceId)
        try:
            changed = store.put(afResourceId, payload, media_type)
        except OSError as err:
            # the template in use stays (TemplateStore.put writes to files of their own and renames them when both are complete)
            ctx.appLog().error("The Content Preparation Template %s could not be written: %s", afResourceId, err)
            raise ProblemException(status_code=500, title='Internal Server Error', detail='The Content Preparation Template cannot be stored', instance=request.url.path)
        if not changed:
            raise NoProblemException(status_code=204, media_type='application/json')
        # a distribution that refers to the template is served with the new processing from the reload of the web proxy
        if ctx.isContentPreparationTemplateInUse(afResourceId) and not await self.__reload(ctx, 'Content Preparation Template %s' % afResourceId):
            # the replacement is not kept (implementation choice, the specification is silent: as for the Content Hosting Configuration, the state is the one
            # immediately before the operation), or every later reload would use the template that the web proxy could not use
            try:
                store.put(afResourceId, *previous)
            except OSError as err:
                ctx.appLog().error("The Content Preparation Template %s could not be put back: %s", afResourceId, err)
            await self.__reload(ctx, 'Content Preparation Template %s' % afResourceId)
            raise ProblemException(status_code=500, title='Internal Server Error', detail='The web proxy cannot apply the Content Preparation Template', instance=request.url.path)
        raise NoProblemException(status_code=200, media_type='application/json')

    async def destroy_content_preparation_template(self, afResourceId, request=None):
        '''M3 Handler for "DELETE .../content-preparation-templates/{afResourceId}" (clause 4.5.3.6)

        Responds with 204; 409 if a Content Hosting Configuration references it; 410 if destroyed before, 404 if never existed.
        '''
        ctx = self.__ready(request)
        self.__check_id(request, afResourceId)
        await self.__no_body(request)
        store = ctx.contentPreparationTemplates()
        if not store.have(afResourceId):
            self.__gone_or_missing(request, store.wasDestroyed(afResourceId), 'Content Preparation Template')
        if ctx.isContentPreparationTemplateInUse(afResourceId):
            raise ProblemException(status_code=409, title='Content Preparation Template still in use', detail='A Content Hosting Configuration refers to this template', instance=request.url.path)
        ctx.appLog().info("Deleting content preparation template %s..."%afResourceId)
        try:
            store.delete(afResourceId)
        except OSError as err:
            # the template is still there and is not recorded as destroyed (TemplateStore.delete)
            ctx.appLog().error("The Content Preparation Template %s could not be removed: %s", afResourceId, err)
            raise ProblemException(status_code=500, title='Internal Server Error', detail='The Content Preparation Template cannot be removed', instance=request.url.path)
        raise NoProblemException(status_code=204, media_type='application/json')

    #### Content Publishing Configurations (TS 26.512 clause 4.5.5, uplink) ####
    async def enumerate_content_publishing_configurations(self, request=None):
        '''M3 Handler for "GET .../content-publishing-configurations": a JSON array of resource identifiers, empty if there are none (clause 4.5.5.2)'''
        ctx = self.__ready(request)
        await self.__no_body(request)
        ctx.appLog().info("Getting list of content publishing configurations...")
        return list(ctx.getContentPublishingConfigurationIds())

    async def create_content_publishing_configuration(self, afResourceId, content_publishing_configuration, request=None):
        '''M3 Handler for "POST .../content-publishing-configurations/{afResourceId}" (clause 4.5.5.3)

        Content-Type: application/json
        Expects an ApplicationServerContentPublishingConfiguration JSON object as the body.

        Responds with an empty body and 201, 409 if it exists, 400 if a referenced resource is invalid, 410 if it was destroyed before.
        '''
        ctx = self.__ready(request)
        self.__check_id(request, afResourceId)
        if self.__media_type(request) != 'application/json':
            raise ProblemException(status_code=415, title='Invalid media type', instance=request.url.path)
        self.__check_publishing_schema(request, content_publishing_configuration)
        if ctx.haveContentPublishingConfiguration(afResourceId):
            raise ProblemException(status_code=409, title='Content Publishing Configuration Already Exists', instance=request.url.path)
        if ctx.wasContentPublishingConfigurationDestroyed(afResourceId):
            raise ProblemException(status_code=410, title='Content Publishing Configuration Gone', instance=request.url.path)
        ctx.appLog().info("Adding content publishing configuration %s..."%(afResourceId))
        try:
            ctx.addContentPublishingConfiguration(afResourceId, content_publishing_configuration)
        except Context.ValueError as err:
            # a referenced resource is invalid: the resource stays uncreated
            raise ProblemException(status_code=400, title='Invalid Content Publishing Configuration', detail=str(err), instance=request.url.path, invalid_params=[{'param': err.args[1], 'reason': err.args[0]}])
        except Context.ConfigError as err:
            raise ProblemException(status_code=500, title='Error in Content Publishing Configuration', detail=str(err), instance=request.url.path)
        wp = ctx.webProxy()
        # Start or reload the web proxy server; a configuration that the proxy cannot use is not kept (OpenAPI table of the operation: 500)
        try:
            if not wp.daemonRunning():
                ctx.appLog().info("Starting proxy daemon...")
                ok = await wp.writeConfiguration() and await wp.startDaemon()
            else:
                ctx.appLog().info("Reloading proxy daemon...")
                ok = await wp.reloadAndWait() is True
        except Exception as err:
            ctx.appLog().error("The web proxy could not use the Content Publishing Configuration %s: %s", afResourceId, err)
            ok = False
        if not ok:
            ctx.restoreContentPublishingConfiguration(afResourceId, None)
            ctx.forgetDestroyedContentPublishingConfiguration(afResourceId)
            await self.__reload(ctx, afResourceId)
            raise ProblemException(status_code=500, title='Internal Server Error', detail='The web proxy cannot realise this Content Publishing Configuration', instance=request.url.path)
        raise NoProblemException(status_code=201, media_type='application/json', headers={'Location': str(request.url)})

    async def replace_content_publishing_configuration(self, afResourceId, content_publishing_configuration, request=None):
        '''M3 Handler for "PUT .../content-publishing-configurations/{afResourceId}" (clause 4.5.5.5)

        Responds with 200 and an empty body, 204 if unchanged, 400 if a referenced resource is invalid (state kept), 410 if destroyed before, 404 if it never existed.
        '''
        ctx = self.__ready(request)
        self.__check_id(request, afResourceId)
        # clause 4.5.5.5: 410 or 404 for a resource that is not there, whatever the body is
        previous = ctx.findContentPublishingConfiguration(afResourceId)
        if previous is None:
            self.__gone_or_missing(request, ctx.wasContentPublishingConfigurationDestroyed(afResourceId), 'Content Publishing Configuration')
        self.__check_publishing_schema(request, content_publishing_configuration)
        if previous == content_publishing_configuration:
            raise NoProblemException(status_code=204, media_type='application/json')
        ctx.appLog().info("Updating content publishing configuration %s..."%(afResourceId))
        active = ctx.isContentPublishingConfigurationActive(afResourceId)
        try:
            if ctx.updateContentPublishingConfiguration(afResourceId, content_publishing_configuration) is not True:
                # the representation is identical to the current one although the objects differ (clause 4.5.5.5: a "no-op")
                raise NoProblemException(status_code=204, media_type='application/json')
        except Context.ValueError as err:
            raise ProblemException(status_code=400, title='Invalid Content Publishing Configuration', detail=str(err), instance=request.url.path, invalid_params=[{'param': err.args[1], 'reason': err.args[0]}])
        except Context.ConfigError as err:
            raise ProblemException(status_code=500, title='Error in Content Publishing Configuration', detail=str(err), instance=request.url.path)
        if not await self.__reload(ctx, afResourceId):
            # the update is not kept: the state is the one immediately before the operation
            ctx.restoreContentPublishingConfiguration(afResourceId, previous, active)
            await self.__reload(ctx, afResourceId)
            raise ProblemException(status_code=500, title='Internal Server Error', detail='The web proxy cannot realise this Content Publishing Configuration', instance=request.url.path)
        raise NoProblemException(status_code=200, media_type='application/json')

    async def destroy_content_publishing_configuration(self, afResourceId, request=None):
        '''M3 Handler for "DELETE .../content-publishing-configurations/{afResourceId}" (clause 4.5.5.6)

        Responds with 204; 410 if destroyed before, 404 if it never existed.
        '''
        ctx = self.__ready(request)
        await self.__no_body(request)
        self.__check_id(request, afResourceId)
        if not ctx.haveContentPublishingConfiguration(afResourceId):
            self.__gone_or_missing(request, ctx.wasContentPublishingConfigurationDestroyed(afResourceId), 'Content Publishing Configuration')
        ctx.appLog().info("Deleting content publishing configuration %s..."%(afResourceId))
        wp = ctx.webProxy()
        ctx.deleteContentPublishingConfiguration(afResourceId)
        self.__forget_change('publishing', afResourceId)
        # as for a Content Hosting Configuration: destroyed from here on, and a proxy that cannot follow is reported
        try:
            await wp.purgeContentPublishingAll(afResourceId)
            reloaded = await wp.reloadAndWait() is True
        except Exception as err:
            ctx.appLog().error("The web proxy could not release the Content Publishing Configuration %s: %s", afResourceId, err)
            reloaded = False
        if not reloaded:
            raise ProblemException(status_code=500, title='Internal Server Error', detail='The Content Publishing Configuration is destroyed but the web proxy could not release it', instance=request.url.path)
        raise NoProblemException(status_code=204, media_type='application/json')

    async def interrogate_content_publishing_configuration_state(self, afResourceId, request=None):
        '''M3 Handler for "GET .../content-publishing-configurations/{afResourceId}/active" (clause 4.5.5.8)

        Responds with 200 and a JSON boolean (true for active); 410 if destroyed before, 404 if it never existed.
        '''
        ctx = self.__ready(request)
        self.__check_id(request, afResourceId)
        await self.__no_body(request)
        if not ctx.haveContentPublishingConfiguration(afResourceId):
            self.__gone_or_missing(request, ctx.wasContentPublishingConfigurationDestroyed(afResourceId), 'Content Publishing Configuration')
        return self.__state_in_use('publishing', afResourceId, ctx.isContentPublishingConfigurationActive(afResourceId))

    async def modify_content_publishing_configuration_state(self, afResourceId, body, request=None):
        '''M3 Handler for "POST .../content-publishing-configurations/{afResourceId}/active" (clause 4.5.5.7)

        The body is a single JSON boolean, true for active. 204 when the web proxy uses the new state (also when it is in the requested state already),
        202 with an empty body when the web proxy serves new connections in the new state but connections of the old configuration are still going on
        (the state that is polled is the one in use until they are gone, see __change_under_way).
        410 if destroyed before, 404 if it never existed, 400 if the body is not a boolean, 415 if it is not application/json.
        '''
        ctx = self.__ready(request)
        self.__check_id(request, afResourceId)
        if not ctx.haveContentPublishingConfiguration(afResourceId):
            self.__gone_or_missing(request, ctx.wasContentPublishingConfigurationDestroyed(afResourceId), 'Content Publishing Configuration')
        if self.__media_type(request) != 'application/json':
            raise ProblemException(status_code=415, title='Invalid media type', instance=request.url.path)
        # the clause asks for a single JSON boolean: the framework would also accept strings such as "yes", so the body is read again
        try:
            desired = await request.json()
        except ValueError:
            desired = None
        if not isinstance(desired, bool):
            raise ProblemException(status_code=400, title='Bad Request', detail='The request body has to be a JSON boolean', instance=request.url.path)
        if ctx.setContentPublishingConfigurationActive(afResourceId, desired):
            ctx.appLog().info("Content publishing configuration %s is now %s"%(afResourceId, 'active' if desired else 'inactive'))
            outcome = await self.__reload_outcome(ctx, afResourceId)
            if isinstance(outcome, ReloadInProgress):
                self.__change_under_way(ctx, 'publishing', afResourceId, not desired, outcome)
                raise NoProblemException(status_code=202, media_type='application/json')
            if outcome is not True:
                # the stored state follows what the proxy serves
                ctx.setContentPublishingConfigurationActive(afResourceId, not desired)
                await self.__reload(ctx, afResourceId)
                raise ProblemException(status_code=500, title='Internal Server Error', detail='The web proxy could not be reloaded', instance=request.url.path)
            self.__forget_change('publishing', afResourceId)
        elif ('publishing', afResourceId) in self.__changes:
            # the web proxy is still changing to this state
            raise NoProblemException(status_code=202, media_type='application/json')
        raise NoProblemException(status_code=204, media_type='application/json')

    async def purge_content_publishing_cache(self, afResourceId, pattern, value=None, request=None):
        '''M3 Handler for "POST .../content-publishing-configurations/{afResourceId}/purge" (clause 4.5.5.9)

        Body: application/x-www-form-urlencoded with one key-value pair, pattern=<regular expression>.

        Responds with 200 and the number of cache entries purged, 204 if none, 400 if the body or the expression is malformed, 410 if the
        configuration was destroyed, 404 if it never existed.
        '''
        ctx = self.__ready(request)
        self.__check_id(request, afResourceId)
        if not ctx.haveContentPublishingConfiguration(afResourceId):
            self.__gone_or_missing(request, ctx.wasContentPublishingConfigurationDestroyed(afResourceId), 'Content Publishing Configuration')
        if self.__media_type(request) != 'application/x-www-form-urlencoded':
            raise ProblemException(status_code=415, title='Invalid media type', instance=request.url.path)
        body = getattr(request.state, 'raw_body', None)
        problem = purge_form_problem(body) if body is not None else None
        if problem is not None:
            raise ProblemException(status_code=400, title='Bad Request', detail=problem, instance=request.url.path, invalid_params=[{'param': 'body', 'reason': problem}])
        if pattern is None or len(pattern) == 0:
            raise ProblemException(status_code=400, title='Bad Request', detail='The request body has to carry the key pattern with a regular expression', instance=request.url.path, invalid_params=[{'param': 'pattern', 'reason': 'missing'}])
        try:
            result = await ctx.webProxy().purgeContentPublishing(afResourceId, pattern)
        except regex.error as err:
            raise ProblemException(title='Bad Request', status_code=400, instance=request.url.path, detail='Bad regex: '+str(err), invalid_params=[{'param': 'pattern', 'reason': str(err)}])
        except WebProxyRegexTimeout as err:
            raise ProblemException(title='Bad Request', status_code=400, instance=request.url.path, detail=str(err), invalid_params=[{'param': 'pattern', 'reason': 'too expensive to match'}])
        except WebProxyError as err:
            raise ProblemException(title='Internal Error', status_code=500, instance=request.url.path, detail='Regex failed to compile: '+str(err))
        except Exception as err:
            raise ProblemException(title='Internal Error', status_code=500, instance=request.url.path, detail='Exception while purging content: '+str(err))
        if result == 0:
            raise NoProblemException(status_code=204)
        return result

    #### the media stream context of the AS, subject to transfer at the application context relocation (media_stream_context.py) ####
    async def media_stream_context(self, request=None):
        '''Handler for "GET .../media-stream-context": the media stream context of this AS (TS 26.501 clause 4.5.4.2), a JSON object'''
        ctx = self.__ready(request)
        await self.__no_body(request)
        ctx.appLog().info("Giving the media stream context...")
        return media_stream_context.export_context(ctx, self.__reporter)

    async def import_media_stream_context(self, document, request=None):
        '''Handler for "PUT .../media-stream-context": take the media stream context of another AS over

        Responds with 204; 400 for a context that is not acceptable (nothing is changed), 410 if it holds a Content Publishing Configuration whose identifier
        was destroyed here (nothing is changed), 415 if the body is not application/json, 500 if the web proxy cannot realise the configurations (the previous
        state is back).
        '''
        ctx = self.__ready(request)
        if self.__media_type(request) != 'application/json':
            raise ProblemException(status_code=415, title='Invalid media type', instance=request.url.path)
        try:
            entries, reports = media_stream_context.parse_context(document)
        except media_stream_context.ContextProblem as err:
            problem = ProblemException(status_code=400, title='Bad Request', detail='The media stream context is not acceptable', instance=request.url.path,
                                       invalid_params=[{'param': err.param, 'reason': err.reason}])
            problem.object['cause'] = 'INVALID_MSG_FORMAT'
            raise problem
        for index, (resource_id, cpc, _) in enumerate(entries):
            base = 'contentPublishingConfigurations[%d]' % index
            self.__check_id(request, resource_id)
            problems = content_publishing_configuration_min_items(cpc) + content_publishing_configuration_value_problems(cpc)
            if problems:
                problem = ProblemException(status_code=400, title='Bad Request', detail='The media stream context is not acceptable', instance=request.url.path,
                                           invalid_params=[{'param': base + '.contentPublishingConfiguration.' + p['param'], 'reason': p['reason']} for p in problems])
                problem.object['cause'] = 'INVALID_MSG_FORMAT'
                raise problem
            if ctx.wasContentPublishingConfigurationDestroyed(resource_id):
                raise ProblemException(status_code=410, title='Content Publishing Configuration Gone', detail=resource_id + ' was destroyed', instance=request.url.path)

        previous = {resource_id: (ctx.findContentPublishingConfiguration(resource_id), ctx.isContentPublishingConfigurationActive(resource_id)) for resource_id, _, _ in entries}
        applied = []

        def undo():
            for resource_id in applied:
                ctx.restoreContentPublishingConfiguration(resource_id, *previous[resource_id])

        ctx.appLog().info("Taking over the media stream context: %d content publishing configuration(s)...", len(entries))
        try:
            for resource_id, cpc, active in entries:
                if ctx.haveContentPublishingConfiguration(resource_id):
                    ctx.updateContentPublishingConfiguration(resource_id, cpc)
                else:
                    ctx.addContentPublishingConfiguration(resource_id, cpc)
                applied.append(resource_id)
                ctx.setContentPublishingConfigurationActive(resource_id, active)
        except Context.ValueError as err:
            undo()
            raise ProblemException(status_code=400, title='Invalid Content Publishing Configuration', detail=str(err), instance=request.url.path, invalid_params=[{'param': err.args[1], 'reason': err.args[0]}])
        except Context.ConfigError as err:
            undo()
            raise ProblemException(status_code=500, title='Error in Content Publishing Configuration', detail=str(err), instance=request.url.path)
        if applied:
            wp = ctx.webProxy()
            try:
                if not wp.daemonRunning():
                    ok = await wp.writeConfiguration() and await wp.startDaemon()
                else:
                    ok = await wp.reloadAndWait() is True
            except Exception as err:
                ctx.appLog().error("The web proxy could not use the media stream context: %s", err)
                ok = False
            if not ok:
                undo()
                await self.__reload(ctx, 'the media stream context')
                raise ProblemException(status_code=500, title='Internal Server Error', detail='The web proxy cannot realise these Content Publishing Configurations', instance=request.url.path)
        if reports is not None and self.__reporter is not None:
            self.__reporter.import_state(reports)
        raise NoProblemException(status_code=204, media_type='application/json')

server = M3Server()
