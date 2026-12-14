/* ==========================================================================
   Sub-MWRI — page logic. Zero dependencies, no build step.

   Speed first: meta.json is read from the SAME origin (a small copy is committed
   into docs/ by the pipeline). raw.githubusercontent.com is often blocked or very
   slow inside Iran, so it is only a fallback for older deploys.
   ========================================================================== */
(function () {
    'use strict';

    var FILES = ['all_b64.txt', 'all.txt', 'clash.yaml', 'singbox.json'];
    // markup ids omit the extension: ep-all_b64, ep-clash.yaml, …
    var FILE_IDS = {
        'all_b64.txt': 'ep-all_b64',
        'all.txt': 'ep-all.txt',
        'clash.yaml': 'ep-clash.yaml',
        'singbox.json': 'ep-singbox.json'
    };
    var BRANCH = 'subs';

    var state = {
        repo: 'khode-mwri/Sub-MWRI',
        rawBase: '',
        pageBase: '',
        meta: null,
        countries: []
    };

    /* ---------------------------------------------------------------- utils */
    function $(id) { return document.getElementById(id); }

    function txt(el, value) {
        if (el) el.textContent = value;
    }

    var FA = ['۰', '۱', '۲', '۳', '۴', '۵', '۶', '۷', '۸', '۹'];

    function faNumber(value) {
        return String(value).replace(/\d/g, function (d) { return FA[+d]; });
    }

    function asNumber(value) {
        var n = Number(value);
        return isFinite(n) && n >= 0 ? n : 0;
    }

    function toast(message) {
        var el = $('toast');
        if (!el) return;
        el.textContent = message;
        el.classList.add('is-visible');
        clearTimeout(toast._timer);
        toast._timer = setTimeout(function () { el.classList.remove('is-visible'); }, 2200);
    }

    /** Clipboard with the WebView/old-Safari fallback. */
    function copy(text, okMessage) {
        var done = function () { toast(okMessage || 'کپی شد'); };
        var legacy = function () {
            var area = document.createElement('textarea');
            area.value = text;
            area.setAttribute('readonly', 'readonly');
            area.style.cssText = 'position:fixed;top:0;left:-9999px;opacity:0';
            document.body.appendChild(area);
            area.select();
            var ok = false;
            try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
            document.body.removeChild(area);
            if (ok) done(); else toast('کپی نشد — دستی انتخاب کنید');
        };
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(done, legacy);
            return;
        }
        legacy();
    }

    /* ------------------------------------------------------------- endpoint */
    function rawUrl(path) {
        return state.rawBase + path;
    }

    function endpointFor(path) {
        return rawUrl(path);
    }

    /* ----------------------------------------------------------------- data */
    /** Same-origin first (instant), the raw branch only as a fallback. */
    function loadMeta() {
        var sameOrigin = './meta.json';
        return fetch(sameOrigin, { cache: 'no-cache', credentials: 'omit' })
            .then(function (res) {
                if (!res.ok) throw new Error('no local meta');
                return res.json();
            })
            .catch(function () {
                return fetch(rawUrl('meta.json'), { cache: 'no-store', credentials: 'omit' })
                    .then(function (res) {
                        if (!res.ok) throw new Error('HTTP ' + res.status);
                        return res.json();
                    });
            });
    }

    /* --------------------------------------------------------------- render */
    function renderEndpoints() {
        FILES.forEach(function (file) {
            var el = $(FILE_IDS[file] || ('ep-' + file));
            if (el) el.textContent = endpointFor(file);
        });
        var footerRaw = $('footer-raw');
        if (footerRaw) footerRaw.href = rawUrl('all_b64.txt');
    }

    function renderStats(meta) {
        var total = asNumber(meta.total);
        var countries = meta.by_country ? Object.keys(meta.by_country) : [];
        var protocols = meta.by_protocol ? Object.keys(meta.by_protocol) : [];

        txt($('stat-total'), faNumber(total));
        txt($('stat-countries'), faNumber(countries.length));
        txt($('stat-protocols'), faNumber(protocols.length));

        var when = meta.generated_at || '';
        var date = when ? new Date(when) : null;
        var label = '—';
        if (date && !isNaN(date.getTime())) {
            try {
                label = new Intl.DateTimeFormat('fa-IR', {
                    dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Tehran'
                }).format(date);
            } catch (e) {
                label = date.toISOString().slice(0, 16).replace('T', ' ');
            }
        }
        txt($('stat-updated'), label);

        var sub = $('countries-sub');
        if (sub && total) {
            sub.textContent = 'هر کشور یک ساب جدا؛ مجموعاً ' + faNumber(total) +
                ' کانفیگ در ' + faNumber(countries.length) + ' کشور.';
        }
    }

    function countryRow(code, bucket) {
        var card = document.createElement('article');
        card.className = 'tile country';
        card.tabIndex = 0;
        card.setAttribute('role', 'button');
        card.setAttribute('data-code', code);
        card.setAttribute('aria-label', (bucket.name || code) + ' — ' +
            faNumber(bucket.count) + ' کانفیگ');

        var flag = document.createElement('span');
        flag.className = 'country__flag';
        flag.setAttribute('aria-hidden', 'true');
        flag.textContent = bucket.flag || '🏳️';

        var name = document.createElement('p');
        name.className = 'country__name';
        name.textContent = bucket.name || code;

        var meta = document.createElement('div');
        meta.className = 'country__meta';

        var count = document.createElement('span');
        count.className = 'country__count';
        count.textContent = faNumber(bucket.count) + ' کانفیگ';

        var copyBtn = document.createElement('button');
        copyBtn.className = 'country__copy';
        copyBtn.type = 'button';
        copyBtn.textContent = 'کپی لینک';

        meta.appendChild(count);
        meta.appendChild(copyBtn);
        card.appendChild(flag);
        card.appendChild(name);
        card.appendChild(meta);

        var url = rawUrl('country/' + code + '.txt');

        function onCopy(event) {
            event.preventDefault();
            event.stopPropagation();
            copy(url, 'لینک ساب ' + (bucket.name || code) + ' کپی شد');
        }

        copyBtn.addEventListener('click', onCopy);
        card.addEventListener('click', function () { copy(url, 'لینک ساب ' + (bucket.name || code) + ' کپی شد'); });
        card.addEventListener('keydown', function (event) {
            if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                copy(url, 'لینک ساب ' + (bucket.name || code) + ' کپی شد');
            }
        });

        return card;
    }

    function renderCountries(meta) {
        var grid = $('country-grid');
        if (!grid) return;
        var buckets = meta.by_country || {};
        var codes = Object.keys(buckets).sort(function (a, b) {
            if (a === 'XX') return 1;
            if (b === 'XX') return -1;
            return (buckets[b].count || 0) - (buckets[a].count || 0);
        });
        state.countries = codes.map(function (code) {
            return { code: code, name: buckets[code].name || code, flag: buckets[code].flag || '' };
        });

        grid.innerHTML = '';
        if (!codes.length) {
            grid.innerHTML = '<p class="empty">هنوز کشوری ثبت نشده است.</p>';
            return;
        }
        var fragment = document.createDocumentFragment();
        codes.forEach(function (code) { fragment.appendChild(countryRow(code, buckets[code])); });
        grid.appendChild(fragment);
    }

    function renderProtocols(meta) {
        var wrap = $('protocol-chips');
        if (!wrap) return;
        var byProtocol = meta.by_protocol || {};
        var schemes = Object.keys(byProtocol).sort(function (a, b) { return byProtocol[b] - byProtocol[a]; });
        wrap.innerHTML = '';
        schemes.forEach(function (scheme) {
            var chip = document.createElement('button');
            chip.className = 'chip';
            chip.type = 'button';

            var name = document.createElement('span');
            name.className = 'chip__name';
            name.textContent = scheme.toUpperCase();

            var count = document.createElement('span');
            count.className = 'chip__count';
            count.textContent = faNumber(byProtocol[scheme]);

            chip.appendChild(name);
            chip.appendChild(count);
            chip.addEventListener('click', function () {
                copy(rawUrl('protocol/' + scheme + '.txt'), 'لینک ساب ' + scheme.toUpperCase() + ' کپی شد');
            });
            wrap.appendChild(chip);
        });
        if (!schemes.length) wrap.innerHTML = '<p class="empty">هنوز پروتکلی ثبت نشده است.</p>';
    }

    function renderNotice(show, detail) {
        var notice = $('notice');
        if (!notice) return;
        notice.hidden = !show;
        if (detail) txt($('notice-detail'), detail);
    }

    /* ---------------------------------------------------------------- filter */
    function filterCountries(query) {
        var q = String(query || '').trim().toLowerCase();
        var grid = $('country-grid');
        var empty = $('country-empty');
        if (!grid) return;
        var cards = grid.querySelectorAll('.country');
        var visible = 0;
        Array.prototype.forEach.call(cards, function (card) {
            var code = (card.getAttribute('data-code') || '').toLowerCase();
            var label = (card.querySelector('.country__name') || {}).textContent || '';
            var hit = !q || code.indexOf(q) !== -1 || label.toLowerCase().indexOf(q) !== -1;
            card.hidden = !hit;
            if (hit) visible++;
        });
        if (empty) empty.hidden = visible !== 0;
    }

    /* ------------------------------------------------------------------ boot */
    function bindUi() {
        Array.prototype.forEach.call(document.querySelectorAll('[data-copy-endpoint]'), function (btn) {
            btn.addEventListener('click', function () {
                copy(endpointFor(btn.getAttribute('data-copy-endpoint')), 'لینک کپی شد');
            });
        });
        Array.prototype.forEach.call(document.querySelectorAll('[data-dl-endpoint]'), function (a) {
            a.href = endpointFor(a.getAttribute('data-dl-endpoint'));
        });

        var search = $('country-search');
        if (search) {
            var timer = null;
            search.addEventListener('input', function () {
                clearTimeout(timer);
                timer = setTimeout(function () { filterCountries(search.value); }, 120);
            });
        }

        var retry = $('retry');
        if (retry) {
            retry.addEventListener('click', function () {
                retry.disabled = true;
                boot().then(function () { retry.disabled = false; });
            });
        }
    }

    function boot() {
        return loadMeta()
            .then(function (meta) {
                state.meta = meta || {};
                renderNotice(false);
                renderStats(state.meta);
                renderCountries(state.meta);
                renderProtocols(state.meta);
            })
            .catch(function (error) {
                renderNotice(true, (error && error.message ? error.message + ' — ' : '') + rawUrl('meta.json'));
            });
    }

    function detectRepo() {
        try {
            var host = location.hostname;
            var parts = location.pathname.split('/').filter(Boolean);
            if (/(^|\.)github\.io$/i.test(host) && parts.length) {
                state.repo = host.split('.')[0] + '/' + parts[0];
            }
        } catch (e) { /* keep the default */ }
        state.rawBase = 'https://raw.githubusercontent.com/' + state.repo + '/' + BRANCH + '/';
    }

    function init() {
        detectRepo();
        renderEndpoints();
        bindUi();
        boot();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init, { once: true });
    } else {
        init();
    }

    window.MwriSubs = { reload: boot, state: state };
})();
