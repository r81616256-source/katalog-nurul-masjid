#!/usr/bin/env python3
import urllib.parse
import re
import concurrent.futures
import datetime
import json
import os
import urllib.request

KATALOG_FILE = 'katalog_audio.json'
LAPORAN_FILE = 'laporan_robot.json'
PROFIL_HTML = 'profil.html'
WIB = datetime.timezone(datetime.timedelta(hours=7))
BATAS_KUOTA_MB = 150.0

def cek_url(url):
    try:
        req = urllib.request.Request(url, method='HEAD', headers={'User-Agent': 'NurulMasjidRobot/1.7'})
        with urllib.request.urlopen(req, timeout=8) as r:
            size = int(r.headers.get('Content-Length') or 0)
            return (200 <= r.status < 400), r.status, size
    except Exception:
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'NurulMasjidRobot/1.7', 'Range': 'bytes=0-1024'})
            with urllib.request.urlopen(req, timeout=8) as r:
                return (200 <= r.status < 400), r.status, 0
        except Exception as e:
            code = getattr(e, 'code', 0)
            if code in (404, 410):
                return False, code, 0
            return True, 'ragu', 0

def adalah_jadwal_malam(rut):
    j = (rut.get('jangkarWaktu') or '').lower()
    if j in ('isya', 'subuh', 'imsak'):
        return True
    jm = (rut.get('jamManual') or '').strip()
    if len(jm) >= 4 and ':' in jm:
        try:
            hh = int(jm.split(':')[0])
            if hh >= 19 or hh <= 4:
                return True
        except Exception:
            pass
    return False

def cadangan_offline_aman(rut):
    nama = (rut.get('nama') or '').lower()
    if 'tahajud' in nama or 'sahur' in nama:
        return {'judul': 'Panggilan Tahajud Cadangan (Offline)', 'tipe': 'asset', 'path': 'audio/tahajud.mp3', 'aset': 'audio/tahajud.mp3', 'wajibOffline': True}
    if 'dhuha' in nama:
        return {'judul': 'Audio Dhuha Cadangan (Offline)', 'tipe': 'asset', 'path': 'audio/dhuha.ogg', 'aset': 'audio/dhuha.ogg', 'wajibOffline': True}
    return {'judul': 'Tarhim Mahmud Al-Hussary Cadangan (Offline)', 'tipe': 'asset', 'path': 'audio/Tarhim Mahmud Al Hussary.ogg', 'aset': 'audio/Tarhim Mahmud Al Hussary.ogg', 'wajibOffline': True}

ASET_DETIK = {'audio/Arhamarrohimin Tarhim.ogg': 597, 'audio/Tarhim Mahmud Al Hussary.ogg': 367, 'audio/tahajud.mp3': 48, 'audio/dhuha.ogg': 42}

def ambil(url, rentang):
    req = urllib.request.Request(url, headers={'User-Agent': 'NurulMasjidRobot/1.8', 'Range': 'bytes=' + rentang})
    with urllib.request.urlopen(req, timeout=15) as r:
        cr = r.headers.get('Content-Range') or ''
        total = int(cr.split('/')[-1]) if cr.split('/')[-1].isdigit() else int(r.headers.get('Content-Length') or 0)
        return r.read(262144), total

def durasi_url(url, baca=ambil):
    """Detik audio MP3 atau OGG Vorbis dari potongan byte; None bila tak terbaca."""
    try:
        d, total = baca(url, '0-65535')
        if d[:4] == b'OggS':
            i = d.find(b'\x01vorbis')
            rate = int.from_bytes(d[i+12:i+16], 'little') if i >= 0 else 0
            ekor, _ = baca(url, '-65536')
            j = ekor.rfind(b'OggS')
            return int.from_bytes(ekor[j+6:j+14], 'little') / rate if rate and j >= 0 else None
        awal = 0
        if d[:3] == b'ID3':
            awal = 10 + (d[6] << 21 | d[7] << 14 | d[8] << 7 | d[9])
            if awal > len(d) - 4096:
                d, _ = baca(url, f'{awal}-{awal + 65535}')
            else:
                d = d[awal:]
        for i in range(len(d) - 4):
            if d[i] != 0xFF or (d[i+1] & 0xE6) != 0xE2:
                continue
            ver, br, sr = (d[i+1] >> 3) & 3, d[i+2] >> 4, (d[i+2] >> 2) & 3
            if ver == 1 or br in (0, 15) or sr == 3:
                continue
            v1 = ver == 3
            kbps = ([0,32,40,48,56,64,80,96,112,128,160,192,224,256,320] if v1 else [0,8,16,24,32,40,48,56,64,80,96,112,128,144,160])[br]
            rate = [44100, 48000, 32000][sr] // (1 if v1 else 2 if ver == 2 else 4)
            x = d[i:i+200]
            k = max(x.find(b'Xing'), x.find(b'Info'))
            if k >= 0 and x[k+7] & 1:
                return int.from_bytes(x[k+8:k+12], 'big') * (1152 if v1 else 576) / rate
            return (total - awal - i) * 8 / (kbps * 1000) if total else None
    except Exception:
        return None
    return None

def durasi_item(t, cache):
    kunci = t.get('url') or t.get('path') or t.get('aset') or ''
    if kunci not in cache:
        cache[kunci] = durasi_url(kunci) if kunci.startswith('http') else ASET_DETIK.get(kunci)
    if cache[kunci]:
        t['durasiDetik'] = round(cache[kunci])
    return t.get('durasiDetik')

def menit(teks):
    h, m = str(teks).split(':')[:2]
    return int(h) * 60 + int(m)

def jadwal_kemenag(id_kota, now):
    if not id_kota:
        raise ValueError('ID kota belum diatur')
    url = f'https://api.myquran.com/v2/sholat/jadwal/{id_kota}/{now.year}/{now.month:02d}/{now.day:02d}'
    with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'NurulMasjidRobot/1.8'}), timeout=20) as r:
        j = json.load(r)['data']['jadwal']
    return {k: menit(j[k]) for k in ('imsak', 'subuh', 'terbit', 'dhuha', 'dzuhur', 'ashar', 'maghrib', 'isya')}

def profil_dari(katalog):
    meta = katalog.get('_sinkronAdminV99') or {}
    semua = [('UMUM', meta.get('jadwalRutinan') or [])]
    for k, o in (meta.get('profilKhusus') or {}).items():
        semua.append((k, o.get('jadwalRutinan') or []))
    return semua

def simulasi(katalog, waktu, now, cache):
    """Daftar masalah hari ini (menit 00:00 sampai 23:59) untuk semua profil."""
    masalah, ids = [], {}
    hari, iso = (now.weekday() + 1) % 7, now.strftime('%Y-%m-%d')
    for profil, daftar in profil_dari(katalog):
        sesi = []
        for r in daftar:
            nama = r.get('nama', 'tanpa nama')
            if r.get('id'):
                if ids.setdefault(r['id'], profil) != profil:
                    masalah.append(f"ID jadwal ganda {r['id']} pada {ids[r['id']]} dan {profil}")
            if not r.get('aktif', True) or hari not in r.get('hari', range(7)):
                continue
            if r.get('sekaliJalan') and r.get('tanggalKhusus') != iso:
                continue
            try:
                if r.get('modeWaktu') == 'jam':
                    mulai = menit(r['jam']) * 60
                else:
                    arah = 1 if r.get('arah') == 'sesudah' else -1
                    mulai = (waktu[r['jangkarWaktu']] + arah * int(r.get('offsetMenit', 0))) * 60
            except (KeyError, ValueError):
                masalah.append(f'{profil}: waktu jadwal {nama} cacat')
                continue
            lama = [durasi_item(t, cache) for t in r.get('rantaiAudio') or []]
            batas = int(r.get('batasDurasiMenit') or 0) * 60
            if not lama or None in lama:
                masalah.append(f'{profil}: durasi {nama} belum terukur')
                total = batas or 60
            else:
                total = sum(lama)
                if batas and total > batas:
                    masalah.append(f'{profil}: {nama} terpotong batas durasi')
                    total = batas
            selesai = mulai + total
            for w in ('subuh', 'dzuhur', 'ashar', 'maghrib', 'isya'):
                adzan = waktu[w] * 60
                if mulai < adzan and selesai > adzan - 120:
                    masalah.append(f'{profil}: {nama} terlalu dekat atau menabrak adzan {w}')
            for m2, s2, n2 in sesi:
                if mulai < s2 and m2 < selesai:
                    masalah.append(f'{profil}: {nama} bertabrakan dengan {n2}')
            sesi.append((mulai, selesai, nama))
    return masalah

def boleh_simpan(sebelum, sesudah):
    return not [m for m in sesudah if m not in sebelum]

def id_kota(meta=None):
    if os.path.exists('kota_robot.txt'):
        with open('kota_robot.txt', encoding='utf-8') as f:
            val = f.read().strip()
            if val:
                return val
    if isinstance(meta, dict):
        val = str(meta.get('idKotaKemenag') or '').strip()
        if val:
            return val
    return ''

def narasi(disimpan, masalah, now):
    awal = f'Laporan robot takmir pukul {now.hour} lewat {now.minute} menit. '
    awal += 'Perbaikan sudah disimpan. ' if disimpan else 'Tidak ada perubahan yang disimpan. '
    if not masalah:
        return awal + 'Simulasi hari ini tidak menemukan masalah.'
    return awal + f'Ada {len(masalah)} hal yang perlu diperiksa. Yang pertama, {masalah[0]}.'

def hijriah(t):
    a = (14 - t.month) // 12
    y, m = t.year + 4800 - a, t.month + 12 * a - 3
    jd = t.day + (153 * m + 2) // 5 + 365 * y + y // 4 - y // 100 + y // 400 - 32045
    l = jd - 1948440 + 10632
    n = (l - 1) // 10631
    l = l - 10631 * n + 354
    j = ((10985 - l) // 5316) * ((50 * l) // 17719) + (l // 5670) * ((43 * l) // 15238)
    l = l - ((30 - j) // 15) * ((17719 * j) // 50) - (j // 16) * ((15238 * j) // 43) + 29
    bulan = (24 * l) // 709
    return 30 * n + j - 30, bulan, l - (709 * bulan) // 24

def jenis_puasa(bulan, tgl, weekday):
    if bulan == 9 or (bulan == 10 and tgl == 1) or (bulan == 12 and 10 <= tgl <= 13):
        return None
    khusus = {(1, 10): 'Asyura', (7, 27): '27 Rajab', (8, 15): 'Nisfu Syaban', (12, 9): 'Arafah'}
    if (bulan, tgl) in khusus:
        return khusus[(bulan, tgl)]
    if 13 <= tgl <= 15:
        return 'Ayyamul Bidh'
    return {0: 'Senin', 3: 'Kamis'}.get(weekday)

def pasang_sahur(katalog, waktu, now, cache, log):
    meta = katalog.get('_sinkronAdminV99') or {}
    besok = now + datetime.timedelta(days=1)
    iso = besok.strftime('%Y-%m-%d')
    koreksi = max(-2, min(2, int(meta.get('koreksiHijriah') or 0)))
    _, bulan, tgl = hijriah(besok + datetime.timedelta(days=koreksi))
    jenis = jenis_puasa(bulan, tgl, besok.weekday())
    wadah = [('UMUM', meta)] + list((meta.get('profilKhusus') or {}).items())
    for kode, obj in wadah:
        if obj.get('autoSahurSunnah') is not True:
            continue
        lama = obj.get('jadwalRutinan') or []
        daftar = [r for r in lama if not (str(r.get('id', '')).startswith('robot_sahur_') and (r.get('tanggalKhusus', '') < now.strftime('%Y-%m-%d') or (r.get('tanggalKhusus') == iso and not jenis)))]
        obj['jadwalRutinan'] = daftar
        ident = f'robot_sahur_{kode}_{iso}'
        if now.hour < 15 or not jenis or any(r.get('id') == ident for r in daftar):
            continue
        rng = [{'tipe': 'asset', 'path': a, 'aset': a, 'judul': j} for a, j in (('audio/tahajud.mp3', 'Panggilan Sahur'), ('audio/Arhamarrohimin Tarhim.ogg', 'Tarhim Arhamarrohimin'))]
        sebelum = simulasi(katalog, waktu, besok, cache)
        daftar.append({'id': ident, 'nama': f'Bangun Sahur {jenis} ({iso})', 'judul': f'Bangun Sahur {jenis} ({iso})', 'aktif': True, 'modeWaktu': 'jam', 'jam': '03:00', 'hari': [0,1,2,3,4,5,6], 'sekaliJalan': True, 'tanggalKhusus': iso, 'batasDurasiMenit': 20, 'rantaiAudio': rng, 'rangkaian': [dict(item) for item in rng]})
        if boleh_simpan(sebelum, simulasi(katalog, waktu, besok, cache)):
            log.append(f'Pasang Bangun Sahur {jenis} {iso} di {kode}')
        else:
            daftar.pop()
            log.append(f'Sahur {iso} di {kode} tidak dipasang karena bentrok')

SURAT_ROTASI = [36, 55, 56, 67, 75, 78, 32]
KOLEKSI_MUAMMAR = 'muammar_murottal_full'

def ambil_metadata():
    req = urllib.request.Request('https://archive.org/metadata/' + KOLEKSI_MUAMMAR, headers={'User-Agent': 'NurulMasjidRobot/1.8'})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)

def cocokkan_muammar(data):
    hasil = {}
    for f in data.get('files') or []:
        nama = f.get('name', '')
        m = re.match(r'MuammarZA_Murottal_(\d{3})_.*\.mp3$', nama, re.I)
        if m and int(m.group(1)) in SURAT_ROTASI:
            hasil[int(m.group(1))] = 'https://archive.org/download/' + KOLEKSI_MUAMMAR + '/' + urllib.parse.quote(nama)
    return hasil

def url_qari(qari, surat, cache):
    if qari == 'mishary':
        return f'https://download.quranicaudio.com/quran/mishaari_raashid_al_3afaasee/{surat:03d}.mp3'
    if 'muammar' not in cache:
        try:
            cache['muammar'] = cocokkan_muammar(ambil_metadata())
        except Exception:
            cache['muammar'] = {}
    return cache['muammar'].get(surat)

def rotasi_lima_waktu(katalog, waktu, now, cache, log):
    meta = katalog.get('_sinkronAdminV99') or {}
    for kode, obj in [('UMUM', meta)] + list((meta.get('profilKhusus') or {}).items()):
        if obj.get('autoKelolaRobot') is not True:
            continue
        daftar = obj.setdefault('jadwalRutinan', [])
        qari = 'mishary' if obj.get('qariRotasi') == 'mishary' else 'muammar'
        kontrol = obj.get('kontrolPusat') or meta.get('kontrolPusat') or {}
        marbot = 0 if kontrol.get('s_marbot') == 'mati' else int(kontrol.get('menitLaporan5Waktu', 15))
        for i, w in enumerate(('subuh', 'dzuhur', 'ashar', 'maghrib', 'isya')):
            ident = f'robot_rot_{kode}_{w}'
            lawas = lambda r: w == 'subuh' and str(r.get('id', '')).startswith('robot_subuh_')
            if any(r.get('id') != ident and not lawas(r) and r.get('aktif', True) and r.get('jangkarWaktu') == w and r.get('arah') == 'sebelum' and r.get('modeWaktu') == 'relatif' for r in daftar):
                daftar[:] = [r for r in daftar if r.get('id') != ident and not lawas(r)]
                continue
            surat = SURAT_ROTASI[(now.toordinal() + i) % len(SURAT_ROTASI)]
            item = {'tipe': 'url', 'url': url_qari(qari, surat, cache), 'judul': f'Murottal Surat {surat} ({qari})', 'wajibOffline': True}
            detik = durasi_item(item, cache) if item['url'] else None
            if not detik:
                log.append(f'{kode} {w}: audio tidak terukur, jadwal lama dipertahankan')
                continue
            panjang = int(detik // 60) + 1
            jeda = marbot + 1 if marbot else 2
            nama = f'Rotasi {w.title()}'
            baru = {'id': ident, 'nama': nama, 'judul': nama, 'aktif': True, 'modeWaktu': 'relatif', 'jangkarWaktu': w, 'arah': 'sebelum', 'offsetMenit': panjang + jeda, 'batasDurasiMenit': panjang, 'hari': [0,1,2,3,4,5,6], 'rantaiAudio': [item], 'rangkaian': [dict(item)]}
            sebelum = simulasi(katalog, waktu, now, cache)
            cadangan = list(daftar)
            daftar[:] = [r for r in daftar if not lawas(r)]
            posisi = next((n for n, r in enumerate(daftar) if r.get('id') == ident), None)
            if posisi is None:
                daftar.append(baru)
            else:
                baru['aktif'] = daftar[posisi].get('aktif', True)
                if daftar[posisi] == baru:
                    continue
                daftar[posisi] = baru
            if boleh_simpan(sebelum, simulasi(katalog, waktu, now, cache)):
                log.append(f'Rotasi {w} di {kode}: surat {surat}')
            else:
                daftar[:] = cadangan
                log.append(f'Rotasi {w} di {kode} dibatalkan karena bentrok')

def main():
    now_wib = datetime.datetime.now(WIB)
    hari_ini_iso = now_wib.strftime('%Y-%m-%d')
    if not os.path.exists(KATALOG_FILE):
        print('Katalog tidak ditemukan')
        return

    with open(KATALOG_FILE, 'r', encoding='utf-8') as f:
        katalog = json.load(f)

    asli = json.loads(json.dumps(katalog))
    meta = katalog.get('_sinkronAdminV99') or {}
    semua_daftar_rut = [('UMUM', meta.get('jadwalRutinan') or [])]
    profil_khusus = meta.get('profilKhusus') or {}
    for kode, obj in profil_khusus.items():
        if isinstance(obj, dict):
            semua_daftar_rut.append((kode, obj.get('jadwalRutinan') or []))

    # Kumpulkan semua URL unik untuk dicek paralel
    urls_unik = set()
    for _, daftar in semua_daftar_rut:
        for r in daftar:
            for t in (r.get('rantaiAudio') or r.get('rangkaian') or []):
                u = (t.get('url') or '').strip()
                if u.startswith('http'):
                    urls_unik.add(u)

    hasil_cek = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        fut = {ex.submit(cek_url, u): u for u in urls_unik}
        for f in concurrent.futures.as_completed(fut):
            hasil_cek[fut[f]] = f.result()

    diubah = False
    tautan_mati_diganti = 0
    rangkaian_kosong_diisi = 0
    malam_dikunci_offline = 0
    kedaluwarsa_dibersihkan = 0
    total_byte_wajib_offline = 0
    log_aksi = []

    cache, sebelum, sesudah, disimpan, ditahan = {}, [], [], False, 0
    waktu, galat = None, None
    try:
        waktu = jadwal_kemenag(id_kota(meta), now_wib)
    except Exception as e:
        galat = e

    for kode_profil, daftar in semua_daftar_rut:
        izin = meta if kode_profil == 'UMUM' else profil_khusus.get(kode_profil) or {}
        if waktu is None or izin.get('autoKelolaRobot') is not True:
            continue
        daftar_baru = []
        for r in daftar:
            # 1. Bersihkan jadwal sekali jalan yang tanggalnya sudah lewat
            tgl_khusus = (r.get('tanggalKhusus') or '').strip()
            if r.get('sekaliJalan') and len(tgl_khusus) == 10 and tgl_khusus < hari_ini_iso:
                kedaluwarsa_dibersihkan += 1
                diubah = True
                log_aksi.append(f'Bersihkan jadwal lewat: {r.get("nama")} ({tgl_khusus}) di {kode_profil}')
                continue

            # Tiap jadwal diuji sendiri agar satu masalah tidak membatalkan yang lain
            salinan = json.loads(json.dumps(r))
            awal = (tautan_mati_diganti, rangkaian_kosong_diisi, malam_dikunci_offline, total_byte_wajib_offline, len(log_aksi))
            masalah_awal = simulasi(katalog, waktu, now_wib, cache)

            rng = r.get('rantaiAudio') or r.get('rangkaian') or []
            # 2. Isi rangkaian kosong agar tidak bisu
            if len(rng) == 0:
                rng.append(cadangan_offline_aman(r))
                r['rangkaian'] = rng
                rangkaian_kosong_diisi += 1
                diubah = True
                log_aksi.append(f'Isi rangkaian kosong: {r.get("nama")} di {kode_profil}')

            # 3. Auto-Heal tautan mati + kunci wajibOffline malam
            malam = adalah_jadwal_malam(r)
            for idx, t in enumerate(rng):
                u = (t.get('url') or '').strip()
                if u.startswith('http'):
                    ok, status, sz = hasil_cek.get(u, (True, 200, 0))
                    if not ok:
                        rng[idx] = cadangan_offline_aman(r)
                        tautan_mati_diganti += 1
                        diubah = True
                        log_aksi.append(f'Ganti tautan mati ({status}) di {r.get("nama")} ({kode_profil}) ke cadangan offline')
                    else:
                        if malam and not t.get('wajibOffline', False):
                            t['wajibOffline'] = True
                            malam_dikunci_offline += 1
                            diubah = True
                        if t.get('wajibOffline', False):
                            total_byte_wajib_offline += (sz if sz > 0 else 2_000_000)
            r['rantaiAudio'] = rng
            r['rangkaian'] = [dict(item) for item in rng]
            if not boleh_simpan(masalah_awal, simulasi(katalog, waktu, now_wib, cache)):
                r.clear()
                r.update(salinan)
                tautan_mati_diganti, rangkaian_kosong_diisi, malam_dikunci_offline, total_byte_wajib_offline = awal[:4]
                del log_aksi[awal[4]:]
                log_aksi.append(f'Ditahan: perbaikan {r.get("nama")} di {kode_profil} menimbulkan bentrok')
                ditahan += 1
            daftar_baru.append(r)
        daftar[:] = daftar_baru
        daftar_baru = daftar
        if kode_profil == 'UMUM':
            meta['jadwalRutinan'] = daftar_baru
        else:
            profil_khusus[kode_profil]['jadwalRutinan'] = daftar_baru

    try:
        katalog['_sinkronAdminV99'] = meta
        if waktu is None:
            raise galat
        rotasi_lima_waktu(katalog, waktu, now_wib, cache, log_aksi)
        pasang_sahur(katalog, waktu, now_wib, cache, log_aksi)
        sebelum = simulasi(asli, waktu, now_wib, cache)
        sesudah = simulasi(katalog, waktu, now_wib, cache)
        if katalog != asli and boleh_simpan(sebelum, sesudah):
            with open(KATALOG_FILE, 'w', encoding='utf-8') as f:
                json.dump(katalog, f, ensure_ascii=False, indent=2)
            disimpan = True
    except Exception as e:
        sesudah = [f'Simulasi gagal, perubahan dibatalkan: {e}. Periksa file kota_robot.txt.']

    estimasi_mb = round(total_byte_wajib_offline / (1024 * 1024), 1)
    profil_html_sehat = os.path.exists(PROFIL_HTML) and os.path.getsize(PROFIL_HTML) > 200
    kuota_aman = estimasi_mb <= BATAS_KUOTA_MB

    ada_rencana_ubah = (
        tautan_mati_diganti > 0 or rangkaian_kosong_diisi > 0
        or malam_dikunci_offline > 0 or kedaluwarsa_dibersihkan > 0
    )
    if waktu is None:
        status_singkat = 'Perubahan dibatalkan: simulasi gagal, tidak ada yang disimpan. Periksa kota_robot.txt.'
    elif not disimpan and (ada_rencana_ubah or katalog != asli or any(m.startswith('Simulasi gagal') for m in sesudah)):
        status_singkat = (
            f'Perubahan dibatalkan (tidak disimpan karena simulasi gagal/bentrok): '
            f'{tautan_mati_diganti} rencana ganti tautan mati, {rangkaian_kosong_diisi} jadwal kosong, '
            f'{malam_dikunci_offline} jadwal malam belum diterapkan.'
        )
        log_aksi = ['BATAL: ' + a for a in log_aksi]
    elif tautan_mati_diganti == 0 and rangkaian_kosong_diisi == 0 and kuota_aman:
        status_singkat = f'Semua sehat ({len(urls_unik)} tautan dicek, kuota offline {estimasi_mb} MB aman, {kedaluwarsa_dibersihkan if disimpan else 0} jadwal lewat dibersihkan).'
    else:
        status_singkat = (
            f'Auto-Heal berjalan: {tautan_mati_diganti} tautan mati diganti offline, '
            f'{rangkaian_kosong_diisi} jadwal kosong diisi, {malam_dikunci_offline} jadwal malam dikunci offline, '
            f'kuota offline {estimasi_mb} MB.'
        )

    if ditahan:
        status_singkat += f' {ditahan} perbaikan ditahan karena bentrok, periksa catatan_aksi.'

    laporan = {
        'status_singkat': status_singkat,
        'waktu_patroli_wib': now_wib.strftime('%Y-%m-%d %H:%M WIB'),
        'total_tautan_dicek': len(urls_unik),
        'tautan_mati_diganti_offline': tautan_mati_diganti if disimpan else 0,
        'rangkaian_kosong_diperbaiki': rangkaian_kosong_diisi if disimpan else 0,
        'jadwal_malam_dikunci_offline': malam_dikunci_offline if disimpan else 0,
        'jadwal_sekali_jalan_kedaluwarsa_dihapus': kedaluwarsa_dibersihkan if disimpan else 0,
        'estimasi_kuota_wajib_offline_mb': estimasi_mb,
        'kuota_aman': kuota_aman,
        'profil_html_sehat': profil_html_sehat,
        'catatan_aksi': log_aksi[:30],
        'perubahan_disimpan': disimpan,
        'masalah_simulasi': sesudah[:40],
        'narasi_suara_harian': narasi(disimpan, sesudah, now_wib)
    }
    with open(LAPORAN_FILE, 'w', encoding='utf-8') as f:
        json.dump(laporan, f, ensure_ascii=False, indent=2)
    print(status_singkat)

if __name__ == '__main__':
    main()
