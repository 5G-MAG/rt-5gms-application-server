#!/usr/bin/python3
#
# 5G-MAG Reference Tools: 5GMS Application Server
# ===============================================
#
# File: templates.py
# License: 5G-MAG Public License (v1.0)
#
'''Store of Content Preparation Templates (TS 26.512 clause 4.5.3)

The AS only keeps the templates (body and media type) and serves their identifiers: no media processing is done.
Each template is kept in a file named after its identifier (percent-encoded: any string can be a ResourceId), the media type in a second file, so templates survive a restart.
The identifiers of destroyed templates are remembered too (a destroyed identifier answers 410 and cannot be reused).
'''
import json
import os

from .utils import encode_resource_id, decode_resource_id


class TemplateStore:
    def __init__(self, directory):
        self.__dir = directory
        self.__bodies = os.path.join(directory, 'body')
        self.__types = os.path.join(directory, 'type')
        self.__destroyed_file = os.path.join(directory, 'destroyed.json')
        os.makedirs(self.__bodies, mode=0o755, exist_ok=True)
        os.makedirs(self.__types, mode=0o755, exist_ok=True)
        self.__destroyed = set()
        try:
            with open(self.__destroyed_file, 'r', encoding='utf-8') as fh:
                self.__destroyed = set(str(i) for i in json.load(fh))
        except (FileNotFoundError, ValueError, OSError):
            pass

    def __body_file(self, template_id):
        return os.path.join(self.__bodies, encode_resource_id(template_id))

    def __type_file(self, template_id):
        return os.path.join(self.__types, encode_resource_id(template_id))

    def ids(self):
        return sorted(decode_resource_id(e.name) for e in os.scandir(self.__bodies) if e.is_file() and not e.name.startswith('.'))

    def have(self, template_id):
        return os.path.isfile(self.__body_file(template_id))

    def wasDestroyed(self, template_id):
        return template_id in self.__destroyed

    def get(self, template_id):
        '''Return (body bytes, media type) or None'''
        if not self.have(template_id):
            return None
        with open(self.__body_file(template_id), 'rb') as fh:
            body = fh.read()
        with open(self.__type_file(template_id), 'r', encoding='utf-8') as fh:
            return body, fh.read()

    def put(self, template_id, body, media_type):
        '''Store a template; return True if it was created or changed, False if identical to what is stored

        The two files are written to files of their own first and renamed after that, so that a write that fails (a disk that is full) leaves the template as
        it was (implementation choice, the specification is silent about a template that cannot be stored): the media type of the new one with the body of the old
        one is not a template that anybody sent. A rename that fails after the other one was done puts the old media type back, or removes the new one.
        '''
        previous = self.get(template_id)
        if previous == (body, media_type):
            return False
        type_file, body_file = self.__type_file(template_id), self.__body_file(template_id)
        type_tmp, body_tmp = self.__temporary(type_file), self.__temporary(body_file)
        try:
            self.__write_temporary(type_tmp, media_type.encode('utf-8'))
            self.__write_temporary(body_tmp, body)
            os.replace(type_tmp, type_file)
            try:
                os.replace(body_tmp, body_file)
            except OSError:
                # the media type is the new one and the body is not: the template is not whole, put it back as it was
                try:
                    if previous is None:
                        os.remove(type_file)
                    else:
                        self.__write(type_file, previous[1].encode('utf-8'))
                except OSError:
                    pass
                raise
        finally:
            for tmp in (type_tmp, body_tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        return True

    def delete(self, template_id):
        '''Remove a template and record that its identifier was destroyed (it cannot be used again, also after a restart)

        The record is written before the template is removed, and the body is what makes the template exist, so that a failure of the record or of the removal
        leaves the template as it was, and not removed without a record (implementation choice, the specification is silent about a template that cannot be
        destroyed). The file of the media type that cannot be removed is left: no template exists without its body, and the identifier is not used again.
        '''
        destroyed = self.__destroyed | {template_id}
        self.__write(self.__destroyed_file, json.dumps(sorted(destroyed)).encode('utf-8'))
        try:
            os.remove(self.__body_file(template_id))
        except OSError:
            # the template stays, so the record is put back as it was (if that fails too the template that exists answers before the record is read)
            try:
                self.__write(self.__destroyed_file, json.dumps(sorted(self.__destroyed)).encode('utf-8'))
            except OSError:
                pass
            raise
        self.__destroyed = destroyed
        try:
            os.remove(self.__type_file(template_id))
        except OSError:
            pass

    @staticmethod
    def __temporary(name):
        # a name that starts with a dot is the name of no identifier (encode_resource_id)
        return os.path.join(os.path.dirname(name), '.tmp-' + os.path.basename(name))

    @staticmethod
    def __write_temporary(tmp, data):
        with open(tmp, 'wb') as fh:
            fh.write(data)

    @classmethod
    def __write(cls, name, data):
        tmp = cls.__temporary(name)
        try:
            cls.__write_temporary(tmp, data)
            os.replace(tmp, name)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
