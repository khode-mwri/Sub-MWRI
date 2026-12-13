/* Sub-MWRI — docs/app.js
 *
 * Zero dependencies, zero external requests except raw.githubusercontent.com.
 * Written in ES5 on purpose: it must run inside Capacitor / old Android WebViews
 * that never got a modern JS engine (and inside Iran, where CDNs are a bad idea).
 */
(function () {
  'use strict';

  var DEFAULT_REPO = 'khode-mwri/Sub-MWRI';
  var DEFAULT_BRANCH = 'subs';

  /* ------------------------------------------------------------ constants */

  var PROTOCOLS = [
    { key: 'vless', label: 'VLESS', fa: 'وی‌ال‌اس' },
    { key: 'vmess', label: 'VMess', fa: 'وی‌امس' },
    { key: 'trojan', label: 'Trojan', fa: 'تروجان' },
    { key: 'ss', label: 'Shadowsocks', fa: 'شادوساکس' },
    { key: 'ssr', label: 'ShadowsocksR', fa: 'شادوساکس آر' },
    { key: 'hysteria', label: 'Hysteria', fa: 'هیستریا' },
    { key: 'hy2', label: 'Hysteria 2', fa: 'هیستریا ۲' },
    { key: 'tuic', label: 'TUIC', fa: 'توییک' }
  ];

  var COUNTRIES_FA = {
    AE: 'امارات', AF: 'افغانستان', AL: 'آلبانی', AM: 'ارمنستان', AR: 'آرژانتین', AT: 'اتریش',
    AU: 'استرالیا', AZ: 'آذربایجان', BA: 'بوسنی', BD: 'بنگلادش', BE: 'بلژیک', BG: 'بلغارستان',
    BH: 'بحرین', BR: 'برزیل', BY: 'بلاروس', CA: 'کانادا', CH: 'سوئیس', CL: 'شیلی', CN: 'چین',
    CO: 'کلمبیا', CY: 'قبرس', CZ: 'چک', DE: 'آلمان', DK: 'دانمارک', DZ: 'الجزایر', EE: 'استونی',
    EG: 'مصر', ES: 'اسپانیا', FI: 'فنلاند', FR: 'فرانسه', GB: 'بریتانیا', GE: 'گرجستان',
    GR: 'یونان', HK: 'هنگ‌کنگ', HR: 'کرواسی', HU: 'مجارستان', ID: 'اندونزی', IE: 'ایرلند',
    IL: 'اسرائیل', IN: 'هند', IQ: 'عراق', IR: 'ایران', IS: 'ایسلند', IT: 'ایتالیا', JO: 'اردن',
    JP: 'ژاپن', KE: 'کنیا', KG: 'قرقیزستان', KH: 'کامبوج', KP: 'کره شمالی', KR: 'کره جنوبی',
    KW: 'کویت', KZ: 'قزاقستان', LA: 'لائوس', LB: 'لبنان', LT: 'لیتوانی', LU: 'لوکزامبورگ',
    LV: 'لتونی', LY: 'لیبی', MA: 'مراکش', MD: 'مولداوی', ME: 'مونته‌نگرو', MK: 'مقدونیه',
    MM: 'میانمار', MN: 'مغولستان', MT: 'مالت', MX: 'مکزیک', MY: 'مالزی', NG: 'نیجریه',
    NL: 'هلند', NO: 'نروژ', NP: 'نپال', NZ: 'نیوزیلند', OM: 'عمان', PA: 'پاناما', PE: 'پرو',
    PH: 'فیلیپین', PK: 'پاکستان', PL: 'لهستان', PS: 'فلسطین', PT: 'پرتغال', QA: 'قطر',
    RO: 'رومانی', RS: 'صربستان', RU: 'روسیه', SA: 'عربستان', SE: 'سوئد', SG: 'سنگاپور',
    SI: 'اسلوونی', SK: 'اسلواکی', SY: 'سوریه', TH: 'تایلند', TJ: 'تاجیکستان', TM: 'ترکمنستان',
    TN: 'تونس', TR: 'ترکیه', TW: 'تایوان', UA: 'اوکراین', US: 'آمریکا', UZ: 'ازبکستان',
    VN: 'ویتنام', XK: 'کوزوو', ZA: 'آفریقای جنوبی'
  };

  var JALALI_MONTHS = [
    'فروردین', 'اردیبهشت', 'خرداد', 'تیر', 'مرداد', 'شهریور',
    'مهر', 'آبان', 'آذر', 'دی', 'بهمن', 'اسفند'
  ];

  var state = {
    repo: DEFAULT_REPO,
    branch: DEFAULT_BRANCH,
    rawBase: '',
    rawNote: '',
    bust: 0
  };

  /* --------------------------------------------------------- small helpers */

  var $ = function (id) { return document.getElementById(id); };

  function txt(node, value) {
    if (node) node.textContent = value;
  }

  var FA_DIGITS = ['۰', '۱', '۲', '۳', '۴', '۵', '۶', '۷', '۸', '۹'];

  function faDigits(value) {
    return String(value).replace(/[0-9]/g, function (d) { return FA_DIGITS[+d]; });
  }

  function faNumber(value) {
    var n = Math.round(Number(value) || 0);
    var grouped = String(n).replace(/\B(?=(\d{3})+(?!\d))/g, '\u066c'); // ٬
    return faDigits(grouped);
  }

  function asNumber(value) {
    var n = Number(value);
    return isFinite(n) ? n : 0;
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function locateRepo() {
    var repo = '';
    var branch = '';
    var override = '';
    try {
      var params = new URLSearchParams(window.location.search);
      repo = (params.get('repo') || '').trim();
      branch = (params.get('branch') || '').trim();
      // preview/testing hook: serve the artifacts from any base URL
      override = (params.get('raw') || '').trim();
    } catch (e) { /* very old engine: keep the guards below */ }
    if (!branch) branch = DEFAULT_BRANCH;

    if (!repo) {
      var host = window.location.hostname || '';
      var match = /^([^.]+)\.github\.io$/i.exec(host);
      if (match) {
        var owner = match[1];
        var segments = (window.location.pathname || '/').split('/').filter(Boolean);
        var project = segments.length ? segments[0] : owner + '.github.io';
        repo = owner + '/' + project;
      } else {
        repo = DEFAULT_REPO; // file://, localhost preview or a custom domain
      }
    }
    if (!/^[^/\s]+\/[^/\s]+$/.test(repo)) repo = DEFAULT_REPO;

    state.repo = repo;
    state.branch = branch;
    // 5-minute bucket so the raw CDN refreshes without hammering it
    state.bust = Math.floor(new Date().getTime() / 300000);
    state.rawBase = 'https://raw.githubusercontent.com/' + repo + '/' + branch + '/';
    if (/^https?:\/\/\S+\/$/.test(override)) state.rawBase = override;
  }

  /** Artifacts live at the branch root; tolerate "subs/..." paths from meta.json. */
  function artifactPath(path) {
    var clean = String(path == null ? '' : path).replace(/\\/g, '/').replace(/^\.?\//, '');
    if (clean.indexOf('subs/') === 0) clean = clean.slice(5);
    return clean;
  }

  function rawUrl(path) {
    return state.rawBase + artifactPath(path) + '?v=' + state.bust;
  }

  function repoUrl() { return 'https://github.com/' + state.repo; }
  function branchUrl() { return repoUrl() + '/tree/' + state.branch; }
  function actionsUrl() { return repoUrl() + '/actions'; }

  /* ------------------------------------------------------------------ date */

  var FA_FORMATTER = null;
  try {
    FA_FORMATTER = new Intl.DateTimeFormat('fa-IR', {
      dateStyle: 'medium',
      timeStyle: 'short',
      timeZone: 'Asia/Tehran'
    });
  } catch (e) { FA_FORMATTER = null; }

  /** Gregorian -> Jalali, the classic arithmetic conversion (no Intl needed). */
  function toJalali(gy, gm, gd) {
    var gDaysInMonth = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334];
    var jy = gy <= 1600 ? 0 : 979;
    var y = gy <= 1600 ? gy - 621 : gy - 1600;
    var gy2 = gm > 2 ? y + 1 : y;
    var days = (365 * y) + Math.floor((gy2 + 3) / 4) - Math.floor((gy2 + 99) / 100) +
      Math.floor((gy2 + 399) / 400) - 80 + gd + gDaysInMonth[gm - 1];
    jy += 33 * Math.floor(days / 12053);
    days %= 12053;
    jy += 4 * Math.floor(days / 1461);
    days %= 1461;
    if (days > 365) {
      jy += Math.floor((days - 1) / 365);
      days = (days - 1) % 365;
    }
    var jm = days < 186 ? 1 + Math.floor(days / 31) : 7 + Math.floor((days - 186) / 30);
    var jd = 1 + (days < 186 ? days % 31 : (days - 186) % 30);
    return [jy, jm, jd];
  }

  /** Tehran is a fixed +03:30 offset (no DST since 2022). */
  function tehranParts(date) {
    var shifted = new Date(date.getTime() + 3.5 * 3600 * 1000);
    return {
      jy: 0, jm: 0, jd: 0,
      h: shifted.getUTCHours(),
      m: shifted.getUTCMinutes(),
      y: shifted.getUTCFullYear(),
      mo: shifted.getUTCMonth() + 1,
      d: shifted.getUTCDate()
    };
  }

  function formatDate(iso) {
    var date = new Date(iso);
    if (isNaN(date.getTime())) return '—';
    if (FA_FORMATTER) {
      try {
        var text = FA_FORMATTER.format(date);
        if (/[۰-۹0-9]/.test(text)) return text;
      } catch (e) { /* fall through to the manual conversion */ }
    }
    var p = tehranParts(date);
    var jalali = toJalali(p.y, p.mo, p.d);
    return faDigits(jalali[2]) + ' ' + JALALI_MONTHS[jalali[1] - 1] + ' ' + faDigits(jalali[0]) +
      ' – ' + faDigits(('0' + p.h).slice(-2)) + ':' + faDigits(('0' + p.m).slice(-2));
  }

  function relativeTime(iso) {
    var then = new Date(iso).getTime();
    if (!isFinite(then)) return '';
    var diff = Math.max(0, Date.now() - then);
    var minutes = Math.round(diff / 60000);
    if (minutes < 2) return 'همین حالا';
    if (minutes < 60) return faNumber(minutes) + ' دقیقه پیش';
    var hours = Math.round(minutes / 60);
    if (hours < 24) return faNumber(hours) + ' ساعت پیش';
    var days = Math.round(hours / 24);
    if (days < 31) return faNumber(days) + ' روز پیش';
    return '';
  }

  /* -------------------------------------------------------------- clipboard */

  function legacyCopy(text) {
    var area = document.createElement('textarea');
    area.value = text;
    area.setAttribute('readonly', '');
    area.setAttribute('aria-hidden', 'true');
    area.style.position = 'fixed';
    area.style.top = '-1000px';
    area.style.opacity = '0';
    document.body.appendChild(area);
    var ok = false;
    try {
      area.select();
      area.setSelectionRange(0, text.length);
      ok = document.execCommand('copy');
    } catch (e) { ok = false; }
    document.body.removeChild(area);
    return ok;
  }

  function copyText(text) {
    return new Promise(function (resolve) {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(
          function () { resolve(true); },
          function () { resolve(legacyCopy(text)); }
        );
        return;
      }
      resolve(legacyCopy(text));
    });
  }

  var TOAST_TIMER = 0;

  function toast(message) {
    var node = $('toast');
    if (!node) return;
    node.textContent = message;
    node.hidden = false;
    if (TOAST_TIMER) clearTimeout(TOAST_TIMER);
    TOAST_TIMER = setTimeout(function () { node.hidden = true; }, 2600);
  }

  function openSheet(text) {
    var sheet = $('sheet');
    var area = $('sheet-text');
    if (!sheet || !area) { toast('کپی نشد؛ لینک را از دکمهٔ دانلود باز کنید.'); return; }
    area.value = text;
    sheet.hidden = false;
    setTimeout(function () {
      area.focus();
      area.select();
    }, 20);
  }

  function closeSheet() {
    var sheet = $('sheet');
    if (sheet) sheet.hidden = true;
  }

  /** Copy `url`; on success flash the button label, on failure offer manual copy. */
  function copyUrl(url, button) {
    var label = button ? button.textContent : '';
    copyText(url).then(function (ok) {
      if (ok) {
        if (button) {
          button.textContent = 'کپی شد ✓';
          setTimeout(function () { button.textContent = label; }, 1600);
        }
        toast('لینک در کلیپ‌بورد کپی شد');
      } else {
        openSheet(url);
      }
    });
  }

  /* ---------------------------------------------------------------- states */

  function setState(name) {
    var main = $('main');
    if (main) main.setAttribute('data-state', name);
    if (main) main.setAttribute('aria-busy', name === 'loading' ? 'true' : 'false');
    var countries = $('countries');
    var protocols = $('protocols');
    if (countries) countries.className = 'grid grid--countries' + (name === 'loading' ? ' is-loading' : '');
    if (protocols) protocols.className = 'grid grid--protocols' + (name === 'loading' ? ' is-loading' : '');
  }

  function fillSkeleton(container, className, count) {
    if (!container) return;
    container.textContent = '';
    for (var i = 0; i < count; i++) {
      var item = el('div', 'card ' + className + ' skeleton');
      item.setAttribute('aria-hidden', 'true');
      container.appendChild(item);
    }
  }

  /* ------------------------------------------------------------------ meta */

  function normaliseMeta(meta) {
    meta = meta && typeof meta === 'object' ? meta : {};
    var total = asNumber(meta.total || meta.total_configs || meta.configs);
    var alive = asNumber(meta.alive != null ? meta.alive : (meta.alive_configs != null ? meta.alive_configs : total));
    if (alive > total) total = alive;

    var byCountry = meta.by_country || meta.countries || null;
    var byProtocol = meta.by_protocol || meta.protocols || null;

    return {
      generatedAt: meta.generated_at || meta.updated_at || meta.updated || '',
      total: total,
      alive: alive,
      byCountry: countryList(byCountry),
      byProtocol: protocolList(byProtocol)
    };
  }

  function countryList(source) {
    var out = [];
    if (!source) return out;

    function push(code, name, flag, count) {
      var cc = String(code || '').toUpperCase();
      if (!/^[A-Z]{2}$/.test(cc)) {
        if (!name) return;
        cc = '';
      }
      var n = asNumber(count);
      if (!cc && !name) return;
      if (n <= 0) return;
      var english = name || '';
      // Persian-first: a Persian name from meta wins, else the built-in map,
      // else whatever meta said (usually the English name).
      var persian = /[\u0600-\u06FF]/.test(english) ? english : (COUNTRIES_FA[cc] || english || cc);
      out.push({
        code: cc,
        name: persian,
        english: english || '',
        flag: flag || flagOf(cc),
        count: n
      });
    }

    if (Object.prototype.toString.call(source) === '[object Array]') {
      for (var i = 0; i < source.length; i++) {
        var entry = source[i];
        if (!entry) continue;
        if (typeof entry === 'number') continue;
        push(entry.code || entry.cc || entry.country, entry.name || entry.title, entry.flag,
          entry.count != null ? entry.count : entry.total);
      }
    } else {
      var keys = Object.keys(source);
      for (var k = 0; k < keys.length; k++) {
        var key = keys[k];
        var value = source[key];
        if (value == null) continue;
        if (typeof value === 'number') {
          push(key, null, null, value);
        } else {
          push(key, value.name || value.title, value.flag,
            value.count != null ? value.count : value.total);
        }
      }
    }

    out.sort(function (a, b) {
      if (b.count !== a.count) return b.count - a.count;
      return a.code < b.code ? -1 : a.code > b.code ? 1 : 0;
    });
    return out;
  }

  function protocolList(source) {
    var counts = {};
    if (source) {
      var keys = Object.keys(source);
      for (var i = 0; i < keys.length; i++) {
        var value = source[keys[i]];
        var n = typeof value === 'number' ? value : asNumber(value && (value.count != null ? value.count : value.total));
        counts[String(keys[i]).toLowerCase()] = n;
      }
    }
    var out = [];
    var seen = {};
    for (var p = 0; p < PROTOCOLS.length; p++) {
      var proto = PROTOCOLS[p];
      seen[proto.key] = true;
      var count = asNumber(counts[proto.key]);
      if (count > 0) out.push({ key: proto.key, label: proto.label, fa: proto.fa, count: count });
    }
    // unknown protocols still get a card, after the known ones
    var extra = Object.keys(counts).filter(function (key) { return !seen[key] && asNumber(counts[key]) > 0; });
    extra.sort();
    for (var e = 0; e < extra.length; e++) {
      out.push({ key: extra[e], label: extra[e], fa: '', count: asNumber(counts[extra[e]]) });
    }
    return out;
  }

  function flagOf(code) {
    if (!/^[A-Z]{2}$/.test(code)) return '🌐';
    return String.fromCodePoint(code.charCodeAt(0) + 127397, code.charCodeAt(1) + 127397);
  }

  /* --------------------------------------------------------------- render */

  function renderStats(meta) {
    var percent = meta.total > 0 ? Math.min(100, Math.round((meta.alive / meta.total) * 100)) : 0;

    txt($('stat-total'), faNumber(meta.total));
    txt($('stat-alive'), faNumber(meta.alive));

    var updated = $('stat-updated');
    var updatedHint = $('stat-updated-hint');
    var footerUpdated = $('footer-updated');
    if (meta.generatedAt) {
      var pretty = formatDate(meta.generatedAt);
      txt(updated, pretty);
      var rel = relativeTime(meta.generatedAt);
      txt(updatedHint, rel ? 'به‌روزرسانی ' + rel : 'به وقت تهران');
      txt(footerUpdated, 'آخرین انتشار: ' + pretty);
      updated.setAttribute('title', meta.generatedAt);
      var dateNode = $('stat-updated');
      if (dateNode) dateNode.setAttribute('datetime', meta.generatedAt);
    } else {
      txt(updated, '—');
      txt(updatedHint, 'زمان انتشار نامعلوم');
      txt(footerUpdated, '—');
    }

    txt($('health-value'), faNumber(percent) + '٪');
    var fill = $('health-fill');
    if (fill) fill.style.width = percent + '%';
    var meter = $('health-meter');
    if (meter) meter.setAttribute('aria-valuenow', String(percent));

    var hint;
    if (meta.total === 0) {
      hint = 'در این اجرا هیچ کانفیگ سالمی پیدا نشد.';
    } else if (percent >= 70) {
      hint = 'بیشتر کانفیگ‌های منتشرشده از داخل ایران پاسخ می‌دهند.';
    } else if (percent >= 35) {
      hint = 'نیمی از کانفیگ‌ها از ایران پاسخ می‌دهند؛ لیست هر ۶ ساعت تازه می‌شود.';
    } else {
      hint = 'اینترنت ایران امروز پرنوسان است؛ لیست هر ۶ ساعت بازبینی می‌شود.';
    }
    txt($('health-hint'), hint);
  }

  function countryCard(country) {
    var path = 'country/' + country.code + '.txt';
    var url = rawUrl(path);

    var card = el('article', 'card card--country');

    var top = el('div', 'card__top');
    var ident = el('span', 'country__id');
    var flag = el('span', 'flag', country.flag);
    flag.setAttribute('aria-hidden', 'true');
    ident.appendChild(flag);
    if (country.code) ident.appendChild(el('span', 'country__cc', country.code));
    top.appendChild(ident);
    top.appendChild(el('span', 'country__count', faNumber(country.count)));
    card.appendChild(top);

    var body = el('div', 'country__body');
    var nameLink = el('a', 'country__name', country.name);
    nameLink.href = url;
    nameLink.target = '_blank';
    nameLink.rel = 'noopener';
    nameLink.title = (country.english ? country.english + ' — ' : '') + 'subs/' + path;
    body.appendChild(nameLink);
    body.appendChild(el('span', 'country__path', 'subs/' + path));
    card.appendChild(body);

    var actions = el('div', 'card__actions');
    var copy = el('button', 'btn btn--primary', 'کپی لینک ساب');
    copy.type = 'button';
    copy.setAttribute('data-path', path);
    copy.addEventListener('click', function () { copyUrl(url, copy); });
    var download = el('a', 'btn', 'دانلود');
    download.href = url;
    download.target = '_blank';
    download.rel = 'noopener';
    download.setAttribute('download', country.code + '.txt');
    actions.appendChild(copy);
    actions.appendChild(download);
    card.appendChild(actions);

    return card;
  }

  function protocolCard(protocol) {
    var path = 'protocol/' + protocol.key + '.txt';
    var url = rawUrl(path);

    var card = el('article', 'card card--proto');
    var top = el('div', 'card__top');
    top.appendChild(el('span', 'card__badge', protocol.label));
    top.appendChild(el('span', 'country__count', faNumber(protocol.count)));
    card.appendChild(top);

    var body = el('div', 'country__body');
    var nameLink = el('a', 'country__name', protocol.fa || protocol.label);
    nameLink.href = url;
    nameLink.target = '_blank';
    nameLink.rel = 'noopener';
    nameLink.title = 'subs/' + path;
    body.appendChild(nameLink);
    body.appendChild(el('span', 'country__path', 'subs/' + path));
    card.appendChild(body);

    var actions = el('div', 'card__actions');
    var copy = el('button', 'btn btn--primary', 'کپی لینک');
    copy.type = 'button';
    copy.setAttribute('data-path', path);
    copy.addEventListener('click', function () { copyUrl(url, copy); });
    var download = el('a', 'btn', 'دانلود');
    download.href = url;
    download.target = '_blank';
    download.rel = 'noopener';
    download.setAttribute('download', protocol.key + '.txt');
    actions.appendChild(copy);
    actions.appendChild(download);
    card.appendChild(actions);

    return card;
  }

  function renderGrids(meta) {
    var countries = $('countries');
    if (countries) {
      countries.textContent = '';
      if (!meta.byCountry.length) {
        countries.appendChild(emptyCard('در این اجرا تفکیک کشوری ثبت نشده است.'));
      } else {
        for (var i = 0; i < meta.byCountry.length; i++) {
          countries.appendChild(countryCard(meta.byCountry[i]));
        }
      }
    }

    var protocols = $('protocols');
    if (protocols) {
      protocols.textContent = '';
      if (!meta.byProtocol.length) {
        protocols.appendChild(emptyCard('در این اجرا تفکیک پروتکلی ثبت نشده است.'));
      } else {
        for (var p = 0; p < meta.byProtocol.length; p++) {
          protocols.appendChild(protocolCard(meta.byProtocol[p]));
        }
      }
    }
  }

  function emptyCard(message) {
    var card = el('article', 'card card--plain');
    var text = el('p', 'card__desc', message);
    text.style.gridColumn = '1 / -1';
    card.appendChild(text);
    return card;
  }

  function wireLinks() {
    var pairs = [
      ['link-repo', repoUrl()],
      ['link-repo-2', repoUrl()],
      ['link-actions', actionsUrl()],
      ['link-subs', branchUrl()],
      ['notice-actions-link', actionsUrl()]
    ];
    for (var i = 0; i < pairs.length; i++) {
      var node = $(pairs[i][0]);
      if (node) node.href = pairs[i][1];
    }
  }

  function wireStaticCards() {
    var buttons = document.querySelectorAll('[data-copy]');
    for (var i = 0; i < buttons.length; i++) {
      (function (button) {
        var path = button.getAttribute('data-copy');
        button.addEventListener('click', function () { copyUrl(rawUrl(path), button); });
      })(buttons[i]);
    }
    var links = document.querySelectorAll('[data-dl]');
    for (var j = 0; j < links.length; j++) {
      links[j].href = rawUrl(links[j].getAttribute('data-dl'));
    }
  }

  /* ----------------------------------------------------------- load / error */

  function showNotice(title, body, detail) {
    var notice = $('notice');
    if (!notice) return;
    notice.hidden = false;
    var heading = notice.querySelector('.notice__title');
    if (heading) heading.textContent = title;
    txt($('notice-body'), body);
    txt($('notice-detail'), detail || '');
  }

  function hideNotice() {
    var notice = $('notice');
    if (notice) notice.hidden = true;
  }

  function failure(error) {
    setState('error');
    fillSkeleton($('countries'), 'card--country', 0);
    fillSkeleton($('protocols'), 'card--proto', 0);
    txt($('stat-total'), '—');
    txt($('stat-alive'), '—');
    txt($('stat-updated'), '—');
    txt($('stat-updated-hint'), 'در دسترس نیست');
    txt($('health-value'), '—');
    var fill = $('health-fill');
    if (fill) fill.style.width = '0%';

    showNotice(
      'هنوز چیزی منتشر نشده',
      'این طبیعی است: انتشار هر ۶ ساعت اجرا می‌شود و اولین اجرا چند دقیقه طول می‌کشد. ' +
        'اگر تازه مخزن را ساخته‌اید کمی بعد دوباره سر بزنید؛ تا آن موقع هیچ لیست خالی یا ناقصی منتشر نمی‌شود.',
      (error && error.message ? error.message + ' — ' : '') + state.rawBase + 'meta.json'
    );
  }

  function getJson(url) {
    if (typeof fetch === 'function') {
      return fetch(url, { cache: 'no-store', credentials: 'omit' }).then(function (response) {
        if (!response.ok) throw new Error('HTTP ' + response.status);
        return response.json();
      });
    }
    return new Promise(function (resolve, reject) {
      var xhr = new XMLHttpRequest();
      xhr.open('GET', url, true);
      xhr.onreadystatechange = function () {
        if (xhr.readyState !== 4) return;
        if (xhr.status >= 200 && xhr.status < 300) {
          try { resolve(JSON.parse(xhr.responseText)); } catch (e) { reject(e); }
        } else {
          reject(new Error('HTTP ' + xhr.status));
        }
      };
      xhr.onerror = function () { reject(new Error('network error')); };
      xhr.send();
    });
  }

  function load() {
    setState('loading');
    hideNotice();
    fillSkeleton($('countries'), 'card--country', 6);
    fillSkeleton($('protocols'), 'card--proto', 4);

    getJson(rawUrl('meta.json')).then(function (payload) {
      var meta = normaliseMeta(payload);
      renderStats(meta);
      renderGrids(meta);
      setState('ready');
      if (meta.total === 0) {
        showNotice(
          'این اجرا خالی بود',
          'هیچ کانفیگی از داخل ایران پاسخ نداد، بنابراین چیزی منتشر نشد. اجرای بعدی ۶ ساعت دیگر است.',
          state.rawBase + 'meta.json'
        );
      }
    }).catch(failure);
  }

  /* ------------------------------------------------------------------ boot */

  function boot() {
    locateRepo();
    wireLinks();
    wireStaticCards();
    setState('loading');

    var retry = $('retry');
    if (retry) retry.addEventListener('click', function () { state.bust = Math.floor(Date.now() / 1000); load(); });

    var sheet = $('sheet');
    if (sheet) {
      sheet.addEventListener('click', function (event) {
        if (event.target === sheet) closeSheet();
      });
    }
    var close = $('sheet-close');
    if (close) close.addEventListener('click', closeSheet);
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') closeSheet();
    });

    load();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
