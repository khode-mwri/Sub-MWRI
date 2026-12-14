# Sub-MWRI

<p align="center">
  <img alt="total" src="https://img.shields.io/badge/configs-757-blue">
  <img alt="countries" src="https://img.shields.io/badge/countries-41-orange">
  <img alt="updated" src="https://img.shields.io/badge/updated-2026--12--14-blueviolet">
</p>

<p align="center" dir="rtl">
  کانفیگ‌های تمیز و بدون تکرار؛ دسته‌بندی‌شده بر اساس کشور،
  با نام و پرچم هر کشور. <b>757</b> کانفیگ از <b>41</b> کشور و <b>6</b> پروتکل — همه بدون تکرار.
</p>

---

## 📥 Subscriptions

| What | Link |
| --- | --- |
| **Base64** (most clients) | `https://raw.githubusercontent.com/khode-mwri/Sub-MWRI/subs/all_b64.txt` |
| Plain text | `https://raw.githubusercontent.com/khode-mwri/Sub-MWRI/subs/all.txt` |
| Clash Meta / Mihomo | `https://raw.githubusercontent.com/khode-mwri/Sub-MWRI/subs/clash.yaml` |
| sing-box | `https://raw.githubusercontent.com/khode-mwri/Sub-MWRI/subs/singbox.json` |
| GitHub Pages | [https://khode-mwri.github.io/Sub-MWRI/](https://khode-mwri.github.io/Sub-MWRI/) |

```text
https://raw.githubusercontent.com/khode-mwri/Sub-MWRI/subs/all_b64.txt
```

---

## 📊 Live numbers

- **Published configs:** `757`
- **Countries:** `41`
- **Protocols:** `6`
- **Extracted before filtering:** `757`
- **Last update:** `2026-12-14 15:46 UTC` (19:16 Tehran)

---

## 🌍 By country

| | Country | Configs | Subscription |
| --- | --- | --- | --- |
| 🇺🇸 | United States (`US`) | `335` | `` |
| 🇩🇪 | Germany (`DE`) | `44` | `` |
| 🇨🇦 | Canada (`CA`) | `43` | `` |
| 🇯🇵 | Japan (`JP`) | `41` | `` |
| 🇳🇱 | The Netherlands (`NL`) | `32` | `` |
| 🇷🇺 | Russia (`RU`) | `26` | `` |
| 🇸🇬 | Singapore (`SG`) | `25` | `` |
| 🇫🇷 | France (`FR`) | `24` | `` |
| 🇬🇧 | United Kingdom (`GB`) | `22` | `` |
| 🇵🇱 | Poland (`PL`) | `17` | `` |
| 🇰🇷 | South Korea (`KR`) | `16` | `` |
| 🇰🇿 | Kazakhstan (`KZ`) | `14` | `` |
| 🇪🇸 | Spain (`ES`) | `13` | `` |
| 🇧🇬 | Bulgaria (`BG`) | `11` | `` |
| 🇫🇮 | Finland (`FI`) | `11` | `` |
| 🇮🇹 | Italy (`IT`) | `10` | `` |
| 🇱🇻 | Latvia (`LV`) | `10` | `` |
| 🇱🇹 | Lithuania (`LT`) | `8` | `` |
| 🇦🇪 | United Arab Emirates (`AE`) | `7` | `` |
| 🇭🇰 | Hong Kong (`HK`) | `6` | `` |
| 🇸🇪 | Sweden (`SE`) | `6` | `` |
| 🇨🇭 | Switzerland (`CH`) | `4` | `` |
| 🇹🇷 | Türkiye (`TR`) | `4` | `` |
| 🇧🇷 | Brazil (`BR`) | `3` | `` |
| 🇪🇪 | Estonia (`EE`) | `3` | `` |
| 🏳️ | Unknown (`XX`) | `3` | `` |
| 🇮🇱 | Israel (`IL`) | `2` | `` |
| 🇷🇴 | Romania (`RO`) | `2` | `` |
| 🇻🇳 | Vietnam (`VN`) | `2` | `` |
| 🇿🇦 | South Africa (`ZA`) | `2` | `` |
| 🇦🇹 | Austria (`AT`) | `1` | `` |
| 🇦🇺 | Australia (`AU`) | `1` | `` |
| 🇧🇾 | Belarus (`BY`) | `1` | `` |
| 🇨🇳 | China (`CN`) | `1` | `` |
| 🇨🇾 | Cyprus (`CY`) | `1` | `` |
| 🇮🇪 | Ireland (`IE`) | `1` | `` |
| 🇮🇷 | Iran (`IR`) | `1` | `` |
| 🇲🇾 | Malaysia (`MY`) | `1` | `` |
| 🇳🇴 | Norway (`NO`) | `1` | `` |
| 🇹🇭 | Thailand (`TH`) | `1` | `` |
| 🇹🇼 | Taiwan (`TW`) | `1` | `` |

---

## 🧩 By protocol

| Protocol | Configs | Subscription |
| --- | --- | --- |
| `vless` | `403` | `` |
| `ss` | `179` | `` |
| `vmess` | `130` | `` |
| `hy2` | `28` | `` |
| `trojan` | `16` | `` |
| `hysteria` | `1` | `` |

---

## ⚙️ How it works

1. **Extract** — every link from the sources below, deduped by identity (`scheme|host|port|uuid|network|sni`), never by display name.
2. **Geo** — each endpoint host is resolved to a country (ip-api.com, 30-day cache in `state/geo.json`).
3. **Order** — grouped by country, then host and port; never randomised.
   A host that fails 3 measurements in a row is dropped.
 Deterministic: a client's list never shuffles between runs.
5. **Publish** — everything lands on the `subs` orphan branch, force-pushed as one commit, so this repository never grows.
6. **Fail loud** — fewer than `50` configs means the run exits non-zero and publishes nothing.

Names look like:

```text
mwri 🇩🇪 🧘🏽 1
mwri 🇩🇪 🧘🏽 2
mwri 🧘🏽 3
```

(the flag is omitted when the country is unknown)

---

## ⚡ Run locally

```bash
pip install -r requirements.txt
python src/main.py
```

 `--dry-run` never publishes.

---

## 🛠 Sources

```text
https://raw.githubusercontent.com/igareck/vpn-configs-for-russia/main/BLACK_VLESS_RUS.txt
https://raw.githubusercontent.com/igareck/vpn-configs-for-russia/main/BLACK_SS+All_RUS.txt
https://raw.githubusercontent.com/igareck/vpn-configs-for-russia/refs/heads/main/BLACK_VLESS_RUS_mobile.txt
https://sub.iampedi5.live/sub/base64.txt
https://raw.githubusercontent.com/Efration/ZerondOne/refs/heads/main/ZerondOne.txt
https://raw.githubusercontent.com/iampedii/whitedns-sub/refs/heads/main/base64.txt
```

---

<sub>Generated 2026-12-14 15:46 UTC by `src/main.py` · code on `main`, artifacts on `subs`.</sub>
