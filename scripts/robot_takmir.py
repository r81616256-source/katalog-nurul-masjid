#!/usr/bin/env python3
import concurrent.futures
import datetime
import json
import os
import urllib.request

KATALOG_FILE = 'katalog_audio.json'
LAPORAN_FILE = 'laporan_robot.json'
WIB = datetime.timezone(datetime.timedelta(hours=7))

def cek_url(url):
    try:
        req = urllib.request.Request(url, method='HEAD', headers={'User-Agent': 'NurulMasjidRobot/1.6'})
        with urllib.request.urlopen(req, timeout=8) as r:
            size = int(r.headers.get('Content-Length') or 0)
            return (200 <= r.status < 400), r.status, size
    except Exception:
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'NurulMasjidRobot/1.6', 'Range': 'bytes=0-1024'})
            with urllib.request.urlopen(req, timeout=8) as r:
                return (200 <= r.status < 400), r.status, 0
        except Exception as e:
            return False, 0, 0

def main():
    now = datetime.datetime.now(WIB)
    tgl_iso = now.strftime('%Y-%m-%d')
    if not os.path.exists(KATALOG_FILE):
        return
    with open(KATALOG_FILE, 'r', encoding='utf-8') as f:
        data = json.load(f)

    diubah = False
    acara_dihapus = 0
    meta = data.get('_sinkronAdminV99', {})

    def bersihkan_acara_lewat(arr):
        nonlocal acara_dihapus, diubah
        if not isinstance(arr, list):
            return arr
        baru = []
        for r in arr:
            if isinstance(r, dict):
                ts = str(r.get('tanggalSelesai', '')).strip()
                if len(ts) == 10 and ts < tgl_iso and str(r.get('id', '')).startswith('takmir_acara_'):
                    acara_dihapus += 1
                    diubah = True
                    continue
            baru.append(r)
        return baru

    if 'jadwalRutinan' in meta:
        meta['jadwalRutinan'] = bersihkan_acara_lewat(meta['jadwalRutinan'])
    for k_p, v_p in (meta.get('profilKhusus') or {}).items():
        if isinstance(v_p, dict) and 'jadwalRutinan' in v_p:
            v_p['jadwalRutinan'] = bersihkan_acara_lewat(v_p['jadwalRutinan'])

    semua_url = {}
    wajib_urls = set()
    for k, v in data.items():
        if k.startswith('_') or not isinstance(v, list):
            continue
        for it in v:
            if isinstance(it, dict):
                u = str(it.get('url', '')).strip()
                if u.startswith('http://') or u.startswith('https://'):
                    semua_url[u] = it.get('judul', u)
                    if it.get('wajibOffline'):
                        wajib_urls.add(u)

    def kumpul_rantai(arr):
        for r in (arr or []):
            if not isinstance(r, dict) or not r.get('aktif', True):
                continue
            for it in (r.get('rantaiAudio') or []):
                if isinstance(it, dict):
                    u = str(it.get('url', '')).strip()
                    if u.startswith('http://') or u.startswith('https://'):
                        semua_url[u] = it.get('judul', u)
                        if it.get('wajibOffline'):
                            wajib_urls.add(u)

    kumpul_rantai(meta.get('jadwalRutinan'))
    for v_p in (meta.get('profilKhusus') or {}).values():
        if isinstance(v_p, dict):
            kumpul_rantai(v_p.get('jadwalRutinan'))

    sehat = 0
    mati_list = []
    total_wajib_bytes = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        fut_map = {ex.submit(cek_url, u): u for u in semua_url.keys()}
        for fut in concurrent.futures.as_completed(fut_map):
            u = fut_map[fut]
            ok, code, size = fut.result()
            if ok:
                sehat += 1
                if u in wajib_urls:
                    total_wajib_bytes += size
            else:
                mati_list.append({'judul': semua_url[u], 'url': u, 'kode': code})

    if diubah:
        with open(KATALOG_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    laporan = {
        'waktuCekWib': now.strftime('%Y-%m-%d %H:%M WIB'),
        'totalAudioOnline': len(semua_url),
        'audioSehat': sehat,
        'audioMati': len(mati_list),
        'daftarMati': mati_list[:20],
        'totalWajibOffline': len(wajib_urls),
        'estimasiWajibMb': round(total_wajib_bytes / (1024 * 1024), 1),
        'acaraKedaluwarsaDibersihkan': acara_dihapus,
        'ringkasan': f'Patroli {now.strftime("%H:%M WIB")}: {sehat} dari {len(semua_url)} audio sehat, {len(mati_list)} mati, {len(wajib_urls)} Wajib Offline ({round(total_wajib_bytes / (1024 * 1024), 1)} MB), {acara_dihapus} acara lewat dibersihkan.'
    }
    with open(LAPORAN_FILE, 'w', encoding='utf-8') as f:
        json.dump(laporan, f, ensure_ascii=False, indent=2)

if __name__ == '__main__':
    main()
