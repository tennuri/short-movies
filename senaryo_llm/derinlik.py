"""Plan başına Blender derinlik rehberi (LTX Union Control IC-LoRA) için kamera yolu ve grup videosu.

Murat 2026-12-02: Kaşağı yeniden üretimi yeni Blender depth kontrolüyle yapılacak (HATE denemesi:
F:\\claude\\ara-proje-hate\\derinlik_testi). Plan başına previz_blender.py `--derinlik` ile derinlik karelerini
(kamera yolu planın `movement` alanından) çıkarır; bu modül kareleri multishot grubu başına tek rehber videosuna
birleştirir (planlar sırayla, kesmeler gerçek kesme). Rehber 640x1152, 24 fps, süre*24+1 kare.
"""
from __future__ import annotations

import math
import subprocess
from pathlib import Path

FPS = 24
RENDER_FPS = 8        # Blender'da saniyede bu kadar kare render edilir (CPU), ffmpeg 24 fps'e çoğaltır
GENISLIK, YUKSEKLIK = 640, 1152  # LoRA'da G/64 ve Y/64 çift olmalı (704x1280 "can't divide axis" ile düşüyor)

Vec = tuple[float, float, float]


def _topla(a: Vec, b: Vec, k: float = 1.0) -> Vec:
    return (a[0] + b[0] * k, a[1] + b[1] * k, a[2] + b[2] * k)


def _fark(a: Vec, b: Vec) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _uzunluk(a: Vec) -> float:
    return math.sqrt(a[0] ** 2 + a[1] ** 2 + a[2] ** 2)


def _yumusat(t: float) -> float:
    return t * t * (3 - 2 * t)


def kamera_yolu(hareket: str, konum: Vec, hedef: Vec, kare_sayisi: int, sure_s: float = 3.0) -> list[tuple[Vec, Vec]]:
    """Planın başlangıç (konum, hedef) çiftinden kare başına (konum, hedef). hareket: shot_list.schema movement enum."""
    n = max(1, kare_sayisi)
    yon = _fark(hedef, konum)
    mesafe = max(_uzunluk(yon), 0.3)
    ileri = (yon[0] / mesafe, yon[1] / mesafe, yon[2] / mesafe)
    yan = (ileri[1], -ileri[0], 0.0)
    yan_u = max(_uzunluk(yan), 1e-6)
    yan = (yan[0] / yan_u, yan[1] / yan_u, 0.0)
    cikis = []
    for i in range(n):
        t = _yumusat(i / (n - 1)) if n > 1 else 0.0
        k, h = konum, hedef
        if hareket == "slow push-in":
            k = _topla(konum, ileri, mesafe * 0.25 * t)
        elif hareket == "pull back":
            k = _topla(konum, ileri, -mesafe * 0.25 * t)
        elif hareket in ("slow pan", "pan", "whip pan"):
            aci = math.radians({"slow pan": 14, "pan": 28, "whip pan": 60}[hareket]) * t
            c, s = math.cos(aci), math.sin(aci)
            h = _topla(konum, (yon[0] * c - yon[1] * s, yon[0] * s + yon[1] * c, yon[2]))
        elif hareket == "tracking":
            kay = _topla((0, 0, 0), yan, max(0.8, mesafe * 0.35) * t)
            k, h = _topla(konum, kay), _topla(hedef, kay)
        elif hareket == "crane":
            k = _topla(konum, (0, 0, 1), min(1.5, mesafe * 0.5) * t)
        elif hareket == "handheld":
            ti = i / FPS
            sal = (0.012 * math.sin(ti * 7.3), 0.012 * math.sin(ti * 5.1 + 1), 0.010 * math.sin(ti * 6.2 + 2))
            k = _topla(konum, sal)
        cikis.append((k, h))
    return cikis


def plan_kare_sayisi(sure_s: float, fps: int = RENDER_FPS) -> int:
    return max(2, round(sure_s * fps))


def grup_kare_sayisi(klip_sure_s: int) -> int:
    """LTX 8k+1 kare ister: 24 fps ve tam saniye için süre*24+1."""
    return int(klip_sure_s) * FPS + 1


def grup_videosu(planlar: list[dict], kare_klasoru: Path, cikti: Path, klip_sure_s: int) -> Path:
    """planlar: [{'scene','shot','duration_s'}] sırayla. kare_klasoru/<scene>_<shot:02d>/%04d.png (RENDER_FPS) →
    tek rehber mp4 (24 fps, süre*24+1 kare; planlar klip süresine oranlanır, kalan son kareyle tamamlanır)."""
    toplam = sum(float(p["duration_s"]) for p in planlar) or 1.0
    hedef_kare = grup_kare_sayisi(klip_sure_s)
    olcek = (klip_sure_s * FPS) / toplam  # plan süreleri klip süresine oranlanır (kurgu.multishot_uygula gibi)
    parcalar = []
    for p in planlar:
        klasor = kare_klasoru / f"{p['scene']}_{int(p['shot']):02d}"
        kare = max(1, round(float(p["duration_s"]) * olcek))
        parcalar.append((klasor, kare))
    cikti.parent.mkdir(parents=True, exist_ok=True)
    liste = cikti.with_suffix(".txt")
    satir = []
    for k, (klasor, kare) in enumerate(parcalar):
        kisa = cikti.with_name(f"{cikti.stem}_p{k}.mp4")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-framerate", str(RENDER_FPS), "-i",
                        str(klasor / "%04d.png"), "-vf",
                        f"scale={GENISLIK}:{YUKSEKLIK}:flags=neighbor,fps={FPS},tpad=stop_mode=clone:stop=1000,"
                        f"trim=end_frame={kare},setpts=PTS-STARTPTS,format=yuv420p",
                        "-r", str(FPS), "-an", str(kisa)], check=True)
        satir.append(f"file '{kisa.name}'")
    liste.write_text("\n".join(satir) + "\n", encoding="utf-8")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(liste), "-vf",
                    f"tpad=stop_mode=clone:stop=1000,trim=end_frame={hedef_kare},setpts=PTS-STARTPTS,format=yuv420p",
                    "-r", str(FPS), "-an", str(cikti)], check=True)
    for k in range(len(parcalar)):
        cikti.with_name(f"{cikti.stem}_p{k}.mp4").unlink(missing_ok=True)
    liste.unlink(missing_ok=True)
    return cikti


def sahne_derinligi(sahne: dict, bolum: dict, cikti: Path, saglayici: str = "deepseek", ustune_yaz: bool = False) -> Path:
    """Bir sahne için blocking (yoksa LLM ile) ve Blender derinlik kareleri. Dönen: cikti/derinlik klasörü
    (<sahne>_<shot:02d>/%04d.png). Var olan plan klasörleri atlanır (kaldığı yerden sürer)."""
    import json

    import previz

    sid = sahne["sahne_id"]
    shots = {"shots": [s for s in bolum["shots"] if s.get("scene") == sid]}
    cikti.mkdir(parents=True, exist_ok=True)
    kl = cikti / "derinlik"
    tamam = all((kl / f"{sid}_{s['shot']:02d}" / "0001.png").exists() for s in shots["shots"])
    if tamam and not ustune_yaz:
        return kl
    bl_yolu = cikti / "blocking.json"
    if not bl_yolu.exists():
        previz.blokla(sahne, shots, cikti, saglayici)
    else:
        bl_yolu.write_text(json.dumps(previz.onar_blocking(json.loads(bl_yolu.read_text(encoding="utf-8")), shots),
                                      ensure_ascii=False, indent=2), encoding="utf-8")
    previz.kur(bl_yolu, _yaz_shots(cikti, shots), cikti, derinlik=True)
    return kl


def _yaz_shots(cikti: Path, shots: dict) -> Path:
    import json

    yol = cikti / "shots_derinlik.json"
    yol.write_text(json.dumps(shots, ensure_ascii=False, indent=2), encoding="utf-8")
    return yol


def main(argv=None) -> int:
    import argparse
    import json

    ap = argparse.ArgumentParser(description="Kaşağı bölümü için plan başına Blender derinlik rehberi (GPU gerekmez)")
    ap.add_argument("bolum_klasoru", type=Path, help="b01 klasörü (bolum_shots.json, sahne_SXX.json içeren)")
    ap.add_argument("--cikti", type=Path, help="varsayılan: <bolum_klasoru>/previz_derinlik")
    ap.add_argument("--sahne", action="append", help="yalnız bu sahne(ler), örn S01")
    ap.add_argument("--saglayici", default="deepseek")
    a = ap.parse_args(argv)
    oku = lambda p: json.loads(p.read_text(encoding="utf-8"))  # noqa: E731
    bolum = oku(a.bolum_klasoru / "bolum_shots.json")
    for sid in sorted({s["scene"] for s in bolum["shots"]}):
        if a.sahne and sid not in a.sahne:
            continue
        sahne = oku(a.bolum_klasoru / f"sahne_{sid}.json")
        print(f"[derinlik] {sid}")
        sahne_derinligi(sahne, bolum, (a.cikti or a.bolum_klasoru / "previz_derinlik") / sid, a.saglayici)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
