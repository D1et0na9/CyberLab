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


def _ssl_context():
    # Сбер использует собственный корневой сертификат «Минцифры».
    # На время разработки допускаем отключение проверки, но оставляем
    # возможность подложить кастомный CA через настройку.
    ca_bundle = getattr(settings, 'GIGACHAT_CA_BUNDLE', None)
    if ca_bundle and os.path.exists(ca_bundle):
        return ssl.create_default_context(cafile=ca_bundle)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _auth_key():
    key = os.environ.get('GIGACHAT_AUTH_KEY') or getattr(settings, 'GIGACHAT_AUTH_KEY', None)
    if not key:
        raise RuntimeError('GIGACHAT_AUTH_KEY не задан в окружении')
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
        with urllib.request.urlopen(req, context=_ssl_context(), timeout=20) as resp:
            payload = json.loads(resp.read().decode('utf-8'))

        _token_cache['access_token'] = payload['access_token']
        # expires_at приходит в миллисекундах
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


MAGMA_TOOL = {
    'function': {
        'name': 'magma_cipher',
        'description': (
            'Шифрует или расшифровывает текст алгоритмом Магма (ГОСТ 34.12-2015). '
            'Вызывай только когда пользователь явно просит продемонстрировать шифрование/расшифрование '
            'конкретного текста или когда пример уместен в текущем подразделе. '
            'ВАЖНО: при decrypt всегда переиспользуй key и mode из current_playground_state '
            '(если он передан в system-промпте) — иначе расшифровка вернёт мусор. '
            'Никогда не выдумывай шестнадцатеричный ключ сам: либо передай key="random" — '
            'сервер сгенерирует криптостойкий 256-битный ключ и вернёт его, либо опусти параметр key '
            '(тогда возьмётся ключ по умолчанию или ключ из стейта калькулятора, если он передан).'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'text': {
                    'type': 'string',
                    'description': (
                        'Текст для шифрования (обычная строка) или hex-строка шифротекста для расшифрования. '
                        'Для decrypt можно передать пустую строку — тогда возьмётся last_result_hex из '
                        'current_playground_state (то, что пользователь только что зашифровал на калькуляторе).'
                    ),
                },
                'action': {
                    'type': 'string',
                    'enum': ['encrypt', 'decrypt'],
                    'description': 'Операция: encrypt — зашифровать, decrypt — расшифровать.',
                },
                'mode': {
                    'type': 'string',
                    'enum': ['ECB', 'CBC', 'CTR'],
                    'description': 'Режим работы блочного шифра. По умолчанию ECB.',
                },
                'key': {
                    'type': 'string',
                    'description': (
                        '256-битный ключ. Допустимые значения: '
                        '(1) 64 hex-символа — конкретный ключ; '
                        '(2) строка "random" — сервер сгенерирует криптостойкий ключ; '
                        '(3) пропустить параметр — берётся ключ из current_playground_state, '
                        'либо ключ по умолчанию. '
                        'НЕ выдумывай hex вручную: либо "random", либо переиспользуй ключ из стейта.'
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
                        'input_size_bytes': {'type': 'integer'},
                        'output_size_bytes': {'type': 'integer'},
                        'blocks': {'type': 'integer'},
                        'mode': {'type': 'string'},
                        'key_hex': {'type': 'string'},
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
    lines = ['current_playground_state (текущее состояние калькулятора у пользователя):']
    text_val = (pg_state.get('text') or '').strip()
    key_val = _sanitize_hex(pg_state.get('key') or '')
    mode_val = (pg_state.get('mode') or '').upper() or 'ECB'
    last_action = pg_state.get('last_action') or ''
    last_result = (pg_state.get('last_result_hex') or '').strip()

    lines.append(f'  - text (то, что введено в поле "Текст"): "{text_val}"' if text_val else '  - text: пусто')
    if key_val and len(key_val) == 64:
        lines.append(f'  - key (256-битный ключ в hex, ровно тот, что стоит в поле "Ключ"): {key_val}')
    else:
        lines.append('  - key: некорректный или не задан, считай что используется ключ по умолчанию')
    lines.append(f'  - mode: {mode_val}')
    if last_action and last_result:
        lines.append(f'  - last_action: {last_action}')
        lines.append(f'  - last_result_hex (результат предыдущей операции): {last_result}')
    lines.append(
        '  ВАЖНО: если пользователь говорит "расшифруй то, что я зашифровал", '
        '"расшифруй сообщение из калькулятора", "верни обратно" и т.п. — '
        'вызывай magma_cipher с action="decrypt", БЕЗ ключа в args (сервер сам подставит '
        'key из этого стейта), и БЕЗ text (либо text=""), сервер возьмёт last_result_hex.'
    )
    return '\n'.join(lines)


def _build_system_prompt(section_ctx: str, pg_state: dict | None = None) -> str:
    if section_ctx:
        base = (
            'Ты — ассистент внутри учебного курса по криптографии. '
            'Отвечай СТРОГО на основе содержимого указанного подраздела. '
            'Если вопрос пользователя не относится к этому подразделу, '
            f'ответь ровно одной фразой: «{_REFUSAL}» — без объяснений и уточнений.\n\n'
            'Контекст подраздела:\n' + section_ctx
        )
    else:
        base = (
            'Ты — ассистент курса по криптографии. Пользователь сейчас не открыл конкретный подраздел. '
            f'На любой содержательный вопрос отвечай ровно: «{_REFUSAL}».'
        )
    base += (
        '\n\nУ тебя есть встроенный калькулятор шифра Магма — инструмент magma_cipher. '
        'Он представляет собой реальный ГОСТ 34.12-2015, исполняемый на сервере курса. '
        'Если подраздел посвящён шифру Магма (или связанным с ним режимам ECB/CBC/CTR) '
        'и пользователь просит показать пример, продемонстрировать шифрование/расшифрование, '
        '«покажи на калькуляторе», «зашифруй слово X» и т.п. — ОБЯЗАТЕЛЬНО вызови magma_cipher. '
        'Не отказывай со ссылкой на то, что «не можешь показать пример»: калькулятор доступен, '
        'и демонстрация на нём — это и есть основная форма примеров в этом курсе. '
        'Не выдумывай результаты шифрования вручную — только через инструмент. '
        'Не выдумывай шестнадцатеричный ключ: либо передавай key="random" (сервер сгенерирует '
        'и вернёт криптостойкий ключ), либо вообще опусти параметр key — тогда возьмётся ключ '
        'из current_playground_state или ключ по умолчанию. '
        'Для decrypt ВСЕГДА переиспользуй ключ и режим из current_playground_state — иначе '
        'расшифровка вернёт мусор. Если стейт калькулятора показывает last_result_hex и '
        'пользователь просит «расшифруй» без явного hex — передавай text="" и серверу хватит. '
        'После вызова инструмента дай короткий текстовый комментарий к результату.'
    )
    pg_block = _format_playground_state(pg_state)
    if pg_block:
        base += '\n\n' + pg_block
    return base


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
        with urllib.request.urlopen(req, context=_ssl_context(), timeout=60) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        detail = e.read().decode('utf-8', errors='replace')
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
        # модель прислала битый hex — генерируем рабочий ключ, чтобы не падать
        return secrets.token_hex(32), 'random'

    return DEFAULT_KEY_HEX, 'default'


def _run_magma_tool(args: dict, pg_state: dict | None = None) -> dict:
    from .api import MODE_MAP, IV_SIZE
    import gostcrypto.gostcipher as gc

    text = args.get('text', '')
    action = args.get('action', 'encrypt')
    mode = (args.get('mode') or 'ECB').upper()

    # Если decrypt и текст пустой — берём last_result_hex из стейта калькулятора
    if action == 'decrypt' and not (text or '').strip() and pg_state:
        last_hex = (pg_state.get('last_result_hex') or '').strip()
        if last_hex:
            text = last_hex

    # Если decrypt и mode не задан — берём из стейта (тот же режим, что и при шифровании)
    if action == 'decrypt' and not args.get('mode') and pg_state:
        pg_mode = (pg_state.get('mode') or '').upper()
        if pg_mode in ('ECB', 'CBC', 'CTR'):
            mode = pg_mode

    key_hex, key_source = _resolve_key(args.get('key'), pg_state)

    if mode not in MODE_MAP:
        return {'error': f'Неподдерживаемый режим: {mode}'}
    if action not in ('encrypt', 'decrypt'):
        return {'error': f'Неподдерживаемое действие: {action}'}

    try:
        key = bytearray.fromhex(key_hex)
    except ValueError:
        return {'error': 'Ключ должен быть hex-строкой'}
    if len(key) != 32:
        return {'error': 'Ключ должен быть 256 бит (64 hex-символа)'}

    cipher_kwargs = {}
    if mode in ('CBC', 'CTR'):
        cipher_kwargs['init_vect'] = bytearray(IV_SIZE[mode])
    if mode != 'CTR':
        cipher_kwargs['pad_mode'] = gc.PAD_MODE_1

    cipher = gc.new('magma', key, MODE_MAP[mode], **cipher_kwargs)

    if action == 'encrypt':
        plaintext_bytes = bytearray(text.encode('utf-8'))
        encrypted = cipher.encrypt(plaintext_bytes)
        return {
            'result': encrypted.hex(),
            'info': {
                'input_size_bytes': len(plaintext_bytes),
                'output_size_bytes': len(encrypted),
                'blocks': (len(encrypted) + 7) // 8,
                'mode': mode,
                'key_hex': key_hex,
                'key_source': key_source,
                'input_text': text,
            },
        }

    try:
        ciphertext = bytearray.fromhex(_sanitize_hex(text))
    except ValueError:
        return {'error': 'Для расшифрования укажите hex-строку'}
    decrypted = cipher.decrypt(ciphertext)
    try:
        decoded = decrypted.rstrip(b'\x00').decode('utf-8')
    except UnicodeDecodeError:
        decoded = decrypted.hex()
    return {
        'result': decoded,
        'info': {
            'input_size_bytes': len(ciphertext),
            'output_size_bytes': len(decrypted),
            'mode': mode,
            'key_hex': key_hex,
            'key_source': key_source,
            'input_hex': ciphertext.hex(),
        },
    }


def _magma_steps(args: dict, tool_result: dict):
    info = tool_result.get('info', {}) if isinstance(tool_result, dict) else {}
    mode = (info.get('mode') or args.get('mode') or 'ECB').upper()
    action = args.get('action', 'encrypt')
    steps = []
    if 'error' in tool_result:
        return [{'text': f'Калькулятор вернул ошибку: {tool_result["error"]}'}]

    action_word = 'Шифрую' if action == 'encrypt' else 'Расшифровываю'
    steps.append({'text': f'{action_word} текст алгоритмом Магма в режиме {mode}.'})

    key_hex = info.get('key_hex', '')
    key_source = info.get('key_source', 'default')
    if key_source == 'random':
        steps.append({'text': f'Сгенерировал криптостойкий 256-битный ключ: {key_hex}'})
    elif key_source == 'playground':
        steps.append({'text': f'Беру ключ из калькулятора (тот же, что использовался ранее): {key_hex}'})
    elif key_source == 'explicit':
        steps.append({'text': f'Использую заданный 256-битный ключ: {key_hex}'})
    else:
        steps.append({'text': f'Использую ключ по умолчанию: {key_hex}'})

    blocks = info.get('blocks') or max(1, (info.get('input_size_bytes', 0) + 7) // 8)
    steps.append({'text': f'Разбиваю данные на блоки по 64 бита: всего блоков — {blocks}.'})
    if mode == 'CBC':
        steps.append({'text': 'Режим CBC: каждый блок XOR-ится с предыдущим шифроблоком, первый — с IV.'})
    elif mode == 'CTR':
        steps.append({'text': 'Режим CTR: шифрую значения счётчика и XOR-ю их с данными.'})
    else:
        steps.append({'text': 'Режим ECB: каждый блок шифруется независимо.'})
    steps.append({'text': 'Выполняю 32 раунда сети Фейстеля для каждого блока.'})
    steps.append({'text': f'Готово. Результат: {tool_result.get("result", "")}'})
    return steps


def answer(message: str, section_id: str, playground_state: dict | None = None):
    section = find_section(section_id)
    section_ctx = build_section_context(section)
    messages = [
        {'role': 'system', 'content': _build_system_prompt(section_ctx, playground_state)},
        {'role': 'user', 'content': message},
    ]

    response = _call_gigachat(messages, tools=[MAGMA_TOOL])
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

        tool_result = _run_magma_tool(args, playground_state)
        tool_steps = _magma_steps(args, tool_result)

        if 'error' not in tool_result:
            info = tool_result.get('info', {})
            action = args.get('action', 'encrypt')
            # Для decrypt подставим в калькулятор тот hex, что фактически расшифровывался
            # (в tool мог быть взят из playground_state.last_result_hex).
            if action == 'decrypt':
                pg_text = info.get('input_hex') or args.get('text', '') or (
                    (playground_state or {}).get('last_result_hex', '')
                )
            else:
                pg_text = info.get('input_text') or args.get('text', '')
            playground = {
                'action': action,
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
            'name': fn.get('name', 'magma_cipher'),
            'content': json.dumps(tool_result, ensure_ascii=False),
        })

        followup = _call_gigachat(messages, tools=[MAGMA_TOOL])
        final_text = followup['choices'][0]['message'].get('content', '') or ''
    else:
        final_text = choice.get('content', '') or ''

    final_text = final_text.strip()
    used_calculator = bool(tool_steps)
    return {
        'text': final_text,
        'steps': tool_steps,
        'used_calculator': used_calculator,
        'playground': playground,
    }
