"""Karakter kimliği: her karakter planlar arasında ya LoRA'sıyla ya da referans sayfasıyla aynı kalır.

Kural (karakter başına):
  - LoRA'sı eğitilmiş karakter  -> "lora": LTX LoRA'sı kare ve video iş akışına eklenir, tetikleyici kelime
                                   prompt'ta karakter adının yanına yazılır.
  - LoRA'sı olmayan karakter    -> "referans": bir kez referans sayfası üretilir (<proje>/referanslar/<id>.png),
                                   kareler bu görselden Qwen-Image-Edit ile üretilir; video ilk kareyi bu kareden
                                   aldığı için görünüş videoya taşınır.

LoRA'lar proje.json'da elle bildirilir (eğitim zincir dışında, pod'da yapılıyor):
    "karakter_lora": {"karakter_hasan": "kasagi_hasan_v1.safetensors",
                      "karakter_dadaruh": {"dosya": "kasagi_dadaruh.safetensors", "guc": 0.9, "tetik": "kasagi_dadaruh"}}
Dosya adı ComfyUI'ın loras klasöründeki adla aynı olmalı. Tetikleyici verilmezse lora_blueprint.json'daki
`tetikleyici` kullanılır.

Referans sayfası bir kez üretilir ve üstüne yazılmaz: beğenilmezse PNG'yi silin (yeniden üretilir) ya da kendi
görselinizle değiştirin. LoRA'sı olan karakterlere referans üretilmez.

    python karakter_kimlik.py diziler/kasagi --bible diziler/kasagi/bible.json [--karakter karakter_hasan] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

# Watcher (ya da yukle()) ayarlar: karakter id -> {"dosya", "guc", "tetik"}
LORA: dict[str, dict] = {}
# <proje>/referanslar; None ise referans kullanılmaz
REFERANS_KLASORU: Path | None = None
# Qwen-Image-Edit-2511 (ComfyUI). Dosya adları pod'daki adlarla aynı olmalı; proje.json "qwen_edit" ile ezilir.
QWEN_EDIT = {"unet": "qwen_image_edit_2511_bf16.safetensors", "clip": "qwen_2.5_vl_7b_fp8_scaled.safetensors",
             "vae": "qwen_image_vae.safetensors", "lora": None, "adim": 40, "cfg": 4.0, "shift": 3.1,
             "genislik": 928, "yukseklik": 1664}
AZAMI_REFERANS = 3  # TextEncodeQwenImageEditPlus en çok üç görsel alır


# ---------------------------------------------------------------- ayar

def lora_haritasi(ayar: dict, blueprint: dict | None) -> dict[str, dict]:
    tetikler = {v.get("bible_id"): v.get("tetikleyici") for v in (blueprint or {}).get("varliklar", [])
                if v.get("tur") == "karakter"}
    sonuc = {}
    for kid, l in (ayar.get("karakter_lora") or {}).items():
        l = {"dosya": l} if isinstance(l, str) else dict(l)
        if not l.get("dosya"):
            continue
        sonuc[kid] = {"dosya": l["dosya"], "guc": float(l.get("guc", 1.0)), "tetik": l.get("tetik") or tetikler.get(kid)}
    return sonuc


def yukle(proje: Path) -> None:
    """proje.json + lora_blueprint.json'dan modül durumunu kurar (CLI'lar için; watcher kendisi ayarlar)."""
    global LORA, REFERANS_KLASORU
    oku = lambda p: json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}  # noqa: E731
    ayar = oku(proje / "proje.json")
    LORA = lora_haritasi(ayar, oku(proje / "lora_blueprint.json"))
    REFERANS_KLASORU = proje / "referanslar"
    QWEN_EDIT.update(ayar.get("qwen_edit") or {})


def kip(kid: str) -> str:
    """"lora" | "referans" | "yok" (referans henüz üretilmemiş)."""
    if kid in LORA:
        return "lora"
    if referans_yolu(kid):
        return "referans"
    return "yok"


def referans_yolu(kid: str) -> Path | None:
    if not REFERANS_KLASORU:
        return None
    for uz in (".png", ".jpg", ".jpeg", ".webp"):
        y = REFERANS_KLASORU / f"{kid}{uz}"
        if y.exists():
            return y
    return None


def plan_loralari(sh: dict) -> list[dict]:
    """Plandaki LoRA'lı karakterlerin LoRA'ları (lora_ekle biçiminde), planın kendi (tür) LoRA'larından sonra."""
    mevcut = [l if isinstance(l, dict) else {"dosya": l} for l in sh.get("lora", [])]
    adlar = {l["dosya"] for l in mevcut}
    for kid in sh.get("characters", []):
        l = LORA.get(kid)
        if l and l["dosya"] not in adlar:
            mevcut.append({"dosya": l["dosya"], "guc": l["guc"]})
            adlar.add(l["dosya"])
    return mevcut


def tetik_ekle(prompt: str, sh: dict, bible: dict | None) -> str:
    """LoRA'lı her karakterin tetikleyicisini prompt'ta adının ilk geçtiği yere ekler ("Hasan" -> "Hasan kasagi_hasan")."""
    adlar = {c["id"]: c.get("name", c["id"]) for c in (bible or {}).get("characters", [])}
    on_ek = []
    for kid in sh.get("characters", []):
        tetik = (LORA.get(kid) or {}).get("tetik")
        if not tetik or tetik in prompt:
            continue
        ad = adlar.get(kid, "")
        if ad and ad in prompt:
            prompt = prompt.replace(ad, f"{ad} {tetik}", 1)
        else:
            on_ek.append(tetik)
    return (", ".join(on_ek) + ". " + prompt) if on_ek else prompt


def plan_referanslari(sh: dict) -> tuple[list[tuple[str, Path]], list[str]]:
    """Plandaki LoRA'sız karakterlerin referans görselleri (en çok 3) ve uyarılar."""
    refs, uyarilar = [], []
    for kid in sh.get("characters", []):
        if kid in LORA:
            continue
        y = referans_yolu(kid)
        if not y:
            uyarilar.append(f"shot {sh['shot']}: '{kid}' için ne LoRA ne referans sayfası var; yalnızca metin tarifi")
            continue
        refs.append((kid, y))
    if len(refs) > AZAMI_REFERANS:
        uyarilar.append(f"shot {sh['shot']}: {len(refs)} referanslı karakter var, ilk {AZAMI_REFERANS} kullanıldı")
        refs = refs[:AZAMI_REFERANS]
    return refs, uyarilar


# ---------------------------------------------------------------- referans sayfası

REFERANS_FOTO = ("Character reference photo for a live-action film: one person alone, standing straight and facing "
                 "the camera, framed from head to knees, arms relaxed at the sides, neutral calm expression, eyes "
                 "looking into the lens. Even soft studio light, plain light grey seamless background, no props, "
                 "no other people. Photorealistic, natural skin texture with visible pores, real fabric texture, "
                 "sharp focus on the face, no text, no watermark")


REFERANS_HAYVAN = ("Animal reference photo for a live-action film: this one animal alone, whole body visible, three-quarter "
                   "view with the head towards the camera, standing calmly. Even soft light, plain light grey seamless "
                   "background, no people, no rider, no saddle. Photorealistic, natural coat texture, correct anatomy, "
                   "sharp focus, no text, no watermark")


def gorunus(c: dict) -> str:
    tarif = (c.get("visual") or c.get("name", "")).strip().rstrip(".")
    # Davranış ve eşya ifadeleri ("a curry comb always in his hand", "usually a step behind his brother with one hand on
    # his vest") referansa yanlış eşya ya da ikinci kişinin giysisini taşıyordu; görünüş tarifi değiller.
    tarif = ", ".join(p for p in tarif.split(", ") if not re.search(r"\b(usually|in (?:his|her|their) hands?)\b", p, re.I))
    return tarif


def referans_promptu(c: dict, stil: str = "") -> str:
    tarif = gorunus(c)
    from acilis_kare import hayvan_mi

    if hayvan_mi(c):
        tarif = re.sub(r"\bwhite star\b", "irregular natural white patch of hair", tarif)  # yıldız şekli çiziliyordu
        return ". ".join([tarif, REFERANS_HAYVAN] + ([f"Era consistent with: {stil}"] if stil else []))
    yas = re.search(r"\b(\d{1,2})[- ]year[- ]old", tarif.lower())  # "42-year-old" yetişkindir
    cocuk = int(yas.group(1)) < 16 if yas else bool(re.search(r"\b(child|boy|girl)\b", tarif.lower()))
    parcalar = [f"{c.get('name', c['id'])}: {tarif}", REFERANS_FOTO]
    if cocuk:
        parcalar.append("real child actor, natural child proportions, no cartoon")
    donem = re.search(r"\b1[0-9]{3}s?\b|\b(ottoman|medieval|victorian)\b", f"{tarif} {stil}", re.I)
    if donem:  # dönem dizisinde model fermuar ve kol saati ekliyordu
        parcalar.append("Period-accurate handmade clothing closed with buttons or ties, no zippers, bare wrists without a "
                        "wristwatch, nothing modern")
    if stil:
        parcalar.append(f"Wardrobe and era consistent with: {stil}")
    return ". ".join(parcalar)


def referans_is(c: dict, prompt: str, seed: int, negatif: str) -> dict:
    """Qwen-Image t2i ile referans görseli (kare_uret.qwen_is ile aynı ağırlıklar)."""
    from kare_uret import qwen_is

    wf = qwen_is({"shot": 0, "prompt": prompt, "negatif": negatif}, seed)
    wf["kare_kaydet"]["inputs"]["filename_prefix"] = f"referans/{c['id']}"
    return wf


def referanslari_uret(bible: dict, kimlikler: list[str] | None = None, comfy_url: str | None = None,
                      seed: int = 7, dry_run: bool = False) -> dict:
    """LoRA'sı olmayan ve referansı henüz olmayan karakterlere referans sayfası üretir."""
    import storyboard
    from kare_uret import Comfy

    if REFERANS_KLASORU is None:
        raise RuntimeError("REFERANS_KLASORU ayarlı değil (yukle() ya da watcher)")
    REFERANS_KLASORU.mkdir(parents=True, exist_ok=True)
    rapor_yolu = REFERANS_KLASORU / "referanslar.json"
    rapor = json.loads(rapor_yolu.read_text(encoding="utf-8")) if rapor_yolu.exists() else {"karakterler": {}}
    from video_uret import stil_ozeti

    stil = stil_ozeti(bible, 1)
    comfy = None if dry_run else Comfy(comfy_url or os.environ.get("COMFY_URL", "http://127.0.0.1:8188"))
    for i, c in enumerate(bible.get("characters", [])):
        kid = c["id"]
        if kimlikler is not None and kid not in kimlikler:
            continue
        if kid in LORA:
            rapor["karakterler"][kid] = {"durum": "lora", "lora": LORA[kid]["dosya"]}
            continue
        if referans_yolu(kid):
            rapor["karakterler"].setdefault(kid, {})["durum"] = "var"
            continue
        if not c.get("visual"):
            rapor["karakterler"][kid] = {"durum": "atlandi: bible'da visual yok"}
            continue
        prompt = referans_promptu(c, stil)
        kayit = {"prompt": prompt, "seed": seed + i, "dosya": f"{kid}.png"}
        t = time.time()
        wf = referans_is(c, prompt, seed + i, storyboard.NEGATIF)
        if dry_run:
            (REFERANS_KLASORU / f"{kid}_workflow.json").write_text(json.dumps(wf, ensure_ascii=False, indent=1),
                                                                    encoding="utf-8")
            kayit["durum"] = "dry-run"
        else:
            try:
                gorseller = comfy.calistir(wf)
                if not gorseller:
                    raise RuntimeError("ComfyUI görsel döndürmedi")
                comfy.indir(gorseller[0], REFERANS_KLASORU / f"{kid}.png")
                kayit["durum"] = "tamam"
            except Exception as e:  # bir karakter düşerse diğerleri sürer
                kayit["durum"] = f"hata: {type(e).__name__}: {e}"
        kayit["sure_sn"] = round(time.time() - t, 1)
        rapor["karakterler"][kid] = kayit
        rapor_yolu.write_text(json.dumps(rapor, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[referans] {kid}: {kayit['durum']} ({kayit['sure_sn']} sn)", flush=True)
    rapor_yolu.write_text(json.dumps(rapor, ensure_ascii=False, indent=2), encoding="utf-8")
    return rapor


# ---------------------------------------------------------------- referanslı kare (Qwen-Image-Edit)

def referansli_prompt(kare_prompt: str, refs: list[tuple[str, str]]) -> str:
    """refs: (karakter adı, _) sırası Picture 1..3 sırasıdır."""
    eslesme = "; ".join(f"{ad} is the person in Picture {i}" for i, (ad, _) in enumerate(refs, 1))
    return (f"{eslesme}. Keep each person's face, hair, age, body and clothing exactly as in their picture, "
            f"but place them in a completely new scene; do not copy the grey background or the reference pose. "
            f"New scene: {kare_prompt}")


def qwen_edit_is(kare: dict, gorsel_adlari: list[str], seed: int, loralar: list[dict] | None = None) -> dict:
    """Qwen-Image-Edit-2511: 1–3 referans görselden yeni kare (TextEncodeQwenImageEditPlus)."""
    q = QWEN_EDIT
    wf: dict = {
        "unet": {"class_type": "UNETLoader", "inputs": {"unet_name": q["unet"], "weight_dtype": "default"}},
        "clip": {"class_type": "CLIPLoader", "inputs": {"clip_name": q["clip"], "type": "qwen_image", "device": "default"}},
        "vae": {"class_type": "VAELoader", "inputs": {"vae_name": q["vae"]}},
    }
    model = "unet"
    if q.get("lora"):  # Lightning vb. (adim/cfg ona göre ayarlanmalı: 4 adım, cfg 1)
        wf["hiz_lora"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": [model, 0], "lora_name": q["lora"],
                                                                         "strength_model": 1.0}}
        model = "hiz_lora"
    wf["ms"] = {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": [model, 0], "shift": q["shift"]}}
    wf["cfgnorm"] = {"class_type": "CFGNorm", "inputs": {"model": ["ms", 0], "strength": 1.0}}
    gorseller = {}
    for i, ad in enumerate(gorsel_adlari[:AZAMI_REFERANS], 1):
        wf[f"ref_{i}"] = {"class_type": "LoadImage", "_meta": {"title": f"Referans {i}"}, "inputs": {"image": ad}}
        gorseller[f"image{i}"] = [f"ref_{i}", 0]
    wf["poz"] = {"class_type": "TextEncodeQwenImageEditPlus",
                 "inputs": {"clip": ["clip", 0], "vae": ["vae", 0], "prompt": kare["prompt"], **gorseller}}
    wf["neg"] = {"class_type": "TextEncodeQwenImageEditPlus",
                 "inputs": {"clip": ["clip", 0], "vae": ["vae", 0], "prompt": kare.get("negatif", ""), **gorseller}}
    wf["bos"] = {"class_type": "EmptySD3LatentImage", "inputs": {"width": q["genislik"], "height": q["yukseklik"],
                                                                 "batch_size": 1}}
    wf["ornek"] = {"class_type": "KSampler", "inputs": {"model": ["cfgnorm", 0], "positive": ["poz", 0],
                                                        "negative": ["neg", 0], "latent_image": ["bos", 0],
                                                        "seed": seed, "steps": q["adim"], "cfg": q["cfg"],
                                                        "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0}}
    wf["coz"] = {"class_type": "VAEDecode", "inputs": {"samples": ["ornek", 0], "vae": ["vae", 0]}}
    wf["kare_kaydet"] = {"class_type": "SaveImage", "inputs": {"filename_prefix": f"kare/shot_{kare['shot']:02d}",
                                                               "images": ["coz", 0]}}
    return wf


# ---------------------------------------------------------------- CLI

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="LoRA'sı olmayan karakterlere referans sayfası üret")
    ap.add_argument("proje", type=Path, help="proje klasörü (proje.json, lora_blueprint.json burada)")
    ap.add_argument("--bible", type=Path, help="varsayılan <proje>/bible.json")
    ap.add_argument("--karakter", nargs="+", help="yalnızca bu karakter id'leri")
    ap.add_argument("--comfy")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    yukle(a.proje)
    bible = json.loads((a.bible or a.proje / "bible.json").read_text(encoding="utf-8"))
    r = referanslari_uret(bible, a.karakter, a.comfy, a.seed, a.dry_run)
    for kid, k in r["karakterler"].items():
        print(f"  {kid:28s} {k.get('durum')}")
    return 1 if any(str(k.get("durum", "")).startswith("hata") for k in r["karakterler"].values()) else 0


if __name__ == "__main__":
    sys.exit(main())
