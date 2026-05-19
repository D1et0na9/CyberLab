import json
import logging

from django.utils import timezone
import gostcrypto.gostcipher as gc
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST


logger = logging.getLogger(__name__)


MODE_MAP = {
    'ECB': gc.MODE_ECB,
    'CBC': gc.MODE_CBC,
    'CFB': gc.MODE_CFB,
    'OFB': gc.MODE_OFB,
    'CTR': gc.MODE_CTR,
}

# Параметры шифров. block_bytes — размер блока в байтах. iv_full — IV размером с блок
# (для CBC/CFB/OFB), iv_ctr — половина блока (для CTR по ГОСТ 34.13-2015).
CIPHER_PARAMS = {
    'magma':     {'block_bits': 64,  'block_bytes': 8,  'iv_ctr': 4},
    'kuznechik': {'block_bits': 128, 'block_bytes': 16, 'iv_ctr': 8},
}

DEFAULT_KEY_HEX = 'ffeeddccbbaa99887766554433221100f0f1f2f3f4f5f6f7f8f9fafbfcfdfeff'


def _iv_size(cipher_name: str, mode: str) -> int:
    p = CIPHER_PARAMS[cipher_name]
    if mode == 'CTR':
        return p['iv_ctr']
    if mode in ('CBC', 'CFB', 'OFB'):
        return p['block_bytes']
    return 0


def _cipher_response(data: dict) -> JsonResponse:
    """Чистая функция: принимает payload, отдаёт JsonResponse. Без request — чтобы переиспользовать в magma_api."""
    cipher_name = (data.get('cipher') or 'magma').lower()
    if cipher_name not in CIPHER_PARAMS:
        return JsonResponse({'error': f'Неподдерживаемый шифр: {cipher_name}'}, status=400)

    text = data.get('text', '')
    key_hex = data.get('key', DEFAULT_KEY_HEX).strip()
    mode = data.get('mode', 'ECB').upper()
    action = data.get('action', 'encrypt')

    if mode not in MODE_MAP:
        return JsonResponse({'error': f'Неподдерживаемый режим: {mode}'}, status=400)

    if action not in ('encrypt', 'decrypt'):
        return JsonResponse({'error': f'Неподдерживаемое действие: {action}'}, status=400)

    try:
        key = bytearray.fromhex(key_hex)
    except ValueError:
        return JsonResponse({'error': 'Ключ должен быть hex-строкой'}, status=400)

    if len(key) != 32:
        return JsonResponse({'error': 'Ключ должен быть 256 бит (64 hex-символа)'}, status=400)

    params = CIPHER_PARAMS[cipher_name]
    cipher_kwargs = {}
    iv_len = _iv_size(cipher_name, mode)
    if iv_len:
        cipher_kwargs['init_vect'] = bytearray(iv_len)
    if mode in ('ECB', 'CBC'):
        cipher_kwargs['pad_mode'] = gc.PAD_MODE_1

    try:
        cipher = gc.new(cipher_name, key, MODE_MAP[mode], **cipher_kwargs)

        if action == 'encrypt':
            plaintext_bytes = bytearray(text.encode('utf-8'))
            encrypted = cipher.encrypt(plaintext_bytes)
            result_hex = encrypted.hex()
            hex_bytes = [result_hex[i:i+2] for i in range(0, len(result_hex), 2)]

            return JsonResponse({
                'result': result_hex,
                'hex_bytes': hex_bytes,
                'info': {
                    'input_size': len(plaintext_bytes),
                    'output_size': len(encrypted),
                    'block_size': params['block_bits'],
                    'key_size': 256,
                    'mode': mode,
                    'cipher': cipher_name,
                    'input_hex': plaintext_bytes.hex(),
                },
            })

        else:  # decrypt
            try:
                ciphertext = bytearray.fromhex(text.strip())
            except ValueError:
                return JsonResponse({'error': 'Для расшифрования введите hex-строку'}, status=400)

            decrypted = cipher.decrypt(ciphertext)

            try:
                decrypted_text = decrypted.rstrip(b'\x00').decode('utf-8')
            except UnicodeDecodeError:
                decrypted_text = decrypted.hex()

            hex_bytes = [decrypted.hex()[i:i+2] for i in range(0, len(decrypted.hex()), 2)]

            return JsonResponse({
                'result': decrypted_text,
                'hex_bytes': hex_bytes,
                'info': {
                    'input_size': len(ciphertext),
                    'output_size': len(decrypted),
                    'block_size': params['block_bits'],
                    'key_size': 256,
                    'mode': mode,
                    'cipher': cipher_name,
                    'result_hex': decrypted.hex(),
                },
            })

    except Exception as e:
        return JsonResponse({'error': f'Ошибка шифрования: {str(e)}'}, status=500)


@csrf_exempt
@require_POST
def cipher_api(request):
    """
    Универсальная ручка для шифров ГОСТ 34.12-2015.
    Payload: {cipher: 'magma'|'kuznechik', text, key, mode, action}.
    """
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Некорректный JSON'}, status=400)
    return _cipher_response(data)


# Обратная совместимость: /api/magma/ всегда работает с magma.
@csrf_exempt
@require_POST
def magma_api(request):
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Некорректный JSON'}, status=400)
    data['cipher'] = 'magma'
    return _cipher_response(data)


@csrf_exempt
@require_POST
def events_api(request):
    if not request.user.is_authenticated:
        return JsonResponse({'status': 'ignored'})

    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Некорректный JSON'}, status=400)

    events = data if isinstance(data, list) else [data]

    from .models import LearningEvent, LearnerProfile

    valid_types = {t[0] for t in LearningEvent.EVENT_TYPES}
    objects = []
    for event in events:
        event_type = event.get('event_type', '')
        if event_type not in valid_types:
            continue
        objects.append(LearningEvent(
            user=request.user,
            event_type=event_type,
            section_id=event.get('section_id', ''),
            payload=event.get('payload', {}),
        ))

    if objects:
        LearningEvent.objects.bulk_create(objects)

    # Обновляем агрегаты профиля
    profile, _ = LearnerProfile.objects.get_or_create(user=request.user)
    profile.last_visit = timezone.now()

    for event in events:
        if event.get('event_type') == 'session_end':
            duration = event.get('payload', {}).get('duration_seconds', 0)
            if isinstance(duration, (int, float)) and duration > 0:
                profile.total_time_seconds += int(duration)
        if event.get('event_type') == 'session_start':
            profile.total_sessions += 1

    profile.save()

    return JsonResponse({'status': 'ok', 'saved': len(objects)})


@require_POST
def chat_api(request):
    if not request.user.is_authenticated:
        return JsonResponse(
            {'error': 'auth_required', 'text': 'Чтобы задать вопрос ассистенту, войдите в аккаунт.'},
            status=401,
        )

    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Некорректный JSON'}, status=400)

    message = (data.get('message') or '').strip()
    section_id = (data.get('section_id') or '').strip()
    playground_state = data.get('playground_state')
    if not isinstance(playground_state, dict):
        playground_state = None

    if not message:
        return JsonResponse({'error': 'Пустое сообщение'}, status=400)

    from . import gigachat

    try:
        result = gigachat.answer(message, section_id, playground_state)
    except Exception as exc:
        logger.exception('GigaChat error')
        return JsonResponse(
            {'error': 'upstream', 'text': 'Ассистент временно недоступен. Попробуйте позже.',
             'detail': str(exc)},
            status=502,
        )

    return JsonResponse({
        'text': result['text'],
        'steps': result['steps'],
        'used_calculator': result['used_calculator'],
        'playground': result.get('playground'),
    })
