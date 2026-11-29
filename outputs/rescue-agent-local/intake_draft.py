"""Ephemeral intake candidates; host-only API, no persistence or business actions."""
import copy
import json
import secrets
import threading
import time
import uuid
from datetime import datetime, timezone

from server import validate
from storage import ApiError, FACT_FIELDS

ORDER = ('personnel_risk', 'location_label', 'observed_at', 'animal_description', 'quantity')
QUESTIONS = {
    'personnel_risk': '是否有人受伤或存在人员危险？',
    'location_label': '观察地点在哪里？',
    'observed_at': '具体观察时间是什么（含日期和时区）？',
    'animal_description': '观察到的动物及情况是什么？',
    'quantity': '观察到几只动物？',
}
STATES = {'missing', 'reported', 'ambiguous', 'conflict'}


def reject(code, status=422):
    raise ApiError(status, code, '草稿请求未完成，请保留原话并核对当前版本。')


def empty_candidates():
    return {field: {'state': 'missing', 'value': None, 'evidence': []} for field in FACT_FIELDS}


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                reject('INVALID_CANDIDATES')
            result[key] = value
        return result

    def invalid_number(_):
        reject('INVALID_CANDIDATES')

    if type(raw) is not str or len(raw) > 16000:
        reject('INVALID_CANDIDATES')
    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid_number)
    except (ValueError, RecursionError):
        reject('INVALID_CANDIDATES')


def checked_value(field, value):
    if field == 'personnel_risk' and value is None:
        return
    validate({'description': '草稿字段校验', field: value})
    if field in {'location_label', 'animal_description', 'observed_at'} and value is not None:
        if type(value) is not str or not value.strip():
            reject('INVALID_CANDIDATES')


def parse_candidates(raw, messages):
    data = strict_json(raw)
    if type(data) is not dict or set(data) != {'candidates'} or type(data['candidates']) is not dict:
        reject('INVALID_CANDIDATES')
    if set(data['candidates']) - set(FACT_FIELDS):
        reject('INVALID_CANDIDATES')
    result = empty_candidates()
    for field, candidate in data['candidates'].items():
        if type(candidate) is not dict or set(candidate) != {'state', 'value', 'evidence'}:
            reject('INVALID_CANDIDATES')
        state, value, refs = (candidate[k] for k in ('state', 'value', 'evidence'))
        if type(state) is not str or state not in STATES or type(refs) is not list or len(refs) > 16:
            reject('INVALID_CANDIDATES')
        if state in {'missing', 'conflict'} and value is not None:
            reject('INVALID_CANDIDATES')
        if state == 'missing' and refs or state != 'missing' and not refs:
            reject('INVALID_CANDIDATES')
        if state == 'reported' and value is None or state == 'conflict' and len(refs) < 2:
            reject('INVALID_CANDIDATES')
        if state == 'ambiguous' and value not in (None, 'unknown'):
            reject('INVALID_CANDIDATES')
        checked_value(field, value)
        seen = set()
        for ref in refs:
            if type(ref) is not dict or set(ref) != {'turn_id', 'quote', 'start', 'end'}:
                reject('INVALID_EVIDENCE')
            turn, quote, start, end = (ref[k] for k in ('turn_id', 'quote', 'start', 'end'))
            if type(turn) is not str or turn not in {f'T{i}' for i in range(1, len(messages) + 1)}:
                reject('INVALID_EVIDENCE')
            message = messages[int(turn[1:]) - 1]
            if (type(quote) is not str or not quote or type(start) is not int or type(end) is not int
                    or not 0 <= start < end <= len(message) or message[start:end] != quote):
                reject('INVALID_EVIDENCE')
            signature = (turn, start, end)
            if signature in seen:
                reject('INVALID_EVIDENCE')
            seen.add(signature)
        result[field] = copy.deepcopy(candidate)
    return result


class DraftSession:
    """Construct only in a trusted host for one new-intake synthetic session."""

    def __init__(self, *, clock=time.monotonic):
        self._clock = clock
        self._expires = clock() + 900
        self._capability = secrets.token_urlsafe(32)
        self._id = 'draft-' + uuid.uuid4().hex
        self._key = 'intake-' + uuid.uuid4().hex
        self._revision = 0
        self._messages = []
        self._candidates = empty_candidates()
        self._unknown = set()
        self._prepared = None
        self._closed = False
        self._requests = {}
        self._history = []
        self._copy_source = None
        self._lock = threading.RLock()

    @property
    def capability(self):
        return self._capability

    def mark_copy_source(self, saved_at):
        """Host-only: validated imported content is one restore, not replayed human actions."""
        with self._lock:
            self._revision = 1
            self._requests.clear()
            self._prepared = None
            self._copy_source = {'saved_at': saved_at, 'verified': False}
            self._history = [{'revision': 1, 'action': 'restore_copy',
                              'created_at': datetime.now(timezone.utc).isoformat(),
                              'request_id': 'copy-restore', 'changes': {}}]

    @property
    def draft_id(self):
        return self._id

    def _authorize(self, capability, draft_id):
        if (type(capability) is not str or not capability.isascii()
                or not secrets.compare_digest(capability, self._capability)
                or draft_id != self._id):
            reject('DRAFT_SCOPE', 403)

    def _active(self):
        if self._closed or self._clock() >= self._expires:
            reject('DRAFT_INACTIVE', 410)

    def _view(self):
        unresolved = [f for f in ORDER if f not in self._unknown
                      and self._candidates[f]['state'] in {'missing', 'ambiguous', 'conflict'}]
        unresolved.sort(key=lambda f: self._candidates[f]['state'] != 'conflict')
        danger = self._candidates['personnel_risk']['value'] == 'possible_danger'
        return copy.deepcopy({
            'draft_id': self._id, 'revision': self._revision,
            'state': 'discarded' if self._closed else 'expired' if self._clock() >= self._expires
                     else 'prepared' if self._prepared else 'collecting',
            'messages': self._messages, 'candidates': self._candidates,
            'explicit_unknown': sorted(self._unknown),
            'questions': [{'field': f, 'text': QUESTIONS[f]} for f in unresolved[:3]],
            'safety_notice': '请先确保人员安全，并联系当地应急或专业人员。' if danger else None,
            'content_verified': False, 'prepared': self._prepared,
            'history': self._history,
            'copy_source': self._copy_source,
        })

    def snapshot(self, capability, draft_id):
        with self._lock:
            self._authorize(capability, draft_id)
            return self._view()

    def _change(self, capability, draft_id, revision, request_id, operation, arguments, action):
        with self._lock:
            self._authorize(capability, draft_id)
            self._active()
            if type(request_id) is not str or not 1 <= len(request_id) <= 80:
                reject('INVALID_REQUEST_ID')
            if type(revision) is not int or revision < 0:
                reject('INVALID_REVISION')
            try:
                signature = json.dumps([revision, operation, arguments], ensure_ascii=True,
                                       sort_keys=True, allow_nan=False)
            except (ValueError, TypeError, RecursionError):
                reject('INVALID_REQUEST')
            if request_id in self._requests:
                old_signature, result = self._requests[request_id]
                if old_signature != signature:
                    reject('REQUEST_CONFLICT', 409)
                replay = copy.deepcopy(result)
                replay['history'] = copy.deepcopy(self._history[:result['revision']])
                return replay
            if revision != self._revision:
                reject('DRAFT_STALE', 409)
            if len(self._requests) >= 128:
                reject('DRAFT_REQUEST_LIMIT', 429)
            before = {field: {**copy.deepcopy(self._candidates[field]),
                              'explicit_unknown': field in self._unknown} for field in FACT_FIELDS}
            action()
            self._revision += 1
            changes = {}
            for field in FACT_FIELDS:
                after = {**copy.deepcopy(self._candidates[field]), 'explicit_unknown': field in self._unknown}
                if before[field] != after:
                    changes[field] = {'before': before[field], 'after': after}
            entry = {'revision': self._revision, 'action': operation,
                     'created_at': datetime.now(timezone.utc).isoformat(),
                     'request_id': request_id, 'changes': changes}
            if operation == 'append':
                entry['turn_id'] = 'T' + str(len(self._messages))
            self._history.append(entry)
            result = self._view()
            # Avoid caching a growing copy of the entire history per request.
            self._requests[request_id] = (signature, {k: v for k, v in result.items() if k != 'history'})
            return copy.deepcopy(result)

    def append(self, capability, draft_id, revision, request_id, text):
        def action():
            if type(text) is not str or not text.strip() or not 1 <= len(text) <= 1000:
                reject('MESSAGE_LIMIT')
            messages = self._messages + [text]
            transcript = '\n'.join(f'T{i}：{m}' for i, m in enumerate(messages, 1))
            if len(messages) > 8 or len(transcript) > 2000:
                reject('TRANSCRIPT_LIMIT')
            self._messages = messages
            self._candidates = empty_candidates()
            self._unknown.clear()
            self._prepared = None
        return self._change(capability, draft_id, revision, request_id, 'append', text, action)

    def _install_candidates(self, raw):
        if not self._messages:
            reject('NO_MESSAGES')
        candidates = parse_candidates(raw, self._messages)
        # Extraction cannot overwrite an explicit human choice at this version.
        for field, existing in self._candidates.items():
            if existing['state'] == 'manual':
                candidates[field] = copy.deepcopy(existing)
        self._candidates = candidates
        self._prepared = None

    def apply_candidates(self, capability, draft_id, revision, request_id, raw):
        return self._change(capability, draft_id, revision, request_id, 'candidates', raw,
                            lambda: self._install_candidates(raw))

    def correct(self, capability, draft_id, revision, request_id, field, value, *, unknown=False):
        def action():
            if field not in FACT_FIELDS or type(unknown) is not bool:
                reject('INVALID_CORRECTION')
            if unknown and value is not None:
                reject('INVALID_CORRECTION')
            checked_value(field, value)
            self._candidates[field] = {'state': 'manual', 'value': value, 'evidence': []}
            if unknown or value is None or field == 'personnel_risk' and value == 'unknown':
                self._unknown.add(field)
            else:
                self._unknown.discard(field)
            self._prepared = None
        return self._change(capability, draft_id, revision, request_id,
                            'correct', [field, value, unknown], action)

    def prepare(self, capability, draft_id, revision, request_id, *, reviewed=False, reported_by=None):
        def action():
            if reviewed is not True or not self._messages:
                reject('HUMAN_REVIEW_REQUIRED')
            if any(c['state'] == 'conflict' for c in self._candidates.values()):
                reject('UNRESOLVED_CONFLICT', 409)
            payload = {f: c['value'] if c['state'] in {'reported', 'manual'} else None
                       for f, c in self._candidates.items()}
            payload['personnel_risk'] = payload['personnel_risk'] or 'unknown'
            payload['description'] = '\n'.join(f'T{i}：{m}' for i, m in enumerate(self._messages, 1))
            payload['reported_by'] = reported_by
            validate(payload)
            self._prepared = {'revision': self._revision + 1, 'submission_key': self._key,
                              'payload': payload, 'content_verified': False}
        return self._change(capability, draft_id, revision, request_id, 'prepare',
                            [reviewed, reported_by], action)

    def discard(self, capability, draft_id, revision, request_id):
        def action():
            self._closed = True
            self._prepared = None
        return self._change(capability, draft_id, revision, request_id, 'discard', None, action)

    def extract(self, capability, draft_id, revision, request_id, transport):
        with self._lock:
            self._authorize(capability, draft_id)
            self._active()
            if type(request_id) is not str or not 1 <= len(request_id) <= 80:
                reject('INVALID_REQUEST_ID')
            if request_id in self._requests:
                return self._change(capability, draft_id, revision, request_id, 'extract', None, lambda: None)
            if type(revision) is not int or revision != self._revision:
                reject('DRAFT_STALE', 409)
            if not self._messages:
                reject('NO_MESSAGES')
            context = {'messages': copy.deepcopy(self._messages), 'allowed_fields': list(FACT_FIELDS)}
        started = self._clock()
        try:
            raw = transport(context)
        except Exception:
            reject('EXTRACTION_UNAVAILABLE', 503)
        if self._clock() - started >= 20:
            reject('EXTRACTION_TIMEOUT', 504)
        return self._change(capability, draft_id, revision, request_id, 'extract', None,
                            lambda: self._install_candidates(raw))
