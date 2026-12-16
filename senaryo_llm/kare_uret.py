"""Storyboard kareleri: LTX-2.5'i (ComfyUI) tek kare üretecek şekilde çalıştırır.

Neden LTX: videoyu da aynı model üretiyor. Kare aynı ağırlık ve LoRA'larla çıkarsa storyboard'un
görünüşü son videoya benzer, ve kare doğrudan h3_toplu_uret.py --kareler'e başlangıç karesi olur.

Şablon: workflows/ltx_ref_api.json (ComfyUI "Export (API)", LoadImage + LTXVImgToVideoInplace'li).
Şablona yapılan değişiklikler (sablonu_hazirla):
  - Duration = 0  ->  kare sayısı a*b+1 = 1 (tek kare)
  - SaveVideo/CreateVideo yerine SaveImage (VAE Decode çıktısından)
  - previz render'ı varsa LoadImage'a o yüklenir ve ImgToVideoInplace gücü --previz-guc olur:
    kompozisyonu previz'den, görünüşü prompt'tan alan bir img2img. Previz yoksa "Switch to Text
    to Video" açılır, saf metinden kare.
  - prompt / negatif / seed / LoRA zinciri (LoraLoaderModelOnly, UNETLoader'dan sonra)

    python kare_uret.py bolum1_shots.json --previz . --cikti kareler/bolum1 --dry-run
    set COMFY_URL=https://<pod>-8188.proxy.runpod.net
    python kare_uret.py bolum1_shots.json --bible bible.json --tur tur_ayarlari.json --previz . --cikti kareler/bolum1

Çıktı: <cikti>/shot_NN.png (kurgu.py ve h3_toplu_uret.py bu adı arar) + <cikti>/kareler.json.
GPU denemesi (A40, 2026-11-21): tek karede LTXVImgToVideoInplace 0.04 güçte bile mankenin şeklini
taşıdı; bu yüzden varsayılan --previz-kip metin: previz'in ekran konumu/yön/poz bilgisi prompt'a yazılır.
Kare başına ~20 sn (ilk kare model yüklemesiyle ~100 sn).
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import karakter_kimlik
import storyboard
from kurgu import kaynak_bul

KLASOR = Path(__file__).parent
SABLON = KLASOR / "workflows" / "ltx_ref_api.json"
# "ltx": LTX-2.5 tek kare (şablon). "qwen": Qwen-Image + Lightning 8 adım; prompt'a sadakati çok daha iyi
# (In His Shadows b01: LTX tek kare, iç mekân prompt'unda ormanda başka bir adam üretti). Watcher proje.json
# "kare_modeli" alanından ayarlar.
KARE_MODELI = "ltx"
QWEN = {"unet": "qwen_image_2512_fp8_e4m3fn.safetensors", "clip": "qwen_2.5_vl_7b_fp8_scaled.safetensors",
        "vae": "qwen_image_vae.safetensors", "lora": None, "adim": 40, "cfg": 4.0,
        "genislik": 928, "yukseklik": 1664}


def qwen_is(kare: dict, seed: int) -> dict:
    """Qwen-Image t2i API iş akışı (Lightning LoRA, 8 adım, cfg 1)."""
    return {
        "unet": {"class_type": "UNETLoader", "inputs": {"unet_name": QWEN["unet"], "weight_dtype": "default"}},
        **({"lora": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["unet", 0], "lora_name": QWEN["lora"],
                                                                   "strength_model": 1.0}}} if QWEN["lora"] else {}),
        "ms": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["lora" if QWEN["lora"] else "unet", 0],
                                                                "shift": 3.1}},
        "clip": {"class_type": "CLIPLoader", "inputs": {"clip_name": QWEN["clip"], "type": "qwen_image",
                                                        "device": "default"}},
        "poz": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["clip", 0], "text": kare["prompt"]}},
        "neg": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["clip", 0],
                                                          "text": kare.get("negatif", storyboard.NEGATIF)}},
        "bos": {"class_type": "EmptySD3LatentImage", "inputs": {"width": QWEN["genislik"],
                                                                "height": QWEN["yukseklik"], "batch_size": 1}},
        "ornek": {"class_type": "KSampler", "inputs": {"model": ["ms", 0], "positive": ["poz", 0],
                                                       "negative": ["neg", 0], "latent_image": ["bos", 0],
                                                       "seed": seed, "steps": QWEN["adim"], "cfg": QWEN["cfg"],
                                                       "sampler_name": "euler", "scheduler": "simple",
                                                       "denoise": 1.0}},
        "vae": {"class_type": "VAELoader", "inputs": {"vae_name": QWEN["vae"]}},
        "coz": {"class_type": "VAEDecode", "inputs": {"samples": ["ornek", 0], "vae": ["vae", 0]}},
        "kare_kaydet": {"class_type": "SaveImage", "inputs": {"filename_prefix": f"kare/shot_{kare['shot']:02d}",
                                                              "images": ["coz", 0]}},
    }


def _tip(wf: dict, tip: str, baslik: str | None = None) -> list[str]:
    return [k for k, v in wf.items() if v["class_type"] == tip
            and (baslik is None or v.get("_meta", {}).get("title", "").strip().lower() == baslik.lower())]


def _tek(wf: dict, tip: str, baslik: str | None = None) -> str:
    bulunan = _tip(wf, tip, baslik)
    if len(bulunan) != 1:
        raise RuntimeError(f"şablonda tek bir {tip}{f' ({baslik})' if baslik else ''} bekleniyordu, {len(bulunan)} var")
    return bulunan[0]


# ---------------------------------------------------------------- şablon

def sablonu_hazirla(wf: dict) -> tuple[dict, dict]:
    """Video şablonunu tek kare şablonuna çevirir; doldurulacak düğümlerin adreslerini döndürür."""
    wf = copy.deepcopy(wf)
    sure = _tek(wf, "PrimitiveInt", "Duration")
    wf[sure]["inputs"]["value"] = 0
    decode = _tip(wf, "VAEDecodeTiled") or _tip(wf, "VAEDecode")
    if len(decode) != 1:
        raise RuntimeError("şablonda tek bir VAE Decode bekleniyordu")
    for k in _tip(wf, "SaveVideo") + _tip(wf, "CreateVideo"):
        del wf[k]
    wf["kare_kaydet"] = {"class_type": "SaveImage", "_meta": {"title": "Kare"},
                         "inputs": {"filename_prefix": "kare/shot", "images": [decode[0], 0]}}
    negatif = [k for k in _tip(wf, "CLIPTextEncode") if isinstance(wf[k]["inputs"].get("text"), str)]
    adres = {
        "prompt": _tek(wf, "PrimitiveStringMultiline", "Prompt"),
        "negatif": negatif[0] if len(negatif) == 1 else None,
        "gorsel": _tek(wf, "LoadImage"),
        "t2v": _tek(wf, "PrimitiveBoolean", "Switch to Text to Video?"),
        "guc": _tip(wf, "LTXVImgToVideoInplace"),
        "bos_latent": _tek(wf, "EmptyLTXVLatentVideo"),
        "seed": _tip(wf, "RandomNoise"),
        "unet": _tek(wf, "UNETLoader"),
        "genislik": _tek(wf, "PrimitiveInt", "Width"),
        "yukseklik": _tek(wf, "PrimitiveInt", "Height"),
    }
    enhance = _tip(wf, "PrimitiveBoolean", "Boolean (Enable Prompt Enhance)")
    for k in enhance:
        wf[k]["inputs"]["value"] = False  # prompt'u biz yazıyoruz; Gemma yeniden yazmasın
    return wf, adres


def lora_ekle(wf: dict, unet: str, loralar: list[dict]) -> None:
    """UNETLoader'ın tüketicilerini LoRA zincirinin sonuna bağlar."""
    if not loralar:
        return
    tuketiciler = [(k, ad) for k, v in wf.items() for ad, deger in v["inputs"].items() if deger == [unet, 0]]
    onceki = unet
    for i, l in enumerate(loralar):
        dugum = f"lora_{i}"
        wf[dugum] = {"class_type": "LoraLoaderModelOnly", "_meta": {"title": f"LoRA {l['dosya']}"},
                     "inputs": {"model": [onceki, 0], "lora_name": l["dosya"], "strength_model": l.get("guc", 1.0)}}
        onceki = dugum
    for k, ad in tuketiciler:
        wf[k]["inputs"][ad] = [onceki, 0]


def is_olustur(sablon: dict, adres: dict, kare: dict, gorsel_adi: str | None, previz_guc: float, seed: int,
               boyut: tuple[int, int] | None = None) -> dict:
    wf = copy.deepcopy(sablon)
    wf[adres["prompt"]]["inputs"]["value"] = kare["prompt"]
    if adres["negatif"]:
        wf[adres["negatif"]]["inputs"]["text"] = kare.get("negatif", storyboard.NEGATIF)
    if gorsel_adi:
        wf[adres["gorsel"]]["inputs"]["image"] = gorsel_adi
        wf[adres["t2v"]]["inputs"]["value"] = False
        # İlk (düşük çözünürlük) aşama previz'i kompozisyon olarak alır; yükseltme aşamasında previz
        # yeniden basılmaz (0), yoksa manken görünüşü geri gelir. Tek karede maske her adımda orijinali
        # karıştırdığı için güç video'dakinden çok daha düşük olmalı (GPU denemesi, 2026-11-21).
        ilk = [k for k in adres["guc"] if wf[k]["inputs"].get("latent", [None])[0] == adres.get("bos_latent")] or adres["guc"][:1]
        for k in adres["guc"]:
            wf[k]["inputs"]["strength"] = previz_guc if k in ilk else 0.0
    else:
        wf[adres["t2v"]]["inputs"]["value"] = True
    for i, k in enumerate(adres["seed"]):
        wf[k]["inputs"]["noise_seed"] = seed + i
    if boyut:
        wf[adres["genislik"]]["inputs"]["value"], wf[adres["yukseklik"]]["inputs"]["value"] = boyut
    wf["kare_kaydet"]["inputs"]["filename_prefix"] = f"kare/shot_{kare['shot']:02d}"
    lora_ekle(wf, adres["unet"], [l if isinstance(l, dict) else {"dosya": l} for l in kare.get("lora", [])])
    return wf


# ---------------------------------------------------------------- ComfyUI

class Comfy:
    def __init__(self, url: str):
        self.url = url.rstrip("/")

    def _istek(self, yol: str, veri: bytes | None = None, baslik: dict | None = None):
        # RunPod proxy'si (Cloudflare) varsayılan "Python-urllib" User-Agent'ını 403 ile reddediyor.
        baslik = {"User-Agent": "kitaptan-diziye/1.0", **(baslik or {})}
        return urllib.request.urlopen(urllib.request.Request(self.url + yol, veri, baslik), timeout=120)

    def yukle(self, yol: Path) -> str:
        sinir = uuid.uuid4().hex
        govde = (f"--{sinir}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n"
                 f"--{sinir}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{yol.name}\"\r\n"
                 f"Content-Type: application/octet-stream\r\n\r\n").encode() + yol.read_bytes() + f"\r\n--{sinir}--\r\n".encode()
        r = json.load(self._istek("/upload/image", govde, {"Content-Type": f"multipart/form-data; boundary={sinir}"}))
        return f"{r['subfolder']}/{r['name']}" if r.get("subfolder") else r["name"]

    def calistir(self, wf: dict, bekleme: float = 600) -> list[dict]:
        govde = json.dumps({"prompt": wf, "client_id": str(uuid.uuid4())}).encode()
        pid = json.load(self._istek("/prompt", govde, {"Content-Type": "application/json"}))["prompt_id"]
        bitis = time.time() + bekleme
        while time.time() < bitis:
            gecmis = json.load(self._istek(f"/history/{pid}"))
            if pid in gecmis:
                durum = gecmis[pid].get("status", {})
                if durum.get("status_str") == "error":
                    raise RuntimeError(json.dumps(durum.get("messages", []), ensure_ascii=False)[:1500])
                # SaveImage/SaveVideo "images", SaveAudio "audio" anahtarına yazar
                return [g for cikti in gecmis[pid]["outputs"].values()
                        for anahtar in ("images", "audio", "videos") for g in cikti.get(anahtar, [])]
            time.sleep(3)
        raise TimeoutError(f"ComfyUI işi {bekleme} sn'de bitmedi ({pid})")

    def indir(self, gorsel: dict, hedef: Path) -> None:
        q = urllib.parse.urlencode({"filename": gorsel["filename"], "subfolder": gorsel.get("subfolder", ""),
                                    "type": gorsel.get("type", "output")})
        hedef.write_bytes(self._istek(f"/view?{q}").read())


# ---------------------------------------------------------------- ana akış

POZ = {"ayakta": "standing", "oturuyor": "sitting", "yuruyor": "walking", "yerde": "lying on the ground",
       "isaret": "pointing"}


def previz_kompozisyonu(previz_klasoru: Path, sahne_ici: int, adlar: dict[str, str]) -> str:
    """Previz'deki ekran konumu, derinlik, yön ve pozu İngilizce kompozisyon cümlesine çevirir.

    LTX'te tek karelik img2img manken görünüşünü taşıdığı için (GPU denemesi, 2026-11-21) previz
    görüntü olarak değil, bu metin olarak kullanılır.
    """
    meta = previz_klasoru / "previz_meta.json"
    blok = previz_klasoru / "blocking.json"
    if not meta.exists() or not blok.exists():
        return ""
    m = next((s for s in json.loads(meta.read_text(encoding="utf-8"))["shots"] if s["shot"] == sahne_ici), None)
    b = next((s for s in json.loads(blok.read_text(encoding="utf-8"))["shots"] if s["shot"] == sahne_ici), None)
    if not m or not b:
        return ""
    bakis = {y["karakter_id"]: y.get("bakis_deg") for y in b.get("yerlesim", [])}
    gorunen = []
    for kid, k in m["karakterler"].items():
        x, y, derinlik = k["ekran"]["govde"]
        if derinlik <= 0 or not (-0.05 <= x <= 1.05):
            continue
        gorunen.append((derinlik, kid, x, k))
    if not gorunen:
        return ""
    gorunen.sort()
    parcalar = []
    for i, (derinlik, kid, x, k) in enumerate(gorunen):
        yer = "on the left of frame" if x < 0.38 else "on the right of frame" if x > 0.62 else "in the center of frame"
        on = " in the foreground" if len(gorunen) > 1 and i == 0 else " in the background" if len(gorunen) > 1 and i == len(gorunen) - 1 else ""
        yon = ""
        if bakis.get(kid) is not None:
            # kamera_yonu_deg = özneden kameraya pusula yönü (bakış kameraya eşitse yüz kameraya dönük).
            # Kameranın sağı = bakış yönü (k+180) + 90 = k-90.
            fark = (bakis[kid] - m["kamera_yonu_deg"]) % 360
            yon = (", facing camera" if fark < 45 or fark > 315 else ", back to camera" if 135 < fark < 225
                   else ", in profile facing frame left" if fark < 180 else ", in profile facing frame right")
        parcalar.append(f"{adlar.get(kid, kid)} {POZ.get(k.get('poz'), 'standing')} {yer}{on}{yon}")
    return "Composition: " + "; ".join(parcalar)


def yer_tutucu(klasor: Path) -> Path:
    """64x64 gri PNG (bağımlılıksız)."""
    import struct
    import zlib

    yol = klasor / "_yer_tutucu.png"
    if not yol.exists():
        satir = b"\x00" + b"\x80\x80\x80" * 64
        def parca(tur, veri):
            return struct.pack(">I", len(veri)) + tur + veri + struct.pack(">I", zlib.crc32(tur + veri) & 0xFFFFFFFF)
        yol.write_bytes(b"\x89PNG\r\n\x1a\n" + parca(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0))
                        + parca(b"IDAT", zlib.compress(satir * 64)) + parca(b"IEND", b""))
    return yol


def uret(veri: dict, cikti: Path, bible: dict | None = None, tur: dict | None = None, previz: Path | None = None,
         previz_guc: float = 0.45, seed: int = 42, sablon_yolu: Path = SABLON, comfy_url: str | None = None,
         dry_run: bool = False, numaralar: list[int] | None = None, previz_kip: str = "metin",
         ustune_yaz: bool = False) -> dict:
    kareler, uyarilar = storyboard.promptlari_uret(veri, bible, tur)
    shots = {s["shot"]: s for s in veri["shots"]}
    if numaralar:
        kareler = [k for k in kareler if k["shot"] in numaralar]
    sablon, adres = sablonu_hazirla(json.loads(sablon_yolu.read_text(encoding="utf-8")))
    cikti.mkdir(parents=True, exist_ok=True)
    comfy = None if dry_run else Comfy(comfy_url or os.environ.get("COMFY_URL", "http://127.0.0.1:8188"))
    rapor = {"uyarilar": uyarilar, "previz_kip": previz_kip, "previz_guc": previz_guc, "kareler": []}
    adlar = {c["id"]: c.get("name", c["id"]) for c in (bible or {}).get("characters", [])}
    for k in kareler:
        tur_, previz_png = kaynak_bul(shots[k["shot"]], None, None, previz)
        previz_png = previz_png if tur_ == "previz" else None
        if previz_png and previz_kip == "metin":
            sh = shots[k["shot"]]
            adlar_sh = {kid: adlar.get(kid, kid.split("_")[-1].capitalize()) for kid in sh.get("characters", [])}
            kompozisyon = previz_kompozisyonu(previz_png.parent, sh.get("sahne_ici_shot", sh["shot"]), adlar_sh)
            if kompozisyon:
                # Kamera tarifinin hemen arkasına koy: "medium shot, eye level. Composition: ..."
                k = dict(k, prompt=k["prompt"].replace(". ", f". {kompozisyon}. ", 1) if ". " in k["prompt"]
                         else f"{k['prompt']}. {kompozisyon}")
            previz_png = None
        # Karakter kimliği: LoRA'lı karakterin LoRA'sı + tetikleyicisi (LTX), LoRA'sızın referans sayfası (Qwen-Edit)
        sh = shots[k["shot"]]
        refs, kimlik_uyari = karakter_kimlik.plan_referanslari(sh)
        rapor["uyarilar"] += [u for u in kimlik_uyari if u not in rapor["uyarilar"]]
        lorali = [kid for kid in sh.get("characters", []) if karakter_kimlik.kip(kid) == "lora"]
        k = dict(k, lora=karakter_kimlik.plan_loralari(sh))
        if refs and not previz_png:
            yol = "referans"
            k = dict(k, prompt=karakter_kimlik.referansli_prompt(
                k["prompt"], [(adlar.get(kid, kid), y) for kid, y in refs]))
        else:
            yol = "lora" if lorali else None
            if lorali:
                k = dict(k, prompt=karakter_kimlik.tetik_ekle(k["prompt"], sh, bible))
        hedef = cikti / f"shot_{k['shot']:02d}.png"
        if hedef.exists() and not ustune_yaz and not dry_run:
            rapor["kareler"].append({"shot": k["shot"], "sahne": k["sahne"], "dosya": hedef.name, "durum": "var"})
            continue
        kayit = {"shot": k["shot"], "sahne": k["sahne"], "previz": str(previz_png) if previz_png else None,
                 "kip": "img2img" if previz_png else ("t2i+previz" if "Composition:" in k["prompt"] else "t2i"),
                 "kimlik": yol, "referanslar": [str(y) for _, y in refs] if yol == "referans" else [],
                 "lora": [] if yol == "referans" else [l["dosya"] for l in k["lora"]], "dosya": hedef.name, "prompt": k["prompt"]}
        t = time.time()
        if dry_run:
            if yol == "referans":
                wf = karakter_kimlik.qwen_edit_is(k, [y.name for _, y in refs], seed + k["shot"])
            else:
                wf = is_olustur(sablon, adres, k, previz_png.name if previz_png else None, previz_guc, seed + k["shot"])
            (cikti / f"shot_{k['shot']:02d}_workflow.json").write_text(json.dumps(wf, ensure_ascii=False, indent=1),
                                                                       encoding="utf-8")
            kayit["durum"] = "dry-run"
        else:
            try:
                if yol == "referans":
                    wf = karakter_kimlik.qwen_edit_is(k, [comfy.yukle(y) for _, y in refs], seed + k["shot"])
                elif previz_png:
                    wf = is_olustur(sablon, adres, k, comfy.yukle(previz_png), previz_guc, seed + k["shot"])
                elif KARE_MODELI == "qwen" and not lorali:  # karakter LoRA'ları LTX LoRA'sı: o planlar LTX'te kalır
                    wf = qwen_is(k, seed + k["shot"])
                else:
                    # LoadImage "Switch to Text to Video" açıkken de doğrulanır: yer tutucu gri kare yükle.
                    wf = is_olustur(sablon, adres, k, None, previz_guc, seed + k["shot"])
                    wf[adres["gorsel"]]["inputs"]["image"] = comfy.yukle(yer_tutucu(cikti))
                gorseller = comfy.calistir(wf)
                if not gorseller:
                    raise RuntimeError("ComfyUI görsel döndürmedi")
                comfy.indir(gorseller[0], hedef)
                kayit["durum"] = "tamam"
            except Exception as e:  # bir kare düşerse diğerleri sürer; watcher raporu okur
                kayit["durum"] = f"hata: {type(e).__name__}: {e}"
        kayit["sure_sn"] = round(time.time() - t, 1)
        print(f"[kare] shot {k['shot']:2d} {kayit['kip']:7s} {yol or '-':8s} {kayit['durum']} ({kayit['sure_sn']} sn)")
        rapor["kareler"].append(kayit)
    (cikti / "kareler.json").write_text(json.dumps(rapor, ensure_ascii=False, indent=2), encoding="utf-8")
    return rapor


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Storyboard karelerini LTX-2.5 (ComfyUI) ile üret")
    ap.add_argument("shots", type=Path)
    ap.add_argument("--bible", type=Path)
    ap.add_argument("--tur", type=Path, help="tur_ayarlari.json")
    ap.add_argument("--previz", type=Path, help="previz_<sahne> klasörlerinin kökü (ya da tek previz klasörü)")
    ap.add_argument("--previz-kip", choices=["metin", "gorsel"], default="metin",
                    help="metin: previz yerleşimi prompt'a yazılır (varsayılan); gorsel: LTX img2img (manken görünüşü taşınır)")
    ap.add_argument("--previz-guc", type=float, default=0.05, help="yalnızca --previz-kip gorsel")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--sablon", type=Path, default=SABLON)
    ap.add_argument("--comfy", help="ComfyUI adresi (varsayılan COMFY_URL ya da 127.0.0.1:8188)")
    ap.add_argument("--shot", type=int, nargs="+")
    ap.add_argument("--cikti", type=Path, required=True)
    ap.add_argument("--dry-run", action="store_true", help="ComfyUI'a gönderme; iş JSON'larını yaz")
    ap.add_argument("--proje", type=Path, help="proje klasörü: karakter LoRA'ları (proje.json) ve referanslar/")
    a = ap.parse_args(argv)
    if a.proje:
        karakter_kimlik.yukle(a.proje)
    oku = lambda p: json.loads(p.read_text(encoding="utf-8")) if p else None  # noqa: E731
    try:
        r = uret(oku(a.shots), a.cikti, oku(a.bible), oku(a.tur), a.previz, a.previz_guc, a.seed, a.sablon, a.comfy,
                 a.dry_run, a.shot, a.previz_kip)
    except Exception as e:
        print(f"DURDU: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    for u in r["uyarilar"]:
        print(f"   UYARI  {u}")
    hatali = [k for k in r["kareler"] if k["durum"].startswith("hata")]
    return 1 if hatali else 0


if __name__ == "__main__":
    sys.exit(main())
