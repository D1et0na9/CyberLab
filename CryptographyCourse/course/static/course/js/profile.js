(function () {
    'use strict';

    function readJSON(id) {
        var el = document.getElementById(id);
        if (!el) return null;
        try { return JSON.parse(el.textContent); }
        catch (e) { return null; }
    }

    var MONTHS_SHORT = ['янв', 'фев', 'мар', 'апр', 'май', 'июн',
                        'июл', 'авг', 'сен', 'окт', 'ноя', 'дек'];

    // === Mastery: SVG-окружность ===
    // stroke-dasharray = circumference (263.89 для r=42), dashoffset = пусто.
    // Уменьшая dashoffset, открываем долю окружности под прогресс.
    var progressCircle = document.querySelector('.mastery-progress');
    if (progressCircle) {
        var pct = parseFloat(progressCircle.getAttribute('data-mastery')) || 0;
        pct = Math.max(0, Math.min(100, pct));
        var circumference = 263.89;
        var offset = circumference * (1 - pct / 100);
        // requestAnimationFrame чтобы transition сработал на 1с
        requestAnimationFrame(function () {
            progressCircle.style.strokeDashoffset = offset;
        });
    }

    // === AI usage bar chart ===
    var aiCanvas = document.getElementById('aiUsageChart');
    var aiData = readJSON('ai-usage-data');
    if (aiCanvas && window.Chart && aiData) {
        var labels = aiData.map(function (w) {
            var d = new Date(w.week_start);
            return (d.getDate()) + '.' + (d.getMonth() + 1);
        });
        new Chart(aiCanvas, {
            type: 'bar',
            data: {
                labels: labels,
                datasets: [{
                    label: 'Вопросов',
                    data: aiData.map(function (w) { return w.questions; }),
                    backgroundColor: '#ff6b35',
                    borderRadius: 4,
                }],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                plugins: { legend: { display: false } },
                scales: {
                    y: { beginAtZero: true, ticks: { precision: 0 }, grid: { color: '#f3f4f6' } },
                    x: { grid: { display: false } },
                },
            },
        });
    }

    // === Activity calendar (12 weeks × 7 days, GitHub-style) ===
    var calContainer = document.getElementById('activityCalendar');
    var monthsContainer = document.getElementById('activityMonths');
    var tooltip = document.getElementById('activityTooltip');
    var calData = readJSON('daily-activity-data');

    function fmtDate(iso) {
        var d = new Date(iso);
        return d.getDate() + ' ' + MONTHS_SHORT[d.getMonth()] + ' ' + d.getFullYear();
    }

    function showTooltip(evt, text) {
        if (!tooltip) return;
        tooltip.textContent = text;
        tooltip.hidden = false;
        var rect = evt.currentTarget.getBoundingClientRect();
        // Центрируем над ячейкой
        var top = rect.top - tooltip.offsetHeight - 8;
        var left = rect.left + rect.width / 2 - tooltip.offsetWidth / 2;
        tooltip.style.top = Math.max(4, top) + 'px';
        tooltip.style.left = Math.max(4, left) + 'px';
    }
    function hideTooltip() {
        if (tooltip) tooltip.hidden = true;
    }

    if (calContainer && calData) {
        // Данные приходят 12 недель × 7 дней, day=0 это понедельник.
        // grid-auto-flow:column заполняет колонками сверху вниз — даём подряд.
        for (var w = 0; w < 12; w++) {
            for (var d = 0; d < 7; d++) {
                var cell = calData[w * 7 + d];
                if (!cell) continue;
                var div = document.createElement('div');
                if (cell.level < 0) {
                    div.className = 'activity-cell activity-cell-future';
                } else {
                    div.className = 'activity-cell level-' + cell.level;
                    var min = Math.round(cell.seconds / 60);
                    var label = fmtDate(cell.date) + ' — ' +
                        (cell.seconds === 0 ? 'нет активности' :
                         (min < 1 ? '< 1 мин' : min + ' мин'));
                    div.dataset.label = label;
                    div.addEventListener('mouseenter', function (e) {
                        showTooltip(e, e.currentTarget.dataset.label);
                    });
                    div.addEventListener('mouseleave', hideTooltip);
                }
                calContainer.appendChild(div);
            }
        }
    }

    // Подписи месяцев: смотрим на понедельник каждой недели, ставим
    // название месяца над первой неделей этого месяца.
    if (monthsContainer && calData) {
        var seenMonth = -1;
        // Резервируем пустой слот для подписей дней (28px)
        var spacer = document.createElement('span');
        spacer.style.gridColumn = '1';
        monthsContainer.appendChild(spacer);

        for (var i = 0; i < 12; i++) {
            var mondayCell = calData[i * 7];  // day=0 это Пн нашей недели
            if (!mondayCell) continue;
            var m = new Date(mondayCell.date).getMonth();
            if (m !== seenMonth) {
                var span = document.createElement('span');
                span.style.gridColumn = (i + 2);
                span.textContent = MONTHS_SHORT[m];
                monthsContainer.appendChild(span);
                seenMonth = m;
            }
        }
    }

    // === Driver bars ===
    document.querySelectorAll('.driver-bar-fill[data-importance]').forEach(function (el) {
        var v = parseFloat(el.getAttribute('data-importance'));
        var pct = Math.min(100, Math.max(4, v * 200));
        requestAnimationFrame(function () { el.style.width = pct + '%'; });
    });

    // === Радар по 4 категориям ===
    // Порядок осей по часовой стрелке от верха: top, right, bottom, left.
    // Координаты: top=(0,-r), right=(r,0), bottom=(0,r), left=(-r,0).
    var radar = document.querySelector('.radar-area');
    if (radar) {
        var raw = radar.getAttribute('data-scores') || '';
        var scores = raw.split(',').map(function (x) { return parseFloat(x) || 0; });
        // Радиус радара 100 (viewBox -110..110)
        var R = 100;
        var dirs = [
            [0, -1],  // top
            [1, 0],   // right
            [0, 1],   // bottom
            [-1, 0],  // left
        ];
        var pts = scores.slice(0, 4).map(function (s, i) {
            var r = Math.max(0.05, Math.min(1, s)) * R;
            return (dirs[i][0] * r) + ',' + (dirs[i][1] * r);
        });
        // requestAnimationFrame чтобы transition сработал от 0,0
        requestAnimationFrame(function () {
            radar.setAttribute('points', pts.join(' '));
        });
    }

    // === DoW bars (распределение по дням недели) ===
    document.querySelectorAll('.dow-fill[data-ratio]').forEach(function (el) {
        var r = parseFloat(el.getAttribute('data-ratio')) || 0;
        var pct = Math.max(2, r * 100);
        requestAnimationFrame(function () { el.style.height = pct + '%'; });
    });
})();
