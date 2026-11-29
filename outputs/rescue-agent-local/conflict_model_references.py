"""Bound, expiring local drilldown. No transport and no source text in model inputs."""
import copy
import secrets
import threading
import time
from collections import OrderedDict

import conflict_tools as tools
import conflict_model_projection as projection
from conflict_model_loop import MAPPING
from conflict_dialog_server import source_record


class ReferenceStore:
    def __init__(self, *, clock=time.monotonic, ttl=600, capacity=32):
        self.clock, self.ttl, self.capacity = clock, ttl, capacity
        self.entries = OrderedDict()
        self.lock = threading.Lock()

    def create(self, scope, bindings):
        detail = tools.validate_current(scope)
        records = tools.project(detail)['evidence_records']
        aliases = {'R'+str(i+1):row['record_id'] for i,row in enumerate(records)}
        results = {}
        for index, binding in enumerate(bindings, 1):
            if (type(binding) is not dict or set(binding)!={'id','name'}
                    or binding['id']!='T'+str(index) or binding['name'] not in MAPPING):
                tools.c.fail('REFERENCE_BINDING_INVALID','引用绑定无效，请重新查询。')
            results[binding['id']] = projection.build(scope,MAPPING[binding['name']])
        tools.validate_current(scope)
        token = secrets.token_hex(16)
        with self.lock:
            now = self.clock()
            for key in list(self.entries):
                if self.entries[key]['expires'] <= now:
                    del self.entries[key]
            while len(self.entries) >= self.capacity:
                self.entries.popitem(last=False)
            self.entries[token] = {'scope':scope,'expires':now+self.ttl,
                                   'aliases':aliases,'results':results}
        return {'token':token,'origin_request_id':scope.request_id,'object_id':scope.object_id,
                'tools':copy.deepcopy(bindings),'records':[
            {'alias':'R'+str(i+1),'kind':r['record_kind'],'stage':r['local_stage'],'version':r['version']}
            for i,r in enumerate(records)],'expires_in_seconds':self.ttl}

    def read(self, object_id, token, alias):
        with self.lock:
            entry = self.entries.get(token)
            if entry is None or self.clock() >= entry['expires']:
                self.entries.pop(token,None)
                tools.c.fail('REFERENCE_EXPIRED','引用已过期或不可用，请重新查询或读取依据。',410)
            if entry['scope'].object_id != object_id:
                tools.c.fail('SCOPE_MISMATCH','引用不属于当前观测。',403)
        scope = entry['scope']
        tools.validate_current(scope)
        if alias in entry['results']:
            value = copy.deepcopy(entry['results'][alias])
            kind = 'tool'
        elif alias in entry['aliases']:
            value = source_record(scope,entry['aliases'][alias])
            kind = 'record'
        else:
            tools.c.fail('SOURCE_NOT_FOUND','当前引用中没有此记录。',404)
        tools.validate_current(scope)
        return {'object_id':object_id,'origin_request_id':scope.request_id,
                'alias':alias,'kind':kind,'data':value,'local_only':True}
