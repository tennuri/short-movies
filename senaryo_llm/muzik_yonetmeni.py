"""Müzik yönetmeni: kurgulanmış bölüm için müzik ve SFX planı (cue sheet).

Kimi; bible'ın müzik/ses tarifini, tür modülünün müzik paletini ve kurgu raporunu (her planın zamanı, eylemi, diyaloğu,
ses notu) okur ve şunu yazar:
  - muzik: zamanlı müzik girişleri; ACE-Step için İngilizce etiketler (tür, enstrüman, tempo, duygu), yoğunluk
  - sfx: diegetik vurgu sesleri (klip sesinin taşıyamadığı, net duyulması gereken anlar); Stable Audio Open promptu
  - sessiz_bolgeler: müziğin bilerek susacağı aralıklar
Kod doğrular: süre içinde mi, girişler çakışıyor mu, müzik kapsama sınırı, sfx sayısı ve süresi.

    python muzik_yonetmeni.py b01/bolum_kurgu_shots.json b01/bolum01_kurgu.json --bible bible.json --cikti b01/muzik_plani.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

AZAMI_MUZIK_KAPSAMA = 0.8   # bölümün en çok %80'i müzikli (bible seyrek istiyorsa LLM daha azını seçer)
AZAMI_SFX = 10

SISTEM = """Sen bir dizinin müzik yönetmeni ve ses tasarımcısısın. Kurgulanmış bir bölümün plan dökümünü (zamanlı) alacaksın.
Görevin müziğin nerede gireceğini, nerede susacağını ve hangi anların ayrı bir efekt sesiyle vurgulanacağını planlamak.

Kurallar:
- Bible'daki müzik ve ses tarifine uy (enstrümanlar, motifler, nerede müzik OLMAYACAĞI). Modern enstrüman yasaksa koyma.
- Müzik duyguyu destekler, diyaloğun üstüne binmez: diyalog anlarında yoğunluk düşük (≤0.35) olsun.
- Her müzik girişi bir sahnenin duygusuna bağlı; girişleri sahne geçişlerine ya da dönüm anlarına oturt. Girişler çakışmaz.
- `etiketler`: ACE-Step müzik modeli için İngilizce, virgülle ayrılmış etiketler: tür, enstrümanlar, tempo (BPM), ruh hâli,
  "instrumental". Ör. "turkish folk, solo kemence, ney, sparse, slow, 60 bpm, melancholic, instrumental".
- `yogunluk`: 0–1 (miksteki seviye). `giris_s`/`cikis_s`: fade süreleri.
- sfx: yalnızca klibin kendi sesinin taşıyamayacağı, net duyulması gereken diegetik anlar (bir alet sesi, bir kapı gıcırtısı,
  bir darbe). Her biri 0.5–10 sn. `prompt`: Stable Audio Open için İngilizce, somut ses tarifi ("iron currycomb teeth
  ticking against horse hair, close, dry, rhythmic"). En çok 10 sfx.
- sessiz_bolgeler: müziğin bilerek kesildiği anlar ve nedeni.

Yalnızca JSON döndür:
{"muzik": [{"id": "m1", "bas_s": 0.0, "son_s": 12.0, "sahne": "S01", "duygu": "...", "etiketler": "...",
            "yogunluk": 0.4, "giris_s": 1.5, "cikis_s": 2.0}],
 "sfx": [{"id": "s1", "bas_s": 3.2, "sure_s": 2.0, "shot": 4, "prompt": "...", "seviye_db": -6}],
 "sessiz_bolgeler": [{"bas_s": 40.0, "son_s": 46.0, "neden": "..."}],
 "miks_notu": "kısa"}"""


def kullanici_mesaji(bolum: dict, rapor: dict, bible: dict, tur: dict | None) -> str:
    zaman = {s["shot"]: (s["bas_s"], s["son_s"]) for s in rapor["shots"]}
    satirlar = []
    for s in bolum["shots"]:
        if s["shot"] not in zaman:
            continue
        d = s.get("dialogue") or {}
        satirlar.append({"shot": s["shot"], "sahne": s.get("scene"), "bas_s": zaman[s["shot"]][0],
                         "son_s": zaman[s["shot"]][1], "eylem": s["action"][:160], "diyalog": d.get("line"),
                         "dis_ses": s.get("voiceover") or None, "ses_notu": s.get("audio")})
    tur_ozet = [{"sahne": x.get("sahne_id"), "muzik_paleti": x.get("muzik_paleti"), "sfx_yogunlugu": x.get("sfx_yogunlugu")}
                for x in (tur or {}).get("sahneler", [])]
    return (f"Bölüm: {bolum.get('title', '')}, toplam {rapor['sure_s']} sn.\n\n"
            f"BIBLE MÜZİK: {bible.get('music', '')}\nBIBLE SES: {bible.get('sound', '')}\n\n"
            f"TÜR MODÜLÜ (sahne başına müzik paleti, SFX yoğunluğu 0–1): {json.dumps(tur_ozet, ensure_ascii=False)}\n\n"
            f"PLANLAR (kurgulanmış zamanlarla):\n{json.dumps(satirlar, ensure_ascii=False, indent=0)}")


def dogrula(plan: dict, sure: float) -> list[str]:
    hatalar = []
    onceki_son = -1.0
    toplam = 0.0
    for m in sorted(plan.get("muzik", []), key=lambda x: float(x.get("bas_s", 0))):
        b, e = float(m.get("bas_s", -1)), float(m.get("son_s", -1))
        if not 0 <= b < e <= sure + 0.05:
            hatalar.append(f"müzik {m.get('id')}: {b}–{e} sn bölüm süresi ({sure}) dışında")
        if b < onceki_son - 0.01:
            hatalar.append(f"müzik {m.get('id')}: önceki girişle çakışıyor")
        onceki_son = e
        toplam += max(0.0, e - b)
        if not 0 < float(m.get("yogunluk", 0)) <= 1:
            hatalar.append(f"müzik {m.get('id')}: yogunluk 0–1 olmalı")
        if not (m.get("etiketler") or "").strip():
            hatalar.append(f"müzik {m.get('id')}: etiketler boş")
        if e - b > 0 and float(m.get("giris_s", 0)) + float(m.get("cikis_s", 0)) > e - b:
            hatalar.append(f"müzik {m.get('id')}: fade süreleri girişten uzun")
    if sure and toplam > AZAMI_MUZIK_KAPSAMA * sure:
        hatalar.append(f"müzik bölümün %{toplam / sure * 100:.0f}'ini kaplıyor (en çok %{AZAMI_MUZIK_KAPSAMA * 100:.0f})")
    sfx = plan.get("sfx", [])
    if len(sfx) > AZAMI_SFX:
        hatalar.append(f"{len(sfx)} sfx, en çok {AZAMI_SFX}")
    for x in sfx:
        b, d = float(x.get("bas_s", -1)), float(x.get("sure_s", 0))
        if not (0 <= b and b + d <= sure + 0.05 and 0.5 <= d <= 10):
            hatalar.append(f"sfx {x.get('id')}: {b} sn + {d} sn geçersiz (0.5–10 sn, bölüm içinde)")
        if not (x.get("prompt") or "").strip():
            hatalar.append(f"sfx {x.get('id')}: prompt boş")
    return hatalar


def zamanlari_tasi(plan: dict, eski: list[dict], yeni: list[dict], yeni_sure: float) -> dict:
    """Kurgu kesildiğinde müzik/SFX zamanlarını plan (shot) üzerinden yeni kurguya taşır; üretilmiş sesler geçerli kalır.

    eski / yeni: kurgu raporlarının shots listeleri ({shot, bas_s, son_s}). Bir an çıkarılan bir plana düşüyorsa:
    başlangıç sonraki kalan planın başına, bitiş önceki kalan planın sonuna kayar; SFX'in planı çıktıysa SFX düşer.
    """
    yeni_z = {s["shot"]: s for s in yeni}

    def esle(t: float, uc: str) -> float | None:
        for i, s in enumerate(eski):
            if s["bas_s"] - 1e-6 <= t < s["son_s"] or (i == len(eski) - 1 and t <= s["son_s"] + 0.05):
                if s["shot"] in yeni_z:
                    y = yeni_z[s["shot"]]
                    return min(y["bas_s"] + (t - s["bas_s"]), y["son_s"])
                aday = eski[i + 1:] if uc == "bas" else reversed(eski[:i])
                for s2 in aday:
                    if s2["shot"] in yeni_z:
                        return yeni_z[s2["shot"]]["bas_s" if uc == "bas" else "son_s"]
                return None
        return None

    yeni_plan = dict(plan, muzik=[], sfx=[], sessiz_bolgeler=[])
    for m in plan.get("muzik", []):
        b, e = esle(m["bas_s"], "bas"), esle(m["son_s"] - 1e-3, "son")
        if b is None or e is None or e - b < 1.0:
            continue
        uz = e - b
        gir, cik = float(m.get("giris_s", 1)), float(m.get("cikis_s", 1))
        if gir + cik > uz:
            gir = cik = uz / 2
        yeni_plan["muzik"].append(dict(m, bas_s=round(b, 3), son_s=round(e, 3), giris_s=round(gir, 2), cikis_s=round(cik, 2)))
    for s in plan.get("sfx", []):
        if s.get("shot") is not None and s["shot"] not in yeni_z:
            continue
        b = esle(s["bas_s"], "bas")
        if b is None:
            continue
        sure = min(float(s["sure_s"]), yeni_sure - b)
        if sure >= 0.5:
            yeni_plan["sfx"].append(dict(s, bas_s=round(b, 3), sure_s=round(sure, 3)))
    for z in plan.get("sessiz_bolgeler", []):
        b, e = esle(z["bas_s"], "bas"), esle(z["son_s"] - 1e-3, "son")
        if b is not None and e is not None and e > b:
            yeni_plan["sessiz_bolgeler"].append(dict(z, bas_s=round(b, 3), son_s=round(e, 3)))
    yeni_plan.update(sure_s=yeni_sure, kurgu_shots=[{k: s[k] for k in ("shot", "bas_s", "son_s")} for s in yeni],
                     kaydirma=plan.get("kaydirma", 0) + 1)
    return yeni_plan


def uret(bolum: dict, rapor: dict, bible: dict, tur: dict | None = None, saglayici: str = "deepseek") -> dict:
    from llm import sor_json

    mesaj = kullanici_mesaji(bolum, rapor, bible, tur)
    plan, _ = sor_json(SISTEM, mesaj, saglayici)
    hatalar = dogrula(plan, rapor["sure_s"])
    if hatalar:
        plan, _ = sor_json(SISTEM, mesaj + "\n\nÖnceki cevabın hataları (düzelt):\n- " + "\n- ".join(hatalar), saglayici)
        hatalar = dogrula(plan, rapor["sure_s"])
        if hatalar:
            raise ValueError("müzik planı geçersiz: " + "; ".join(hatalar))
    plan["sure_s"] = rapor["sure_s"]
    plan["kurgu_shots"] = [{k: s[k] for k in ("shot", "bas_s", "son_s")} for s in rapor["shots"]]  # sonradan kaydırmak için
    return plan


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Müzik + SFX planı")
    ap.add_argument("shots", type=Path)
    ap.add_argument("rapor", type=Path, help="kurgu.py'nin <cikti>_kurgu.json raporu")
    ap.add_argument("--bible", type=Path, required=True)
    ap.add_argument("--tur", type=Path)
    ap.add_argument("--cikti", type=Path, required=True)
    a = ap.parse_args(argv)
    oku = lambda p: json.loads(p.read_text(encoding="utf-8"))  # noqa: E731
    plan = uret(oku(a.shots), oku(a.rapor), oku(a.bible), oku(a.tur) if a.tur else None)
    a.cikti.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(plan['muzik'])} müzik girişi, {len(plan['sfx'])} sfx, {len(plan.get('sessiz_bolgeler', []))} sessiz bölge")
    return 0


if __name__ == "__main__":
    sys.exit(main())
