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


IC_LORA = "ltx-2.3-22b-ic-lora-union-control-ref0.5.safetensors"


def _tip(wf: dict, tip: str) -> list[str]:
    return [k for k, v in wf.items() if v["class_type"] == tip]


def rehber_ekle(wf: dict, video_adi: str, guc: float = 1.0, lora: str = IC_LORA) -> dict:
    """LTX şablonuna Union Control IC-LoRA derinlik rehberi ekler (HATE derinlik_uret.is_akisi ile aynı bağlantılar):
    IC-LoRA UNET'in tüm tüketicilerine, rehber 1. aşama latent'ine, 2. aşamadan önce rehber kareleri atılır. T2V."""
    unet = _tip(wf, "UNETLoader")[0]
    tuketici = [(k, a) for k, v in wf.items() for a, d in v["inputs"].items() if d == [unet, 0]]
    wf["ic_lora"] = {"class_type": "LTXICLoRALoaderModelOnly", "_meta": {"title": "IC-LoRA Union Control"},
                     "inputs": {"model": [unet, 0], "lora_name": lora, "strength_model": 1.0}}
    for k, a in tuketici:
        wf[k]["inputs"][a] = ["ic_lora", 0]
    wf["rehber_video"] = {"class_type": "LoadVideo", "inputs": {"file": video_adi}}
    wf["rehber_kareler"] = {"class_type": "GetVideoComponents", "inputs": {"video": ["rehber_video", 0]}}
    sampler1, sampler2 = sorted(_tip(wf, "SamplerCustomAdvanced"), key=lambda k: wf[k]["inputs"]["sigmas"][0])

    def asama1_mi(sm: str) -> bool:
        concat = wf[sm]["inputs"]["latent_image"][0]
        i2v = wf[concat]["inputs"]["video_latent"][0]
        return wf[wf[i2v]["inputs"]["latent"][0]]["class_type"] == "EmptyLTXVLatentVideo"

    if not asama1_mi(sampler1):
        sampler1, sampler2 = sampler2, sampler1
    assert asama1_mi(sampler1), "1. aşama sampler'ı bulunamadı"
    concat1 = wf[sampler1]["inputs"]["latent_image"][0]
    i2v1 = wf[concat1]["inputs"]["video_latent"][0]
    guider1 = wf[sampler1]["inputs"]["guider"][0]
    kosul = wf[guider1]["inputs"]["positive"][0]
    wf["rehber"] = {"class_type": "LTXAddVideoICLoRAGuide", "_meta": {"title": "Derinlik rehberi"},
                    "inputs": {"positive": [kosul, 0], "negative": [kosul, 1], "vae": wf[i2v1]["inputs"]["vae"],
                               "latent": [i2v1, 0], "image": ["rehber_kareler", 0], "frame_idx": 0, "strength": guc,
                               "latent_downscale_factor": ["ic_lora", 1], "crop": "disabled",
                               "use_tiled_encode": False, "tile_size": 256, "tile_overlap": 64}}
    wf[concat1]["inputs"]["video_latent"] = ["rehber", 2]
    wf[guider1]["inputs"]["positive"] = ["rehber", 0]
    wf[guider1]["inputs"]["negative"] = ["rehber", 1]
    ayir1 = [k for k in _tip(wf, "LTXVSeparateAVLatent") if wf[k]["inputs"]["av_latent"] == [sampler1, 0]][0]
    ups = _tip(wf, "LTXVLatentUpsampler")[0]
    wf["rehber_kirp"] = {"class_type": "LTXVCropGuides",
                         "inputs": {"positive": ["rehber", 0], "negative": ["rehber", 1], "latent": [ayir1, 0]}}
    wf[ups]["inputs"]["samples"] = ["rehber_kirp", 2]
    guider2 = wf[sampler2]["inputs"]["guider"][0]
    wf[guider2]["inputs"]["positive"] = ["rehber_kirp", 0]
    wf[guider2]["inputs"]["negative"] = ["rehber_kirp", 1]
    return wf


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
