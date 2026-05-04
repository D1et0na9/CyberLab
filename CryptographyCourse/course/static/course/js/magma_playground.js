/**
 * Magma Playground — interactive widget for GOST 34.12-2015 Magma cipher.
 * Exports API: MagmaPlayground.encrypt(), .decrypt(), .getState()
 */
const MagmaPlayground = (function () {
    const BYTE_COLORS = [
        '#e74c3c', '#e67e22', '#f1c40f', '#2ecc71', '#1abc9c',
        '#3498db', '#9b59b6', '#e84393', '#00b894', '#6c5ce7',
        '#fd79a8', '#0984e3', '#d63031', '#e17055', '#00cec9',
        '#636e72',
    ];

    let state = {
        text: '',
        key: '',
        mode: 'ECB',
        action: null,
        result: null,
        last_result_hex: '',
        last_action: '',
        error: null,
    };

    function getElements() {
        return {
            text: document.getElementById('mp-text'),
            key: document.getElementById('mp-key'),
            modes: document.querySelectorAll('input[name="mp-mode"]'),
            btnEncrypt: document.getElementById('mp-btn-encrypt'),
            btnDecrypt: document.getElementById('mp-btn-decrypt'),
            result: document.getElementById('mp-result'),
            hexOutput: document.getElementById('mp-hex-output'),
            textOutput: document.getElementById('mp-text-output'),
            error: document.getElementById('mp-error'),
            loading: document.getElementById('mp-loading'),
            infoBlock: document.getElementById('mp-info-block'),
            infoKey: document.getElementById('mp-info-key'),
            infoMode: document.getElementById('mp-info-mode'),
        };
    }

    function getSelectedMode() {
        const checked = document.querySelector('input[name="mp-mode"]:checked');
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

    function showError(msg) {
        const el = getElements();
        el.error.textContent = msg;
        el.error.classList.add('visible');
        el.result.classList.remove('visible');
    }

    function hideError() {
        getElements().error.classList.remove('visible');
    }

    function setLoading(on) {
        const el = getElements();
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

    async function doRequest(action) {
        const el = getElements();
        const text = el.text.value;
        const key = el.key.value.trim();
        const mode = getSelectedMode();

        if (!text) {
            showError('Введите текст');
            return;
        }

        hideError();
        setLoading(true);

        state.text = text;
        state.key = key;
        state.mode = mode;
        state.action = action;

        try {
            const resp = await fetch('/api/magma/', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ text: text, key: key, mode: mode, action: action }),
            });
            const data = await resp.json();

            if (data.error) {
                showError(data.error);
                state.error = data.error;
                state.result = null;
                return;
            }

            state.result = data;
            state.error = null;
            state.last_action = action;
            // last_result_hex — то, что лежит в виджете как hex (для encrypt = шифротекст,
            // для decrypt = hex расшифрованных байт)
            state.last_result_hex = (data.hex_bytes || []).join('');

            // Render hex bytes
            renderHexBytes(data.hex_bytes, el.hexOutput);

            // Show text result for decrypt
            if (action === 'decrypt') {
                el.textOutput.textContent = data.result;
                el.textOutput.style.display = 'block';
            } else {
                el.textOutput.textContent = data.result;
                el.textOutput.style.display = 'block';
            }

            // Update info
            el.infoBlock.textContent = (data.info.block_size || 64) + ' бит';
            el.infoKey.textContent = (data.info.key_size || 256) + ' бит';
            el.infoMode.textContent = data.info.mode || mode;

            el.result.classList.add('visible');

            if (typeof trackPlaygroundRun === 'function') {
                trackPlaygroundRun({action: action, mode: mode, key_changed: key !== ''});
            }
        } catch (e) {
            showError('Ошибка сети: ' + e.message);
            state.error = e.message;
        } finally {
            setLoading(false);
        }
    }

    function init() {
        const el = getElements();
        if (!el.btnEncrypt) return; // widget not on page

        el.btnEncrypt.addEventListener('click', function () { doRequest('encrypt'); });
        el.btnDecrypt.addEventListener('click', function () { doRequest('decrypt'); });
    }

    // Public API
    return {
        init: init,
        encrypt: function (text, key, mode) {
            const el = getElements();
            el.text.value = text || '';
            if (key) el.key.value = key;
            if (mode) {
                document.querySelectorAll('input[name="mp-mode"]').forEach(function (r) {
                    r.checked = r.value === mode;
                });
            }
            return doRequest('encrypt');
        },
        decrypt: function (text, key, mode) {
            const el = getElements();
            el.text.value = text || '';
            if (key) el.key.value = key;
            if (mode) {
                document.querySelectorAll('input[name="mp-mode"]').forEach(function (r) {
                    r.checked = r.value === mode;
                });
            }
            return doRequest('decrypt');
        },
        getState: function (root) {
            // root опционален — DOM-узел секции, чтобы выбрать нужный экземпляр виджета
            const scope = root || document;
            const textEl = scope.querySelector('#mp-text');
            const keyEl = scope.querySelector('#mp-key');
            const modeEl = scope.querySelector('input[name="mp-mode"]:checked');
            return {
                text: textEl ? textEl.value : '',
                key: keyEl ? keyEl.value.trim() : '',
                mode: modeEl ? modeEl.value : (state.mode || 'ECB'),
                last_action: state.last_action || '',
                last_result_hex: state.last_result_hex || '',
            };
        },
        flashKey: function (root) {
            const scope = root || document;
            const keyEl = scope.querySelector('#mp-key');
            if (!keyEl) return;
            keyEl.classList.remove('mp-key-flash');
            // restart css animation
            void keyEl.offsetWidth;
            keyEl.classList.add('mp-key-flash');
        },
    };
})();

document.addEventListener('DOMContentLoaded', MagmaPlayground.init);
