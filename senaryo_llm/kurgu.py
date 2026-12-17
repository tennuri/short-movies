"""Bölüm kurgusu: shot başına bir klip, eksik klip yerine storyboard karesi ya da previz render'ı.

ring-denemesi/kurgu.py kaynak videoyu yeniden kurmak içindi: bir sahne+mekân grubunu tek klipten
kesiyordu ve zamanlamayı orig_start_s'den alıyordu. Bu boru hattında her shot ayrı üretilir, bu yüzden
burada birim shot'tır ve zamanlama shot_list.birlestir()'in yazdığı start_s/end_s'dir.

Her shot için kaynak sırası:
  1. klip      : <klipler>/shot_NN_*.mp4 (en yenisi; ComfyUI SaveVideo adlandırması)
  2. kare      : <kareler>/shot_NN.png    (storyboard karesi, kare_uret.py çıktısı)
  3. previz    : <previz>/previz_<sahne>/<sahne>_<sahne_ici:02d>.png
  4. boş       : koyu gri kart
Durağan görüntüler hafif bir yakınlaşmayla (Ken Burns) oynatılır; böylece klip yokken bile
izlenebilir bir animatik çıkar.

    python kurgu.py bolum1_shots.json --previz . --cikti animatik_b1.mp4 --gom
    python kurgu.py bolum1_shots.json --klipler ltx_cikti/bolum1 --kareler kareler/bolum1 --cikti bolum1.mp4

Ayrıca <cikti>.srt (diyalog + dış ses) ve <cikti>_kurgu.json (shot -> kaynak, zaman) yazar;
2. jüri ve watcher bu raporu okur.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

W, H, FPS = 720, 1280, 24
ENC = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", str(FPS), "-video_track_timescale", "24000",
       "-c:a", "aac", "-ar", "48000", "-ac", "2"]


def ff(args: list[str], cwd: Path | None = None) -> None:
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], cwd=cwd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"ffmpeg: {r.stderr.strip()[-500:]}")


def ses_var_mi(yol: Path) -> bool:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                        "-of", "csv=p=0", str(yol)], capture_output=True, text=True)
    return bool(r.stdout.strip())


def sure(s: dict) -> float:
    if "start_s" in s and "end_s" in s:
        return round(s["end_s"] - s["start_s"], 3)
    return float(s["duration_s"])


# ---------------------------------------------------------------- kaynak bulma

def klip_suresi_s(yol: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(yol)],
                       capture_output=True, text=True)
    return float(r.stdout.strip() or 0)


# Klip planların toplamından en çok bu kat uzun oynar, fazlası kesilir (6 sn alt sınırlı tek planlık klipler bölümü şişiriyordu:
# Kaşağı v3c shot list 131 sn, klip süreleri toplamı 181 sn)
KLIP_AZAMI_ORAN = 1.1


# Klipteki gerçek kesmeler (ffmpeg sahne değişimi). LTX planlanan kesmeyi çoğu zaman yapmaz ya da başka saniyede yapar:
# Kaşağı v3 b01'de çok planlı 14 grubun 12'sinde kesme eksikti; oransal bölme, kesmesiz klibi "planlara" bölüp altyazıyı
# yanlış görüntünün üstüne koyuyordu (jüri: "aksiyon/replik bir plan geriden geliyor").
KESME_ESIGI = 0.25
KESME_YAKALAMA_SN = 1.5   # planlanan sınırın bu kadar yakınındaki gerçek kesme sınır olur
KESME_KENAR_SN = 0.4      # klibin ilk/son anındaki kesme sayılmaz


def kesimleri_bul(yol: Path, esik: float = KESME_ESIGI) -> list[float]:
    """Klipteki sert kesmelerin saniyeleri (artan)."""
    import re

    r = subprocess.run(["ffmpeg", "-nostdin", "-i", str(yol), "-vf", f"scale=160:-1,select='gt(scene,{esik})',showinfo",
                        "-f", "null", "-"], capture_output=True, text=True)
    return sorted(float(x) for x in re.findall(r"pts_time:([\d.]+)", r.stderr))


def sinirlari_oturt(planli: list[float], kesimler: list[float], yakalama: float = KESME_YAKALAMA_SN) -> tuple[list[float], int]:
    """Planlanan iç sınırları, yakınlarındaki gerçek kesmelere oturtur (sıra korunur, bir kesme bir kez kullanılır).
    Dönen: (sınırlar, oturan sayısı)."""
    cikis, kullanilan, oturan = [], -1, 0
    for i, b in enumerate(planli):
        alt = cikis[-1] if cikis else 0.0
        adaylar = [(abs(k - b), j) for j, k in enumerate(kesimler) if j > kullanilan and k > alt + 0.3
                   and abs(k - b) <= yakalama and (i + 1 >= len(planli) or k < planli[i + 1])]
        if adaylar:
            _, j = min(adaylar)
            cikis.append(kesimler[j])
            kullanilan = j
            oturan += 1
        else:
            cikis.append(max(b, alt + 0.3))
    return cikis, oturan


def multishot_uygula(shots: list[dict], klipler: Path | None, kesme_bul=kesimleri_bul) -> list[dict]:
    """klipler/multishot.json varsa grup klibi (grup_NN.mp4) kapsadığı planlara bölünür. Sınırlar klipteki gerçek
    kesmelere oturtulur; kesme yoksa planların süreleri klibin süresine ölçeklenir. Planlanandan az kesme bulunan
    grubun planları "_sikisik" işaretlenir (model birden çok planı tek plana sıkıştırmış: rapor uyarısı)."""
    kayit_yolu = klipler / "multishot.json" if klipler else None
    if not kayit_yolu or not kayit_yolu.exists():
        return shots
    kayit = json.loads(kayit_yolu.read_text(encoding="utf-8"))
    harita: dict[int, dict] = {}
    for g in kayit.get("gruplar", {}).values():
        yol = klipler / f"grup_{int(g['grup']):02d}.mp4"
        if not yol.exists():
            continue
        plan = {s["shot"]: s for s in shots}
        uyeler = [plan[n] for n in g["shots"] if n in plan]
        if not uyeler:
            continue
        toplam = sum(sure(s) for s in uyeler)
        uzunluk = min(klip_suresi_s(yol), toplam * KLIP_AZAMI_ORAN)
        oran = uzunluk / toplam if toplam else 1.0
        planli, b = [], 0.0
        for s in uyeler[:-1]:
            b += sure(s) * oran
            planli.append(b)
        oturan, sikisik = 0, False
        if planli:
            kesimler = [k for k in kesme_bul(yol) if KESME_KENAR_SN < k < uzunluk - KESME_KENAR_SN]
            planli, oturan = sinirlari_oturt(planli, kesimler)
            sikisik = len(kesimler) < len(planli)
        sinirlar = [0.0] + planli + [uzunluk]
        for i, s in enumerate(uyeler):
            harita[s["shot"]] = {"duration_s": round(sinirlar[i + 1] - sinirlar[i], 3), "klip_bas_s": round(sinirlar[i], 3),
                                 "_klip": str(yol), "_grup": int(g["grup"]), "_kesme_oturan": oturan,
                                 **({"_sikisik": True} if sikisik else {})}
    cikis = []
    for s in shots:
        s = dict(s)
        if s["shot"] in harita:
            s.pop("start_s", None)
            s.pop("end_s", None)
            s.update(harita[s["shot"]])
        cikis.append(s)
    return cikis


def sikisik_uyarilari(shots: list[dict]) -> list[str]:
    gruplar: dict[int, list[int]] = {}
    for s in shots:
        if s.get("_sikisik"):
            gruplar.setdefault(s["_grup"], []).append(s["shot"])
    return [f"grup {g}: planlar {p} tek klipte, klipte planlanandan az kesme var; model planları tek plana sıkıştırmış "
            "(yeniden üret: grubu tek planlık kliplere böl)" for g, p in sorted(gruplar.items())]


def kaynak_bul(s: dict, klipler: Path | None, kareler: Path | None, previz: Path | None) -> tuple[str, Path | None]:
    n = s["shot"]
    if s.get("_klip") and Path(s["_klip"]).exists():
        return "klip", Path(s["_klip"])
    if klipler and klipler.exists():
        adaylar = list(klipler.glob(f"shot_{n:02d}_*.mp4")) + list(klipler.glob(f"shot_{n:02d}.mp4"))
        if adaylar:
            return "klip", max(adaylar, key=lambda p: p.stat().st_mtime)
    if kareler and kareler.exists():
        for uz in (".png", ".jpg", ".webp"):
            adaylar = sorted(kareler.glob(f"shot_{n:02d}{uz}")) + sorted(kareler.glob(f"shot_{n:02d}_*{uz}"))
            if adaylar:
                return "kare", max(adaylar, key=lambda p: p.stat().st_mtime)
    if previz and s.get("scene"):
        no = s.get("sahne_ici_shot", n)
        for kok in (previz / f"previz_{s['scene']}", previz):
            p = kok / f"{s['scene']}_{no:02d}.png"
            if p.exists():
                return "previz", p
    return "bos", None


# ---------------------------------------------------------------- parça üretimi

def klip_parcasi(kaynak: Path, t: float, cikti: Path, bas: float = 0.0) -> None:
    # Klip kısa kalırsa son kare dondurulur, ses sessizlikle uzatılır (tpad plan süresi kadar, -t keser; eskiden 5 sn
    # sonra görüntü bitiyor, ses sürüyordu). bas: kurgu kararıyla kırpılan başlangıç.
    ss = ["-ss", f"{bas:.3f}"] if bas > 0 else []
    vf = (f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},setsar=1,"
          f"tpad=stop_mode=clone:stop_duration={t:.3f}")
    if ses_var_mi(kaynak):
        ff([*ss, "-i", str(kaynak), "-t", f"{t:.3f}", "-vf", vf, "-af", "apad", *ENC, str(cikti)])
    else:
        ff([*ss, "-i", str(kaynak), "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{t:.3f}", "-vf", vf,
            "-map", "0:v", "-map", "1:a", *ENC, str(cikti)])


def durgun_parca(gorsel: Path, t: float, cikti: Path, yakinlas: bool = True) -> None:
    kare = max(1, round(t * FPS))
    # Önce büyük ölçekle (zoompan titremesin), sonra %0-6 arası yavaş yakınlaş.
    vf = f"scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase,crop={W * 2}:{H * 2},setsar=1"
    if yakinlas:
        vf += (f",zoompan=z='1+0.06*on/{kare}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
               f":d={kare}:s={W}x{H}:fps={FPS}")
    else:
        vf += f",scale={W}:{H},fps={FPS}"
    ff(["-loop", "1", "-i", str(gorsel), "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
        "-t", f"{t:.3f}", "-vf", vf, "-map", "0:v", "-map", "1:a", *ENC, str(cikti)])


def bos_parca(t: float, cikti: Path) -> None:
    ff(["-f", "lavfi", "-i", f"color=0x202020:s={W}x{H}:r={FPS}:d={t:.3f}",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{t:.3f}", *ENC, str(cikti)])


# ---------------------------------------------------------------- altyazı

def _zaman(t: float) -> str:
    h, t = divmod(t, 3600)
    m, s = divmod(t, 60)
    return f"{int(h):02d}:{int(m):02d}:{s:06.3f}".replace(".", ",")


def altyazi_satirlari(shots: list[dict]) -> list[tuple[float, float, str]]:
    satirlar, t = [], 0.0
    for s in shots:
        d = sure(s)
        metin = (s.get("dialogue") or {}).get("line") or s.get("voiceover") or ""
        if metin.strip():
            satirlar.append((t, t + d, metin.strip()))
        t += d
    return satirlar


def srt_yaz(satirlar, yol: Path) -> None:
    yol.write_text("".join(f"{i}\n{_zaman(a)} --> {_zaman(b)}\n{m}\n\n" for i, (a, b, m) in enumerate(satirlar, 1)),
                   encoding="utf-8")


# ---------------------------------------------------------------- kurgu

def kontrol(shots: list[dict]) -> list[str]:
    """Zamanlama boşluğu/çakışması ve sıra hataları (kurgu yine yapılır, uyarı olarak raporlanır)."""
    uyarilar, onceki = [], None
    for s in shots:
        if sure(s) <= 0:
            uyarilar.append(f"shot {s['shot']}: süre {sure(s)}")
        if onceki is not None and "start_s" in s and abs(s["start_s"] - onceki) > 0.01:
            uyarilar.append(f"shot {s['shot']}: start_s {s['start_s']} önceki shot'ın bitişiyle ({onceki}) uyuşmuyor")
        onceki = s.get("end_s")
    numaralar = [s["shot"] for s in shots]
    if numaralar != sorted(numaralar) or len(set(numaralar)) != len(numaralar):
        uyarilar.append(f"shot numaraları sıralı/tekil değil: {numaralar}")
    return uyarilar


def kurgula(veri: dict, cikti: Path, klipler: Path | None = None, kareler: Path | None = None,
            previz: Path | None = None, gom: bool = False, yakinlas: bool = True) -> dict:
    shots = multishot_uygula(veri["shots"], klipler)
    cikti = cikti.resolve()
    tmp = Path(tempfile.mkdtemp())
    rapor = {"cikti": cikti.name, "uyarilar": kontrol(shots) + sikisik_uyarilari(shots), "shots": []}
    try:
        parcalar, t = [], 0.0
        for i, s in enumerate(shots):
            d = sure(s)
            tur, yol = kaynak_bul(s, klipler, kareler, previz)
            p = tmp / f"{i:03d}.mp4"
            if tur == "klip":
                klip_parcasi(yol, d, p, float(s.get("klip_bas_s", 0)))
            elif tur in ("kare", "previz"):
                durgun_parca(yol, d, p, yakinlas)
            else:
                bos_parca(d, p)
            parcalar.append(p)
            rapor["shots"].append({"shot": s["shot"], "scene": s.get("scene"), "kaynak": tur,
                                   "dosya": str(yol) if yol else None, "bas_s": round(t, 3), "son_s": round(t + d, 3),
                                   **({"sikisik": True} if s.get("_sikisik") else {})})
            t += d
        (tmp / "liste.txt").write_text("".join(f"file '{p.name}'\n" for p in parcalar), encoding="utf-8")
        srt = cikti.with_suffix(".srt")
        satirlar = altyazi_satirlari(shots)
        srt_yaz(satirlar, srt)
        vf = []
        if gom and satirlar:
            # subtitles filtresi Windows yollarındaki ':' ile bozulur; dosyayı tmp'ye kopyalayıp göreli ver.
            shutil.copy(srt, tmp / "alt.srt")
            vf = ["-vf", "subtitles=alt.srt:force_style='FontName=Arial,FontSize=13,Alignment=2,MarginV=70,"
                         "Outline=1,Shadow=0'"]
        ff(["-f", "concat", "-safe", "0", "-i", "liste.txt", *vf, "-c:v", "libx264", "-crf", "18",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(cikti)], cwd=tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    rapor["sure_s"] = round(t, 3)
    rapor["altyazi_satiri"] = len(satirlar)
    rapor["kaynak_sayilari"] = {k: sum(1 for x in rapor["shots"] if x["kaynak"] == k)
                               for k in ("klip", "kare", "previz", "bos")}
    cikti.with_name(cikti.stem + "_kurgu.json").write_text(json.dumps(rapor, ensure_ascii=False, indent=2),
                                                          encoding="utf-8")
    return rapor


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Bölüm kurgusu (shot başına klip / kare / previz)")
    ap.add_argument("shots", type=Path, help="shot_list.py birlestir çıktısı")
    ap.add_argument("--klipler", type=Path)
    ap.add_argument("--kareler", type=Path)
    ap.add_argument("--previz", type=Path, help="previz_<sahne> klasörlerinin bulunduğu kök")
    ap.add_argument("--cikti", type=Path, required=True)
    ap.add_argument("--gom", action="store_true", help="altyazıyı videoya göm")
    ap.add_argument("--yakinlasma-yok", action="store_true")
    a = ap.parse_args(argv)
    try:
        r = kurgula(json.loads(a.shots.read_text(encoding="utf-8")), a.cikti, a.klipler, a.kareler, a.previz,
                    a.gom, not a.yakinlasma_yok)
    except Exception as e:
        print(f"DURDU: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    print(f"Hazır: {a.cikti} ({r['sure_s']} sn, {r['altyazi_satiri']} altyazı satırı) kaynaklar: {r['kaynak_sayilari']}")
    for u in r["uyarilar"]:
        print(f"   UYARI  {u}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
