"""Screenplay LLM sahne senaryosu doğrulayıcı.

Sahneyi kendi şemasına ve onaylı bölüm planına karşı kontrol eder.

Kullanım:
    python dogrula_sahne.py sahne.json plan.json
    python dogrula_sahne.py sahne.json plan.json --konusma-hizi 2.3 --sure-toleransi 0.25

Pipeline içinden:
    from dogrula_sahne import dogrula_sahne
    hatalar, uyarilar = dogrula_sahne(sahne_dict, plan_dict)

Hata = sahne reddedilir (Screenplay LLM yeniden yazar). Uyarı = log'a düşer.
Çıkış kodu: 0 geçti, 1 hata var, 2 dosya okunamadı.

Not: "planda olmayan olay eklendi mi" anlamsal bir kontrol; burada yapılmaz,
hikâye jürisine (LLM) bırakılır.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import jsonschema

SEMA_YOLU = Path(__file__).with_name("sahne_senaryosu.schema.json")
UZUN_REPLIK_KELIME = 40
HOOK_AZAMI_SN = 4.0  # hook sahnesinde ilk replik en geç (sn)
# Satır içinde zaman atlaması: bir aksiyon satırı tek an ve tek yerdir. Kaşağı v3 S01 24: "Dönüşte Dadaruh ile Hasan
# dere kenarına iner. Ahırda yalnız kalan anlatıcı..." (sudan dönüş, dereye iniş ve ahırda yalnızlık tek satırda; shot
# list'te "Days later" diye uydurulmuş bir plana dönüştü). Satır başındaki zaman ifadesi geçişi bildirir (izinli).
ZAMAN_GECISI = re.compile(
    r"\b(dönüşte|ertesi (?:gün|sabah|akşam)|(?:günler|saatler|haftalar|aylar|yıllar|bir süre|biraz) sonra|akşam olunca|"
    r"sabah olunca|gece olunca|o sırada|bu arada)\b", re.I)


def _kelime_sayisi(metin: str) -> int:
    return len(metin.split())


def dogrula_sahne(
    sahne: dict,
    plan: dict,
    konusma_hizi: float = 2.3,
    sure_toleransi: float = 0.25,
) -> tuple[list[str], list[str]]:
    """konusma_hizi: saniyede kelime (Türkçe için ~2-2.5)."""
    hatalar: list[str] = []
    uyarilar: list[str] = []

    # 1) Şema
    sema = json.loads(SEMA_YOLU.read_text(encoding="utf-8"))
    sema_hatalari = sorted(
        jsonschema.Draft202012Validator(sema).iter_errors(sahne),
        key=lambda e: list(map(str, e.path)),
    )
    for e in sema_hatalari:
        yol = "/".join(str(p) for p in e.path) or "(kök)"
        hatalar.append(f"şema: {yol}: {e.message}")
    if sema_hatalari:
        return hatalar, uyarilar

    # 2) Plan eşleşmesi
    if sahne["dizi_id"] != plan.get("dizi_id") or sahne["bolum_no"] != plan.get("bolum_no"):
        hatalar.append("dizi_id/bolum_no bölüm planıyla eşleşmiyor")
    plan_sahne = next((s for s in plan.get("sahneler", []) if s["sahne_id"] == sahne["sahne_id"]), None)
    if plan_sahne is None:
        hatalar.append(f"sahne '{sahne['sahne_id']}' bölüm planında yok")
        return hatalar, uyarilar

    for alan in ("ic_dis", "mekan_id", "zaman"):
        if sahne["baslik_satiri"][alan] != plan_sahne[alan]:
            hatalar.append(
                f"baslik_satiri.{alan} '{sahne['baslik_satiri'][alan]}' ≠ plandaki '{plan_sahne[alan]}'"
            )

    satirlar = sahne["satirlar"]

    # 3) Satır numaraları 1..n sıralı
    numaralar = [s["satir_no"] for s in satirlar]
    if numaralar != list(range(1, len(satirlar) + 1)):
        hatalar.append(f"satir_no 1'den başlayıp kesintisiz artmalı, bulunan: {numaralar}")

    # 4) Karakterler
    izinli = set(plan_sahne["karakter_idler"])
    gorunen: set[str] = set()
    konusan: set[str] = set()
    for s in satirlar:
        no = s["satir_no"]
        if s["tip"] == "diyalog":
            kid = s["karakter_id"]
            konusan.add(kid)
            gorunen.add(kid)
            if kid not in izinli:
                hatalar.append(f"satır {no}: '{kid}' konuşuyor ama plandaki sahnede yok")
        elif s["tip"] == "aksiyon":
            for kid in s.get("karakter_idler", []):
                gorunen.add(kid)
                if kid not in izinli:
                    hatalar.append(f"satır {no}: '{kid}' aksiyonda ama plandaki sahnede yok")
    for kid in sorted(izinli - gorunen):
        uyarilar.append(f"'{kid}' planda bu sahnede ama senaryoda hiç görünmüyor")
    if not konusan:
        uyarilar.append("sahnede hiç diyalog yok (bilinçliyse sorun değil)")

    # 5) Süreler
    sureli = [s for s in satirlar if s["tip"] != "gecis"]
    toplam = sum(s["tahmini_sure_sn"] for s in sureli)
    if abs(toplam - sahne["toplam_sure_sn"]) > 1:
        hatalar.append(f"toplam_sure_sn {sahne['toplam_sure_sn']} ama satır süreleri toplamı {toplam:g}")
    hedef = plan_sahne["tahmini_sure_sn"]
    sapma = abs(toplam - hedef) / hedef
    if sapma > sure_toleransi:
        hatalar.append(
            f"sahne süresi {toplam:g} sn, plandaki {hedef} sn "
            f"(sapma %{sapma * 100:.0f} > %{sure_toleransi * 100:.0f})"
        )

    # 6) Replik başına süre ve uzunluk
    for s in satirlar:
        if s["tip"] != "diyalog":
            continue
        no, kelime = s["satir_no"], _kelime_sayisi(s["replik"])
        beklenen = kelime / konusma_hizi
        if abs(s["tahmini_sure_sn"] - beklenen) > max(1.5, 0.5 * beklenen):
            uyarilar.append(
                f"satır {no}: {kelime} kelime ≈ {beklenen:.1f} sn, ama tahmini_sure_sn {s['tahmini_sure_sn']:g}"
            )
        if kelime > UZUN_REPLIK_KELIME:
            uyarilar.append(f"satır {no}: {kelime} kelimelik uzun replik; bölmeyi düşün")

    # 6b) Hook zamanı: bölümün ilk sahnesi hook'sa ilk replik geç gelmesin (dikey videoda ilk 3 sn kaydırma anı)
    if plan.get("hook", {}).get("sahne_id") == sahne["sahne_id"] == plan["sahneler"][0]["sahne_id"]:
        t = 0.0
        for s in sureli:
            if s["tip"] == "diyalog":
                break
            t += s["tahmini_sure_sn"]
        else:
            t = None
        if t is not None and t > HOOK_AZAMI_SN:
            hatalar.append(f"hook sahnesinde ilk replik {t:g}. saniyede; en geç {HOOK_AZAMI_SN:g} sn olmalı "
                           f"(çatışmayla aç, atmosferi sonra kur)")

    # 6c) Süreklilik: giriş, satır içi zaman atlaması, kurulum
    ilk_aksiyon: dict[str, int] = {}
    for s in satirlar:
        if s["tip"] == "aksiyon":
            for kid in s.get("karakter_idler", []):
                ilk_aksiyon.setdefault(kid, s["satir_no"])
    goruldu: set[str] = set()
    for s in satirlar:
        no = s["satir_no"]
        if s["tip"] == "aksiyon":
            goruldu.update(s.get("karakter_idler", []))
            m = ZAMAN_GECISI.search(s["metin"])
            cumle = len([c for c in re.split(r"[.!?…]+", s["metin"]) if c.strip()])
            if m and (m.start() > 0 or cumle > 1):
                hatalar.append(f"satır {no}: zaman/yer geçişi ('{m.group(0)}') başka bir anla aynı satırda; bir aksiyon "
                               "satırı tek an ve tek yerdir: geçişi kendi satırında (satır başında, tek cümle) yaz, "
                               "sonraki anı yeni satırda aç")
        elif s["tip"] == "diyalog" and s.get("ses_kaynagi", "ekranda") == "ekranda":
            kid = s["karakter_id"]
            if kid not in goruldu and no > 1 and goruldu:
                hatalar.append(f"satır {no}: '{kid}' görünmeden konuşuyor; önce bir aksiyon satırıyla sahneye girsin "
                               "(izleyici kimin konuştuğunu görmeli)")
            goruldu.add(kid)

    # 7) Yapı
    if satirlar[0]["tip"] != "aksiyon":
        uyarilar.append("sahne aksiyon satırıyla başlamıyor; mekânı göstermeden diyaloğa giriliyor")
    for onceki, sonraki in zip(satirlar, satirlar[1:]):
        if onceki["tip"] == "gecis" and sonraki["tip"] == "gecis":
            uyarilar.append(f"satır {onceki['satir_no']}-{sonraki['satir_no']}: art arda iki geçiş")
    for s in satirlar[:-1]:
        if s["tip"] == "gecis":
            uyarilar.append(f"satır {s['satir_no']}: geçiş sahnenin ortasında")

    return hatalar, uyarilar


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Screenplay LLM sahne senaryosu doğrulayıcı")
    ap.add_argument("sahne", type=Path)
    ap.add_argument("plan", type=Path)
    ap.add_argument("--konusma-hizi", type=float, default=2.3, help="saniyede kelime")
    ap.add_argument("--sure-toleransi", type=float, default=0.25)
    args = ap.parse_args(argv)

    try:
        sahne = json.loads(args.sahne.read_text(encoding="utf-8"))
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        print(f"dosya okunamadı: {e}", file=sys.stderr)
        return 2

    hatalar, uyarilar = dogrula_sahne(sahne, plan, args.konusma_hizi, args.sure_toleransi)
    for h in hatalar:
        print(f"HATA   {h}")
    for u in uyarilar:
        print(f"UYARI  {u}")
    print(f"\n{len(hatalar)} hata, {len(uyarilar)} uyarı -> {'REDDEDİLDİ' if hatalar else 'GEÇTİ'}")
    return 1 if hatalar else 0


if __name__ == "__main__":
    sys.exit(main())
