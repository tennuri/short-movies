"""Müzik ve SFX üretimi: muzik_plani.json'daki girişleri ComfyUI'da açık modellerle üretir.

  - müzik: ACE-Step v1 3.5B (Apache-2.0). Etiketler muzik_plani'ndan, söz yok ("[instrumental]").
  - sfx  : Stable Audio Open 1.0 (Stability AI Community License) + T5-base metin kodlayıcı.
Model dosyaları network volume'da: ComfyUI/models/checkpoints ve models/text_encoders (MODELLER, `kurulum_komutu`).
Çıktılar <cikti>/m1.flac, s1.flac ...; rapor <cikti>/ses.json.

    set COMFY_URL=https://<pod>-8188.proxy.runpod.net
    python ses_uret.py b01/muzik_plani.json --cikti b01/ses
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from kare_uret import Comfy

MODELLER = {
    "ace_step": ("checkpoints/ace_step_v1_3.5b.safetensors",
                 "https://huggingface.co/Comfy-Org/ACE-Step_ComfyUI_repackaged/resolve/main/all_in_one/ace_step_v1_3.5b.safetensors"),
    "stable_audio": ("checkpoints/stable-audio-open-1.0.safetensors",
                     "https://huggingface.co/stabilityai/stable-audio-open-1.0/resolve/main/model.safetensors"),
    "t5_base": ("text_encoders/t5-base.safetensors",
                "https://huggingface.co/google-t5/t5-base/resolve/main/model.safetensors"),
}
MODEL_KOK = "/workspace/runpod-slim/ComfyUI/models"


def kurulum_komutu() -> str:
    """Pod'da arka planda çalıştırılacak indirme komutu (HF token /workspace/.hf/token; stable-audio gated)."""
    satirlar = ['T=$(cat /workspace/.hf/token 2>/dev/null)']
    for yol, url in MODELLER.values():
        hedef = f"{MODEL_KOK}/{yol}"
        satirlar.append(f'[ -s {hedef} ] || (mkdir -p $(dirname {hedef}) && wget -q -c --header="Authorization: Bearer $T" '
                        f'-O {hedef}.part "{url}" && mv {hedef}.part {hedef})')
    return " ; ".join(satirlar)


def ace_step_is(etiketler: str, saniye: float, seed: int, on_ek: str) -> dict:
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "ace_step_v1_3.5b.safetensors"}},
        "2": {"class_type": "TextEncodeAceStepAudio",
              "inputs": {"clip": ["1", 1], "tags": etiketler, "lyrics": "[instrumental]", "lyrics_strength": 0.99}},
        "3": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["2", 0]}},
        "4": {"class_type": "EmptyAceStepLatentAudio", "inputs": {"seconds": round(saniye, 2), "batch_size": 1}},
        "5": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["1", 0], "shift": 5.0}},
        "6": {"class_type": "KSampler", "inputs": {"model": ["5", 0], "positive": ["2", 0], "negative": ["3", 0],
                                                   "latent_image": ["4", 0], "seed": seed, "steps": 50, "cfg": 5.0,
                                                   "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0}},
        "7": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["6", 0], "vae": ["1", 2]}},
        "8": {"class_type": "SaveAudio", "inputs": {"audio": ["7", 0], "filename_prefix": on_ek}},
    }


def stable_audio_is(prompt: str, saniye: float, seed: int, on_ek: str) -> dict:
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "stable-audio-open-1.0.safetensors"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "t5-base.safetensors", "type": "stable_audio"}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": "music, melody, speech, voice, low quality"}},
        "5": {"class_type": "EmptyLatentAudio", "inputs": {"seconds": round(max(1.0, saniye), 2), "batch_size": 1}},
        "6": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "positive": ["3", 0], "negative": ["4", 0],
                                                   "latent_image": ["5", 0], "seed": seed, "steps": 50, "cfg": 5.0,
                                                   "sampler_name": "dpmpp_3m_sde_gpu", "scheduler": "exponential",
                                                   "denoise": 1.0}},
        "7": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["6", 0], "vae": ["1", 2]}},
        "8": {"class_type": "SaveAudio", "inputs": {"audio": ["7", 0], "filename_prefix": on_ek}},
    }


def dugum_kontrol(comfy: Comfy) -> list[str]:
    """Pod'daki ComfyUI'da gereken düğümler var mı (sürüm farkı erken yakalansın)."""
    gerek = {"TextEncodeAceStepAudio", "EmptyAceStepLatentAudio", "EmptyLatentAudio", "VAEDecodeAudio", "SaveAudio",
             "ModelSamplingSD3", "ConditioningZeroOut", "CLIPLoader"}
    mevcut = set(json.load(comfy._istek("/object_info")))
    return sorted(gerek - mevcut)


def uret(plan: dict, cikti: Path, comfy_url: str | None = None, seed: int = 7, ustune_yaz: bool = False) -> dict:
    comfy = Comfy(comfy_url or os.environ.get("COMFY_URL", "http://127.0.0.1:8188"))
    eksik = dugum_kontrol(comfy)
    if eksik:
        raise RuntimeError(f"ComfyUI'da eksik düğümler: {eksik}")
    cikti.mkdir(parents=True, exist_ok=True)
    rapor_yolu = cikti / "ses.json"
    rapor = json.loads(rapor_yolu.read_text(encoding="utf-8")) if rapor_yolu.exists() else {}
    isler = [("muzik", m, ace_step_is(m["etiketler"], m["son_s"] - m["bas_s"] + 1.0, seed + i, f"ses/{m['id']}"))
             for i, m in enumerate(plan.get("muzik", []))]
    # SFX promptu sabit ön ek alır: tek, kuru, kayıt gibi ses (müzik değil)
    isler += [("sfx", s, stable_audio_is(f"{s['prompt']}, isolated sound effect, foley recording, no music",
                                          s["sure_s"] + 0.5, seed + 100 + i, f"ses/{s['id']}"))
              for i, s in enumerate(plan.get("sfx", []))]
    for tur, giris, wf in isler:
        hedef = cikti / f"{giris['id']}.flac"
        if hedef.exists() and not ustune_yaz:
            continue
        t = time.time()
        try:
            dosyalar = comfy.calistir(wf, bekleme=900)
            if not dosyalar:
                raise RuntimeError("ComfyUI ses döndürmedi")
            comfy.indir(dosyalar[0], hedef)
            durum = "tamam"
        except Exception as e:
            durum = f"hata: {type(e).__name__}: {str(e)[:300]}"
        rapor[giris["id"]] = {"tur": tur, "dosya": hedef.name, "durum": durum, "gpu_sn": round(time.time() - t, 1)}
        rapor_yolu.write_text(json.dumps(rapor, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[ses] {tur:5s} {giris['id']:4s} {durum} ({rapor[giris['id']]['gpu_sn']} sn)", flush=True)
    return rapor


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Müzik (ACE-Step) + SFX (Stable Audio Open) üretimi")
    ap.add_argument("plan", type=Path)
    ap.add_argument("--cikti", type=Path, required=True)
    ap.add_argument("--comfy")
    ap.add_argument("--kurulum", action="store_true", help="pod'da çalıştırılacak model indirme komutunu yaz")
    a = ap.parse_args(argv)
    if a.kurulum:
        print(kurulum_komutu())
        return 0
    r = uret(json.loads(a.plan.read_text(encoding="utf-8")), a.cikti, a.comfy)
    hatali = [k for k, v in r.items() if v["durum"].startswith("hata")]
    print(f"{len(r)} ses, {len(hatali)} hata")
    return 1 if hatali else 0


if __name__ == "__main__":
    sys.exit(main())
