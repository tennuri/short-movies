"""Multishot açılış kareleri: karakter referansını (referanslar/<id>.png) multishot kliplerine taşır.

Multishot'ta plan başına kare yoktur; klip ya önceki klibin son karesinden sürer ya da saf metinden (T2V) başlar.
Saf metinden başlayan klipte ve sahneye yeni giren karakterde yüz/kıyafet yalnızca metne kalıyordu. Burada o grupların
ilk karesi Qwen-Image-Edit ile referans sayfalarından üretilir, video_uret.uret_multishot onu ilk kare yapar:
  - önceki gruptan sürmeyen grup (sahne başı, ortak karakteri olmayan geçiş),
  - ilk planında, önceki klibin son planında bulunmayan bir kişi olan grup (son kare onun yüzünü taşıyamaz; metinden
    üretilince başka biri oluyor ve yanlış kişi sonraki kliplere devrediyordu: Kaşağı b01 grup 6-9, 2026-12-16).
İlk planı yüzsüz detay (insert) olan sürmeyen grupta kare yine üretilir; sonraki planlardaki kişiler metinden tarif edilir.
Sahnenin ilk karesini mekân referansı vermek denendi: model o kareyi içindeki kişilerle olduğu gibi kopyaladı (Kaşağı
b01, 2026-12-16); mekân metinle tarif edilir. LoRA'lı karakterlere referans
verilmez: kimlikleri video iş akışındaki LoRA'dan gelir.

Çıktı: <bolum>/acilis/grup_NN.png + acilis.json. Var olan karenin üstüne yazılmaz; beğenilmeyeni silip yeniden koşun.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import karakter_kimlik
import multishot

HAYVAN = ("horse", "dog", "cat", "donkey", "mule", "cow", "sheep", "goat")


# Edit modeli ölçek adını tek başına uygulamıyor (orta plan geniş çıkıyordu): çerçevede ne görüneceği açıkça yazılır
KADRAJ = {"close-up": "the face fills most of the frame, head and shoulders only, background out of focus",
          "extreme close-up": "only part of the face fills the frame", "insert": "tight detail of the hands and the object",
          "medium close-up": "framed from the chest up, people large in the frame",
          "medium shot": "framed from the waist up, people large in the frame",
          "over-the-shoulder": "framed from the chest up over one person's shoulder",
          "medium wide shot": "framed from the knees up", "wide shot": "full figures with the place around them"}
KADRAJ_GENEL = "people large in the frame"
# "curry comb" tırmık/çatal olarak çiziliyordu
KASAGI = "curry comb (a small palm-sized oval metal horse grooming brush with short teeth, held flat in one hand)"
YAKIN = ("insert", "close-up", "extreme close-up")


def _karede(ilk: dict, adlar: dict[str, str]) -> list[str]:
    """Açılış karesinde görünecek karakterler. Yakın planda listede sahnedeki herkes olabiliyor; yalnızca eylemde adı
    geçenler alınır (yoksa yüz planına üç kişi sıkışıyor). Hiçbiri geçmiyorsa liste olduğu gibi kalır."""
    kisiler = list(dict.fromkeys(ilk.get("characters", [])))
    if ilk.get("size") not in YAKIN:
        return kisiler
    eylem = ilk.get("action", "")

    def gecer(kid):
        ad = adlar.get(kid, "")
        kalip = re.escape(ad) if ad and ad.isascii() else r"the (?:child|boy|narrator)"
        return re.search(rf"\b{kalip}\b", eylem, re.I)

    return [k for k in kisiler if gecer(k)] or kisiler


def acilis_plani(g: dict) -> dict:
    """Karenin çizileceği plan. Grup yüzsüz detayla açılıp sonra bir yüze kesiyorsa kare o kişiyi de göstermeli; yoksa
    LTX kişiyi uyduruyor ya da hiç göstermiyor (Kaşağı b01 grup 6 ve 19). Detay orta plana çevrilir."""
    ilk = g["ilk_plan"]
    yuzlu = next((s for s in g.get("planlar", []) if s.get("size") != "insert" and s.get("characters")), None)
    if ilk.get("size") != "insert" or not yuzlu:
        return ilk
    kisiler = list(dict.fromkeys(yuzlu["characters"] + ilk.get("characters", [])))
    return dict(ilk, size="medium shot", characters=kisiler,
                action=re.sub(r"\s*Only [^.]*visible[^.]*\.?", "", ilk["action"]).rstrip(". ") + ". " + yuzlu["action"])


def acilis_gruplari(gruplar: list[dict], bible: dict | None = None) -> dict[int, dict]:
    """grup no -> {"referans": [karakter id]}."""
    sonuc: dict[int, dict] = {}
    hayvanlar = {c["id"] for c in (bible or {}).get("characters", []) if hayvan_mi(c)}
    adlar = {c["id"]: c["name"] for c in (bible or {}).get("characters", [])}
    for i, g in enumerate(gruplar):
        sahne, ilk = g.get("scene"), acilis_plani(g)
        onceki = gruplar[i - 1] if i else None
        surer = bool(onceki and onceki.get("scene") == sahne and multishot.devam_uyar(onceki["son_plan"], ilk))
        refli = [k for k in _karede(ilk, adlar) if karakter_kimlik.kip(k) == "referans"]
        son_karede = set(_karede(onceki["son_plan"], adlar)) if surer else set()
        yeni = [k for k in refli if k not in son_karede]
        if refli and (not surer or any(k not in hayvanlar for k in yeni)):
            # Üç görsel sınırı: önce yeni gelenler, kişiler hayvanlardan önce
            sira = sorted(refli, key=lambda k: (k in hayvanlar, k not in yeni))
            sonuc[g["grup"]] = {"referans": sira[:karakter_kimlik.AZAMI_REFERANS]}
    return sonuc


def acilis_promptu(g: dict, secim: dict, bible: dict, duzen: dict[str, str] | None = None) -> str:
    kar = {c["id"]: c for c in bible.get("characters", [])}
    ilk = acilis_plani(g)
    parcalar = []
    for i, kid in enumerate(secim["referans"], 1):
        ne = "horse or animal" if hayvan_mi(kar[kid]) else "person"
        parcalar.append(f"{multishot._ad(kar[kid])} is the {ne} in Picture {i}; keep the same face, hair, age, body "
                        f"and clothing exactly")
    if secim["referans"]:
        parcalar.append("Place them in a completely new scene; do not copy the grey studio background or the standing pose")
    for kid in _karede(ilk, {k: c["name"] for k, c in kar.items()}):  # referansı olmayan (ör. LoRA'lı) karakter: metin tarifi
        if kid in kar and kid not in secim["referans"]:
            parcalar.append(f"{multishot._ad(kar[kid])} is {multishot.kisa_tarif(kar[kid].get('visual', ''))}")
    mekan = next((m.get("visual", "") for m in bible.get("locations", []) if m["id"] == ilk.get("location")), "")
    sahne = (f"New scene, one candid documentary photograph of the very first moment, vertical 9:16, {ilk['size']} at "
             f"{ilk['angle']}, {KADRAJ.get(ilk['size'], KADRAJ_GENEL)}. {ilk['action'].strip().rstrip('.')}. Lighting: {ilk.get('lighting', '').strip().rstrip('.')}")
    genis = ilk["size"] in multishot.GENIS
    if mekan and not genis:  # uzun mekân ve yerleşim tarifi orta planı genişe çeviriyor: yalnızca mekânın adı
        mekan = re.split(r"[:,]", mekan)[0]
    if mekan and ilk["size"] not in YAKIN:
        sahne += f". Location: {mekan.strip().rstrip('.')}"
    yer = multishot.duzen_bul(duzen, g.get("scene") or "", ilk["shot"])
    # Düzen metni karedekilerden birini "off-frame" sayıyorsa eylemle çelişir (Kaşağı b01 grup 22)
    if yer and genis and "off-frame" not in yer:
        sahne += f". Staging: {yer.strip().rstrip('.')}"
    sahne = re.sub(r",? shaking (?:his|her) head", "", sahne)  # tek karede "elleriyle başını tutan" poz çıkıyordu
    if not genis:
        sahne += f". Camera close to the people, {KADRAJ.get(ilk['size'], KADRAJ_GENEL)}; feet are out of frame"
    sahne += (". Only the people named here, each of them once; nobody else. Photorealistic live-action film still, natural "
              "skin texture, no collage, no split screen, no text")
    metin = ". ".join(parcalar + [sahne]) + "."
    metin = re.sub(r",? (?:a dung heap and )?a pitchfork(?: rests by the dung heap)?", "", metin, flags=re.I)
    metin = esya_tarifi(metin)
    return multishot.duzelt(metin, [kar[k] for k in ilk.get("characters", []) if k in kar])


def esya_tarifi(metin: str) -> str:
    return re.sub(r"\bcurry comb\b", KASAGI, metin, count=1, flags=re.I)


def hayvan_mi(c: dict) -> bool:
    return any(h in (c.get("visual") or "").lower().split(",")[0].split() for h in HAYVAN)


def uret(gruplar: list[dict], bible: dict, cikti: Path, comfy_url: str | None = None, seed: int = 4100,
         duzen: dict[str, str] | None = None, dry_run: bool = False) -> dict:
    import storyboard
    from kare_uret import Comfy

    cikti.mkdir(parents=True, exist_ok=True)
    yol = cikti / "acilis.json"
    rapor = json.loads(yol.read_text(encoding="utf-8")) if yol.exists() else {}
    comfy = None if dry_run else Comfy(comfy_url or os.environ.get("COMFY_URL", "http://127.0.0.1:8188"))
    for no, secim in acilis_gruplari(gruplar, bible).items():
        g = next(x for x in gruplar if x["grup"] == no)
        hedef = cikti / f"grup_{no:02d}.png"
        if hedef.exists() and not dry_run:
            continue
        prompt = acilis_promptu(g, secim, bible, duzen)
        gorseller = [karakter_kimlik.referans_yolu(k) for k in secim["referans"]]
        kare = {"shot": g["ilk_plan"]["shot"], "prompt": prompt, "negatif": storyboard.NEGATIF}
        kayit = {"shots": g["shots"], **secim, "prompt": prompt}
        t = time.time()
        try:
            adlar = [y.name if dry_run else comfy.yukle(adli_kopya(y, cikti)) for y in gorseller]
            wf = karakter_kimlik.qwen_edit_is(kare, adlar, seed + no)
            if dry_run:
                (cikti / f"grup_{no:02d}_workflow.json").write_text(json.dumps(wf, ensure_ascii=False, indent=1),
                                                                    encoding="utf-8")
                kayit["durum"] = "dry-run"
            else:
                cikan = comfy.calistir(wf, bekleme=1200)
                if not cikan:
                    raise RuntimeError("ComfyUI görsel döndürmedi")
                comfy.indir(cikan[0], hedef)
                kayit["durum"] = "tamam"
        except Exception as e:  # bir kare düşerse diğerleri sürer; watcher raporu okur
            kayit["durum"] = f"hata: {type(e).__name__}: {e}"
        kayit["sure_sn"] = round(time.time() - t, 1)
        rapor[str(no)] = kayit
        yol.write_text(json.dumps(rapor, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[açılış] grup {no} {secim['referans']}: {kayit['durum']} ({kayit['sure_sn']} sn)",
              flush=True)
    return rapor


def adli_kopya(yol: Path, cikti: Path) -> Path:
    """ComfyUI input/ düz klasördür: aynı volume'u kullanan başka dizinin grup_01.png'siyle karışmasın."""
    import shutil

    hedef = cikti / "_yukle" / f"{cikti.parent.parent.name}_{cikti.parent.name}_{yol.name}"
    hedef.parent.mkdir(exist_ok=True)
    shutil.copyfile(yol, hedef)
    return hedef
