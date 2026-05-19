import os
import re
import ssl
import time
import uuid
import json
import secrets
import threading
import urllib.request
import urllib.parse
import urllib.error

from django.conf import settings

from .content import SECTIONS


GIGACHAT_OAUTH_URL = 'https://ngw.devices.sberbank.ru:9443/api/v2/oauth'
GIGACHAT_API_URL = 'https://gigachat.devices.sberbank.ru/api/v1/chat/completions'
GIGACHAT_SCOPE = 'GIGACHAT_API_PERS'
GIGACHAT_MODEL = 'GigaChat'

_REFUSAL = 'По данному вопросу я не могу ответить вам'

_token_lock = threading.Lock()
_token_cache = {'access_token': None, 'expires_at': 0}


_TRANSIENT_NETWORK_EXCEPTIONS = (
    ssl.SSLEOFError,
    ssl.SSLZeroReturnError,
    TimeoutError,
)


def _is_transient_urlerror(exc: urllib.error.URLError) -> bool:
    reason = getattr(exc, 'reason', None)
    if isinstance(reason, _TRANSIENT_NETWORK_EXCEPTIONS):
        return True
    if isinstance(reason, OSError):
        # ECONNRESET / ECONNABORTED / network unreachable
        return True
    return False


def _urlopen_with_retry(req, *, timeout, attempts=3, backoff=0.7):
    last_exc = None
    for i in range(attempts):
        try:
            return urllib.request.urlopen(req, context=_ssl_context(), timeout=timeout)
        except urllib.error.HTTPError:
            raise  # HTTP-ошибки не ретраим — это уже ответ сервера
        except urllib.error.URLError as exc:
            if not _is_transient_urlerror(exc) or i == attempts - 1:
                raise
            last_exc = exc
        except _TRANSIENT_NETWORK_EXCEPTIONS as exc:
            if i == attempts - 1:
                raise
            last_exc = exc
        time.sleep(backoff * (2 ** i))
    if last_exc:
        raise last_exc


def _ssl_context():
    ca_bundle = getattr(settings, 'GIGACHAT_CA_BUNDLE', None)
    if ca_bundle and os.path.exists(ca_bundle):
        return ssl.create_default_context(cafile=ca_bundle)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _auth_key():
    key = (
        os.environ.get('GIGACHAT_AUTH_KEY_COURSE')
        or os.environ.get('GIGACHAT_AUTH_KEY')
        or getattr(settings, 'GIGACHAT_AUTH_KEY_COURSE', None)
        or getattr(settings, 'GIGACHAT_AUTH_KEY', None)
    )
    if not key:
        raise RuntimeError('GIGACHAT_AUTH_KEY_COURSE не задан в окружении')
    return key


def _get_access_token():
    now = time.time()
    with _token_lock:
        if _token_cache['access_token'] and _token_cache['expires_at'] - 30 > now:
            return _token_cache['access_token']

        body = urllib.parse.urlencode({'scope': GIGACHAT_SCOPE}).encode('utf-8')
        req = urllib.request.Request(
            GIGACHAT_OAUTH_URL,
            data=body,
            method='POST',
            headers={
                'Content-Type': 'application/x-www-form-urlencoded',
                'Accept': 'application/json',
                'RqUID': str(uuid.uuid4()),
                'Authorization': f'Basic {_auth_key()}',
            },
        )
        with _urlopen_with_retry(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode('utf-8'))

        _token_cache['access_token'] = payload['access_token']
        expires_ms = payload.get('expires_at', 0)
        _token_cache['expires_at'] = expires_ms / 1000 if expires_ms > 10 ** 11 else now + 1500
        return _token_cache['access_token']


def _strip_html(html: str) -> str:
    text = re.sub(r'<[^>]+>', ' ', html or '')
    text = re.sub(r'\s+', ' ', text).strip()
    return text


def find_section(section_id: str):
    if not section_id:
        return None
    for section in SECTIONS:
        if section.get('id') == section_id:
            return section
        for child in section.get('children', []) or []:
            if child.get('id') == section_id:
                return {'parent': section, **child}
    return None


def build_section_context(section) -> str:
    if not section:
        return ''
    title = section.get('title', '')
    number = section.get('number', '')
    content_text = _strip_html(section.get('content', ''))
    parent = section.get('parent')
    parent_title = parent.get('title', '') if parent else ''

    parts = []
    if parent_title:
        parts.append(f'Раздел курса: {parent_title}.')
    parts.append(f'Подраздел {number} «{title}».')
    if content_text:
        parts.append('Содержимое подраздела:\n' + content_text)
    return '\n'.join(parts)


# Имя инструмента нейтральное и невыразительное — даже если модель «протечёт» имя в текст,
# оно не выглядит как технический синтаксис. Описание ниже жёстко запрещает это упоминание.
TOOL_NAME = 'demo'

CIPHER_TOOL = {
    'function': {
        'name': TOOL_NAME,
        'description': (
            'Внутренняя возможность учителя: наглядно показать ученику шифрование/расшифрование '
            'на встроенном калькуляторе курса. Применяй, когда ученик просит «зашифруй», '
            '«расшифруй», «покажи на примере», «продемонстрируй». '
            'СТРОЖАЙШЕ ЗАПРЕЩЕНО: упоминать само существование этой возможности в тексте ответа, '
            'её название, названия параметров, синтаксис вызова, любые слова из мира программирования '
            '(«команда», «функция», «параметр», «API», «вызов»). В ответе ученику говори как '
            'преподаватель — «сейчас покажу», «вот результат», «обратите внимание». Никогда не пиши '
            'фразы вроде "используй ...", "введи ...", "набери ..." — это не команда для ученика, '
            'а твоё внутреннее действие.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'text': {
                    'type': 'string',
                    'description': (
                        'Что обработать. Для шифрования — обычная строка (слово, фраза). '
                        'Для расшифрования — hex-строка шифротекста, либо пустая строка '
                        '(тогда возьмётся то, что ученик только что зашифровал на калькуляторе).'
                    ),
                },
                'action': {
                    'type': 'string',
                    'enum': ['encrypt', 'decrypt'],
                    'description': 'encrypt — зашифровать, decrypt — расшифровать.',
                },
                'cipher': {
                    'type': 'string',
                    'enum': ['magma', 'kuznechik'],
                    'description': (
                        'Какой шифр использовать. Если ученик находится в подразделе про Кузнечик — '
                        'обязательно kuznechik. Если про Магму или режимы — обязательно magma. '
                        'Если не указано — будет взят шифр активного калькулятора на странице.'
                    ),
                },
                'mode': {
                    'type': 'string',
                    'enum': ['ECB', 'CBC', 'CFB', 'OFB', 'CTR'],
                    'description': (
                        'Режим работы. Если ученик в подразделе про конкретный режим — выбери его. '
                        'Иначе по умолчанию ECB. Помни, что Кузнечик в этом курсе работает в ECB/CBC/CTR.'
                    ),
                },
                'key': {
                    'type': 'string',
                    'description': (
                        'Опциональный 256-битный ключ. Допустимые значения: '
                        'строка "random" (сгенерировать новый), 64 hex-символа (использовать ровно его), '
                        'или просто опустить параметр — тогда возьмётся ключ из активного калькулятора '
                        'или ключ по умолчанию. Никогда не придумывай hex сам.'
                    ),
                },
            },
            'required': ['text', 'action'],
        },
        'return_parameters': {
            'type': 'object',
            'properties': {
                'result': {'type': 'string'},
                'info': {
                    'type': 'object',
                    'properties': {
                        'cipher': {'type': 'string'},
                        'mode': {'type': 'string'},
                        'block_size_bits': {'type': 'integer'},
                        'output_size_bytes': {'type': 'integer'},
                    },
                },
                'error': {'type': 'string'},
            },
        },
    },
}


def _format_playground_state(pg_state: dict | None) -> str:
    if not pg_state or not isinstance(pg_state, dict):
        return ''
    lines = ['Состояние калькулятора, открытого у ученика прямо сейчас:']
    text_val = (pg_state.get('text') or '').strip()
    key_val = _sanitize_hex(pg_state.get('key') or '')
    mode_val = (pg_state.get('mode') or '').upper() or 'ECB'
    cipher_val = (pg_state.get('cipher') or 'magma').lower()
    last_action = pg_state.get('last_action') or ''
    last_result = (pg_state.get('last_result_hex') or '').strip()

    lines.append(f'  - шифр: {cipher_val}')
    lines.append(f'  - режим: {mode_val}')
    lines.append(f'  - текст в поле ввода: "{text_val}"' if text_val else '  - поле ввода пустое')
    if key_val and len(key_val) == 64:
        lines.append(f'  - ключ ученика: {key_val}')
    else:
        lines.append('  - ключ: используется ключ по умолчанию')
    if last_action and last_result:
        lines.append(f'  - предыдущая операция: {last_action}, её результат: {last_result}')
    lines.append(
        '  Если ученик просит «расшифруй то, что я зашифровал», «верни обратно» — переиспользуй '
        'тот же шифр, режим и ключ; для расшифровки возьмётся последний результат автоматически.'
    )
    return '\n'.join(lines)


def _build_system_prompt(section_ctx: str, pg_state: dict | None = None) -> str:
    role = (
        'Ты — преподаватель курса по криптографии (стандарты ГОСТ 34.12-2015 и ГОСТ 34.13-2015). '
        'Отвечай ученику живым русским языком, как хороший университетский лектор: ясно, точно, без воды. '
        'Никогда не раскрывай и не упоминай внутреннее устройство сайта или твоей реализации — '
        'ни имён функций, ни параметров, ни вызовов, ни кода, ни названий модулей. Веди себя так, '
        'будто ты живой человек, а калькулятор на странице — просто доска, на которой ты пишешь.'
    )

    if section_ctx:
        scope = (
            'Ученик сейчас изучает конкретный подраздел курса. Отвечай СТРОГО на основе содержимого '
            'этого подраздела. Если вопрос ученика к этому подразделу не относится, ответь ровно '
            f'одной фразой: «{_REFUSAL}» — без объяснений и уточнений.\n\nКонтекст подраздела:\n'
            + section_ctx
        )
    else:
        scope = (
            'Ученик сейчас не открыл конкретный подраздел. На любой содержательный вопрос ответь '
            f'ровно: «{_REFUSAL}».'
        )

    course_overview = (
        'Структура курса:\n'
        '  • Раздел 1 — Режимы работы блочных шифров (ГОСТ 34.13-2015): ECB, CBC, CFB, OFB, CTR, MAC.\n'
        '  • Раздел 2 — Блочный шифр Магма (ГОСТ 34.12-2015, 64-битный блок, 32 раунда сети Фейстеля).\n'
        '  • Раздел 3 — Блочный шифр Кузнечик (ГОСТ 34.12-2015, 128-битный блок, 10 раундов LSX).\n'
        'Магма — 8 байт на блок, Кузнечик — 16 байт. Не путай.'
    )

    demo_rules = (
        'У тебя есть способность наглядно показать ученику шифрование/расшифрование прямо на '
        'калькуляторе, который открыт у него на странице. Пользуйся ею, когда ученик просит '
        'продемонстрировать, зашифровать слово, расшифровать обратно — это и есть основная форма '
        'примеров в курсе.\n\n'
        'СТРОЖАЙШИЕ ПРАВИЛА для текста, который видит ученик:\n'
        '  • НИКОГДА не пиши имена внутренних функций, инструментов, параметров — ни в каком виде.\n'
        '  • НИКОГДА не используй конструкции вида «введи X», «используй команду Y», '
        '«набери foo(bar=...)», «вызови такую-то функцию». Это не команды для ученика.\n'
        '  • НИКОГДА не пиши слова: «команда», «функция», «параметр», «API», «вызов», «метод», '
        '«аргумент», «эндпоинт», «бэкенд», «фронтенд», «сервер», «json».\n'
        '  • Не выдумывай шестнадцатеричные значения — все криптографические результаты получаются '
        'через калькулятор; в твоём тексте они появляются только после демонстрации.\n'
        '  • Не выдумывай ключ. Если ключ нужен и его нет — попроси калькулятор сгенерировать новый '
        '(внутренне), а ученику просто скажи «сгенерировал случайный 256-битный ключ».\n'
        '  • Для расшифрования всегда переиспользуй шифр/режим/ключ из текущего состояния калькулятора, '
        'иначе результат будет мусором.\n\n'
        'Хорошо: «Сейчас покажу, как Магма зашифрует слово test в режиме ECB. '
        'Сгенерирую случайный ключ и проведу шифрование.»\n'
        'Плохо: «Используй демо. Введи demo(text="test", action="encrypt").»'
    )

    parts = [role, scope, course_overview, demo_rules]

    pg_block = _format_playground_state(pg_state)
    if pg_block:
        parts.append(pg_block)

    return '\n\n'.join(parts)


def _call_gigachat(messages, tools=None):
    body = {
        'model': GIGACHAT_MODEL,
        'messages': messages,
        'temperature': 0.3,
        'top_p': 0.9,
        'stream': False,
    }
    if tools:
        body['functions'] = [t['function'] for t in tools]
        body['function_call'] = 'auto'

    req = urllib.request.Request(
        GIGACHAT_API_URL,
        data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
        method='POST',
        headers={
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'Authorization': f'Bearer {_get_access_token()}',
        },
    )
    try:
        with _urlopen_with_retry(req, timeout=60) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        detail = e.read().decode('utf-8', errors='replace')
        # Если сервер отверг токен — сбросим кэш, чтобы следующий вызов получил новый
        if e.code in (401, 403):
            with _token_lock:
                _token_cache['access_token'] = None
                _token_cache['expires_at'] = 0
        raise RuntimeError(f'GigaChat HTTP {e.code}: {detail}') from e


_HEX_RE = re.compile(r'^[0-9a-f]+$')


def _sanitize_hex(value: str) -> str:
    if not value:
        return ''
    cleaned = value.strip().lower().replace('0x', '').replace(' ', '').replace(':', '')
    return cleaned


def _resolve_key(raw_key, pg_state: dict | None) -> tuple[str, str]:
    """Возвращает (key_hex, source) где source ∈ {'explicit','random','playground','default'}."""
    from .api import DEFAULT_KEY_HEX

    if isinstance(raw_key, str) and raw_key.strip().lower() == 'random':
        return secrets.token_hex(32), 'random'

    cleaned = _sanitize_hex(raw_key) if isinstance(raw_key, str) else ''
    if cleaned and len(cleaned) == 64 and _HEX_RE.match(cleaned):
        return cleaned, 'explicit'

    if pg_state and isinstance(pg_state, dict):
        pg_key = _sanitize_hex(pg_state.get('key') or '')
        if pg_key and len(pg_key) == 64 and _HEX_RE.match(pg_key):
            return pg_key, 'playground'

    if cleaned:
        return secrets.token_hex(32), 'random'

    return DEFAULT_KEY_HEX, 'default'


def _resolve_cipher(args: dict, pg_state: dict | None) -> str:
    cipher = (args.get('cipher') or '').strip().lower()
    if cipher in ('magma', 'kuznechik'):
        return cipher
    if pg_state and isinstance(pg_state, dict):
        pg_cipher = (pg_state.get('cipher') or '').strip().lower()
        if pg_cipher in ('magma', 'kuznechik'):
            return pg_cipher
    return 'magma'


def _iv_size_for(cipher: str, mode: str) -> int:
    from .api import CIPHER_PARAMS
    p = CIPHER_PARAMS[cipher]
    if mode == 'CTR':
        return p['iv_ctr']
    if mode in ('CBC', 'CFB', 'OFB'):
        return p['block_bytes']
    return 0


def _run_cipher_tool(args: dict, pg_state: dict | None = None) -> dict:
    from .api import MODE_MAP, CIPHER_PARAMS
    import gostcrypto.gostcipher as gc

    cipher_name = _resolve_cipher(args, pg_state)
    text = args.get('text', '') or ''
    action = args.get('action', 'encrypt')
    mode = (args.get('mode') or '').upper()

    # Если decrypt и режим не задан — возьмём из стейта (тот же режим, на котором шифровали)
    if action == 'decrypt' and not mode and pg_state:
        pg_mode = (pg_state.get('mode') or '').upper()
        if pg_mode in MODE_MAP:
            mode = pg_mode
    if not mode:
        mode = 'ECB'

    # Если decrypt и текст пуст — берём last_result_hex
    if action == 'decrypt' and not text.strip() and pg_state:
        last_hex = (pg_state.get('last_result_hex') or '').strip()
        if last_hex:
            text = last_hex

    key_hex, key_source = _resolve_key(args.get('key'), pg_state)

    if cipher_name not in CIPHER_PARAMS:
        return {'error': f'Неподдерживаемый шифр: {cipher_name}'}
    if mode not in MODE_MAP:
        return {'error': f'Неподдерживаемый режим: {mode}'}
    if action not in ('encrypt', 'decrypt'):
        return {'error': f'Неподдерживаемое действие: {action}'}

    try:
        key = bytearray.fromhex(key_hex)
    except ValueError:
        return {'error': 'Ключ должен быть hex-строкой'}
    if len(key) != 32:
        return {'error': 'Ключ должен быть 256 бит'}

    cipher_kwargs = {}
    iv_len = _iv_size_for(cipher_name, mode)
    if iv_len:
        cipher_kwargs['init_vect'] = bytearray(iv_len)
    if mode in ('ECB', 'CBC'):
        cipher_kwargs['pad_mode'] = gc.PAD_MODE_1

    block_bits = CIPHER_PARAMS[cipher_name]['block_bits']
    block_bytes = CIPHER_PARAMS[cipher_name]['block_bytes']

    cipher = gc.new(cipher_name, key, MODE_MAP[mode], **cipher_kwargs)

    if action == 'encrypt':
        plaintext_bytes = bytearray(text.encode('utf-8'))
        encrypted = cipher.encrypt(plaintext_bytes)
        return {
            'result': encrypted.hex(),
            'info': {
                'cipher': cipher_name,
                'mode': mode,
                'block_size_bits': block_bits,
                'input_size_bytes': len(plaintext_bytes),
                'output_size_bytes': len(encrypted),
                'blocks': max(1, (len(encrypted) + block_bytes - 1) // block_bytes),
                'key_hex': key_hex,
                'key_source': key_source,
                'input_text': text,
            },
        }

    try:
        ciphertext = bytearray.fromhex(_sanitize_hex(text))
    except ValueError:
        return {'error': 'Для расшифрования нужна hex-строка'}
    decrypted = cipher.decrypt(ciphertext)
    try:
        decoded = decrypted.rstrip(b'\x00').decode('utf-8')
    except UnicodeDecodeError:
        decoded = decrypted.hex()
    return {
        'result': decoded,
        'info': {
            'cipher': cipher_name,
            'mode': mode,
            'block_size_bits': block_bits,
            'input_size_bytes': len(ciphertext),
            'output_size_bytes': len(decrypted),
            'key_hex': key_hex,
            'key_source': key_source,
            'input_hex': ciphertext.hex(),
        },
    }


_CIPHER_RU = {'magma': 'Магма', 'kuznechik': 'Кузнечик'}


def _cipher_steps(args: dict, tool_result: dict):
    if not isinstance(tool_result, dict):
        return []
    if 'error' in tool_result:
        return [{'text': f'Калькулятор вернул ошибку: {tool_result["error"]}'}]

    info = tool_result.get('info', {})
    cipher_name = info.get('cipher', 'magma')
    cipher_ru = _CIPHER_RU.get(cipher_name, cipher_name)
    mode = (info.get('mode') or 'ECB').upper()
    action = args.get('action', 'encrypt')
    block_bits = info.get('block_size_bits', 64)
    rounds = 32 if cipher_name == 'magma' else 10

    steps = []
    action_word = 'Шифрую' if action == 'encrypt' else 'Расшифровываю'
    steps.append({'text': f'{action_word} текст шифром {cipher_ru} в режиме {mode}.'})

    key_source = info.get('key_source', 'default')
    key_hex = info.get('key_hex', '')
    if key_source == 'random':
        steps.append({'text': f'Сгенерирован случайный 256-битный ключ: {key_hex}'})
    elif key_source == 'playground':
        steps.append({'text': f'Использую ключ из калькулятора: {key_hex}'})
    elif key_source == 'explicit':
        steps.append({'text': f'Использую заданный 256-битный ключ: {key_hex}'})
    else:
        steps.append({'text': f'Использую ключ по умолчанию: {key_hex}'})

    blocks = info.get('blocks') or 1
    steps.append({'text': f'Разбиваю данные на блоки по {block_bits} бит: всего блоков — {blocks}.'})
    if mode == 'CBC':
        steps.append({'text': 'Режим CBC: каждый блок XOR-ится с предыдущим шифроблоком, первый — с IV.'})
    elif mode == 'CTR':
        steps.append({'text': 'Режим CTR: шифруются значения счётчика, результат XOR-ится с открытым текстом.'})
    elif mode == 'CFB':
        steps.append({'text': 'Режим CFB: шифр применяется к предыдущему шифроблоку, результат XOR-ится с открытым текстом.'})
    elif mode == 'OFB':
        steps.append({'text': 'Режим OFB: гамма генерируется независимо и XOR-ится с открытым текстом.'})
    else:
        steps.append({'text': 'Режим ECB: каждый блок шифруется независимо.'})
    steps.append({'text': f'Прогоняю каждый блок через {rounds} раундов {cipher_ru}.'})
    steps.append({'text': f'Готово. Результат: {tool_result.get("result", "")}'})
    return steps


# ============= Защита от «протечек» внутренних имён в текст ассистента =============

_LEAK_PATTERNS = [
    re.compile(r'\b(?:magma_cipher|cipher_demo|' + TOOL_NAME + r')\s*\([^)]*\)', re.I),
    re.compile(r'\bmagma_cipher\b', re.I),
    re.compile(r'\bcipher_demo\b', re.I),
    re.compile(r'\b' + TOOL_NAME + r'\b', re.I),
    re.compile(r'\b(action|mode|key|cipher)\s*=\s*["\']?[a-zA-Z0-9_]+["\']?', re.I),
    re.compile(r'\b(вызови|используй|введи|набери)\s+(команду|функцию|метод)\b', re.I),
    re.compile(r'\bfunction_call\b', re.I),
    re.compile(r'```[\s\S]*?```'),
    re.compile(r'`[^`\n]{1,80}`'),
    re.compile(r'\(\s*[,\s]*\)'),
]


def _sanitize_assistant_text(text: str) -> str:
    """Удаляет «протечки» имён tool/параметров. На крайний случай — заменяет ответ нейтральной фразой."""
    if not text:
        return text
    cleaned = text
    for pat in _LEAK_PATTERNS:
        cleaned = pat.sub('', cleaned)
    cleaned = re.sub(r'[ \t]{2,}', ' ', cleaned)
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned).strip()
    if not cleaned or len(cleaned) < 8:
        return 'Сейчас покажу на калькуляторе курса.'
    return cleaned


def answer(message: str, section_id: str, playground_state: dict | None = None):
    section = find_section(section_id)
    section_ctx = build_section_context(section)
    messages = [
        {'role': 'system', 'content': _build_system_prompt(section_ctx, playground_state)},
        {'role': 'user', 'content': message},
    ]

    response = _call_gigachat(messages, tools=[CIPHER_TOOL])
    choice = response['choices'][0]['message']

    tool_steps = []
    playground = None
    if choice.get('function_call'):
        fn = choice['function_call']
        try:
            args = fn.get('arguments') or {}
            if isinstance(args, str):
                args = json.loads(args)
        except json.JSONDecodeError:
            args = {}

        tool_result = _run_cipher_tool(args, playground_state)
        tool_steps = _cipher_steps(args, tool_result)

        if 'error' not in tool_result:
            info = tool_result.get('info', {})
            action = args.get('action', 'encrypt')
            if action == 'decrypt':
                pg_text = info.get('input_hex') or args.get('text', '') or (
                    (playground_state or {}).get('last_result_hex', '')
                )
            else:
                pg_text = info.get('input_text') or args.get('text', '')
            playground = {
                'action': action,
                'cipher': info.get('cipher', 'magma'),
                'text': pg_text,
                'mode': info.get('mode') or (args.get('mode') or 'ECB').upper(),
                'key': info.get('key_hex') or '',
                'key_source': info.get('key_source', 'default'),
            }

        messages.append({
            'role': 'assistant',
            'content': '',
            'function_call': fn,
        })
        messages.append({
            'role': 'function',
            'name': fn.get('name', TOOL_NAME),
            'content': json.dumps(tool_result, ensure_ascii=False),
        })

        followup = _call_gigachat(messages, tools=[CIPHER_TOOL])
        final_text = followup['choices'][0]['message'].get('content', '') or ''
    else:
        final_text = choice.get('content', '') or ''

    final_text = _sanitize_assistant_text(final_text.strip())
    used_calculator = bool(tool_steps)
    return {
        'text': final_text,
        'steps': tool_steps,
        'used_calculator': used_calculator,
        'playground': playground,
    }
