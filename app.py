import webview
import pandas as pd
import requests
import json
import sys
import os
import glob
import urllib3
import re
import threading
import asyncio
import tempfile
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
from plyer import notification as plyer_notification

urllib3.disable_warnings()

# Allow WebView2 to accept self-signed / internal SSL certificates
os.environ.setdefault('WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS', '--ignore-certificate-errors')

import socket
import struct
import base64
import hashlib
import subprocess

def cdp_evaluate_js(ws_url, js_code, timeout=15, await_promise=True):
    """
    Connect to Chrome DevTools Protocol WebSocket URL and evaluate JS expression.
    Uses pure standard library sockets (no external websocket package required).
    """
    try:
        url_part = ws_url.replace("ws://", "")
        host_port, path = url_part.split("/", 1)
        host, port_str = host_port.split(":")
        port = int(port_str)

        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect((host, port))

        req = (
            f"GET /{path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        s.sendall(req.encode("utf-8"))
        resp = s.recv(2048)
        if b" 101 " not in resp:
            s.close()
            return None

        params = {
            "expression": js_code,
            "returnByValue": True,
            "awaitPromise": await_promise
        }

        payload = json.dumps({
            "id": 1,
            "method": "Runtime.evaluate",
            "params": params
        }).encode("utf-8")

        frame = bytearray()
        frame.append(0x81)  # FIN + Text
        length = len(payload)
        mask_key = b"\x12\x34\x56\x78"

        if length <= 125:
            frame.append(length | 0x80)
        elif length <= 65535:
            frame.append(126 | 0x80)
            frame.extend(struct.pack("!H", length))
        else:
            frame.append(127 | 0x80)
            frame.extend(struct.pack("!Q", length))

        frame.extend(mask_key)
        masked_payload = bytearray(length)
        for i in range(length):
            masked_payload[i] = payload[i] ^ mask_key[i % 4]
        frame.extend(masked_payload)

        # Send frame
        s.sendall(frame)

        # Receive WebSocket frames
        raw_bytes = b""
        payload_data = b""
        
        while True:
            try:
                chunk = s.recv(65536)
                if not chunk:
                    break
                raw_bytes += chunk

                start_idx = raw_bytes.find(b'{"id":1,')
                if start_idx == -1:
                    start_idx = raw_bytes.find(b'{"id": 1,')
                if start_idx == -1:
                    start_idx = raw_bytes.find(b'{')

                if start_idx != -1:
                    end_idx = raw_bytes.rfind(b'}')
                    if end_idx > start_idx:
                        candidate = raw_bytes[start_idx:end_idx+1]
                        try:
                            res_test = json.loads(candidate.decode("utf-8", errors="ignore"))
                            if "result" in res_test or "id" in res_test:
                                payload_data = candidate
                                break
                        except Exception:
                            pass
            except socket.timeout:
                break
            except Exception:
                break

        s.close()


        if not payload_data:
            return None

        resp_json = json.loads(payload_data.decode("utf-8", errors="ignore"))
        val = resp_json.get("result", {}).get("result", {}).get("value")
        return val
    except Exception as e:
        print(f"CDP eval error: {e}")
        return None



def get_chrome_exe():
    """Find Google Chrome executable path on Windows."""
    paths = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expanduser("~") + r"\AppData\Local\Google\Chrome\Application\chrome.exe",
    ]
    for p in paths:
        if os.path.exists(p):
            return p
    return None


# When frozen as EXE, __file__ points to _MEIPASS temp dir.
# We need the directory where the EXE itself lives.
if getattr(sys, 'frozen', False):
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))

# All districts for the 3 target cities (AEDAŞ)
AEDAS_DISTRICTS = {
    "ANTALYA": [
        "AKSEKİ", "AKSU", "ALANYA", "DEMRE", "DÖŞEMEALTI", "ELMALI",
        "FİNİKE", "GAZİPAŞA", "GÜNDOĞMUŞ", "İBRADI", "KAŞ", "KEMER",
        "KEPEZ", "KONYAALTI", "KORKUTELİ", "KUMLUCA", "MANAVGAT",
        "MURATPAŞA", "SERİK"
    ],
    "BURDUR": [
        "AĞLASUN", "ALTINYAYLA", "BUCAK", "ÇAVDIR", "ÇELTİKÇİ",
        "GÖLHİSAR", "KARAMANLI", "KEMER", "MERKEZ", "TEFENNİ", "YEŞİLOVA"
    ],
    "ISPARTA": [
        "AKSU", "ATABEY", "EĞİRDİR", "GELENDOST", "GÖNEN",
        "KEÇİBORLU", "MERKEZ", "ŞARKİKARAAĞAÇ", "SENİRKENT",
        "SÜTÇÜLER", "ULUBORLU", "YALVAÇ", "YENİŞARBADEMLİ"
    ]
}

# Afyonkarahisar districts (OEDAŞ)
OEDAS_AFYON_DISTRICTS = [
    ("162", "Merkez"), ("163", "Bolvadin"), ("164", "Çay"), ("165", "Dazkırı"),
    ("166", "Dinar"), ("167", "Emirdağ"), ("168", "İhsaniye"), ("169", "Sandıklı"),
    ("170", "Sinanpaşa"), ("171", "Sultandağı"), ("172", "Şuhut"), ("173", "Başmakçı"),
    ("174", "Bayat"), ("175", "İscehisar"), ("176", "Çobanlar"), ("177", "Evciler"),
    ("178", "Hocalar"), ("179", "Kızılören")
]

MONTH_MAP = {
    "ocak": "01", "subat": "02", "şubat": "02", "mart": "03", "nisan": "04",
    "mayis": "05", "mayıs": "05", "haziran": "06", "temmuz": "07",
    "agustos": "08", "ağustos": "08", "eylul": "09", "eylül": "09",
    "ekim": "10", "kasim": "11", "kasım": "11", "aralik": "12", "aralık": "12"
}

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
}


def normalize_tr(s):
    """Normalize Turkish string for comparison."""
    if not isinstance(s, str):
        return ""
    s = s.upper()
    tr_map = str.maketrans("İĞÜŞÖÇıiğüşöç", "IGUSOCiiGUSOC")
    s = s.translate(tr_map)
    s = s.replace("İ", "I")
    return s.strip()


def parse_tr_month(month_name):
    month_name = month_name.lower().translate(str.maketrans("ıışğüşöç", "iisgusoc"))
    return MONTH_MAP.get(month_name, "01")


def parse_medas_datetime(dt_str):
    if not dt_str:
        return '', ''
    try:
        if 'T' in dt_str:
            parts = dt_str.split('T')
            date_part = parts[0]
            time_part = parts[1]
            return f"{date_part} {time_part}", date_part
        parts = dt_str.split(' ')
        date_parts = parts[0].split('.')
        if len(date_parts) == 3:
            y, m, d = date_parts[2], date_parts[1], date_parts[0]
            yyyy_mm_dd = f"{y}-{m}-{d}"
            time_part = parts[1] if len(parts) > 1 else '00:00'
            return f"{yyyy_mm_dd} {time_part}:00", yyyy_mm_dd
    except Exception:
        pass
    return dt_str, ''


def parse_oedas_datetime(dt_range_text):
    """Parses '02 Haziran 2026 10:00 - 02 Haziran 2026 13:00' to (start, end, date)."""
    try:
        parts = dt_range_text.split(' - ')
        start_part = parts[0].strip()
        end_part = parts[1].strip() if len(parts) > 1 else start_part

        def convert_single(dt_str):
            tokens = dt_str.split(' ')
            if len(tokens) >= 4:
                day = tokens[0].zfill(2)
                month = parse_tr_month(tokens[1])
                year = tokens[2]
                time = tokens[3]
                return f"{year}-{month}-{day} {time}:00", f"{year}-{month}-{day}"
            return dt_str, ''

        start_dt, date_part = convert_single(start_part)
        end_dt, _ = convert_single(end_part)
        return start_dt, end_dt, date_part
    except Exception:
        pass
    return dt_range_text, dt_range_text, ''


# Service Fetches
def fetch_aedas_district(city, district):
    try:
        r = requests.post(
            'https://www.akdenizedas.com.tr/elektrik-getir',
            data={'countryName': city, 'cityName': district},
            headers=HEADERS,
            verify=False,
            timeout=15
        )
        if r.status_code == 200:
            r.encoding = 'utf-8'
            return r.json()
    except Exception as e:
        print(f"Error fetching AEDAŞ {city}/{district}: {e}")
    return []


def fetch_medas_outages():
    try:
        r = requests.get(
            'https://cc.meramedas.com.tr/services/publicdata.ashx?m=mrm_gb1',
            headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://www.meramedas.com.tr/'},
            verify=False,
            timeout=30
        )
        if r.status_code == 200:
            return r.json()
    except Exception as e:
        print(f"Error fetching MEDAŞ: {e}")
    return []


def is_within_week(date_str):
    """Check if a YYYY-MM-DD date string is within +7 days from today."""
    if not date_str:
        return False
    try:
        dt = datetime.strptime(date_str, '%Y-%m-%d')
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        return today - timedelta(days=1) <= dt <= today + timedelta(days=7)
    except Exception:
        return False


def fetch_oedas_district(session, vs, vsg, district_id, district_name):
    outages = []
    url = "https://www.osmangaziedas.com.tr/planli-kesinti-duyurulari"
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'Content-Type': 'application/x-www-form-urlencoded'
    }

    data = {
        '__VIEWSTATE': vs,
        '__VIEWSTATEGENERATOR': vsg,
        'ctl00$checkwidget': 'true',
        'ctl00$ContentPlaceHolder1$DDLCity': '28',               # Afyonkarahisar
        'ctl00$ContentPlaceHolder1$DDLDistrict': district_id,
        'ctl00$ContentPlaceHolder1$BtnInterruption': 'Arama Yap'
    }

    try:
        r = session.post(url, data=data, headers=headers, verify=False, timeout=15)
        if r.status_code != 200:
            return outages

        current_html = r.text
        page = 1
        found_old = False  # Stop paginating once we find items older than 7 days

        while True:
            items = re.findall(
                r'<li[^>]*id=["\']ctl00_ContentPlaceHolder1_GrdInterruption_[^"\']*["\'][^>]*>([\s\S]*?)</li>',
                current_html
            )

            for li_html in items:
                # <b>02 Haziran 2026 10:00 - 02 Haziran 2026 13:00</b>
                dt_match = re.search(r'<b>\s*(\d{2}\s+[^\s]+\s+\d{4}\s+\d{2}:\d{2}\s*-\s*\d{2}\s+[^\s]+\s+\d{4}\s+\d{2}:\d{2})\s*</b>', li_html)
                msg_match = re.search(r'<p>([\s\S]*?)</p>', li_html)

                if dt_match and msg_match:
                    dt_text = dt_match.group(1).strip()
                    msg_text = re.sub(r'\s+', ' ', msg_match.group(1)).strip()

                    # Parse date to check if within 7 days
                    _, _, date_part = parse_oedas_datetime(dt_text)
                    if not is_within_week(date_part):
                        found_old = True
                        continue

                    outages.append({
                        "district": district_name,
                        "datetime_range": dt_text,
                        "message": msg_text
                    })

            # Stop paginating if we found old items (pages are sorted newest-first)
            if found_old:
                break

            # Check next page
            next_page_str = f"Page${page + 1}"
            if next_page_str in current_html:
                vs_match = re.search(r'id="__VIEWSTATE"\s+value="([^"]+)"', current_html)
                vsg_match = re.search(r'id="__VIEWSTATEGENERATOR"\s+value="([^"]+)"', current_html)

                if vs_match and vsg_match:
                    page_data = {
                        '__VIEWSTATE': vs_match.group(1),
                        '__VIEWSTATEGENERATOR': vsg_match.group(1),
                        'ctl00$checkwidget': 'true',
                        'ctl00$ContentPlaceHolder1$DDLCity': '28',
                        'ctl00$ContentPlaceHolder1$DDLDistrict': district_id,
                        '__EVENTTARGET': 'ctl00$ContentPlaceHolder1$GrdInterruption',
                        '__EVENTARGUMENT': next_page_str
                    }
                    r_next = session.post(url, data=page_data, headers=headers, verify=False, timeout=15)
                    if r_next.status_code == 200:
                        current_html = r_next.text
                        page += 1
                        continue
            break
    except Exception as e:
        print(f"Error fetching OEDAŞ {district_name}: {e}")

    return outages


def fetch_all_oedas_outages():
    all_outages = []
    url = "https://www.osmangaziedas.com.tr/planli-kesinti-duyurulari"
    try:
        session = requests.Session()
        r = session.get(url, headers=HEADERS, verify=False, timeout=15)
        if r.status_code != 200:
            return []

        vs_match = re.search(r'id="__VIEWSTATE"\s+value="([^"]+)"', r.text)
        vsg_match = re.search(r'id="__VIEWSTATEGENERATOR"\s+value="([^"]+)"', r.text)

        if not vs_match or not vsg_match:
            return []

        vs = vs_match.group(1)
        vsg = vsg_match.group(1)

        tasks = []
        with ThreadPoolExecutor(max_workers=6) as executor:
            for dist_id, dist_name in OEDAS_AFYON_DISTRICTS:
                tasks.append(
                    executor.submit(fetch_oedas_district, session, vs, vsg, dist_id, dist_name)
                )

            for future in as_completed(tasks):
                res = future.result()
                if res:
                    all_outages.extend(res)
    except Exception as e:
        print(f"Error in overall OEDAŞ fetch: {e}")

    return all_outages


def fetch_medas_active_outages():
    """Fetch active (unplanned) outages from MEDAŞ map API."""
    try:
        r = requests.get(
            'https://www.meramedas.com.tr/kesintiler/ajax',
            headers=HEADERS,
            verify=False,
            timeout=15
        )
        if r.status_code == 200:
            r.encoding = 'utf-8'
            data = r.json()
            return [item for item in data if item.get('IS_TIPI') == 'PLANSIZ']
    except Exception as e:
        print(f"Error fetching MEDAŞ active outages: {e}")
    return []


def resolve_aedas_locations(tm_nos, cache):
    """Resolve transformer numbers to ilce/mahalle via AEDAŞ GetLocation API."""
    to_fetch = [tm for tm in tm_nos if tm not in cache]

    def _fetch_one(tm):
        try:
            r = requests.get(
                f'https://kesintiapi.ckenerji.com.tr/AEDAS/GetLocation?tmno={tm}',
                verify=False, timeout=10
            )
            if r.status_code == 200:
                res = r.json().get('results', [])
                if res:
                    return tm, res[0]
        except Exception:
            pass
        return tm, None

    if to_fetch:
        with ThreadPoolExecutor(max_workers=10) as executor:
            futures = [executor.submit(_fetch_one, tm) for tm in to_fetch[:60]]
            for future in as_completed(futures):
                tm, loc = future.result()
                if loc:
                    cache[tm] = loc


def fetch_aedas_active_outages(location_cache):
    """Fetch active (unplanned) outages from AEDAŞ map API and resolve locations."""
    active_outages = []
    try:
        r1 = requests.get(
            'https://kesintiapi.ckenerji.com.tr/AEDAS/RetrieveOutages',
            verify=False, timeout=15
        )
        if r1.status_code != 200:
            return []

        all_outages = r1.json().get('Outage', [])
        unplanned = [o for o in all_outages if o.get('BILDIRIM_TURU') != 'Bildirimli']
        if not unplanned:
            return []

        r2 = requests.get(
            'https://kesintiapi.ckenerji.com.tr/AEDAS/RetrieveOutageTransformersList',
            verify=False, timeout=15
        )
        if r2.status_code != 200:
            return []

        transformers = r2.json().get('OutageTransformersList', {}).get('OutageTransformers', [])

        outage_tms = {}
        for t in transformers:
            ono = t.get('OUTAGE_NO')
            tm = t.get('TM_NO')
            if ono and tm:
                outage_tms.setdefault(ono, set()).add(tm)

        all_tms = set()
        for o in unplanned:
            ono = o.get('OUTAGE_NO')
            if ono in outage_tms:
                all_tms.update(outage_tms[ono])

        resolve_aedas_locations(list(all_tms), location_cache)

        for o in unplanned:
            ono = o.get('OUTAGE_NO')
            tms = outage_tms.get(ono, set())
            ilceler = set()
            mahalleler = set()
            for tm in tms:
                if tm in location_cache:
                    loc = location_cache[tm]
                    if loc.get('ilce'):
                        ilceler.add(loc['ilce'])
                    if loc.get('mahalle'):
                        mahalleler.add(loc['mahalle'])

            active_outages.append({
                'outage_no': ono,
                'message': o.get('MESSAGE', ''),
                'start_time': o.get('RPTD_DATE', ''),
                'est_repair_time': o.get('EST_REPAIR_TIME', ''),
                'ilceler': list(ilceler),
                'mahalleler': list(mahalleler),
            })
    except Exception as e:
        print(f"Error fetching AEDAŞ active outages: {e}")

    return active_outages


class Api:
    def __init__(self):
        self._window = None
        self._notified_outage_keys = set()
        self._location_cache = {}
        self._ocr_region = None
        self._active_filepath = None
        self._col_saha_name = None
        # OWS second window
        self._ows_window = None
        self._ows_url = 'https://10.122.212.7:31943/ossfacewebsite/index.html#Access/fmBrowseByStatus?switch'
        self._ows_ready = False

    def find_excel_files(self):
        files = []
        for ext in ('*.xlsx', '*.xls'):
            for f in glob.glob(os.path.join(APP_DIR, ext)):
                basename = os.path.basename(f)
                if basename.startswith('~$'):
                    continue
                files.append({
                    "name": basename,
                    "path": f,
                    "size": round(os.path.getsize(f) / 1024, 1)
                })
        return files

    def browse_excel(self):
        """Open native file dialog to select an Excel file."""
        try:
            file_types = ('Excel Dosyaları (*.xlsx;*.xls)',)
            result = self._window.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=False,
                file_types=file_types
            )
            if result and len(result) > 0:
                filepath = result[0]
                return {"success": True, "filepath": filepath, "filename": os.path.basename(filepath)}
            return {"success": False, "error": "Dosya seçilmedi."}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def save_dropped_file(self, filename, base64_data):
        """Save a file dropped via drag-and-drop to APP_DIR."""
        import base64
        try:
            filepath = os.path.join(APP_DIR, filename)
            data = base64.b64decode(base64_data)
            with open(filepath, 'wb') as f:
                f.write(data)
            return {"success": True, "filepath": filepath, "filename": filename}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _send_outage_notification(self, active_matched):
        """Send Windows notification for new active outages. Groups by ilçe."""
        if not active_matched:
            return

        # Filter only new outages not yet notified
        new_items = []
        for item in active_matched:
            ono = item.get('outage_no', 'unknown')
            if ono not in self._notified_outage_keys:
                self._notified_outage_keys.add(ono)
                new_items.append(item)

        if not new_items:
            return

        # Group by ilçe
        by_ilce = {}
        for item in new_items:
            ilce = item.get('ilce', 'Bilinmeyen')
            by_ilce.setdefault(ilce, []).append(item)

        # Build readable message
        lines = []
        for ilce, items in by_ilce.items():
            sahas = list(dict.fromkeys(item['saha'] for item in items))
            lines.append(f"📍 {ilce}:")
            for s in sahas[:5]:
                lines.append(f"  • {s}")
            if len(sahas) > 5:
                lines.append(f"  ... +{len(sahas) - 5} saha")

        total_sahas = len(set(item['saha'] for item in new_items))
        body = "\n".join(lines)

        # Windows notification character limit
        if len(body) > 250:
            body = body[:247] + "..."

        try:
            plyer_notification.notify(
                title=f"\U0001f6a8 {total_sahas} Sahada Aktif Arıza! ({len(by_ilce)} ilçe)",
                message=body,
                app_name="Kesinti Takip",
                timeout=15
            )
        except Exception as e:
            print(f"Notification error: {e}")

    def fetch_all_aedas_outages(self):
        all_outages = []
        tasks = []

        with ThreadPoolExecutor(max_workers=8) as executor:
            for city, districts in AEDAS_DISTRICTS.items():
                for district in districts:
                    tasks.append(
                        executor.submit(fetch_aedas_district, city, district)
                    )

            for future in as_completed(tasks):
                result = future.result()
                if result:
                    all_outages.extend(result)

        return all_outages

    def analyze(self, filename=None):
        """Fetches all outages from AEDAŞ, MEDAŞ, OEDAŞ and matches against Excel."""
        try:
            # 1. Excel Check
            if filename:
                if os.path.isabs(filename):
                    filepath = filename
                else:
                    filepath = os.path.join(APP_DIR, filename)
            else:
                excel_files = self.find_excel_files()
                if not excel_files:
                    return {"success": False, "error": "Klasörde Excel dosyası bulunamadı!"}
                filepath = excel_files[0]["path"]

            if not os.path.exists(filepath):
                return {"success": False, "error": f"Dosya bulunamadı: {filename}"}

            df = pd.read_excel(filepath)
            df = df.fillna('')
            excel_data = df.to_dict('records')

            # Store for later editing
            self._active_filepath = filepath

            col_saha = next((c for c in df.columns if 'saha' in str(c).lower()), None)
            col_il = next((c for c in df.columns if str(c).lower().replace('İ','I').replace('i','I') in ['IL', 'il']), None)
            col_ilce = next((c for c in df.columns if 'ilçe' in str(c).lower() or 'ilce' in str(c).lower()), None)
            col_mah = next((c for c in df.columns if 'mah' in str(c).lower()), None)

            if not all([col_saha, col_il, col_ilce, col_mah]):
                col_saha = col_saha or 'Saha İsmi'
                col_il = col_il or 'İl'
                col_ilce = col_ilce or 'İlçe'
                col_mah = col_mah or 'Mahalle'

            self._col_saha_name = col_saha  # Store for save_station_field

            # Extra columns = all except the 4 base ones
            base_cols = {col_saha, col_il, col_ilce, col_mah}
            extra_col_names = [str(c) for c in df.columns if c not in base_cols]

            # Filter Excel rows to only target cities
            target_stations = []
            for s in excel_data:
                il_norm = normalize_tr(str(s.get(col_il, '')))
                if any(c in il_norm for c in ['ANTALYA', 'BURDUR', 'ISPARTA', 'KONYA', 'KARAMAN', 'AFYON']):
                    target_stations.append(s)

            # 3. Fetch Outages
            aedas_outages = self.fetch_all_aedas_outages()
            medas_outages = fetch_medas_outages()
            oedas_outages = fetch_all_oedas_outages()

            # 3.5 Fetch Active Outages
            medas_active = fetch_medas_active_outages()
            aedas_active = fetch_aedas_active_outages(self._location_cache)

            # 4. Matching and Grouping
            grouped_matches = {}

            # Match AEDAŞ
            for outage_item in aedas_outages:
                po = outage_item.get('plannedOutage', {})
                if not po:
                    continue

                message = po.get('message', '')
                city = po.get('city', '')
                county = po.get('county', '')
                start_dt = po.get('startDateTime', '')
                end_dt = po.get('endDateTime', '')
                reason = po.get('reason', '')

                msg_norm = normalize_tr(message)
                city_norm = normalize_tr(city)
                county_norm = normalize_tr(county)

                for station in target_stations:
                    saha = str(station.get(col_saha, ''))
                    station_il = normalize_tr(str(station.get(col_il, '')))
                    ilce = normalize_tr(str(station.get(col_ilce, '')))
                    mahalle = normalize_tr(str(station.get(col_mah, '')))

                    if not mahalle or not ilce:
                        continue

                    # Match: same city, same district, mahalle in message
                    if city_norm == station_il and county_norm == ilce and mahalle in msg_norm:
                        date_part = start_dt.split(' ')[0] if start_dt else ''
                        if not is_within_week(date_part):
                            continue
                        key = (saha, date_part, city, county)
                        mahalle_original = str(station.get(col_mah, ''))

                        if key not in grouped_matches:
                            grouped_matches[key] = {
                                "saha": saha,
                                "il": city,
                                "ilce": county,
                                "mahalleler": {mahalle_original},
                                "tarih": date_part,
                                "times": [(start_dt, end_dt)],
                                "nedenler": {reason},
                                "mesajlar": {message}
                            }
                        else:
                            grouped_matches[key]["mahalleler"].add(mahalle_original)
                            grouped_matches[key]["times"].append((start_dt, end_dt))
                            grouped_matches[key]["nedenler"].add(reason)
                            grouped_matches[key]["mesajlar"].add(message)

            # Match MEDAŞ
            for item in medas_outages:
                il_adi = normalize_tr(item.get('IlAdi', ''))
                if il_adi not in ['KONYA', 'KARAMAN']:
                    continue

                ilce_adi_raw = item.get('IlceAdi', '')
                ilce_adi_norm = normalize_tr(ilce_adi_raw)
                mahalle_adi_raw = item.get('MahalleKoyAdi', '')
                mahalle_adi_norm = normalize_tr(mahalle_adi_raw)

                start_dt_raw = item.get('PlanlananBaslangic', '')
                end_dt_raw = item.get('PlanlananBitis', '')

                start_dt, date_part = parse_medas_datetime(start_dt_raw)
                end_dt, _ = parse_medas_datetime(end_dt_raw)

                reason = item.get('IlanTipi', 'Planlı Kesinti')
                cadde = item.get('CaddeSokakAdi', '')
                acik_adres = item.get('AcikAdres', '')

                # Build message
                msg_parts = [f"{item.get('IlAdi', '')}, {ilce_adi_raw}, {mahalle_adi_raw}"]
                if cadde:
                    msg_parts.append(cadde)
                if acik_adres:
                    msg_parts.append(acik_adres)
                msg_parts.append(f"Neden: {reason}")
                message = " | ".join(msg_parts)

                for station in target_stations:
                    saha = str(station.get(col_saha, ''))
                    station_il = normalize_tr(str(station.get(col_il, '')))
                    ilce = normalize_tr(str(station.get(col_ilce, '')))
                    mahalle = normalize_tr(str(station.get(col_mah, '')))

                    if not mahalle or not ilce:
                        continue

                    # Match: city matches, district in outage districts, mahalle in outage mahalles
                    if station_il == il_adi and ilce in ilce_adi_norm and mahalle in mahalle_adi_norm:
                        if not is_within_week(date_part):
                            continue
                        key = (saha, date_part, item.get('IlAdi', ''), ilce_adi_raw)
                        mahalle_original = str(station.get(col_mah, ''))

                        if key not in grouped_matches:
                            grouped_matches[key] = {
                                "saha": saha,
                                "il": item.get('IlAdi', ''),
                                "ilce": ilce_adi_raw,
                                "mahalleler": {mahalle_original},
                                "tarih": date_part,
                                "times": [(start_dt, end_dt)],
                                "nedenler": {reason},
                                "mesajlar": {message}
                            }
                        else:
                            grouped_matches[key]["mahalleler"].add(mahalle_original)
                            grouped_matches[key]["times"].append((start_dt, end_dt))
                            grouped_matches[key]["nedenler"].add(reason)
                            grouped_matches[key]["mesajlar"].add(message)

            # Match OEDAŞ
            for item in oedas_outages:
                district_name = item.get('district', '')
                dt_range = item.get('datetime_range', '')
                message = item.get('message', '')

                start_dt, end_dt, date_part = parse_oedas_datetime(dt_range)
                msg_norm = normalize_tr(message)
                district_norm = normalize_tr(district_name)

                reason = "Planlı Bakım/Onarım Çalışması"
                city = "AFYONKARAHİSAR"

                for station in target_stations:
                    saha = str(station.get(col_saha, ''))
                    station_il = normalize_tr(str(station.get(col_il, '')))
                    ilce = normalize_tr(str(station.get(col_ilce, '')))
                    mahalle = normalize_tr(str(station.get(col_mah, '')))

                    if not mahalle or not ilce:
                        continue

                    # Match: city matches (AFYON variants), district matches, mahalle in message
                    if 'AFYON' in station_il and ilce == district_norm and mahalle in msg_norm:
                        if not is_within_week(date_part):
                            continue
                        key = (saha, date_part, city, district_name)
                        mahalle_original = str(station.get(col_mah, ''))

                        if key not in grouped_matches:
                            grouped_matches[key] = {
                                "saha": saha,
                                "il": city,
                                "ilce": district_name,
                                "mahalleler": {mahalle_original},
                                "tarih": date_part,
                                "times": [(start_dt, end_dt)],
                                "nedenler": {reason},
                                "mesajlar": {message}
                            }
                        else:
                            grouped_matches[key]["mahalleler"].add(mahalle_original)
                            grouped_matches[key]["times"].append((start_dt, end_dt))
                            grouped_matches[key]["nedenler"].add(reason)
                            grouped_matches[key]["mesajlar"].add(message)

            # 5. Format results list
            matched = []
            for key, val in grouped_matches.items():
                val["mahalle"] = ", ".join(sorted(list(val["mahalleler"])))
                del val["mahalleler"]

                # Group and format time slots
                unique_times = sorted(list(set(val["times"])))
                formatted_times = []
                for s_dt, e_dt in unique_times:
                    # extract just time: HH:MM
                    s_t = s_dt.split(' ')[1][:5] if (' ' in s_dt) else s_dt[:5]
                    e_t = e_dt.split(' ')[1][:5] if (' ' in e_dt) else e_dt[:5]
                    formatted_times.append(f"{s_t}-{e_t}")

                val["baslangic"] = ", ".join(formatted_times)
                val["bitis"] = ""
                val["neden"] = ", ".join(sorted(list(val["nedenler"])))
                val["mesaj"] = " | ".join(sorted(list(val["mesajlar"])))

                del val["times"]
                del val["nedenler"]
                del val["mesajlar"]

                matched.append(val)

            # 6. Extract unique dates
            dates = sorted(list(set(m['tarih'] for m in matched if m['tarih'])))

            # 7. Group dates stats
            date_stats = {}
            for d in dates:
                items = [m for m in matched if m['tarih'] == d]
                date_stats[d] = len(items)

            # Calculate unique planned outages to avoid inflated counts from street-level items
            unique_aedas = set()
            for item in aedas_outages:
                po = item.get('plannedOutage', {})
                if po:
                    key = (
                        normalize_tr(po.get('city', '')),
                        normalize_tr(po.get('county', '')),
                        po.get('startDateTime', ''),
                        po.get('endDateTime', ''),
                        normalize_tr(po.get('reason', ''))
                    )
                    unique_aedas.add(key)
            total_aedas_unique = len(unique_aedas)

            unique_medas = set()
            for item in medas_outages:
                il_adi = normalize_tr(item.get('IlAdi', ''))
                if il_adi not in ['KONYA', 'KARAMAN']:
                    continue
                key = (
                    il_adi,
                    normalize_tr(item.get('IlceAdi', '')),
                    item.get('PlanlananBaslangic', ''),
                    item.get('PlanlananBitis', ''),
                    normalize_tr(item.get('IlanTipi', ''))
                )
                unique_medas.add(key)
            total_medas_unique = len(unique_medas)

            unique_oedas = set()
            for item in oedas_outages:
                key = (
                    normalize_tr(item.get('district', '')),
                    item.get('datetime_range', '')
                )
                unique_oedas.add(key)
            total_oedas_unique = len(unique_oedas)

            total_outages = total_aedas_unique + total_medas_unique + total_oedas_unique

            # ===== ACTIVE OUTAGE MATCHING =====
            active_matched = []

            # Match MEDAŞ active
            for item in medas_active:
                il_adi = normalize_tr(item.get('IL_ADI', ''))
                if il_adi not in ['KONYA', 'KARAMAN']:
                    continue
                ilce_raw = item.get('ILCE_ADI', '')
                mahalle_raw = item.get('MAHALLE_ADI', '')
                ilce_norm = normalize_tr(ilce_raw)
                mahalle_norm = normalize_tr(mahalle_raw)
                start_raw = item.get('KESINTI_BASLAMA_TAR', '')
                outage_no = str(item.get('OUTAGE_NO', ''))

                for station in target_stations:
                    saha = str(station.get(col_saha, ''))
                    station_il = normalize_tr(str(station.get(col_il, '')))
                    ilce = normalize_tr(str(station.get(col_ilce, '')))
                    mahalle = normalize_tr(str(station.get(col_mah, '')))
                    if not mahalle or not ilce:
                        continue
                    if station_il == il_adi and ilce in ilce_norm and mahalle in mahalle_norm:
                        active_matched.append({
                            "saha": saha, "il": item.get('IL_ADI', ''),
                            "ilce": ilce_raw, "mahalle": str(station.get(col_mah, '')),
                            "baslangic": start_raw, "neden": "Plansız Arıza",
                            "kaynak": "MEDAŞ", "outage_no": outage_no
                        })

            # Match AEDAŞ active
            for item in aedas_active:
                outage_no = item.get('outage_no', '')
                ilceler_norm = [normalize_tr(i) for i in item.get('ilceler', [])]
                mahalleler_norm = [normalize_tr(m) for m in item.get('mahalleler', [])]
                start_raw = item.get('start_time', '')
                start_display = ''
                if start_raw and 'T' in start_raw:
                    try:
                        start_display = start_raw.split('T')[1][:5]
                    except Exception:
                        start_display = start_raw

                for station in target_stations:
                    saha = str(station.get(col_saha, ''))
                    station_il = normalize_tr(str(station.get(col_il, '')))
                    ilce = normalize_tr(str(station.get(col_ilce, '')))
                    mahalle = normalize_tr(str(station.get(col_mah, '')))
                    if not mahalle or not ilce:
                        continue
                    if station_il not in ['ANTALYA', 'BURDUR', 'ISPARTA']:
                        continue
                    if ilce in ilceler_norm and mahalle in mahalleler_norm:
                        active_matched.append({
                            "saha": saha,
                            "il": next((c for c in ['ANTALYA', 'BURDUR', 'ISPARTA'] if c in station_il), ''),
                            "ilce": str(station.get(col_ilce, '')),
                            "mahalle": str(station.get(col_mah, '')),
                            "baslangic": start_display,
                            "neden": "Plansız Arıza",
                            "kaynak": "AEDAŞ", "outage_no": outage_no
                        })

            # Deduplicate
            seen_active = set()
            unique_active = []
            for item in active_matched:
                key = (item['saha'], item['outage_no'])
                if key not in seen_active:
                    seen_active.add(key)
                    unique_active.append(item)
            active_matched = unique_active

            total_active = len(set(item.get('OUTAGE_NO') or '' for item in medas_active)) + len(aedas_active)

            # Send notification
            self._send_outage_notification(active_matched)

            # Build full station list for UI (all columns)
            station_list = []
            for s in target_stations:
                extra = {}
                for col in df.columns:
                    if col not in base_cols:
                        v = s.get(col, '')
                        extra[str(col)] = '' if v == '' else str(v)
                station_list.append({
                    "saha": str(s.get(col_saha, '')),
                    "il": str(s.get(col_il, '')),
                    "ilce": str(s.get(col_ilce, '')),
                    "mahalle": str(s.get(col_mah, '')),
                    "extra": extra
                })

            return {
                "success": True,
                "data": {
                    "dates": dates,
                    "dateStats": date_stats,
                    "totalOutages": total_outages,
                    "totalStations": len(target_stations),
                    "matched": matched,
                    "activeMatched": active_matched,
                    "totalActiveOutages": total_active,
                    "stations": station_list,
                    "extraColNames": extra_col_names
                }
            }

        except Exception as e:
            import traceback
            traceback.print_exc()
            return {"success": False, "error": str(e)}

    # ===== OWS WINDOW METHODS =====

    def get_ows_url(self):
        """Return the stored OWS URL."""
        return self._ows_url

    def set_ows_url(self, url):
        """Update the OWS base URL."""
        self._ows_url = url.strip()
        return {'success': True}

    def open_ows_window(self, url=None):
        """Open (or bring to front) the OWS alarm monitoring window."""
        target_url = (url or self._ows_url).strip()
        if not target_url:
            return {'success': False, 'error': 'OWS URL boş.'}

        try:
            if self._ows_window is not None:
                # Window already exists — navigate and focus
                try:
                    self._ows_window.load_url(target_url)
                    self._ows_window.show()
                    return {'success': True, 'status': 'existing_window'}
                except Exception:
                    self._ows_window = None  # Window was closed, recreate below

            # Create new window
            self._ows_window = webview.create_window(
                title='OWS — Alarm İzleme',
                url=target_url,
                width=1400,
                height=900,
                resizable=True,
            )
            self._ows_ready = False

            def on_loaded():
                self._ows_ready = True

            self._ows_window.events.loaded += on_loaded
            return {'success': True, 'status': 'new_window'}
        except Exception as e:
            return {'success': False, 'error': str(e)}

    def close_ows_window(self):
        """Close the OWS window if open."""
        try:
            if self._ows_window:
                self._ows_window.destroy()
                self._ows_window = None
                self._ows_ready = False
            return {'success': True}
        except Exception as e:
            self._ows_window = None
            return {'success': False, 'error': str(e)}

    def ows_status(self):
        """Check if the OWS window is open and ready."""
        alive = self._ows_window is not None
        return {'open': alive, 'ready': self._ows_ready}

    def extract_ows_alarms(self, keywords=None):
        """
        Scrape the currently visible alarm list from the OWS window.
        Filters rows that contain any of the given keywords (default: mains-related).
        Returns list of {name, alarmName, status, statusColor, rawText}.
        """
        if not self._ows_window:
            return {'success': False, 'error': 'OWS penceresi kapal\u0131. \u00d6nce ba\u011flan\u0131n.'}

        kw_json = json.dumps(keywords or ['mains', 'ac mains', 'mains input', 'mains failure', '\u015febeke'])

        JS = f"""
(function() {{
  var keywords = {kw_json};
  var alarms = [];
  var seen = new Set();

  function hasKeyword(text) {{
    var t = (text || '').toLowerCase();
    return keywords.some(function(k) {{ return t.indexOf(k.toLowerCase()) !== -1; }});
  }}

  function getStatusFromColor(el) {{
    // Walk up to find a colored ancestor (max 4 levels)
    var cur = el;
    for (var i = 0; i < 5; i++) {{
      if (!cur) break;
      var bg = window.getComputedStyle(cur).backgroundColor;
      var cls = (cur.className || '').toString().toLowerCase();
      // Green shades = cleared
      if (bg.match(/rgb\\(\\s*0\\s*,\\s*(128|200|255)\\s*,\\s*0/) ||
          bg.match(/rgb\\(\\s*(0|34|16)\\s*,\\s*(128|197|185)\\s*,\\s*(0|94|129)/) ||
          cls.indexOf('clear') !== -1 || cls.indexOf('normal') !== -1 ||
          cls.indexOf('ok') !== -1 || cls.indexOf('resolved') !== -1) {{
        return {{ status: 'cleared', color: bg }};
      }}
      // Red/orange = active
      if (bg.match(/rgb\\(\\s*(220|255|239|200)\\s*,\\s*(0|38|68)/) ||
          cls.indexOf('critical') !== -1 || cls.indexOf('active') !== -1 ||
          cls.indexOf('alarm') !== -1 || cls.indexOf('error') !== -1) {{
        return {{ status: 'active', color: bg }};
      }}
      // Yellow = warning
      if (bg.match(/rgb\\(\\s*(245|255|252)\\s*,\\s*(158|200|211)\\s*,\\s*(11|0|10)/) ||
          cls.indexOf('warn') !== -1) {{
        return {{ status: 'warning', color: bg }};
      }}
      cur = cur.parentElement;
    }}
    return {{ status: 'unknown', color: '' }};
  }}

  function addAlarm(el, cells) {{
    var fullText = (el.innerText || el.textContent || '').trim().replace(/\\s+/g, ' ');
    if (!hasKeyword(fullText)) return;
    var key = fullText.substring(0, 80);
    if (seen.has(key)) return;
    seen.add(key);

    var name = '', alarmName = '', time = '', extra = '';
    if (cells.length >= 2) {{
      name      = cells[0].innerText.trim();
      alarmName = cells[1].innerText.trim();
      time      = cells.length > 2 ? cells[2].innerText.trim() : '';
      extra     = cells.length > 3 ? cells[3].innerText.trim() : '';
    }} else {{
      // No cells — split text by common separators
      var parts = fullText.split(/\\t|  {{2,}}|\\|/).map(function(p) {{ return p.trim(); }}).filter(Boolean);
      name      = parts[0] || fullText.substring(0, 60);
      alarmName = parts[1] || '';
      time      = parts[2] || '';
    }}

    var st = getStatusFromColor(el);
    alarms.push({{
      name: name, alarmName: alarmName, time: time, extra: extra,
      status: st.status, statusColor: st.color,
      rawText: fullText.substring(0, 200)
    }});
  }}

  // Strategy A: table rows
  document.querySelectorAll('tr').forEach(function(tr) {{
    var cells = Array.from(tr.querySelectorAll('td'));
    if (cells.length > 0) addAlarm(tr, cells);
  }});

  // Strategy B: flex/grid rows with class hints
  if (alarms.length === 0) {{
    var rowSels = ['[class*="row"]','[class*="alarm"]','[class*="item"]','[class*="record"]','[class*="entry"]'];
    rowSels.forEach(function(sel) {{
      document.querySelectorAll(sel).forEach(function(el) {{
        if (el.querySelectorAll('td').length > 0) return; // already handled
        var cells = Array.from(el.querySelectorAll('[class*="cell"],[class*="col"],[class*="field"]'));
        addAlarm(el, cells);
      }});
    }});
  }}

  // Strategy C: any element containing keyword text (last resort)
  if (alarms.length === 0) {{
    document.querySelectorAll('span,div,li,p').forEach(function(el) {{
      var t = (el.innerText || '').trim();
      if (hasKeyword(t) && t.length > 3 && t.length < 300 && el.children.length < 4) {{
        var key = t.substring(0, 80);
        if (!seen.has(key)) {{
          seen.add(key);
          var st = getStatusFromColor(el);
          alarms.push({{ name: t, alarmName: '', time: '', extra: '', status: st.status, statusColor: st.color, rawText: t }});
        }}
      }}
    }});
  }}

  return JSON.stringify({{ alarms: alarms.slice(0, 300), total: alarms.length }});
}})()
"""
        try:
            import json as _json
            raw = self._ows_window.evaluate_js(JS)
            if raw is None:
                return {'success': False, 'error': 'Sayfadan veri al\u0131namad\u0131.'}
            data = _json.loads(raw)
            return {'success': True, 'alarms': data['alarms'], 'total': data['total']}
        except Exception as e:
            return {'success': False, 'error': str(e)}

    def extract_ows_names(self, keywords=None):
        """
        Extract visible mains alarm stations from OWS window.
        Inspects top document and all iframes.
        Detects 'Last Occurred' column for timestamp extraction.
        Filters for TODAY's date, sorts by 'Last Occurred' time DESCENDING (newest first).
        """
        if not self._ows_window:
            return {'success': False, 'error': 'OWS penceresi kapal\u0131. \u00d6nce ba\u011flan\u0131n.'}

        kw_list = keywords or ['mains', 'ac mains', 'mains input', 'mains failure', '\u015febeke']
        kw_json = json.dumps(kw_list)

        JS = f"""
(function() {{
  var now = new Date();
  var yyyy = now.getFullYear();
  var mm = String(now.getMonth() + 1).padStart(2, '0');
  var dd = String(now.getDate()).padStart(2, '0');

  var keywords = {kw_json};

  function hasKeyword(text) {{
    var t = (text || '').toLowerCase();
    return keywords.some(function(k) {{ return t.indexOf(k.toLowerCase()) !== -1; }});
  }}

  function getAllDocs() {{
    var docs = [document];
    try {{
      document.querySelectorAll('iframe, frame').forEach(function(f) {{
        try {{
          if (f.contentDocument) docs.push(f.contentDocument);
        }} catch(e) {{}}
      }});
    }} catch(e) {{}}
    return docs;
  }}

  function parseTimeAndDate(text) {{
    if (!text) return {{ isToday: true, timeStr: '', sortKey: '00:00:00' }};

    var isToday = true;
    var dateMatch = text.match(/\\b(\\d{{4}}[-/.Post]\\d{{1,2}}[-/.Post]\\d{{1,2}}|\\d{{1,2}}[-/.Post]\\d{{1,2}}[-/.Post]\\d{{4}})\\b/);
    if (dateMatch) {{
      var dStr = dateMatch[1].replace(/\\//g, '.').replace(/-/g, '.');
      var parts = dStr.split('.');
      if (parts.length === 3) {{
        if (parts[0].length === 4) {{
          isToday = (parseInt(parts[0]) === yyyy && parseInt(parts[1]) === parseInt(mm) && parseInt(parts[2]) === parseInt(dd));
        }} else {{
          isToday = (parseInt(parts[0]) === parseInt(dd) && parseInt(parts[1]) === parseInt(mm) && parseInt(parts[2]) === yyyy);
        }}
      }}
    }}

    var timeMatch = text.match(/\\b([01]?\\d|2[0-3]):([0-5]\\d)(?::([0-5]\\d))?\\b/);
    var timeStr = '';
    var sortKey = '00:00:00';
    if (timeMatch) {{
      var hh = String(timeMatch[1]).padStart(2, '0');
      var min = String(timeMatch[2]).padStart(2, '0');
      var ss = timeMatch[3] ? String(timeMatch[3]).padStart(2, '0') : '00';
      timeStr = hh + ':' + min + (timeMatch[3] ? ':' + ss : '');
      sortKey = hh + ':' + min + ':' + ss;
    }}

    return {{ isToday: isToday, timeStr: timeStr, sortKey: sortKey }};
  }}

  function scrape(requireKeyword) {{
    var items = [];
    var seen = new Set();
    var docs = getAllDocs();

    docs.forEach(function(doc) {{
      var nameColIdx = -1;
      var timeColIdx = -1;

      var ths = Array.from(doc.querySelectorAll('th, thead td, tr:first-child td, tr:first-child th, .el-table__header th, .tiny-grid-header__column, [role="columnheader"]'));
      ths.forEach(function(th, idx) {{
        var txt = (th.innerText || '').trim().toLowerCase();
        if (txt.indexOf('last occurred') !== -1 || txt.indexOf('occurred') !== -1 || txt.indexOf('son ger\u00e7ekle\u015fme') !== -1 || txt.indexOf('zaman') !== -1 || txt.indexOf('tarih') !== -1) {{
          if (timeColIdx === -1) timeColIdx = idx;
        }}
        if (txt.indexOf('source') !== -1 || txt.indexOf('mo') !== -1 || txt.indexOf('name') !== -1 || txt.indexOf('saha') !== -1 || txt.indexOf('kaynak') !== -1 || txt.indexOf('ne') !== -1 || txt.indexOf('device') !== -1) {{
          if (nameColIdx === -1) nameColIdx = idx;
        }}
      }});

      function processRow(el, cells) {{
        var fullText = (el.innerText || el.textContent || '').trim().replace(/\\s+/g, ' ');
        if (!fullText || fullText.length < 3) return;

        if (requireKeyword && !hasKeyword(fullText)) return;

        var nameText = '';
        var timeText = '';

        if (cells && cells.length > 0) {{
          if (nameColIdx !== -1 && nameColIdx < cells.length) {{
            nameText = cells[nameColIdx].innerText.trim();
          }} else {{
            nameText = cells[0].innerText.trim();
          }}

          if (timeColIdx !== -1 && timeColIdx < cells.length) {{
            timeText = cells[timeColIdx].innerText.trim();
          }} else {{
            timeText = fullText;
          }}
        }} else {{
          nameText = fullText.split(/\\t| {{2,}}|\\|/)[0].trim();
          timeText = fullText;
        }}

        nameText = nameText.replace(/\\s+/g, ' ');
        if (!nameText || nameText.length < 2 || nameText.length > 120) return;
        if (/^(alarm|name|point|tag|source|time|date|status|saha|durum|kaynak|s\\.no|#|last occurred)$/i.test(nameText)) return;

        var dt = parseTimeAndDate(timeText);
        if (!dt.isToday && timeText !== fullText) {{
          dt = parseTimeAndDate(fullText);
        }}

        if (!dt.isToday) return; // Skip non-today alarms!

        if (seen.has(nameText)) {{
          var existing = items.find(function(it) {{ return it.name === nameText; }});
          if (existing && dt.sortKey > existing.sortKey) {{
            existing.sortKey = dt.sortKey;
            existing.time = dt.timeStr;
          }}
          return;
        }}

        seen.add(nameText);
        items.push({{
          name: nameText,
          time: dt.timeStr,
          sortKey: dt.sortKey
        }});
      }}

      // Table rows
      var rowElements = Array.from(doc.querySelectorAll('tr, .el-table__row, .tiny-grid-body__row, [role="row"]'));
      rowElements.forEach(function(rEl) {{
        var cells = Array.from(rEl.querySelectorAll('td, .el-table__cell, .tiny-grid-cell, [role="gridcell"], [role="cell"], .cell'));
        processRow(rEl, cells);
      }});

      // Grid items if table rows yield nothing
      if (items.length === 0) {{
        var rowSels = ['[class*="row"]','[class*="item"]','[class*="alarm"]','[class*="point"]','[class*="record"]'];
        rowSels.forEach(function(sel) {{
          doc.querySelectorAll(sel).forEach(function(el) {{
            var cells = Array.from(el.querySelectorAll('[class*="cell"],[class*="col"],[class*="name"],[class*="point"]'));
            processRow(el, cells);
          }});
        }});
      }}
    }});

    items.sort(function(a, b) {{
      return b.sortKey.localeCompare(a.sortKey);
    }});

    return items;
  }}

  // First pass: try with keyword matching
  var results = scrape(true);
  // Second pass: if keyword matching returned 0 (e.g. user already filtered view), fallback to all visible rows
  if (results.length === 0) {{
    results = scrape(false);
  }}

  return JSON.stringify(results.slice(0, 500));
}})()
"""
        try:
            import json as _json
            raw = self._ows_window.evaluate_js(JS)
            if raw is None:
                return {'success': False, 'error': 'Sayfadan isim al\u0131namad\u0131.'}
            items = _json.loads(raw)
            names = [it['name'] for it in items]
            return {'success': True, 'items': items, 'names': names, 'count': len(items)}
        except Exception as e:
            return {'success': False, 'error': str(e)}

    def launch_chrome_debug(self, url=None):
        """Launch user's Chrome browser with remote debugging port 9222 enabled."""
        target_url = url or self.get_ows_url() or "https://10.122.212.7:31943/ossfacewebsite/index.html#Access/fmBrowseByStatus?switch"
        chrome_path = get_chrome_exe()
        if not chrome_path:
            return {"success": False, "error": "Google Chrome bilgisayar\u0131n\u0131zda bulunamad\u0131."}

        try:
            debug_dir = os.path.join(os.environ.get('LOCALAPPDATA', 'C:\\Tmp'), 'Google', 'Chrome', 'User Data Debug')
            cmd = [
                chrome_path,
                "--remote-debugging-port=9222",
                "--remote-allow-origins=*",
                "--ignore-certificate-errors",
                f"--user-data-dir={debug_dir}",
                target_url
            ]
            subprocess.Popen(cmd)
            return {"success": True, "message": "Chrome uzaktan ba\u011flant\u0131 moduyla a\u010f\u0131ld\u0131."}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def extract_chrome_ows_data(self, keywords=None):
        """
        Connect to running Chrome browser via DevTools Protocol (port 9222).
        Automatically finds the OWS/Alarm tab in user's Chrome and extracts today's mains alarms.
        """
        ports = [9222, 9223]
        target_tab = None

        for port in ports:
            try:
                r = requests.get(f"http://127.0.0.1:{port}/json", timeout=1.5)
                if r.status_code == 200:
                    tabs = r.json()
                    for t in tabs:
                        t_url = (t.get('url') or '').lower()
                        t_title = (t.get('title') or '').lower()
                        # Match OSSFace, old OWS, or alarm monitoring pages
                        if ('10.122.212' in t_url or '10.252.129' in t_url or
                                'ossface' in t_url or 'fmbrowsebystatus' in t_url or
                                'alarm' in t_url or 'ows' in t_url or
                                'visualization' in t_title or 'monitor' in t_title or
                                'status' in t_url):
                            target_tab = t
                            break
                    if not target_tab and tabs:
                        page_tabs = [t for t in tabs if t.get('type') == 'page' and not t.get('url','').startswith('chrome://')]
                        if page_tabs:
                            target_tab = page_tabs[0]
                    if target_tab:
                        break
            except Exception:
                pass

        if not target_tab:
            # Fallback to PyWebView window if open
            if self._ows_window:
                return self.extract_ows_names(keywords)
            return {
                "success": False,
                "error": "Chrome ba\u011flant\u0131s\u0131 bulunamad\u0131. L\u00fctfen '\ud83d\ude80 Chrome'u A\u00e7 & Ba\u011flan' butonuna bas\u0131n."
            }

        ws_url = target_tab.get("webSocketDebuggerUrl")
        if not ws_url:
            return {"success": False, "error": "Chrome tab WebSocket adresi al\u0131namad\u0131."}

        kw_list = keywords or ['mains', 'ac mains', 'mains input', 'mains failure', '\u015febeke']
        kw_json = json.dumps(kw_list)

        JS = f"""
(function() {{
  var now = new Date();
  var yyyy = now.getFullYear();
  var mm = String(now.getMonth() + 1).padStart(2, '0');
  var dd = String(now.getDate()).padStart(2, '0');

  var keywords = {kw_json};

  function hasKeyword(text) {{
    var t = (text || '').toLowerCase();
    return keywords.some(function(k) {{ return t.indexOf(k.toLowerCase()) !== -1; }});
  }}

  function getAllDocs() {{
    var docs = [document];
    try {{
      document.querySelectorAll('iframe, frame').forEach(function(f) {{
        try {{ if (f.contentDocument) docs.push(f.contentDocument); }} catch(e) {{}}
      }});
    }} catch(e) {{}}
    return docs;
  }}

  function parseTimeAndDate(text) {{
    if (!text) return {{ isToday: true, timeStr: '', sortKey: '00:00:00' }};
    var isToday = true;
    var dateMatch = text.match(/\\b(\\d{{4}}[-/.Post]\\d{{1,2}}[-/.Post]\\d{{1,2}}|\\d{{1,2}}[-/.Post]\\d{{1,2}}[-/.Post]\\d{{4}})\\b/);
    if (dateMatch) {{
      var dStr = dateMatch[1].replace(/\\//g, '.').replace(/-/g, '.');
      var parts = dStr.split('.');
      if (parts.length === 3) {{
        if (parts[0].length === 4) {{
          isToday = (parseInt(parts[0]) === yyyy && parseInt(parts[1]) === parseInt(mm) && parseInt(parts[2]) === parseInt(dd));
        }} else {{
          isToday = (parseInt(parts[0]) === parseInt(dd) && parseInt(parts[1]) === parseInt(mm) && parseInt(parts[2]) === yyyy);
        }}
      }}
    }}
    var timeMatch = text.match(/\\b([01]?\\d|2[0-3]):([0-5]\\d)(?::([0-5]\\d))?\\b/);
    var timeStr = '';
    var sortKey = '00:00:00';
    if (timeMatch) {{
      var hh = String(timeMatch[1]).padStart(2, '0');
      var min = String(timeMatch[2]).padStart(2, '0');
      var ss = timeMatch[3] ? String(timeMatch[3]).padStart(2, '0') : '00';
      timeStr = hh + ':' + min + (timeMatch[3] ? ':' + ss : '');
      sortKey = hh + ':' + min + ':' + ss;
    }}
    return {{ isToday: isToday, timeStr: timeStr, sortKey: sortKey }};
  }}

  function scrape(requireKeyword) {{
    var items = [];
    var seen = new Set();
    var docs = getAllDocs();

    docs.forEach(function(doc) {{
      var nameColIdx = -1;
      var timeColIdx = -1;

      var ths = Array.from(doc.querySelectorAll('th, thead td, tr:first-child td, tr:first-child th, .el-table__header th, .tiny-grid-header__column, [role="columnheader"]'));
      ths.forEach(function(th, idx) {{
        var txt = (th.innerText || '').trim().toLowerCase();
        if (txt.indexOf('last occurred') !== -1 || txt.indexOf('occurred') !== -1 || txt.indexOf('son ger\u00e7ekle\u015fme') !== -1 || txt.indexOf('zaman') !== -1 || txt.indexOf('tarih') !== -1) {{
          if (timeColIdx === -1) timeColIdx = idx;
        }}
        if (txt.indexOf('source') !== -1 || txt.indexOf('mo') !== -1 || txt.indexOf('name') !== -1 || txt.indexOf('saha') !== -1 || txt.indexOf('kaynak') !== -1 || txt.indexOf('ne') !== -1 || txt.indexOf('device') !== -1) {{
          if (nameColIdx === -1) nameColIdx = idx;
        }}
      }});

      function processRow(el, cells) {{
        var fullText = (el.innerText || el.textContent || '').trim().replace(/\\s+/g, ' ');
        if (!fullText || fullText.length < 3) return;
        if (requireKeyword && !hasKeyword(fullText)) return;

        var nameText = '';
        var timeText = '';
        var alarmTypeText = '';

        if (cells && cells.length > 0) {{
          nameText = (nameColIdx !== -1 && nameColIdx < cells.length) ? cells[nameColIdx].innerText.trim() : cells[0].innerText.trim();
          timeText = (timeColIdx !== -1 && timeColIdx < cells.length) ? cells[timeColIdx].innerText.trim() : fullText;
          // Try to pick up alarm name/type from 2nd cell if different from name
          if (cells.length > 1) {{
            var candidate = cells[nameColIdx !== -1 && nameColIdx < cells.length - 1 ? nameColIdx + 1 : 1].innerText.trim();
            if (candidate && candidate !== nameText && candidate.length < 120) {{
              alarmTypeText = candidate;
            }}
          }}
        }} else {{
          nameText = fullText.split(/\\t| {{2,}}|\\|/)[0].trim();
          timeText = fullText;
        }}

        nameText = nameText.replace(/\\s+/g, ' ');
        if (!nameText || nameText.length < 2 || nameText.length > 120) return;
        if (/^(alarm|name|point|tag|source|time|date|status|saha|durum|kaynak|s\.no|#|last occurred)$/i.test(nameText)) return;

        // Get time from the time column (date is optional - accept rows with no date too)
        var dt = parseTimeAndDate(timeText);
        if (!dt.timeStr && timeText !== fullText) {{ dt = parseTimeAndDate(fullText); }}

        var cellTexts = [];
        if (cells && cells.length > 0) {{
          cells.forEach(function(c) {{
            var txt = (c.innerText || c.textContent || '').trim().replace(/\\s+/g, ' ');
            if (txt) cellTexts.push(txt);
          }});
        }}

        if (seen.has(nameText)) {{
          var existing = items.find(function(it) {{ return it.name === nameText; }});
          if (existing && dt.sortKey > existing.sortKey) {{
            existing.sortKey = dt.sortKey;
            existing.time = dt.timeStr;
          }}
          return;
        }}

        seen.add(nameText);
        items.push({{ name: nameText, time: dt.timeStr, sortKey: dt.sortKey, alarmType: alarmTypeText, fullText: fullText, cells: cellTexts }});
      }}

      var rowElements = Array.from(doc.querySelectorAll('tr, .el-table__row, .tiny-grid-body__row, [role="row"]'));
      rowElements.forEach(function(rEl) {{
        var cells = Array.from(rEl.querySelectorAll('td, .el-table__cell, .tiny-grid-cell, [role="gridcell"], [role="cell"], .cell'));
        processRow(rEl, cells);
      }});

      if (items.length === 0) {{
        var rowSels = ['[class*="row"]','[class*="item"]','[class*="alarm"]','[class*="point"]','[class*="record"]'];
        rowSels.forEach(function(sel) {{
          doc.querySelectorAll(sel).forEach(function(el) {{
            var cells = Array.from(el.querySelectorAll('[class*="cell"],[class*="col"],[class*="name"],[class*="point"]'));
            processRow(el, cells);
          }});
        }});
      }}
    }});

    return items;
  }}

  var results = scrape(true);
  if (results.length === 0) {{ results = scrape(false); }}
  return JSON.stringify(results.slice(0, 1000));
}})()
"""
        raw_val = cdp_evaluate_js(ws_url, JS)
        if not raw_val:
            return {"success": False, "error": "Chrome sekmesinden veri \u00e7ekilemedi."}

        try:
            items = json.loads(raw_val)
            names = [it['name'] for it in items]
            tab_title = target_tab.get('title', 'Chrome')
            return {"success": True, "items": items, "names": names, "count": len(items), "source": f"Chrome ({tab_title})"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def run_mml_command(self, site_code):
        """
        Connects to the MML Command tab in Chrome (separate from the mains alarm tab).
        If no MML tab is open yet, opens a new tab in the existing Chrome instance.
        Runs DSP UPEU and parses Input Voltage from output — does NOT disturb the alarm page.
        """
        if not site_code or not str(site_code).strip():
            return {"success": False, "error": "Saha kodu boş."}

        site_code = str(site_code).strip()
        MML_URL = "https://10.122.212.7:31943/ossfacewebsite/index.html#Access/Access_MML_Command"
        MML_HASH = "Access_MML_Command"
        BASE_ORIGIN = "10.122.212.7:31943"

        # ----- 1. Find Chrome CDP port -----
        active_port = None
        all_tabs = []
        for port in [9222, 9223]:
            try:
                r = requests.get(f"http://127.0.0.1:{port}/json", timeout=1.5)
                if r.status_code == 200:
                    active_port = port
                    all_tabs = r.json()
                    break
            except Exception:
                pass

        if not active_port:
            return {
                "success": False,
                "error": "Chrome bağlantısı bulunamadı. Lütfen önce 'Chrome'u Aç & Bağlan' butonuna basın."
            }

        # ----- 2. Find the MML tab specifically -----
        mml_tab = None
        any_ossface_tab = None   # Fallback: any OSSFace tab (used to open a new tab)

        for t in all_tabs:
            t_url = (t.get('url') or '').lower()
            if BASE_ORIGIN in t_url:
                if MML_HASH.lower() in t_url:
                    mml_tab = t   # Perfect match
                    break
                if any_ossface_tab is None:
                    any_ossface_tab = t  # Remember first ossface tab as fallback

        # ----- 3. If no MML tab, open one using the any_ossface_tab via CDP -----
        if not mml_tab:
            try:
                # Use Chrome /json/new endpoint to open a new tab
                new_tab_r = requests.get(
                    f"http://127.0.0.1:{active_port}/json/new?{MML_URL}",
                    timeout=3
                )
                if new_tab_r.status_code == 200:
                    mml_tab = new_tab_r.json()
                    import time; time.sleep(2.5)  # Wait for page load
            except Exception as e:
                print(f"[MML] New tab open error: {e}")

        if not mml_tab:
            return {
                "success": False,
                "error": f"MML sekmesi açılamadı. Chrome'da '{MML_URL}' adresini manuel açın."
            }

        ws_url = mml_tab.get("webSocketDebuggerUrl")
        if not ws_url:
            # Refresh tab list to get updated ws url
            try:
                r2 = requests.get(f"http://127.0.0.1:{active_port}/json", timeout=1.5)
                if r2.status_code == 200:
                    for t in r2.json():
                        if MML_HASH.lower() in (t.get('url') or '').lower():
                            ws_url = t.get("webSocketDebuggerUrl")
                            break
            except Exception:
                pass

        if not ws_url:
            return {"success": False, "error": "MML sekmesi WebSocket adresi alınamadı."}

        # Extract site code pattern from full station name:
        # e.g. "EN07_30233_V6922_SERIK_HASKIZILOREN" -> V6922
        # e.g. "SR15_30233_69547_YESILOVA" -> 69547
        clean_site_code = site_code
        tokens = [t.strip() for t in re.split(r'[^A-Za-z0-9]+', str(site_code)) if t.strip()]

        # Filter out obvious prefixes: EN07, SR15, TR1, AG01, OG01
        valid_tokens = []
        for t in tokens:
            if not re.match(r'^(EN\d+|SR\d+|TR\d+|AG\d+|OG\d+|OD)$', t, re.IGNORECASE):
                valid_tokens.append(t)

        # 1. Look for letter + number combination (e.g. V6922, M4846, A5286, Y6551)
        found_code = None
        for t in valid_tokens:
            if re.match(r'^[A-Za-z]\d{3,5}$', t, re.IGNORECASE):
                found_code = t.upper()
                break

        # 2. If no letter-prefixed code, check number tokens.
        # If there are multiple number tokens (e.g. 30233 and 69547), skip the first 5-digit ID!
        if not found_code:
            number_tokens = [t for t in valid_tokens if re.match(r'^\d{4,6}$', t)]
            if len(number_tokens) >= 2:
                # Skip the first 5-digit location ID, take the second number as site code
                found_code = number_tokens[1]
            elif len(number_tokens) == 1:
                found_code = number_tokens[0]

        if found_code:
            clean_site_code = found_code

        print(f"[MML Extract] Raw site_code: '{site_code}' => Clean code: '{clean_site_code}'")
        site_code_js = json.dumps(clean_site_code)




        # ----- 4. Run automation JS in the MML tab ONLY -----
        JS_MML_AUTOMATE = f"""
(async function() {{
    function sleep(ms) {{ return new Promise(r => setTimeout(r, ms)); }}

    function getAllDocs() {{
        var docs = [document];
        try {{
            document.querySelectorAll('iframe, frame').forEach(function(f) {{
                try {{ if (f.contentDocument) docs.push(f.contentDocument); }} catch(e) {{}}
            }});
        }} catch(e) {{}}
        return docs;
    }}

    var code = {site_code_js};
    
    // ---- Debug log collection ----
    var logs = [];
    function log(msg) {{ logs.push(new Date().toLocaleTimeString() + ': ' + msg); }}

    log('Start MML automation for site code: ' + code);

    // Navigate to MML page if not already there
    if (!window.location.href.includes('Access_MML_Command')) {{
        log('Navigating to Access_MML_Command');
        window.location.href = 'https://10.122.212.7:31943/ossfacewebsite/index.html#Access/Access_MML_Command';
        await sleep(2500);
    }}
    var docs = getAllDocs();
    log('Found document frames count: ' + docs.length);

    // STEP 0: UNCHECK ANY PREVIOUSLY CHECKED SITES FIRST!
    for (var d of docs) {{
        var checkedItems = Array.from(d.querySelectorAll('.rpt-check, [class*="rpt-check"]'));
        if (checkedItems.length > 0) {{
            log('Unchecking ' + checkedItems.length + ' previously checked items');
            checkedItems.forEach(el => {{
                try {{ el.click(); }} catch(e) {{}}
            }});
        }}
    }}
    await sleep(400);

    // STEP 1: FIND SEARCH INPUT
    var searchInput = null;
    for (var d of docs) {{
        var inp = d.querySelector('.eui_searchInput') ||
                  d.querySelector('input[placeholder*="keyword"]') ||
                  d.querySelector('input[placeholder*="Enter"]') ||
                  d.querySelector('input[placeholder*="arama"]');
        if (inp) {{
            searchInput = inp;
            log('Found Huawei EUI searchInput: class=' + inp.className);
            break;
        }}
    }}

    if (!searchInput) {{
        for (var d of docs) {{
            var allInps = Array.from(d.querySelectorAll('input[type="text"], input:not([type])'));
            if (allInps.length > 0) {{
                searchInput = allInps[0];
                log('Fallback searchInput chosen: class=' + searchInput.className);
                break;
            }}
        }}
    }}

    if (!searchInput) {{
        return JSON.stringify({{ success: false, error: 'MML arama kutusu (.eui_searchInput) bulunamadı.', logs: logs }});
    }}

    // Focus and type site code
    searchInput.focus();
    try {{
        var nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
        nativeSetter.call(searchInput, code);
    }} catch(e) {{ searchInput.value = code; }}

    searchInput.dispatchEvent(new Event('input', {{ bubbles: true }}));
    searchInput.dispatchEvent(new Event('change', {{ bubbles: true }}));
    searchInput.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', keyCode: 13, which: 13, bubbles: true }}));
    searchInput.dispatchEvent(new KeyboardEvent('keyup', {{ key: 'Enter', keyCode: 13, which: 13, bubbles: true }}));
    log('Typed site code into searchInput: ' + code);
    await sleep(600);

    // Click Search magnifier icon (🔍)
    docs = getAllDocs();
    for (var d of docs) {{
        var sIcon = d.querySelector('.eui_searchInput_search') || d.querySelector('[title*="Search"]') || d.querySelector('[title*="search"]');
        if (sIcon) {{
            sIcon.click();
            log('Clicked magnifier search icon');
            break;
        }}
    }}
    await sleep(1200);

    // STEP 2: CLICK EXPAND ALL BUTTON
    docs = getAllDocs();
    var expandClicked = false;
    for (var d of docs) {{
        var expBtn = d.querySelector('.rpt-toolbar-expandAll');
        if (expBtn) {{
            expBtn.click();
            log('Clicked rpt-toolbar-expandAll button');
            expandClicked = true;
            break;
        }}
        var allSpans = Array.from(d.querySelectorAll('span, button, div'));
        for (var sp of allSpans) {{
            var t = (sp.title || sp.getAttribute('aria-label') || '').toLowerCase();
            if (t.includes('expand all') || t.includes('expand')) {{
                sp.click();
                log('Clicked expand button by title: ' + sp.title);
                expandClicked = true;
                break;
            }}
        }}
        if (expandClicked) break;
    }}
    await sleep(1200);

    // STEP 3: UNCHECK ANY OLD SITES AGAIN JUST IN CASE
    docs = getAllDocs();
    for (var d of docs) {{
        var checkedItems = Array.from(d.querySelectorAll('.rpt-check, [class*="rpt-check"]'));
        for (var chk of checkedItems) {{
            var pTxt = (chk.parentElement ? chk.parentElement.innerText || '' : '').toUpperCase();
            if (!pTxt.includes(code.toUpperCase())) {{
                try {{ chk.click(); log('Unchecked non-matching site: ' + pTxt.substring(0,30)); }} catch(e) {{}}
            }}
        }}
    }}
    await sleep(300);

    // STEP 4: CLICK MATCHING LEAF SITE CHECKBOX (.rpt-uncheck)
    var optionClicked = false;
    docs = getAllDocs();

    for (var d of docs) {{
        var allChks = Array.from(d.querySelectorAll('.rpt-uncheck'));
        log('Total .rpt-uncheck elements found: ' + allChks.length);

        var matchingChks = [];
        for (var chkEl of allChks) {{
            var rowEl = chkEl.parentElement;
            for (var i = 0; i < 5; i++) {{
                if (!rowEl) break;
                var rowTxt = (rowEl.innerText || rowEl.textContent || '').trim();
                if (rowTxt.toUpperCase().includes(code.toUpperCase())) {{
                    matchingChks.push({{ chk: chkEl, txt: rowTxt.substring(0, 60), depth: i }});
                    break;
                }}
                rowEl = rowEl.parentElement;
            }}
        }}

        log('Matching .rpt-uncheck count for code ' + code + ': ' + matchingChks.length);

        if (matchingChks.length > 0) {{
            // Pick the LAST matching rpt-uncheck (deepest leaf node = actual station)
            var target = matchingChks[matchingChks.length - 1];
            log('Clicking LAST (leaf) rpt-uncheck: ' + target.txt);
            target.chk.click();
            target.chk.dispatchEvent(new MouseEvent('click', {{ bubbles: true, cancelable: true }}));
            optionClicked = true;
        }}
        if (optionClicked) break;
    }}

    if (!optionClicked) {{
        log('WARNING: No .rpt-uncheck matched code=' + code + '. Trying fallback node text click...');
        for (var d of docs) {{
            var allTreeEls = Array.from(d.querySelectorAll('*')).filter(el => {{
                if (el.children.length > 2) return false;
                var t = (el.innerText || el.textContent || '').trim();
                return t.length > 0 && t.length < 150 && t.toUpperCase().includes(code.toUpperCase());
            }});
            if (allTreeEls.length > 0) {{
                var lastEl = allTreeEls[allTreeEls.length - 1];
                log('Fallback: clicking leaf text element: <' + lastEl.tagName + '> ' + (lastEl.innerText||'').substring(0,40));
                lastEl.click();
                optionClicked = true;
                break;
            }}
        }}
    }}

    await sleep(1500);

    // STEP 5: FIND COMMAND INPUT FIELD & TYPE "DSP UPEU"
    docs = getAllDocs();
    var cmdInput = null;

    for (var d of docs) {{
        var inp = d.querySelector('.cmdInput') || d.querySelector('input.cmdInput') || d.querySelector('.eui_input.cmdInput');
        if (inp) {{
            cmdInput = inp;
            log('Found Huawei cmdInput by exact class: ' + inp.className);
            break;
        }}
    }}

    if (!cmdInput) {{
        for (var d of docs) {{
            var candidates = Array.from(d.querySelectorAll('input[placeholder*="command"], input[placeholder*="Command"], .mml-main-scriptCommandSelect input'));
            if (candidates.length > 0) {{
                cmdInput = candidates[0];
                log('Found cmdInput fallback candidate: ' + cmdInput.className);
                break;
            }}
        }}
    }}

    if (!cmdInput) {{
        return JSON.stringify({{ success: false, error: 'Komut girdi kutusu (.cmdInput) bulunamadı.', logs: logs }});
    }}

    cmdInput.focus();
    try {{
        var nativeSetter2 = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set ||
                            Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
        nativeSetter2.call(cmdInput, 'DSP UPEU');
    }} catch(e) {{ cmdInput.value = 'DSP UPEU'; }}

    cmdInput.dispatchEvent(new Event('input', {{ bubbles: true }}));
    cmdInput.dispatchEvent(new Event('change', {{ bubbles: true }}));
    cmdInput.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', keyCode: 13, which: 13, bubbles: true }}));
    log('Typed "DSP UPEU" into cmdInput');
    await sleep(600);

    // If Huawei command autocomplete dropdown appeared, click the selectRow item
    docs = getAllDocs();
    for (var d of docs) {{
        var selectRow = d.querySelector('.selectRow[title*="DSP UPEU"]') || d.querySelector('.cmdLeftItem .selectRow') || d.querySelector('.cmdLeftItem li');
        if (selectRow) {{
            log('Clicked autocomplete dropdown selectRow for DSP UPEU');
            selectRow.click();
            await sleep(400);
            break;
        }}
    }}

    // STEP 6: CLICK EXACT HUAWEI RUN BUTTON (.cmd-runner button)
    docs = getAllDocs();
    var execBtn = null;

    for (var d of docs) {{
        // Primary: Exact Huawei .cmd-runner button
        var runnerBtn = d.querySelector('.cmd-runner button') || d.querySelector('.cmd-runner .eui-btn') || d.querySelector('.cmd-runner');
        if (runnerBtn) {{
            execBtn = runnerBtn;
            log('Found Huawei .cmd-runner button: tag=' + runnerBtn.tagName + ' class=' + runnerBtn.className);
            break;
        }}
        // Secondary: Find button by text "Run"
        var btns = Array.from(d.querySelectorAll('button, .eui-btn'));
        for (var b of btns) {{
            var txt = (b.innerText || b.value || b.title || '').trim().toLowerCase();
            if (txt === 'run' || txt === 'koş' || txt === 'çalıştır') {{
                execBtn = b;
                log('Found Run button by text: ' + txt);
                break;
            }}
        }}
        if (execBtn) break;
    }}

    if (execBtn) {{
        log('Clicking Huawei Run button...');
        execBtn.focus();
        execBtn.click();
        execBtn.dispatchEvent(new MouseEvent('click', {{ bubbles: true, cancelable: true }}));
        await sleep(500);
        try {{ execBtn.click(); }} catch(e) {{}}
    }} else {{
        log('WARNING: No .cmd-runner button found! Dispatching Enter to cmdInput...');
        cmdInput.focus();
        cmdInput.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', keyCode: 13, which: 13, code: 'Enter', bubbles: true }}));
        cmdInput.dispatchEvent(new KeyboardEvent('keyup', {{ key: 'Enter', keyCode: 13, which: 13, code: 'Enter', bubbles: true }}));
    }}

    // STEP 7: WAIT FOR OUTPUT AND SCRAPE MOST RECENT VOLTAGE
    await sleep(4000);

    docs = getAllDocs();

    // Collect all report elements or text blocks
    var reports = [];
    for (var d of docs) {{
        var repElements = Array.from(d.querySelectorAll('.mml-report, .report-content, pre, .contentArea'));
        repElements.forEach(function(el) {{
            var txt = (el.innerText || el.textContent || '').trim();
            if (txt.includes('Input Voltage') || txt.includes('DSP UPEU')) {{
                reports.push(txt);
            }}
        }});
    }}

    log('Found report blocks count: ' + reports.length);

    // Strategy 1: Look from newest to oldest for a report block containing the current site code AND Input Voltage
    for (var i = reports.length - 1; i >= 0; i--) {{
        var repTxt = reports[i];
        if (repTxt.toUpperCase().includes(code.toUpperCase())) {{
            var m = repTxt.match(/Input\s*Voltage\s*\(\s*0\.1V\s*\)\s*=\s*(\d+)/i);
            if (m) {{
                var rawVal = parseInt(m[1], 10);
                var formattedV = (rawVal / 10.0).toFixed(1) + 'V';
                log('MATCHED site report block for ' + code + ': ' + m[0] + ' => ' + formattedV);
                return JSON.stringify({{ success: true, voltage: formattedV, raw: m[0], logs: logs }});
            }}
        }}
    }}

    // Strategy 2: Get ALL upeuMatches across fullBodyText and take the LAST ONE (most recent output)
    var fullBodyText = '';
    docs.forEach(function(d) {{
        fullBodyText += ' ' + (d.body ? (d.body.innerText || d.body.textContent || '') : '');
    }});

    var allUpeuMatches = Array.from(fullBodyText.matchAll(/Input\s*Voltage\s*\(\s*0\.1V\s*\)\s*=\s*(\d+)/gi));
    log('All upeuMatches in fullBodyText: ' + allUpeuMatches.length);

    if (allUpeuMatches.length > 0) {{
        // Take the LAST match (most recent output on page)
        var lastMatch = allUpeuMatches[allUpeuMatches.length - 1];
        var rawVal = parseInt(lastMatch[1], 10);
        var formattedV = (rawVal / 10.0).toFixed(1) + 'V';
        log('Parsed LAST (most recent) Input Voltage(0.1V): ' + lastMatch[0] + ' => ' + formattedV);
        return JSON.stringify({{ success: true, voltage: formattedV, raw: lastMatch[0], logs: logs }});
    }}

    // Fallback: Check other voltage patterns in fullBodyText (matching last)
    var vPatternsGlobal = [
        /Input\s*[Vv]oltage\s*(?:\([^\)]*\))?\s*[:=]\s*([\-+]?\d+(?:\.\d+)?)/gi,
        /Voltaj\s*[:=]\s*([\-+]?\d+(?:\.\d+)?)/gi,
        /([\-+]?5[0-9]\.\d+|[\-+]?4[0-9]\.\d+|[\-+]?2[12][0-9]\.\d+)/g
    ];

    for (var pat of vPatternsGlobal) {{
        var matches = Array.from(fullBodyText.matchAll(pat));
        if (matches.length > 0) {{
            var lastM = matches[matches.length - 1];
            log('Matched LAST voltage pattern: ' + lastM[0]);
            var vVal = lastM[1] || lastM[0];
            return JSON.stringify({{ success: true, voltage: vVal.trim() + 'V', raw: lastM[0], logs: logs }});
        }}
    }}

    return JSON.stringify({{
        success: false,
        error: 'DSP UPEU komutu koşuldu ancak çıktıdan Input Voltage okunamadı.',
        logs: logs,
        snippet: fullBodyText.replace(/\s+/g,' ').substring(0, 600)
    }});
}})()
"""
        try:
            raw_res = cdp_evaluate_js(ws_url, JS_MML_AUTOMATE, timeout=20)
            if not raw_res:
                return {"success": False, "error": "MML sekmesinden yanıt alınamadı. (Zaman aşımı veya WebSocket yanıtı boş)", "tab": mml_tab.get('title')}
            res_obj = json.loads(raw_res)
            return res_obj
        except Exception as e:
            return {"success": False, "error": f"MML hata: {str(e)}"}

    def get_ows_page_info(self):
        """
        Return structural info about the current OWS page for debugging selector discovery.
        """
        if not self._ows_window:
            return {'success': False, 'error': 'OWS penceresi kapalı.'}

        JS = """
(function() {
  var info = {
    title: document.title,
    url: window.location.href,
    tableCount: document.querySelectorAll('table').length,
    headers: Array.from(document.querySelectorAll('th,thead td')).map(function(th){ return th.innerText.trim(); }).filter(Boolean).slice(0,60),
    rowCount: document.querySelectorAll('tr').length,
    sampleRows: Array.from(document.querySelectorAll('tr')).slice(0,10).map(function(tr){
      return Array.from(tr.querySelectorAll('td')).map(function(td){ return td.innerText.trim().substring(0,50); });
    }).filter(function(r){ return r.length > 0; }),
    classesWithAlarm: Array.from(new Set(
      Array.from(document.querySelectorAll('[class]'))
        .map(function(el){ return el.className ? el.className.toString() : ''; })
        .filter(function(c){ return /alarm|row|item|record|entry/i.test(c); })
    )).slice(0,30),
    allText: (document.body.innerText || '').substring(0, 2000)
  };
  return JSON.stringify(info);
})()
"""
        try:
            import json as _json
            raw = self._ows_window.evaluate_js(JS)
            if raw is None:
                return {'success': False, 'error': 'JS sonucu bo\u015f.'}
            return {'success': True, 'info': _json.loads(raw)}
        except Exception as e:
            return {'success': False, 'error': str(e)}

    def ows_eval_js(self, js_code):
        """Execute arbitrary JS in the OWS window (for custom extraction / debugging)."""
        if not self._ows_window:
            return {'success': False, 'error': 'OWS penceresi kapal\u0131.'}
        try:
            result = self._ows_window.evaluate_js(js_code)
            return {'success': True, 'result': str(result)}
        except Exception as e:
            return {'success': False, 'error': str(e)}

    # ===== STATION EDITING =====


    # ===== STATION EDITING =====

    def save_station_field(self, saha_name, column, value):
        """Update a single Excel cell for the given station row."""
        if not self._active_filepath:
            return {"success": False, "error": "Excel dosyası yüklü değil."}
        try:
            import openpyxl
            wb = openpyxl.load_workbook(self._active_filepath)
            ws = wb.active

            # Locate header row
            col_saha_idx = None
            target_col_idx = None
            for cell in ws[1]:
                if cell.value is None:
                    continue
                if str(cell.value) == str(self._col_saha_name):
                    col_saha_idx = cell.column
                if str(cell.value) == str(column):
                    target_col_idx = cell.column

            if col_saha_idx is None:
                return {"success": False, "error": "Saha sütunu başlıkta bulunamadı."}
            if target_col_idx is None:
                return {"success": False, "error": f"Sütun bulunamadı: {column}"}

            # Find the station row by saha name
            found = False
            for row in ws.iter_rows(min_row=2):
                cell_val = row[col_saha_idx - 1].value
                if str(cell_val).strip() == str(saha_name).strip():
                    row[target_col_idx - 1].value = value if value != '' else None
                    found = True
                    break

            if not found:
                return {"success": False, "error": f"Saha satırı bulunamadı: {saha_name}"}

            wb.save(self._active_filepath)
            return {"success": True}
        except PermissionError:
            return {"success": False, "error": "Excel dosyası başka bir program tarafından açık. Lütfen kapatıp tekrar deneyin."}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ===== SCREEN OCR METHODS =====

    def select_ocr_region(self):
        """Open a fullscreen tkinter overlay for the user to select a screen region."""
        result = {}
        done = threading.Event()

        def run_tk():
            try:
                import tkinter as tk
                import mss as mss_lib

                # Get virtual screen bounds (all monitors combined)
                with mss_lib.mss() as sct:
                    vm = sct.monitors[0]  # All monitors combined
                    vx, vy = vm['left'], vm['top']
                    vw, vh = vm['width'], vm['height']

                root = tk.Tk()
                root.overrideredirect(True)
                root.geometry(f"{vw}x{vh}+{vx}+{vy}")
                root.attributes('-topmost', True)
                root.attributes('-alpha', 0.25)
                root.configure(bg='black', cursor='crosshair')

                canvas = tk.Canvas(root, bg='gray8', highlightthickness=0, cursor='crosshair')
                canvas.pack(fill='both', expand=True)

                # Hint text
                hint = canvas.create_text(
                    vw // 2, vh // 2,
                    text='Taramak istediğiniz bölgeyi seçin\n(sol tuş sürükle → bırak, ESC = iptal)',
                    fill='white', font=('Arial', 18, 'bold'), justify='center'
                )

                state = {'sx': 0, 'sy': 0, 'rect_id': None}

                def on_press(event):
                    state['sx'] = event.x_root - vx
                    state['sy'] = event.y_root - vy
                    canvas.delete('sel')
                    canvas.delete(hint)

                def on_drag(event):
                    canvas.delete('sel')
                    ex = event.x_root - vx
                    ey = event.y_root - vy
                    canvas.create_rectangle(
                        state['sx'], state['sy'], ex, ey,
                        outline='#00ff88', width=2, tags='sel'
                    )

                def on_release(event):
                    ex = event.x_root - vx
                    ey = event.y_root - vy
                    x1 = min(state['sx'], ex) + vx
                    y1 = min(state['sy'], ey) + vy
                    x2 = max(state['sx'], ex) + vx
                    y2 = max(state['sy'], ey) + vy
                    if x2 - x1 > 20 and y2 - y1 > 20:
                        result['region'] = {'x': int(x1), 'y': int(y1),
                                            'w': int(x2 - x1), 'h': int(y2 - y1)}
                    root.destroy()
                    done.set()

                def on_escape(event):
                    root.destroy()
                    done.set()

                canvas.bind('<ButtonPress-1>', on_press)
                canvas.bind('<B1-Motion>', on_drag)
                canvas.bind('<ButtonRelease-1>', on_release)
                root.bind('<Escape>', on_escape)
                root.focus_force()
                root.mainloop()
            except Exception as e:
                print(f'Tkinter overlay error: {e}')
                done.set()

        # Minimize main window so it doesn't block the screen
        try:
            if self._window:
                self._window.minimize()
        except Exception:
            pass

        import time
        time.sleep(0.35)  # Let it minimize

        t = threading.Thread(target=run_tk, daemon=True)
        t.start()
        done.wait(timeout=120)

        try:
            if self._window:
                self._window.restore()
        except Exception:
            pass

        if 'region' in result:
            self._ocr_region = result['region']
            return {'success': True, 'region': result['region']}
        return {'success': False, 'error': 'Bölge seçilmedi veya iptal edildi.'}

    def get_ocr_region(self):
        """Return the stored OCR region."""
        return self._ocr_region

    def set_ocr_region(self, x, y, w, h):
        """Manually set the OCR region."""
        self._ocr_region = {'x': int(x), 'y': int(y), 'w': int(w), 'h': int(h)}
        return {'success': True}

    def run_ocr_scan(self):
        """Capture the stored screen region and run Windows OCR. Returns text lines."""
        if not self._ocr_region:
            return {'success': False, 'error': 'Önce ekran bölgesi seçin.'}

        r = self._ocr_region
        try:
            import mss as mss_lib
            from PIL import Image, ImageEnhance, ImageFilter
            with mss_lib.mss() as sct:
                monitor = {'top': r['y'], 'left': r['x'], 'width': r['w'], 'height': r['h']}
                shot = sct.grab(monitor)
                pil_img = Image.frombytes('RGB', shot.size, shot.bgra, 'raw', 'BGRX')

            # --- Preprocessing for better OCR accuracy ---
            # 1. Grayscale
            gray = pil_img.convert('L')
            # 2. Scale up 2.5x (Windows OCR works much better on larger images)
            w, h = gray.size
            gray = gray.resize((int(w * 2.5), int(h * 2.5)), Image.LANCZOS)
            # 3. Boost contrast
            gray = ImageEnhance.Contrast(gray).enhance(2.5)
            # 4. Sharpen
            gray = gray.filter(ImageFilter.SHARPEN)
            gray = gray.filter(ImageFilter.SHARPEN)
            # 5. Back to RGB for saving
            pil_img = gray.convert('RGB')
        except Exception as e:
            return {'success': False, 'error': f'Ekran yakalama hatası: {e}'}

        try:
            lines = asyncio.run(self._do_ocr(pil_img))
        except RuntimeError:
            # Event loop already running — use a new thread
            result_holder = {}
            def run_in_thread():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                try:
                    result_holder['lines'] = loop.run_until_complete(self._do_ocr(pil_img))
                finally:
                    loop.close()
            th = threading.Thread(target=run_in_thread, daemon=True)
            th.start()
            th.join(timeout=30)
            lines = result_holder.get('lines', [])
        except Exception as e:
            return {'success': False, 'error': f'OCR hatası: {e}'}

        return {'success': True, 'lines': lines, 'region': r}

    async def _do_ocr(self, pil_image):
        """Async: run Windows built-in OCR on a PIL Image. Returns list of text lines."""
        import sys as _sys
        _sys.coinit_flags = 2  # COINIT_APARTMENTTHREADED

        from winsdk.windows.media.ocr import OcrEngine
        from winsdk.windows.globalization import Language
        from winsdk.windows.graphics.imaging import BitmapDecoder
        from winsdk.windows.storage import StorageFile, FileAccessMode

        # Save to temp PNG
        tmp = tempfile.NamedTemporaryFile(suffix='.png', delete=False)
        tmp_path = tmp.name
        tmp.close()
        pil_image.save(tmp_path)

        try:
            file_obj = await StorageFile.get_file_from_path_async(tmp_path)
            stream = await file_obj.open_async(FileAccessMode.READ)
            decoder = await BitmapDecoder.create_async(stream)
            bitmap = await decoder.get_software_bitmap_async()

            lang = Language('tr')
            if OcrEngine.is_language_supported(lang):
                engine = OcrEngine.try_create_from_language(lang)
            else:
                engine = OcrEngine.try_create_from_user_profile_languages()

            if not engine:
                return []

            ocr_result = await engine.recognize_async(bitmap)
            return [line.text for line in ocr_result.lines]
        except Exception as e:
            print(f'OCR inner error: {e}')
            return []
        finally:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass

    def export_to_excel(self, current_data):
        """Saves current table data to an Excel file matching the user's styling (orange headers, borders)."""
        try:
            if not current_data:
                return {"success": False, "error": "Aktarılacak veri bulunamadı!"}

            import openpyxl
            from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
            from openpyxl.utils import get_column_letter

            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Planlı Kesintiler"

            # Enable grid lines
            ws.views.sheetView[0].showGridLines = True

            # Headers
            headers = ["BÖLGE", "SAHA ADI", "KESİNTİ SÜRESİ"]
            ws.append(headers)

            # Style definitions
            orange_fill = PatternFill(start_color="FFC000", end_color="FFC000", fill_type="solid")
            header_font = Font(name="Calibri", size=11, bold=True)
            body_font = Font(name="Calibri", size=11, bold=False)
            
            thin_border = Border(
                left=Side(style='thin', color='000000'),
                right=Side(style='thin', color='000000'),
                top=Side(style='thin', color='000000'),
                bottom=Side(style='thin', color='000000')
            )

            # Style header row
            for col_idx in range(1, 4):
                cell = ws.cell(row=1, column=col_idx)
                cell.fill = orange_fill
                cell.font = header_font
                cell.border = thin_border
                cell.alignment = Alignment(horizontal="center", vertical="center")

            # Helper for formatting excel date
            def format_excel_date(date_str):
                if not date_str:
                    return ''
                try:
                    parts = date_str.split('-')
                    if len(parts) == 3:
                        return f"{parts[2]}.{parts[1]}.{parts[0]}"
                except Exception:
                    pass
                return date_str

            # Determine date context
            unique_dates = set(r.get('tarih') for r in current_data if r.get('tarih'))
            is_single_date = len(unique_dates) <= 1

            # Write data rows
            for r_idx, row in enumerate(current_data, start=2):
                bolge = str(row.get('il', '')).upper()
                saha = str(row.get('saha', ''))
                
                # Format time
                hours = str(row.get('baslangic', ''))
                if is_single_date:
                    kesinti_suresi = hours
                else:
                    date_formatted = format_excel_date(row.get('tarih'))
                    kesinti_suresi = f"{date_formatted} {hours}"
                
                ws.cell(row=r_idx, column=1, value=bolge)
                ws.cell(row=r_idx, column=2, value=saha)
                ws.cell(row=r_idx, column=3, value=kesinti_suresi)

                # Style data cells
                for col_idx in range(1, 4):
                    cell = ws.cell(row=r_idx, column=col_idx)
                    cell.font = body_font
                    cell.border = thin_border
                    if col_idx in (1, 3):
                        cell.alignment = Alignment(horizontal="center", vertical="center")
                    else:
                        cell.alignment = Alignment(horizontal="left", vertical="center")

            # Auto-fit columns
            for col in ws.columns:
                max_len = 0
                col_letter = get_column_letter(col[0].column)
                for cell in col:
                    if cell.value:
                        max_len = max(max_len, len(str(cell.value)))
                ws.column_dimensions[col_letter].width = max(max_len + 3, 12)

            # Set row heights
            ws.row_dimensions[1].height = 25
            for r in range(2, len(current_data) + 2):
                ws.row_dimensions[r].height = 20

            filename = "Planli_Kesintiler_Raporu.xlsx"
            filepath = os.path.join(APP_DIR, filename)
            wb.save(filepath)

            # Reveal in explorer
            import subprocess
            subprocess.Popen(f'explorer /select,"{filepath}"')

            return {"success": True, "filepath": filepath, "filename": filename}
        except Exception as e:
            return {"success": False, "error": str(e)}


if __name__ == '__main__':
    api = Api()

    application_path = getattr(sys, '_MEIPASS', APP_DIR)
    html_path = os.path.join(application_path, 'index.html')

    window = webview.create_window(
        'AEDAŞ & MEDAŞ & OEDAŞ Planlı Kesinti Takip',
        html_path,
        js_api=api,
        width=1280,
        height=850,
        min_size=(900, 600),
        resizable=True,
        maximized=True
    )
    api._window = window
    webview.start(debug=False)
