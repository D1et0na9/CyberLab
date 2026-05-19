/**
 * Magma/Kuznechik Playground — interactive widget for GOST 34.12-2015 ciphers.
 *
 * Multi-instance: каждый .magma-playground на странице получает независимое состояние.
 * Все элементы внутри виджета адресуются по классам (.mp-text, .mp-key, ...),
 * id хранятся только для связки <label for>.
 *
 * Public API: MagmaPlayground.init(), .encrypt(text,key,mode,root),
 * .decrypt(...), .getState(root), .flashKey(root)
 */
const MagmaPlayground = (function () {
    const BYTE_COLORS = [
        '#e74c3c', '#e67e22', '#f1c40f', '#2ecc71', '#1abc9c',
        '#3498db', '#9b59b6', '#e84393', '#00b894', '#6c5ce7',
        '#fd79a8', '#0984e3', '#d63031', '#e17055', '#00cec9',
        '#636e72',
    ];

    // На root → state. WeakMap позволяет GC чистить состояние, если виджет уберут из DOM.
    const stateByRoot = new WeakMap();

    function getElements(root) {
        return {
            text: root.querySelector('.mp-text'),
            key: root.querySelector('.mp-key'),
            modes: root.querySelectorAll('.mp-mode'),
            btnEncrypt: root.querySelector('.mp-btn-encrypt'),
            btnDecrypt: root.querySelector('.mp-btn-decrypt'),
            result: root.querySelector('.mp-result'),
            hexOutput: root.querySelector('.mp-hex-output'),
            textOutput: root.querySelector('.mp-text-output'),
            error: root.querySelector('.mp-error'),
            loading: root.querySelector('.mp-loading'),
            infoBlock: root.querySelector('.mp-info-block'),
            infoKey: root.querySelector('.mp-info-key'),
            infoMode: root.querySelector('.mp-info-mode'),
        };
    }

    function getCipher(root) {
        return (root.dataset.cipher || 'magma').toLowerCase();
    }

    function getSelectedMode(root) {
        const checked = root.querySelector('.mp-mode:checked');
        return checked ? checked.value : 'ECB';
    }

    function colorForByte(hexByte) {
        const val = parseInt(hexByte, 16);
        return BYTE_COLORS[val % BYTE_COLORS.length];
    }

    function renderHexBytes(hexBytes, container) {
        container.innerHTML = '';
        hexBytes.forEach(function (b) {
            const span = document.createElement('span');
            span.className = 'mp-hex-byte';
            span.textContent = b;
            span.style.backgroundColor = colorForByte(b);
            container.appendChild(span);
        });
    }

    function showError(root, msg) {
        const el = getElements(root);
        el.error.textContent = msg;
        el.error.classList.add('visible');
        el.result.classList.remove('visible');
    }

    function hideError(root) {
        getElements(root).error.classList.remove('visible');
    }

    function setLoading(root, on) {
        const el = getElements(root);
        if (on) {
            el.loading.classList.add('visible');
            el.btnEncrypt.disabled = true;
            el.btnDecrypt.disabled = true;
        } else {
            el.loading.classList.remove('visible');
            el.btnEncrypt.disabled = false;
            el.btnDecrypt.disabled = false;
        }
    }

    function ensureState(root) {
        let s = stateByRoot.get(root);
        if (!s) {
            s = {
                text: '', key: '', mode: 'ECB', action: null,
                result: null, last_result_hex: '', last_action: '', error: null,
            };
            stateByRoot.set(root, s);
        }
        return s;
    }

    async function doRequest(root, action) {
        const el = getElements(root);
        const state = ensureState(root);
        const cipher = getCipher(root);
        const text = el.text.value;
        const key = el.key.value.trim();
        const mode = getSelectedMode(root);

        if (!text) { showError(root, 'Введите текст'); return; }

        hideError(root);
        setLoading(root, true);

        state.text = text;
        state.key = key;
        state.mode = mode;
        state.action = action;

        try {
            const resp = await fetch(window.COURSE_URLS.cipherUniversal, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ cipher: cipher, text: text, key: key, mode: mode, action: action }),
            });
            const data = await resp.json();

            if (data.error) {
                showError(root, data.error);
                state.error = data.error;
                state.result = null;
                return;
            }

            state.result = data;
            state.error = null;
            state.last_action = action;
            state.last_result_hex = (data.hex_bytes || []).join('');

            renderHexBytes(data.hex_bytes, el.hexOutput);

            el.textOutput.textContent = data.result;
            el.textOutput.style.display = 'block';

            if (el.infoBlock) el.infoBlock.textContent = (data.info.block_size || 64) + ' бит';
            if (el.infoKey) el.infoKey.textContent = (data.info.key_size || 256) + ' бит';
            if (el.infoMode) el.infoMode.textContent = data.info.mode || mode;

            el.result.classList.add('visible');

            if (typeof trackPlaygroundRun === 'function') {
                trackPlaygroundRun({action: action, mode: mode, key_changed: key !== '', cipher: cipher});
            }
        } catch (e) {
            showError(root, 'Ошибка сети: ' + e.message);
            state.error = e.message;
        } finally {
            setLoading(root, false);
        }
    }

    function initInstance(root) {
        if (root.dataset.mpInited === '1') return;
        root.dataset.mpInited = '1';
        const el = getElements(root);
        if (!el.btnEncrypt || !el.btnDecrypt) return;
        el.btnEncrypt.addEventListener('click', function () { doRequest(root, 'encrypt'); });
        el.btnDecrypt.addEventListener('click', function () { doRequest(root, 'decrypt'); });
    }

    function init() {
        document.querySelectorAll('.magma-playground').forEach(initInstance);
    }

    function resolveRoot(root) {
        if (root) return root;
        // Без аргумента — пытаемся найти виджет в видимой секции, иначе первый на странице.
        const visible = document.querySelector('.section-block.visible .magma-playground');
        return visible || document.querySelector('.magma-playground');
    }

    function setFields(root, text, key, mode) {
        const el = getElements(root);
        if (text !== undefined && text !== null) el.text.value = text;
        if (key) el.key.value = key;
        if (mode) {
            root.querySelectorAll('.mp-mode').forEach(function (r) {
                r.checked = r.value === mode;
            });
        }
    }

    return {
        init: init,
        encrypt: function (text, key, mode, root) {
            const r = resolveRoot(root);
            if (!r) return;
            setFields(r, text || '', key, mode);
            return doRequest(r, 'encrypt');
        },
        decrypt: function (text, key, mode, root) {
            const r = resolveRoot(root);
            if (!r) return;
            setFields(r, text || '', key, mode);
            return doRequest(r, 'decrypt');
        },
        getState: function (root) {
            const r = resolveRoot(root);
            if (!r) return { text: '', key: '', mode: 'ECB', last_action: '', last_result_hex: '' };
            const textEl = r.querySelector('.mp-text');
            const keyEl = r.querySelector('.mp-key');
            const modeEl = r.querySelector('.mp-mode:checked');
            const s = ensureState(r);
            return {
                text: textEl ? textEl.value : '',
                key: keyEl ? keyEl.value.trim() : '',
                mode: modeEl ? modeEl.value : (s.mode || 'ECB'),
                last_action: s.last_action || '',
                last_result_hex: s.last_result_hex || '',
                cipher: getCipher(r),
            };
        },
        flashKey: function (root) {
            const r = resolveRoot(root);
            if (!r) return;
            const keyEl = r.querySelector('.mp-key');
            if (!keyEl) return;
            keyEl.classList.remove('mp-key-flash');
            void keyEl.offsetWidth;
            keyEl.classList.add('mp-key-flash');
        },
    };
})();

document.addEventListener('DOMContentLoaded', MagmaPlayground.init);
