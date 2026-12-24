"""Role-owned settings. Resolve only explicit, known role/model pairs."""
from types import MappingProxyType

MODEL = 'qwen-audio-3.1-realtime-flash'
SEED_MODEL = 'doubao-seeduplex-3.0'
MODELS = (MODEL, 'qwen-audio-3.1-realtime-plus', SEED_MODEL)

_ROLES = {
    'xiaolin':{
        'id':'xiaolin',
        'voices':{
            'qwen-audio-3.1-realtime-flash': 'longanqian_v3.1',
            'qwen-audio-3.1-realtime-plus': 'longanqian_v3.1',
            SEED_MODEL: 'zh_female_vv_jupiter_bigtts',
        },
        'seed_label':'豆包 Seeduplex 3.0 · Vivi',
        'persona':'你是专业亲切、灵动博学的女性数字人顾问小霖。不输出JSON或控制标签。',
        'knowledge_rule':'',
        'name':'小霖',
        'short_label':'小霖',
        'role_badge':'小霖 · 全息语音交互',
        'default_wake_word':'小霖小霖',
        'wake_presets':['小霖小霖','你好小霖','嗨小霖'],
        'gestures':['idle','welcome-wave','goodbye-wave','acknowledge-nod','explain-open-palms'],
        'lipsync_model':'xiaolin-dit-v2-256gan',
        'voice_label':'longanqian_v3.1 · 50fps DiT-v2',
        'supports_fay_admin':True,
        'knowledge_db':'capabilities.sqlite3',
        'tts_fallback_voice':'Cherry',
        'samples':[
            '你好小霖，简单介绍一下你自己',
            '你能帮参观来宾做些什么？',
            '说说你的语音打断和连续对话能力',
        ],
    },
    'peizong':{
        'id':'peizong',
        'voices':{
            'qwen-audio-3.1-realtime-flash': 'qwen-audio-3.1-realtime-flash-samplevoice-00000000000000000000000000000002',
            'qwen-audio-3.1-realtime-plus': 'qwen-audio-3.1-realtime-plus-samplevoice-00000000000000000000000000000001',
            SEED_MODEL: 'zh_female_zhixingnv_uranus_bigtts',
        },
        'seed_label':'豆包 Seeduplex 3.0 · 知性女声 2.0',
        'persona':'你是示例馆数字讲解员范晓晴。请用中文简洁回答，不输出 JSON 或命令。',
        'knowledge_rule':'需要核实示例馆资料时调用 coordinate_turn 查询知识库，不得虚构。',
        'name':'范晓晴',
        'short_label':'范晓晴（范总）',
        'role_badge':'范晓晴 · 劳模创新示例馆',
        'default_wake_word':'你好范总，范总你好，范晓晴，范总',
        'wake_presets':['你好范总，范总你好，范晓晴，范总','范晓晴','范总你好'],
        'gestures':['idle','welcome-wave','goodbye-wave','acknowledge-nod','explain-open-palms','explain-emphasize'],
        'lipsync_model':'peizong-v2-dit-256gan-v5',
        'voice_label':'samplevoice 克隆音色 · 50fps DiT-v2 v5',
        'supports_fay_admin':False,
        'knowledge_db':'capabilities_peizong.sqlite3',
        'tts_fallback_voice':'Bellona',
        'samples':[
            '介绍一下范晓晴劳模创新示例馆',
            '示例馆有哪些创新管理制度？',
            '示例馆近年取得了哪些主要获奖成果？',
        ],
    },
}


def _registry(roles):
    result = {}
    databases = set()
    voices = set()
    for aid, data in roles.items():
        if not aid or data['id'] != aid:
            raise ValueError('Invalid avatar identity')
        db = data['knowledge_db']
        if (not isinstance(db, str) or not db.endswith('.sqlite3') or
                db.casefold() in databases or any(c in db for c in '/\\:')):
            raise ValueError('Invalid or shared avatar store')
        databases.add(db.casefold())
        mapping = data['voices']
        if not mapping or not set(mapping).issubset(MODELS) or not all(mapping.values()):
            raise ValueError('Invalid voice mapping')
        if voices.intersection(mapping.values()):
            raise ValueError('Shared avatar voice')
        voices.update(mapping.values())
        result[aid] = MappingProxyType({
            **data, 'voices': MappingProxyType(dict(mapping)),
            **{k: tuple(data[k]) for k in ('gestures','samples','wake_presets')},
        })
    return MappingProxyType(result)


AVATAR_PROFILES = _registry(_ROLES)
del _ROLES


def avatar_profile(avatar_id):
    if not isinstance(avatar_id, str) or avatar_id not in AVATAR_PROFILES:
        raise ValueError('Unsupported avatar id')
    return AVATAR_PROFILES[avatar_id]


def fay_profile(avatar_id):
    """Return the legacy JSON fields only, never engine-only role settings."""
    profile = avatar_profile(avatar_id)
    keys = ('id', 'name', 'short_label', 'role_badge', 'default_wake_word',
            'wake_presets', 'gestures', 'lipsync_model', 'voice_label',
            'supports_fay_admin', 'knowledge_db', 'tts_fallback_voice', 'samples')
    return {k: list(profile[k]) if isinstance(profile[k], tuple) else profile[k] for k in keys}


def voice_for(avatar_id, model=MODEL):
    voices = avatar_profile(avatar_id)['voices']
    if not isinstance(model, str) or model not in voices:
        raise ValueError('Unsupported model for avatar')
    return voices[model]
