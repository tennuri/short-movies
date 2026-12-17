"""Video klipleri: her shot için LTX-2.5 (ComfyUI) klibi, storyboard karesi başlangıç karesi olarak.

h3_toplu_uret.py ring denemesi içindi (kaynak videonun sahne grupları, 127.0.0.1 ComfyUI). Bu betik
boru hattının shot listesini (shot_list.birlestir çıktısı) ve bible'ı okur, uzaktaki ComfyUI'a
(COMFY_URL, RunPod proxy) gönderir ve klipleri kurgu.py'nin aradığı adla indirir:
    <cikti>/shot_NN.mp4

Kare varsa (kare_uret.py çıktısı <kareler>/shot_NN.png) image-to-video, yoksa text-to-video.
LTX-2.5 sesi de üretir: diyalog `X says in Turkish: "..."` olarak prompt'a yazılır (dudak senkronu
ayrı aşama; bu sadece kaba ses).

    set COMFY_URL=https://<pod>-8188.proxy.runpod.net
    python video_uret.py b01/bolum_shots.json --bible bible.json --kareler b01/kareler --cikti b01/klipler
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
import sys
import time
from pathlib import Path

import karakter_kimlik
from kare_uret import SABLON, Comfy, _tek, _tip, lora_ekle, yer_tutucu

KLASOR = Path(__file__).parent
# LTX tırnak içindeki repliği bazen görüntüye yazı olarak basıyor (Kaşağı b01 shot 7): yazıyı negatife koy.
NEGATIF = ("text, letters, words, subtitles, captions, writing, watermark, logo, pc game, video game, cartoon, "
           "childish, toddler, chibi, oversized head, 3d render, cgi, anime, deformed hands, ugly")


# Tek LTX klibinin azami süresi (sn). Plan daha uzunsa klip bu süreyle üretilir, kurgu son kareyi dondurarak
# planı doldurur; kayıtta "kirpildi" yazar. 12 sn: gözlenen en uzun başarılı klip (Zoraki b01, 2026-11-27).
# Watcher proje.json "azami_klip_sn" alanından ayarlar; None = sınır yok.
AZAMI_KLIP_SN: float | None = 12


def klip_suresi(sh: dict) -> int:
    """LTX süresi tam saniye (kare = süre x 24 + 1); kurgu.py fazlasını kırpar."""
    s = max(2, math.ceil(sh["duration_s"]))
    return min(s, math.floor(AZAMI_KLIP_SN)) if AZAMI_KLIP_SN else s


# Proje dili (watcher proje.json "dil" alanından ayarlar). "en": replik İngilizce, tırnak içinde, LTX sesi üretir.
DIL = "tr"
# LTX 2.5 prompt skill'i (github.com/benjiyaya/LTX-2.5-Agent-Prompt-Skill, MIT; yerelde ltx_skill/):
# "en" projelerde her plan için video prompt'unu LLM bu skill'e göre yazar (6 parçalı düzyazı, replik tırnakta).
LTX_SKILL = KLASOR / "ltx_skill"
LTX_ISTEK = """You write ONE LTX 2.5 image-to-video prompt for one shot of a vertical 9:16 drama series, following the
skill below. The first frame image is already generated from the same shot; describe what happens next: motion,
performance, camera and sound. Output ONLY the prompt prose: one paragraph, present tense, no labels, no markdown.

Hard rules for this pipeline:
- Order: shot type -> scene/lighting -> character -> action -> camera movement -> audio.
- Re-identify every visible character by a short visual identifier (age, build, hair, wardrobe) from the shot data,
  because each clip is generated independently.
- If the shot has dialogue, the speaker says the line VERBATIM in English inside double quotes, with voice quality
  (e.g. 'He says in a low, calm voice, "..."'). If lip_sync is false or the speaker is not in frame, the line is heard
  from off-screen ('A rough male voice from off-screen says, "..."'). Never add any other spoken words.
- No dialogue in the shot: no one speaks; describe only ambient and action sounds.
- One dominant action. Length matches duration_s (2-4 s: 3-4 sentences, 5-8 s: 4-6, 9 s+: 6-8).
- No on-screen text, captions or subtitles. Everyone fully clothed; nothing sexual; violence non-graphic.
"""


def _ltx_sistem() -> str:
    parcalar = [LTX_ISTEK]
    for ad in ("SKILL.md", "references/single-shot-format.md"):
        yol = LTX_SKILL / ad
        if yol.exists():
            parcalar.append(f"\n# {ad}\n" + yol.read_text(encoding="utf-8"))
    return "\n".join(parcalar)


def ltx_promptlari(veri: dict, bible: dict, cikti: Path, numaralar: list[int] | None = None) -> dict[str, str]:
    """Her plan için skill'e göre LTX prompt'u (LLM, paralel); cikti/ltx_promptlari.json'da önbellek."""
    from concurrent.futures import ThreadPoolExecutor

    from llm import sor

    yol = cikti / "ltx_promptlari.json"
    onbellek = json.loads(yol.read_text(encoding="utf-8")) if yol.exists() else {}
    karakterler = {c["id"]: c for c in bible.get("characters", [])}
    import storyboard
    sistem = _ltx_sistem()

    def yaz(sh):
        veri_sh = {k: sh.get(k) for k in ("size", "angle", "movement", "action", "lighting", "audio", "dialogue",
                                          "voiceover", "lip_sync", "duration_s")}
        veri_sh["characters"] = [{"name": karakterler.get(k, {}).get("name", k),
                                  "visual": karakterler.get(k, {}).get("visual", "")} for k in sh.get("characters", [])]
        if sh.get("dialogue"):
            veri_sh["dialogue"] = dict(sh["dialogue"], speaker_name=karakterler.get(sh["dialogue"].get("speaker"), {})
                                       .get("name", sh["dialogue"].get("speaker")))
        veri_sh["setting"] = storyboard.SAHNE_MEKANI.get(sh.get("scene", "")) or next(
            (l["visual"] for l in bible.get("locations", []) if l["id"] == sh.get("location")), "")
        veri_sh["style"] = stil_ozeti(bible)
        metin, _ = sor(sistem, json.dumps(veri_sh, ensure_ascii=False, indent=1))
        return str(sh["shot"]), metin.strip().strip("`").strip()

    eksik = [sh for sh in veri["shots"] if str(sh["shot"]) not in onbellek
             and (not numaralar or sh["shot"] in numaralar)]
    with ThreadPoolExecutor(4) as h:
        for n, metin in h.map(yaz, eksik):
            onbellek[n] = metin
            yol.write_text(json.dumps(onbellek, ensure_ascii=False, indent=1), encoding="utf-8")
    return onbellek


def _cumle(p: str) -> str:
    p = p.strip()
    return p if p.endswith((".", '"', "!", "?", ":")) else p + "."


def stil_ozeti(bible: dict, azami: int = 2) -> str:
    """Bible style alanı uzun; ilk birkaç cümlesi görünüşü taşır."""
    cumleler = [c.strip() for c in bible.get("style", "").replace("\n", " ").split(". ") if c.strip()]
    return ". ".join(cumleler[:azami])


def video_promptu(sh: dict, bible: dict) -> str:
    karakterler = {c["id"]: c for c in bible.get("characters", [])}
    mekanlar = {l["id"]: l for l in bible.get("locations", [])}
    p = [f"{sh['size']}, {sh['angle']}, {sh['movement']}.", sh["action"]]
    for kid in sh.get("characters", []):
        c = karakterler.get(kid)
        if c and c.get("visual"):
            p.append(f"{c['name']}: {c['visual']}")
    m = mekanlar.get(sh.get("location"))
    import storyboard
    if storyboard.SAHNE_MEKANI.get(sh.get("scene", "")):
        p.append(f"Setting: {storyboard.SAHNE_MEKANI[sh['scene']]}")
    elif m and m.get("visual"):
        p.append(f"Setting: {m['visual']}")
    if sh.get("lighting"):
        p.append(f"Lighting: {sh['lighting']}")
    d = sh.get("dialogue") or {}
    if d.get("line") and DIL != "en" and not sh.get("lip_sync"):
        pass  # ekran dışı / iç ses: metin TTS ile (seslendirme.py) verilir; karakterin dudakları oynamasın
    elif d.get("line"):
        ad = karakterler.get(d.get("speaker"), {}).get("name", d.get("speaker", ""))
        # Tırnak içindeki replik metni LTX'te görüntüye yazı olarak basılıyordu (Kaşağı b01 shot 7, iki kez);
        # metin altyazıda zaten var, prompt'a yalnızca konuşma eylemi ve tonu yazılır.
        ton = f", {d['ton']}" if d.get("ton") else ""
        if DIL == "en":  # İngilizce: replik tırnak içinde, LTX konuşmayı kendisi seslendirir
            p.append(f'{ad} says{ton}: "{d["line"]}"; no written words anywhere in frame')
        else:
            p.append(f"{ad} speaks a short line in Turkish{ton}, lips moving clearly; no written words anywhere in frame")
    if sh.get("voiceover"):
        p.append(f'A narrator\'s voice says in Turkish, off-screen: "{sh["voiceover"]}"')
    if sh.get("audio"):
        p.append(f"Audio: {sh['audio']}")
    if bible.get("style"):
        p.append(f"Style: {stil_ozeti(bible)}")
    p.append("Vertical 9:16. No text, subtitles, logos or watermarks.")
    return " ".join(_cumle(x) for x in p if x)


def sablonu_hazirla(wf: dict) -> dict:
    adres = {
        "prompt": _tek(wf, "PrimitiveStringMultiline", "Prompt"),
        "gorsel": _tek(wf, "LoadImage"),
        "t2v": _tek(wf, "PrimitiveBoolean", "Switch to Text to Video?"),
        "sure": _tek(wf, "PrimitiveInt", "Duration"),
        "genislik": _tek(wf, "PrimitiveInt", "Width"),
        "yukseklik": _tek(wf, "PrimitiveInt", "Height"),
        "seed": _tip(wf, "RandomNoise"),
        "kayit": _tek(wf, "SaveVideo"),
        "unet": _tek(wf, "UNETLoader"),
        "ilk_kare": _tip(wf, "LTXVImgToVideoInplace"),
        "negatif": [k for k in _tip(wf, "CLIPTextEncode") if isinstance(wf[k]["inputs"].get("text"), str)],
    }
    for k in _tip(wf, "PrimitiveBoolean", "Boolean (Enable Prompt Enhance)"):
        wf[k]["inputs"]["value"] = False
    return adres


def is_olustur(sablon: dict, adres: dict, sh: dict, prompt: str, gorsel_adi: str, i2v: bool, seed: int,
               on_ek: str) -> dict:
    wf = copy.deepcopy(sablon)
    wf[adres["prompt"]]["inputs"]["value"] = prompt
    for k in adres["negatif"]:
        wf[k]["inputs"]["text"] = NEGATIF
    wf[adres["gorsel"]]["inputs"]["image"] = gorsel_adi
    wf[adres["t2v"]]["inputs"]["value"] = not i2v
    wf[adres["sure"]]["inputs"]["value"] = klip_suresi(sh)
    for i, k in enumerate(adres["seed"]):
        wf[k]["inputs"]["noise_seed"] = seed + i
    wf[adres["kayit"]]["inputs"]["filename_prefix"] = f"{on_ek}/shot_{sh['shot']:02d}"
    # Tür LoRA'ları + plandaki LoRA'lı karakterlerin LoRA'ları (LoRA'sız karakterler ilk kareden, referanstan gelir)
    lora_ekle(wf, adres["unet"], karakter_kimlik.plan_loralari(sh))
    return wf


MULTISHOT_BOYUT = (704, 1280)  # genişlik, yükseklik: 9:16 dikey reels (yatay denemede (1280, 704) kullanıldı)
MULTISHOT_SURE = (4, 12)       # grup klibinin süre aralığı (sn); 2 sn'lik plana 6 sn klip GPU'nun üçte birini boşa harcıyordu


def son_kare(klip: Path, cikti: Path) -> Path | None:
    """Klibin son karesini PNG olarak çıkarır (sonraki grubun ilk karesi)."""
    import subprocess

    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-sseof", "-0.1", "-i", str(klip), "-frames:v", "1",
                        "-update", "1", str(cikti)], capture_output=True, text=True)
    return cikti if r.returncode == 0 and cikti.exists() else None


def uret_multishot(veri: dict, bible: dict, cikti: Path, comfy_url: str | None = None, seed: int = 2025,
                   sablon_yolu: Path = SABLON, azami_grup: int | None = None, dry_run: bool = False,
                   ustune_yaz: bool = False, boyut: tuple[int, int] | None = None,
                   ceviri: dict[str, str] | None = None, duzen: dict[str, str] | None = None,
                   devam_kare: bool = True, devam_gucu: float = 0.80,
                   derinlik_kok: Path | None = None, derinlik_gucu: float = 1.0,
                   acilis: Path | None = None, acilis_gucu: float = 0.80) -> dict:
    """Ardışık 3-4 planı tek T2V klibine toplar (multishot.py): yüz, set ve ışık klip içinde kendiliğinden tutarlı kalır
    ve kesmeler doğal olur. Klipler grup_NN.mp4; kayıt klipler/multishot.json. kurgu.py bu kaydı okur."""
    import multishot
    from acilis_kare import adli_kopya, esya_tarifi

    sablon = json.loads(sablon_yolu.read_text(encoding="utf-8"))
    adres = sablonu_hazirla(sablon)
    cikti.mkdir(parents=True, exist_ok=True)
    comfy = None if dry_run else Comfy(comfy_url or os.environ.get("COMFY_URL", "http://127.0.0.1:8188"))
    on_ek = f"{veri.get('dizi_id', 'dizi')}_b{int(veri.get('ep', 0)):02d}"
    kayit_yolu = cikti / "multishot.json"
    kayit = json.loads(kayit_yolu.read_text(encoding="utf-8")) if kayit_yolu.exists() else {"gruplar": {}}
    gr = multishot.olustur(veri, bible, None, ceviri, duzen)
    gr = gr[:azami_grup] if azami_grup else gr
    genislik, yukseklik = boyut or MULTISHOT_BOYUT
    toplam = 0.0
    for g in gr:
        hedef = cikti / f"grup_{g['grup']:02d}.mp4"
        if hedef.exists() and not ustune_yaz:
            continue
        sure = max(MULTISHOT_SURE[0], min(MULTISHOT_SURE[1], math.ceil(g["sure_s"] + 0.4)))
        wf = copy.deepcopy(sablon)
        # LoRA'sı olan karakterler: grubun bütün planlarındaki karakter LoRA'ları + tetikleyicileri
        kisiler = {"shot": g["grup"], "characters": list(dict.fromkeys(
            c for x in veri["shots"] if x["shot"] in g["shots"] for c in x.get("characters", [])))}
        karakter_loralari = karakter_kimlik.plan_loralari(kisiler)
        # Eşya tarifi gruplamadan sonra eklenir: prompt uzunluğu grup bölünmesini değiştirmesin
        g = dict(g, prompt=esya_tarifi(karakter_kimlik.tetik_ekle(g["prompt"], kisiler, bible)))
        # Kısa tarif kıyafeti atıyordu: klip içinde sonradan beliren kişi başka kıyafetle geliyordu
        for c in bible.get("characters", []):
            if c["id"] in kisiler["characters"] and c.get("visual"):
                tam = karakter_kimlik.gorunus(c)
                g["prompt"] = g["prompt"].replace(f" is {multishot.kisa_tarif(c['visual'])}", f" is {tam[0].lower()}{tam[1:]}", 1)
        lora_ekle(wf, adres["unet"], karakter_loralari)
        wf[adres["prompt"]]["inputs"]["value"] = g["prompt"]
        for k in adres["negatif"]:
            wf[k]["inputs"]["text"] = NEGATIF
        # Aynı sahnenin önceki grubu varsa son karesi ilk kare olur (I2V): karakter yeri, mesafe ve nesneler taşınır
        onceki = gr[g["grup"] - 2] if g["grup"] >= 2 else None
        onceki_klip = cikti / f"grup_{onceki['grup']:02d}.mp4" if onceki else None
        # Blender derinlik rehberi (derinlik.py): varsa grup T2V + Union Control IC-LoRA, 640x1152 (kamera yolunu ve yerleşimi
        # derinlik taşır; son kareden devam ve derinlik birlikte denenmedi)
        rehber = None
        if derinlik_kok:
            import derinlik

            planlar = [x for x in veri["shots"] if x["shot"] in g["shots"] and x.get("scene") == g["scene"]]
            kare_kl = Path(derinlik_kok) / g["scene"] / "derinlik"
            if planlar and all((kare_kl / f"{x['scene']}_{x['shot']:02d}" / "0001.png").exists() for x in planlar):
                rehber = cikti / "derinlik_grup" / f"grup_{g['grup']:02d}_derinlik.mp4"
                if not rehber.exists():
                    derinlik.grup_videosu(planlar, kare_kl, rehber, sure)
        devam = bool(devam_kare and onceki and onceki["scene"] == g["scene"] and onceki_klip.exists()
                     and multishot.devam_uyar(onceki["son_plan"], g["ilk_plan"]) and not dry_run and not rehber)
        # Referanslı açılış karesi (acilis_kare.py) varsa önceki son kareye yeğlenir: karakter kimliği referanstan gelir
        acilis_png = acilis / f"grup_{g['grup']:02d}.png" if acilis and not rehber else None
        if acilis_png and not acilis_png.exists():
            acilis_png = None
        if acilis_png:
            devam = False
        wf[adres["t2v"]]["inputs"]["value"] = not (devam or acilis_png)
        if acilis_png:
            for k in adres["ilk_kare"]:
                wf[k]["inputs"]["strength"] = min(float(wf[k]["inputs"]["strength"]), acilis_gucu)
        if devam:  # strength 1'de model ilk kareye kilitlenir (kesit/hareket yok); düşük güçte kişi/yer/ışık kalır, kesebilir
            for k in adres["ilk_kare"]:
                wf[k]["inputs"]["strength"] = min(float(wf[k]["inputs"]["strength"]), devam_gucu)
        wf[adres["sure"]]["inputs"]["value"] = sure
        if rehber:
            wf[adres["genislik"]]["inputs"]["value"], wf[adres["yukseklik"]]["inputs"]["value"] = derinlik.GENISLIK, derinlik.YUKSEKLIK
        else:
            wf[adres["genislik"]]["inputs"]["value"] = genislik
            wf[adres["yukseklik"]]["inputs"]["value"] = yukseklik
        for i, k in enumerate(adres["seed"]):
            wf[k]["inputs"]["noise_seed"] = seed + g["grup"] * 10 + i
        wf[adres["kayit"]]["inputs"]["filename_prefix"] = f"{on_ek}/grup_{g['grup']:02d}"
        k0 = dict({k: v for k, v in g.items() if k not in ("ilk_plan", "son_plan", "planlar")}, klip_sure_s=sure, boyut=[genislik, yukseklik], lora=[l["dosya"] for l in karakter_loralari],
                  kip="i2v-acilis" if acilis_png else "i2v-devam" if devam else ("t2v-derinlik" if rehber else "t2v"))
        t = time.time()
        if dry_run:
            (cikti / f"grup_{g['grup']:02d}_workflow.json").write_text(json.dumps(wf, ensure_ascii=False, indent=1),
                                                                        encoding="utf-8")
            k0["durum"] = "dry-run"
        else:
            try:
                kare = son_kare(onceki_klip, cikti / f"grup_{g['grup']:02d}_ilk_kare.png") if devam else None
                ad = comfy.yukle(adli_kopya(acilis_png, acilis) if acilis_png else kare or yer_tutucu(cikti))
                wf[adres["gorsel"]]["inputs"]["image"] = ad
                if rehber:
                    derinlik.rehber_ekle(wf, comfy.yukle(rehber), derinlik_gucu)
                dosyalar = comfy.calistir(wf, bekleme=1800)
                videolar = [d for d in dosyalar if d["filename"].lower().endswith((".mp4", ".webm", ".mov"))]
                cikis_v = [d for d in videolar if d.get("type", "output") == "output"
                           and d.get("subfolder", "").startswith(on_ek)]  # LoadVideo önizlemesi (rehberin kendisi) alınmasın
                videolar = cikis_v or videolar or dosyalar
                if not videolar:
                    raise RuntimeError("ComfyUI video döndürmedi")
                comfy.indir(videolar[0], hedef)
                k0["durum"] = "tamam"
            except Exception as e:
                k0["durum"] = f"hata: {type(e).__name__}: {e}"
        k0["gpu_sn"] = round(time.time() - t, 1)
        toplam += k0["gpu_sn"]
        kayit["gruplar"][str(g["grup"])] = k0
        kayit_yolu.write_text(json.dumps(kayit, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[multishot] grup {g['grup']} planlar {g['shots']} {sure} sn: {k0['durum']} ({k0['gpu_sn']} sn)", flush=True)
    kayit["son_calisma_gpu_sn"] = round(toplam, 1)
    kayit_yolu.write_text(json.dumps(kayit, ensure_ascii=False, indent=2), encoding="utf-8")
    return kayit


def uret(veri: dict, bible: dict, cikti: Path, kareler: Path | None = None, comfy_url: str | None = None,
         seed: int = 1000, numaralar: list[int] | None = None, sablon_yolu: Path = SABLON,
         dry_run: bool = False, ustune_yaz: bool = False, duzeltme: dict[int, str] | None = None,
         tur: dict[int, int] | None = None) -> dict:
    """duzeltme: {shot: jüri notu}, yeniden üretimde prompt'a eklenir. tur: {shot: kaçıncı yeniden üretim},
    tohumu değiştirir (aynı tohum aynı klibi verir)."""
    sablon = json.loads(sablon_yolu.read_text(encoding="utf-8"))
    adres = sablonu_hazirla(sablon)
    cikti.mkdir(parents=True, exist_ok=True)
    comfy = None if dry_run else Comfy(comfy_url or os.environ.get("COMFY_URL", "http://127.0.0.1:8188"))
    on_ek = f"{veri.get('dizi_id', 'dizi')}_b{int(veri.get('ep', 0)):02d}"
    rapor_yolu = cikti / "klipler.json"
    rapor = json.loads(rapor_yolu.read_text(encoding="utf-8")) if rapor_yolu.exists() else {"klipler": {}}
    toplam_gpu = 0.0
    # GPU boşta beklemesin: prompt'lar baştan, paralel yazılır
    hazir = ltx_promptlari(veri, bible, cikti, numaralar) if DIL == "en" and not dry_run else {}
    for sh in veri["shots"]:
        n = sh["shot"]
        if numaralar and n not in numaralar:
            continue
        hedef = cikti / f"shot_{n:02d}.mp4"
        if hedef.exists() and not ustune_yaz:
            continue
        kare = kareler / f"shot_{n:02d}.png" if kareler else None
        i2v = bool(kare and kare.exists())
        prompt = karakter_kimlik.tetik_ekle(hazir.get(str(n)) or video_promptu(sh, bible), sh, bible)
        if (duzeltme or {}).get(n):
            prompt = f"{prompt} Correction from review of the previous take: {duzeltme[n]}"
        seed_n = seed + n + 1000 * (tur or {}).get(n, 0)
        kayit = {"kip": "i2v" if i2v else "t2v", "sure_s": klip_suresi(sh), "prompt": prompt,
                 "lora": [l["dosya"] for l in karakter_kimlik.plan_loralari(sh)]}
        if (tur or {}).get(n):
            kayit["yeniden_uretim"] = tur[n]
        if kayit["sure_s"] < sh["duration_s"]:
            kayit["kirpildi"] = f"plan {sh['duration_s']:g} sn, klip {kayit['sure_s']} sn (azami_klip_sn); kurgu son kareyi dondurur"
            print(f"[video] UYARI shot {n}: {kayit['kirpildi']}", flush=True)
        t = time.time()
        if dry_run:
            wf = is_olustur(sablon, adres, sh, prompt, kare.name if i2v else "yer_tutucu.png", i2v, seed_n, on_ek)
            (cikti / f"shot_{n:02d}_workflow.json").write_text(json.dumps(wf, ensure_ascii=False, indent=1),
                                                               encoding="utf-8")
            kayit["durum"] = "dry-run"
        else:
            try:
                ad = comfy.yukle(kare if i2v else yer_tutucu(cikti))
                wf = is_olustur(sablon, adres, sh, prompt, ad, i2v, seed_n, on_ek)
                dosyalar = comfy.calistir(wf, bekleme=1200)
                videolar = [d for d in dosyalar if d["filename"].lower().endswith((".mp4", ".webm", ".mov"))] or dosyalar
                if not videolar:
                    raise RuntimeError("ComfyUI video döndürmedi")
                comfy.indir(videolar[0], hedef)
                kayit["durum"] = "tamam"
            except Exception as e:
                kayit["durum"] = f"hata: {type(e).__name__}: {e}"
        kayit["gpu_sn"] = round(time.time() - t, 1)
        toplam_gpu += kayit["gpu_sn"]
        rapor["klipler"][str(n)] = kayit
        rapor_yolu.write_text(json.dumps(rapor, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[video] shot {n:2d} {kayit['kip']} {kayit['sure_s']} sn: {kayit['durum']} ({kayit['gpu_sn']} sn)", flush=True)
    rapor["son_calisma_gpu_sn"] = round(toplam_gpu, 1)
    rapor_yolu.write_text(json.dumps(rapor, ensure_ascii=False, indent=2), encoding="utf-8")
    return rapor


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Shot başına LTX-2.5 video klibi")
    ap.add_argument("shots", type=Path)
    ap.add_argument("--bible", type=Path, required=True)
    ap.add_argument("--kareler", type=Path)
    ap.add_argument("--cikti", type=Path, required=True)
    ap.add_argument("--comfy")
    ap.add_argument("--seed", type=int, default=1000)
    ap.add_argument("--shot", type=int, nargs="+")
    ap.add_argument("--sablon", type=Path, default=SABLON)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--ustune-yaz", action="store_true", help="var olan klipleri yeniden üret")
    ap.add_argument("--proje", type=Path, help="proje klasörü: karakter LoRA'ları (proje.json)")
    a = ap.parse_args(argv)
    if a.proje:
        karakter_kimlik.yukle(a.proje)
    oku = lambda p: json.loads(p.read_text(encoding="utf-8"))  # noqa: E731
    try:
        r = uret(oku(a.shots), oku(a.bible), a.cikti, a.kareler, a.comfy, a.seed, a.shot, a.sablon, a.dry_run,
                 a.ustune_yaz)
    except Exception as e:
        print(f"DURDU: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    hatali = [n for n, k in r["klipler"].items() if k["durum"].startswith("hata")]
    print(f"{len(r['klipler'])} klip kaydı, {len(hatali)} hata, bu çalışmada GPU {r['son_calisma_gpu_sn']} sn")
    return 1 if hatali else 0


if __name__ == "__main__":
    sys.exit(main())
