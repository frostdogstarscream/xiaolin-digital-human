"""Read-only studio questions and source references for the dedicated preview."""
import json
import re
import unicodedata


def normalized(text):
    text = unicodedata.normalize('NFKC', text).lower()
    text = text.translate(str.maketrans('〇零一二三四五六七八九', '00123456789'))
    return re.sub(r'[^a-z0-9一-鿿]', '', text)


def direct_question(library, text, playing):
    """Only allow a complete, unquoted catalog question to stop playback."""
    exact = getattr(library, 'standalone_question', None)
    key = normalized(text)
    return bool(exact and len(key) >= 6 and re.search('几|哪|多少|什么|怎么|如何|谁|吗|能否|是否', key)
                and key not in normalized(playing) and exact(text))


class StudioLibrary:
    avatar_id = 'peizong'

    def __init__(self, directory):
        self.docs = json.loads((directory / 'demo_role_a_studio_kb_20260901.json').read_text(encoding='utf8'))
        self.entries = {}
        self.aliases = {}
        for line in (directory / 'peizong_qa.psv').read_text(encoding='utf8').splitlines():
            idx, question, aliases, answer = line.split('|')
            key = normalized(question)
            if not 1 <= int(idx) <= len(self.docs) or not answer or not key or key in self.entries:
                raise ValueError('Invalid studio QA')
            self.entries[key] = dict(title=question, content=answer, source_id=int(idx),
                                     source=self.docs[int(idx)-1]['title'])
            for alias in aliases.split('/'):
                term = normalized(alias)
                if len(term) < 2 or self.aliases.setdefault(term, key) != key:
                    raise ValueError('Ambiguous alias ' + alias)
        if {item['source_id'] for item in self.entries.values()} != set(range(1, len(self.docs)+1)):
            raise ValueError('Incomplete studio catalog')
        # Only curated public questions/answers go to the realtime session.
        self.instructions = (
            '你是范晓晴劳模创新示例馆的数字人范晓晴，来宾也叫你范总。用沉稳亲切的普通话自然讲解，数字读清楚。'
            '问候和试音直接简短回应。示例馆和个人情况严格依据下方问答，按用户当前问题回答一两句，追问结合上文。'
            '未提及的内容就说示例馆资料里暂时没有，不猜测，不提供私人联系方式。不要逐条背诵或念出问题。\n'
            + '\n'.join(row['title'] + '？' + row['content'] for row in self.entries.values()) + '\n')

    def standalone_question(self, text):
        """Only complete, curated questions. A keyword hit may depend on prior context."""
        return normalized(text) in self.entries

    def exact_topic(self, question):
        """Return only a catalog title, never visitor text or a partial match."""
        key = normalized(question)
        entry = self.entries.get(key)
        # ASR sometimes adds or drops one polite "请" at the start. Only
        # vary that particle, never a shorter phrase, alias or fuzzy hit.
        # A literal published title always has priority.
        if not entry and key and not key.startswith("请请"):
            alternate = key[1:] if key.startswith("请") else "请" + key
            entry = self.entries.get(alternate)
        return entry["title"] if entry else None

    def lookup(self, query):
        q = normalized(query)
        if not q or re.search('小霖|电话|地址簿|手机|联系|微信|住址|家庭|年龄|身份证|薪|工资|成本|报价|利润|密码|营收|预算|身高|生日|住哪|邮箱|几点|开放时间|邮编|预约', q):
            return []
        if q in self.entries:
            return [self.entries[q]]
        hits = {}
        for term, key in self.aliases.items():
            if term in q:
                hits[key] = max(hits.get(key, 0), len(term))
        years = re.findall(r'(?:19|20)[0-9]{2}', q)
        if years:
            hits = {key:score for key,score in hits.items()
                    if all(year in self.entries[key]['content'] for year in years)}
        ranked = sorted(hits, key=hits.get, reverse=True)
        if not ranked:
            return []
        best = hits[ranked[0]]
        return [self.entries[key] for key in ranked[:2] if hits[key] == best]

    async def request(self, op, **params):
        if op == 'list':
            return dict(count=len(self.entries), documents=len(self.docs), avatar=self.avatar_id,
                        items=list(self.entries.values()))
        if op != 'search':
            raise ValueError('Studio preview is read-only')
        matches = self.lookup(params['query'])
        return dict(status='ok' if matches else 'no_match', matches=matches,
                    message='' if matches else '现有示例馆资料无法核实，请勿猜测。')

    async def search(self, router, turn, query):
        if turn.get('avatar_id') != self.avatar_id or not router.allowed(turn, 'knowledge'):
            return dict(status='stale', matches=[])
        return await self.request('search', query=query)
