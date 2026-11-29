"""Bounded, dated public-text lookup. No business state, network, or model calls."""
import copy
import hashlib
import json
import re
import time
import uuid
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

VERSION = 'public-reference-v1'
CATALOG = 'outputs/第64步_公开依据目录.json'
SNAPSHOT = 'outputs/evidence/step64-public-corpus/fetched-extraction.txt'
URL = 'https://www.forestry.gov.cn/c/www/gkbmgz/300093.jhtml'
NUMBERS = dict(enumerate(('一', '二', '三', '四', '五', '六', '七', '八',
                          '九', '十', '十一', '十二', '十三', '十四', '十五', '十六'), 1))
ARTICLE_IDS = {f'ORDER47-A{n:02}' for n in (2, 3, 4, 6, 8, 9, 11, 16)}
TERMS = {
    2: ('适用范围', '适用对象', '海洋', '水生', '陆生'),
    3: ('原则', '就近', '就地', '科学', '买卖'),
    4: ('跨区', '跨行政', '协调', '主管职责'),
    6: ('报告', '向谁', '报告对象'),
    8: ('接收', '接收凭证', '登记'),
    9: ('隔离', '检疫', '治疗义务'),
    11: ('档案', '全过程', '音视频', '记录'),
    16: ('何时', '施行', '生效日期'),
}
BOUNDARY = ('仅查阅2017年公布文本，施行日期为2018-01-01；现行效力及当地适用待核实。'
            '适用对象为依法受保护的陆生野生动物。本次没有报告、调度或业务保存操作。')
EXCLUSIONS = (
    ('current_validity_unverified', r'现行|仍有效|目前有效|截至|今天.*有效|现在.*有效'),
    ('no_contact_data', r'电话|号码|地址|联系方式'),
    ('no_medical_instructions', r'用.*药|剂量|怎么治疗|如何治疗|抓捕|放生'),
    ('no_national_basis_local_news_not_norm', r'零报告|日报告|24小时'),
    ('not_covered', r'年度|年报|补助|放归|死亡处理|当地规定|本市规定'),
)


class ReferenceError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def require(condition):
    if not condition:
        raise ReferenceError('CORPUS_INVALID')


def strict_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def china_today():
    return datetime.now(timezone(timedelta(hours=8))).date()


def iso(value):
    require(type(value) is str)
    parsed = date.fromisoformat(value)
    require(parsed.isoformat() == value)
    return parsed


class PublicReferenceSearch:
    """Host-owned paths and clock; callers provide only a question or reference IDs."""

    def __init__(self, project_root=None, *, today=china_today, monotonic=time.monotonic):
        self.root = Path(project_root or Path(__file__).resolve().parents[2]).resolve()
        self.today = today
        self.monotonic = monotonic
        self._requests = OrderedDict()

    def _load(self):
        try:
            def read(relative, maximum):
                path = self.root / relative
                require(path.resolve().is_relative_to(self.root))
                with path.open('rb') as handle:
                    raw = handle.read(maximum + 1)
                require(len(raw) <= maximum)
                return raw

            raw = read(CATALOG, 2_000_000)
            snapshot = read(SNAPSHOT, 512_000)
            def invalid_constant(value):
                raise ReferenceError('CORPUS_INVALID')
            pack = json.loads(raw.decode('utf-8'), object_pairs_hook=strict_object,
                              parse_constant=invalid_constant)
            text = snapshot.decode('utf-8')
            checksum = digest(snapshot)
            require(pack['version'] == 'public-corpus-0.1')
            require(pack['scope'] == 'public_source_provenance_only')
            pubs = pack['publications']
            chunks = pack['chunks']
            require(type(pubs) is list and len(pubs) == 4)
            require(type(chunks) is list and len(chunks) == 8)
            require({p['id'] for p in pubs} == {'PUB-01', 'PUB-02', 'PUB-03', 'PUB-04'})
            require({c['id'] for c in chunks} == ARTICLE_IDS)
            primary = next(p for p in pubs if p['id'] == 'PUB-03')
            require(pack['primary_publication_id'] == primary['id'])
            variants = pack['publication_variants']
            require(type(variants) is list)
            for variant in variants:
                require(type(variant['blocking_substantive_conflict_observed']) is bool)
                require(type(variant['publications']) is list)
            conflicted = any(v['blocking_substantive_conflict_observed'] and primary['id'] in v['publications']
                             for v in variants)
            today = self.today()
            require(type(today) is date)
            filtered = []
            allowed = set()
            for p in pubs:
                require(all(k in p for k in ('access', 'document_type', 'document_id',
                    'current_validity', 'review_status', 'withdrawn_at', 'superseded_by',
                    'review_due', 'effective_from', 'effective_until', 'promulgated_at',
                    'allowed_use', 'national_normative_eligible', 'region', 'subject_scope')))
                require(p['snapshot'] == SNAPSHOT and p['snapshot_sha256'] == checksum)
                require(p['index_unit'] == 'unicode_codepoints')
                require(type(p['start']) is int and type(p['end']) is int)
                require(0 <= p['start'] < p['end'] <= len(text))
                require(text[p['start']:p['end']].startswith('# '+p['title']+'\nURL: '+p['url']+'\n'))
                due = iso(p['review_due'])
                start = iso(p['effective_from']) if p['effective_from'] is not None else None
                end = iso(p['effective_until']) if p['effective_until'] is not None else None
                if end is not None:
                    require(start is not None and end >= start)
                if p['withdrawn_at'] is not None:
                    iso(p['withdrawn_at'])
                reason = None
                if p['access'] != 'public_read_only':
                    reason = 'access_excluded'
                elif p['document_type'] != 'departmental_rule_publication':
                    reason = 'not_national_rule'
                elif p['withdrawn_at'] is not None or p['superseded_by'] is not None:
                    reason = 'withdrawn_or_superseded'
                elif conflicted and p['id'] == primary['id']:
                    reason = 'substantive_conflict'
                elif p['review_status'] != 'pending_professional_review':
                    reason = 'review_state_excluded'
                elif p['current_validity'] != 'pending_authoritative_recheck':
                    reason = 'validity_state_excluded'
                elif due <= today:
                    reason = 'review_due'
                elif start is None or start > today or (end is not None and end < today):
                    reason = 'outside_date_range'
                elif p['id'] != 'PUB-03':
                    reason = 'corroboration_only'
                else:
                    require(p['document_id'] == 'ORDER-47-20171201' and p['url'] == URL)
                    require(p['promulgated_at'] == '2017-12-01' and p['effective_from'] == '2018-01-01')
                    require(p['allowed_use'] == 'dated_original_excerpt_with_pending_validity_label')
                    require(p['national_normative_eligible'] is False)
                    allowed.add(p['id'])
                if reason:
                    filtered.append({'publication_id': p['id'], 'reason': reason})
            require(primary['url'] == URL)
            for c in chunks:
                require(c['publication_id'] == primary['id'] and c['document_id'] == primary['document_id'])
                n = c['article_number']
                require(type(n) is int and c['id'] == f'ORDER47-A{n:02}')
                require(c['index_unit'] == 'unicode_codepoints' and c['snapshot_sha256'] == checksum)
                require(c['citation_url'] == URL and c['interpretation_in_quote'] is False)
                require(c['applicability_article_id'] == 'ORDER47-A02')
                require(c['effective_date_article_id'] == 'ORDER47-A16')
                a, b = c['start'], c['end']
                require(type(a) is int and type(b) is int)
                require(primary['start'] <= a < b <= primary['end'])
                require(text[a:b] == c['quote'] and c['quote'].startswith('第'+NUMBERS[n]+'条 '))
                # A valid substring must also be the complete source article.
                marks = list(re.finditer(r'第[一二三四五六七八九十]+条\s',
                                        text[primary['start']:primary['end']]))
                require(len(marks) == 16)
                left = primary['start'] + marks[n-1].start()
                right = primary['start'] + marks[n].start() if n < 16 else primary['end']
                require(c['quote'] == text[left:right].strip() and a == left)
            return {'pack': pack, 'primary': primary, 'chunks': chunks,
                    'filtered': filtered, 'allowed': allowed,
                    'basis': digest(raw+b'\0'+snapshot)}
        except ReferenceError:
            raise
        except (OSError, UnicodeError, ValueError, KeyError, TypeError, IndexError, StopIteration, RecursionError):
            raise ReferenceError('CORPUS_INVALID') from None

    def _prune(self):
        now = self.monotonic()
        for ident, saved in list(self._requests.items()):
            if now >= saved['expires']:
                del self._requests[ident]
        while len(self._requests) > 64:
            self._requests.popitem(last=False)

    def search(self, question):
        started = time.perf_counter()
        request_id = 'ref-'+uuid.uuid4().hex
        trace = {'request_id': request_id, 'engine_version': VERSION, 'method': 'article_or_finite_terms',
                 'filtered': [], 'candidates': [], 'query': question[:300] if type(question) is str else None}
        result = {'request_id': request_id, 'status': 'no_basis', 'reason': 'not_covered',
                  'answer': '本批资料未覆盖这个问题，请人工核实。', 'boundary': BOUNDARY,
                  'hits': [], 'context': [], 'trace': trace}
        try:
            if type(question) is not str or not 1 <= len(question) <= 300 or not question.strip():
                raise ReferenceError('INVALID_QUERY')
            data = self._load()
            trace.update(basis=data['basis'], corpus_version=data['pack']['version'],
                         filtered=data['filtered'])
            reason = next((name for name, pattern in EXCLUSIONS if re.search(pattern, question)), None)
            numbers = re.findall(r'第([一二三四五六七八九十百零〇0-9]+)条', question)
            requested = []
            for value in numbers:
                requested.append(int(value) if value.isascii() and value.isdigit()
                                 else next((k for k, v in NUMBERS.items() if v == value), -1))
            if 'PUB-03' not in data['allowed']:
                reason = 'source_filtered'
            elif requested and any(f'ORDER47-A{n:02}' not in ARTICLE_IDS for n in requested):
                reason = 'article_not_covered'
            if reason:
                result['reason'] = reason
            else:
                scored = []
                for c in data['chunks']:
                    n = c['article_number']
                    terms = [term for term in TERMS[n] if term in question]
                    score = (100 if n in requested else 0) if requested else sum(len(t) for t in terms)
                    if score:
                        scored.append((score, n, terms, c))
                scored.sort(key=lambda item: (-item[0], item[1]))
                trace['candidates'] = [{'article_id': c['id'], 'score': score, 'matched_terms': terms}
                                       for score, n, terms, c in scored]
                if scored:
                    def citation(c):
                        return {'citation_id': request_id+':'+c['id'], 'article_id': c['id'],
                                'publication_id': c['publication_id'], 'title': '野生动物收容救护管理办法',
                                'quote': c['quote'], 'url': c['citation_url'], 'start': c['start'],
                                'end': c['end'], 'index_unit': 'unicode_codepoints',
                                'snapshot_sha256': c['snapshot_sha256'], 'basis': data['basis'],
                                'corpus_version': data['pack']['version'], 'promulgated_at': '2017-12-01',
                                'effective_from': '2018-01-01', 'current_validity': 'pending_authoritative_recheck'}
                    result['hits'] = [citation(c) for _, _, _, c in scored[:3]]
                    result['context'] = [citation(c) for c in data['chunks']
                                         if c['id'] in {'ORDER47-A02', 'ORDER47-A16'}]
                    result.update(status='dated_excerpt', reason='dated_original_only',
                                  answer='2017年公布的《野生动物收容救护管理办法》相关原文如下。')
            fresh = self._load()
            if fresh['basis'] != data['basis'] or fresh['allowed'] != data['allowed']:
                raise ReferenceError('CORPUS_CHANGED')
            if result['hits']:
                self._requests[request_id] = {
                    'expires': self.monotonic()+600, 'basis': data['basis'],
                    'citations': {c['citation_id']: copy.deepcopy(c)
                                  for c in result['hits']+result['context']}}
        except ReferenceError as exc:
            result.update(status='unavailable' if exc.code != 'INVALID_QUERY' else 'invalid_query',
                          reason=exc.code, answer='本次依据查询未完成，请核对输入或人工查阅来源。',
                          hits=[], context=[])
            trace['candidates'] = []
        self._prune()
        trace.update(reason=result['reason'], returned_article_ids=[c['article_id'] for c in result['hits']],
                     retrieval_count=len(result['hits']),
                     elapsed_ms=round((time.perf_counter()-started)*1000, 3))
        return result

    def resolve(self, request_id, citation_id):
        self._prune()
        if type(request_id) is not str or type(citation_id) is not str:
            raise ReferenceError('REFERENCE_NOT_FOUND')
        saved = self._requests.get(request_id)
        if saved is None or citation_id not in saved['citations']:
            raise ReferenceError('REFERENCE_NOT_FOUND')
        try:
            data = self._load()
        except ReferenceError:
            self._requests.pop(request_id, None)
            raise ReferenceError('REFERENCE_STALE') from None
        if data['basis'] != saved['basis'] or 'PUB-03' not in data['allowed']:
            self._requests.pop(request_id, None)
            raise ReferenceError('REFERENCE_STALE')
        return copy.deepcopy(saved['citations'][citation_id])
