"""LoRA blueprint: bible'dan LoRA eğitilecek önemli karakter, nesne ve mekânları seçer, her biri için veri seti planı yazar.

Bible üretiminin hemen arkasından koşar (watcher: `lora_blueprint` aşaması). Görev ayrımı:
  - Kod: her varlığın bölüm dökümünde kaç bölümde geçtiğini sayar (önem sinyali), tetikleyici kelimeyi ve eğitim
    varsayılanlarını belirler, LLM cevabını doğrular.
  - LLM (Kimi): hangi varlıkların LoRA'ya değdiğini seçer; nesneleri (bible'da ayrı liste yok) bölüm dökümünden
    çıkarır; sabit/değişken özellikleri ve veri seti üretim promptlarını yazar.

Çıktı: <proje>/lora_blueprint.json + lora_blueprint.md. Eğitim varsayılanları Sydney karakter LoRA'sından
(LTX-2.5, ltx-trainer, 27 görsel, 2000 adım, H100'de ~40 dk; /workspace/ltx-lora/sydney_h100.yaml).

    python lora_blueprint.py diziler/kasagi/bible.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path

# tür -> (hedef görsel, adım); Sydney: 27 görsel / 2000 adım
EGITIM = {
    "karakter": {"hedef_gorsel": 27, "adim": 2000},
    "nesne": {"hedef_gorsel": 18, "adim": 1200},
    "mekan": {"hedef_gorsel": 22, "adim": 1500},
}
EGITIM_ORTAK = {"model": "LTX-2.5", "trainer": "ltx-trainer", "sablon_config": "/workspace/ltx-lora/sydney_h100.yaml",
                "gpu": "H100 SXM (A40'ın 50 GB RAM'i yetmiyor)", "cozunurluk": "768x1344 (dikey)"}
AZAMI = {"karakter": 8, "nesne": 4, "mekan": 4}

SISTEM = """Sen bir yapay zekâ dizi yapımının görsel süreklilik sorumlususun. Video modeli (LTX-2.5) karakterleri, önemli
nesneleri ve mekânları planlar arasında tutarlı çizemiyor; bunun için her önemli varlığa ayrı bir LoRA eğitilecek.
Bible'ı ve her varlığın kaç bölümde geçtiğini alacaksın. Görevin LoRA'ya değecek varlıkları seçip her biri için veri seti
planı yazmak.

Seçim:
- karakter: dizide birden çok bölümde görünen ya da yüzü yakın planda sık görülecek her karakter. Hayvanlar da
  karakterdir (ör. bir at). Tek sahnelik figüranları ve kalabalık grupları seçme.
- nesne: hikâyede tekrar eden, yakın planda görülen ve görünüşü olay için önemli eşyalar (ör. bir alet, bir sandık).
  Bible'da ayrı listesi yok; bölüm dökümünden çıkar. Görünüşünü bible'daki stil ve dökümle tutarlı, somut yaz.
- mekan: birden çok bölümde dönülen ya da önemli olayların geçtiği yerler.
- `oncelik`: 1 = hemen eğitilmeli (ana karakterler, her bölümdeki mekân), 2 = sonra, 3 = gerekirse.
- `neden`: neden LoRA'ya değdiği, tek cümle.

Her varlık için:
- `sabit_ozellikler`: her görselde AYNI kalması gereken 4–8 özellik (yüz, saç, yaş görünümü, kostüm, renk, malzeme, doku).
- `degisken_ozellikler`: veri setinde BİLEREK çeşitlendirilecekler (açı, ifade, ışık, poz, hava; mekânda saat ve kamera
  yeri). Sabitle çelişmesin.
- `gorsel_tarif`: İngilizce, 1–3 cümle; karakter/mekânda bible'daki visual'ın özü, nesnede senin somut tarifin.
- `ana_mekan`: karakter ve nesne için en çok göründüğü mekânın bible id'si (veri seti arka planı); mekânda null.
Veri seti promptlarını ve altyazıları sen yazma; kod açı × ifade × ışık şablonlarından üretecek. Cevabı kısa tut.

Yalnızca JSON döndür:
{"varliklar": [{"tur": "karakter|nesne|mekan", "bible_id": "<karakter/mekan için bible id, nesnede null>", "ad": "...",
"anahtar": "<nesne için kısa ascii ad, ör. demir_kasagi; diğerlerinde null>", "oncelik": 1, "neden": "...",
"gorsel_tarif": "...", "ana_mekan": "<mekan id ya da null>", "sabit_ozellikler": ["..."],
"degisken_ozellikler": ["..."]}]}"""

# Veri seti şablonları: (çekim, ifade/durum, ışık) birleşimleri; altyazı yalnızca değişkenleri anlatır.
SABLON = {
    "karakter": {
        "cekim": ["close-up portrait", "medium shot from the waist up", "full body standing", "profile view",
                  "three-quarter view", "looking back over the shoulder", "sitting", "walking toward camera"],
        "durum": ["neutral expression", "smiling", "worried expression", "determined expression", "surprised",
                  "thoughtful, eyes lowered"],
        "isik": ["soft morning light", "warm golden-hour light", "overcast daylight", "dim interior light from a doorway"],
    },
    "nesne": {
        "cekim": ["close-up on a rough wooden surface", "held in a person's hands, hands only", "lying on straw",
                  "top-down view", "side view", "macro detail of the material", "in use, partial view"],
        "durum": ["clean", "worn and dusty", "in context of its place"],
        "isik": ["soft morning light", "warm golden-hour light", "dim interior light"],
    },
    "mekan": {
        "cekim": ["wide establishing shot", "view from the doorway", "eye-level medium view", "detail of a corner",
                  "low angle", "high angle looking down"],
        "durum": ["empty, no people", "lived-in, everyday clutter"],
        "isik": ["early morning", "midday", "golden hour", "overcast", "dusk"],
    },
}
PROMPT_SAYISI = {"karakter": 14, "nesne": 10, "mekan": 12}
STIL_EKI = "photorealistic film still, natural skin and materials, vertical 9:16, no text"


def veri_seti_promptlari(v: dict, tetik: str, mekanlar: dict[str, str]) -> list[dict]:
    s = SABLON[v["tur"]]
    arka = mekanlar.get(v.get("ana_mekan") or "", "")
    cocuk = v["tur"] == "karakter" and any(k in v["gorsel_tarif"].lower() for k in ("child", "boy", "girl", "year-old"))
    sonuc = []
    for i in range(PROMPT_SAYISI[v["tur"]]):
        cekim, durum, isik = s["cekim"][i % len(s["cekim"])], s["durum"][i % len(s["durum"])], s["isik"][i % len(s["isik"])]
        # Arka planın yarısı sade: LoRA mekânı değil varlığı öğrensin
        if v["tur"] == "mekan":
            arka_plan = ""
        elif i % 2 or not arka:
            arka_plan = "plain neutral background"
        else:
            arka_plan = f"in {arka}"
        ek = "real child actor, natural proportions, no cartoon" if cocuk else ""
        parca = [tetik, v["gorsel_tarif"], cekim, durum, isik, arka_plan, ek, STIL_EKI]
        sonuc.append({"prompt": ", ".join(x.strip().rstrip(".") for x in parca if x),
                      "altyazi": ", ".join((tetik, cekim, durum.split(",")[0], isik))})
    return sonuc


def _ascii(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.replace("ı", "i").replace("İ", "i")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def _kok(ad: str) -> str:
    # Türkçe çekim ekleri için kaba kök: "Dadaruh’un" / "Hasan'ı" eşleşsin
    ilk = ad.split()[0].lower()
    return ilk[: max(4, len(ilk) - 1)]


def gecis_sayilari(bible: dict) -> dict[str, list[int]]:
    """Her karakter/mekân hangi bölümlerin dökümünde geçiyor (ad kökü + id ile)."""
    sonuc = {}
    for b in bible["bolum_dokumu"]:
        metin = " ".join([b.get("ozet", ""), b.get("bitis", ""), *b.get("ana_olaylar", [])]).lower()
        for c in bible["characters"]:
            if re.search(r"\b" + re.escape(_kok(c["name"])), metin):
                sonuc.setdefault(c["id"], []).append(b["bolum_no"])
        # Mekân adları çok kelimeli ve kısa ("Ev"): yalnızca tam ad ya da adın ilk uzun kelimesi kelime başında
        kisi_kokleri = [_kok(c["name"]) for c in bible["characters"]]
        for l in bible["locations"]:
            ad = l["name"].lower().replace("’", "'")
            # "Dadaruh'un odası" karakter adıyla değil "oda" ile eşleşsin: kişi adıyla başlayan kelimeleri atla
            ilk = next((k for k in re.findall(r"\w+", ad) if len(k) >= 4 and not any(k.startswith(r) for r in kisi_kokleri)),
                       None)
            m = metin.replace("’", "'")
            if re.search(r"\b" + re.escape(ad), m) or (ilk and re.search(r"\b" + re.escape(ilk[: max(4, len(ilk) - 1)]), m)):
                sonuc.setdefault(l["id"], []).append(b["bolum_no"])
    return sonuc


def nesne_bolumleri(bible: dict, ad: str) -> list[int]:
    """Nesnenin geçtiği bölümler: adın son (asıl isim) kelimesinin kökü dökümde aranır ("Demir kaşağı" -> "kaşağ")."""
    kelime = re.findall(r"\w+", ad.lower())[-1]
    kok = kelime[: max(4, len(kelime) - 1)]
    return [b["bolum_no"] for b in bible["bolum_dokumu"]
            if re.search(r"\b" + re.escape(kok), " ".join([b.get("ozet", ""), b.get("bitis", ""), *b["ana_olaylar"]]).lower())]


def kullanici_mesaji(bible: dict, gecis: dict[str, list[int]]) -> str:
    n = len(bible["bolum_dokumu"])
    kar = [{"id": c["id"], "ad": c["name"], "rol": c.get("role"), "yas": c.get("yas"), "visual": c.get("visual"),
            "bolumler": gecis.get(c["id"], [])} for c in bible["characters"]]
    mek = [{"id": l["id"], "ad": l["name"], "visual": l.get("visual"), "bolumler": gecis.get(l["id"], [])}
           for l in bible["locations"]]
    dokum = [{"bolum_no": b["bolum_no"], "baslik": b["baslik"], "ana_olaylar": b["ana_olaylar"]} for b in bible["bolum_dokumu"]]
    return (f"Dizi: {bible['title']} ({n} bölüm). Stil: {bible.get('style', '')[:600]}\n\n"
            f"KARAKTERLER:\n{json.dumps(kar, ensure_ascii=False, indent=1)}\n\n"
            f"MEKÂNLAR:\n{json.dumps(mek, ensure_ascii=False, indent=1)}\n\n"
            f"BÖLÜM DÖKÜMÜ (nesneleri buradan çıkar):\n{json.dumps(dokum, ensure_ascii=False, indent=1)}\n\n"
            f"Sınırlar: en çok {AZAMI['karakter']} karakter, {AZAMI['nesne']} nesne, {AZAMI['mekan']} mekân.")


def zorunlu_karakterler(bible: dict, gecis: dict[str, list[int]]) -> list[str]:
    """Bölümlerin en az %30'unda (en az 2 bölüm) geçen karakterler blueprint'te olmalı."""
    esik = max(2, round(0.3 * len(bible["bolum_dokumu"])))
    return [c["id"] for c in bible["characters"] if len(gecis.get(c["id"], [])) >= esik]


def dogrula(cevap: dict, bible: dict, gecis: dict[str, list[int]]) -> list[str]:
    hatalar = []
    kar = {c["id"] for c in bible["characters"]}
    mek = {l["id"] for l in bible["locations"]}
    sayac = {"karakter": 0, "nesne": 0, "mekan": 0}
    gorulen = set()
    for v in cevap.get("varliklar", []):
        tur, bid, ad = v.get("tur"), v.get("bible_id"), v.get("ad", "?")
        if tur not in sayac:
            hatalar.append(f"{ad}: tur '{tur}' geçersiz")
            continue
        sayac[tur] += 1
        if tur == "karakter" and bid not in kar:
            hatalar.append(f"{ad}: bible'da karakter id '{bid}' yok")
        if tur == "mekan" and bid not in mek:
            hatalar.append(f"{ad}: bible'da mekân id '{bid}' yok")
        if tur == "nesne" and not _ascii(v.get("anahtar") or ""):
            hatalar.append(f"{ad}: nesne için 'anahtar' gerekli")
        anahtar = bid if tur != "nesne" else _ascii(v.get("anahtar") or "")
        if anahtar in gorulen:
            hatalar.append(f"{ad}: iki kez seçilmiş")
        gorulen.add(anahtar)
        if v.get("oncelik") not in (1, 2, 3):
            hatalar.append(f"{ad}: oncelik 1–3 olmalı")
        if not 4 <= len(v.get("sabit_ozellikler", [])) <= 8:
            hatalar.append(f"{ad}: sabit_ozellikler 4–8 olmalı ({len(v.get('sabit_ozellikler', []))})")
        if len(v.get("degisken_ozellikler", [])) < 3:
            hatalar.append(f"{ad}: degisken_ozellikler en az 3 olmalı")
        if tur != "mekan" and v.get("ana_mekan") and v["ana_mekan"] not in mek:
            hatalar.append(f"{ad}: ana_mekan '{v['ana_mekan']}' bible'da yok")
        if not (v.get("gorsel_tarif") or "").strip():
            hatalar.append(f"{ad}: gorsel_tarif boş")
    for tur, n in sayac.items():
        if n > AZAMI[tur]:
            hatalar.append(f"{n} {tur} seçilmiş, en çok {AZAMI[tur]}")
    return hatalar


def eksikleri_ekle(cevap: dict, bible: dict, gecis: dict[str, list[int]]) -> list[str]:
    """Çok bölümde geçip LLM'in atladığı karakterleri bible tarifinden ekler (öncelik 2); eklenen id'leri döndürür."""
    secili = {v.get("bible_id") for v in cevap.get("varliklar", [])}
    kar = {c["id"]: c for c in bible["characters"]}
    eklenen = []
    for kid in zorunlu_karakterler(bible, gecis):
        if kid in secili:
            continue
        c = kar[kid]
        parcalar = [x.strip() for x in re.split(r"[.;]\s+", c.get("visual", "")) if len(x.strip()) > 8]
        cevap.setdefault("varliklar", []).append({
            "tur": "karakter", "bible_id": kid, "ad": c["name"], "anahtar": None, "oncelik": 2,
            "neden": f"{len(gecis[kid])} bölümde geçiyor; LLM seçmedi, bible tarifinden otomatik eklendi",
            "gorsel_tarif": c.get("visual", ""), "ana_mekan": None,
            "sabit_ozellikler": (parcalar + [c.get("visual", "")] * 4)[:max(4, min(6, len(parcalar)))],
            "degisken_ozellikler": ["camera angle", "facial expression", "lighting"], "otomatik": True})
        eklenen.append(kid)
    return eklenen


def tamamla(cevap: dict, bible: dict, gecis: dict[str, list[int]]) -> dict:
    dizi = _ascii(bible["dizi_id"])
    # Arka plan İngilizce kalsın (prompt dili): mekânın bible tarifinin ilk cümlesi, baştaki "A/An" atılarak
    mekanlar = {l["id"]: re.sub(r"^(a|an|the)\s+", "a ", (l.get("visual") or l["name"]).split(". ")[0], flags=re.I)
                for l in bible["locations"]}
    varliklar = []
    for v in cevap["varliklar"]:
        if v["tur"] == "nesne":
            anahtar = kisa = _ascii(v["anahtar"])
        else:
            anahtar = v["bible_id"]
            kisa = _ascii(anahtar.split("_", 1)[1] if "_" in anahtar else anahtar)
        tetik = f"{dizi}_{kisa}"
        varliklar.append({
            "id": anahtar, "tur": v["tur"], "ad": v["ad"], "bible_id": v.get("bible_id") if v["tur"] != "nesne" else None,
            "oncelik": v["oncelik"], "neden": v.get("neden", ""), "tetikleyici": tetik, "gorsel_tarif": v["gorsel_tarif"],
            "sabit_ozellikler": v["sabit_ozellikler"], "degisken_ozellikler": v["degisken_ozellikler"],
            "bolumler": gecis.get(anahtar) or nesne_bolumleri(bible, v["ad"]) if v["tur"] == "nesne" else gecis.get(anahtar, []),
            "ana_mekan": v.get("ana_mekan"),
            "veri_seti": {"hedef_gorsel": EGITIM[v["tur"]]["hedef_gorsel"], "klasor": f"lora_veri/{tetik}",
                          "uretim": veri_seti_promptlari(v, tetik, mekanlar),
                          "not": "her prompttan 2 seed ile üret, sabit özellikleri tutmayanları ele, hedef sayıya indir"},
            "egitim": dict(EGITIM_ORTAK, adim=EGITIM[v["tur"]]["adim"]),
            "durum": "planlandi",
        })
    varliklar.sort(key=lambda x: (x["oncelik"], ["karakter", "nesne", "mekan"].index(x["tur"]), -len(x["bolumler"])))
    return {"dizi_id": bible["dizi_id"], "bolum_sayisi": len(bible["bolum_dokumu"]), "varliklar": varliklar,
            "ozet": {t: sum(1 for x in varliklar if x["tur"] == t) for t in ("karakter", "nesne", "mekan")}}


def uret(bible: dict, saglayici: str = "deepseek", ham_yol: Path | None = None) -> dict:
    from llm import sor_json

    gecis = gecis_sayilari(bible)
    mesaj = kullanici_mesaji(bible, gecis)

    def sor(m):
        c, _ = sor_json(SISTEM, m, saglayici)
        if ham_yol:  # pahalı çağrı: ham cevap her zaman saklanır, tekrar koşuda yeniden kullanılır
            ham_yol.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
        return c

    cevap = json.loads(ham_yol.read_text(encoding="utf-8")) if ham_yol and ham_yol.exists() else sor(mesaj)
    eksikleri_ekle(cevap, bible, gecis)
    hatalar = dogrula(cevap, bible, gecis)
    if hatalar:
        cevap = sor(mesaj + "\n\nÖnceki cevabın hataları (düzelt):\n- " + "\n- ".join(hatalar))
        eksikleri_ekle(cevap, bible, gecis)
        hatalar = dogrula(cevap, bible, gecis)
        if hatalar:
            raise ValueError("LoRA blueprint geçersiz: " + "; ".join(hatalar))
    return tamamla(cevap, bible, gecis)


def md_yaz(bp: dict, yol: Path) -> None:
    ad = {"karakter": "Karakter", "nesne": "Nesne", "mekan": "Mekân"}
    o = [f"# LoRA blueprint — {bp['dizi_id']}\n",
         f"{bp['ozet']['karakter']} karakter, {bp['ozet']['nesne']} nesne, {bp['ozet']['mekan']} mekân "
         f"({bp['bolum_sayisi']} bölüm). Öncelik 1 = hemen eğitilecek.\n",
         "| Öncelik | Tür | Varlık | Tetikleyici | Bölüm | Görsel | Adım |", "|---|---|---|---|---|---|---|"]
    for v in bp["varliklar"]:
        o.append(f"| {v['oncelik']} | {ad[v['tur']]} | {v['ad']} | `{v['tetikleyici']}` | {len(v['bolumler'])} | "
                 f"{v['veri_seti']['hedef_gorsel']} | {v['egitim']['adim']} |")
    for v in bp["varliklar"]:
        o += [f"\n## {v['ad']} — `{v['tetikleyici']}` ({ad[v['tur']]}, öncelik {v['oncelik']})\n", f"*{v['neden']}*\n",
              f"**Görsel tarif:** {v['gorsel_tarif']}\n", "**Sabit (her görselde aynı):**",
              *[f"- {x}" for x in v["sabit_ozellikler"]], "", "**Çeşitlendirilecek:**",
              *[f"- {x}" for x in v["degisken_ozellikler"]], "",
              "**Veri seti (prompt → altyazı):**",
              *[f"{i}. {u['prompt']}  \n   → `{u['altyazi']}`" for i, u in enumerate(v["veri_seti"]["uretim"], 1)]]
    yol.write_text("\n".join(o) + "\n", encoding="utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Bible'dan LoRA blueprint")
    ap.add_argument("bible", type=Path)
    ap.add_argument("--saglayici", default="deepseek")
    a = ap.parse_args(argv)
    bible = json.loads(a.bible.read_text(encoding="utf-8"))
    bp = uret(bible, a.saglayici)
    a.bible.with_name("lora_blueprint.json").write_text(json.dumps(bp, ensure_ascii=False, indent=2), encoding="utf-8")
    md_yaz(bp, a.bible.with_name("lora_blueprint.md"))
    print(f"{bp['ozet']} -> {a.bible.with_name('lora_blueprint.json')}")
    for v in bp["varliklar"]:
        print(f"  [{v['oncelik']}] {v['tur']:8s} {v['tetikleyici']:28s} {len(v['bolumler'])} bölüm")
    return 0


if __name__ == "__main__":
    sys.exit(main())
