"""Human-reviewed whole-batch handover records; references are not uploaded proof."""
import json
from datetime import datetime

from storage import ApiError, CN, connect, current_facts, now, ensure_event_open
from operations import check_version, text, request_digest

FIELDS = {'institution_id','animal_description','quantity','received_at','sender','receiver','evidence_ref'}


def initialize_handovers(con):
    con.executescript('''
      CREATE TABLE IF NOT EXISTS handovers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        public_id TEXT UNIQUE,
        event_id INTEGER NOT NULL REFERENCES events(id),
        task_id INTEGER NOT NULL REFERENCES tasks(id),
        fields_json TEXT NOT NULL,
        facts_json TEXT NOT NULL,
        based_event_version INTEGER NOT NULL,
        based_task_version INTEGER NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending','confirmed','voided')),
        record_version INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        institution_name TEXT,
        confirmed_at TEXT,
        confirmation_source TEXT
      );
      CREATE UNIQUE INDEX IF NOT EXISTS one_valid_handover_per_event ON handovers(event_id)
        WHERE status IN ('pending','confirmed');
      CREATE TABLE IF NOT EXISTS handover_actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        handover_id INTEGER NOT NULL REFERENCES handovers(id),
        action TEXT NOT NULL,
        source TEXT NOT NULL,
        note TEXT NOT NULL,
        object_verified INTEGER NOT NULL,
        receipt_verified INTEGER NOT NULL,
        recorded_at TEXT NOT NULL,
        actor TEXT NOT NULL,
        request_id TEXT NOT NULL,
        submission_key TEXT NOT NULL UNIQUE,
        payload_hash TEXT NOT NULL,
        receipt_json TEXT NOT NULL
      );
    ''')


def institutions(con):
    return [dict(r) for r in con.execute("SELECT resource_id,name,category,source,observed_at FROM demo_resources WHERE kind='institution' ORDER BY resource_id")]


def normalize_fields(payload):
    if not isinstance(payload,dict) or set(payload)!=FIELDS:
        raise ApiError(422,'VALIDATION_FAILED','请提交完整的交接字段，未知项可以留空。')
    result={}
    for field,limit in [('institution_id',40),('animal_description',200),('sender',50),('receiver',50),('evidence_ref',100)]:
        value=payload[field]
        if value is None:
            value=''
        if not isinstance(value,str) or len(value)>limit:
            raise ApiError(422,'VALIDATION_FAILED',f'交接字段{field}须为不超过{limit}字的文本。')
        result[field]=value.strip() or None
    quantity=payload['quantity']
    if quantity is not None and (type(quantity) is not int or not 1<=quantity<=999):
        raise ApiError(422,'VALIDATION_FAILED','移交数量须为1至999整数，未知可留空，不能推断为一。')
    result['quantity']=quantity
    stamp=payload['received_at']
    if stamp in (None,''):
        result['received_at']=None
    else:
        try:
            if not isinstance(stamp,str) or len(stamp)>40:
                raise ValueError()
            received=datetime.fromisoformat(stamp)
            if received.tzinfo is None or received>datetime.now(CN):
                raise ValueError()
            result['received_at']=received.astimezone(CN).isoformat(timespec='seconds')
        except (ValueError,TypeError):
            raise ApiError(422,'INVALID_TIME','接收时间须有效、带时区且不晚于当前。')
    return result


def task_context(con,task_id):
    task=con.execute('SELECT * FROM tasks WHERE public_id=?',(task_id,)).fetchone()
    if not task:
        raise ApiError(404,'NOT_FOUND','关联任务不存在。')
    event=con.execute('SELECT * FROM events WHERE id=?',(task['event_id'],)).fetchone()
    return task,event


def check_context(task,event,payload):
    if task['status']!='completed':
        raise ApiError(409,'TASK_NOT_COMPLETED','请先核对并完成现场任务，再登记本次交接。')
    if task['record_version']!=payload['expected_task_version'] or event['record_version']!=payload['expected_event_version']:
        raise ApiError(409,'VERSION_CONFLICT','事件事实或任务已更新，请刷新详情并核对交接输入。')


def institution_name(con,fields):
    if not fields['institution_id']:
        return None
    row=con.execute("SELECT * FROM demo_resources WHERE resource_id=? AND kind='institution'",(fields['institution_id'],)).fetchone()
    if not row:
        raise ApiError(422,'INSTITUTION_REQUIRED','请选择有效的演示接收机构，队伍不是接收机构。')
    return row['name']


def record(con,row,history=False):
    task=con.execute('SELECT public_id FROM tasks WHERE id=?',(row['task_id'],)).fetchone()
    event=con.execute('SELECT public_id,record_version FROM events WHERE id=?',(row['event_id'],)).fetchone()
    result={k:row[k] for k in ('public_id','status','record_version','created_at','institution_name','confirmed_at','confirmation_source','based_event_version','based_task_version')}
    result.update(fields=json.loads(row['fields_json']),facts=json.loads(row['facts_json']),
                  task_id=task['public_id'],event_id=event['public_id'],facts_stale=row['based_event_version']!=event['record_version'],
                  evidence_file_uploaded=False,external_receipt_verified=False)
    if history:
        result['history']=[dict(r) for r in con.execute('SELECT action,source,note,object_verified,receipt_verified,recorded_at,actor,request_id,receipt_json FROM handover_actions WHERE handover_id=? ORDER BY id',(row['id'],))]
        for item in result['history']:
            item['snapshot']=json.loads(item.pop('receipt_json'))
    return result


def list_handovers(con,event):
    return [record(con,row,True) for row in con.execute('SELECT * FROM handovers WHERE event_id=? ORDER BY id DESC',(event['id'],))]


def summary(con,event):
    row=con.execute("SELECT * FROM handovers WHERE event_id=? AND status='confirmed'",(event['id'],)).fetchone()
    if row:
        return {'status':'confirmed','record':record(con,row),'message':'人工核对后确认的整批交接（本地演示）；不代表治疗或结案。'}
    pending=con.execute("SELECT public_id FROM handovers WHERE event_id=? AND status='pending'",(event['id'],)).fetchone()
    return {'status':'pending' if pending else 'unknown','record':None,
            'message':'已有交接草稿，尚无已确认交接记录。' if pending else '尚无有效的已确认交接记录；历史作废不代表动物已退回。'}


def replay(con,key,digest):
    old=con.execute('SELECT * FROM handover_actions WHERE submission_key=?',(key,)).fetchone()
    if old:
        if old['payload_hash']!=digest:
            raise ApiError(409,'IDEMPOTENCY_CONFLICT','该交接提交标识已用于其他内容，请核对原结果。')
        return json.loads(old['receipt_json'])


def receipt(con,row,action,payload,key,digest,request_id):
    result=record(con,row)
    stamp=now()
    con.execute('''INSERT INTO handover_actions(handover_id,action,source,note,object_verified,receipt_verified,recorded_at,actor,request_id,submission_key,payload_hash,receipt_json)
                 VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',(row['id'],action,payload['source'].strip(),payload['note'].strip(),int(payload.get('object_verified',False)),int(payload.get('receipt_verified',False)),stamp,'local-demo-duty',request_id,key,digest,json.dumps(result,ensure_ascii=False)))
    con.execute('INSERT INTO audit_entries(event_id,actor,action,created_at,request_id) VALUES(?,?,?,?,?)',(row['event_id'],'local-demo-duty','handover_'+action,stamp,request_id))
    return result,False


def create_handover(db,task_id,payload,key,request_id):
    required={'expected_event_version','expected_task_version','fields','source','note'}
    if not isinstance(payload,dict) or set(payload)!=required:
        raise ApiError(422,'VALIDATION_FAILED','交接草稿参数不完整或有不支持的字段。')
    fields=normalize_fields(payload['fields'])
    for k in ['expected_event_version','expected_task_version']:
        check_version(payload[k])
    text(payload['source'],200,'来源');text(payload['note'],1000,'说明')
    digest=request_digest(key,'handover-create:'+task_id,payload)
    with connect(db) as con:
        con.execute('BEGIN IMMEDIATE')
        old=replay(con,key,digest)
        if old:
            return old,True
        task,event=task_context(con,task_id);check_context(task,event,payload)
        ensure_event_open(con, event['id'])
        if con.execute("SELECT 1 FROM handovers WHERE event_id=? AND status IN ('pending','confirmed')",(event['id'],)).fetchone():
            raise ApiError(409,'HANDOVER_EXISTS','该事件已有未作废交接，请补充原草稿或按依据作废纠错。')
        name=institution_name(con,fields)
        cursor=con.execute('''INSERT INTO handovers(event_id,task_id,fields_json,facts_json,based_event_version,based_task_version,status,created_at,institution_name)
                           VALUES(?,?,?,?,?,?,'pending',?,?)''',(event['id'],task['id'],json.dumps(fields,ensure_ascii=False),json.dumps(current_facts(con,event),ensure_ascii=False),event['record_version'],task['record_version'],now(),name))
        con.execute('UPDATE handovers SET public_id=? WHERE id=?',(f'H{cursor.lastrowid:06d}',cursor.lastrowid))
        row=con.execute('SELECT * FROM handovers WHERE id=?',(cursor.lastrowid,)).fetchone()
        return receipt(con,row,'create',payload,key,digest,request_id)


def apply_handover_action(db,public_id,payload,key,request_id):
    base={'action','expected_handover_version','expected_event_version','expected_task_version','source','note','object_verified','receipt_verified'}
    if not isinstance(payload,dict) or not isinstance(payload.get('action'),str) or payload['action'] not in ('revise','confirm','void'):
        raise ApiError(422,'INVALID_ACTION','不支持此交接操作。')
    action=payload['action']
    if set(payload)!=(base|({'fields'} if action=='revise' else set())):
        raise ApiError(422,'VALIDATION_FAILED','交接操作字段不完整或包含不支持的字段。')
    for k in ['expected_handover_version','expected_event_version','expected_task_version']:
        check_version(payload[k])
    for k in ['object_verified','receipt_verified']:
        if type(payload[k]) is not bool:
            raise ApiError(422,'VALIDATION_FAILED','核对声明须为明确的是或否。')
    text(payload['source'],200,'来源');text(payload['note'],1000,'说明')
    fields=normalize_fields(payload['fields']) if action=='revise' else None
    digest=request_digest(key,'handover-action:'+public_id,payload)
    with connect(db) as con:
        con.execute('BEGIN IMMEDIATE')
        old=replay(con,key,digest)
        if old:
            return old,True
        row=con.execute('SELECT * FROM handovers WHERE public_id=?',(public_id,)).fetchone()
        if not row:
            raise ApiError(404,'NOT_FOUND','交接记录不存在。')
        if row['record_version']!=payload['expected_handover_version']:
            raise ApiError(409,'VERSION_CONFLICT','交接记录已更新，请刷新并核对保留的输入。')
        if row['status']=='voided' or (action!='void' and row['status']!='pending'):
            raise ApiError(409,'INVALID_STATE','已确认交接不能直接修改；纠错需说明依据后作废重建。')
        task=con.execute('SELECT * FROM tasks WHERE id=?',(row['task_id'],)).fetchone()
        event=con.execute('SELECT * FROM events WHERE id=?',(row['event_id'],)).fetchone()
        ensure_event_open(con, event['id'])
        if action!='void':
            check_context(task,event,payload)
        if action=='revise':
            name=institution_name(con,fields)
            con.execute('''UPDATE handovers SET fields_json=?,facts_json=?,based_event_version=?,based_task_version=?,institution_name=?,record_version=record_version+1 WHERE id=?''',
                        (json.dumps(fields,ensure_ascii=False),json.dumps(current_facts(con,event),ensure_ascii=False),event['record_version'],task['record_version'],name,row['id']))
        elif action=='confirm':
            if row['based_event_version']!=event['record_version'] or row['based_task_version']!=task['record_version']:
                raise ApiError(409,'FACTS_CHANGED','交接草稿依据已变化，请先核对最新事实并保存补充修改。')
            fields=json.loads(row['fields_json'])
            if any(value is None for value in fields.values()):
                raise ApiError(422,'EVIDENCE_MISSING','确认前须补齐机构、动物描述、数量、双方、接收时间及凭证引用。')
            if not payload['object_verified'] or not payload['receipt_verified']:
                raise ApiError(422,'EVIDENCE_MISSING','请分别核对整批移交对象，以及接收回执与凭证所指材料。')
            latest=con.execute('SELECT verified_json FROM fact_reviews WHERE event_id=? ORDER BY id DESC LIMIT 1',(event['id'],)).fetchone()
            verified=json.loads(latest[0]) if latest else []
            facts=current_facts(con,event)
            if 'quantity' not in verified or facts['quantity'] is None or fields['quantity']!=facts['quantity']:
                raise ApiError(422,'QUANTITY_UNVERIFIED','须先核实事件整批数量，并与移交数量一致；暂不支持部分移交。')
            institution=con.execute("SELECT * FROM demo_resources WHERE resource_id=? AND kind='institution'",(fields['institution_id'],)).fetchone()
            if not institution or institution['category']!=task['category']:
                raise ApiError(409,'CAPABILITY_MISMATCH','机构能力类别与关联任务不符，请核对实际接收机构。')
            arrival=con.execute("SELECT happened_at FROM task_actions WHERE task_id=? AND action='arrive' ORDER BY id LIMIT 1",(task['id'],)).fetchone()
            if not arrival or datetime.fromisoformat(fields['received_at'])<datetime.fromisoformat(arrival[0]):
                raise ApiError(422,'INVALID_TIME','接收时间不能早于关联任务的已确认到场时间。')
            con.execute("UPDATE handovers SET status='confirmed',confirmed_at=?,confirmation_source=?,record_version=record_version+1 WHERE id=?",(now(),payload['source'].strip(),row['id']))
        else:
            con.execute("UPDATE handovers SET status='voided',record_version=record_version+1 WHERE id=?",(row['id'],))
        updated=con.execute('SELECT * FROM handovers WHERE id=?',(row['id'],)).fetchone()
        return receipt(con,updated,action,payload,key,digest,request_id)
