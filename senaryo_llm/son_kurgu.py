"""Son kurgu: renk, altyazı, isim baloncukları ve ses miksi.

kurgu.py klipleri sıraya dizer (altyazı gömmeden); bu adım bitmiş bölümü çıkarır:
  1. Renk   : bible stilinden genel görünüm (sıcak/soğuk, doygunluk, kontrast) + sahnenin saatine göre ayar
              (gece daha karanlık ve soğuk, şafak/akşam daha sıcak). Her sahne kendi zaman aralığında.
  2. Altyazı: kurgu.py'nin .srt'si (diyalog + dış ses).
  3. İsim baloncuğu: karakterin dizideki ilk görünüşünde (isim_baloncuklari.json) üst köşede 2,5 sn, yumuşak giriş/çıkış.
  4. Ses miksi: klip sesi (ortam + kaba diyalog) taban; müzik girişleri yoğunluğa göre seviyelenir, fade'lenir ve klip
     sesi altında sidechain ile kısılır (ducking); SFX'ler zamanına yerleşir; sonuç -14 LUFS / -1 dBTP (Reels/TikTok).

    python son_kurgu.py b01/bolum01.mp4 --rapor b01/bolum01_kurgu.json --shots b01/bolum_kurgu_shots.json \
        --bible bible.json --baloncuk b01/isim_baloncuklari.json \
        --muzik b01/muzik_plani.json --ses b01/ses --cikti b01/bolum01_son.mp4
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HEDEF_LUFS, HEDEF_TP = -14, -1.0
BALONCUK_SURE = 2.5


# ---------------------------------------------------------------- renk

def genel_gorunum(bible: dict) -> dict:
    """Bible stil metninden kaba görünüm: sıcak/soğuk, doygunluk, kontrast."""
    s = (bible.get("style") or "").lower()
    g = {"sicaklik": 0.0, "doygunluk": 1.0, "kontrast": 1.03, "gama": 1.0}
    if any(k in s for k in ("warm", "honey", "golden", "amber")):
        g["sicaklik"] += 0.04
    if any(k in s for k in ("cold", "blue", "steel", "cool")):
        g["sicaklik"] -= 0.03
    if any(k in s for k in ("muted", "desaturat", "faded", "restrained", "earthy")):
        g["doygunluk"] = 0.88
    if any(k in s for k in ("high contrast", "chiaroscuro", "noir")):
        g["kontrast"] = 1.1
    return g


ZAMAN_AYARI = {  # sahnenin saati -> (sıcaklık farkı, parlaklık, doygunluk çarpanı)
    "safak": (0.03, -0.01, 0.95), "sabah": (0.02, 0.0, 1.0), "gunduz": (0.0, 0.0, 1.0), "gun": (0.0, 0.0, 1.0),
    "oglen": (-0.01, 0.01, 1.0), "aksam": (0.05, -0.02, 0.95), "gece": (-0.05, -0.06, 0.8),
}


def renk_filtresi(bible: dict, sahne_araliklari: list[tuple[float, float, str]]) -> str:
    g = genel_gorunum(bible)
    parcalar = []
    for bas, son, zaman in sahne_araliklari:
        dt, parlak, doy = ZAMAN_AYARI.get(zaman, (0.0, 0.0, 1.0))
        sic = g["sicaklik"] + dt
        en = f"enable='between(t,{bas:.3f},{son:.3f})'"
        parcalar.append(f"eq=contrast={g['kontrast']:.3f}:brightness={parlak:.3f}:saturation={g['doygunluk'] * doy:.3f}:"
                        f"gamma={g['gama']:.3f}:{en}")
        if abs(sic) > 0.001:
            # sıcak: kırmızı orta tonlar +, mavi -; soğuk tersi
            parcalar.append(f"colorbalance=rm={sic:.3f}:bm={-sic:.3f}:rs={sic / 2:.3f}:bs={-sic / 2:.3f}:{en}")
    return ",".join(parcalar)


def sahne_zamanlari(klasor: Path) -> dict[str, str]:
    """Bölüm klasöründeki sahne_SXX.json'lardan sahne -> saat (safak, gece...)."""
    return {json.loads(p.read_text(encoding="utf-8"))["sahne_id"]:
            json.loads(p.read_text(encoding="utf-8"))["baslik_satiri"].get("zaman", "gunduz")
            for p in sorted(klasor.glob("sahne_S*.json"))}


def sahne_araliklari(rapor: dict, zamanlar: dict[str, str] | None) -> list[tuple[float, float, str]]:
    zamanlar = zamanlar or {}
    araliklar = []
    for s in rapor["shots"]:
        sahne = s.get("scene")
        if araliklar and araliklar[-1][2] == sahne:
            araliklar[-1][1] = s["son_s"]
        else:
            araliklar.append([s["bas_s"], s["son_s"], sahne])
    return [(b, e, zamanlar.get(sahne, "gunduz")) for b, e, sahne in araliklar]


# ---------------------------------------------------------------- isim baloncuğu

def _kacis(metin: str) -> str:
    return metin.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\u2019").replace("%", "\\%")


def baloncuk_plani(baloncuklar: list[dict], rapor: dict, shots: list[dict] | None) -> list[dict]:
    """Baloncuğu, karakterin kurguda gerçekten öne çıktığı ilk plana taşır.

    Shot listesindeki ilk anılış yetmez: çok karakterli bir planda video modeli çoğu zaman yalnızca birini çizer
    (Kaşağı v4: "Hasan" etiketi yalnız Anlatıcı'nın göründüğü plana düştü). Öncelik: karakterin konuştuğu ilk plan,
    sonra tek başına olduğu ya da ilk sırada anıldığı ilk plan; ilk üç görünüşte bulunamazsa ilk görünüş.
    """
    if not shots:
        return baloncuklar
    kurguda = {s["shot"] for s in rapor["shots"]}
    sirali = [s for s in shots if s["shot"] in kurguda]
    sonuc = []
    for b in baloncuklar:
        kid = b.get("karakter_id")
        gorunus = [s for s in sirali if kid in s.get("characters", []) and s["shot"] >= b.get("shot", 0)][:3]
        sec = next((s for s in gorunus if (s.get("dialogue") or {}).get("speaker") == kid), None) or \
            next((s for s in gorunus if s.get("characters", [None])[0] == kid or len(s.get("characters", [])) == 1), None)
        sonuc.append(dict(b, shot=sec["shot"]) if sec else b)
    return sonuc


def baloncuk_filtresi(baloncuklar: list[dict], rapor: dict, shots: list[dict] | None = None) -> tuple[str, list[dict]]:
    """Karakterin öne çıktığı plan (baloncuk_plani) kurguda varsa, o planın başından 0.3 sn sonra isim baloncuğu."""
    zaman = {s["shot"]: s["bas_s"] for s in rapor["shots"]}
    bitis = {s["shot"]: s["son_s"] for s in rapor["shots"]}
    parcalar, yerlesen = [], []
    for b in sorted(baloncuk_plani(baloncuklar, rapor, shots), key=lambda x: (x.get("shot", 0), x.get("ad", ""))):
        if b.get("shot") not in zaman:
            continue
        t0 = zaman[b["shot"]] + 0.3 + 0.4 * sum(1 for y in yerlesen if y["shot"] == b["shot"])
        # Baloncuk kendi planında kalır: sonraki plana taşarsa adı yanlış kişiye bağlanır (Kaşağı v4: "Tosun")
        t1 = max(t0 + 1.0, min(t0 + BALONCUK_SURE, bitis[b["shot"]] - 0.05))
        alfa = f"if(lt(t,{t0 + 0.3:.2f}),(t-{t0:.2f})/0.3,if(gt(t,{t1 - 0.3:.2f}),({t1:.2f}-t)/0.3,1))"
        satir = sum(1 for y in yerlesen if abs(y["t0"] - t0) < BALONCUK_SURE)  # aynı anda ikinci isim alta
        parcalar.append(
            f"drawtext=fontfile=font.ttf:text='{_kacis(b['ad'])}':fontsize=40:fontcolor=white:"
            f"box=1:boxcolor=black@0.55:boxborderw=18:x=48:y=h*0.10+{satir * 90}:"
            f"alpha='{alfa}':enable='between(t,{t0:.2f},{t1:.2f})'")
        yerlesen.append({"ad": b["ad"], "shot": b["shot"], "t0": round(t0, 2)})
    return ",".join(parcalar), yerlesen


# ---------------------------------------------------------------- ses miksi

KLIP_SESI_KONUSMADA = 0.12  # seslendirme varken klibin kendi (uydurma) konuşması bu çarpanla kısılır


def ses_filtresi(muzik: dict | None, ses_klasoru: Path | None, giris_sayisi: int,
                 konusma: list[dict] | None = None, klip_sesi: float = 1.0) -> tuple[list[str], str, list[str]]:
    """(-i ile eklenecek dosyalar, filter_complex ses kısmı, uyarılar). Giriş 0: video (klip sesi).
    konusma: seslendirme.uret()["konusma"] (dosya, bas_s, son_s); ses_klasoru içinde aranır."""
    girisler, zincir, uyarilar = [], [], []
    konusma_etiketleri, pencereler = [], []
    for k in konusma or []:
        dosya = ses_klasoru / k["dosya"] if ses_klasoru else None
        if not dosya or not dosya.exists():
            uyarilar.append(f"seslendirme {k['id']} dosyası yok, atlandı")
            continue
        i = giris_sayisi + len(girisler)
        girisler.append(str(dosya))
        zincir.append(f"[{i}:a]aformat=sample_rates=48000:channel_layouts=stereo,adelay={int(k['bas_s'] * 1000)}:all=1[k{len(konusma_etiketleri)}]")
        konusma_etiketleri.append(f"[k{len(konusma_etiketleri)}]")
        pencereler.append(f"between(t,{k['bas_s'] - 0.05:.3f},{k['son_s'] + 0.05:.3f})")
    muzik_etiketleri, sfx_etiketleri = [], []
    if muzik and ses_klasoru:
        sessiz = muzik.get("sessiz_bolgeler", [])
        for m in muzik.get("muzik", []):
            dosya = ses_klasoru / f"{m['id']}.flac"
            if not dosya.exists():
                uyarilar.append(f"müzik {m['id']} dosyası yok, atlandı")
                continue
            i = giris_sayisi + len(girisler)
            girisler.append(str(dosya))
            sure = m["son_s"] - m["bas_s"]
            seviye = 0.15 + 0.55 * float(m["yogunluk"])  # 0.4 yoğunluk ≈ -12 dB
            sus = "".join(f"*not(between(t+{m['bas_s']:.3f},{x['bas_s']:.3f},{x['son_s']:.3f}))" for x in sessiz)
            zincir.append(f"[{i}:a]atrim=0:{sure:.3f},asetpts=PTS-STARTPTS,aformat=sample_rates=48000:channel_layouts=stereo,"
                          f"afade=t=in:d={float(m.get('giris_s', 1)):.2f},"
                          f"afade=t=out:st={max(0.0, sure - float(m.get('cikis_s', 1))):.2f}:d={float(m.get('cikis_s', 1)):.2f},"
                          f"volume='{seviye:.3f}{sus}':eval=frame,adelay={int(m['bas_s'] * 1000)}:all=1[m{len(muzik_etiketleri)}]")
            muzik_etiketleri.append(f"[m{len(muzik_etiketleri)}]")
        for s in muzik.get("sfx", []):
            dosya = ses_klasoru / f"{s['id']}.flac"
            if not dosya.exists():
                uyarilar.append(f"sfx {s['id']} dosyası yok, atlandı")
                continue
            i = giris_sayisi + len(girisler)
            girisler.append(str(dosya))
            zincir.append(f"[{i}:a]atrim=0:{s['sure_s']:.3f},asetpts=PTS-STARTPTS,aformat=sample_rates=48000:channel_layouts=stereo,"
                          f"afade=t=out:st={max(0.0, s['sure_s'] - 0.15):.3f}:d=0.15,"
                          f"volume={float(s.get('seviye_db', -6)):.1f}dB,adelay={int(s['bas_s'] * 1000)}:all=1[s{len(sfx_etiketleri)}]")
            sfx_etiketleri.append(f"[s{len(sfx_etiketleri)}]")
    klip = "[0:a]aformat=sample_rates=48000:channel_layouts=stereo"
    if klip_sesi < 0.999:  # LTX klip sesinde uydurma konuşma üretiyor (Kaşağı v3: "tamamen farklı şeyler diyor"); ortam sesi SFX'ten gelir
        klip += f",volume={klip_sesi:.3f}"
    elif pencereler:  # klibin kendi konuşması seslendirme sırasında kısılır
        klip += f",volume='1-{1 - KLIP_SESI_KONUSMADA:.2f}*min(1,{'+'.join(pencereler)})':eval=frame"
    zincir.append(f"{klip},asplit=2[taban][yan]")
    son = ["[taban]"]
    anahtar = "[yan]"
    if konusma_etiketleri:
        zincir.append(f"{''.join(konusma_etiketleri)}amix=inputs={len(konusma_etiketleri)}:normalize=0:duration=longest,"
                      f"volume=1.6,asplit=2[vbus][vkey]")
        zincir.append("[yan][vkey]amix=inputs=2:normalize=0:duration=first[anahtar]")
        anahtar = "[anahtar]"
        son.append("[vbus]")
    if muzik_etiketleri:
        zincir.append(f"{''.join(muzik_etiketleri)}amix=inputs={len(muzik_etiketleri)}:normalize=0:duration=longest[mbus]")
        # Müzik, klip sesi ve konuşma varken 6:1 kısılır
        zincir.append(f"[mbus]{anahtar}sidechaincompress=threshold=0.04:ratio=6:attack=20:release=400[mduck]")
        son.append("[mduck]")
    else:
        zincir.append(f"{anahtar}anullsink")
    son += sfx_etiketleri
    zincir.append(f"{''.join(son)}amix=inputs={len(son)}:normalize=0:duration=first,"
                  f"loudnorm=I={HEDEF_LUFS}:TP={HEDEF_TP}:LRA=11,aresample=48000[aout]")
    return girisler, ";".join(zincir), uyarilar


# ---------------------------------------------------------------- ana akış

def son_kurgu(video: Path, rapor: dict, bible: dict, cikti: Path, zamanlar: dict[str, str] | None = None,
              srt: Path | None = None, baloncuklar: list[dict] | None = None, muzik: dict | None = None,
              ses_klasoru: Path | None = None, shots: list[dict] | None = None,
              konusma: list[dict] | None = None, klip_sesi: float = 1.0) -> dict:
    cikti = cikti.resolve()
    tmp = Path(tempfile.mkdtemp())
    try:
        vf = [renk_filtresi(bible, sahne_araliklari(rapor, zamanlar))]
        if srt and srt.exists():
            shutil.copy(srt, tmp / "alt.srt")
            vf.append("subtitles=alt.srt:force_style='FontName=Arial,FontSize=13,Alignment=2,MarginV=70,Outline=1,Shadow=0'")
        yerlesen = []
        if baloncuklar:
            from yollar import baloncuk_fontu

            shutil.copy(baloncuk_fontu(), tmp / "font.ttf")
            f, yerlesen = baloncuk_filtresi(baloncuklar, rapor, shots)
            if f:
                vf.append(f)
        # ffmpeg cwd=tmp çalışıyor: göreli ses yolları orada bulunmaz, mutlak yap
        girisler, af, uyarilar = ses_filtresi(muzik, ses_klasoru.resolve() if ses_klasoru else None, 1, konusma, klip_sesi)
        filtre = f"[0:v]{','.join(x for x in vf if x)}[vout];{af}"
        (tmp / "filtre.txt").write_text(filtre, encoding="utf-8")
        komut = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(video.resolve())]
        for g in girisler:
            komut += ["-i", g]
        # ffmpeg 7: -filter_complex_script yerine "-/filter_complex <dosya>"
        komut += ["-/filter_complex", "filtre.txt", "-map", "[vout]", "-map", "[aout]", "-c:v", "libx264",
                  "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(cikti)]
        r = subprocess.run(komut, cwd=tmp, capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(f"ffmpeg: {r.stderr.strip()[-800:]}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    sonuc = {"cikti": cikti.name, "baloncuklar": yerlesen, "muzik_girisi": len((muzik or {}).get("muzik", [])),
             "sfx": len((muzik or {}).get("sfx", [])), "seslendirme": len(konusma or []), "uyarilar": uyarilar,
             "renk": genel_gorunum(bible), "hedef_lufs": HEDEF_LUFS}
    cikti.with_name(cikti.stem + "_ozet.json").write_text(json.dumps(sonuc, ensure_ascii=False, indent=2), encoding="utf-8")
    # Zamanlama değişmedi: 2. jüri <video>_kurgu.json'u okuduğu için kurgu raporu son videonun adıyla da yazılır
    cikti.with_name(cikti.stem + "_kurgu.json").write_text(json.dumps(dict(rapor, cikti=cikti.name), ensure_ascii=False,
                                                                     indent=2), encoding="utf-8")
    return sonuc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Son kurgu: renk + altyazı + isim baloncuğu + ses miksi")
    ap.add_argument("video", type=Path, help="kurgu.py çıktısı (altyazısız)")
    ap.add_argument("--rapor", type=Path, required=True)
    ap.add_argument("--bible", type=Path, required=True)
    ap.add_argument("--sahneler", type=Path, help="sahne_SXX.json klasörü (sahne saati için); varsayılan videonun klasörü")
    ap.add_argument("--srt", type=Path)
    ap.add_argument("--baloncuk", type=Path)
    ap.add_argument("--muzik", type=Path)
    ap.add_argument("--ses", type=Path)
    ap.add_argument("--cikti", type=Path, required=True)
    a = ap.parse_args(argv)
    oku = lambda p: json.loads(p.read_text(encoding="utf-8")) if p and p.exists() else None  # noqa: E731
    r = son_kurgu(a.video, oku(a.rapor), oku(a.bible), a.cikti, sahne_zamanlari(a.sahneler or a.video.parent), a.srt or a.video.with_suffix(".srt"),
                  oku(a.baloncuk), oku(a.muzik), a.ses)
    print(f"Hazır: {a.cikti} | {len(r['baloncuklar'])} isim baloncuğu, {r['muzik_girisi']} müzik, {r['sfx']} sfx")
    for u in r["uyarilar"]:
        print("   UYARI", u)
    return 0


if __name__ == "__main__":
    sys.exit(main())
